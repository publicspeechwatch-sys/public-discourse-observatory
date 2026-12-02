"""Optional, operator-authorized necessary-region WebP capture; disabled by default."""
import argparse
import asyncio
from io import BytesIO
from pathlib import Path

from observatory.core import config, connect
from observatory.network import Client, safe_url


async def capture(article_id, db_path=None, cfg=None):
    from playwright.async_api import async_playwright
    from PIL import Image
    cfg = cfg or config()
    if not cfg["collection"]["screenshots_enabled"]:
        raise RuntimeError("請先確認該來源的截圖使用範圍及授權，再啟用 screenshots_enabled")
    db = connect(db_path)
    article = db.execute("SELECT * FROM articles WHERE id=?", (article_id,)).fetchone()
    if not article or article["kind"] != "news":
        raise ValueError("未找到新聞")
    import json
    from observatory.core import ROOT, digest
    sources = json.loads((ROOT / cfg["sources_file"]).read_text(encoding="utf-8"))
    source = next(s for s in sources if s["id"] == article["source_id"])
    if not source.get("screenshots_permitted"):
        raise RuntimeError("此來源尚未確認截圖使用範圍，拒絕擷取")
    client = Client(cfg)
    if not client.allowed(article["url"]):
        raise RuntimeError("robots.txt 不允許")
    async with async_playwright() as p:
        browser = await p.chromium.launch()
        page = await browser.new_page(viewport={"width": 1100, "height": 700}, java_script_enabled=False)
        async def route(request_route):
            req = request_route.request
            try:
                safe_url(req.url)
            except Exception:
                await request_route.abort()
                return
            if req.resource_type in ("media", "font", "websocket"):
                await request_route.abort()
            else:
                await request_route.continue_()
        await page.route("**/*", route)
        await page.goto(article["url"], wait_until="domcontentloaded", timeout=20000)
        heading = page.locator("h1").first
        box = await heading.bounding_box()
        if not box:
            raise ValueError("找不到必要標題區塊")
        image = await page.screenshot(clip={"x": max(0, box["x"]), "y": max(0, box["y"]), "width": min(box["width"], 1000), "height": min(box["height"] + 100, 300)})
        target = ROOT / "state/screenshots" / (digest(article["url"] + article["current_hash"]) + ".webp")
        target.parent.mkdir(parents=True, exist_ok=True)
        Image.open(BytesIO(image)).convert("RGB").save(target, "WEBP", quality=75)
        db.execute("UPDATE versions SET screenshot=? WHERE article_id=? AND hash=?", ("screenshots/" + target.name, article_id, article["current_hash"]))
        db.commit()
        await browser.close()
    db.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("article_id")
    asyncio.run(capture(parser.parse_args().article_id))
