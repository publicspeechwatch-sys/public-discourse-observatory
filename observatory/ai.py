from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.parse
from itertools import zip_longest
from datetime import datetime, timedelta, timezone
from typing import Protocol

from .core import ROOT, STATUSES, digest, health, jdump, meta, normalize, now, quota_day, rows, setmeta
from .network import NetworkError, parse_article
from .screening import CLASSIFIER_VERSION, CLAIM_TYPES, MODEL_CLASSES, eligible_claims_sql, pending_claims, public_screenings_for_claim, record_screening
from .verification import VERIFICATION_TYPES, clean_reviews, normalize_types, required_types, requirements, review_gate
from .people import prepare_mentions


class Deferred(Exception):
    """Persist the queue and resume in a later run, without asserting a result."""
    def __init__(self, message, *, reduce_batch=False):
        super().__init__(message)
        self.reduce_batch = reduce_batch


class Provider(Protocol):
    def generate(self, task_key: str, agent: str, round_no: int, template: str, payload: dict, claim_id: str | None = None, video_url: str | None = None) -> dict: ...


def prompt_file(name):
    return (ROOT / "prompts" / f"{name}.md").read_text(encoding="utf-8")


def validated_output(result, agent):
    """Narrow the untrusted JSON shape before storing a usable result."""
    if agent == "backfill":
        from .backfill import clean_batch
        return clean_batch(result)
    if not isinstance(result, dict):
        raise ValueError("模型輸出必須是物件")
    def text(value, limit=1400):
        return value[:limit] if isinstance(value, str) else ""
    def strings(value):
        return [text(v, 400) for v in value[:12] if isinstance(v, str)] if isinstance(value, list) else []
    if agent == "extract":
        if not isinstance(result.get("screenings"), list) or not result["screenings"]:
            raise ValueError("必須提供初篩分類、理由及節錄，不接受空白初篩")
        screenings = []
        for c in result["screenings"]:
            if not isinstance(c, dict):
                raise ValueError("初篩項目格式錯誤")
            if not isinstance(c.get("classification"), str) or c["classification"] not in MODEL_CLASSES or not isinstance(c.get("reason"), str) or not c["reason"].strip() or len(c["reason"]) > 600:
                raise ValueError("初篩分類或理由無效")
            if not isinstance(c.get("quote"), str) or not 0 < len(c["quote"]) <= 120:
                raise ValueError("初篩原文節錄無效")
            if not isinstance(c.get("claim_type"), str) or c["claim_type"] not in CLAIM_TYPES or not isinstance(c.get("target"), str) or len(c["target"]) > 120:
                raise ValueError("初篩必須提供有效事實類型與指涉對象欄位")
            fields = {k: text(c.get(k), 500) for k in ("text", "quote", "speaker", "scope", "context_key", "context")}
            fields.update({"classification": c["classification"], "reason": c["reason"]})
            fields.update({"claim_type": c["claim_type"], "target": c["target"]})
            fields["verification_types"] = normalize_types(c.get("verification_types"), c["claim_type"])
            fields.update({"allegation": c.get("allegation") is True, "start_seconds": c.get("start_seconds") if type(c.get("start_seconds")) is int else None, "end_seconds": c.get("end_seconds") if type(c.get("end_seconds")) is int else None})
            screenings.append(fields)
        people = result.get("people", [])
        if not isinstance(people, list) or len(people) > 20 or any(not isinstance(p, dict) for p in people):
            raise ValueError("人物歸屬必須是至多20項的陣列")
        for p in people:
            if not isinstance(p.get("name"), str) or not isinstance(p.get("quote"), str) or not 0 < len(p["quote"]) <= 120 or p.get("scope") not in ("headline", "reporter"):
                raise ValueError("人物歸屬格式或節錄無效")
        return {"screenings": screenings, "people": [{k: p[k] for k in ("name", "quote", "scope")} for p in people], "video_accessible": result.get("video_accessible") is True}
    if agent == "polarization":
        return {k: result.get(k) if isinstance(result.get(k), list) else [] for k in ("headline", "reporter", "limitations")}
    status = result.get("status")
    if status not in STATUSES:
        raise ValueError("無效查核分類")
    clean = {"status": status, "analysis": text(result.get("analysis")), "summary": text(result.get("summary")), "evidence_ids": strings(result.get("evidence_ids")), "unresolved_disagreements": strings(result.get("unresolved_disagreements")), "limitations": strings(result.get("limitations"))}
    proposals = result.get("candidate_evidence")
    clean["candidate_evidence"] = [{k: text(e.get(k), 2000 if k == "url" else 400) for k in ("url", "quote", "reason")} for e in proposals[:6] if isinstance(e, dict)] if isinstance(proposals, list) else []
    reasoning = result.get("reasoning")
    clean["reasoning"] = [{"statement": text(r.get("statement"), 500), "evidence_ids": strings(r.get("evidence_ids"))} for r in reasoning[:12] if isinstance(r, dict)] if isinstance(reasoning, list) else []
    comparison = result.get("history_comparison")
    if isinstance(comparison, dict):
        clean["history_comparison"] = {"past_statement_evidence_ids": strings(comparison.get("past_statement_evidence_ids")), "comparison_reason": text(comparison.get("comparison_reason")), "coverage_limits": text(comparison.get("coverage_limits"), 500)}
    clean["verification_reviews"] = clean_reviews(result.get("verification_reviews"))
    return clean


