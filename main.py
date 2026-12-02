import html
import json
import os
import random
import re
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from curl_cffi import requests as cr

# ============================ KONFIGURACJA ============================
DEAL_PCT = 0.80      # alert, gdy cena <= typowa cena * DEAL_PCT (okazja)
SUSPECT_PCT = 0.60   # poniżej tego alert dostaje ⚠️ (ryzyko oszustwa/blokady)
FLOOR_PCT = 0.45     # poniżej tego = akcesoria/śmieci/oszustwa, ignoruj
MIN_BATTERY = 80     # minimalna kondycja baterii (%), jeśli podana w ogłoszeniu
ALLOW_UNKNOWN_STORAGE = True   # brak podanej pamięci = przepuszczaj
AUTO_MEDIAN = True   # typowa cena korygowana medianą z bieżących ofert
MEDIAN_MIN_SAMPLES = 8
MAX_AGE_H = 12       # nie alarmuj o ogłoszeniach starszych niż X godzin
ENABLE_OLX = True
ENABLE_VINTED = True
SEEN_MAX = 8000
BUDGET_S = 150       # twardy limit czasu jednego przebiegu (sekundy)

# ref = typowa cena wywoławcza na OLX (listopad 2026); alert gdy cena <= ref*DEAL_PCT.
# gb = minimalna pamięć, bat = filtr baterii, junk = odrzucaj akcesoria po tytule.
PH = r"i\s?phon|\biph\b|apple"
NOT_PRO = r"(?<![a-z])(pro|mini|max|plus|promax)(?![a-z])|promax"
# AirPods: pojedyncze słuchawki, samo etui i typowe słowa z ogłoszeń podróbek
AIRPODS_BAD = (r"\bmax\b|jedn\w+\s+słuchawk|(?<![a-z])(lewa|prawa|lewy|prawy)(?![a-z])|samo etui|etui ładując"
               r"|tylko etui|super cena|(?<![a-z])hit(?![a-z])|do iphone ?1[78]|zafoliowan|nieotwier|nieotwar"
               r"|hurt|replika|kopia|1:1|clone")
# Switch: konsole po przeróbce (modchip/CFW) i wersje Lite/V1/V2 mają inną cenę
SWITCH_MOD = (r"cfw|cwf|picofly|przer[óo]b|modchip|mod\s?chip|atmosphere|hwfly|rp2040|tinfoil"
              r"|(?<![a-z])chip|modowan|(?<![a-z])lite(?![a-z])")
