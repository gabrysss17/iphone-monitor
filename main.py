import html
import json
import os
import random
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from curl_cffi import requests as cr

# ===================== KONFIGURACJA =====================
MODELS = [
    {"name": "iPhone 13", "query": "iphone 13", "inc": r"(?<!\d)13(?!\d)",
     "exc": r"\b(pro|mini|max|plus)\b", "price": (500, 850)},
    {"name": "iPhone 14 Pro", "query": "iphone 14 pro", "inc": r"(?<!\d)14\s*pro\b",
     "exc": r"\bmax\b", "price": (500, 1100)},
    {"name": "iPhone 15", "query": "iphone 15", "inc": r"(?<!\d)15(?!\d)",
     "exc": r"\b(pro|plus|max)\b", "price": (500, 1100)},
    {"name": "iPhone 15 Pro", "query": "iphone 15 pro", "inc": r"(?<!\d)15\s*pro\b",
     "exc": r"\bmax\b", "price": (800, 1500)},
]
MIN_STORAGE_GB = 128
ALLOW_UNKNOWN_STORAGE = True  # brak podanej pamieci w ogloszeniu = przepuszczaj
BLACKLIST = ["pękni", "uszkodz", "zablokowan", "icloud", "na części", "dawca",
             "zamiennik", "porysowan", "zbit", "rozbit", "brak face id",
             "bez face id", "nie działa", "niedziała", "odnowion",
             "z eksploatacji", "komis", "salon", "raty", "zamiana", "zamienię"]
TITLE_JUNK = r"\b(etui|case|szkło|folia|pokrowiec|obudowa|kabel|ładowarka|atrapa)\b"
ENABLE_OLX = True
ENABLE_VINTED = True
SEEN_MAX = 6000
# ========================================================

SEEN_FILE = Path("seen.json")
IMPS = ["chrome120", "chrome123", "chrome124", "chrome131"]  # rotacja UA+TLS (spójna)
TG_TOKEN = os.environ.get("TG_TOKEN")
TG_CHAT = os.environ.get("TG_CHAT_ID")
TZ = ZoneInfo("Europe/Warsaw")
BL = [w.lower() for w in BLACKLIST]


def jitter(a=1.5, b=4.0):
    time.sleep(random.uniform(a, b))


def new_session():
    s = cr.Session(impersonate=random.choice(IMPS))
    s.headers.update({"Accept-Language": "pl-PL,pl;q=0.9,en;q=0.5"})
    return s


def vinted_refresh(s):
    s.cookies.clear()
    s.get("https://www.vinted.pl/", timeout=20)
    jitter(1, 2)


def get(s, url, refresh=None, **kw):
    for i in range(4):
        try:
            r = s.get(url, timeout=20, **kw)
            if r.status_code == 200:
                return r
            print(f"[{r.status_code}] {url}", file=sys.stderr)
            if r.status_code in (401, 403) and refresh:
                refresh(s)
            if r.status_code in (401, 403, 429, 500, 502, 503, 504):
                time.sleep(3 * 2 ** i + random.random() * 2)
                continue
            return None
        except Exception as e:
            print(f"[ERR] {url}: {e}", file=sys.stderr)
            time.sleep(2 ** i + random.random())
    return None


def clean(t):
    return re.sub(r"<[^>]+>", " ", html.unescape(t or ""))


def fetch_olx(s, m):
    r = get(s, "https://www.olx.pl/api/v1/offers/", params={
        "offset": 0, "limit": 40, "query": m["query"],
        "sort_by": "created_at:desc",
        "filter_float_price:from": m["price"][0],
        "filter_float_price:to": m["price"][1],
    }, headers={"Accept": "application/json", "Referer": "https://www.olx.pl/"})
    out = []
    if not r:
        return out
    for o in r.json().get("data", []):
        price = next((p["value"].get("value") for p in o.get("params", [])
                      if p.get("key") == "price"), None)
        try:
            ts = datetime.fromisoformat(o["created_time"])
        except Exception:
            ts = None
        out.append({"src": "OLX", "id": f"olx:{o['id']}", "title": o.get("title", ""),
                    "desc": clean(o.get("description")), "price": price,
                    "url": o.get("url"), "ts": ts})
    return out


