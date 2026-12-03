from __future__ import annotations

import csv
import html
import io
import json
import os
import re
import shutil
import urllib.parse
from collections import defaultdict
from pathlib import Path

from .core import ROOT, STATUSES, digest, jdump, meta, now, quota_day, rows
from .screening import CLASSIFICATIONS, CLAIM_TYPES, eligible_claims_sql, public_screenings
from .verification import VERIFICATION_TYPES, SPECS, CRITERIA_LABELS, clean_reviews
from .people import ROLE_LABELS, ROUTING_LABELS, build_people, current_mentions, sync_known_mentions
from .backfill import progress as backfill_progress, public_triage


def esc(value):
    return html.escape(str(value or ""), quote=True)


def link(url, label):
    parsed = urllib.parse.urlsplit(str(url))
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        return esc(label)
    return f'<a href="{esc(url)}" target="_blank" rel="noopener noreferrer">{esc(label)} ↗</a>'


def document(title, content, cfg, prefix="", description="以原始證據、查核歷程與新聞版本，理解台灣公共議題。", path=""):
    site_url = cfg["site"]["url"].rstrip("/")
    canonical = f'{site_url}/{path}' if site_url else ""
    canonical_tag = f'<link rel="canonical" href="{esc(canonical)}"><meta property="og:url" content="{esc(canonical)}">' if canonical else ""
    navigation = [("", "今日觀測"), ("screening/", "查核初篩"), ("search/", "主張搜尋"), ("people/", "人物"), ("media/", "來源"), ("versions/", "版本追蹤"), ("tools/", "反極化工具")]
    nav = "".join(f'<a href="{prefix}{p or "./"}" {"aria-current=page" if path == p or p == "people/" and path.startswith(p) else ""}>{t}</a>' for p, t in navigation)
    paused = '<div class="pause" role="status">發布已暫停｜目前保留既有紀錄，停止新增 AI 查核結果。</div>' if not cfg["publication"]["enabled"] else ""
    return f'''<!doctype html>
<html lang="zh-Hant-TW"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(title)}｜公共言論觀測站</title><meta name="description" content="{esc(description)}"><meta name="color-scheme" content="light">
<meta property="og:type" content="website"><meta property="og:locale" content="zh_TW"><meta property="og:title" content="{esc(title)}｜公共言論觀測站"><meta property="og:description" content="{esc(description)}">
<meta property="og:image" content="{esc(site_url + '/assets/social.png' if site_url else prefix + 'assets/social.png')}"><meta property="og:image:width" content="1200"><meta property="og:image:height" content="630"><meta name="twitter:card" content="summary_large_image">{canonical_tag}
<link rel="icon" href="{prefix}assets/favicon.svg" type="image/svg+xml"><link rel="stylesheet" href="{prefix}assets/style.css">
<script src="{prefix}assets/app.js" defer></script></head><body data-root="{esc(prefix)}">
<a class="skip" href="#main">跳至主要內容</a><header class="header"><div class="header-inner"><a class="brand" href="{prefix or './'}"><span class="mark" aria-hidden="true">◎</span><span>公共言論觀測站<small>PUBLIC DISCOURSE OBSERVATORY</small></span></a><nav aria-label="主選單">{nav}</nav><a class="header-status" href="{prefix}status/"><span class="dot"></span> 系統狀態</a></div></header>{paused}
<main id="main" class="container">{content}</main>
<footer><div class="container footer-inner"><div><a class="brand" href="{prefix or './'}">◎ 公共言論觀測站</a><p>證據優先，對所有立場適用相同標準。</p><small>AI 是證據分析工具，不是最終真理的裁判。</small></div><div class="footer-links"><a href="{prefix}charter/">查核憲章</a><a href="{prefix}methods/">方法與 Prompt</a><a href="{prefix}data/">開放資料</a><a href="{prefix}corrections/">回報與更正</a></div><p class="legal">本網站記錄系統觀察到的新聞版本，不保證捕捉所有中間修改。<br>新聞與影音著作權屬原權利人；僅公開必要節錄、來源及分析。</p></div></footer></body></html>'''


def public_runs(db):
    runs = rows(db, "SELECT id,claim_id,agent,round,model,model_version,template,input_hash,output,tokens,started_at,finished_at FROM agent_runs ORDER BY id")
    for r in runs:
        r["output"] = json.loads(r["output"])
        r["input_note"] = "完整請求含受著作權保護的來源文字，僅保存於加密營運狀態；公開模板、輸入 SHA-256、必要引文與輸出。"
    return runs


