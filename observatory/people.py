"""Person routing from public structured records, without additional model calls."""
import re
import unicodedata

from .core import digest, normalize

ROLE_LABELS = {"speaker": "發言者", "target": "被指涉人物", "mentioned": "報導文字提及"}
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


def build_people(data):
    articles = {a["id"]: a for a in data.get("articles", [])}
    claims = {c["id"]: c for c in data.get("claims", [])}
    def speaker_of(screen):
        return person_name(screen.get("speaker") or claims.get(screen.get("claim_id"), {}).get("speaker"))
    active = [s for s in data.get("screenings", []) if s.get("is_current")
              and s.get("article_id") in articles
              and s.get("version_hash") == articles[s["article_id"]].get("current_hash")]
    names = {n for s in active if (n := speaker_of(s))}
    target_types = {"person_accusation", "past_statement_clarification"}
    names.update(n for s in active if s.get("claim_type") in target_types and (n := person_name(s.get("target"))))
    relations = {name: {} for name in names}

    def add(name, article_id, role, claim_id=None):
        record = relations[name].setdefault(article_id, {
            "article_id": article_id, "roles": set(), "speaker_claim_ids": set(), "target_claim_ids": set(),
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
            records.append({**record,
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
