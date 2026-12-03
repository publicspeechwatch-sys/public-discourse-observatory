from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
STATUSES = ["證據支持", "部分支持", "證據不支持", "缺少重要脈絡", "證據存在衝突", "證據不足，無法判定", "非可驗證事實主張", "尚未查核"]


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def normalize(text):
    return re.sub(r"\s+", " ", text).strip() if isinstance(text, str) else ""


def jdump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def config(path=None):
    cfg = json.loads(Path(path or ROOT / "config.json").read_text(encoding="utf-8"))
    if os.getenv("SITE_URL"):
        cfg["site"]["url"] = os.environ["SITE_URL"].rstrip("/")
    if os.getenv("GITHUB_REPOSITORY"):
        cfg["site"]["repository"] = os.environ["GITHUB_REPOSITORY"]
    cfg["publication"]["enabled"] &= os.getenv("PUBLICATION_PAUSED", "false").lower() != "true"
    if cfg["ai"]["google_search_grounding"]:
        raise ValueError("免費模式不得啟用可能計費的搜尋工具")
    if cfg["ai"]["provider"] != "gemini":
        raise ValueError("目前僅設定 Gemini；請先實作並測試其他 Provider，不自動切換廠商")
    if cfg["ai"]["model"] not in cfg["ai"]["free_model_allowlist"]:
        raise ValueError("模型未列於經確認的免費模型清單；拒絕自動切換")
    return cfg