def export_data(db, cfg, sources):
    articles = rows(db, "SELECT * FROM articles ORDER BY first_seen DESC,id")
    claims = rows(db, "SELECT * FROM claims ORDER BY created_at DESC,id")
    versions = rows(db, "SELECT id,article_id,hash,title,observed_at,change_types,screenshot FROM versions ORDER BY id DESC")
    observations = rows(db, "SELECT id,article_id,version_hash,observed_at,change_types FROM observations ORDER BY id DESC")
    # Full article text and diffs stay private; bounded necessary excerpts only.
    for a in articles:
        v = db.execute("SELECT body FROM versions WHERE article_id=? AND hash=?", (a["id"], a["current_hash"])).fetchone()
        a["excerpt"] = (v[0] if v else "")[:cfg["collection"]["public_excerpt_chars"]]
        a["excerpt_note"] = "必要節錄；完整內容請閱讀原始來源"
        a["source_name"] = next((s["name"] for s in sources if s["id"] == a["source_id"]), a["source_id"])
    source_health = []
    for source in sources:
        primary_kind = "youtube" if source.get("kind") == "youtube" else "feed"
        stats = rows(db, "SELECT kind,count(*) attempts,sum(success) successes,max(created_at) last_attempt FROM health WHERE source_id=? GROUP BY kind", (source["id"],))
        recent = rows(db, "SELECT success,detail,created_at FROM health WHERE source_id=? AND kind=? ORDER BY id DESC LIMIT 1", (source["id"], primary_kind))
        source_health.append({**source, "health": stats, "latest": recent[0] if recent else None})
    usage = rows(db, "SELECT * FROM usage WHERE day=?", (quota_day(),))
    pending_articles = sum(a["extraction_state"] == "pending" for a in articles)
    status = {"built_at": now(), "last_collection": meta(db, "last_collection"), "last_successful_run": meta(db, "last_successful_run"), "ai_state": meta(db, "ai_state", "尚未執行 AI 查核"), "paused": not cfg["publication"]["enabled"], "today_checks": db.execute("SELECT count(*) FROM checks WHERE substr(created_at,1,10)=?", (now()[:10],)).fetchone()[0], "checks_total": db.execute("SELECT count(*) FROM checks").fetchone()[0], "pending_claims": sum(c["status"] == "尚未查核" or c["recheck"] for c in claims), "pending_articles": pending_articles, "usage": usage[0] if usage else {"day": quota_day(), "requests": 0, "tokens": 0, "reserved_tokens": 0}, "limits": cfg["ai"], "source_health": source_health, "failures": rows(db, "SELECT source_id,kind,detail,created_at FROM health WHERE success=0 ORDER BY id DESC LIMIT 50"), "timing_note": "GitHub Actions 排程可能延遲；無準時或完整收錄保證。每日查核統計以 UTC；API 額度以美西日期計算。"}
    status["last_daily_health"] = meta(db, "last_daily_health")
    status["backfill"] = backfill_progress(db)
    screenings = public_screenings(db)
    status["screening_counts"] = {label: sum(s["is_current"] and s["classification"] == key for s in screenings) for key, label in CLASSIFICATIONS.items()}
    status["pending_screening_articles"] = pending_articles
    status["verification_counts"] = {label: sum(bool(s["is_current"]) and key in s["verification_types"] for s in screenings) for key, label in VERIFICATION_TYPES.items()}
    status["pending_claims"] = db.execute("SELECT count(*) FROM claims WHERE (status='尚未查核' OR recheck=1) AND " + eligible_claims_sql()).fetchone()[0]
    data = {"schema_version": 3, "generated_at": now(), "articles": articles, "claims": claims, "versions": versions, "observations": observations, "occurrences": rows(db, "SELECT * FROM occurrences"), "evidence": rows(db, "SELECT * FROM evidence"), "checks": rows(db, "SELECT * FROM checks ORDER BY id DESC"), "corrections": rows(db, "SELECT * FROM corrections ORDER BY id DESC"), "polarization": rows(db, "SELECT * FROM polarization"), "status": status, "runs": public_runs(db), "screenings": screenings}
    data["person_mentions"] = current_mentions(db)
    data["article_triage"] = public_triage(db)
    triaged_ids = {t["article_id"] for t in data["article_triage"]}
    status["pending_extraction_articles"] = pending_articles
    status["pending_screening_articles"] = sum(a["extraction_state"] == "pending" and a["id"] not in triaged_ids for a in articles)
    sync_known_mentions(db, data)
    data["person_mentions"] = current_mentions(db)
    data["people"] = build_people(data)
    return data


def people_directory(people, prefix="../"):
    if not people:
        return '<p class="empty">尚待從來源文字辨識人物。未完成初篩的報導仍保留於首頁。</p>'
    return ''.join(f'<a class="directory-card person-card" data-person-name="{esc(p["name"])}" href="{prefix}people/{p["id"]}/"><h2>{esc(p["name"])}</h2><p>{p["article_count"]} 筆相關報導</p><div class="person-card-counts"><span>發言主張 {p["speaker_claim_count"]}</span><span>被指涉主張 {p["target_claim_count"]}</span></div><span>查看人物紀錄</span></a>' for p in people)


def person_content(person, data):
    content = '<a class="back" href="../">人物分類</a>' + header("PERSON IN THE RECORD", person["name"], "一般新聞、活動消息與意見也能歸屬人物，不必先建立查核主張。發言者、被指涉人物與文字提及分開呈現；歸屬不代表已核實原話或事實。同名人物尚未自動區分，別名不自動合併。")
    content += f'<div class="person-summary"><span><strong>{person["article_count"]}</strong> 相關報導</span><span><strong>{person["speaker_claim_count"]}</strong> 發言主張</span><span><strong>{person["target_claim_count"]}</strong> 被指涉主張</span></div>'
    content += '<div class="person-filters"><label>人物關聯 <select id="person-role-filter"><option value="">全部關聯</option>' + ''.join(f'<option value="{key}">{label}</option>' for key, label in ROLE_LABELS.items()) + '</select></label><label>初篩處理 <select id="person-routing-filter"><option value="">全部處理方式</option>' + ''.join(f'<option value="{key}">{esc(label)}</option>' for key, label in ROUTING_LABELS.items()) + '</select></label><label>主張查核狀態 <select id="person-status-filter"><option value="">全部狀態</option>' + ''.join(f'<option>{esc(s)}</option>' for s in STATUSES) + '</select></label><p id="person-result-count" role="status"></p></div><p class="muted">僅歸檔表示本次有限初篩未擷取到可查核主張，不是全文免查認證。尚待初篩的報導也可以先有人物歸屬。</p><div id="person-records">'
    articles = {a["id"]: a for a in data["articles"]}
    claims = {c["id"]: c for c in data["claims"]}
    for record in person["records"]:
        article = articles[record["article_id"]]
        related = [claims[cid] for cid in sorted(set(record["speaker_claim_ids"] + record["target_claim_ids"])) if cid in claims]
        statuses = sorted({c["status"] for c in related})
        event_url = '../../events/' + article["event_id"] + '/'
        content += f'<article class="record person-record" data-routing="{record["routing"]}" data-roles="{" ".join(record["roles"])}" data-statuses="{esc("|".join(statuses))}"><div class="record-top"><p class="meta-line">{esc(article["source_name"])} · {esc(article["published_at"] or "時間未確認")}</p><div class="person-role-labels">' + ''.join(badge(ROLE_LABELS[r]) for r in record["roles"]) + badge(record["routing_label"]) + '</div></div>'
        content += f'<h2><a href="{event_url}">{esc(article["title"])}</a></h2><p>{esc(article["excerpt"])}</p>'
        if related:
            content += '<ul class="person-claims">' + ''.join(f'<li><span>{"發言者關聯" if c["id"] in record["speaker_claim_ids"] else "被指涉關聯"}</span> · {badge(c["status"])}<p><a href="{event_url}#claim-{esc(c["id"])}">{esc(c["text"])}</a></p></li>' for c in related) + '</ul>'
        elif "mentioned" in record["roles"]:
            content += '<p class="muted">僅根據來源文字出現姓名建立關聯，未當成本人發言。</p>'
        else:
            content += '<p class="muted">人物出現在初篩紀錄中，目前沒有連結到可查核主張。</p>'
        for attribution in record["attributions"]:
            scope = "新聞標題" if attribution["scope"] == "headline" else "報導文字／轉述"
            method = "已辨識姓名的文字比對" if attribution["method"] == "known_name" else "AI 人物擷取，節錄已逐字核對"
            content += f'<details class="person-attribution"><summary>人物歸屬依據 · {scope}</summary><blockquote>{esc(attribution["excerpt"])}</blockquote><p>{method}；只證明來源有此文字，不代表內容為真。</p><small>來源版本 SHA-256 {esc(attribution["version_hash"])}</small></details>'
        content += f'<a class="small-link" href="{event_url}#screening">查看原始來源與初篩理由</a></article>'
    return content + '</div><p id="person-no-match" class="empty" hidden>沒有符合這組關聯與查核狀態的紀錄。</p>'


