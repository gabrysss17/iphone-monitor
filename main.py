import html
import json
import os
import random
import re
import statistics
import sys
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from curl_cffi import requests as cr


def _env_int(name, default):
    try:
        return int(float(os.environ.get(name) or default))
    except ValueError:
        return default


# ============================ KONFIGURACJA ============================
DEAL_PCT = 0.80        # cena <= typowa * DEAL_PCT = okazja
SUSPECT_PCT = 0.60     # poniżej tego oferta dostaje ⚠️ (ryzyko oszustwa/blokady)
FLOOR_PCT = 0.45       # poniżej tego = akcesoria/śmieci/oszustwa, ignoruj (można nadpisać per produkt)
MIN_BATTERY = 80       # minimalna kondycja baterii (%), jeśli podana w ogłoszeniu
ALLOW_UNKNOWN_STORAGE = True   # brak podanej pamięci = przepuszczaj
AUTO_MEDIAN = True     # typowa cena korygowana medianą z bieżących ofert
MEDIAN_MIN_SAMPLES = 8
ALL_MAX_PCT = 2.0      # tryb "all": pomijaj tylko absurdalnie drogie (> 2x typowa) oferty
FRESH_H = 4            # wysyłaj oferty dodane (created_time) w ostatnich X godzinach
FIRST_RUN_FRESH_H = 2  # j.w., ale gdy bot nie ma pamięci (pierwszy start): mniej wiadomości naraz
MAX_SEND_PER_CYCLE = 25   # nadmiar zostaje na następny cykl (nic nie ginie)
SEND_PAUSE_S = 1.1     # pauza między wiadomościami (limit Telegrama)
MAX_TG_FAILS_PER_OFFER = 3
ENABLE_OLX = True
ENABLE_VINTED = True
SEEN_MAX = 8000
CYCLE_BUDGET_S = 120   # maks. czas jednego cyklu pobierania
LOOP_MINUTES = _env_int("LOOP_MINUTES", 0)   # 0 = jeden przebieg; >0 = pętla przez tyle minut
INTERVAL_S = _env_int("INTERVAL_S", 60)      # przerwa między cyklami w trybie pętli
SESSION_TTL_S = 1200   # co ile odnawiać sesję HTTP
COOLDOWN_S = {"OLX": 120, "Vinted": 1800}    # pauza źródła po 2 błędach z rzędu
STARTUP_MESSAGE = True  # testowa wiadomość na Telegramie przy starcie (pętla lub ręczne uruchomienie)

# ref = typowa cena wywoławcza (używana jako punkt odniesienia; bot koryguje ją medianą z bieżących ofert).
# all = True  -> wysyłaj WSZYSTKIE świeże oferty z informacją o cenie (okazje, cena rynkowa, powyżej rynku).
# all = False -> wysyłaj tylko okazje (cena <= ref * DEAL_PCT).
# ref_up = o ile mediana może podnieść typową cenę (1.6 = do +60%, na wypadek skoku cen konsol).
PH = r"i\s?phon|\biph\b|apple"
NOT_PRO = r"(?<![a-z])(pro|mini|max|plus|promax)(?![a-z])|promax"
# AirPods: pojedyncze słuchawki, samo etui i typowe słowa z ogłoszeń podróbek
AIRPODS_BAD = (r"\bmax\b|jedn\w+\s+słuchawk|(?<![a-z])(lewa|prawa|lewy|prawy)(?![a-z])|samo etui|etui ładując"
               r"|tylko etui|super cena|(?<![a-z])hit(?![a-z])|do iphone ?1[78]|zafoliowan|nieotwier|nieotwar"
               r"|hurt|replika|kopia|1:1|clone")
