"""Validate deploy output: links, data integrity, no private text/credentials."""
import json
import os
import re
import sys
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

try:
    from observatory.screening import CLAIM_TYPES
    from observatory.verification import VERIFICATION_TYPES
except ModuleNotFoundError:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from observatory.screening import CLAIM_TYPES
    from observatory.verification import VERIFICATION_TYPES


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
    def handle_starttag(self, tag, attrs):
        for k, v in attrs:
            if k in ("href", "src") and v:
                self.links.append(v)


def check(root):
    root = root.resolve()
    errors = []
    pages = list(root.rglob("*.html"))
    for page in pages:
        text = page.read_text(encoding="utf-8")
        if 'lang="zh-Hant-TW"' not in text or 'name="viewport"' not in text:
            errors.append(f"missing language/viewport: {page}")
        parser = Links()
        parser.feed(text)
        for link in parser.links:
            p = urlsplit(link)
            if p.scheme or p.netloc or not p.path or p.path.startswith("/"):
                continue
            target = (page.parent / unquote(p.path)).resolve()
            if not target.is_relative_to(root):
                errors.append(f"escaped site root: {page}: {link}")
            elif not target.exists():
                errors.append(f"broken link: {page.relative_to(root)}: {link}")
        if re.search(r"AIza[0-9A-Za-z_-]{30,}", text):
            errors.append("potential API key in HTML")
    data = json.loads((root / "data/public.json").read_text(encoding="utf-8"))
    if any("body" in v or "diff" in v for v in data["versions"]):
        errors.append("private version body/diff exposed")
    if any("prompt" in r or "raw_response" in r for r in data["runs"]):
        errors.append("private runtime input/raw response exposed")
    for s in data.get("screenings", []):
        if s["classification"] not in {"requires_check", "non_factual", "routine_report", "needs_context", "reused"} or not s["reason"].strip() or not 0 < len(s["excerpt"]) <= 120:
            errors.append("invalid public screening record")
        if "body" in s or "prompt" in s:
            errors.append("private source text in screening export")
        if s["claim_type"] not in CLAIM_TYPES:
            errors.append("invalid public claim type")
        if not isinstance(s.get("verification_types"), list) or any(t not in VERIFICATION_TYPES for t in s["verification_types"]):
            errors.append("invalid public verification aspects")
    article_ids = {a["id"] for a in data["articles"]}
    article_hashes = {a["id"]: a["current_hash"] for a in data["articles"]}
    claim_ids = {c["id"] for c in data["claims"]}
    for triage in data.get("article_triage", []):
        if triage["version_hash"] != article_hashes.get(triage["article_id"]) or triage["classification"] not in {"routine_report", "non_factual", "requires_check", "needs_context"} or not triage["reason"].strip() or not 0 < len(triage["excerpt"]) <= 120:
            errors.append("invalid current article triage")
        if "以下節錄改用實際標題" in triage["reason"] and triage["scope"] != "headline":
            errors.append("fallback headline excerpt has incorrect scope")
    backfill = data["status"].get("backfill")
    if backfill and backfill["total"] != sum(backfill[k] for k in ("completed", "remaining", "needs_review", "unavailable")):
        errors.append("invalid historical backfill progress")
    for mention in data.get("person_mentions", []):
        if mention["version_hash"] != article_hashes.get(mention["article_id"]) or not 0 < len(mention["excerpt"]) <= 120 or mention["name"] not in mention["excerpt"] or mention["scope"] not in {"headline", "reporter"} or mention["method"] not in {"extract", "known_name"}:
            errors.append("invalid current person attribution")
    for person in data.get("people", []):
        if not re.fullmatch(r"[a-f0-9]{24}", person["id"]) or not (root / "people" / person["id"] / "index.html").is_file():
            errors.append("invalid person page")
        if person["article_count"] != len({r["article_id"] for r in person["records"]}):
            errors.append("person article count is duplicated")
        for record in person["records"]:
            if record["article_id"] not in article_ids or not record["roles"] or set(record["roles"]) - {"speaker", "target", "mentioned"}:
                errors.append("invalid person association")
            if set(record["speaker_claim_ids"] + record["target_claim_ids"]) - claim_ids:
                errors.append("person links to unknown claim")
            if record.get("routing") not in {"archive_only", "factual", "needs_context", "pending"}:
                errors.append("invalid person screening routing")
    for key in ("GEMINI_API_KEY", "YOUTUBE_API_KEY"):
        secret = os.getenv(key)
        if secret and len(secret) > 10:
            for p in root.rglob("*"):
                if p.is_file() and p.suffix in (".json", ".html", ".js", ".csv") and secret in p.read_text(encoding="utf-8-sig"):
                    errors.append(f"credential exposed: {p.name}")
    if errors:
        raise AssertionError("\n".join(errors))
    return {"html_pages": len(pages), "articles": len(data["articles"]), "claims": len(data["claims"]), "links": "passed", "private_fields": "not exported"}


if __name__ == "__main__":
    print(json.dumps(check(Path(sys.argv[1] if len(sys.argv) > 1 else "dist")), ensure_ascii=False))
