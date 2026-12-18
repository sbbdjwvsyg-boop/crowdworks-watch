#!/usr/bin/env python3
"""CrowdWorks new task watcher - fetch & filter only (no browser, no clicking).
Usage: python3 watch.py [--dry-run] [--seen seen.json]
Dry-run prints hits without updating seen file.
"""
import argparse, html, json, re, sys, urllib.request, pathlib
URL = "https://crowdworks.jp/public/jobs/search?order=new&payment_type=task"
# Spec list from user + obvious gaps found in live test (plain 女性対象 etc.)
EXCLUDE = [
    "女性限定","成人女性","女性対象","女性のみ","女性専用","働く女性",
    "主婦","ママ","社会人限定","住宅ローン","結婚","育児","ペット",
    "妊娠","出産","子育て","既婚","未婚女性",
    # experience / history based eligibility that a 22yo male student living alone cannot meet
    "購入者","利用者限定","経験者","された方","したことがある方","お持ちの方",
    "リフォーム","流産","死産","別荘",
    # cosmetic / medical procedure experience (user said 2026-12-01: 整形系はやめて、普通のやつだけ)
    "整形","クリニック","施術","受けた方","美容医療","脱毛","手術を受けた","通院",
    # region mismatch (user lives in Saitama / Kanto)
    "関西在住","関西の方","関西限定","九州在住","北海道在住","東北在住","中部在住","中国地方在住","四国在住",
    # occupation-limited (user is a student; 「普通のやつだけ」per 2026-12-01)
    "店長","オーナー様限定","経営者限定","代表者限定","管理職限定","役員限定",
    # task-type exclusions (user 2026-12-01: only plain Q&A surveys; no impressions/collection/photo/store-visit tasks)
    "感想","教えてください","収集","検索結果","店頭","写真必須","写真アップ","撮影してください","動画を撮影",
    "口コミ","クチコミ","サイトを見て","レビューを書","モニター募集","大募集",
    # added 2026-12-05: filtering moved fully program-side (relay-only mode, user approved).
    # patterns the relay worker used to judge by hand:
    "関西出身","売却","持ち家","戸建て","教員限定","利用歴","契約歴","加入歴",
    "タワマン","分譲マンション","検討した方","神戸市",
    # parent / family-status premises (slipped through 2026-12-06) and photo-submission tasks
    "子連れ","お子さん","お子さま","保護者","お母さん","体験談","写真提出",
    "40代女性","30代女性","50代女性",
    "お葬式","あげた方","経験のある方","経験がある方","融資","売った経験","働いた方","ホワイトカラー",
    "50代限定","60代限定","40代限定","50代の方","60代の方",
    # user facts (2026-12-01): never signed up for fiber himself, no 格安SIM campaign since 2023-12
    "光回線","格安SIM","電話占い",
]
def fetch():
    req = urllib.request.Request(URL, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.read().decode("utf-8", errors="replace")
def parse(page):
    m = re.search(r'<div id="vue-container"[^>]*\sdata="([^"]*)"', page, re.S)
    if not m: raise RuntimeError("vue-container not found - page structure may have changed")
    data = json.loads(html.unescape(m.group(1)))
    return data["searchResult"]["job_offers"]
def classify(o):
    """Return 'survey' / 'experiment' / None. All filtering lives here (relay-only mode)."""
    jo, pay, ent = o["job_offer"], o["payment"]["task_payment"], o["entry"]["task_entry"]
    if jo["status"] != "released": return None
    if not ent["num_completed_tasks"] < ent["num_tasks"]: return None
    if pay["task_price"] < 10: return None
    # AI chat experiments are not plain surveys: flag them so the main agent
    # can surface them for the user's own decision (standing rule since 2026-12-04).
    if "チャット実験" in jo["title"]: return "experiment"
    text = jo["title"] + " " + jo["description_digest"]
    if any(w in text for w in EXCLUDE): return None
    return "survey"

import os, time, datetime
NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "crowdworks-yurin-s4my1y")
LOOP_SECONDS = int(os.environ.get("LOOP_SECONDS", "270"))
INTERVAL = int(os.environ.get("POLL_INTERVAL", "15"))

def title_key(title):
    """Series key: strip trailing batch numbers (e.g. '381-390', 'No.3', '第2回')
    so the same survey posted in numbered batches maps to one key.
    Digits elsewhere in the title (age ranges etc.) are kept."""
    t = title.strip()
    for _ in range(3):
        t2 = re.sub(r"(?:\s|　)*(?:\d[\d\s\-~〜－ー、,]*|No\.?\s*\d+|第\s*\d+\s*[回弾]|[\(（]\s*\d+\s*[\)）])\s*$", "", t)
        if t2 == t: break
        t = t2
    return re.sub(r"\s+", " ", t).strip()

def jst_day(offset=0):
    tz = datetime.timezone(datetime.timedelta(hours=9))
    d = datetime.datetime.now(tz) + datetime.timedelta(days=offset)
    return d.strftime("%Y%m%d")

def notify(hits):
    lines = [h["url"] for h in hits]
    msg = "\n".join(lines) + "\n\n" + "\n".join(
        f"{h['title']} \u00a5{h['price']} ({h['slots']})" for h in hits)
    payload = json.dumps({"topic": NTFY_TOPIC, "title": "CrowdWorks \u65b0\u7740\u30a2\u30f3\u30b1\u30fc\u30c8",
                          "message": msg, "priority": 4}).encode()
    req = urllib.request.Request(
        "https://ntfy.sh", data=payload,
        headers={"Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=20)

def run_loop():
    seen_path = pathlib.Path(__file__).with_name("seen.json")
    seen = set(json.loads(seen_path.read_text())) if seen_path.exists() else set()
    start = time.time()
    total = 0
    while True:
        try:
            offers = parse(fetch())
        except Exception as e:
            print(f"fetch error: {e}", flush=True)
            offers = []
        hits = []
        for o in offers:
            jid = o["job_offer"]["id"]
            if jid in seen:
                continue
            seen.add(jid)
            kind = classify(o)
            if kind:
                # Same-series dedup (user 2026-12-10: numbered batches of the
                # same survey kept notifying forever). One notification per
                # series per day; the title marker rides along in seen.json.
                key = title_key(o["job_offer"]["title"])
                marks = {f"t:{key}:{jst_day(0)}", f"t:{key}:{jst_day(-1)}"}
                if seen & marks:
                    print(f"skip same-series: {o['job_offer']['title']}", flush=True)
                    continue
                seen.add(f"t:{key}:{jst_day(0)}")
                hits.append({"id": jid, "title": o["job_offer"]["title"], "kind": kind,
                             "price": o["payment"]["task_payment"]["task_price"],
                             "url": f"https://crowdworks.jp/public/jobs/{jid}",
                             "slots": f'{o["entry"]["task_entry"]["num_completed_tasks"]}/{o["entry"]["task_entry"]["num_tasks"]}'})
        if hits:
            total += len(hits)
            try:
                notify(hits)
                print(f"notified {len(hits)} hits", flush=True)
            except Exception as e:
                print(f"notify error: {e}", flush=True)
            seen_path.write_text(json.dumps(sorted(seen, key=str)))
        if time.time() - start >= LOOP_SECONDS:
            break
        time.sleep(INTERVAL)
    seen_path.write_text(json.dumps(sorted(seen, key=str)))
    print(f"done: {total} hits this run", flush=True)

if __name__ == "__main__":
    run_loop()