# Switch: konsole po przeróbce (modchip/CFW) i wersje Lite mają inną cenę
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
    {"name": "MacBook Air M2", "query": "macbook air m2", "inc": [r"mac\s?book\s?air", r"\bm2\b"],
     "exc": r"\bm[134]\b|a1370|intel|(?<![a-z])pro(?![a-z])",
     "ref": 2700, "gb": None, "bat": True, "junk": False},
    {"name": "iPad 10. gen", "query": "ipad 10 gen",
     "inc": [r"i\s?pad", r"(?<!\d)10(?!\d)\s*(gen|th)|gen\w*\.?\s*10(?!\d)"],
     "exc": r"(?<![a-z])(pro|air|mini)(?![a-z])|(?<!\d)[789]\s*(gen|th)|gen\w*\.?\s*[789](?!\d)",
     "ref": 1150, "gb": None, "bat": True, "junk": True},
    # --- konsole: tryb "all" (wszystkie świeże oferty z informacją o cenie) ---
    {"name": "Switch OLED", "query": "nintendo switch oled", "inc": [r"switch", r"oled"],
     "exc": SWITCH_MOD, "ref": 900, "floor": 0.35, "ref_up": 1.6, "all": True,
     "gb": None, "bat": False, "junk": True},
    {"name": "PlayStation 5", "query": "ps5 konsola", "inc": [r"ps\s?5|playstation\s?5"],
     "exc": r"(?<![a-z])pro(?![a-z])|portal|ps\s?4", "ref": 2400, "floor": 0.35, "ref_up": 1.6, "all": True,
     "gb": None, "bat": False, "junk": False},
    {"name": "Xbox Series X", "query": "xbox series x", "inc": [r"series\s?x|xbox\s?x(?![a-z])"],
     "exc": r"series\s?s(?![a-z])", "ref": 3000, "floor": 0.35, "ref_up": 1.6, "all": True,
     "gb": None, "bat": False, "junk": False},
    {"name": "Xbox Series S", "query": "xbox series s", "inc": [r"series\s?s(?![a-z])|xbox\s?s(?![a-z])"],
     "exc": r"series\s?x|xbox\s?one|one\s?s(?![a-z])", "ref": 1500, "floor": 0.35, "ref_up": 1.6, "all": True,
     "gb": None, "bat": False, "junk": False},
    # --- słuchawki: filtr na podróbki ---
    {"name": "AirPods Pro 2", "query": "airpods pro 2",
     "inc": [r"air\s?pods", r"(?<![a-z])pro(?![a-z])", r"(?<!\d)2(?!\d)|2nd|\bii\b"],
     "exc": AIRPODS_BAD + r"|(?<!\d)3(?!\d)|pro\s*3|1\s*gen|pro\s*1|2025|2026",
     "ref": 300, "floor": 0.65, "suspect": 0.72, "median": False, "audio": True,
     "gb": None, "bat": False, "junk": True},
    {"name": "AirPods Pro 3", "query": "airpods pro 3",
     "inc": [r"air\s?pods", r"(?<![a-z])pro(?![a-z])", r"(?<!\d)3(?!\d)|\b3rd"],
     "exc": AIRPODS_BAD + r"|(?<!\d)2(?!\d)|pro\s*2|(?<!\d)1(?!\d)",
     "ref": 650, "floor": 0.70, "suspect": 0.75, "median": False, "audio": True,
     "gb": None, "bat": False, "junk": True},
]

# Twarda czarna lista (regex, bez rozróżniania wielkości liter) - tytuł + opis. ZAWSZE odrzuca.
BLACKLIST_HARD = [
    r"pękni", r"uszkodz", r"zablokowan", r"icloud", r"na (części|czesci)", r"dawca",
    r"zamiennik", r"porysowan", r"zbit", r"rozbit", r"(brak|bez) face ?id",
    r"nie ?dzia[łl]a", r"sim ?lock",
]
# Miękka lista: dla produktów z all=True NIE odrzuca, tylko dodaje punkty ryzyka i uwagę.
BLACKLIST_SOFT = {
    "odnowiony": r"odnowion", "z eksploatacji": r"z eksploatacji", "komis": r"\bkomis",
    "salon": r"\bsalon", "raty": r"\braty\b", "zamiana": r"\bzamian|\b(zamieni|wymieni)[ęe]",
}
# Zwroty, które NIE oznaczają wady (usuwane z tekstu przed sprawdzeniem czarnej listy).
SAFE = [
    r"bez (blokad|blokady|icloud|uszkodze|wad|p[ęe]kni|rys|zarysowa|simlock|sim lock)\w*",
    r"brak (blokad|blokady|uszkodze|pękni|wad|rys)\w*",
    r"nie(uszkodzon|zablokowan)\w*",
    r"(clean|czysty|czyste|wolny|odblokowan)\w* ?icloud",
    r"icloud ?(clean|czysty|wolny|odblokowan|free)\w*",
]
JUNK = (r"^\s*(nowe?\s+)?(etui|case|szkło|szkla|folia|pokrowiec|obudowa|kabel|ładowarka|ladowarka"
        r"|wyświetlacz|wyswietlacz|ekran|bateria|płyta|plyta)\b|\batrapa\b"
        r"|\b(etui|pokrowiec|szkło|folia|obudowa|case|wyświetlacz|ekran)\b.{0,30}\bdo\b")