def header(kicker, title, text):
    return f'<div class="page-heading"><p class="eyebrow">{esc(kicker)}</p><h1>{esc(title)}</h1><p>{esc(text)}</p></div>'


def badge(status):
    return f'<span class="badge">{esc(status)}</span>'


def screening_card(record):
    scope = {"headline": "新聞標題", "reporter": "記者文字／轉述", "original": "AI 影音節錄，尚未獨立核實"}[record["scope"]]
    source_note = "原文已逐字核對" if record["excerpt_verified"] else "AI 節錄尚未獨立核實，不當成已驗證原話"
    reused = f'<p>沿用查核版本 ID：{record["reused_check_id"]}；這是既有結果，不代表新一輪查核。</p>' if record["reused_check_id"] else ""
    focus = f'<p><strong>事實類型：</strong>{esc(record["claim_type_label"])}' + (f' · 指涉對象：{esc(record["target"])}' if record["target"] else '') + '</p>'
    if record["verification_type_labels"]:
        focus += '<p><strong>查證面向：</strong>' + '、'.join(esc(t) for t in record["verification_type_labels"]) + '</p>'
    return f'<article class="screening-card" data-classification="{esc(record["classification"])}">{badge(record["classification_label"])}<p class="meta-line">{esc(scope)} · {esc(record["created_at"])} · {esc(record["classifier_version"])}</p><h3>{esc(record["text"])}</h3>{focus}<blockquote>{esc(record["excerpt"])}</blockquote><p><strong>分類理由：</strong>{esc(record["reason"])}</p><small>{esc(source_note)} · 初篩不判定事實真假。</small>{reused}<p><code>來源版本 SHA-256 {record["version_hash"]}</code></p></article>'


def triage_card(record):
    return f'<article class="screening-card">{badge("新聞級初步分流：" + record["classification_label"])}<blockquote>{esc(record["excerpt"])}</blockquote><p><strong>分流理由：</strong>{esc(record["reason"])}</p><small>節錄已逐字核對來源文字。這是歷史補處理的新聞級分流，待查內容仍須主張擷取及證據查核。</small><p><code>來源版本 SHA-256 {esc(record["version_hash"])}</code></p></article>'


def backfill_content(data):
    p = data["status"].get("backfill", {})
    if not p.get("started_at"):
        return ""
    return f'<section class="callout" id="historical-backfill"><h2>歷史新聞補處理進度</h2><p><strong>{p["completed"]} / {p["total"]}</strong> 篇已補處理或可沿用現行結果；剩餘 {p["remaining"]} 篇，需另行檢視 {p["needs_review"]} 篇，來源無法取得 {p["unavailable"]} 篇。</p><p>補人物歸屬與初步分流；一般資訊或純意見直接歸檔，待查事實維持原流程。來源不足不直接歸檔。進度隨後續排程及可用額度更新。</p></section>'


def verification_review_html(payload):
    reviews = clean_reviews(payload.get("verification_reviews"))
    content = ""
    for kind, review in reviews.items():
        state = "模型認為材料足夠" if review["sufficient"] else "仍缺必要材料"
        content += f'<details><summary>{esc(VERIFICATION_TYPES[kind])} · {state}</summary><p>以下為 AI 證據分析，不能單憑此判定事實為真。</p><p>{esc(review["analysis"] or "尚未提供分析")}</p><dl>'
        content += ''.join(f'<dt>{esc(CRITERIA_LABELS[key])}</dt><dd>{esc(review["criteria"].get(key) or "尚未提供")}</dd>' for key in SPECS[kind]["criteria"])
        content += f'</dl><p>限制：{esc(review["limitations"] or "未說明")}</p><p>引用證據 ID：{esc("、".join(review["evidence_ids"]) or "尚未提供")}</p></details>'
    return content


