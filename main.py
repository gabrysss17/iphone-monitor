import html
import json
import math
import os
import random
import re
import statistics
import sys
import time
import traceback
import unicodedata
from collections import deque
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
MIN_DISCOUNT_PCT = 15  # oferta musi być min. tyle % TANIEJ niż mediana rynku; inaczej odrzucana
BIG_DISCOUNT_PCT = 25  # od tej zniżki: 🔥 DUŻA OKAZJA (możliwy błąd cenowy)
DEAL_PCT = 1 - MIN_DISCOUNT_PCT / 100   # cena <= mediana * DEAL_PCT
SUSPECT_PCT = 0.60     # poniżej tego oferta dostaje ⚠️ (ryzyko oszustwa/blokady)
FLOOR_PCT = 0.45       # poniżej tego = akcesoria/śmieci/oszustwa, ignoruj (można nadpisać per produkt)
MIN_BATTERY = 80       # minimalna kondycja baterii (%), jeśli podana w ogłoszeniu
ALLOW_UNKNOWN_STORAGE = True   # brak podanej pamięci = przepuszczaj
AUTO_MEDIAN = True     # typowa cena korygowana medianą z bieżących ofert
MEDIAN_MIN_SAMPLES = 8   # min. liczba porównywalnych ofert do policzenia mediany; mniej = oferta pomijana
MEDIAN_CLAMP = (0.6, 1.8)   # mediana poza tym przedziałem (względem ref) jest przycinana (ochrona przed śmieciami)
POOL_MAX = 300         # ile ostatnich cen na produkt pamięta mediana (zachowane między cyklami pętli)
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
# --- odległość od domu (dopisek w powiadomieniu) ---
HOME_NAME = "Ostrowca Św."
HOME_LAT, HOME_LON = 50.9297, 21.3851   # Ostrowiec Świętokrzyski
GEO_MAX_LOOKUPS_PER_CYCLE = 5           # tyle razy na cykl wolno zapytać Nominatim o nieznaną miejscowość
# --- LEGO ---
LEGO_QUERIES = ["lego star wars", "lego technic", "lego icons", "lego ideas", "lego harry potter", "lego nowy zestaw"]
LEGO_MIN_SAMPLES = 3       # min. liczba INNYCH ofert tego samego zestawu i stanu, żeby policzyć medianę
LEGO_MIN_PRICE = 150       # zestawy tańsze niż tyle zł są ignorowane
LEGO_MIN_SAVING_ZL = 40    # oszczędność względem mediany musi wynosić min. tyle zł
LEGO_POOL_DAYS = 21        # jak długo oferta liczy się do mediany
LEGO_POOL_MAX = 4000       # maks. liczba cen LEGO w pamięci

# ref = typowa cena wywoławcza: służy tylko jako zakres bezpieczeństwa mediany (MEDIAN_CLAMP) i filtr śmieci (floor).
# Cena odniesienia to MEDIANA bieżących ofert (okno ostatnich POOL_MAX cen). Za mało ofert = oferta pomijana.
# static_ok = True -> przy braku mediany wolno użyć stałej ceny ref (np. AirPods, gdzie podróbki psują medianę).
# soft_ok   = True -> słowa z miękkiej listy (komis, raty...) nie odrzucają oferty, tylko dodają punkty ryzyka.
PH = r"i\s?phon|\biph\b|apple"
NOT_PRO = r"(?<![a-z])(pro|mini|max|plus|promax)(?![a-z])|promax"
# AirPods: pojedyncze słuchawki, samo etui i typowe słowa z ogłoszeń podróbek
AIRPODS_BAD = (r"\bmax\b|jedn\w+\s+słuchawk|(?<![a-z])(lewa|prawa|lewy|prawy)(?![a-z])|samo etui|etui ładując"
               r"|tylko etui|super cena|(?<![a-z])hit(?![a-z])|do iphone ?1[78]|zafoliowan|nieotwier|nieotwar"
               r"|hurt|replika|kopia|1:1|clone")
# Switch: konsole po przeróbce (modchip/CFW) i wersje Lite mają inną cenę
SWITCH_MOD = (r"cfw|cwf|picofly|przer[óo]b|modchip|mod\s?chip|atmosphere|hwfly|rp2040|tinfoil"
              r"|(?<![a-z])chip|modowan|(?<![a-z])lite(?![a-z])")