# ======================================================================

SEEN_FILE = Path("seen.json")
IMPS = ["chrome120", "chrome123", "chrome124", "chrome131"]  # rotacja UA+TLS (spójna)
TG_TOKEN = os.environ.get("TG_TOKEN")
TG_CHAT = os.environ.get("TG_CHAT_ID")
TZ = ZoneInfo("Europe/Warsaw")
HARD_RE = [re.compile(p, re.I) for p in BLACKLIST_HARD]
SOFT_RE = [(lbl, re.compile(p, re.I)) for lbl, p in BLACKLIST_SOFT.items()]
SAFE_RE = [re.compile(p, re.I) for p in SAFE]
JUNK_RE = re.compile(JUNK, re.I)
BAT_RE = [
    re.compile(r"(?:bateri\w*|kondycj\w*|\bbat\b\.?|battery|health)[^\d%\n]{0,25}(\d{2,3})\s*%", re.I),
    re.compile(r"(\d{2,3})\s*%\s*(?:bateri\w*|kondycj\w*|\bbat\b|battery)", re.I),
]


# ============================ NARZĘDZIA ============================
def log(*a):
    print(*a, flush=True)


def err(msg):
    print(msg, file=sys.stderr, flush=True)


def trace(ctx):
    """Wypisuje kontekst i pełny traceback bieżącego wyjątku (nigdy nie przerywa programu)."""
    err(f"[EXC] {ctx}")
    traceback.print_exc()
    sys.stderr.flush()


def jitter(a=0.4, b=1.2):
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
            err(f"[{r.status_code}] {url}")
            if r.status_code in (401, 403) and refresh:
                refresh(s)
            if r.status_code in (401, 403, 429, 500, 502, 503, 504):
                time.sleep(2 * 2 ** i + random.random())
                continue
            return None
        except Exception as e:
            err(f"[ERR] {url}: {e}")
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