def fetch_vinted(s, m):
    r = get(s, "https://www.vinted.pl/api/v2/catalog/items", refresh=vinted_refresh,
            params={"search_text": m["query"], "order": "newest_first",
                    "per_page": 30, "page": 1},
            headers={"Accept": "application/json, text/plain, */*",
                     "Referer": "https://www.vinted.pl/catalog"})
    out = []
    if not r:
        return out
    for it in r.json().get("items", []):
        p = it.get("price")
        try:
            price = float(p["amount"] if isinstance(p, dict) else p)
        except Exception:
            price = None
        t = (it.get("photo") or {}).get("high_resolution", {}).get("timestamp")
        ts = datetime.fromtimestamp(int(t), timezone.utc) if t else None
        out.append({"src": "Vinted", "id": f"vinted:{it['id']}", "title": it.get("title", ""),
                    "desc": "", "price": price, "url": it.get("url"), "ts": ts,
                    "_vid": it["id"]})
    return out


def vinted_desc(s, item):
    r = get(s, f"https://www.vinted.pl/api/v2/items/{item['_vid']}", refresh=vinted_refresh,
            headers={"Accept": "application/json, text/plain, */*"})
    if r:
        try:
            item["desc"] = clean(r.json()["item"].get("description"))
        except Exception:
            pass


def storage_gb(text):
    return [int(n) * (1024 if u.lower() == "tb" else 1)
            for n, u in re.findall(r"(\d+)\s*(gb|tb)\b", text, re.I)]


def ok(item, m):
    title, full = item["title"].lower(), f"{item['title']} {item['desc']}".lower()
    if any(w in full for w in BL):
        return False
    if not re.search(m["inc"], title) or re.search(m["exc"], title):
        return False
    if re.search(TITLE_JUNK, title):
        return False
    lo, hi = m["price"]
    if item["price"] is None or not (lo <= item["price"] <= hi):
        return False
    vals = storage_gb(item["title"]) or storage_gb(item["desc"])
    if vals:
        return max(vals) >= MIN_STORAGE_GB
    return ALLOW_UNKNOWN_STORAGE


def notify(item, model):
    ts = item["ts"].astimezone(TZ).strftime("%d.%m.%Y %H:%M") if item["ts"] else "?"
    text = (f"📱 <b>{html.escape(item['title'])}</b>\n"
            f"💰 {item['price']:.0f} zł\n"
            f"🏷 {model} | {item['src']}\n"
            f"🕒 {ts}\n"
            f"🔗 {item['url']}")
    for i in range(3):
        try:
            r = cr.post(f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage", json={
                "chat_id": TG_CHAT, "text": text, "parse_mode": "HTML",
                "disable_web_page_preview": False}, timeout=20)
            if r.status_code == 200:
                return True
            if r.status_code == 429:
                time.sleep(r.json().get("parameters", {}).get("retry_after", 5) + 1)
                continue
            print(f"[TG {r.status_code}] {r.text}", file=sys.stderr)
            return False
        except Exception as e:
            print(f"[TG ERR] {e}", file=sys.stderr)
            time.sleep(2 ** i)
    return False


def main():
    if not TG_TOKEN or not TG_CHAT:
        sys.exit("Brak TG_TOKEN / TG_CHAT_ID")
    seeding = not SEEN_FILE.exists()
    seen_list = json.loads(SEEN_FILE.read_text()) if not seeding else []
    seen = set(seen_list)
    sent = 0

    sources = []
    if ENABLE_OLX:
        sources.append((new_session(), fetch_olx, None))
    if ENABLE_VINTED:
        vs = new_session()
        try:
            vinted_refresh(vs)
        except Exception as e:
            print(f"[Vinted session ERR] {e}", file=sys.stderr)
        sources.append((vs, fetch_vinted, vinted_desc))

    for sess, fetch, enrich in sources:
        for m in MODELS:
            jitter()
            try:
                items = fetch(sess, m)
            except Exception as e:
                print(f"[FETCH ERR] {m['name']}: {e}", file=sys.stderr)
                continue
            for it in items:
                if it["id"] in seen:
                    continue
                if seeding:
                    seen.add(it["id"]); seen_list.append(it["id"])
                    continue
                if not ok(it, m):
                    seen.add(it["id"]); seen_list.append(it["id"])
                    continue
                if enrich:
                    jitter(0.8, 2)
                    enrich(sess, it)
                    if not ok(it, m):
                        seen.add(it["id"]); seen_list.append(it["id"])
                        continue
                if notify(it, m["name"]):
                    sent += 1
                    seen.add(it["id"]); seen_list.append(it["id"])
                    time.sleep(0.5)

    SEEN_FILE.write_text(json.dumps(seen_list[-SEEN_MAX:]))
    print(f"seeding={seeding} sent={sent} seen={len(seen_list)}")


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception as e:
        print(f"[FATAL] {e}", file=sys.stderr)