# LEGO: podróbki/klony, mieszanki na kilogramy, części, akcesoria i zestawy niekompletne (nieporównywalne cenowo)
LEGO_BAD = (r"mould\s?king|lepin|(?<![a-z])cada(?![a-z])|sembo|sluban|(?<![a-z])cobi(?![a-z])|blocki|banbao|xingbao"
            r"|qman|keeppley|kompatybil|zamiennik|replika|imitacj|(?<![a-z])klon(?![a-z])|nie\s?lego|typu lego|jak lego"
            r"|(?<![a-z])moc(?![a-z])|(?<![a-z])mi[xk]s?(?![a-z])|(?<![a-z])kg(?![a-z])|kilo|luzem|hurt|bulk|sortowan"
            r"|minifigurk|ludzik|instrukcj|kalendarz|gra planszowa|magnes|brelok|breloczek|naklejk|puste pude|samo pude"
            r"|pude[łl]ko po|organizer|niekompletn|uzupe[łl]nij|brak\w*\s+(\w+\s+)?(element|klock|figur)"
            r"|bez\s+(instrukcji|pude[łl]ka|figurek|naklejek)|(?<![a-z])elementy(?![a-z])|ksi[ąa][żz]k|czasopism|gazet"
            r"|zegarek|plecak|pi[óo]rnik|poduszk")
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
    # --- konsole: miękka lista słów nie odrzuca, ale oferta nadal musi być wyraźnie poniżej mediany ---
    {"name": "Switch OLED", "query": "nintendo switch oled", "inc": [r"switch", r"oled"],
     "exc": SWITCH_MOD, "ref": 900, "floor": 0.35, "soft_ok": True,
     "gb": None, "bat": False, "junk": True},
    {"name": "PlayStation 5", "query": "ps5 konsola", "inc": [r"ps\s?5|playstation\s?5"],
     "exc": r"(?<![a-z])pro(?![a-z])|portal|ps\s?4", "ref": 2400, "floor": 0.35, "soft_ok": True,
     "gb": None, "bat": False, "junk": False},
    {"name": "Xbox Series X", "query": "xbox series x", "inc": [r"series\s?x|xbox\s?x(?![a-z])"],
     "exc": r"series\s?s(?![a-z])", "ref": 3000, "floor": 0.35, "soft_ok": True,
     "gb": None, "bat": False, "junk": False},
    {"name": "Xbox Series S", "query": "xbox series s", "inc": [r"series\s?s(?![a-z])|xbox\s?s(?![a-z])"],
     "exc": r"series\s?x|xbox\s?one|one\s?s(?![a-z])", "ref": 1500, "floor": 0.35, "soft_ok": True,
     "gb": None, "bat": False, "junk": False},
    # --- słuchawki: filtr na podróbki ---
    {"name": "AirPods Pro 2", "query": "airpods pro 2",
     "inc": [r"air\s?pods", r"(?<![a-z])pro(?![a-z])", r"(?<!\d)2(?!\d)|2nd|\bii\b"],
     "exc": AIRPODS_BAD + r"|(?<!\d)3(?!\d)|pro\s*3|1\s*gen|pro\s*1|2025|2026",
     "ref": 300, "floor": 0.65, "suspect": 0.72, "median": False, "static_ok": True, "audio": True,
     "gb": None, "bat": False, "junk": True},
    {"name": "AirPods Pro 3", "query": "airpods pro 3",
     "inc": [r"air\s?pods", r"(?<![a-z])pro(?![a-z])", r"(?<!\d)3(?!\d)|\b3rd"],
     "exc": AIRPODS_BAD + r"|(?<!\d)2(?!\d)|pro\s*2|(?<!\d)1(?!\d)",
     "ref": 650, "floor": 0.70, "suspect": 0.75, "median": False, "static_ok": True, "audio": True,
     "gb": None, "bat": False, "junk": True},
    # --- LEGO: cena odniesienia = mediana innych ofert tego samego numeru zestawu i stanu (nowe/używane) ---
    {"name": "LEGO", "query": LEGO_QUERIES[0], "queries": LEGO_QUERIES, "lego": True,
     "inc": [r"lego"], "exc": LEGO_BAD, "ref": None, "floor": 0.30, "soft_ok": True,
     "gb": None, "bat": False, "junk": False},
]

# Twarda czarna lista (regex, bez rozróżniania wielkości liter) - tytuł + opis. ZAWSZE odrzuca.
BLACKLIST_HARD = [
    r"pękni", r"uszkodz", r"zablokowan", r"icloud", r"na (części|czesci)", r"dawca",
    r"zamiennik", r"porysowan", r"zbit", r"rozbit", r"(brak|bez) face ?id",
    r"nie ?dzia[łl]a", r"sim ?lock",
]
# Miękka lista: dla produktów z soft_ok=True NIE odrzuca, tylko dodaje punkty ryzyka i uwagę.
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

# Ustawienia zmieniane z menu Telegrama (zapisywane w seen.json, więc przeżywają restart pętli).
SETTINGS = {"paused": False, "min_discount": MIN_DISCOUNT_PCT, "fresh_h": FRESH_H,
            "disabled": [], "risk_hide": 0, "olx": ENABLE_OLX, "vinted": ENABLE_VINTED}
STATS = {"started": time.time(), "cycles": 0, "last_cycle": None, "last_dur": 0, "last_items": 0,
         "sent_total": 0, "no_ref": [], "last_error": "", "recent": deque(maxlen=30)}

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
    try:
        STATS["last_error"] = f"{datetime.now(TZ):%H:%M} {ctx}: {sys.exc_info()[1]}"
    except Exception:
        pass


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