MODELS = [
    {"name": "iPhone 13", "query": "iphone 13", "inc": [PH, r"(?<!\d)13(?!\d)"],
     "exc": NOT_PRO, "ref": 750, "gb": 128, "bat": True, "junk": True},
    {"name": "iPhone 14", "query": "iphone 14", "inc": [PH, r"(?<!\d)14(?!\d)"],
     "exc": NOT_PRO, "ref": 900, "gb": 128, "bat": True, "junk": True},
    {"name": "iPhone 14 Pro", "query": "iphone 14 pro", "inc": [PH, r"(?<!\d)14\s*pro(?![a-z])"],
     "exc": r"(?<![a-z])max(?![a-z])|promax|pro\s*max", "ref": 1250, "gb": 128, "bat": True, "junk": True},
    {"name": "iPhone 15", "query": "iphone 15", "inc": [PH, r"(?<!\d)15(?!\d)"],
     "exc": NOT_PRO, "ref": 1350, "gb": 128, "bat": True, "junk": True},
    {"name": "iPhone 15 Pro", "query": "iphone 15 pro", "inc": [PH, r"(?<!\d)15\s*pro(?![a-z])"],
     "exc": r"(?<![a-z])max(?![a-z])|promax|pro\s*max", "ref": 1700, "gb": 128, "bat": True, "junk": True},
    {"name": "iPhone 16", "query": "iphone 16", "inc": [PH, r"(?<!\d)16(?!\d)"],
     "exc": NOT_PRO + r"|16\s?e(?![a-z0-9])", "ref": 1900, "gb": 128, "bat": True, "junk": True},
    {"name": "MacBook Air M1", "query": "macbook air m1", "inc": [r"mac\s?book\s?air", r"\bm1\b"],
     "exc": r"\bm[234]\b|a1370|201[0-9]|intel|\bi[357]\b|(?<![a-z])pro(?![a-z])",
     "ref": 1900, "gb": None, "bat": True, "junk": False},
    {"name": "PlayStation 5", "query": "ps5 konsola", "inc": [r"ps\s?5|playstation\s?5"],
     "exc": r"(?<![a-z])pro(?![a-z])|portal|ps\s?4", "ref": 2400, "gb": None, "bat": False, "junk": False},
    {"name": "Xbox Series X", "query": "xbox series x", "inc": [r"series\s?x|xbox\s?x(?![a-z])"],
     "exc": r"series\s?s(?![a-z])", "ref": 3000, "gb": None, "bat": False, "junk": False},
    {"name": "Xbox Series S", "query": "xbox series s", "inc": [r"series\s?s(?![a-z])|xbox\s?s(?![a-z])"],
     "exc": r"series\s?x|xbox\s?one|one\s?s(?![a-z])", "ref": 1500, "gb": None, "bat": False, "junk": False},
    {"name": "MacBook Air M2", "query": "macbook air m2", "inc": [r"mac\s?book\s?air", r"\bm2\b"],
     "exc": r"\bm[134]\b|a1370|intel|(?<![a-z])pro(?![a-z])",
     "ref": 2700, "gb": None, "bat": True, "junk": False},
    {"name": "iPad 10. gen", "query": "ipad 10 gen",
     "inc": [r"i\s?pad", r"(?<!\d)10(?!\d)\s*(gen|th)|gen\w*\.?\s*10(?!\d)"],
     "exc": r"(?<![a-z])(pro|air|mini)(?![a-z])|(?<!\d)[789]\s*(gen|th)|gen\w*\.?\s*[789](?!\d)",
     "ref": 1150, "gb": None, "bat": True, "junk": True},
    {"name": "Switch OLED", "query": "nintendo switch oled", "inc": [r"switch", r"oled"],
     "exc": SWITCH_MOD, "ref": 900, "gb": None, "bat": False, "junk": True},
    {"name": "AirPods Pro 2", "query": "airpods pro 2",
     "inc": [r"air\s?pods", r"(?<![a-z])pro(?![a-z])", r"(?<!\d)2(?!\d)|2nd|\bii\b"],
     "exc": AIRPODS_BAD + r"|(?<!\d)3(?!\d)|pro\s*3|1\s*gen|pro\s*1|2025|2026",
     "ref": 300, "floor": 0.65, "suspect": 0.72, "median": False,
     "gb": None, "bat": False, "junk": True},
    {"name": "AirPods Pro 3", "query": "airpods pro 3",
     "inc": [r"air\s?pods", r"(?<![a-z])pro(?![a-z])", r"(?<!\d)3(?!\d)|\b3rd"],
     "exc": AIRPODS_BAD + r"|(?<!\d)2(?!\d)|pro\s*2|(?<!\d)1(?!\d)",
     "ref": 650, "floor": 0.70, "suspect": 0.75, "median": False,
     "gb": None, "bat": False, "junk": True},
]

# Twarda czarna lista (regex, bez rozróżniania wielkości liter) - tytuł + opis.
BLACKLIST = [
    r"pękni", r"uszkodz", r"zablokowan", r"icloud", r"na (części|czesci)", r"dawca",
    r"zamiennik", r"porysowan", r"zbit", r"rozbit", r"(brak|bez) face ?id",
    r"nie ?dzia[łl]a", r"odnowion", r"z eksploatacji", r"\bkomis", r"\bsalon",
    r"\braty\b", r"\bzamian", r"\b(zamieni|wymieni)[ęe]", r"sim ?lock",
]
# Zwroty, które NIE oznaczają wady (usuwane z tekstu przed sprawdzeniem czarnej listy).
SAFE = [
    r"bez (blokad|blokady|icloud|uszkodze|wad|p[ęe]kni|rys|zarysowa|simlock|sim lock)\w*",
    r"brak (blokad|blokady|uszkodze|pękni|wad|rys)\w*",
    r"nie(uszkodzon|zablokowan)\w*",
    r"(clean|czysty|czyste|wolny|odblokowan)\w* ?icloud",
    r"icloud ?(clean|czysty|wolny|odblokowan|free)\w*",
]
JUNK = (r"^\s*(nowe?\s+)?(etui|case|szkło|szkla|folia|pokrowiec|obudowa|kabel|ładowarka|ladowarka"
        r"|wyświetlacz|wyswietlacz|ekran|bateria|płyta|plyta|słuchawk\w*)\b|\batrapa\b"
        r"|\b(etui|pokrowiec|szkło|folia|obudowa|case|wyświetlacz|ekran)\b.{0,30}\bdo\b")