SCHEMA = """
PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS articles(
 id TEXT PRIMARY KEY,url TEXT UNIQUE NOT NULL,source_id TEXT NOT NULL,kind TEXT NOT NULL,
 title TEXT NOT NULL,published_at TEXT,updated_at TEXT,author TEXT,first_seen TEXT NOT NULL,
 last_seen TEXT NOT NULL,last_checked TEXT NOT NULL,event_id TEXT NOT NULL,video_id TEXT,
 availability TEXT NOT NULL DEFAULT 'available',extraction_state TEXT NOT NULL DEFAULT 'pending',current_hash TEXT NOT NULL DEFAULT '',content_kind TEXT NOT NULL DEFAULT 'feed_excerpt');
CREATE TABLE IF NOT EXISTS versions(
 id INTEGER PRIMARY KEY,article_id TEXT NOT NULL REFERENCES articles(id),hash TEXT NOT NULL,
 title TEXT NOT NULL,body TEXT NOT NULL,observed_at TEXT NOT NULL,diff TEXT NOT NULL,
 change_types TEXT NOT NULL,screenshot TEXT,UNIQUE(article_id,hash));
CREATE TABLE IF NOT EXISTS observations(
 id INTEGER PRIMARY KEY,article_id TEXT NOT NULL REFERENCES articles(id),version_hash TEXT NOT NULL,
 observed_at TEXT NOT NULL,diff TEXT NOT NULL,change_types TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS claims(
 id TEXT PRIMARY KEY,text TEXT NOT NULL,speaker TEXT NOT NULL,scope TEXT NOT NULL,
 context_key TEXT NOT NULL,status TEXT NOT NULL,summary TEXT NOT NULL DEFAULT '',
 created_at TEXT NOT NULL,updated_at TEXT NOT NULL,recheck INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS screening_batches(
 id INTEGER PRIMARY KEY,article_id TEXT NOT NULL REFERENCES articles(id),version_hash TEXT NOT NULL,
 input_hash TEXT NOT NULL,classifier_version TEXT NOT NULL,model TEXT NOT NULL,created_at TEXT NOT NULL,
 UNIQUE(article_id,version_hash,input_hash));
CREATE TABLE IF NOT EXISTS screenings(
 id INTEGER PRIMARY KEY,batch_id INTEGER NOT NULL REFERENCES screening_batches(id),position INTEGER NOT NULL,
 classification TEXT NOT NULL,model_classification TEXT NOT NULL,reason TEXT NOT NULL,
 excerpt TEXT NOT NULL,excerpt_verified INTEGER NOT NULL,scope TEXT NOT NULL,text TEXT NOT NULL,
 claim_id TEXT REFERENCES claims(id),reused_check_id INTEGER REFERENCES checks(id),
 claim_type TEXT NOT NULL DEFAULT 'undetermined',target TEXT NOT NULL DEFAULT '',
 verification_types TEXT NOT NULL DEFAULT '[]',speaker TEXT NOT NULL DEFAULT '',
 UNIQUE(batch_id,position));
CREATE TABLE IF NOT EXISTS person_mentions(
 article_id TEXT NOT NULL REFERENCES articles(id),version_hash TEXT NOT NULL,name TEXT NOT NULL,
 scope TEXT NOT NULL,excerpt TEXT NOT NULL,method TEXT NOT NULL,created_at TEXT NOT NULL,
 PRIMARY KEY(article_id,version_hash,name,method));
CREATE TABLE IF NOT EXISTS historical_backfill(
 article_id TEXT PRIMARY KEY REFERENCES articles(id),version_hash TEXT NOT NULL,
 state TEXT NOT NULL DEFAULT 'pending',attempts INTEGER NOT NULL DEFAULT 0,updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS article_triage(
 id INTEGER PRIMARY KEY,article_id TEXT NOT NULL REFERENCES articles(id),version_hash TEXT NOT NULL,
 classification TEXT NOT NULL,model_classification TEXT NOT NULL,reason TEXT NOT NULL,
 excerpt TEXT NOT NULL,scope TEXT NOT NULL,model TEXT NOT NULL,input_hash TEXT NOT NULL,created_at TEXT NOT NULL,
 UNIQUE(article_id,version_hash,input_hash));
CREATE TABLE IF NOT EXISTS occurrences(
 claim_id TEXT NOT NULL REFERENCES claims(id),article_id TEXT NOT NULL REFERENCES articles(id),
 version_hash TEXT NOT NULL,quote TEXT NOT NULL,context TEXT NOT NULL,start_seconds INTEGER,
 end_seconds INTEGER,original_confirmed INTEGER NOT NULL DEFAULT 0,
 PRIMARY KEY(claim_id,article_id,version_hash));
CREATE TABLE IF NOT EXISTS checks(
 id INTEGER PRIMARY KEY,claim_id TEXT NOT NULL REFERENCES claims(id),fingerprint TEXT NOT NULL,
 status TEXT NOT NULL,summary TEXT NOT NULL,payload TEXT NOT NULL,created_at TEXT NOT NULL,
 UNIQUE(claim_id,fingerprint));
CREATE TABLE IF NOT EXISTS agent_runs(
 id INTEGER PRIMARY KEY,task_key TEXT UNIQUE NOT NULL,claim_id TEXT,agent TEXT NOT NULL,
 round INTEGER NOT NULL,model TEXT NOT NULL,model_version TEXT NOT NULL,template TEXT NOT NULL,
 input_hash TEXT NOT NULL,prompt TEXT NOT NULL,output TEXT NOT NULL,raw_response TEXT NOT NULL,
 tokens INTEGER NOT NULL,started_at TEXT NOT NULL,finished_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS evidence(
 id TEXT PRIMARY KEY,claim_id TEXT NOT NULL,url TEXT NOT NULL,title TEXT NOT NULL,
 quote TEXT NOT NULL,body_hash TEXT NOT NULL,fetched_at TEXT NOT NULL,published_at TEXT,
 primary_source INTEGER NOT NULL,quote_verified INTEGER NOT NULL,reason TEXT NOT NULL,
 UNIQUE(claim_id,url,quote));
CREATE TABLE IF NOT EXISTS health(
 id INTEGER PRIMARY KEY,source_id TEXT NOT NULL,kind TEXT NOT NULL,success INTEGER NOT NULL,
 detail TEXT NOT NULL,created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS usage(
 day TEXT PRIMARY KEY,requests INTEGER NOT NULL DEFAULT 0,tokens INTEGER NOT NULL DEFAULT 0,
 reserved_tokens INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS polarization(
 article_id TEXT NOT NULL,version_hash TEXT NOT NULL,payload TEXT NOT NULL,created_at TEXT NOT NULL,
 PRIMARY KEY(article_id,version_hash));
CREATE TABLE IF NOT EXISTS api_attempts(
 id INTEGER PRIMARY KEY,task_key TEXT NOT NULL,agent TEXT NOT NULL,round INTEGER NOT NULL,
 model TEXT NOT NULL,template TEXT NOT NULL,input_hash TEXT NOT NULL,prompt TEXT NOT NULL,
 response TEXT NOT NULL DEFAULT '',state TEXT NOT NULL,started_at TEXT NOT NULL,finished_at TEXT,
 reserved_tokens INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS corrections(
 id INTEGER PRIMARY KEY,claim_id TEXT NOT NULL,old_status TEXT NOT NULL,new_status TEXT NOT NULL,
 reason TEXT NOT NULL,created_at TEXT NOT NULL);
"""


