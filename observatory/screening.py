"""Auditable screening and exact-context reuse, before the expensive six-agent check."""
import json
from datetime import datetime, timezone

from .core import digest, jdump, normalize, now, rows
from .verification import VERIFICATION_TYPES, normalize_types

CLASSIFIER_VERSION = "screening-v4"
CLASSIFICATIONS = {
    "requires_check": "需要查核",
    "non_factual": "非事實主張",
    "routine_report": "一般報導，僅歸檔",
    "needs_context": "需補充脈絡",
    "reused": "沿用既有查核",
}
MODEL_CLASSES = {"requires_check", "non_factual", "routine_report", "needs_context"}
CLAIM_TYPES = {
    "person_accusation": "對個人的事實指控",
    "group_accusation": "對團體的事實指控",
    "past_statement_clarification": "過往說法的澄清／否認",
    **VERIFICATION_TYPES,
    "other_factual": "其他可驗證事實",
    "opinion": "意見或價值判斷",
    "routine_information": "一般行程／活動資訊",
    "undetermined": "類型待確認",
}
PRIORITY_TYPES = {"person_accusation", "group_accusation", "past_statement_clarification"}


def claim_identity(text, speaker, scope, context_key, published_at, claim_type="other_factual", target="", verification_types=None):
    identity = [normalize(text), speaker, scope, context_key, (published_at or "")[:10]]
    if claim_type in PRIORITY_TYPES or claim_type in VERIFICATION_TYPES:
        identity.extend([claim_type, target])
    if verification_types:
        identity.append(verification_types)
    return digest(jdump(identity))[:24]


def reusable_check(db, claim_id, cfg):
    claim = db.execute("SELECT * FROM claims WHERE id=?", (claim_id,)).fetchone()
    if not claim or claim["recheck"] or claim["status"] == "尚未查核":
        return None
    check = db.execute("SELECT * FROM checks WHERE claim_id=? ORDER BY id DESC LIMIT 1", (claim_id,)).fetchone()
    if not check or check["status"] != claim["status"]:
        return None
    if (datetime.now(timezone.utc) - datetime.fromisoformat(check["created_at"])).total_seconds() > cfg["screening"]["reuse_max_age_hours"] * 3600:
        return None
    payload = json.loads(check["payload"])
    versions = payload.get("source_versions", [])
    if not versions:
        return None
    for version in versions:
        source = db.execute("SELECT current_hash,availability FROM articles WHERE id=?", (version["article_id"],)).fetchone()
        if not source or source["current_hash"] != version["hash"] or source["availability"] != "available":
            return None
    for e in payload.get("evidence_snapshot", []):
        current = db.execute("SELECT body_hash,quote_verified FROM evidence WHERE id=?", (e["id"],)).fetchone()
        if not current or not current["quote_verified"] or current["body_hash"] != e["body_hash"]:
            return None
    return dict(check)


def public_screenings(db):
    result = rows(db, """SELECT s.*,b.article_id,b.version_hash,b.classifier_version,b.model,b.created_at,
        (a.extraction_state='done' AND b.version_hash=a.current_hash AND b.id=(SELECT max(latest.id) FROM screening_batches latest
        WHERE latest.article_id=b.article_id AND latest.version_hash=b.version_hash)) AS is_current
        FROM screenings s JOIN screening_batches b ON b.id=s.batch_id
        JOIN articles a ON a.id=b.article_id ORDER BY b.id DESC,s.position""")
    for record in result:
        record["classification_label"] = CLASSIFICATIONS[record["classification"]]
        record["claim_type_label"] = CLAIM_TYPES[record["claim_type"]]
        record["verification_types"] = json.loads(record["verification_types"])
        record["verification_type_labels"] = [VERIFICATION_TYPES[t] for t in record["verification_types"]]
    return result


def eligible_claims_sql():
    return """EXISTS(SELECT 1 FROM screenings s JOIN screening_batches b ON b.id=s.batch_id
        JOIN articles a ON a.id=b.article_id
        WHERE s.claim_id=claims.id AND (s.classification='requires_check' OR (s.classification='reused' AND claims.recheck=1))
        AND a.availability='available' AND a.extraction_state='done' AND b.version_hash=a.current_hash
        AND b.id=(SELECT max(latest.id) FROM screening_batches latest
        WHERE latest.article_id=b.article_id AND latest.version_hash=b.version_hash))"""


