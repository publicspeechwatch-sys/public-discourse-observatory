from __future__ import annotations

import difflib
import json
import re
import urllib.error
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

from .core import ROOT, digest, health, jdump, meta, normalize, now, rows, setmeta
from .network import NetworkError, parse_article

POLITICS = re.compile(r"總統|行政院|立法院|立委|議員|市長|縣長|民進黨|國民黨|民眾黨|政黨|選舉|政策|預算|修法|國會|兩岸|政治|議會|公投|外交|國防")


def canonical_url(url):
    p = urllib.parse.urlsplit(url)
    query = [(k, v) for k, v in urllib.parse.parse_qsl(p.query) if not k.lower().startswith("utm_") and k not in ("fbclid", "gclid")]
    return urllib.parse.urlunsplit((p.scheme, p.netloc.lower(), p.path, urllib.parse.urlencode(query), ""))


def dateparse(text):
    if not text:
        return ""
    try:
        d = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        try:
            d = parsedate_to_datetime(text)
        except (ValueError, TypeError):
            return ""
    return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).isoformat()


def parse_feed(xml):
    if "<!DOCTYPE" in xml.upper() or "<!ENTITY" in xml.upper():
        raise ValueError("拒絕含 DTD/entity 的 feed")
    root = ET.fromstring(xml)
    local = lambda tag: tag.rsplit("}", 1)[-1]
    if local(root.tag) not in ("rss", "feed", "RDF"):
        raise ValueError("回傳內容不是 RSS/Atom")
    result = []
    for item in root.iter():
        if local(item.tag) not in ("item", "entry"):
            continue
        d = {}
        for child in item:
            tag = local(child.tag)
            val = "".join(child.itertext()).strip()
            if tag == "link":
                if child.get("rel", "alternate") == "alternate":
                    d["url"] = child.get("href") or val
            elif tag == "author":
                d["author"] = next(("".join(n.itertext()).strip() for n in child if local(n.tag) == "name"), val)
            elif tag in ("title", "description", "summary", "published", "pubDate", "updated", "videoId", "creator"):
                d[tag] = val
        if not d.get("url") or not d.get("title"):
            continue
        d["published_at"] = dateparse(d.get("published") or d.get("pubDate"))
        d["updated_at"] = dateparse(d.get("updated"))
        d["author"] = d.get("author") or d.get("creator", "")
        d["body"] = normalize(re.sub(r"<[^>]*>", " ", d.get("summary") or d.get("description", "")))
        result.append(d)
    return result


def event_key(title, published):
    # Conservative provisional clustering; near matches must share a long title core and date.
    core = re.sub(r"[\W_\d]", "", title)[:80]
    return digest(f"{published[:10]}|{core}")[:20]


def cluster_event(db, title, published):
    candidates = rows(db, "SELECT title,event_id FROM articles WHERE substr(published_at,1,10)=?", (published[:10],))
    core = re.sub(r"[\W_]", "", title)
    for c in candidates:
        other = re.sub(r"[\W_]", "", c["title"])
        if len(core) >= 12 and difflib.SequenceMatcher(None, core, other).ratio() >= 0.88:
            return c["event_id"]
    return event_key(title, published)


def change_types(old_title, title, old_body, body):
    kinds = []
    if old_title != title:
        kinds.append("標題修改")
    if old_body != body:
        kinds.append("內文修改")
        if re.findall(r"\d+(?:\.\d+)?", old_body) != re.findall(r"\d+(?:\.\d+)?", body):
            kinds.append("數據修改")
        if re.findall(r"[「『](.*?)[」』]", old_body) != re.findall(r"[「『](.*?)[」』]", body):
            kinds.append("人物引述修改")
        if len(body) > len(old_body):
            kinds.append("新增文字／可能補充證據")
        if len(body) < len(old_body):
            kinds.append("刪除文字")
        if re.search(r"更正|勘誤|修正聲明", body):
            kinds.append("含更正用語")
    return kinds