# ============================ ODLEGŁOŚĆ OD DOMU ============================
# Współrzędne: 1) z danych ogłoszenia OLX, 2) z tabeli miast poniżej, 3) z Nominatim (OpenStreetMap,
# wynik zapamiętany w seen.json; max GEO_MAX_LOOKUPS_PER_CYCLE zapytań na cykl). Brak danych = "n/d".
GEO_CACHE = {}               # "miasto|region" -> [lat, lon] albo None (miejscowość nieznana)
GEO = {"budget": 0}          # ile zapytań do Nominatim zostało w bieżącym cyklu
GEO_CACHE_MAX = 2000
_CITIES = {
    "Warszawa": (52.2297, 21.0122), "Kraków": (50.0647, 19.9450), "Łódź": (51.7592, 19.4560),
    "Wrocław": (51.1079, 17.0385), "Poznań": (52.4064, 16.9252), "Gdańsk": (54.3520, 18.6466),
    "Szczecin": (53.4285, 14.5528), "Bydgoszcz": (53.1235, 18.0084), "Lublin": (51.2465, 22.5684),
    "Białystok": (53.1325, 23.1688), "Katowice": (50.2649, 19.0238), "Gdynia": (54.5189, 18.5305),
    "Częstochowa": (50.7964, 19.1200), "Radom": (51.4027, 21.1471), "Toruń": (53.0138, 18.5984),
    "Kielce": (50.8661, 20.6286), "Rzeszów": (50.0412, 21.9991), "Gliwice": (50.2945, 18.6714),
    "Zabrze": (50.3249, 18.7857), "Olsztyn": (53.7784, 20.4801), "Bielsko-Biała": (49.8224, 19.0584),
    "Bytom": (50.3484, 18.9157), "Zielona Góra": (51.9356, 15.5062), "Rybnik": (50.0971, 18.5463),
    "Ruda Śląska": (50.2558, 18.8556), "Opole": (50.6751, 17.9213), "Tychy": (50.1360, 18.9660),
    "Gorzów Wielkopolski": (52.7368, 15.2288), "Płock": (52.5463, 19.7065), "Elbląg": (54.1522, 19.4088),
    "Wałbrzych": (50.7714, 16.2845), "Tarnów": (50.0121, 20.9858), "Chorzów": (50.2975, 18.9545),
    "Koszalin": (54.1943, 16.1715), "Kalisz": (51.7611, 18.0910), "Legnica": (51.2070, 16.1553),
    "Grudziądz": (53.4837, 18.7536), "Słupsk": (54.4641, 17.0285), "Jaworzno": (50.2051, 19.2755),
    "Nowy Sącz": (49.6249, 20.6971), "Jelenia Góra": (50.9044, 15.7194), "Siedlce": (52.1676, 22.2901),
    "Piotrków Trybunalski": (51.4054, 19.7032), "Konin": (52.2230, 18.2512), "Piła": (53.1510, 16.7380),
    "Inowrocław": (52.7978, 18.2630), "Lubin": (51.4009, 16.2017), "Ostrowiec Świętokrzyski": (50.9297, 21.3851),
    "Stalowa Wola": (50.5820, 22.0530), "Mielec": (50.2870, 21.4240), "Przemyśl": (49.7838, 22.7678),
    "Zamość": (50.7231, 23.2520), "Chełm": (51.1431, 23.4716), "Tarnobrzeg": (50.5731, 21.6790),
    "Sandomierz": (50.6826, 21.7494), "Starachowice": (51.0386, 21.0710), "Skarżysko-Kamienna": (51.1146, 20.8691),
    "Opatów": (50.8076, 21.4249), "Busko-Zdrój": (50.4707, 20.7186), "Końskie": (51.1910, 20.4130),
    "Pińczów": (50.5200, 20.5233), "Staszów": (50.5636, 21.1693), "Kraśnik": (50.9240, 22.2210),
    "Puławy": (51.4166, 21.9696), "Ostrołęka": (53.0842, 21.5740), "Łomża": (53.1781, 22.0590),
    "Suwałki": (54.1118, 22.9309), "Krosno": (49.6886, 21.7706), "Jasło": (49.7449, 21.4718),
    "Dębica": (50.0514, 21.4115), "Sanok": (49.5560, 22.2050), "Biała Podlaska": (52.0325, 23.1164),
    "Świdnik": (51.2181, 22.6963), "Zakopane": (49.2992, 19.9496), "Gniezno": (52.5348, 17.5826),
    "Sosnowiec": (50.2863, 19.1041), "Dąbrowa Górnicza": (50.3217, 19.1949), "Racibórz": (50.0919, 18.2194),
    "Kołobrzeg": (54.1759, 15.5834), "Skierniewice": (51.9545, 20.1585), "Ostrów Wielkopolski": (51.6550, 17.8060),
    "Leszno": (51.8418, 16.5749), "Tomaszów Mazowiecki": (51.5310, 20.0087), "Nowy Targ": (49.4789, 20.0316),
    "Olkusz": (50.2813, 19.5663), "Oświęcim": (50.0344, 19.2098), "Wieliczka": (49.9871, 20.0645),
    "Bochnia": (49.9688, 20.4306), "Jędrzejów": (50.6430, 20.3040), "Włoszczowa": (50.8520, 19.9700),
    "Radomsko": (51.0675, 19.4422), "Kutno": (52.2300, 19.3640), "Włocławek": (52.6483, 19.0677),
    "Pruszków": (52.1700, 20.8120), "Piaseczno": (52.0730, 21.0230), "Otwock": (52.1050, 21.2610),
    "Jarosław": (50.0160, 22.6780), "Łańcut": (50.0690, 22.2290), "Kozienice": (51.5850, 21.5530),
    "Szydłowiec": (51.2290, 20.8630), "Pionki": (51.4700, 21.4470), "Puszczykowo": (52.2830, 16.8530),
}


def _norm(s):
    s = (s or "").lower().replace("ł", "l")
    s = "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


CITY_COORDS = {_norm(k): v for k, v in _CITIES.items()}


