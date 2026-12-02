from datetime import datetime
from zoneinfo import ZoneInfo

from .core import health, meta, now, setmeta


def daily_check(db, cfg):
    day = datetime.now(ZoneInfo(cfg["site"]["timezone"])).date().isoformat()
    if meta(db, "daily_health_day") == day:
        return
    integrity = db.execute("PRAGMA quick_check").fetchone()[0]
    broken = db.execute("PRAGMA foreign_key_check").fetchall()
    missing = db.execute("SELECT count(*) FROM articles a WHERE NOT EXISTS(SELECT 1 FROM versions v WHERE v.article_id=a.id AND v.hash=a.current_hash)").fetchone()[0]
    if integrity != "ok" or broken or missing:
        health(db, "system", "daily", False, "資料庫或版本參照完整性失敗；停止發布並保存狀態")
        raise RuntimeError("Daily database integrity check failed")
    pending = db.execute("SELECT count(*) FROM claims WHERE status='尚未查核' OR recheck=1").fetchone()[0]
    health(db, "system", "daily", True, f"SQLite quick_check、外鍵與版本參照通過；待查核主張 {pending}")
    setmeta(db, "daily_health_day", day)
    setmeta(db, "last_daily_health", now())