def connect(path=None):
    path = Path(path or ROOT / "state/observatory.sqlite")
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    columns = {r[1] for r in db.execute("PRAGMA table_info(articles)")}
    if "content_kind" not in columns:
        db.execute("ALTER TABLE articles ADD COLUMN content_kind TEXT NOT NULL DEFAULT 'feed_excerpt'")
        db.commit()
    # Existing extracted articles need the new explicit screening; no classifications are invented.
    screening_columns = {r[1] for r in db.execute("PRAGMA table_info(screenings)")}
    if "claim_type" not in screening_columns:
        db.execute("ALTER TABLE screenings ADD COLUMN claim_type TEXT NOT NULL DEFAULT 'undetermined'")
    if "target" not in screening_columns:
        db.execute("ALTER TABLE screenings ADD COLUMN target TEXT NOT NULL DEFAULT ''")
    if "verification_types" not in screening_columns:
        db.execute("ALTER TABLE screenings ADD COLUMN verification_types TEXT NOT NULL DEFAULT '[]'")
    if "speaker" not in screening_columns:
        db.execute("ALTER TABLE screenings ADD COLUMN speaker TEXT NOT NULL DEFAULT ''")
    if "reserved_tokens" not in {r[1] for r in db.execute("PRAGMA table_info(api_attempts)")}:
        db.execute("ALTER TABLE api_attempts ADD COLUMN reserved_tokens INTEGER NOT NULL DEFAULT 0")
    db.commit()
    if meta(db, "screening_schema") != "3":
        db.execute("UPDATE articles SET extraction_state='pending' WHERE extraction_state='done' AND NOT EXISTS(SELECT 1 FROM screening_batches b WHERE b.article_id=articles.id AND b.version_hash=articles.current_hash AND b.classifier_version IN ('screening-v3','screening-v4'))")
        setmeta(db, "screening_schema", "3")
    return db


def rows(db, sql, args=()):
    return [dict(r) for r in db.execute(sql, args)]


def meta(db, key, default=""):
    r = db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return r[0] if r else default


def setmeta(db, key, value):
    db.execute("INSERT INTO meta VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))
    db.commit()


def health(db, source, kind, success, detail):
    # Do not log credentials or arbitrary HTTP exception URLs.
    detail = re.sub(r"(?i)(key|token|authorization)=[^\s&]+", r"\1=[redacted]", str(detail))[:400]
    db.execute("INSERT INTO health(source_id,kind,success,detail,created_at) VALUES(?,?,?,?,?)", (source, kind, int(success), detail, now()))
    db.commit()


def quota_day():
    return datetime.now(ZoneInfo("America/Los_Angeles")).date().isoformat()