def pending_claims(db, limit):
    """Rechecks first, then factual accusations/clarifications, then other facts."""
    return rows(db, """SELECT claims.*,COALESCE((SELECT min(CASE WHEN s.claim_type IN
        ('person_accusation','group_accusation','past_statement_clarification') THEN 0 ELSE 1 END)
        FROM screenings s JOIN screening_batches b ON b.id=s.batch_id JOIN articles a ON a.id=b.article_id
        WHERE s.claim_id=claims.id AND a.current_hash=b.version_hash AND a.extraction_state='done'
        AND a.availability='available' AND b.id=(SELECT max(latest.id) FROM screening_batches latest
        WHERE latest.article_id=b.article_id AND latest.version_hash=b.version_hash)),1) AS focus_priority
        FROM claims WHERE (status='尚未查核' OR recheck=1) AND """ + eligible_claims_sql() +
        " ORDER BY recheck DESC,focus_priority,created_at,id LIMIT ?", (limit,))


def public_screenings_for_claim(db, claim_id):
    return [s for s in public_screenings(db) if s["is_current"] and s["claim_id"] == claim_id]


def record_screening(db, article, version, candidate, cfg):
    """Validate quoted source material and apply deterministic safety/reuse rules."""
    scope = candidate.get("scope")
    quote = normalize(candidate.get("quote"))
    reason = normalize(candidate.get("reason"))
    classification = candidate.get("classification")
    claim_type = candidate.get("claim_type")
    verification_types = normalize_types(candidate.get("verification_types"), claim_type)
    target = normalize(candidate.get("target"))
    if not isinstance(classification, str) or classification not in MODEL_CLASSES or not reason or len(reason) > 600:
        raise ValueError("初篩分類或理由無效")
    if scope not in ("headline", "reporter", "original") or not quote or len(quote) > 120:
        raise ValueError("初篩必須具有至多120字的來源節錄與分析對象")
    if not isinstance(claim_type, str) or claim_type not in CLAIM_TYPES or len(target) > 120:
        raise ValueError("初篩事實類型或指涉對象無效")
    if classification == "non_factual" and claim_type != "opinion":
        raise ValueError("非事實批評不能標成具體事實指控")
    if classification == "non_factual" and verification_types:
        raise ValueError("純意見不能冒充已拆出的事實查證面向")
    if classification == "routine_report" and (claim_type != "routine_information" or verification_types or target):
        raise ValueError("僅歸檔限一般資訊；指控、澄清或事實查證面向不能略過查核")
    if classification == "requires_check" and claim_type in ("opinion", "undetermined", "routine_information"):
        raise ValueError("可查核主張必須標明事實類型")
    source = article["title"] if scope == "headline" else version["body"]
    video = article["kind"] == "youtube"
    if scope == "original":
        if not video:
            raise ValueError("新聞轉述不能當成原始發言")
        verified = False
    else:
        verified = quote in normalize(source)
        if not verified:
            raise ValueError("初篩節錄未逐字存在於對應來源")
    decision = classification
    if not verified or article["availability"] != "available" or (scope == "reporter" and article["content_kind"] != "full_article"):
        decision = "needs_context"
        reason = "尚未確認完整來源或原始發言；需補充脈絡。模型初篩理由：" + reason
    text = normalize(candidate.get("text")) or quote
    if target and target not in normalize(article["title"] + " " + version["body"]):
        target = ""
    if target in {"他", "她", "他們", "她們", "某人", "某團體", "未確認", "不明"}:
        target = ""
    if claim_type in ("person_accusation", "group_accusation"):
        if not target or target in {"他", "她", "他們", "她們", "某人", "某團體", "未確認", "不明"} or target not in normalize(article["title"] + " " + version["body"]):
            decision = "needs_context"
            reason = "指控對象未能從來源確認，需補充人物或團體身分。模型初篩理由：" + reason
            target = ""
    context_key = normalize(candidate.get("context_key"))[:400]
    if decision == "requires_check" and not context_key:
        decision = "needs_context"
        reason = "缺少期間、地區、母體或適用條件說明；需補充脈絡。模型初篩理由：" + reason
    speaker = normalize(candidate.get("speaker"))[:80] or "未確認"
    if speaker != "未確認" and speaker not in normalize(article["title"] + " " + version["body"]):
        speaker = "未確認"
    if claim_type == "past_statement_clarification" and not target and speaker == "未確認":
        decision = "needs_context"
        reason = "尚未確認澄清所涉的發言者，需補充人物與過往發言範圍。模型初篩理由：" + reason
    cid = claim_identity(text, speaker, scope, context_key, article["published_at"], claim_type, target, verification_types)
    reused = reusable_check(db, cid, cfg) if decision == "requires_check" else None
    if reused:
        decision = "reused"
        reason = "主張、人物、分析對象、發言日期及適用條件精確吻合，來源版本與證據未變；沿用既有查核。模型初篩理由：" + reason
    return {"classification": decision, "model_classification": classification, "reason": reason, "claim_type": claim_type, "target": target, "verification_types": verification_types,
            "excerpt": quote, "excerpt_verified": int(verified), "scope": scope, "text": text[:500],
            "claim_id": cid if decision in ("requires_check", "reused") else None,
            "reused_check_id": reused["id"] if reused else None, "speaker": speaker, "context_key": context_key}
