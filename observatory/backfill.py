"""Version-bound historical person attribution and conservative article triage."""
import json
import re
from datetime import datetime
from zoneinfo import ZoneInfo
from .core import ROOT, digest, jdump, meta, normalize, now, quota_day, rows, setmeta
from .people import person_name, prepare_mentions
from .screening import public_screenings

CLASSES = {"routine_report", "non_factual", "requires_check", "needs_context"}
LABELS = {"routine_report": "一般報導，僅歸檔", "non_factual": "非事實主張，僅歸檔",
          "requires_check": "需查核，保留主張擷取", "needs_context": "需補充脈絡"}


def request_backfill(db):
    """Take one fixed snapshot before collection; never grow/reset it on retries."""
    if meta(db, "historical_backfill_started"):
        return
    ready = {s["article_id"] for s in public_screenings(db) if s["is_current"] and s["classifier_version"] == "screening-v4"}
    with db:
        for article in rows(db, "SELECT * FROM articles ORDER BY first_seen,id"):
            state = "unavailable" if article["availability"] != "available" else "done" if article["id"] in ready else "pending"
            db.execute("INSERT OR IGNORE INTO historical_backfill(article_id,version_hash,state,updated_at) VALUES(?,?,?,?)", (article["id"], article["current_hash"], state, now()))
        db.execute("INSERT INTO meta VALUES('historical_backfill_started',?)", (now(),))


def progress(db):
    counts = {r["state"]: r["n"] for r in rows(db, "SELECT state,count(*) n FROM historical_backfill GROUP BY state")}
    return {"started_at": meta(db, "historical_backfill_started"), "total": sum(counts.values()),
            "completed": counts.get("done", 0), "remaining": counts.get("pending", 0),
            "needs_review": counts.get("needs_review", 0), "unavailable": counts.get("unavailable", 0),
            "note": "歷史人物歸屬與新聞級分流；需要查核者仍須完成主張擷取及證據分析。依既有免費額度與排程續跑。"}


def public_triage(db):
    # Repair the previous scope-shadowing bug by appending a corrected record;
    # keep the original triage row and classification history intact.
    candidates = rows(db, """SELECT t.*,a.title FROM article_triage t JOIN articles a ON a.id=t.article_id
        WHERE t.version_hash=a.current_hash AND t.scope!='headline'
        AND t.reason LIKE '%以下節錄改用實際標題%'
        AND t.id=(SELECT max(n.id) FROM article_triage n WHERE n.article_id=t.article_id AND n.version_hash=t.version_hash)""")
    with db:
        for record in candidates:
            if record["excerpt"] != normalize(record["title"])[:120]:
                continue
            db.execute("INSERT OR IGNORE INTO article_triage(article_id,version_hash,classification,model_classification,reason,excerpt,scope,model,input_hash,created_at) VALUES(?,?,?,?,?,?,'headline',?,?,?)",
                       (record["article_id"], record["version_hash"], record["classification"], record["model_classification"], record["reason"], record["excerpt"], record["model"], digest("repair-headline-scope:" + record["input_hash"]), now()))
    result = rows(db, """SELECT t.* FROM article_triage t JOIN articles a ON a.id=t.article_id
        WHERE t.version_hash=a.current_hash AND a.availability='available'
        AND t.id=(SELECT max(n.id) FROM article_triage n WHERE n.article_id=t.article_id AND n.version_hash=t.version_hash)
        ORDER BY t.id DESC""")
    for record in result:
        record["classification_label"] = LABELS[record["classification"]]
    return result


def clean_batch(result):
    if isinstance(result, list):
        result = {"articles": result}
    elif isinstance(result, dict) and "articles" not in result and isinstance(result.get("results"), list):
        result = {"articles": result["results"]}
    if not isinstance(result, dict) or not isinstance(result.get("articles"), list) or not 0 < len(result["articles"]) <= 10:
        raise ValueError("歷史補處理必須提供1至10篇文章結果")
    cleaned = []
    for item in result["articles"]:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not isinstance(item.get("version_hash"), str):
            raise ValueError("歷史文章識別碼格式錯誤")
        if item.get("classification") not in tuple(CLASSES) or item.get("scope") not in ("headline", "reporter"):
            raise ValueError("歷史分流分類或來源範圍錯誤")
        if not isinstance(item.get("reason"), str) or not 0 < len(item["reason"].strip()) <= 400 or not isinstance(item.get("quote"), str) or not 0 < len(item["quote"]) <= 120:
            raise ValueError("歷史分流理由或節錄錯誤")
        people = item.get("people")
        if not isinstance(people, list) or len(people) > 20 or any(not isinstance(p, dict) for p in people):
            raise ValueError("歷史人物歸屬須為至多20人的陣列")
        for p in people:
            if not isinstance(p.get("name"), str) or not isinstance(p.get("quote"), str) or not 0 < len(p["quote"]) <= 120 or p.get("scope") not in ("headline", "reporter"):
                raise ValueError("歷史人物歸屬缺少姓名或節錄")
        cleaned.append({**{k: item[k] for k in ("id", "version_hash", "classification", "reason", "quote", "scope")},
                        "people": [{k: p[k] for k in ("name", "quote", "scope")} for p in people]})
    return {"articles": cleaned}