def event_page(event_id, articles, data, cfg):
    ids = {a["id"] for a in articles}
    occs = [o for o in data["occurrences"] if o["article_id"] in ids]
    cids = {o["claim_id"] for o in occs}
    active_claim_ids = {s["claim_id"] for s in data["screenings"] if s["article_id"] in ids and s["is_current"]}
    claims = [c for c in data["claims"] if c["id"] in active_claim_ids]
    body = '<a class="back" href="../../">← 返回今日觀測</a>' + header("EVENT RECORD / 事件紀錄", articles[0]["title"], "逐一查看原始來源、證據及公開分析。此為文字相似度初步合併的事件群組，不代表已確認同一事件。")
    people = [p for p in data.get("people", []) if any(r["article_id"] in ids for r in p["records"])]
    if people:
        body += '<nav class="person-links" aria-label="此事件相關人物"><strong>相關人物</strong>' + ''.join(f'<a href="../../people/{p["id"]}/">{esc(p["name"])}</a>' for p in people) + '</nav>'
    body += '<div class="event-layout"><div class="event-content">'
    body += '<section id="original"><h2><span>01</span> 原始新聞</h2>'
    for a in articles:
        body += f'<article class="source-box"><p class="meta-line">{esc(a["source_name"])} · {esc(a["kind"])} · {esc(a["published_at"] or "發布時間未確認")}</p><h3>{link(a["url"], a["title"])}</h3><p>記者／作者：{esc(a["author"] or "未取得")}</p><p>擷取：{esc(a["first_seen"])} · 可用狀態：{esc(a["availability"])}</p></article>'
    body += '</section><section><h2><span>02</span> 新聞截圖或必要引述</h2>'
    for a in articles:
        body += f'<blockquote>{esc(a["excerpt"] or "尚未取得可公開節錄。")}</blockquote><small>{esc(a["source_name"])}｜必要節錄，請以原始來源為準。</small>'
        shots = [v["screenshot"] for v in data["versions"] if v["article_id"] == a["id"] and v["screenshot"]]
        if shots:
            body += f'<img class="evidence-image" src="../../{esc(shots[0])}" alt="必要新聞區塊截圖">'
    body += '</section><section><h2><span>03</span> 原始影片及時間位置</h2>'
    videos = [a for a in articles if a.get("video_id") and re.fullmatch(r"[A-Za-z0-9_-]{11}", a["video_id"])]
    if not videos:
        body += '<p class="muted">尚未確認原始發言影片，不以新聞報導替代原始發言。</p>'
    for a in videos:
        matching = [o for o in occs if o["article_id"] == a["id"] and o["start_seconds"] is not None]
        for o in matching or [None]:
            start = max(0, o["start_seconds"] - 60) if o else 0
            end = o["end_seconds"] + 60 if o else None
            qs = urllib.parse.urlencode({"start": start, **({"end": end} if end else {})})
            body += f'<iframe class="video" loading="lazy" referrerpolicy="strict-origin-when-cross-origin" src="https://www.youtube-nocookie.com/embed/{a["video_id"]}?{qs}" title="{esc(a["title"])}" allowfullscreen></iframe>'
            body += f'<p>{link(a["url"], "完整原始影片")} · {esc("前後各60秒；時間位置為 AI 推估，未獨立核實" if o else "尚未取得發言位置；顯示完整影片")}</p>'
    body += '</section><section><h2><span>04</span> 逐字稿或必要節錄</h2>'
    originals = [o for o in occs if o["start_seconds"] is not None]
    body += ''.join(f'<blockquote>{esc(o["quote"])}</blockquote><small>來源：Gemini 影音分析；可能有轉錄及時間誤差，未獨立核實。</small>' for o in originals) or '<p class="muted">尚無經授權可公開的逐字稿；不補寫未取得的內容。</p>'
    body += '</section><section id="screening"><h2>查核必要性初篩</h2><p>先判斷是否有可查證內容，再決定是否送入六代理。分類不代表真假；混合意見與事實需拆開。</p>'
    current_screenings = [s for s in data["screenings"] if s["article_id"] in ids and s["is_current"]]
    triage = [t for t in data.get("article_triage", []) if t["article_id"] in ids and not any(s["article_id"] == t["article_id"] for s in current_screenings)]
    body += (''.join(screening_card(s) for s in current_screenings) + ''.join(triage_card(t) for t in triage)) or '<p class="muted">尚未完成初篩；等待 API 設定、額度或補跑。尚未初篩不代表不需要查核。</p>'
    history = [s for s in data["screenings"] if s["article_id"] in ids and not s["is_current"]]
    if history:
        body += '<details><summary>歷史初篩紀錄（舊版本或已被重新初篩取代）</summary>' + ''.join(screening_card(s) for s in history) + '</details>'
    body += '</section><section><h2><span>05</span> 可查核的事實主張</h2>'
    for c in claims:
        body += f'<article id="claim-{c["id"]}" class="claim-box">{badge(c["status"])}<h3>{esc(c["text"])}</h3><p>分析對象：{esc({"headline":"新聞標題","reporter":"記者文字／轉述","original":"AI 擷取原始影音，未獨立核實"}.get(c["scope"], c["scope"]))} · 報導提及人物：{esc(c["speaker"])}</p><p>{esc(c["context_key"])}</p><code>{c["id"]}</code></article>'
    if not claims:
        body += '<p class="muted">' + ('目前初篩沒有可送交六代理的主張；請查看一般報導、非事實或需補充脈絡的分類理由。' if current_screenings else '已完成新聞級初步分流，尚待主張擷取或補足脈絡。' if triage else '尚未完成初篩。收錄新聞不代表已完成查核。') + '</p>'
    body += '</section><section><h2><span>06</span> AI 查核摘要</h2>'
    body += ''.join(f'<article>{badge(c["status"])}<p>{esc(c["summary"] or "尚未查核；等待 API 設定或可用額度。")}</p></article>' for c in claims) or '<p>尚未查核。</p>'
    for claim in claims:
        latest = next((check for check in data["checks"] if check["claim_id"] == claim["id"]), None)
        if latest:
            body += verification_review_html(json.loads(latest["payload"]))
    body += '</section><section><h2><span>07</span> 原始證據</h2>'
    evidence = [e for e in data["evidence"] if e["claim_id"] in cids]
    for e in evidence:
        body += f'<article class="source-box"><h3>{link(e["url"], e["title"] or "來源文件")}</h3><blockquote>{esc(e["quote"])}</blockquote><p>{esc(e["reason"])} · {esc("官方網域" if e["primary_source"] else "其他網域")}</p><p>發布：{esc(e["published_at"] or "未確認")} · 擷取：{esc(e["fetched_at"])}</p><code>SHA-256 {e["body_hash"]}</code></article>'
    if not evidence:
        body += '<p>尚未取得可核對的證據。</p>'
    body += '</section><section><h2><span>08</span> 六代理完整查核紀錄</h2><p>第一輪獨立分析，第二輪交換證據；最終結論經發布關卡處理。模板與輸入雜湊公開，來源全文留於加密營運紀錄。</p>'
    runs = [r for r in data["runs"] if r["claim_id"] in cids]
    for r in runs:
        body += f'<details><summary>第 {r["round"]} 輪 · Agent {esc(r["agent"])} · {esc(r["model_version"])}</summary><p>{esc(r["started_at"])} → {esc(r["finished_at"])} · {r["tokens"]} tokens</p><pre>{esc(jdump(r["output"]))}</pre><details><summary>Prompt 與輸入 SHA-256</summary><pre>{esc(r["template"])}</pre><code>{r["input_hash"]}</code></details></details>'
    body += ('<p>尚未執行，沒有模擬代理輸出。</p>' if not runs else '') + '</section><section><h2><span>09</span> 反極化分析</h2><p>此為獨立的論述方式分析，不決定事實真假。</p>'
    pol = [p for p in data["polarization"] if p["article_id"] in ids]
    body += ''.join(f'<pre>{esc(json.dumps(json.loads(p["payload"]), ensure_ascii=False, indent=2))}</pre>' for p in pol) or '<p>尚未分析。正常政治批評與政治立場本身不是極化。</p>'
    body += '</section><section><h2><span>10</span> 新聞修改紀錄</h2><p>只記錄系統觀察到的版本；全文與完整差異不公開轉載。SHA-256 可驗證保存內容的完整性，不能證明新聞為真。</p><ol class="timeline">'
    for o in [o for o in data["observations"] if o["article_id"] in ids]:
        body += f'<li><time>{esc(o["observed_at"])}</time><strong>{esc("、".join(json.loads(o["change_types"])))}</strong><code>{o["version_hash"]}</code></li>'
    body += '</ol></section><section><h2><span>11</span> 查核歷史版本</h2>'
    checks = [c for c in data["checks"] if c["claim_id"] in cids]
    body += ''.join(f'<details><summary>{esc(c["created_at"])} · {esc(c["status"])}</summary><p>{esc(c["summary"])}</p><pre>{esc(json.dumps(json.loads(c["payload"]), ensure_ascii=False, indent=2))}</pre></details>' for c in checks) or '<p>尚無查核歷史。</p>'
    body += '</section></div><aside class="event-aside"><p class="eyebrow">EVIDENCE RECORD</p><h3>從來源開始閱讀</h3><p>保留脈絡、分歧與修正，讓每一步都有跡可循。</p><a href="../../corrections/">回報錯誤／申請重查 →</a><button class="share" type="button">複製永久網址</button><a href="../../data/public.json">下載公開紀錄 ↓</a></aside></div>'
    return document(articles[0]["title"], body, cfg, "../../", articles[0]["title"][:150], f"events/{event_id}/")