# ======================================================================

SEEN_FILE = Path("seen.json")
IMPS = ["chrome120", "chrome123", "chrome124", "chrome131"]  # rotacja UA+TLS (spójna)
TG_TOKEN = os.environ.get("TG_TOKEN")
TG_CHAT = os.environ.get("TG_CHAT_ID")
TZ = ZoneInfo("Europe/Warsaw")
BL = [re.compile(p, re.I) for p in BLACKLIST]
SAFE_RE = [re.compile(p, re.I) for p in SAFE]
JUNK_RE = re.compile(JUNK, re.I)
BAT_RE = [
    re.compile(r"(?:bateri\w*|kondycj\w*|\bbat\b\.?|battery|health)[^\d%\n]{0,25}(\d{2,3})\s*%", re.I),
    re.compile(r"(\d{2,3})\s*%\s*(?:bateri\w*|kondycj\w*|\bbat\b|battery)", re.I),
]


def jitter(a=1.0, b=2.5):
    time.sleep(random.uniform(a, b))


def new_session():
    s = cr.Session(impersonate=random.choice(IMPS))
    s.headers.update({"Accept-Language": "pl-PL,pl;q=0.9,en;q=0.5"})
    return s


def vinted_refresh(s):
    s.cookies.clear()
    s.get("https://www.vinted.pl/", timeout=12)
    jitter(0.8, 1.5)


def get(s, url, refresh=None, **kw):
    for i in range(3):
        try:
            r = s.get(url, timeout=12, **kw)
            if r.status_code == 200:
                return r
            print(f"[{r.status_code}] {url}", file=sys.stderr)
            if r.status_code in (401, 403) and refresh:
                refresh(s)
            if r.status_code in (401, 403, 429, 500, 502, 503, 504):
                time.sleep(2 * 2 ** i + random.random())
                continue
            return None
        except Exception as e:
            print(f"[ERR] {url}: {e}", file=sys.stderr)
            time.sleep(2 ** i + random.random())
    return None


def clean(t):
    return re.sub(r"<[^>]+>", " ", html.unescape(t or ""))


def to_ts(v):
    try:
        ts = datetime.fromisoformat(v) if isinstance(v, str) else datetime.fromtimestamp(int(v), timezone.utc)
        return ts if ts.tzinfo else ts.replace(tzinfo=TZ)
    except Exception:
        return None


def fetch_olx(s, m):
    r = get(s, "https://www.olx.pl/api/v1/offers/", params={
        "offset": 0, "limit": 40, "query": m["query"], "sort_by": "created_at:desc"},
        headers={"Accept": "application/json", "Referer": "https://www.olx.pl/"})
    if r is None:
        return None
    try:
        data = r.json().get("data", [])
    except Exception:
        return None
    out = []
    for o in data:
        price = state = None
        for p in o.get("params", []):
            v = p.get("value") or {}
            if p.get("key") == "price":
                price = v.get("value")
            elif p.get("key") == "state":
                state = v.get("key")
        try:
            price = float(price)
        except (TypeError, ValueError):
            price = None
        city = ((o.get("location") or {}).get("city") or {}).get("name")
        rock = (o.get("delivery") or {}).get("rock")
        courier = (o.get("contact") or {}).get("courier")
        if isinstance(rock, dict):
            dlv = bool(rock.get("active"))      # przesyłka OLX aktywna?
        elif isinstance(courier, bool):
            dlv = courier
        else:
            dlv = None                          # brak danych - nie punktujemy
        out.append({"src": "OLX", "id": f"olx:{o['id']}", "title": o.get("title", ""),
                    "desc": clean(o.get("description")), "price": price, "state": state,
                    "url": o.get("url"), "ts": to_ts(o.get("created_time")), "city": city,
                    "user_id": (o.get("user") or {}).get("id"), "olx_delivery": dlv})
    return out