def store_article(db, source, item):
    url = canonical_url(item["url"])
    aid = digest(url)[:24]
    stamp = now()
    title, body = normalize(item["title"]), normalize(item.get("body", ""))
    h = digest(title + "\n" + body)
    old = db.execute("SELECT * FROM articles WHERE id=?", (aid,)).fetchone()
    if not old:
        db.execute("INSERT INTO articles(id,url,source_id,kind,title,published_at,updated_at,author,first_seen,last_seen,last_checked,event_id,video_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (aid, url, source["id"], source.get("kind", "news"), title, item.get("published_at", ""), item.get("updated_at", ""), item.get("author", ""), stamp, stamp, stamp, cluster_event(db, title, item.get("published_at", "")), item.get("videoId")))
    prev = db.execute("SELECT v.* FROM versions v JOIN articles a ON a.id=v.article_id AND a.current_hash=v.hash WHERE a.id=?", (aid,)).fetchone()
    if not prev or prev["hash"] != h:
        kinds = change_types(prev["title"], title, prev["body"], body) if prev else ["首次觀察"]
        diff = "\n".join(difflib.unified_diff((prev["body"] if prev else "").split("。"), body.split("。"), lineterm=""))[:30000]
        existing = db.execute("SELECT id FROM versions WHERE article_id=? AND hash=?", (aid, h)).fetchone()
        if not existing:
            db.execute("INSERT INTO versions(article_id,hash,title,body,observed_at,diff,change_types) VALUES(?,?,?,?,?,?,?)", (aid, h, title, body, stamp, diff, jdump(kinds)))
        db.execute("INSERT INTO observations(article_id,version_hash,observed_at,diff,change_types) VALUES(?,?,?,?,?)", (aid, h, stamp, diff, jdump(kinds)))
        if prev:
            db.execute("UPDATE claims SET recheck=1,status='尚未查核',updated_at=? WHERE id IN (SELECT claim_id FROM occurrences WHERE article_id=?)", (stamp, aid))
            db.execute("UPDATE articles SET extraction_state='pending' WHERE id=?", (aid,))
    content_kind = item.get("content_kind", "youtube_metadata" if source.get("kind") == "youtube" else "feed_excerpt")
    if old and (old["content_kind"] != content_kind or old["availability"] != "available"):
        db.execute("UPDATE articles SET extraction_state='pending' WHERE id=?", (aid,))
    db.execute("UPDATE articles SET title=?,updated_at=?,author=?,last_seen=?,last_checked=?,availability='available',current_hash=?,content_kind=? WHERE id=?", (title, item.get("updated_at", ""), item.get("author", ""), stamp, stamp, h, content_kind, aid))
    db.commit()
    return aid


def due(article, cfg, stamp=None):
    stamp = stamp or datetime.now(timezone.utc)
    age = (stamp - datetime.fromisoformat(article["first_seen"])).total_seconds() / 86400
    hours = next(hours for days, hours in cfg["tracking"]["schedule"] if age <= days)
    return (stamp - datetime.fromisoformat(article["last_checked"])).total_seconds() >= hours * 3600


def fetch_item(client, source, item, cfg):
    if source.get("fetch_articles") and not item.get("videoId"):
        parsed = parse_article(client.page(item["url"]))
        if not parsed["body"]:
            raise NetworkError("未能可靠擷取主要內文；保留 RSS 資料，不以全頁文字冒充內文")
        for k, v in parsed.items():
            if v:
                item[k] = v
        item["content_kind"] = "full_article"
    item["body"] = item.get("body", "")[:cfg["collection"]["article_text_limit"]]
    return item


def collect_news(db, client, cfg, sources):
    last = meta(db, "news_last_attempt")
    if last and (datetime.now(timezone.utc) - datetime.fromisoformat(last)).total_seconds() < cfg["collection"]["news_interval_minutes"] * 60:
        return 0
    setmeta(db, "news_last_attempt", now())
    count = 0
    for source in sources:
        if source.get("kind") != "news" or not source.get("enabled"):
            continue
        try:
            items = parse_feed(client.page(source["feed_url"]))
            if not items:
                raise ValueError("feed 無可用項目")
            relevant = [i for i in items if source.get("politics_only") or POLITICS.search(i["title"] + " " + i["body"])]
            accepted = 0
            for item in relevant[:cfg["collection"]["max_items_per_source"]]:
                if count >= cfg["collection"]["max_articles_per_run"]:
                    break
                url = canonical_url(item["url"])
                old = db.execute("SELECT * FROM articles WHERE url=?", (url,)).fetchone()
                if old:
                    continue  # Dedicated tracker applies the age-dependent interval.
                try:
                    fetch_item(client, source, item, cfg)
                except (NetworkError, urllib.error.HTTPError) as exc:
                    health(db, source["id"], "article", False, f"{digest(url)[:24]}: {type(exc).__name__}")
                store_article(db, source, item)
                accepted += 1
                count += 1
            health(db, source["id"], "feed", True, f"有效項目 {len(items)}；政治候選 {len(relevant)}；新增 {accepted}")
        except (ValueError, ET.ParseError, NetworkError, urllib.error.HTTPError) as exc:
            health(db, source["id"], "feed", False, str(exc) if isinstance(exc, (NetworkError, ValueError)) else type(exc).__name__)
    return count


def collect_youtube(db, client, cfg, sources, api_key=""):
    last = meta(db, "youtube_last_attempt")
    if last and (datetime.now(timezone.utc) - datetime.fromisoformat(last)).total_seconds() < cfg["collection"]["youtube_interval_minutes"] * 60:
        return
    setmeta(db, "youtube_last_attempt", now())
    for source in sources:
        if source.get("kind") != "youtube" or not source.get("enabled"):
            continue
        try:
            if api_key:
                # Uploads playlist avoids the expensive search.list endpoint.
                channel, _ = client.request("https://www.googleapis.com/youtube/v3/channels?" + urllib.parse.urlencode({"part": "contentDetails", "id": source["channel_id"]}), headers={"x-goog-api-key": api_key}, api=True)
                channel_items = json.loads(channel).get("items", [])
                if not channel_items:
                    raise ValueError("官方 API 未找到此頻道")
                playlist = channel_items[0]["contentDetails"]["relatedPlaylists"]["uploads"]
                body, _ = client.request("https://www.googleapis.com/youtube/v3/playlistItems?" + urllib.parse.urlencode({"part": "snippet", "playlistId": playlist, "maxResults": cfg["collection"]["max_items_per_source"]}), headers={"x-goog-api-key": api_key}, api=True)
                items = [{"title": v["snippet"]["title"], "body": v["snippet"].get("description", "")[:120], "url": "https://www.youtube.com/watch?v=" + v["snippet"]["resourceId"]["videoId"], "videoId": v["snippet"]["resourceId"]["videoId"], "published_at": v["snippet"]["publishedAt"], "author": source["name"]} for v in json.loads(body).get("items", [])]
            else:
                items = parse_feed(client.page(source["feed_url"]))
            for item in items[:cfg["collection"]["max_items_per_source"]]:
                if source.get("politics_only") or POLITICS.search(item["title"]):
                    if not db.execute("SELECT 1 FROM articles WHERE url=?", (canonical_url(item["url"]),)).fetchone():
                        store_article(db, source, item)
            health(db, source["id"], "youtube", True, f"官方 {'API' if api_key else 'Atom'} 項目 {len(items)}；尚未取得逐字稿")
        except (ValueError, KeyError, ET.ParseError, NetworkError, urllib.error.HTTPError) as exc:
            reason = str(exc) if isinstance(exc, NetworkError) else type(exc).__name__
            health(db, source["id"], "youtube", False, f"{reason}；未捏造影音內容；可設定 YOUTUBE_API_KEY 使用官方 API")


def track_versions(db, client, cfg, sources):
    lookup = {s["id"]: s for s in sources}
    checked = 0
    for article in rows(db, "SELECT * FROM articles WHERE kind='news' ORDER BY last_checked"):
        source = lookup.get(article["source_id"], {})
        if not source.get("enabled") or not source.get("fetch_articles") or not due(article, cfg):
            continue
        if checked >= cfg["collection"]["recheck_max_per_run"]:
            break
        checked += 1
        try:
            item = fetch_item(client, source, dict(article), cfg)
            store_article(db, source, item)
            health(db, source["id"], "version", True, article["id"])
        except (NetworkError, urllib.error.HTTPError) as exc:
            gone = isinstance(exc, urllib.error.HTTPError) and exc.code in (404, 410)
            db.execute("UPDATE articles SET last_checked=?,availability=? WHERE id=?", (now(), "removed" if gone else "temporarily_unavailable", article["id"]))
            if gone:
                db.execute("UPDATE claims SET recheck=1,status='尚未查核' WHERE id IN (SELECT claim_id FROM occurrences WHERE article_id=?)", (article["id"],))
            db.commit()
            health(db, source["id"], "version", False, f"{article['id']}: {'HTTP ' + str(exc.code) if isinstance(exc, urllib.error.HTTPError) else str(exc)}")


def refresh_evidence(db, client, cfg):
    checked = 0
    for e in rows(db, "SELECT * FROM evidence ORDER BY fetched_at"):
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(e["fetched_at"])).total_seconds()
        if age < cfg["evidence"]["refresh_hours"] * 3600:
            continue
        if checked >= cfg["evidence"]["refresh_max_per_run"]:
            break
        checked += 1
        try:
            doc = parse_article(client.page(e["url"]))
            body = normalize(doc["body"])
            changed = digest(body) != e["body_hash"]
            verified = bool(body and e["quote"] in body[:cfg["evidence"]["max_chars_per_document"]])
            db.execute("UPDATE evidence SET body_hash=?,quote_verified=?,fetched_at=?,reason=? WHERE id=?", (digest(body), int(verified), now(), "定期重新擷取並逐字核對" if verified else "定期擷取未找到原引文", e["id"]))
        except (NetworkError, urllib.error.HTTPError, ValueError):
            changed = True
            db.execute("UPDATE evidence SET quote_verified=0,fetched_at=?,reason='來源重新存取失敗' WHERE id=?", (now(), e["id"]))
        if changed:
            db.execute("UPDATE claims SET recheck=1,status='尚未查核',updated_at=? WHERE id=?", (now(), e["claim_id"]))
            setmeta(db, "recheck_nonce:" + e["claim_id"], now())
            health(db, "evidence", "change", True, f"{e['claim_id']}: 證據內容／可用性改變，已自動排入重查")
        db.commit()
