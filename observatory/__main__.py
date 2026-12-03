from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

from .ai import run_ai
from .collect import collect_news, collect_youtube, parse_feed, refresh_evidence, track_versions
from .core import ROOT, config, connect, health, jdump, now, setmeta
from .network import Client
from .healthcheck import daily_check
from .site import build
from .backfill import request_backfill


def request_recheck(db, claim_id):
    if not re.fullmatch(r"[a-f0-9]{24}", claim_id):
        raise ValueError("重查 ID 必須是 24 字元十六進位主張 ID")
    if not db.execute("SELECT 1 FROM claims WHERE id=?", (claim_id,)).fetchone():
        raise ValueError("找不到此主張")
    db.execute("UPDATE claims SET recheck=1,status='尚未查核',updated_at=? WHERE id=?", (now(), claim_id))
    db.commit()
    setmeta(db, "recheck_nonce:" + claim_id, now())


def request_rescreen(db, article_id):
    if not re.fullmatch(r"[a-f0-9]{24}", article_id) or not db.execute("SELECT 1 FROM articles WHERE id=?", (article_id,)).fetchone():
        raise ValueError("找不到有效的報導 ID")
    db.execute("UPDATE articles SET extraction_state='pending' WHERE id=?", (article_id,))
    setmeta(db, "rescreen_nonce:" + article_id, str(time.time_ns()))


def main():
    parser = argparse.ArgumentParser(description="公共言論觀測站")
    parser.add_argument("command", choices=["run", "collect", "build", "probe", "recheck", "rescreen", "backfill"])
    parser.add_argument("--db", type=Path, default=ROOT / "state/observatory.sqlite")
    parser.add_argument("--out", type=Path, default=ROOT / "dist")
    parser.add_argument("--config", type=Path, default=ROOT / "config.json")
    parser.add_argument("--claim-id", default="")
    parser.add_argument("--article-id", default="")
    parser.add_argument("--skip-youtube", action="store_true")
    args = parser.parse_args()
    cfg = config(args.config)
    sources = json.loads((ROOT / cfg["sources_file"]).read_text(encoding="utf-8"))
    client = Client(cfg)
    if args.command == "probe":
        report = []
        for source in sources:
            if not source.get("feed_url"):
                continue
            try:
                items = parse_feed(client.page(source["feed_url"]))
                result = {"id": source["id"], "url": source["feed_url"], "ok": bool(items), "items": len(items), "tested_at": now()}
            except Exception as exc:
                result = {"id": source["id"], "url": source["feed_url"], "ok": False, "error_type": type(exc).__name__, "tested_at": now()}
            report.append(result)
            print(jdump(result))
        args.out.mkdir(parents=True, exist_ok=True)
        (args.out / "source-probe.json").write_text(jdump(report), encoding="utf-8")
        return
    db = connect(args.db)
    storage_blocked = False
    try:
        if args.command == "rescreen":
            request_rescreen(db, args.article_id)
            print("已排入重新初篩佇列；歷史初篩紀錄保留")
            return
        if args.command == "recheck":
            request_recheck(db, args.claim_id)
            print("已排入重查佇列")
            return
        if args.command in ("run", "backfill") and cfg.get("backfill", {}).get("enabled"):
            request_backfill(db)
        issue_id = os.getenv("RECHECK_CLAIM_ID", "")
        if issue_id and args.command == "run":
            request_recheck(db, issue_id)
        if args.command in ("run", "collect"):
            current_size = sum(p.stat().st_size for p in args.db.parent.rglob("*") if p.is_file())
            if current_size > cfg["collection"]["max_state_mb"] * 1024 * 1024:
                storage_blocked = True
                health(db, "system", "storage", False, "容量達上限：停止收集，保留歷史")
            else:
                collect_news(db, client, cfg, sources)
                if not args.skip_youtube:
                    collect_youtube(db, client, cfg, sources, os.getenv("YOUTUBE_API_KEY", ""))
                track_versions(db, client, cfg, sources)
                refresh_evidence(db, client, cfg)
                if cfg["collection"]["screenshots_enabled"]:
                    import asyncio
                    from scripts.screenshot import capture
                    permitted = {s["id"] for s in sources if s.get("enabled") and s.get("screenshots_permitted")}
                    candidates = db.execute("SELECT a.id,a.source_id FROM articles a JOIN versions v ON v.article_id=a.id AND v.hash=a.current_hash WHERE v.screenshot IS NULL").fetchall()
                    taken = 0
                    for candidate in candidates:
                        if candidate["source_id"] not in permitted or taken >= cfg["collection"]["screenshot_max_per_run"]:
                            continue
                        try:
                            asyncio.run(capture(candidate["id"], args.db, cfg))
                            taken += 1
                        except Exception as exc:
                            health(db, candidate["source_id"], "screenshot", False, type(exc).__name__)
                setmeta(db, "last_collection", now())
        if args.command in ("run", "backfill"):
            if cfg["publication"]["enabled"] and not storage_blocked:
                run_ai(db, client, cfg, backfill_only=args.command == "backfill")
            else:
                setmeta(db, "ai_state", "容量達上限：停止新增 AI 工作" if storage_blocked else "PUBLICATION_PAUSED：緊急停止新 AI 結果")
            setmeta(db, "last_successful_run", now())
            daily_check(db, cfg)
        print(jdump(build(db, cfg, sources, args.out)))
    finally:
        db.close()


if __name__ == "__main__":
    main()