def markdown_plain(text):
    # Only trusted local Markdown; render paragraphs and preserve numbering without raw HTML execution.
    out = []
    for line in text.splitlines():
        if not line.strip():
            continue
        if line.startswith("# "):
            out.append(f'<h2>{esc(line[2:])}</h2>')
        else:
            out.append(f'<p>{esc(line)}</p>')
    return "".join(out)


def build(db, cfg, sources, out=None):
    out = Path(out or ROOT / "dist")
    out.mkdir(parents=True, exist_ok=True)
    (out / "assets").mkdir(exist_ok=True)
    (out / "data").mkdir(exist_ok=True)
    for asset in (ROOT / "web").iterdir():
        if asset.is_file():
            shutil.copy2(asset, out / "assets" / asset.name)
    shot_root = ROOT / "state/screenshots"
    if shot_root.exists():
        (out / "screenshots").mkdir(exist_ok=True)
        for shot in shot_root.glob("*.webp"):
            shutil.copy2(shot, out / "screenshots" / shot.name)
    data = export_data(db, cfg, sources)
    (out / "data/public.json").write_text(jdump(data), encoding="utf-8")
    (out / "data/status.json").write_text(jdump(data["status"]), encoding="utf-8")
    (out / "data/agents.json").write_text(jdump(data["runs"]), encoding="utf-8")
    (out / "data/screenings.json").write_text(jdump(data["screenings"]), encoding="utf-8")
    (out / "data/people.json").write_text(jdump(data["people"]), encoding="utf-8")
    attempts = rows(db, "SELECT id,task_key,agent,round,model,template,input_hash,state,started_at,finished_at FROM api_attempts ORDER BY id")
    (out / "data/api-attempts.json").write_text(jdump(attempts), encoding="utf-8")
    for name in ("articles", "claims", "evidence", "observations", "corrections", "screenings"):
        rs = data[name]
        fields = list(rs[0]) if rs else (["id", "batch_id", "article_id", "version_hash", "classification", "classification_label", "claim_type", "claim_type_label", "target", "verification_types", "verification_type_labels", "reason", "excerpt", "excerpt_verified", "scope", "claim_id", "reused_check_id", "classifier_version", "model", "created_at", "is_current"] if name == "screenings" else ["id"])
        with (out / "data" / f"{name}.csv").open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fields)
            writer.writeheader()
            # Formula injection prevention when people open CSV downloads in a spreadsheet.
            writer.writerows({k: (jdump(v) if isinstance(v, (list, dict)) else "'" + v if isinstance(v, str) and v.startswith(("=", "+", "-", "@", "\t", "\r")) else v) for k, v in r.items()} for r in rs)
    shutil.copy2(ROOT / "CHARTER.md", out / "data/CHARTER.md")
    shutil.copy2(ROOT / "prompts/meta-ai.md", out / "data/meta-ai-prompt.txt")
    prompts = {p.stem: p.read_text(encoding="utf-8") for p in (ROOT / "prompts").glob("*.md")}
    (out / "data/prompts.json").write_text(jdump(prompts), encoding="utf-8")
    homepage = '''<div class="masthead"><span>臺灣公共議題 · 開放證據</span><a href="status/">最近更新 <time id="last-update">載入中</time> ↗</a></div>
<section class="hero"><div><p class="eyebrow">FOLLOW THE EVIDENCE</p><h1>先看證據，<br>再下判斷<span>。</span></h1><p class="hero-description">追蹤公共言論，還原完整脈絡。<br>從原始新聞到查核歷程，讓每一個判斷都有依據。</p><a class="button dark" href="#latest">查看最新觀測 <span>↗</span></a><a class="text-link" href="charter/">閱讀查核憲章 →</a></div><div class="principle"><div class="orb" aria-hidden="true"><i></i><i></i><i></i><span>證據</span></div><div class="principle-foot"><span class="tiny-label">OUR STANDARD</span><p>同一把尺，適用所有立場。</p><a href="methods/">了解查核方法 ↗</a></div></div></section>
<div class="stats" id="stats"><div><span>收錄報導與影音</span><strong>—</strong></div><div><span>已完成查核</span><strong>—</strong></div><div><span>待查核主張</span><strong>—</strong></div><div><span>啟用資料來源</span><strong>—</strong></div></div>
<div class="content-layout"><section id="latest"><div class="section-heading"><div><p class="eyebrow">LATEST OBSERVATIONS</p><h2>最新觀測</h2></div><a href="search/">搜尋全部紀錄 ↗</a></div><div class="filter-bar"><div class="tabs" role="group" aria-label="內容類別"><button class="active" data-kind="all">全部</button><button data-kind="news">新聞</button><button data-kind="youtube">影音</button><button data-kind="checked">已有查核</button></div><label class="compact-select">來源 <select id="source-filter"><option value="">全部媒體</option></select></label></div><div id="records" aria-live="polite"><p class="muted">正在讀取公開紀錄…</p></div><button id="load-more" class="button outline" hidden>顯示更多紀錄</button></section><aside class="sidebar"><div class="note-panel"><span class="tiny-label">READING THIS SITE</span><h3>收錄 ≠ 已經查核</h3><p>每筆主張都會標示目前狀態。證據不足時，我們保留「無法判定」。</p><a href="methods/">八種查核狀態 →</a></div><div class="sidebar-block"><h3>一筆查核，如何形成？</h3><ol class="steps"><li><b>保留來源</b><span>原始報導與必要引述</span></li><li><b>六代理獨立分析</b><span>支持、反證、脈絡與來源</span></li><li><b>交叉檢驗證據</b><span>公開限制與未解分歧</span></li><li><b>持續追蹤修正</b><span>新聞版本與查核歷史</span></li></ol></div><div class="sidebar-block"><h3>來源運作狀態</h3><div id="source-summary"></div><a class="small-link" href="media/">查看收集成功率與缺漏 ↗</a></div><a class="tool-promo" href="tools/"><span>開放工具 ↗</span><h3>讓討論回到議題本身</h3><p>複製反極化分析 Prompt<br>在 Threads / Meta AI 使用。</p></a></aside></div>'''
    homepage = homepage.replace('<div class="content-layout">', '<section class="people-overview"><div class="section-heading"><h2>依人物查看</h2><a href="people/">全部人物分類</a></div><p class="muted">發言者與被指涉人物分開呈現；尚待辨識的報導可於下方查看。</p><div class="directory">' + people_directory(data["people"][:6], "") + '</div></section><div class="content-layout">', 1)
    homepage = homepage.replace('<label class="compact-select">來源', '<label class="compact-select person-select">人物 <select id="person-filter"><option value="">全部人物</option>' + ''.join(f'<option value="{p["id"]}">{esc(p["name"])}</option>' for p in data["people"]) + '<option value="unidentified">尚待辨識人物</option></select></label><label class="compact-select">來源', 1)
    homepage = backfill_content(data) + homepage
    pages = {"": ("今日觀測", homepage),
        "search/": ("議題與主張搜尋", header("SEARCH THE RECORD", "議題與主張搜尋", "搜尋報導標題、人物、具體主張與證據。所有結果來自已收錄的公開紀錄。") + '<form id="search-form" class="search-form"><label for="query">關鍵字</label><input id="query" name="q" type="search" placeholder="輸入議題、人物或主張…"><select id="status-filter" aria-label="查核狀態"><option value="">所有查核狀態</option>' + ''.join(f'<option>{s}</option>' for s in STATUSES) + '</select><button class="button dark">搜尋</button></form><div id="search-results" aria-live="polite"></div>'),
        "people/": ("人物分類", header("PEOPLE IN THE RECORD", "依人物查看言論與報導", "一般新聞也能先歸屬人物；歸屬與查核必要性分開處理。分開查看發言者、被指涉人物與文字提及，並依初篩處理方式篩選。新姓名須有來源依據，不提供人物誠信或極化排行榜。") + '<label class="people-search">搜尋人物 <input id="people-query" type="search" placeholder="輸入人物姓名" autocomplete="off"></label><p id="people-result-count" role="status"></p><div id="people-directory" class="directory">' + people_directory(data["people"]) + '</div><p id="people-no-match" class="empty" hidden>找不到這個姓名的現行人物分類；請到主張搜尋查看尚待辨識的報導。</p>'),
        "media/": ("新聞與影音來源", header("SOURCE TRANSPARENCY", "新聞與影音來源", "公開端點、存取限制、授權備註及各項收集成功率。啟用或停用不代表對媒體立場的評價。") + '<div id="media"></div>'),
        "versions/": ("新聞版本追蹤", header("OBSERVED VERSIONS", "新聞版本追蹤", "內容以 SHA-256 比對。相同內容不重複保存；返回舊內容仍記錄觀察時間。不保證捕捉所有中間修改，也不推測修改動機。") + '<div id="versions"></div>'),
        "tools/": ("反極化研究與工具", header("BETTER PUBLIC CONVERSATIONS", "反極化研究與工具", "觀察文字如何形成群體概括、敵我二分與身分排斥。論述方式與事實真偽分開處理。") + '<div class="callout"><h2>先看語句，再看脈絡</h2><p>正常政策批評、反中、親中、支持或反對政府，都不構成自動判定依據。不分析內心動機，不評分、不排行。</p></div><h2>Meta AI 分析 Prompt</h2><p>複製後貼到 Threads，附上文字來源與日期。</p><button class="button dark" id="copy-prompt">複製完整 Prompt ↗</button><pre id="meta-prompt">' + esc(prompts["meta-ai"]) + '</pre><h2>已發布的論述分析</h2><div id="polarization-results"></div>'),
        "charter/": ("公開查核憲章", header("THE CHARTER", "公開查核憲章", "以下十二條是系統查核、資料收集、AI 分析與自動發布的共同規範。") + '<article class="prose charter">' + markdown_plain((ROOT / "CHARTER.md").read_text(encoding="utf-8")) + '</article><a href="../data/CHARTER.md" download>下載 CHARTER.md ↓</a>'),
        "methods/": ("AI 方法與 Prompt", header("METHODS & AUDIT TRAIL", "AI 方法與 Prompt", "AI 的共識不是證據。每個代理獨立分析，再交叉檢驗已核對的來源。") + '<div class="prose"><h2>查核流程</h2><p>來源收集 → 主張擷取 → A–F 六代理第一輪獨立分析 → 程式擷取候選來源並逐字核對 → A–F 第二輪交叉檢驗 → 整合代理 → 保守發布關卡。每階段可續跑，429 停止保留佇列。</p><p>目前免費模式不啟用 Google Search grounding。候選網址可能來自模型記憶，只有實際取得且逐字核對的引文會標示已核對；網域與引文可核對不代表內容必然為真。官方 PDF、動態內容或無法辨識主文的來源，可能無法作為已驗證證據。</p><h2>原話與轉述</h2><p>新聞標題、記者文字與原始影音分開。Gemini 影音節錄與時間位置標示為 AI 推估，不自動宣稱已驗證。取得原始影片前，不將新聞轉述冒充原話。</p><h2>查核狀態</h2>' + ''.join(f'<p class="status-explanation">{badge(s)}</p>' for s in STATUSES) + '<h2>公開紀錄與著作權</h2><p>公開模型版本、執行時間、Prompt 模板、輸入雜湊、代理輸出、必要引文及證據核對結果。完整來源、文字差異及執行輸入保存於加密營運狀態，避免公開轉載新聞全文。六個代理使用同一模型，其錯誤並不獨立，不能以六份答案視為六個獨立來源。</p><h2>額度與排程</h2><p>本地每日上限是保守預算，不是 Google 保證提供的免費額度。實際配額依 AI Studio 專案。請使用未連結帳單的免費專案；程式不啟用帳單、不切換付費工具。GitHub 排程可能延遲或停用。</p></div>' + ''.join(f'<details><summary>Prompt：{esc(name)}</summary><pre>{esc(text)}</pre></details>' for name, text in prompts.items())),
        "data/": ("開放資料下載", header("OPEN DATA", "開放資料下載", "使用公開 JSON、CSV 與 Prompt 重現觀察結果。分析與程式採 MIT；原始新聞、影音與必要引述的權利屬原權利人。") + '<div class="download-grid">' + ''.join(f'<a class="download-card" href="../data/{p}" download><span>{esc(name)}</span><b>↓</b><small>{esc(p)}</small></a>' for name, p in [("全部公開紀錄", "public.json"), ("系統運作狀態", "status.json"), ("代理執行紀錄", "agents.json"), ("報導與影音", "articles.csv"), ("事實主張", "claims.csv"), ("原始證據", "evidence.csv"), ("版本觀察", "observations.csv"), ("更正紀錄", "corrections.csv"), ("所有 Prompt", "prompts.json"), ("最高查核憲章", "CHARTER.md")]) + '</div>'),
        "status/": ("系統運作狀態", header("SYSTEM STATUS", "系統運作狀態", "公開收集、查核、配額、待處理工作與失敗紀錄。此頁是最近一次成功建置的快照。") + '<div id="system-status"></div>'),
        "corrections/": ("錯誤回報與更正", header("CORRECTIONS & ACCOUNTABILITY", "錯誤回報與更正", "每項查核都可以修正。回報請附永久網址、主張 ID、錯誤位置與可核對的新證據。") + '<div class="callout"><h2>提交錯誤或重新查核</h2><p>透過 GitHub Issues 表單回報。管理員加上 recheck 標籤後由程式自動重新排隊；這是防濫用的操作控制，不是逐篇發布審核。</p>' + (link('https://github.com/' + cfg["site"]["repository"] + '/issues/new/choose', '開啟回報表單') if cfg["site"]["repository"] else '<p>尚未設定 GitHub 儲存庫；部署後此處會顯示回報入口。</p>') + '</div><h2>查核更正紀錄</h2><div id="corrections"></div>')}
    screening_content = header("SCREENING BEFORE FACT CHECKING", "查核必要性初篩", "優先查證對個人、團體的具體事實指控，以及對過往說法的澄清或否認。公開分類、指涉對象、理由與原文節錄。")
    screening_content += backfill_content(data)
    screening_content += '<div class="callout"><h2>先找出需要證據的指控與澄清</h2><p>具體說某人做過某事、某團體收過某筆款項、或否認自己曾說過某句話，都是優先候選。單純辱罵或政策評價不會因語氣強烈就送查。</p><p>澄清須對照當前說法、歷史原話與完整上下文；沒有找到紀錄不代表從未說過。已要求重新查核的案件先處理，其次為上述三類，其他可驗證事實保留一般順位。</p></div>'
    screening_content += '<div class="callout"><p>需要查核：送入六代理。非事實主張：不判定真假，可另做論述分析。需補充脈絡：保留待補資料。沿用既有查核：由程式精確比對脈絡、來源版本及證據狀態，不依立場或媒體名聲免查。</p><p>每篇最多初篩 ' + str(cfg["screening"]["max_items_per_article"]) + ' 項，模型擷取受內容及額度限制，不代表全文完全涵蓋。</p></div>'
    screening_content += '<h2>六個查證面向</h2><p>同一主張可以有多個面向；標註面向不表示已完成查核。指控與澄清仍優先。</p><div class="table-wrap"><table><thead><tr><th>面向</th><th>查證要求與限制</th></tr></thead><tbody>' + ''.join(f'<tr><td>{esc(spec["label"])}</td><td>{esc(spec["guidance"])}</td></tr>' for spec in SPECS.values()) + '</tbody></table></div>'
    screening_content += '<div class="screening-counts">' + ''.join(f'<span>{esc(label)} <strong>{count}</strong></span>' for label, count in data["status"]["screening_counts"].items()) + '</div>'
    screening_content += '<label>篩選分類 <select id="screening-filter"><option value="">全部分類</option>' + ''.join(f'<option value="{key}">{label}</option>' for key, label in CLASSIFICATIONS.items()) + '</select></label><div id="screening-results">'
    screening_content = screening_content.replace('<div id="screening-results">', '<label> 事實類型 <select id="claim-type-filter"><option value="">全部類型</option>' + ''.join(f'<option value="{key}">{label}</option>' for key, label in CLAIM_TYPES.items()) + '</select></label><div id="screening-results">')
    by_id = {a["id"]: a for a in data["articles"]}
    for screen in data["screenings"]:
        if screen["is_current"]:
            a = by_id[screen["article_id"]]
            screening_content += '<div class="screening-entry" data-category="' + screen["classification"] + '" data-claim-type="' + screen["claim_type"] + '" data-verification-types="' + esc(' '.join(screen["verification_types"])) + '"><p><a href="../events/' + a["event_id"] + '/#screening">' + esc(a["source_name"] + '｜' + a["title"]) + ' ↗</a></p>' + screening_card(screen) + '</div>'
    if not any(s["is_current"] for s in data["screenings"]):
        screening_content += '<p class="empty">尚未完成初篩；沒有使用示範分類資料。</p>'
    screening_content += '</div><p id="screening-no-match" hidden>沒有符合此分類的初篩紀錄。</p><h2>尚待初篩的報導與影音</h2><p>尚未初篩不代表免查；缺少 API 金鑰或額度時保留佇列。</p><ul>'
    for a in data["articles"]:
        if a["extraction_state"] == "pending" and not any(t["article_id"] == a["id"] for t in data.get("article_triage", [])):
            screening_content += f'<li><a href="../events/{a["event_id"]}/#screening">{esc(a["title"])}</a> · 報導 ID <code>{a["id"]}</code></li>'
    screening_content += '</ul><p><a href="../data/screenings.json">下載初篩 JSON ↓</a> · <a href="../data/screenings.csv">下載初篩 CSV ↓</a></p>'
    pages["screening/"] = ("查核必要性初篩", screening_content)
    if data.get("article_triage"):
        pages["screening/"] = ("查核必要性初篩", screening_content + '<h2>歷史新聞級初步分流</h2><p>待查事實維持主張擷取流程；這裡的分流不代表已完成查核。</p>' + ''.join('<p><a href="../events/' + by_id[t["article_id"]]["event_id"] + '/#screening">' + esc(by_id[t["article_id"]]["title"]) + '</a></p>' + triage_card(t) for t in data["article_triage"]))
    title, content = pages["data/"]
    pages["data/"] = (title, content + '<p><a href="../data/screenings.json" download>查核初篩 JSON ↓</a> · <a href="../data/screenings.csv" download>查核初篩 CSV ↓</a></p>')
    title, content = pages["methods/"]
    pages["methods/"] = (title, content.replace('來源收集 → 主張擷取', '來源收集 → 查核必要性初篩及主張擷取') + '<p><a href="../screening/">查看五類初篩、理由與原文節錄 →</a></p>')
    for person in data["people"]:
        pages[f'people/{person["id"]}/'] = (person["name"] + '｜人物紀錄', person_content(person, data))
    for path, (title, content) in pages.items():
        target = out / path / "index.html"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(document(title, content, cfg, "../" * path.count("/"), path=path), encoding="utf-8")
    groups = defaultdict(list)
    for a in data["articles"]:
        groups[a["event_id"]].append(a)
    for event_id, articles in groups.items():
        target = out / "events" / event_id / "index.html"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(event_page(event_id, articles, data, cfg), encoding="utf-8")
    urls = [*pages, *(f"events/{eid}/" for eid in groups)]
    base = cfg["site"]["url"].rstrip("/")
    (out / "sitemap.xml").write_text('<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">' + ''.join(f'<url><loc>{esc(base + "/" + p)}</loc></url>' for p in urls if base) + '</urlset>', encoding="utf-8")
    (out / "robots.txt").write_text('User-agent: *\nAllow: /\n' + (f'Sitemap: {base}/sitemap.xml\n' if base else ''), encoding="utf-8")
    (out / ".nojekyll").touch()
    (out / "404.html").write_text(document("找不到這個頁面", header("404", "找不到這個頁面", "請使用首頁或搜尋查找永久事件紀錄。"), cfg, base + "/" if base else "/"), encoding="utf-8")
    size = sum(p.stat().st_size for p in out.rglob("*") if p.is_file())
    if size > cfg["collection"]["max_public_mb"] * 1024 * 1024:
        raise RuntimeError("公開網站超過容量限制；拒絕部署，不刪除歷史")
    return {"articles": len(data["articles"]), "claims": len(data["claims"]), "events": len(groups), "public_bytes": size}
