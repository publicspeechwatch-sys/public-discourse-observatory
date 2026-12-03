"""Person routing from public structured records, without additional model calls."""
import re
import unicodedata

from .core import digest, normalize, now, rows

ROLE_LABELS = {"speaker": "發言者", "target": "被指涉人物", "mentioned": "報導文字提及"}
ROUTING_LABELS = {"archive_only": "僅歸檔（本次未擷取到可查核主張）", "factual": "含可查核主張", "needs_context": "需補充脈絡", "pending": "已歸屬，尚待初篩"}
_UNKNOWN = {"未確認", "未知", "不明", "某人", "無", "不適用", "未具名", "unknown", "none", "n/a"}
_GROUP = re.compile(r"政府|行政院|立法院|監察院|司法院|考試院|政院|立院|市府|縣府|政黨|團體|組織|委員會|機關|公司|辦公室|國民黨|民進黨|民眾黨|新聞|媒體|記者|主持人|發言人|全體|民眾|人口")


def person_name(value):
    name = normalize(unicodedata.normalize("NFKC", value)) if isinstance(value, str) else ""
    if name.casefold() in _UNKNOWN or _GROUP.search(name):
        return ""
    # Unknown multi-entity strings, titles and markup are not person identities.
    if not re.fullmatch(r"[\u3400-\u9fff]{2,5}(?:[·・][\u3400-\u9fff]{1,5})*|[A-Za-z][A-Za-z .'-]{1,59}", name):
        return ""
    return name


def prepare_mentions(people, article, version):
    """Person identification is independent of claim creation; require exact text."""
    prepared = []
    for item in people:
        name = person_name(item.get("name"))
        quote, scope = normalize(item.get("quote")), item.get("scope")
        source = article["title"] if scope == "headline" else version["body"]
        if not name or scope not in ("headline", "reporter") or not 0 < len(quote) <= 120 or name not in quote or quote not in normalize(source):
            raise ValueError("人物歸屬必須有姓名及逐字存在對應文字來源的必要節錄")
        prepared.append((article["id"], version["hash"], name, scope, quote, "extract", now()))
    return prepared


def current_mentions(db):
    return rows(db, """SELECT p.* FROM person_mentions p JOIN articles a ON a.id=p.article_id
        WHERE p.version_hash=a.current_hash AND a.availability='available'
        ORDER BY p.article_id,p.name,p.method""")


def sync_known_mentions(db, data):
    """Route ordinary news using known names in private full text, with public proof.

    This never creates a screening or a claim, and never infers a speaker.
    """
    names = {p["name"] for p in build_people(data)}
    for article in data["articles"]:
        if article.get("availability") != "available":
            continue
        version = db.execute("SELECT body FROM versions WHERE article_id=? AND hash=?", (article["id"], article["current_hash"])).fetchone()
        sources = [("headline", normalize(article["title"])), ("reporter", normalize(version[0] if version else ""))]
        found = set()
        for scope, source in sources:
            masked = source
            for name in sorted(names, key=lambda n: (-len(n), n)):
                pattern = re.escape(name)
                if name.isascii():
                    pattern = r"(?<![A-Za-z])" + pattern + r"(?![A-Za-z])"
                match = re.search(pattern, masked)
                if match and name not in found:
                    # Offsets are preserved when masking longer overlapping names.
                    start = max(0, match.start() - 25)
                    quote = source[start:start + max(80, len(name) + 25)]
                    db.execute("INSERT OR IGNORE INTO person_mentions VALUES(?,?,?,?,?,?,?)", (article["id"], article["current_hash"], name, scope, quote, "known_name", now()))
                    found.add(name)
                masked = re.sub(pattern, lambda m: " " * len(m.group()), masked)
    db.commit()


def build_people(data):
    articles = {a["id"]: a for a in data.get("articles", [])}
    claims = {c["id"]: c for c in data.get("claims", [])}
    def speaker_of(screen):
        return person_name(screen.get("speaker") or claims.get(screen.get("claim_id"), {}).get("speaker"))
    active = [s for s in data.get("screenings", []) if s.get("is_current")
              and s.get("article_id") in articles
              and s.get("version_hash") == articles[s["article_id"]].get("current_hash")]
    mentions = [p for p in data.get("person_mentions", []) if p.get("article_id") in articles
                and p.get("version_hash") == articles[p["article_id"]].get("current_hash")
                and person_name(p.get("name"))]
    names = {n for s in active if (n := speaker_of(s))}
    names.update(p["name"] for p in mentions)
    target_types = {"person_accusation", "past_statement_clarification"}
    names.update(n for s in active if s.get("claim_type") in target_types and (n := person_name(s.get("target"))))
    relations = {name: {} for name in names}

    def add(name, article_id, role, claim_id=None):
        record = relations[name].setdefault(article_id, {
            "article_id": article_id, "roles": set(), "speaker_claim_ids": set(), "target_claim_ids": set(), "attributions": [],
        })
        record["roles"].add(role)
        if claim_id and role in {"speaker", "target"}:
            record[role + "_claim_ids"].add(claim_id)

    for s in active:
        speaker, target = speaker_of(s), person_name(s.get("target"))
        if speaker:
            add(speaker, s["article_id"], "speaker", s.get("claim_id"))
        if target in names and s.get("claim_type") != "group_accusation":
            add(target, s["article_id"], "target", s.get("claim_id"))

    for mention in mentions:
        name, article_id = mention["name"], mention["article_id"]
        if article_id not in relations[name]:
            add(name, article_id, "mentioned")
        relations[name][article_id]["attributions"].append({k: mention[k] for k in ("scope", "excerpt", "method", "version_hash")})

    # Only already identified names can produce text mentions. Longest known
    # names consume their match first, so 林華安 does not also match 林華.
    for article in articles.values():
        text = unicodedata.normalize("NFKC", article.get("title", "") + " " + article.get("excerpt", ""))
        for name in sorted(names, key=lambda n: (-len(n), n)):
            pattern = re.escape(name)
            if name.isascii():
                pattern = r"(?<![A-Za-z])" + pattern + r"(?![A-Za-z])"
            if re.search(pattern, text):
                if article["id"] not in relations[name]:
                    add(name, article["id"], "mentioned")
                text = re.sub(pattern, " ", text)

    result = []
    for name in sorted(names):
        records = []
        for article_id in articles:
            if article_id not in relations[name]:
                continue
            record = relations[name][article_id]
            screens = [s for s in active if s["article_id"] == article_id]
            classes = {s.get("classification") for s in screens}
            if not classes:
                classes = {t["classification"] for t in data.get("article_triage", []) if t["article_id"] == article_id
                           and t["version_hash"] == articles[article_id].get("current_hash")}
            routing = ("pending" if not classes else "factual" if classes & {"requires_check", "reused"}
                       else "needs_context" if "needs_context" in classes else "archive_only")
            records.append({**record,
                "routing": routing, "routing_label": ROUTING_LABELS[routing],
                "roles": [r for r in ROLE_LABELS if r in record["roles"]],
                "speaker_claim_ids": sorted(record["speaker_claim_ids"]),
                "target_claim_ids": sorted(record["target_claim_ids"]),
            })
        if not records:
            continue
        result.append({"id": digest("person:" + name)[:24], "name": name, "records": records,
            "article_count": len(records),
            "speaker_claim_count": len({cid for r in records for cid in r["speaker_claim_ids"]}),
            "target_claim_count": len({cid for r in records for cid in r["target_claim_ids"]}),
            "mention_article_count": sum("mentioned" in r["roles"] for r in records),
        })
    return result