def ago(ts, now):
    if not ts:
        return ""
    mins = int((now - ts).total_seconds() // 60)
    if mins < 1:
        return " (przed chwilą)"
    if mins < 60:
        return f" ({mins} min temu)"
    return f" ({mins // 60} h {mins % 60} min temu)"


# ============================ POBIERANIE ============================
def fetch_olx(s, m):
    r = get(s, "https://www.olx.pl/api/v1/offers/", params={
        "offset": 0, "limit": 40, "query": m["query"], "sort_by": "created_at:desc"},
        headers={"Accept": "application/json", "Referer": "https://www.olx.pl/"})
    if r is None:
        return None
    try:
        data = r.json().get("data", [])
    except Exception:
        trace("JSON z OLX")
        return None
    out = []
    for o in data:
        try:
            price = state = None
            for p in o.get("params") or []:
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
            # ŚWIEŻOŚĆ: tylko created_time (pierwotne dodanie), NIE last_refresh_time / pushup_time
            created = to_ts(o.get("created_time"))
            user = o.get("user") or {}
            out.append({"src": "OLX", "id": f"olx:{o['id']}", "title": o.get("title") or "",
                        "desc": clean(o.get("description")), "price": price, "state": state,
                        "url": o.get("url"), "ts": created, "city": city,
                        "user_id": user.get("id"), "user_created": to_ts(user.get("created")),
                        "olx_delivery": dlv})
        except Exception:
            trace(f"parsowanie oferty OLX {o.get('id') if isinstance(o, dict) else '?'}")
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
        trace("JSON z Vinted")
        return None
    out = []
    for it in items:
        try:
            p = it.get("price")
            try:
                price = float(p["amount"] if isinstance(p, dict) else p)
            except (TypeError, ValueError, KeyError):
                price = None
            t = ((it.get("photo") or {}).get("high_resolution") or {}).get("timestamp")
            out.append({"src": "Vinted", "id": f"vinted:{it['id']}", "title": it.get("title") or "",
                        "desc": "", "price": price, "state": None, "url": it.get("url"),
                        "ts": to_ts(t) if t else None, "city": None, "_vid": it["id"]})
        except Exception:
            trace(f"parsowanie oferty Vinted {it.get('id') if isinstance(it, dict) else '?'}")
    return out


def vinted_desc(s, item):
    r = get(s, f"https://www.vinted.pl/api/v2/items/{item['_vid']}", refresh=vinted_refresh,
            headers={"Accept": "application/json, text/plain, */*"})
    if r:
        try:
            item["desc"] = clean(r.json()["item"].get("description"))
        except Exception:
            pass


# ============================ FILTRY ============================
def storage_gb(text):
    return [int(n) * (1024 if u.lower() == "tb" else 1)
            for n, u in re.findall(r"(\d+)\s*(gb|tb)\b", text, re.I)]


def battery(text):
    vals = [int(x) for rx in BAT_RE for x in rx.findall(text) if 50 <= int(x) <= 100]
    return min(vals) if vals else None


def _full_text(it):
    full = f"{it.get('title') or ''} {it.get('desc') or ''}".lower()
    for p in SAFE_RE:
        full = p.sub(" ", full)
    return full


def soft_hits(it):
    full = _full_text(it)
    return [lbl for lbl, rx in SOFT_RE if rx.search(full)]


def passes_text(it, m):
    title = it.get("title") or ""
    desc = it.get("desc") or ""
    tl = title.lower()
    full = _full_text(it)
    if any(p.search(full) for p in HARD_RE):
        return False
    if not m.get("all") and any(rx.search(full) for _, rx in SOFT_RE):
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
        vals = storage_gb(title) or storage_gb(desc)
        if vals:
            if max(vals) < m["gb"]:
                return False
        elif not ALLOW_UNKNOWN_STORAGE:
            return False
    if m.get("bat"):
        b = battery(f"{title} {desc}")
        if b is not None and b < MIN_BATTERY:
            return False
    return True


def pct(m, key):
    return m.get(key, {"deal": DEAL_PCT, "floor": FLOOR_PCT, "suspect": SUSPECT_PCT}[key])


def eff_ref(items, m):
    """Zwraca (typowa cena, liczba ofert użytych do mediany; 0 = cena stała z konfiguracji)."""
    ref = m["ref"]
    if not AUTO_MEDIAN or m.get("median") is False:
        return ref, 0
    ps = [i["price"] for i in items
          if i.get("price") and pct(m, "floor") * ref <= i["price"] <= 2.5 * ref and passes_text(i, m)]
    if len(ps) < MEDIAN_MIN_SAMPLES:
        return ref, 0
    med = statistics.median(ps)
    return min(max(med, 0.75 * ref), m.get("ref_up", 1.0) * ref), len(ps)


def zone(price, ref, m):
    """deal / suspect / market / above albo None (oferta pomijana)."""
    if price is None or not ref:
        return None
    r = price / ref
    if r < pct(m, "floor"):
        return None
    if m.get("all"):
        if r > ALL_MAX_PCT:
            return None
        if r <= pct(m, "deal"):
            return "suspect" if r < pct(m, "suspect") else "deal"
        return "market" if r <= 1.05 else "above"
    if r > pct(m, "deal"):
        return None
    return "suspect" if r < pct(m, "suspect") else "deal"


# ========================= RISK SCORE (tylko OLX) =========================
# UWAGA: adresy ocen użytkownika poniżej to najlepsze przypuszczenie (OLX nie ma
# publicznej dokumentacji). Gdy żaden nie zwróci liczby ocen, kryterium (1) jest po
# prostu pomijane - bot nigdy nie dolicza punktów na podstawie braku danych.
# Risk score NIGDY nie odrzuca oferty - tylko opisuje ryzyko w powiadomieniu.
RISK_RATINGS_URLS = [
    "https://www.olx.pl/api/v1/users/{uid}/ratings/",
    "https://www.olx.pl/api/v2/users/{uid}/ratings/",
    "https://www.olx.pl/api/v1/users/{uid}/",
]
RISK_OLD_ACCOUNT_DAYS = 730   # "stare konto" = założone dawniej niż 2 lata temu
RISK_AUDIO_PRICE_MAX = 650    # "nowe" słuchawki/AirPods taniej niż tyle = podejrzane
RISK_NEW_CHEAP_PCT = 0.65     # stan "Nowe" + cena poniżej 65% typowej = podejrzane
RISK_LEVELS = ((45, "🔴 wysokie"), (20, "🟡 średnie"), (0, "🟢 niskie"))
AI_POINTS = {1: 5, 2: 15, 3: 25}   # punkty za liczbę wykrytych fraz-szablonów

USED_RE = re.compile(
    r"(?<!nie)u[żz]ywan|po u[żz]ytkowaniu|[śs]lady u[żz]ytkowania|drugiej r[ęe]ki|wykorzystywan"
    r"|eksploatowan|zarysowan|ma \d+ (miesi|lat|rok)|kondycj\w* bateri|bateria \d{2}", re.I)
FACTORY_NEW_RE = re.compile(
    r"fabrycznie\s+now|zafoliowan|w folii|nieotwier|nieotwar|nierozpakowan|zapakowan|nieu[żz]ywan"
    r"|n[óo]wka|sealed|\bnow(e|y|a)\b", re.I)
PROOF_RE = re.compile(
    r"paragon|faktur|\bfv\b|dow[óo]d zakupu|potwierdzenie zakupu|\bsklep|media\s?expert|media\s?markt"
    r"|x-?kom|rtv\s?euro|euro\s?agd|apple\s?store|karta gwarancyjna", re.I)
NO_PROOF_RE = re.compile(r"(bez|brak|nie ma|nie mam|nie posiadam)\s+(paragon|faktur|dowod|potwierdzeni)\w*", re.I)
AUDIO_RE = re.compile(r"air\s?pods|earpods|earbuds|s[łl]uchawk|\bbuds\b|\bpods\b", re.I)
AUDIO_NOT_RE = re.compile(r"i\s?phone|xbox|ps\s?5|playstation|switch|mac\s?book|i\s?pad", re.I)
SHIP_RE = re.compile(r"wysy[łl]k|wy[śs]l[ęe]|kurier|paczkomat|inpost|\bdpd\b|\bdhl\b|przesy[łl]k|dostaw", re.I)
SHIP_ONLY_RE = re.compile(
    r"(tylko|wy[łl][ąa]cznie)\s+(wysy[łl]k|kurier|przesy[łl]k)|bez odbioru|brak odbioru|nie odbieram"
    r"|odbi[óo]r\w*\s+osobist\w*\s+(nie|brak|niemo[żz]liw)|nie ma (mo[żz]liwo[śs]ci )?odbioru", re.I)
GENERIC_RE = [re.compile(p, re.I) for p in (
    r"dzia[łl]a bezproblemowo", r"w pe[łl]ni sprawn\w+ i gotow", r"gotow\w+ do (dalszego )?(u[żz]ytkowania|gry|pracy|u[żz]ytku)",
    r"zapewnia (bardzo )?(dobr|wysok|doskona|intensywn)\w*", r"zapewnia[^.]{0,40}jako[śs][ćc] obrazu",
    r"(idealn|doskona[łl]|[śs]wietn)\w+ (wyb[óo]r|rozwi[ąa]zanie|opcj|propozycj)",
    r"doskonale sprawdzi si", r"[śs]wietnie nadaje si", r"nadaje si[ęe] (idealnie |doskonale )?do (codzienn|gier|gran)",
    r"codziennego grania", r"przyjemn\w+ rozgrywk", r"p[łl]ynn\w+ rozgrywk", r"komfortow\w+ (gr|rozgrywk)",
    r"oferuj\w* (na sprzeda[żz]|do sprzeda[żz]y)", r"zapraszam do (kontaktu|zakupu|zapoznania)",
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
    """Zwraca {'score': 0-100, 'level': str, 'why': [powody], 'flags': [...]} dla OLX, inaczej None."""
    if it.get("src") != "OLX":
        return None
    pts, why, flags = 0, [], []

    def add(p, txt):
        nonlocal pts
        pts += p
        why.append(f"+{p} {txt}")

    title_l = (it.get("title") or "").lower()
    desc = it.get("desc") or ""
    text = f"{it.get('title') or ''} {desc}".lower()
    price = it.get("price")

    # (1) konto: 0 ocen ORAZ założone dawniej niż 2 lata temu
    created = it.get("user_created")
    if (it.get("user_id") and created
            and (datetime.now(timezone.utc) - created).days > RISK_OLD_ACCOUNT_DAYS
            and olx_ratings(sess, it["user_id"]) == 0):
        add(20, "brak ocen + stare konto")

    # (2) "nowe" słuchawki / AirPods za podejrzanie niską cenę i bez dowodu zakupu
    audio_hit = False
    title_audio = bool(AUDIO_RE.search(title_l) and not AUDIO_NOT_RE.search(title_l))
    if (m.get("audio") or title_audio) and price is not None \
            and price < m.get("risk_price_max", RISK_AUDIO_PRICE_MAX):
        new_like = it.get("state") == "new" or bool(FACTORY_NEW_RE.search(text))
        if new_like and not PROOF_RE.search(NO_PROOF_RE.sub(" ", text)):
            add(45, "wysokie ryzyko podróbki (nowe słuchawki bez dowodu zakupu)")
            flags.append("fake_audio")
            audio_hit = True

    # (3) parametr "Nowe" sprzeczny z opisem lub z ceną (rynek konsol/sprzętu)
    if it.get("state") == "new":
        if USED_RE.search(text):
            add(25, "stan Nowe sprzeczny z opisem (mowa o używanym sprzęcie)")
        if not audio_hit and price and ref and price / ref < RISK_NEW_CHEAP_PCT:
            add(25, f"stan Nowe, a cena {round((1 - price / ref) * 100)}% poniżej rynku")

    # (4) opis jak z AI / szablon marketingowy
    if len(desc) >= 40:
        n = sum(1 for p in GENERIC_RE if p.search(desc))
        if n:
            add(AI_POINTS[min(n, 3)], f"opis jak z AI ({n} szablonowych fraz)")
        if len(desc) >= 180 and not re.search(r"\d", desc):
            add(10, "opis jak z AI (długi, bez żadnych konkretów)")

    # (5) wzmianka o wysyłce/przesyłce, ale przesyłka OLX nieaktywna w danych ogłoszenia
    if SHIP_RE.search(text) and it.get("olx_delivery") is False:
        add(20, "brak aktywnej przesyłki OLX mimo opisu")
        if SHIP_ONLY_RE.search(text):
            add(10, "sprzedawca nie przewiduje odbioru osobistego")

    # (6) słowa z miękkiej listy (komis/raty/zamiana...) - dla produktów w trybie "all"
    if m.get("all"):
        hits = soft_hits(it)
        if hits:
            add(10, f"w opisie: {', '.join(hits)} (możliwy sklep lub pośrednik)")

    score = min(pts, 100)
    level = next(lbl for th, lbl in RISK_LEVELS if score >= th)
    return {"score": score, "level": level, "why": why, "flags": flags}
# ==========================================================================


# ============================ TELEGRAM ============================
def tg_send(text, html_mode=True):
    """Wysyła wiadomość. Nigdy nie rzuca wyjątku. Przy błędzie HTML ponawia jako zwykły tekst."""
    url = f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage"
    for i in range(3):
        try:
            payload = {"chat_id": TG_CHAT, "text": text[:4000], "disable_web_page_preview": False}
            if html_mode:
                payload["parse_mode"] = "HTML"
            r = cr.post(url, json=payload, timeout=15)
            if r.status_code == 200:
                return True
            if r.status_code == 429:
                try:
                    wait = r.json().get("parameters", {}).get("retry_after", 5)
                except Exception:
                    wait = 5
                time.sleep(wait + 1)
                continue
            err(f"[TG {r.status_code}] {r.text[:300]}")
            if r.status_code == 400 and html_mode:
                text = html.unescape(re.sub(r"<[^>]+>", "", text))
                html_mode = False
                continue
            return False
        except Exception:
            trace("wysyłka na Telegram")
            time.sleep(2 ** i)
    return False


def build_message(it, m, ref, z, now):
    price = float(it["price"])
    diff = round((price / ref - 1) * 100)
    heads = {
        "suspect": "⚠️ PODEJRZANIE TANIO",
        "deal": "🔥 OKAZJA" if diff <= -35 else "✅ OKAZJA",
        "market": "📊 CENA RYNKOWA",
        "above": "📈 POWYŻEJ RYNKU",
    }
    ts = it.get("ts")
    when = ts.astimezone(TZ).strftime("%d.%m.%Y %H:%M") if ts else "brak daty"
    median_note = f", mediana z {it['ref_n']} ofert" if it.get("ref_n") else ""
    lines = [f"{heads.get(z, '📌 OFERTA')}: <b>{html.escape(it.get('title') or '')}</b>",
             f"💰 <b>{price:.0f} zł</b> ({diff:+d}% vs typowa ~{round(ref, -1):.0f} zł{median_note})",
             f"🏷 {m['name']} | {it.get('src')}" + (f" | {html.escape(it['city'])}" if it.get("city") else "")]
    state = {"new": "Nowe", "used": "Używane"}.get(it.get("state"))
    if state:
        lines.append(f"📦 stan: {state}")
    bat = battery(f"{it.get('title') or ''} {it.get('desc') or ''}") if m.get("bat") else None
    if bat:
        lines.append(f"🔋 bateria {bat}%")
    rk = it.get("risk")
    if rk:
        lines.append(f"🛡 Ryzyko: <b>{rk['score']}/100</b> ({rk['level']})")
        lines += [f"  • {html.escape(w)}" for w in rk["why"]] or ["  ✅ brak czerwonych lampek"]
        if "fake_audio" in rk.get("flags", []):
            lines.append("🚨 UWAGA: duże ryzyko PODRÓBKI. Żądaj paragonu/faktury i sprawdź numer seryjny "
                         "na checkcoverage.apple.com przed zakupem.")
    else:
        lines.append("🛡 Ryzyko: n/d (ocena dotyczy tylko ofert OLX)")
    lines += [f"🕒 dodano: {when}{ago(ts, now)}", f"🔗 {html.escape(it.get('url') or '')}"]
    if z == "suspect":
        lines.append("Sprawdź: IMEI/numer seryjny, blokady konta, czy sprzęt jest oryginalny.")
    return "\n".join(lines)


def notify(it, m, ref, z, now):
    try:
        text, html_mode = build_message(it, m, ref, z, now), True
    except Exception:
        trace(f"budowa wiadomości dla {it.get('id')}")
        text = f"{m['name']} | {it.get('title')} | {it.get('price')} zł\n{it.get('url')}"
        html_mode = False
    return tg_send(text, html_mode)


# ============================ PAMIĘĆ ============================
class Mem:
    def __init__(self):
        self.cold = not SEEN_FILE.exists()
        self.list = []
        if not self.cold:
            try:
                self.list = json.loads(SEEN_FILE.read_text())
            except Exception:
                trace("odczyt seen.json (zaczynam od pustej pamięci)")
                self.cold, self.list = True, []
        self.set = set(self.list)
        self.tg_fails = {}

    def mark(self, i):
        if i not in self.set:
            self.set.add(i)
            self.list.append(i)

    def save(self):
        try:
            SEEN_FILE.write_text(json.dumps(self.list[-SEEN_MAX:]))
        except Exception:
            trace("zapis seen.json")


SESS = {}
COOL = {}


def get_session(name):
    ent = SESS.get(name)
    if ent and time.time() - ent[1] < SESSION_TTL_S:
        return ent[0]
    s = new_session()
    if name == "Vinted":
        try:
            vinted_refresh(s)
        except Exception:
            trace("sesja Vinted")
    SESS[name] = (s, time.time())
    return s


def handle_item(mem, sess, enrich, m, ref, ref_n, it, now, fresh_h, counters):
    iid = it["id"]
    if iid in mem.set:
        return
    if not passes_text(it, m):
        mem.mark(iid)
        return
    ts = it.get("ts")   # created_time (pierwotne dodanie); brak daty = nie blokuj
    if ts and (now - ts).total_seconds() > fresh_h * 3600:
        mem.mark(iid)
        return
    z = zone(it.get("price"), ref, m)
    if not z:
        mem.mark(iid)
        return
    if counters["sent"] >= MAX_SEND_PER_CYCLE:
        return   # nie oznaczamy jako widziane - zostanie wysłane w następnym cyklu
    if enrich:
        jitter(0.4, 1.0)
        enrich(sess, it)
        if not passes_text(it, m):
            mem.mark(iid)
            return
    try:
        it["risk"] = risk_score(it, m, ref, sess)
    except Exception:
        trace(f"risk_score dla {iid}")
        it["risk"] = None
    it["ref_n"] = ref_n
    if notify(it, m, ref, z, now):
        counters["sent"] += 1
        mem.mark(iid)
        time.sleep(SEND_PAUSE_S)
        return
    n = mem.tg_fails.get(iid, 0) + 1
    mem.tg_fails[iid] = n
    if n >= MAX_TG_FAILS_PER_OFFER:
        err(f"[TG] rezygnuję z oferty {iid} po {n} nieudanych próbach")
        mem.mark(iid)


def run_cycle(mem):
    t0 = time.time()
    now = datetime.now(timezone.utc)
    fresh_h = FIRST_RUN_FRESH_H if mem.cold else FRESH_H
    counters = {"sent": 0, "items": 0}
    sources = []
    if ENABLE_OLX:
        sources.append(("OLX", fetch_olx, None))
    if ENABLE_VINTED:
        sources.append(("Vinted", fetch_vinted, vinted_desc))
    for name, fetch, enrich in sources:
        if time.time() < COOL.get(name, 0):
            continue
        try:
            sess = get_session(name)
        except Exception:
            trace(f"sesja {name}")
            continue
        fails = 0
        for m in MODELS:
            if time.time() - t0 > CYCLE_BUDGET_S:
                err("Limit czasu cyklu - reszta w następnym")
                break
            if fails >= 2:
                COOL[name] = time.time() + COOLDOWN_S.get(name, 600)
                SESS.pop(name, None)
                err(f"{name}: 2 błędy z rzędu - pauza {COOLDOWN_S.get(name, 600)} s")
                break
            jitter()
            try:
                items = fetch(sess, m)
            except Exception:
                trace(f"pobieranie {name}/{m['name']}")
                fails += 1
                continue
            if items is None:
                fails += 1
                continue
            fails = 0
            counters["items"] += len(items)
            try:
                ref, ref_n = eff_ref(items, m)
            except Exception:
                trace(f"mediana {m['name']}")
                ref, ref_n = m["ref"], 0
            for it in items:
                try:
                    handle_item(mem, sess, enrich, m, ref, ref_n, it, now, fresh_h, counters)
                except Exception:
                    trace(f"oferta {it.get('id')} ({m['name']})")
    mem.cold = False
    mem.save()
    log(f"[{datetime.now(TZ):%H:%M:%S}] cykl: pobrano={counters['items']} wysłano={counters['sent']} "
        f"pamięć={len(mem.list)} t={time.time() - t0:.0f}s")


def main():
    if not TG_TOKEN or not TG_CHAT:
        sys.exit("Brak TG_TOKEN / TG_CHAT_ID")
    mem = Mem()
    manual = os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
    if STARTUP_MESSAGE and (LOOP_MINUTES > 0 or manual):
        ok = tg_send(f"🤖 Bot wystartował - połączenie z Telegramem działa.\n"
                     f"Produktów: {len(MODELS)} | pamięć: {len(mem.list)} ofert | "
                     f"tryb: {'pętla ' + str(LOOP_MINUTES) + ' min co ~' + str(INTERVAL_S) + ' s' if LOOP_MINUTES > 0 else 'jeden przebieg'}\n"
                     f"Oferty: świeże z ostatnich {FRESH_H} h (created_time).", html_mode=False)
        log("Test Telegrama:", "OK" if ok else "BŁĄD - sprawdź TG_TOKEN / TG_CHAT_ID")
    end = time.time() + LOOP_MINUTES * 60
    while True:
        try:
            run_cycle(mem)
        except Exception:
            trace("cykl główny")
            mem.save()
        if LOOP_MINUTES <= 0 or time.time() + INTERVAL_S + 30 >= end:
            break
        time.sleep(max(15, INTERVAL_S + random.uniform(-8, 8)))
    mem.save()


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception:
        trace("FATAL")