def next_batch(db, cfg):
    settings = cfg["backfill"]
    batch, chars = [], 0
    max_articles = min(settings["max_articles_per_batch"], int(meta(db, "backfill_batch_size", "10")))
    usage = db.execute("SELECT tokens,reserved_tokens FROM usage WHERE day=?", (quota_day(),)).fetchone()
    available = cfg["ai"]["daily_token_limit"] - (usage["tokens"] + usage["reserved_tokens"] if usage else 0)
    system = (ROOT / "prompts/common.md").read_text(encoding="utf-8") + "\n" + (ROOT / "CHARTER.md").read_text(encoding="utf-8") + "\n" + (ROOT / "prompts/backfill.md").read_text(encoding="utf-8")
    overhead = len(system.encode("utf-8")) + cfg["ai"]["max_output_tokens"]
    for article in rows(db, """SELECT a.*,q.attempts FROM historical_backfill q JOIN articles a ON a.id=q.article_id
            WHERE q.state='pending' ORDER BY a.first_seen,a.id"""):
        if article["availability"] != "available":
            db.execute("UPDATE historical_backfill SET state='unavailable',updated_at=? WHERE article_id=?", (now(), article["id"]))
            continue
        version = db.execute("SELECT * FROM versions WHERE article_id=? AND hash=?", (article["id"], article["current_hash"])).fetchone()
        if not version:
            raise ValueError("歷史文章缺少現行來源版本")
        body = version["body"][:settings["max_body_chars"]]
        title = article["title"][:400]
        size = len(body) + len(title)
        if batch and (chars + size > settings["max_batch_chars"] or len(batch) >= max_articles):
            break
        complete = article["kind"] == "news" and article["content_kind"] == "full_article" and bool(body) and len(body) == len(version["body"]) and title == article["title"]
        entry = {"article": article, "version": dict(version), "input": {
            "id": article["id"], "version_hash": article["current_hash"], "title": title, "body": body,
            "complete_text": complete, "date": article["published_at"], "retry": article["attempts"]}}
        reserve = overhead + len(jdump({"articles": [b["input"] for b in batch] + [entry["input"]]}).encode("utf-8"))
        if reserve > available:
            # A smaller complete article may fit; do not truncate sources merely
            # to increase archival counts, and never relax the daily guard.
            continue
        batch.append(entry)
        chars += size
    db.commit()
    return batch


def prepare_batch(db, batch, result, cfg):
    items = clean_batch(result)["articles"]
    expected = {b["article"]["id"]: b for b in batch}
    if len(items) != len(expected) or {i["id"] for i in items} != set(expected):
        raise ValueError("歷史分流缺篇、重複或混入其他文章")
    factual = {s["article_id"] for s in public_screenings(db) if s["is_current"] and s["classification"] in {"requires_check", "reused"}}
    prepared = []
    for item in items:
        source = expected[item["id"]]
        article, version = source["article"], source["version"]
        if item["version_hash"] != version["hash"]:
            raise ValueError("歷史分流來源版本不符")
        quote = normalize(item["quote"])
        text = source["input"]["title"] if item["scope"] == "headline" else source["input"]["body"]
        quote_valid = quote in normalize(text)
        scope = item["scope"]
        if not quote_valid:
            # A bad model quote cannot certify archival eligibility. Preserve
            # literal source context and independently verified people instead.
            scope, quote = "headline", normalize(source["input"]["title"])[:120]
        # Name discovery and article triage are independent. Ignore non-person
        # candidates; build literal proof locally when the proposed quote fails.
        valid_people, mentions, issues = [], [], 0
        supplied_article = {**article, "title": source["input"]["title"]}
        supplied_version = {**version, "body": source["input"]["body"]}
        for person in item["people"]:
            name = person_name(person["name"])
            if not name:
                continue
            try:
                proof = prepare_mentions([person], supplied_article, supplied_version)
                valid = person
            except ValueError:
                valid = None
                for person_scope, person_text in (("headline", source["input"]["title"]), ("reporter", source["input"]["body"])):
                    person_text = normalize(person_text)
                    pattern = re.escape(name)
                    if name.isascii():
                        pattern = r"(?<![A-Za-z])" + pattern + r"(?![A-Za-z])"
                    match = re.search(pattern, person_text)
                    if match:
                        position = match.start()
                        start = max(0, position - 25)
                        valid = {"name": name, "scope": person_scope, "quote": person_text[start:start + max(80, len(name) + 25)]}
                        break
                if valid is None:
                    issues += 1
                    continue
                proof = prepare_mentions([valid], supplied_article, supplied_version)
            valid_people.append(valid)
            mentions.extend(proof)
        decision, reason = item["classification"], normalize(item["reason"])
        if not quote_valid:
            decision, reason = "needs_context", "模型的新聞級節錄未逐字符合來源，保留人物歸屬並待補脈絡；以下節錄改用實際標題。模型分流理由：" + reason
        if issues:
            reason += f"；{issues}筆人物候選未通過來源核對，未建立歸屬。"
        if article["id"] in factual:
            decision, reason = "requires_check", "既有現行初篩含待查事實，保留原查核流程。模型分流理由：" + reason
        elif not source["input"]["complete_text"] and decision in {"routine_report", "non_factual"}:
            decision, reason = "needs_context", "來源非完整新聞文字或本輪輸入已截斷，不直接歸檔。模型分流理由：" + reason
        prepared.append((source, {**item, "people": valid_people, "classification": decision, "model_classification": item["classification"], "reason": reason, "quote": quote, "scope": scope}, mentions))
    return prepared