def fetch_vinted(s, m):
    r = get(s, "https://www.vinted.pl/api/v2/catalog/items", refresh=vinted_refresh,
            params={"search_text": m["query"], "order": "newest_first", "per_page": 30, "page": 1},
            headers={"Accept": "application/json, text/plain, */*",
                     "Referer": "https://www.vinted.pl/catalog"})
    if r is None:
        return None
    try:
        items = r.json().get("items", [])
    except Exception:
        return None
    out = []
    for it in items:
        p = it.get("price")
        try:
            price = float(p["amount"] if isinstance(p, dict) else p)
        except (TypeError, ValueError, KeyError):
            price = None
        t = ((it.get("photo") or {}).get("high_resolution") or {}).get("timestamp")
        out.append({"src": "Vinted", "id": f"vinted:{it['id']}", "title": it.get("title", ""),
                    "desc": "", "price": price, "state": None, "url": it.get("url"),
                    "ts": to_ts(t) if t else None, "city": None, "_vid": it["id"]})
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


def battery(text):
    vals = [int(x) for rx in BAT_RE for x in rx.findall(text) if 50 <= int(x) <= 100]
    return min(vals) if vals else None


def passes_text(it, m):
    title = it["title"]
    tl = title.lower()
    full = f"{title} {it['desc']}".lower()
    for p in SAFE_RE:
        full = p.sub(" ", full)
    if any(p.search(full) for p in BL):
        return False
    if not all(re.search(p, tl) for p in m["inc"]):
        return False
    if m.get("exc") and re.search(m["exc"], tl):
        return False
    if m.get("junk") and JUNK_RE.search(tl):
        return False
    if it.get("state") == "damaged":
        return False
    if m.get("gb"):
        vals = storage_gb(title) or storage_gb(it["desc"])
        if vals:
            if max(vals) < m["gb"]:
                return False
        elif not ALLOW_UNKNOWN_STORAGE:
            return False
    if m.get("bat"):
        b = battery(f"{title} {it['desc']}")
        if b is not None and b < MIN_BATTERY:
            return False
    return True


def pct(m, key):
    return m.get(key, {"deal": DEAL_PCT, "floor": FLOOR_PCT, "suspect": SUSPECT_PCT}[key])


def eff_ref(items, m):
    ref = m["ref"]
    if not AUTO_MEDIAN or m.get("median") is False:
        return ref
    ps = [i["price"] for i in items
          if i["price"] and pct(m, "floor") * ref <= i["price"] <= 2 * ref and passes_text(i, m)]
    if len(ps) < MEDIAN_MIN_SAMPLES:
        return ref
    return min(max(statistics.median(ps), 0.75 * ref), 1.25 * ref)


def zone(price, ref, m):
    if price is None:
        return None
    r = price / ref
    if r < pct(m, "floor") or r > pct(m, "deal"):
        return None
    return "suspect" if r < pct(m, "suspect") else "deal"


# ========================= RISK SCORE (tylko OLX) =========================
# UWAGA: adresy ocen użytkownika poniżej to najlepsze przypuszczenie (OLX nie ma
# publicznej dokumentacji). Gdy żaden nie zwróci liczby ocen, kryterium (1) jest po
# prostu pomijane - bot nigdy nie dolicza punktów na podstawie braku danych.
RISK_RATINGS_URLS = [
    "https://www.olx.pl/api/v1/users/{uid}/ratings/",
    "https://www.olx.pl/api/v2/users/{uid}/ratings/",
    "https://www.olx.pl/api/v1/users/{uid}/",
]
RISK_NEW_CHEAP_PCT = 0.65   # "Nowe" + cena poniżej 65% typowej = podejrzane
RISK_LEVELS = ((45, "🔴 wysokie"), (20, "🟡 średnie"), (0, "🟢 niskie"))
USED_RE = re.compile(
    r"(?<!nie)u[żz]ywan|po u[żz]ytkowaniu|[śs]lady u[żz]ytkowania|drugiej r[ęe]ki|wykorzystywan"
    r"|eksploatowan|zarysowan|ma \d+ (miesi|lat|rok)|kondycj\w* bateri|bateria \d{2}", re.I)
SHIP_RE = re.compile(r"wysy[łl]k|wy[śs]l[ęe]|kurier|paczkomat|inpost|\bdpd\b|\bdhl\b|przesy[łl]k|dostaw", re.I)
SHIP_ONLY_RE = re.compile(
    r"(tylko|wy[łl][ąa]cznie)\s+(wysy[łl]k|kurier|przesy[łl]k)|bez odbioru|brak odbioru|nie odbieram"
    r"|odbi[óo]r\w*\s+osobist\w*\s+(nie|brak|niemo[żz]liw)|nie ma (mo[żz]liwo[śs]ci )?odbioru", re.I)