def haversine_km(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (math.sin((p2 - p1) / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2)
    return 2 * 6371.0088 * math.asin(math.sqrt(a))


def geocode(city, region):
    key = f"{_norm(city)}|{_norm(region)}"
    if key in GEO_CACHE:
        v = GEO_CACHE[key]
        return tuple(v) if v else None
    if GEO["budget"] <= 0:
        return None
    GEO["budget"] -= 1
    try:
        time.sleep(1.1)   # zasady Nominatim: max 1 zapytanie na sekundę
        r = cr.get("https://nominatim.openstreetmap.org/search",
                   params={"q": ", ".join(x for x in (city, region, "Polska") if x), "format": "jsonv2",
                           "limit": 1, "countrycodes": "pl"},
                   headers={"User-Agent": "FlipFoxBot/1.0 (osobisty monitor ogloszen)"}, timeout=8)
        if r.status_code == 200:
            data = r.json()
            if data:
                GEO_CACHE[key] = [float(data[0]["lat"]), float(data[0]["lon"])]
                return tuple(GEO_CACHE[key])
            GEO_CACHE[key] = None   # miejscowość nieznana - nie pytaj ponownie
    except Exception:
        trace(f"geokodowanie {city}")
    return None


def distance_km(it):
    """Odległość w linii prostej od domu (HOME_*). None = brak danych o lokalizacji."""
    try:
        lat, lon = float(it.get("lat")), float(it.get("lon"))
        if 48.5 <= lat <= 55.5 and 13.5 <= lon <= 24.5:
            return haversine_km(HOME_LAT, HOME_LON, lat, lon)
    except (TypeError, ValueError):
        pass
    city = it.get("city")
    if not city:
        return None
    c = CITY_COORDS.get(_norm(city)) or geocode(city, it.get("region"))
    return haversine_km(HOME_LAT, HOME_LON, c[0], c[1]) if c else None


# ============================ POBIERANIE ============================
def fetch_olx(s, m, q=None):
    r = get(s, "https://www.olx.pl/api/v1/offers/", params={
        "offset": 0, "limit": 40, "query": q or m["query"], "sort_by": "created_at:desc"},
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
            region = ((o.get("location") or {}).get("region") or {}).get("name")
            mp = o.get("map") or {}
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
                        "url": o.get("url"), "ts": created, "city": city, "region": region,
                        "lat": mp.get("lat"), "lon": mp.get("lon"),
                        "user_id": user.get("id"), "user_created": to_ts(user.get("created")),
                        "olx_delivery": dlv})
        except Exception:
            trace(f"parsowanie oferty OLX {o.get('id') if isinstance(o, dict) else '?'}")
    return out


def fetch_vinted(s, m, q=None):
    r = get(s, "https://www.vinted.pl/api/v2/catalog/items", refresh=vinted_refresh,
            params={"search_text": q or m["query"], "order": "newest_first", "per_page": 30, "page": 1},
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
    if not m.get("soft_ok") and any(rx.search(full) for _, rx in SOFT_RE):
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


POOL = {}   # (źródło, produkt) -> {id oferty: cena}; pamięć cen rynkowych między cyklami


def market_ref(m, src, items):
    """Zwraca (cena odniesienia, liczba ofert w medianie, 'mediana'|'stała') albo None, gdy brak danych."""
    ref0 = m["ref"]
    pool = POOL.setdefault((src, m["name"]), {})
    lo, hi = pct(m, "floor") * ref0, 2.5 * ref0
    for i in items:
        p = i.get("price")
        if p and lo <= p <= hi and passes_text(i, m):
            pool[i["id"]] = p
    while len(pool) > POOL_MAX:
        pool.pop(next(iter(pool)))
    if AUTO_MEDIAN and m.get("median") is not False and len(pool) >= MEDIAN_MIN_SAMPLES:
        med = statistics.median(pool.values())
        return min(max(med, MEDIAN_CLAMP[0] * ref0), MEDIAN_CLAMP[1] * ref0), len(pool), "mediana"
    if m.get("static_ok"):
        return ref0, 0, "stała"
    return None


def zone(price, ref, m):
    """big / deal / suspect albo None. Ceny rynkowe i zawyżone => None (oferta odrzucona)."""
    if price is None or not ref or ref <= 0:
        return None
    r = price / ref
    if r < pct(m, "floor") or r > pct(m, "deal"):
        return None
    if r < pct(m, "suspect"):
        return "suspect"
    return "big" if r <= 1 - BIG_DISCOUNT_PCT / 100 else "deal"


# ======================= LEGO: CENA Z MEDIANY TEGO SAMEGO ZESTAWU =======================
# Zestawy LEGO różnią się ceną o rzędy wielkości, więc cena odniesienia to mediana INNYCH ofert tego samego
# numeru zestawu i tego samego stanu (nowe/używane). Brak numeru w tytule albo za mało ofert = pomijamy.
LEGO_NO_RE = re.compile(
    r"(?<![\d.,/-])(\d{4,5})(?![\d.,/%-]|\s?(?:zł|zl|pln|szt|el\b|elem|cz[ęe]ś|kg|gb|g\b|cm|mm|ml|lat))", re.I)
LEGO_POOL = {}   # (źródło, nr zestawu, stan) -> {id oferty: [cena, czas]}; zapisywane w seen.json


def lego_set_no(it):
    """Numer zestawu z tytułu; None, gdy brak albo jest niejednoznaczny (kilka numerów, np. dwa zestawy)."""
    found = set()
    for mo in LEGO_NO_RE.finditer(it.get("title") or ""):
        s = mo.group(1)
        if len(s) == 4 and 1990 <= int(s) <= 2035:   # rok, nie numer zestawu
            continue
        found.add(s)
    return found.pop() if len(found) == 1 else None


def lego_cond(it):
    return it.get("state") if it.get("state") in ("new", "used") else "?"


def lego_pool_add(m, src, items):
    t = time.time()
    for it in items:
        try:
            p, sn = it.get("price"), lego_set_no(it)
            if sn and p and p >= 30 and passes_text(it, m):
                LEGO_POOL.setdefault((src, sn, lego_cond(it)), {})[it["id"]] = [p, t]
        except Exception:
            trace("pula cen LEGO")


def lego_ref(it):
    """(mediana innych ofert tego zestawu, ich liczba, 'zestaw') albo None, gdy za mało danych."""
    sn = lego_set_no(it)
    if not sn:
        return None
    cond = lego_cond(it)
    others = [v[0] for i, v in (LEGO_POOL.get((it["src"], sn, cond)) or {}).items() if i != it["id"]]
    if len(others) < LEGO_MIN_SAMPLES:
        return None
    it["set_no"] = sn
    it["ref_label"] = f"zestaw {sn} ({ {'new': 'nowe', 'used': 'używane'}.get(cond, 'stan nieznany') })"
    return statistics.median(others), len(others), "zestaw"


def lego_pool_prune():
    cutoff = time.time() - LEGO_POOL_DAYS * 86400
    for k in list(LEGO_POOL):
        pool = LEGO_POOL[k]
        for i in [i for i, v in pool.items() if v[1] < cutoff]:
            del pool[i]
    total = sum(len(v) for v in LEGO_POOL.values())
    if total > LEGO_POOL_MAX:
        for _, k, i in sorted((v[1], k, i) for k, pool in LEGO_POOL.items() for i, v in pool.items())[:total - LEGO_POOL_MAX]:
            LEGO_POOL[k].pop(i, None)
    for k in [k for k, v in LEGO_POOL.items() if not v]:
        del LEGO_POOL[k]


def lego_dump():
    lego_pool_prune()
    return {"|".join(k): v for k, v in LEGO_POOL.items()}


def lego_load(d):
    if not isinstance(d, dict):
        return
    for key, pool in d.items():
        parts = key.split("|")
        if len(parts) == 3 and isinstance(pool, dict):
            LEGO_POOL[tuple(parts)] = {i: v for i, v in pool.items()
                                       if isinstance(v, list) and len(v) == 2 and all(isinstance(x, (int, float)) for x in v)}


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

    # (6) słowa z miękkiej listy (komis/raty/zamiana...) - dla produktów z soft_ok
    if m.get("soft_ok"):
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
        "big": "🔥 DUŻA OKAZJA (możliwy błąd cenowy)",
        "deal": "✅ OKAZJA",
    }
    ts = it.get("ts")
    when = ts.astimezone(TZ).strftime("%d.%m.%Y %H:%M") if ts else "brak daty"
    if it.get("ref_label"):
        basis = f"mediana {it['ref_n']} ofert: {it['ref_label']}"
    elif it.get("ref_kind") == "mediana":
        basis = f"mediana z {it['ref_n']} ofert"
    else:
        basis = "typowa cena (stała)"
    lines = [f"{heads.get(z, '📌 OFERTA')}: <b>{html.escape(it.get('title') or '')}</b>",
             f"💰 <b>{price:.0f} zł</b> ({diff:+d}% vs {basis} ~{round(ref, -1):.0f} zł)",
             f"🏷 {m['name']} | {it.get('src')}" + (f" | {html.escape(it['city'])}" if it.get("city") else "")]
    km = it.get("km")
    if km is not None:
        lines.append(f"📍 {html.escape(it.get('city') or '?')} - ok. {km:.0f} km od {HOME_NAME} (w linii prostej)")
    elif it.get("city"):
        lines.append(f"📍 {html.escape(it['city'])} - odległość od {HOME_NAME}: n/d")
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
def load_geo(d):
    if isinstance(d, dict):
        for k, v in d.items():
            if v is None or (isinstance(v, list) and len(v) == 2):
                GEO_CACHE[k] = v


def apply_settings():
    global DEAL_PCT
    DEAL_PCT = 1 - SETTINGS["min_discount"] / 100


def load_settings(d):
    """Wczytuje ustawienia z pamięci, ignorując wartości nieprawidłowe."""
    if not isinstance(d, dict):
        return
    for k in ("paused", "olx", "vinted"):
        if isinstance(d.get(k), bool):
            SETTINGS[k] = d[k]
    for k, lo, hi in (("min_discount", 5, 60), ("fresh_h", 1, 24), ("risk_hide", 0, 100)):
        v = d.get(k)
        if isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi:
            SETTINGS[k] = v
    if isinstance(d.get("disabled"), list):
        names = {m["name"] for m in MODELS}
        SETTINGS["disabled"] = [n for n in d["disabled"] if n in names]
    apply_settings()


class Mem:
    def __init__(self):
        self.cold = not SEEN_FILE.exists()
        self.list = []
        if not self.cold:
            try:
                data = json.loads(SEEN_FILE.read_text())
                if isinstance(data, dict):      # nowy format: {"seen": [...], "settings": {...}}
                    self.list = list(data.get("seen") or [])
                    load_settings(data.get("settings"))
                    load_geo(data.get("geo"))
                    lego_load(data.get("lego"))
                else:                           # stary format: sama lista
                    self.list = list(data)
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
            SEEN_FILE.write_text(json.dumps({
                "seen": self.list[-SEEN_MAX:], "settings": SETTINGS,
                "geo": dict(list(GEO_CACHE.items())[-GEO_CACHE_MAX:]), "lego": lego_dump()}))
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


def handle_item(mem, sess, enrich, m, mref, it, now, fresh_h, counters, replay=False):
    iid = it["id"]
    if iid in mem.set and not replay:
        return
    if not passes_text(it, m):
        mem.mark(iid)
        return
    ts = it.get("ts")   # created_time (pierwotne dodanie); brak daty = nie blokuj
    if ts and (now - ts).total_seconds() > fresh_h * 3600:
        mem.mark(iid)
        return
    if m.get("lego"):
        mref = lego_ref(it)
        if mref is None:
            # brak numeru zestawu lub za mało ofert do mediany: pomijamy, oferta wróci do oceny, gdy pula cen urośnie
            counters["lego_nodata"] = counters.get("lego_nodata", 0) + 1
            return
    ref, ref_n, kind = mref
    z = zone(it.get("price"), ref, m)
    if not z:
        mem.mark(iid)
        return
    if m.get("lego") and (it["price"] < LEGO_MIN_PRICE or ref - it["price"] < LEGO_MIN_SAVING_ZL):
        mem.mark(iid)   # tani zestaw albo zbyt mała oszczędność w złotówkach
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
    it["ref_n"], it["ref_kind"] = ref_n, kind
    hide = SETTINGS.get("risk_hide", 0)      # opcjonalny filtr z menu (domyślnie wyłączony)
    if hide and it.get("risk") and it["risk"]["score"] >= hide:
        mem.mark(iid)
        counters["hidden"] = counters.get("hidden", 0) + 1
        return
    try:
        it["km"] = distance_km(it)
    except Exception:
        trace(f"odległość dla {iid}")
        it["km"] = None
    if notify(it, m, ref, z, now):
        counters["sent"] += 1
        mem.mark(iid)
        try:
            STATS["sent_total"] += 1
            STATS["recent"].append({
                "title": it.get("title") or "", "price": float(it["price"]), "url": it.get("url") or "",
                "diff": round((it["price"] / ref - 1) * 100), "model": m["name"], "km": it.get("km"),
                "risk": it["risk"]["score"] if it.get("risk") else None,
                "when": datetime.now(TZ).strftime("%H:%M")})
        except Exception:
            trace("zapis historii okazji")
        time.sleep(SEND_PAUSE_S)
        return
    n = mem.tg_fails.get(iid, 0) + 1
    mem.tg_fails[iid] = n
    if n >= MAX_TG_FAILS_PER_OFFER:
        err(f"[TG] rezygnuję z oferty {iid} po {n} nieudanych próbach")
        mem.mark(iid)


def process_query(mem, name, fetch, enrich, sess, m, q, now, fresh_h, counters, replay):
    """Pobiera jedno zapytanie i obsługuje oferty. Zwraca True, gdy pobranie się udało."""
    try:
        items = fetch(sess, m, q)
    except Exception:
        trace(f"pobieranie {name}/{m['name']}")
        return False
    if items is None:
        return False
    counters["items"] += len(items)
    try:
        if m.get("lego"):
            lego_pool_add(m, name, items)
            mref = (None, 0, "zestaw")      # cena odniesienia liczona osobno dla każdej oferty (nr zestawu)
        else:
            mref = market_ref(m, name, items)
    except Exception:
        trace(f"mediana {m['name']}")
        mref = None
    if mref is None:
        # brak danych o cenie rynkowej: pomijamy (oferty NIE są oznaczane jako widziane)
        counters["no_ref"].append(m["name"])
        return True
    for it in items:
        try:
            handle_item(mem, sess, enrich, m, mref, it, now, fresh_h, counters, replay=replay)
        except Exception:
            trace(f"oferta {it.get('id')} ({m['name']})")
    return True


def run_cycle(mem, replay_h=None, manual=False):
    """Jeden cykl pobierania. replay_h = sprawdź ponownie świeże oferty z X h (ignoruje pamięć)."""
    t0 = time.time()
    now = datetime.now(timezone.utc)
    fresh_h = replay_h or (FIRST_RUN_FRESH_H if mem.cold else SETTINGS["fresh_h"])
    counters = {"sent": 0, "items": 0, "no_ref": [], "hidden": 0, "lego_nodata": 0}
    GEO["budget"] = GEO_MAX_LOOKUPS_PER_CYCLE
    sources = []
    if SETTINGS["olx"]:
        sources.append(("OLX", fetch_olx, None))
    if SETTINGS["vinted"]:
        sources.append(("Vinted", fetch_vinted, vinted_desc))
    for name, fetch, enrich in sources:
        if time.time() < COOL.get(name, 0):
            continue
        try:
            sess = get_session(name)
        except Exception:
            trace(f"sesja {name}")
            continue
        fails, stop = 0, False
        for m in MODELS:
            if stop:
                break
            if m["name"] in SETTINGS["disabled"]:
                continue
            for q in (m.get("queries") or [m["query"]]):
                if time.time() - t0 > CYCLE_BUDGET_S:
                    err("Limit czasu cyklu - reszta w następnym")
                    stop = True
                    break
                if fails >= 2:
                    COOL[name] = time.time() + COOLDOWN_S.get(name, 600)
                    SESS.pop(name, None)
                    err(f"{name}: 2 błędy z rzędu - pauza {COOLDOWN_S.get(name, 600)} s")
                    stop = True
                    break
                jitter()
                if process_query(mem, name, fetch, enrich, sess, m, q, now, fresh_h, counters, bool(replay_h)):
                    fails = 0
                else:
                    fails += 1
    mem.cold = False
    mem.save()
    STATS.update(cycles=STATS["cycles"] + 1, last_cycle=time.time(), last_dur=time.time() - t0,
                 last_items=counters["items"], no_ref=sorted(set(counters["no_ref"])))
    skipped = f" | bez mediany (pominięto): {', '.join(sorted(set(counters['no_ref'])))}" if counters["no_ref"] else ""
    lego = f" | LEGO bez danych: {counters['lego_nodata']}" if counters["lego_nodata"] else ""
    log(f"[{datetime.now(TZ):%H:%M:%S}] cykl{' (ręczny)' if manual else ''}: pobrano={counters['items']} "
        f"wysłano={counters['sent']} pamięć={len(mem.list)} t={time.time() - t0:.0f}s{skipped}{lego}")
    return counters


# ============================ MENU TELEGRAM ============================
# Menu działa w trybie pętli (LOOP_MINUTES > 0): bot nasłuchuje komend między cyklami.
# Reaguje WYŁĄCZNIE na czat o ID z TG_CHAT_ID (obcy użytkownicy są ignorowani).
BOT_COMMANDS = [("menu", "Menu bota"), ("status", "Status bota"), ("szukaj", "Szukaj ofert teraz"),
                ("ostatnie", "Ostatnie okazje"), ("pauza", "Wstrzymaj skanowanie"), ("wznow", "Wznów skanowanie")]
DISCOUNT_OPTIONS = (10, 15, 20, 25, 30, 40)
FRESH_OPTIONS = (1, 2, 4, 8, 12)
RISK_OPTIONS = (0, 45, 70)
UPD_OFFSET = [None]


def tg_api(method, payload, timeout=15):
    """Wywołanie Bot API. Zwraca słownik odpowiedzi (także przy błędzie HTTP) albo None przy wyjątku sieci."""
    try:
        r = cr.post(f"https://api.telegram.org/bot{TG_TOKEN}/{method}", json=payload, timeout=timeout)
        if r.status_code == 200:
            return r.json()
        err(f"[TG {method} {r.status_code}] {r.text[:200]}")
        try:
            return r.json()
        except Exception:
            return {"ok": False, "description": r.text[:100]}
    except Exception:
        trace(f"Telegram {method}")
        return None


def btn(text, data):
    return {"text": text, "callback_data": data}


def kb_rows(*rows):
    return {"inline_keyboard": [list(r) for r in rows]}


KB_BACK = kb_rows([btn("⬅️ Menu", "m")])


def send_menu(text, kb=None):
    payload = {"chat_id": TG_CHAT, "text": text[:4000], "parse_mode": "HTML", "disable_web_page_preview": True}
    if kb:
        payload["reply_markup"] = kb
    return tg_api("sendMessage", payload)


def fmt_dur(sec):
    sec = max(0, int(sec))
    if sec < 60:
        return f"{sec} s"
    if sec < 3600:
        return f"{sec // 60} min"
    return f"{sec // 3600} h {sec % 3600 // 60} min"


def risk_label(v):
    return "bez filtra" if not v else f"ukryj ≥{v}"


def menu_view():
    s = SETTINGS
    text = ("🤖 <b>FlipFox - menu</b>\n"
            + ("⏸ <b>PAUZA</b> - skanowanie wstrzymane\n" if s["paused"] else "▶️ skanowanie aktywne\n")
            + f"💰 min. zniżka {s['min_discount']}% | 🕒 świeżość {s['fresh_h']} h")
    kb = kb_rows(
        [btn("📊 Status", "st"), btn("🔎 Szukaj teraz", "go")],
        [btn("📋 Ostatnie okazje", "last"), btn("♻️ Świeże z 2 h", "re")],
        [btn(f"💰 Min. zniżka: {s['min_discount']}%", "disc"), btn(f"🕒 Świeżość: {s['fresh_h']} h", "frs")],
        [btn("📦 Produkty", "prod"), btn(f"🛡 Ryzyko: {risk_label(s['risk_hide'])}", "risk")],
        [btn("▶️ Wznów" if s["paused"] else "⏸ Pauza", "resume" if s["paused"] else "pause"), btn("🌐 Źródła", "src")],
        [btn("🏓 Test połączenia", "ping"), btn("❌ Zamknij", "close")],
    )
    return text, kb


def status_view(mem):
    t, s = time.time(), SETTINGS

    def src(name, key):
        if not s[key]:
            return f"{name} ⛔ wył."
        left = COOL.get(name, 0) - t
        return f"{name} ⏳ pauza {fmt_dur(left)}" if left > 0 else f"{name} ✅"

    active = sum(1 for m in MODELS if m["name"] not in s["disabled"])
    lines = ["📊 <b>Status bota</b>",
             f"⏱ działa: {fmt_dur(t - STATS['started'])} | cykli: {STATS['cycles']}"]
    if STATS["last_cycle"]:
        lines.append(f"🔁 ostatni cykl: {fmt_dur(t - STATS['last_cycle'])} temu "
                     f"(trwał {STATS['last_dur']:.0f} s, pobrano {STATS['last_items']} ofert)")
    else:
        lines.append("🔁 ostatni cykl: jeszcze nie było")
    lines += [f"📤 okazji wysłanych od startu: {STATS['sent_total']}",
              f"🧠 pamięć: {len(mem.list)} ofert",
              f"🧱 LEGO: {len(LEGO_POOL)} zestawów, {sum(len(v) for v in LEGO_POOL.values())} cen w puli",
              "🌐 " + " | ".join([src("OLX", "olx"), src("Vinted", "vinted")]),
              f"⚙️ min. zniżka {s['min_discount']}% | świeżość {s['fresh_h']} h | produkty {active}/{len(MODELS)} "
              f"| ryzyko: {risk_label(s['risk_hide'])}"]
    if s["paused"]:
        lines.append("⏸ <b>PAUZA</b> - skanowanie wstrzymane")
    if STATS["no_ref"]:
        lines.append("🧮 bez mediany (pomijane): " + html.escape(", ".join(STATS["no_ref"])))
    if STATS["last_error"]:
        lines.append("⚠️ ostatni błąd: " + html.escape(STATS["last_error"][:200]))
    return "\n".join(lines), kb_rows([btn("🔄 Odśwież", "st"), btn("⬅️ Menu", "m")])


def last_view():
    rec = list(STATS["recent"])[-10:][::-1]
    if not rec:
        return "📋 Brak okazji wysłanych od startu bota.", KB_BACK
    lines = ["📋 <b>Ostatnie okazje</b> (od najnowszej)"]
    for r in rec:
        risk = f"{r['risk']}/100" if r["risk"] is not None else "n/d"
        km_txt = f" | {r['km']:.0f} km" if r.get("km") is not None else ""
        lines.append(f"• {r['when']} <b>{r['price']:.0f} zł</b> ({r['diff']:+d}%) {html.escape(r['title'][:45])} "
                     f"| ryzyko {risk}{km_txt}\n  {html.escape(r['url'])}")
    return "\n".join(lines), KB_BACK


def choice_view(title, options, current, prefix, fmt):
    rows, row = [], []
    for v in options:
        row.append(btn(("✅ " if v == current else "") + fmt(v), f"{prefix}:{v}"))
        if len(row) == 3:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([btn("⬅️ Menu", "m")])
    return title, kb_rows(*rows)


def disc_view():
    return choice_view(f"💰 <b>Minimalna zniżka</b> względem mediany rynku (teraz {SETTINGS['min_discount']}%).\n"
                       "Droższe oferty są pomijane.", DISCOUNT_OPTIONS, SETTINGS["min_discount"], "d", lambda v: f"{v}%")


def fresh_view():
    return choice_view(f"🕒 <b>Świeżość ofert</b> (teraz {SETTINGS['fresh_h']} h od created_time).\n"
                       "Starsze oferty są pomijane.", FRESH_OPTIONS, SETTINGS["fresh_h"], "f", lambda v: f"{v} h")


def risk_view():
    return choice_view("🛡 <b>Filtr ryzyka</b>: ukrywa oferty z risk_score od podanej wartości.\n"
                       "Domyślnie wyłączony - wszystkie oferty są pokazywane z oceną ryzyka.",
                       RISK_OPTIONS, SETTINGS["risk_hide"], "r", lambda v: "bez filtra" if not v else f"ukryj ≥{v}")


def prod_view():
    rows, row = [], []
    for i, m in enumerate(MODELS):
        on = m["name"] not in SETTINGS["disabled"]
        row.append(btn(("✅ " if on else "⛔ ") + m["name"], f"p:{i}"))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([btn("✅ Włącz wszystkie", "p:all"), btn("⬅️ Menu", "m")])
    return "📦 <b>Produkty</b> - kliknij, aby włączyć/wyłączyć:", kb_rows(*rows)


def src_view():
    s = SETTINGS
    return ("🌐 <b>Źródła ofert</b>:",
            kb_rows([btn(("✅ " if s["olx"] else "⛔ ") + "OLX", "s:olx"),
                     btn(("✅ " if s["vinted"] else "⛔ ") + "Vinted", "s:vinted")],
                    [btn("⬅️ Menu", "m")]))


def do_action(mem, data):
    """Zmienia ustawienia / zwraca widok (tekst, klawiatura) dla przycisku."""
    s = SETTINGS
    try:
        if data == "st":
            return status_view(mem)
        if data == "last":
            return last_view()
        if data == "disc":
            return disc_view()
        if data.startswith("d:") and int(data[2:]) in DISCOUNT_OPTIONS:
            s["min_discount"] = int(data[2:])
            apply_settings()
            mem.save()
            return disc_view()
        if data == "frs":
            return fresh_view()
        if data.startswith("f:") and int(data[2:]) in FRESH_OPTIONS:
            s["fresh_h"] = int(data[2:])
            mem.save()
            return fresh_view()
        if data == "risk":
            return risk_view()
        if data.startswith("r:") and int(data[2:]) in RISK_OPTIONS:
            s["risk_hide"] = int(data[2:])
            mem.save()
            return risk_view()
        if data == "prod":
            return prod_view()
        if data == "p:all":
            s["disabled"] = []
            mem.save()
            return prod_view()
        if data.startswith("p:"):
            name = MODELS[int(data[2:])]["name"]
            s["disabled"] = [n for n in s["disabled"] if n != name] if name in s["disabled"] else s["disabled"] + [name]
            mem.save()
            return prod_view()
        if data == "src":
            return src_view()
        if data in ("s:olx", "s:vinted"):
            s[data[2:]] = not s[data[2:]]
            mem.save()
            return src_view()
        if data in ("pause", "resume"):
            s["paused"] = data == "pause"
            mem.save()
    except (ValueError, IndexError):
        trace(f"nieprawidłowy przycisk {data}")
    return menu_view()


def manual_search(mem, replay_h=None):
    try:
        c = run_cycle(mem, replay_h=replay_h, manual=True)
    except Exception:
        trace("ręczne szukanie")
        return "⚠️ Błąd podczas szukania - szczegóły w logu."
    s = SETTINGS
    out = ["♻️ <b>Świeże z 2 h sprawdzone ponownie.</b>" if replay_h else "🔎 <b>Szukanie zakończone.</b>",
           f"📥 pobrano {c['items']} ofert | 📤 wysłano {c['sent']} okazji"]
    if not c["sent"]:
        out.append(f"Brak okazji spełniających filtry (min. {s['min_discount']}% poniżej mediany, "
                   f"świeże ≤ {replay_h or s['fresh_h']} h).")
    if c["no_ref"]:
        out.append("🧮 Bez mediany (pominięto): " + html.escape(", ".join(sorted(set(c["no_ref"])))))
    if c.get("hidden"):
        out.append(f"🛡 Ukryto filtrem ryzyka: {c['hidden']}")
    return "\n".join(out)


def handle_callback(mem, cb):
    msg = cb.get("message") or {}
    cid = cb.get("id")
    if str((msg.get("chat") or {}).get("id")) != str(TG_CHAT):
        err("[MENU] ignoruję przycisk z obcego czatu")
        tg_api("answerCallbackQuery", {"callback_query_id": cid})
        return
    data, mid = cb.get("data") or "m", msg.get("message_id")

    def show(text, kb):
        res = tg_api("editMessageText", {"chat_id": TG_CHAT, "message_id": mid, "text": text[:4000],
                                          "parse_mode": "HTML", "reply_markup": kb,
                                          "disable_web_page_preview": True})
        if res is None or (not res.get("ok") and "not modified" not in str(res.get("description", ""))):
            send_menu(text, kb)

    if data == "close":
        tg_api("answerCallbackQuery", {"callback_query_id": cid})
        tg_api("deleteMessage", {"chat_id": TG_CHAT, "message_id": mid})
    elif data in ("go", "re"):
        tg_api("answerCallbackQuery", {"callback_query_id": cid, "text": "🔎 Szukam..."})
        show("🔎 <b>Szukam ofert...</b> (kilkanaście sekund)", KB_BACK)
        show(manual_search(mem, replay_h=2 if data == "re" else None),
             kb_rows([btn("🔎 Jeszcze raz" if data == "go" else "♻️ Jeszcze raz", data), btn("⬅️ Menu", "m")]))
    elif data == "ping":
        last = f"{fmt_dur(time.time() - STATS['last_cycle'])} temu" if STATS["last_cycle"] else "brak"
        tg_api("answerCallbackQuery", {"callback_query_id": cid, "text": f"🏓 Działa! Ostatni cykl: {last}",
                                        "show_alert": True})
    else:
        tg_api("answerCallbackQuery", {"callback_query_id": cid})
        show(*do_action(mem, data))


def handle_update(mem, u):
    if u.get("callback_query"):
        return handle_callback(mem, u["callback_query"])
    msg = u.get("message") or {}
    if not msg:
        return
    chat = str((msg.get("chat") or {}).get("id"))
    if chat != str(TG_CHAT):
        err(f"[MENU] ignoruję wiadomość z obcego czatu {chat}")
        return
    if time.time() - int(msg.get("date") or 0) > 600:
        return   # stara komenda z okresu, gdy bot nie działał
    parts = (msg.get("text") or "").strip().lower().split()
    cmd = parts[0].split("@")[0] if parts else ""
    if cmd in ("/menu", "/start", "/help", "/pomoc"):
        send_menu(*menu_view())
    elif cmd == "/status":
        send_menu(*status_view(mem))
    elif cmd == "/ostatnie":
        send_menu(*last_view())
    elif cmd == "/szukaj":
        send_menu("🔎 <b>Szukam ofert...</b>")
        send_menu(manual_search(mem), KB_BACK)
    elif cmd in ("/pauza", "/wznow"):
        SETTINGS["paused"] = cmd == "/pauza"
        mem.save()
        send_menu("⏸ Skanowanie wstrzymane. /wznow wznawia." if SETTINGS["paused"] else "▶️ Skanowanie wznowione.",
                  KB_BACK)
    else:
        send_menu("Nie znam tej komendy. Wpisz /menu.")


def poll_updates(mem, wait_s):
    """Czeka do wait_s sekund na komendy/przyciski (long polling) i je obsługuje."""
    payload = {"timeout": int(wait_s), "allowed_updates": ["message", "callback_query"]}
    if UPD_OFFSET[0] is not None:
        payload["offset"] = UPD_OFFSET[0]
    res = tg_api("getUpdates", payload, timeout=wait_s + 10)
    if not res or not res.get("ok"):
        time.sleep(min(max(wait_s, 1), 5))   # nie męcz API przy błędach
        return
    for u in res.get("result") or []:
        try:
            UPD_OFFSET[0] = u["update_id"] + 1
            handle_update(mem, u)
        except Exception:
            trace("obsługa komendy z menu")


def setup_menu():
    """Lista komend w Telegramie + pominięcie starych (nieaktualnych) przycisków z czasu przerwy."""
    tg_api("deleteWebhook", {"drop_pending_updates": False})
    tg_api("setMyCommands", {"commands": [{"command": c, "description": d} for c, d in BOT_COMMANDS]})
    res = tg_api("getUpdates", {"offset": -1, "timeout": 0})
    try:
        old = (res or {}).get("result") or []
        if old:
            UPD_OFFSET[0] = old[-1]["update_id"] + 1
    except Exception:
        trace("pomijanie starych aktualizacji")


def main():
    if not TG_TOKEN or not TG_CHAT:
        sys.exit("Brak TG_TOKEN / TG_CHAT_ID")
    mem = Mem()
    loop_mode = LOOP_MINUTES > 0
    manual = os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
    if STARTUP_MESSAGE and (loop_mode or manual):
        ok = tg_send(f"🤖 Bot wystartował - połączenie z Telegramem działa.\n"
                     f"Produktów: {len(MODELS)} | pamięć: {len(mem.list)} ofert | "
                     f"tryb: {'pętla ' + str(LOOP_MINUTES) + ' min co ~' + str(INTERVAL_S) + ' s' if loop_mode else 'jeden przebieg'}\n"
                     f"Oferty: min. {SETTINGS['min_discount']}% poniżej mediany rynku, świeże z ostatnich "
                     f"{SETTINGS['fresh_h']} h (created_time).\n"
                     + ("Menu: wpisz /menu" if loop_mode else "Menu działa w trybie pętli."), html_mode=False)
        log("Test Telegrama:", "OK" if ok else "BŁĄD - sprawdź TG_TOKEN / TG_CHAT_ID")
    if loop_mode:
        try:
            setup_menu()
            send_menu(*menu_view())
        except Exception:
            trace("start menu")
    end = time.time() + LOOP_MINUTES * 60
    next_cycle = time.time()
    while True:
        if time.time() >= next_cycle:
            try:
                if SETTINGS["paused"]:
                    log("⏸ pauza - pomijam cykl")
                else:
                    run_cycle(mem)
            except Exception:
                trace("cykl główny")
                mem.save()
            if not loop_mode:
                break
            next_cycle = time.time() + max(15, INTERVAL_S + random.uniform(-8, 8))
        if time.time() + 20 >= end:
            break
        try:
            poll_updates(mem, max(1, min(25, next_cycle - time.time())))
        except Exception:
            trace("nasłuch komend")
            time.sleep(3)
    mem.save()


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception:
        trace("FATAL")
