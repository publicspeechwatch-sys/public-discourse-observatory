"""Safe operational counters only: never print model text, prompts or credentials."""
import json
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from observatory.backfill import clean_batch


def report(db):
    result = []
    for row in db.execute("SELECT id,state,response FROM api_attempts WHERE agent='backfill' ORDER BY id DESC LIMIT 6"):
        attempt_id, state, raw = row
        item = {"id": attempt_id, "state": state}
        try:
            response = json.loads(raw)
            candidate = response.get("candidates", [{}])[0]
            finish = candidate.get("finishReason")
            item["finish"] = finish if finish in {"STOP", "MAX_TOKENS", "SAFETY", "RECITATION", "OTHER"} else "OTHER_OR_MISSING"
            text = "".join(p.get("text", "") for p in candidate.get("content", {}).get("parts", []) if not p.get("thought"))
            parsed = json.loads(text)
            item["root_type"] = "array" if isinstance(parsed, list) else "object" if isinstance(parsed, dict) else "other"
            item["known_keys"] = {k: isinstance(parsed, dict) and k in parsed for k in ("articles", "results", "screenings", "people", "status")}
            item["has_articles"] = isinstance(parsed, dict) and isinstance(parsed.get("articles"), list)
            item["article_count"] = len(parsed["articles"]) if item["has_articles"] else 0
            try:
                clean_batch(parsed)
                item["shape"] = "valid"
            except ValueError:
                item["shape"] = "invalid"
                articles = parsed.get("articles", []) if isinstance(parsed, dict) else []
                item["missing_ids"] = sum(not isinstance(a, dict) or not isinstance(a.get("id"), str) or not isinstance(a.get("version_hash"), str) for a in articles) if isinstance(articles, list) else 0
                item["invalid_classes"] = sum(isinstance(a, dict) and a.get("classification") not in ("routine_report", "non_factual", "requires_check", "needs_context") for a in articles) if isinstance(articles, list) else 0
                item["invalid_people_counts"] = sum(isinstance(a, dict) and (not isinstance(a.get("people"), list) or len(a["people"]) > 20) for a in articles) if isinstance(articles, list) else 0
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            item["shape"] = "invalid_json_or_response"
        result.append(item)
    recovery = db.execute("SELECT value FROM meta WHERE key='backfill_recovery_diagnostics'").fetchone()
    return {"backfill_attempt_diagnostics": result, "recovery_diagnostics": json.loads(recovery[0]) if recovery else []}


if __name__ == "__main__":
    path = Path(sys.argv[1] if len(sys.argv) > 1 else "state/observatory.sqlite")
    if path.is_file():
        with sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True) as db:
            print(json.dumps(report(db), ensure_ascii=False))