GENERIC_RE = [re.compile(p, re.I) for p in (
    r"dzia[łl]a bezproblemowo", r"w pe[łl]ni sprawn\w+ i gotow", r"gotow\w+ do (dalszego )?(u[żz]ytkowania|gry|pracy|u[żz]ytku)",
    r"zapewnia (bardzo )?(dobr|wysok|doskona|intensywn)\w*", r"(idealn|doskona[łl]|[śs]wietn)\w+ (wyb[óo]r|rozwi[ąa]zanie|opcj|propozycj)",
    r"doskonale sprawdzi si", r"oferuj\w* (na sprzeda[żz]|do sprzeda[żz]y)", r"zapraszam do (kontaktu|zakupu|zapoznania)",
    r"nie wahaj si", r"serdecznie zapraszam", r"z przyjemno[śs]ci[ąa]", r"cieszy[ćc] si[ęe]", r"wysok\w+ jako[śs][ćc]",
    r"intensywne kol", r"niezawodn", r"(urz[ąa]dzenie|sprz[ęe]t) (by[łl]o |jest )?(wykorzystywan|u[żz]ywan)\w* sporadycznie",
    r"gwarantuj\w+", r"pe[łl]n\w+ funkcjonalno[śs]",
)]
_rate_cache = {}


def _find_count(obj, ctx=False):
    """Szuka liczby ocen/opinii w JSON-ie (klucze zawierające rating/review/opinion)."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            kl = str(k).lower()
            c = ctx or any(w in kl for w in ("rating", "review", "opinion"))
            if c and isinstance(v, int) and not isinstance(v, bool) and any(
                    w in kl for w in ("count", "total", "number", "num")):
                return v
            if c and isinstance(v, list) and kl in ("ratings", "reviews", "opinions"):
                return len(v)
            r = _find_count(v, c)
            if r is not None:
                return r
    elif isinstance(obj, list):
        for v in obj:
            r = _find_count(v, ctx)
            if r is not None:
                return r
    return None


def olx_ratings(s, uid):
    if uid in _rate_cache:
        return _rate_cache[uid]
    n = None
    for u in RISK_RATINGS_URLS:
        try:
            r = s.get(u.format(uid=uid), timeout=8,
                      headers={"Accept": "application/json", "Referer": "https://www.olx.pl/"})
            if r.status_code == 200:
                n = _find_count(r.json())
                if n is not None:
                    break
        except Exception:
            pass
    _rate_cache[uid] = n
    return n


def risk_score(it, m, ref, sess):
    """Zwraca {'score': 0-100, 'level': str, 'why': [powody]} dla ofert OLX, inaczej None."""
    if it["src"] != "OLX":
        return None
    pts, why = 0, []

    def add(p, txt):
        nonlocal pts
        pts += p
        why.append(f"+{p} {txt}")

    desc = it["desc"] or ""
    text = f"{it['title']} {desc}".lower()
    # (1) konto bez ocen
    if it.get("user_id") and olx_ratings(sess, it["user_id"]) == 0:
        add(20, "konto sprzedającego bez żadnej oceny")
    # (2) „Nowe” sprzeczne z opisem lub z ceną
    if it.get("state") == "new":
        if USED_RE.search(text):
            add(25, "parametr „Nowe”, ale opis wskazuje na używany sprzęt")
        if it["price"] and it["price"] / ref < RISK_NEW_CHEAP_PCT:
            add(25, f"„Nowe” przy cenie {round((1 - it['price'] / ref) * 100)}% poniżej rynku")
    # (3) ogólnikowy opis (szablonowe frazy / brak konkretów)
    if len(desc) >= 40:
        hits = sum(1 for p in GENERIC_RE if p.search(desc))
        if hits >= 3:
            add(25, f"ogólnikowy opis jak z AI ({hits} fraz-szablonów)")
        elif hits == 2:
            add(12, "częściowo szablonowy opis (2 frazy)")
        if len(desc) >= 180 and not re.search(r"\d", desc):
            add(10, "długi opis bez żadnych konkretów (liczb, dat, numerów)")
    # (4) wysyłka bez aktywnej przesyłki OLX
    if SHIP_RE.search(text) and it.get("olx_delivery") is False:
        add(20, "wzmianka o wysyłce, ale brak aktywnej przesyłki OLX")
        if SHIP_ONLY_RE.search(text):
            add(10, "sprzedawca nie przewiduje odbioru osobistego")
    score = min(pts, 100)
    level = next(lbl for th, lbl in RISK_LEVELS if score >= th)
    return {"score": score, "level": level, "why": why}
# ==========================================================================


def notify(it, m, ref, z):
    ts = it["ts"].astimezone(TZ).strftime("%d.%m.%Y %H:%M") if it["ts"] else "?"
    disc = round((1 - it["price"] / ref) * 100)
    bat = battery(f"{it['title']} {it['desc']}") if m.get("bat") else None
    head = "⚠️ PODEJRZANIE TANIO" if z == "suspect" else ("🔥 OKAZJA" if disc >= 35 else "✅ OKAZJA")
    lines = [f"{head}: <b>{html.escape(it['title'])}</b>",
             f"💰 <b>{it['price']:.0f} zł</b> (−{disc}% vs typowa ~{round(ref, -1):.0f} zł)",
             f"🏷 {m['name']} | {it['src']}" + (f" | {html.escape(it['city'])}" if it.get("city") else "")]
    if bat:
        lines.append(f"🔋 bateria {bat}%")
    rk = it.get("risk")
    if rk:
        lines.append(f"🛡 Ryzyko: <b>{rk['score']}/100</b> ({rk['level']})")
        lines += [f"  • {html.escape(w)}" for w in rk["why"]]
    lines += [f"🕒 {ts}", f"🔗 {it['url']}"]
    if z == "suspect":
        lines.append("Sprawdź: IMEI, blokada iCloud/konta, czy sprzęt jest oryginalny.")
    text = "\n".join(lines)
    for i in range(3):
        try:
            r = cr.post(f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage", json={
                "chat_id": TG_CHAT, "text": text, "parse_mode": "HTML",
                "disable_web_page_preview": False}, timeout=15)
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
    t0 = time.time()
    seeding = not SEEN_FILE.exists()
    seen_list = [] if seeding else json.loads(SEEN_FILE.read_text())
    seen = set(seen_list)
    sent = 0
    now = datetime.now(timezone.utc)

    def mark(i):
        if i not in seen:
            seen.add(i)
            seen_list.append(i)

    sources = []
    if ENABLE_OLX:
        sources.append(("OLX", new_session(), fetch_olx, None))
    if ENABLE_VINTED:
        vs = new_session()
        try:
            vinted_refresh(vs)
        except Exception as e:
            print(f"[Vinted session ERR] {e}", file=sys.stderr)
        sources.append(("Vinted", vs, fetch_vinted, vinted_desc))

    try:
        for name, sess, fetch, enrich in sources:
            fails = 0
            for m in MODELS:
                if time.time() - t0 > BUDGET_S:
                    print("Limit czasu - kończę ten przebieg", file=sys.stderr)
                    break
                if fails >= 2:
                    print(f"{name}: 2 błędy z rzędu - pomijam do następnego przebiegu", file=sys.stderr)
                    break
                jitter()
                items = fetch(sess, m)
                if items is None:
                    fails += 1
                    continue
                fails = 0
                ref = eff_ref(items, m)
                for it in items:
                    if it["id"] in seen:
                        continue
                    if seeding or not passes_text(it, m):
                        mark(it["id"])
                        continue
                    if it["ts"] and (now - it["ts"]).total_seconds() > MAX_AGE_H * 3600:
                        mark(it["id"])
                        continue
                    z = zone(it["price"], ref, m)
                    if not z:
                        mark(it["id"])
                        continue
                    if enrich:
                        jitter(0.6, 1.5)
                        enrich(sess, it)
                        if not passes_text(it, m):
                            mark(it["id"])
                            continue
                    try:
                        it["risk"] = risk_score(it, m, ref, sess)
                    except Exception as e:
                        print(f"[RISK ERR] {e}", file=sys.stderr)
                    if notify(it, m, ref, z):
                        sent += 1
                        mark(it["id"])
                        time.sleep(0.5)
    finally:
        SEEN_FILE.write_text(json.dumps(seen_list[-SEEN_MAX:]))
    print(f"seeding={seeding} sent={sent} seen={len(seen_list)} t={time.time() - t0:.0f}s")


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception as e:
        print(f"[FATAL] {e}", file=sys.stderr)