def apply_prepared(db, prepared, payload, cfg):
    from .ai import extract_claims
    for source, item, mentions in prepared:
        article, version = source["article"], source["version"]
        decision = item["classification"]
        if decision in {"routine_report", "non_factual"}:
            candidate = {"classification": decision, "claim_type": "routine_information" if decision == "routine_report" else "opinion",
                         "target": "", "speaker": "未確認", "verification_types": [], "reason": item["reason"],
                         "quote": item["quote"], "text": item["quote"], "scope": item["scope"], "context_key": "不適用"}
            class PreparedProvider:
                def generate(self, *args, **kwargs):
                    return {"screenings": [candidate], "people": item["people"]}
            extract_claims(db, PreparedProvider(), article, version, cfg)
        with db:
            db.executemany("INSERT OR IGNORE INTO person_mentions VALUES(?,?,?,?,?,?,?)", mentions)
            db.execute("INSERT OR IGNORE INTO article_triage(article_id,version_hash,classification,model_classification,reason,excerpt,scope,model,input_hash,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                       (article["id"], version["hash"], decision, item["model_classification"], item["reason"], item["quote"], item["scope"], cfg["ai"]["model"], digest(jdump([payload, item])), now()))
            db.execute("UPDATE historical_backfill SET state='done',version_hash=?,updated_at=? WHERE article_id=?", (version["hash"], now(), article["id"]))


def recover_received(db, cfg):
    """Revalidate already received JSON locally, without another API request."""
    diagnostics = []
    for attempt in rows(db, "SELECT * FROM api_attempts WHERE agent='backfill' AND state IN ('ValueError','accepted') AND response!='' ORDER BY id"):
        try:
            response = json.loads(attempt["response"])
            candidate = response.get("candidates", [{}])[0]
            if candidate.get("finishReason") != "STOP":
                continue
            result = clean_batch(json.loads("".join(p.get("text", "") for p in candidate.get("content", {}).get("parts", []) if not p.get("thought"))))
            payload = json.loads(attempt["prompt"])
            batch = []
            for item in payload["articles"]:
                article = db.execute("SELECT * FROM articles WHERE id=? AND current_hash=? AND availability='available'", (item["id"], item["version_hash"])).fetchone()
                if not article or not db.execute("SELECT 1 FROM historical_backfill WHERE article_id=?", (item["id"],)).fetchone():
                    raise ValueError("Recovered source is no longer current")
                version = dict(db.execute("SELECT * FROM versions WHERE article_id=? AND hash=?", (item["id"], item["version_hash"])).fetchone())
                if item["title"] != article["title"][:400] or item["body"] != version["body"][:cfg["backfill"]["max_body_chars"]]:
                    raise ValueError("Recovered input differs from stored source")
                item["complete_text"] = article["kind"] == "news" and article["content_kind"] == "full_article" and bool(item["body"]) and item["body"] == version["body"] and item["title"] == article["title"]
                batch.append({"article": dict(article), "version": version, "input": item})
            prepared = prepare_batch(db, batch, result, cfg)
            prepared = [p for p in prepared if db.execute("SELECT 1 FROM historical_backfill WHERE article_id=? AND state IN ('pending','needs_review')", (p[0]["article"]["id"],)).fetchone()]
            if not prepared:
                continue
        except (ValueError, TypeError, KeyError, IndexError, AttributeError) as exc:
            known = {"Recovered source is no longer current": "source_changed", "Recovered input differs from stored source": "source_changed",
                     "歷史分流來源版本不符": "version_mismatch", "歷史分流節錄未逐字存在送入模型的對應文章": "quote_mismatch",
                     "人物歸屬必須有姓名及逐字存在對應文字來源的必要節錄": "person_proof_invalid",
                     "歷史分流缺篇、重複或混入其他文章": "article_ids_mismatch"}
            diagnostics.append({"attempt": attempt["id"], "rejection": known.get(str(exc), "invalid_shape_or_response")})
            continue
        apply_prepared(db, prepared, payload, cfg)
        # Success settles this attempt exactly once, as normal accepted Gemini output does.
        system = (ROOT / "prompts/common.md").read_text(encoding="utf-8") + "\n" + (ROOT / "CHARTER.md").read_text(encoding="utf-8") + "\n" + attempt["template"]
        reserve = attempt["reserved_tokens"] or len((system + attempt["prompt"]).encode("utf-8")) + cfg["ai"]["max_output_tokens"]
        reported = response.get("usageMetadata", {}).get("totalTokenCount")
        tokens = reported if type(reported) is int and reported > 0 else reserve
        day = datetime.fromisoformat(attempt["started_at"]).astimezone(ZoneInfo("America/Los_Angeles")).date().isoformat()
        with db:
            inserted = db.execute("INSERT OR IGNORE INTO agent_runs(task_key,claim_id,agent,round,model,model_version,template,input_hash,prompt,output,raw_response,tokens,started_at,finished_at) VALUES(?,NULL,'backfill',0,?,?,?,?,?,?,?,?,?,?)",
                                 (attempt["task_key"], attempt["model"], response.get("modelVersion", attempt["model"]), attempt["template"], attempt["input_hash"], attempt["prompt"], jdump(result), attempt["response"], tokens, attempt["started_at"], attempt["finished_at"] or now())).rowcount
            if inserted:
                db.execute("UPDATE usage SET tokens=tokens+?,reserved_tokens=max(0,reserved_tokens-?) WHERE day=?", (tokens, reserve, day))
            db.execute("UPDATE api_attempts SET state='recovered' WHERE id=?", (attempt["id"],))
        diagnostics.append({"attempt": attempt["id"], "recovered": len(prepared)})
    if diagnostics:
        setmeta(db, "backfill_recovery_diagnostics", jdump(diagnostics))


def process_backfill(db, provider, cfg):
    # Lazy import keeps the provider and its existing quota/cache machinery shared.
    from .ai import Deferred
    recover_received(db, cfg)
    template = (ROOT / "prompts/backfill.md").read_text(encoding="utf-8")
    template_hash = digest(template)
    if meta(db, "backfill_template_hash") != template_hash:
        setmeta(db, "backfill_batch_size", str(cfg["backfill"]["max_articles_per_batch"]))
        setmeta(db, "backfill_template_hash", template_hash)
    recent = rows(db, "SELECT state FROM api_attempts WHERE agent='backfill' AND template=? AND state IN ('accepted','recovered','ValueError','not_accepted') ORDER BY id DESC LIMIT 3", (template,))
    if len(recent) == 3 and all(r["state"] in {"ValueError", "not_accepted"} for r in recent):
        raise Deferred("歷史補處理連續輸出未通過驗證，已停止重複請求，等待修正；原新聞保留待處理")
    for _ in range(cfg["backfill"]["max_batches_per_run"]):
        batch = next_batch(db, cfg)
        if not batch:
            if progress(db)["remaining"]:
                raise Deferred("本地每日 Token 可用額度不足以處理剩餘來源；佇列保留，下個額度日續跑")
            return
        payload = {"articles": [b["input"] for b in batch]}
        task = "historical-backfill-v1:" + digest(jdump(payload))
        try:
            result = provider.generate(task, "backfill", 0, template, payload)
        except Deferred as exc:
            if exc.reduce_batch and len(batch) > 1:
                setmeta(db, "backfill_batch_size", str(max(1, len(batch) // 2)))
                continue
            raise
        try:
            prepared = prepare_batch(db, batch, result, cfg)
        except ValueError as exc:
            with db:
                for source in batch:
                    db.execute("UPDATE historical_backfill SET attempts=attempts+1,state=CASE WHEN attempts>=2 THEN 'needs_review' ELSE 'pending' END,updated_at=? WHERE article_id=?", (now(), source["article"]["id"]))
            if len(batch) > 1:
                setmeta(db, "backfill_batch_size", str(max(1, len(batch) // 2)))
            raise Deferred(str(exc)) from exc
        apply_prepared(db, prepared, payload, cfg)