class Gemini:
    def __init__(self, db, client, cfg, key=None):
        self.db, self.client, self.cfg = db, client, cfg
        self.key = key if key is not None else os.getenv("GEMINI_API_KEY", "")
        self.calls = 0

    def generate(self, task_key, agent, round_no, template, payload, claim_id=None, video_url=None):
        system = prompt_file("common") + "\n" + (ROOT / "CHARTER.md").read_text(encoding="utf-8") + "\n" + template
        prompt = jdump(payload)
        key = digest(task_key + self.cfg["ai"]["model"] + system + prompt)
        cached = self.db.execute("SELECT output FROM agent_runs WHERE task_key=?", (key,)).fetchone()
        if cached:
            return json.loads(cached[0])
        if not self.key:
            raise Deferred("GEMINI_API_KEY 尚未設定")
        if not self.cfg["publication"]["enabled"]:
            raise Deferred("緊急停止：不執行新 AI 發布工作")
        blocked = meta(self.db, "ai_blocked_until")
        if blocked and datetime.fromisoformat(blocked) > datetime.now(timezone.utc):
            raise Deferred("API 冷卻中，工作已保留")
        ai = self.cfg["ai"]
        # Worst-case UTF-8 bytes bound input tokens conservatively; video reserves the daily budget.
        reserve = len((system + prompt).encode("utf-8")) + ai["max_output_tokens"]
        if video_url:
            reserve += ai["max_video_minutes"] * 60 * 350
        parts = [{"text": prompt}]
        if video_url:
            parts.append({"fileData": {"fileUri": video_url, "mimeType": "video/mp4"}, "videoMetadata": {"startOffset": "0s", "endOffset": f"{ai['max_video_minutes'] * 60}s"}})
        body = {"systemInstruction": {"parts": [{"text": system}]}, "contents": [{"role": "user", "parts": parts}], "generationConfig": {"responseMimeType": "application/json", "maxOutputTokens": ai["max_output_tokens"]}}
        started = now()
        for attempt in range(ai["retry_attempts"] + 1):
            if self.calls >= ai["max_calls_per_run"]:
                raise Deferred("本輪 API 呼叫上限已達；已完成步驟保存，下輪續跑")
            day = quota_day()
            self.db.execute("INSERT OR IGNORE INTO usage(day) VALUES(?)", (day,))
            usage = self.db.execute("SELECT * FROM usage WHERE day=?", (day,)).fetchone()
            if usage["requests"] >= ai["daily_request_limit"] or usage["tokens"] + usage["reserved_tokens"] + reserve > ai["daily_token_limit"]:
                raise Deferred("本地每日請求／Token 上限已達；佇列保留")
            last = meta(self.db, "last_api_attempt")
            if last:
                wait = 60 / ai["requests_per_minute"] - (datetime.now(timezone.utc) - datetime.fromisoformat(last)).total_seconds()
                if wait > 0:
                    time.sleep(min(wait, 60))
            # Commit before network I/O; crashes cannot reset the quota counter.
            self.db.execute("UPDATE usage SET requests=requests+1,reserved_tokens=reserved_tokens+? WHERE day=?", (reserve, day))
            attempt_id = self.db.execute("INSERT INTO api_attempts(task_key,agent,round,model,template,input_hash,prompt,state,started_at,reserved_tokens) VALUES(?,?,?,?,?,?,?,'started',?,?)", (key, agent, round_no, ai["model"], template, digest(prompt), prompt, now(), reserve)).lastrowid
            self.db.commit()
            self.calls += 1
            setmeta(self.db, "last_api_attempt", now())
            try:
                raw, _ = self.client.request(f"https://generativelanguage.googleapis.com/v1beta/models/{ai['model']}:generateContent", data=jdump(body).encode(), headers={"Content-Type": "application/json", "x-goog-api-key": self.key}, api=True)
                self.db.execute("UPDATE api_attempts SET response=?,state='received',finished_at=? WHERE id=?", (raw, now(), attempt_id))
                self.db.commit()
                response = json.loads(raw)
                candidate = response.get("candidates", [{}])[0]
                if candidate.get("finishReason") != "STOP":
                    raise Deferred("模型拒答、截斷或未正常完成；保留待查核", reduce_batch=agent == "backfill")
                text = "".join(p.get("text", "") for p in candidate.get("content", {}).get("parts", []) if not p.get("thought"))
                result = validated_output(json.loads(text), agent)
                tokens = int(response.get("usageMetadata", {}).get("totalTokenCount", reserve))
                self.db.execute("UPDATE usage SET tokens=tokens+?,reserved_tokens=reserved_tokens-? WHERE day=?", (tokens, reserve, day))
                self.db.execute("INSERT INTO agent_runs(task_key,claim_id,agent,round,model,model_version,template,input_hash,prompt,output,raw_response,tokens,started_at,finished_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (key, claim_id, agent, round_no, ai["model"], response.get("modelVersion", ai["model"]), template, digest(prompt), prompt, jdump(result), raw, tokens, started, now()))
                self.db.commit()
                self.db.execute("UPDATE api_attempts SET state='accepted' WHERE id=?", (attempt_id,))
                self.db.commit()
                return result
            except urllib.error.HTTPError as exc:
                self.db.execute("UPDATE api_attempts SET state=?,finished_at=? WHERE id=?", (f"HTTP {exc.code}", now(), attempt_id))
                self.db.commit()
                # Keep reservation on failures: the server may already have consumed tokens.
                if exc.code == 429:
                    setmeta(self.db, "ai_blocked_until", (datetime.now(timezone.utc) + timedelta(hours=ai["daily_429_cooldown_hours"])).isoformat())
                    raise Deferred("Gemini 429：停止 AI 工作並保留佇列") from exc
                if exc.code in (500, 502, 503, 504) and attempt < ai["retry_attempts"]:
                    time.sleep(min(2 ** (attempt + 1), 8))
                    continue
                raise Deferred(f"Gemini HTTP {exc.code}；無自動付費或模型切換") from exc
            except (NetworkError, ValueError, KeyError, IndexError) as exc:
                self.db.execute("UPDATE api_attempts SET state=?,finished_at=? WHERE id=?", (type(exc).__name__, now(), attempt_id))
                self.db.commit()
                if isinstance(exc, NetworkError) and attempt < ai["retry_attempts"]:
                    time.sleep(2 ** (attempt + 1))
                    continue
                raise Deferred(f"Gemini {type(exc).__name__}；輸出未採用", reduce_batch=agent == "backfill" and isinstance(exc, (ValueError, KeyError, IndexError))) from exc
            except Deferred:
                self.db.execute("UPDATE api_attempts SET state='not_accepted',finished_at=? WHERE id=?", (now(), attempt_id))
                self.db.commit()
                raise
        raise Deferred("重試已耗盡")


def extract_claims(db, provider, article, version, cfg):
    video = article["kind"] == "youtube"
    payload = {"title": article["title"], "body": version["body"][:12000], "url": article["url"], "date": article["published_at"], "max_claims": cfg["ai"]["max_claims_per_article"], "max_screenings": cfg["screening"]["max_items_per_article"], "rescreen_nonce": meta(db, "rescreen_nonce:" + article["id"]), "content_status": "no transcript; AI video timestamps approximate" if video else "news text; not confirmed original speech"}
    payload["observation_id"] = db.execute("SELECT max(id) FROM observations WHERE article_id=?", (article["id"],)).fetchone()[0]
    payload["source_kind"] = article["content_kind"]
    payload["availability"] = article["availability"]
    result = provider.generate("extract:" + CLASSIFIER_VERSION + article["id"] + version["hash"], "extract", 0, prompt_file("extract"), payload, video_url=article["url"] if video and cfg["ai"]["youtube_video_enabled"] else None)
    try:
        result = validated_output(result, "extract")
        if len(result["screenings"]) > cfg["screening"]["max_items_per_article"]:
            raise ValueError("初篩數量超過本篇上限；不以截斷資料宣稱完成")
        if sum(c["classification"] == "requires_check" for c in result["screenings"]) > cfg["ai"]["max_claims_per_article"]:
            raise ValueError("事實主張超過本篇上限；保留待處理，不靜默截斷")
        prepared = [(c, record_screening(db, article, version, c, cfg)) for c in result["screenings"]]
        mentions = prepare_mentions(result["people"], article, version)
    except ValueError as exc:
        raise Deferred(str(exc)) from exc
    input_hash = digest(jdump([payload, result, CLASSIFIER_VERSION, cfg["ai"]["model"]]))
    with db:
        db.execute("INSERT OR IGNORE INTO screening_batches(article_id,version_hash,input_hash,classifier_version,model,created_at) VALUES(?,?,?,?,?,?)", (article["id"], version["hash"], input_hash, CLASSIFIER_VERSION, cfg["ai"]["model"], now()))
        batch_id = db.execute("SELECT id FROM screening_batches WHERE article_id=? AND version_hash=? AND input_hash=?", (article["id"], version["hash"], input_hash)).fetchone()[0]
        for position, (c, screen) in enumerate(prepared):
            cid = screen["claim_id"]
            if cid:
                db.execute("INSERT OR IGNORE INTO claims(id,text,speaker,scope,context_key,status,created_at,updated_at) VALUES(?,?,?,?,?,'尚未查核',?,?)", (cid, screen["text"], screen["speaker"], screen["scope"], screen["context_key"], now(), now()))
                context = {"excerpt": normalize(c.get("context"))[:240], "allegation": c["allegation"], "timestamp_source": None}
                db.execute("INSERT OR IGNORE INTO occurrences VALUES(?,?,?,?,?,?,?,?)", (cid, article["id"], version["hash"], screen["excerpt"], jdump(context), None, None, screen["excerpt_verified"]))
                if screen["classification"] == "requires_check" and db.execute("SELECT 1 FROM checks WHERE claim_id=?", (cid,)).fetchone():
                    db.execute("UPDATE claims SET recheck=1,status='尚未查核',updated_at=? WHERE id=?", (now(), cid))
                    db.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", ("recheck_nonce:" + cid, "screening-batch:" + str(batch_id)))
            db.execute("INSERT OR IGNORE INTO screenings(batch_id,position,classification,model_classification,reason,excerpt,excerpt_verified,scope,text,claim_id,reused_check_id,claim_type,target,verification_types,speaker) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (batch_id, position, screen["classification"], screen["model_classification"], screen["reason"], screen["excerpt"], screen["excerpt_verified"], screen["scope"], screen["text"], cid, screen["reused_check_id"], screen["claim_type"], screen["target"], jdump(screen["verification_types"]), screen["speaker"]))
        db.executemany("INSERT OR IGNORE INTO person_mentions VALUES(?,?,?,?,?,?,?)", mentions)
        db.execute("UPDATE articles SET extraction_state='done' WHERE id=?", (article["id"],))


AGENT_FORMAT = '''輸出 JSON：{"status":"分類","analysis":"證據及限制","candidate_evidence":[{"url":"HTTPS原始文件","quote":"至多120字逐字引文","reason":"與主張的關聯"}],"evidence_ids":["已驗證ID"],"unresolved_disagreements":["分歧"],"limitations":["限制"]}。'''


def verify_evidence(db, client, cfg, claim_id, candidates):
    seen = set()
    for e in candidates:
        if not isinstance(e, dict):
            continue
        url, quote = e.get("url", ""), normalize(e.get("quote"))
        if not isinstance(url, str) or url in seen or len(seen) >= cfg["ai"]["max_evidence_urls"]:
            continue
        seen.add(url)
        if not quote or len(quote) > 120 or not url.startswith("https://"):
            continue
        eid = digest(claim_id + url + quote)[:24]
        try:
            doc = parse_article(client.page(url))
            body = normalize(doc["body"])
            verified = bool(body and quote in body[:cfg["evidence"]["max_chars_per_document"]])
            host = urllib.parse.urlsplit(url).hostname or ""
            primary = any(host == d or host.endswith("." + d) for d in cfg["evidence"]["primary_domains"])
            db.execute("INSERT OR REPLACE INTO evidence VALUES(?,?,?,?,?,?,?,?,?,?,?)", (eid, claim_id, url, doc["title"][:300], quote, digest(body), now(), doc["published_at"], int(primary), int(verified), "已逐字核對，仍須判斷是否支持主張" if verified else "擷取失敗或找不到逐字引文"))
            db.commit()
        except (NetworkError, urllib.error.HTTPError, ValueError) as exc:
            db.execute("UPDATE evidence SET quote_verified=0,reason=?,fetched_at=? WHERE id=?", ("重新取得來源失敗，不能沿用舊驗證狀態", now(), eid))
            db.commit()
            health(db, "evidence", "verification", False, f"{digest(url)[:16]}: {type(exc).__name__}")


def evidence_for(db, claim_id):
    return [{**r, "verified": bool(r["quote_verified"])} for r in rows(db, "SELECT * FROM evidence WHERE claim_id=?", (claim_id,))]


def publish_gate(claim, occurrences, evidence, final, second, focus=None, verification_types=None):
    result = dict(final)
    reasons = []
    proposed = final.get("status")
    if proposed not in STATUSES or proposed == "尚未查核":
        reasons.append("模型未產生有效查核結論")
    selected = final.get("evidence_ids", [])
    lookup = {e["id"]: e for e in evidence if e["quote_verified"]}
    nonfact = proposed == "非可驗證事實主張"
    if nonfact:
        pass  # A classification as opinion does not assert the factual truth of a proposition.
    elif not isinstance(selected, list) or not selected or any(i not in lookup for i in selected if isinstance(i, str)) or any(not isinstance(i, str) for i in selected):
        reasons.append("結論缺乏完整、可逐字核對的證據鏈")
    elif not any(lookup[i]["primary_source"] for i in selected):
        reasons.append("缺乏已核對的第一手官方文件；MVP 採保守未定狀態")
    if not any(o["original_confirmed"] for o in occurrences):
        reasons.append("未確認對應新聞文字或原始發言；AI 影音節錄尚未獨立核實")
    if any(json.loads(o["context"]).get("allegation") for o in occurrences) or re.search(r"貪污|犯罪|收賄|叛國|洗錢|圖利|定罪", claim["text"]):
        reasons.append("涉及犯罪指控，系統不得生成定罪式結論")
    if not isinstance(final.get("summary"), str) or not final["summary"].strip():
        reasons.append("結論缺少明確理由")
    types = list(dict.fromkeys(required_types(focus or []) + normalize_types(verification_types or [])))
    result["required_verification_types"] = types
    result["verification_reviews"] = clean_reviews(final.get("verification_reviews"))
    if proposed not in ("證據不足，無法判定", "尚未查核", "非可驗證事實主張"):
        reasons.extend(review_gate(types, evidence, selected, final.get("verification_reviews")))
    if any(s["claim_type"] == "past_statement_clarification" for s in (focus or [])):
        comparison = final.get("history_comparison", {})
        historical_ids = comparison.get("past_statement_evidence_ids", []) if isinstance(comparison, dict) else []
        if not isinstance(historical_ids, list) or not historical_ids or not isinstance(selected, list) or any(not isinstance(i, str) or i not in lookup or i not in selected for i in historical_ids):
            reasons.append("澄清尚缺可核對的歷史原話證據，不能只憑當前澄清或搜尋不到紀錄下結論")
        if not isinstance(comparison, dict) or not comparison.get("comparison_reason") or not comparison.get("coverage_limits"):
            reasons.append("澄清缺少歷史說法比對理由或查證範圍限制")
    unresolved = []
    for report in [*second, final]:
        ds = report.get("unresolved_disagreements", [])
        if isinstance(ds, list):
            unresolved.extend(str(d)[:400] for d in ds if d)
    result["unresolved_disagreements"] = list(dict.fromkeys(unresolved))
    if reasons:
        result["status"] = "證據不足，無法判定"
    elif unresolved:
        result["status"] = "證據存在衝突"
    else:
        result["status"] = proposed
    # A suppressed definitive claim must not survive inside a confident public summary.
    result["model_proposal"] = proposed
    result["publication_gate"] = reasons
    result["summary"] = "；".join(reasons) if reasons else ("證據存在未解決分歧：" + "；".join(unresolved))[:1400] if unresolved else str(final.get("summary", ""))[:1400]
    return result


def check_claim(db, provider, client, cfg, claim):
    if not db.execute("SELECT 1 FROM claims WHERE id=? AND (status='尚未查核' OR recheck=1) AND " + eligible_claims_sql(), (claim["id"],)).fetchone():
        return
    occurrences = rows(db, "SELECT o.*,a.url,a.title,a.published_at,a.availability FROM occurrences o JOIN articles a ON a.id=o.article_id WHERE o.claim_id=? ORDER BY o.article_id", (claim["id"],))
    # Only occurrences tied to current content can support a new conclusion.
    current = [o for o in occurrences if db.execute("SELECT current_hash FROM articles WHERE id=?", (o["article_id"],)).fetchone()[0] == o["version_hash"] and o["availability"] == "available"]
    fingerprint = digest(jdump([[o["article_id"], o["version_hash"]] for o in current]) + str(claim["recheck"]) + meta(db, "recheck_nonce:" + claim["id"]) + cfg["ai"]["model"] + digest("".join(prompt_file(n) for n in ["common", "A", "B", "C", "D", "E", "F", "round2", "synthesis", "verification-types"])))
    if db.execute("SELECT 1 FROM checks WHERE claim_id=? AND fingerprint=?", (claim["id"], fingerprint)).fetchone():
        return
    base = {"claim": {k: claim[k] for k in ("id", "text", "speaker", "scope", "context_key")}, "occurrences": current, "evidence_catalog": cfg["evidence"]["catalog_urls"], "note": "沒有付費搜尋工具；請只提候選網址，不能憑記憶宣稱已驗證"}
    focus_records = public_screenings_for_claim(db, claim["id"])
    base["screening_focus"] = [{"claim_type": s["claim_type"], "target": s["target"]} for s in focus_records]
    aspects = required_types(focus_records)
    base["verification_requirements"] = requirements(aspects)
    first = []
    for agent in "ABCDEF":
        # Each first-round call receives exactly the same input, never earlier agents' answers.
        first.append(provider.generate(claim["id"] + fingerprint + ":1:" + agent, agent, 1, prompt_file(agent) + "\n" + prompt_file("verification-types") + "\n" + AGENT_FORMAT, base, claim["id"]))
    candidate_groups = [r.get("candidate_evidence", []) if isinstance(r.get("candidate_evidence"), list) else [] for r in first]
    # Round robin avoids spending the whole retrieval cap on the support agent's URLs.
    candidates = [e for group in zip_longest(*candidate_groups) for e in group if isinstance(e, dict)]
    fetch_key = "evidence_checked:" + claim["id"] + fingerprint
    if not meta(db, fetch_key):
        verify_evidence(db, client, cfg, claim["id"], candidates)
        setmeta(db, fetch_key, now())
    evidence = evidence_for(db, claim["id"])
    second = []
    for agent in "ABCDEF":
        second.append(provider.generate(claim["id"] + fingerprint + ":2:" + agent, agent, 2, prompt_file(agent) + "\n" + prompt_file("round2") + "\n" + prompt_file("verification-types") + "\n" + AGENT_FORMAT, {**base, "round1": dict(zip("ABCDEF", first)), "evidence": evidence}, claim["id"]))
    final = provider.generate(claim["id"] + fingerprint + ":synthesis", "synthesis", 3, prompt_file("synthesis") + "\n" + prompt_file("verification-types"), {**base, "round1": dict(zip("ABCDEF", first)), "round2": dict(zip("ABCDEF", second)), "evidence": evidence}, claim["id"])
    gated = publish_gate(claim, current, evidence, final, second, base["screening_focus"], aspects)
    gated["evidence_snapshot"] = evidence
    gated["source_versions"] = [{"article_id": o["article_id"], "hash": o["version_hash"]} for o in current]
    db.execute("INSERT OR IGNORE INTO checks(claim_id,fingerprint,status,summary,payload,created_at) VALUES(?,?,?,?,?,?)", (claim["id"], fingerprint, gated["status"], gated["summary"], jdump(gated), now()))
    previous = db.execute("SELECT status FROM checks WHERE claim_id=? ORDER BY id DESC LIMIT 1 OFFSET 1", (claim["id"],)).fetchone()
    if previous:
        db.execute("INSERT INTO corrections(claim_id,old_status,new_status,reason,created_at) VALUES(?,?,?,?,?)", (claim["id"], previous[0], gated["status"], "來源版本變動、新證據或重新查核；保留所有歷史", now()))
    db.execute("UPDATE claims SET status=?,summary=?,updated_at=?,recheck=0 WHERE id=?", (gated["status"], gated["summary"], now(), claim["id"]))
    db.commit()


def analyze_polarization(db, provider, article, version):
    payload = {"headline": article["title"], "reporter": version["body"][:8000] if article["kind"] == "news" else "", "original": None}
    result = provider.generate("polarization:" + article["id"] + version["hash"], "polarization", 0, prompt_file("polarization"), payload)
    cleaned = {"original": None, "limitations": result.get("limitations", [])}
    for scope in ("headline", "reporter"):
        cleaned[scope] = []
        items = result.get(scope, [])
        if not isinstance(items, list):
            continue
        for item in items[:10]:
            if isinstance(item, dict) and item.get("quote") and len(str(item["quote"])) <= 120 and item["quote"] in payload[scope]:
                cleaned[scope].append({k: str(item.get(k, ""))[:500] for k in ("feature", "quote", "explanation", "alternative", "limitations")})
    db.execute("INSERT OR REPLACE INTO polarization VALUES(?,?,?,?)", (article["id"], version["hash"], jdump(cleaned), now()))
    db.commit()


def run_ai(db, client, cfg, backfill_only=False):
    provider = Gemini(db, client, cfg)
    if not provider.key:
        setmeta(db, "ai_state", "待設定 GEMINI_API_KEY；沒有生成查核結果")
        return
    try:
        from .backfill import process_backfill, progress
        if progress(db)["remaining"]:
            process_backfill(db, provider, cfg)
            if progress(db)["remaining"]:
                setmeta(db, "ai_state", "歷史人物補處理進行中；本輪批次已保存，下輪續跑")
                return
        if backfill_only:
            setmeta(db, "ai_state", "本輪歷史人物補處理完成；請查看補處理進度與待查核佇列")
            return
        eligible = eligible_claims_sql()
        pending = db.execute("SELECT count(*) FROM claims WHERE (status='尚未查核' OR recheck=1) AND " + eligible).fetchone()[0]
        extraction_candidates = rows(db, "SELECT * FROM articles a WHERE extraction_state='pending' AND availability='available' AND (?=0 OR (SELECT count(*) FROM observations o WHERE o.article_id=a.id)>1) ORDER BY (SELECT count(*) FROM observations o WHERE o.article_id=a.id) DESC,first_seen,id LIMIT ?", (pending, cfg["ai"]["max_documents_per_run"]))
        for article in extraction_candidates:
            version = dict(db.execute("SELECT * FROM versions WHERE article_id=? AND hash=?", (article["id"], article["current_hash"])).fetchone())
            extract_claims(db, provider, article, version, cfg)
        for claim in pending_claims(db, cfg["ai"]["max_claims_per_run"]):
            check_claim(db, provider, client, cfg, claim)
        for article in rows(db, "SELECT a.* FROM articles a WHERE a.extraction_state='done' AND NOT EXISTS(SELECT 1 FROM polarization p WHERE p.article_id=a.id AND p.version_hash=a.current_hash) ORDER BY a.first_seen LIMIT 1"):
            version = dict(db.execute("SELECT * FROM versions WHERE article_id=? AND hash=?", (article["id"], article["current_hash"])).fetchone())
            analyze_polarization(db, provider, article, version)
        setmeta(db, "ai_state", "本輪完成；數量依每日限額與待處理佇列")
    except Deferred as exc:
        setmeta(db, "ai_state", str(exc))
        health(db, "gemini", "ai", False, str(exc))
