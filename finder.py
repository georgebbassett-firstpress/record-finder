"""First Press record finder.

Every hour:
  1. Scans the inventories of watched Discogs sellers and compares each
     listing with Discogs' suggested price for its condition.
  2. Price-checks a rotating slice of your want list and your own stock /
     sold records, looking for cheap copies.
  3. Sends Telegram alerts: big finds instantly, a seller with a pile of
     underpriced records as one batch message, everything else in a daily
     digest ranked by how good a deal it is and how well it fits your shop.

The seller watchlist, finds and profile live in a private state file (kept
in the GitHub Actions cache), never in this repository or the run logs,
because the repository is public.

Telegram commands (send them to your bot):
  /add <seller> [more]  start watching Discogs sellers
  /remove <seller>      stop watching a seller
  /list                 show watched sellers
  /status               show scan progress
  /digest               send the digest now
  /help                 show these commands
"""

import base64
import hashlib
import html
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from datetime import datetime
from zoneinfo import ZoneInfo

# ---------------------------------------------------------------- settings
def env(name, default, cast=str):
    return cast(os.environ.get(name) or default)


DISCOGS_TOKEN = os.environ["DISCOGS_TOKEN"]
DISCOGS_USER = env("DISCOGS_USER", "firstpressbrighton")
TG_TOKEN = env("TELEGRAM_BOT_TOKEN", "")
TG_CHAT = env("TELEGRAM_CHAT_ID", "")
SHEET_WEBHOOK = env("SHEET_WEBHOOK", "")  # Google Apps Script web app (see sheet_script.gs)
SEED_SELLERS = [s.strip() for s in env("SELLERS", "").split(",") if s.strip()]

MIN_CONDITION = env("MIN_CONDITION", "VG+")
MIN_SELLER_RATING = env("MIN_SELLER_RATING", 98, float)
MIN_SELLER_TOTAL = env("MIN_SELLER_TOTAL", 10, int)
VINYL_ONLY = env("VINYL_ONLY", "1") == "1"
# Budget: a sliding scale on the record's price (postage excluded) vs Discogs' suggested price.
#   £5 or less: at or under the Discogs price; then 10% below at £10, 20% at £15, 30% at £20.
#   £20-£60: 50%+ below. Nothing over £60.
# (7 Dec 2026: loosened twice, from 40%->60% / 80%, to find sellers for 30-50 record orders.
#  If it's too much, raise SCALE_LOW_OFF / BUDGET_OFF / OVER_BUDGET_OFF again.)
SCALE_LOW_PRICE = env("SCALE_LOW_PRICE", 5, float)
SCALE_LOW_OFF = env("SCALE_LOW_OFF", 0.0, float)
BUDGET_PRICE = env("BUDGET_PRICE", 20, float)
BUDGET_OFF = env("BUDGET_OFF", 0.30, float)
OVER_BUDGET_OFF = env("OVER_BUDGET_OFF", 0.50, float)
RULES_VERSION = 3  # bump when the rules loosen: every seller's stock gets looked at again
MAX_PRICE = env("MAX_PRICE", 60, float)            # hard ceiling
# Always-wanted titles (e.g. Christmas records): shown at any vibes, needing only
# KEYWORD_OFF below Discogs and a price up to BUDGET_PRICE. Comma-separated, case-insensitive.
KEYWORDS = [k.strip().lower() for k in env("KEYWORDS", "christmas,xmas").split(",") if k.strip()]
KEYWORD_OFF = env("KEYWORD_OFF", 0.20, float)
UK_POSTAGE = env("UK_POSTAGE", 5, float)          # when a listing gives none
EU_POSTAGE = env("EU_POSTAGE", 10, float)
WORLD_POSTAGE = env("WORLD_POSTAGE", 20, float)   # US / Japan etc. when the listing gives none
INCLUDE_EU = env("INCLUDE_EU", "1") == "1"
USE_WANTS = env("USE_WANTS", "0") == "1"   # want list is 23k records: off for now

# Your side: what you'd charge in the shop
SHOP_RATIO = env("SHOP_RATIO", 0.92, float)       # your Discogs prices are ~0.92x suggested (220-listing sample, Dec 2026)

# Alerting
INSTANT_OFF = env("INSTANT_OFF", 0.70, float)           # instant alert: 70%+ below Discogs...
INSTANT_MIN_GAP = env("INSTANT_MIN_GAP", 10, float)     # ...and £10+ under it
MAX_INSTANT_PER_RUN = env("MAX_INSTANT_PER_RUN", 8, int)
BATCH_THRESHOLD = env("BATCH_THRESHOLD", 50, int)       # seller with 50+ finds -> batch alert
BATCH_REPEAT_STEP = env("BATCH_REPEAT_STEP", 25, int)   # re-alert after 25 more
DIGEST_HOUR = env("DIGEST_HOUR", 7, int)                # UK time
DIGEST_SIZE = env("DIGEST_SIZE", 30, int)

# Want list / stock price watch (lowest copy on Discogs, any seller)
WATCH_RATIO = env("WATCH_RATIO", 0.45, float)    # lowest copy <= 45% of VG+ suggested
WATCH_MIN_GAP = env("WATCH_MIN_GAP", 8, float)
WATCH_MIN_VALUE = env("WATCH_MIN_VALUE", 15, float)     # only records worth £15+ at VG+
WATCH_MAX_FOR_SALE = env("WATCH_MAX_FOR_SALE", 25, int)  # common records: lowest copy is usually junk

# Run budget (runs start hourly)
RUN_MINUTES = env("RUN_MINUTES", 45, float)
PER_SELLER_MINUTES = env("PER_SELLER_MINUTES", 6, float)  # so one huge shop can't hog a run
BIG_SELLER = env("BIG_SELLER", 5000, int)        # shops bigger than this: newest stock only
BIG_SELLER_BACKLOG_PAGES = env("BIG_SELLER_BACKLOG_PAGES", 10, int)  # ...plus their newest 1,000 listings
# Seller pool
DAILY_ALL = env("DAILY_ALL", "0") == "1"           # check the whole pool daily instead of 1/7
POOL_TARGET = env("POOL_TARGET", 1000, int)              # discovered sellers to keep
MIN_STOCK = env("MIN_STOCK", 150, int)                   # discovered sellers need 150+ for sale
MIN_SELLER_TOTAL_FOUND = env("MIN_SELLER_TOTAL_FOUND", 50, int)  # ...and 50+ ratings
EU_SHARE = env("EU_SHARE", 0.5, float)                   # at most half the pool outside the UK
RETIRE_AFTER_SCANS = env("RETIRE_AFTER_SCANS", 4, int)   # 4 weekly checks with no finds -> retired
PROMOTE_FINDS = env("PROMOTE_FINDS", 3, int)             # 3+ finds in 30 days -> checked daily
FOUND_BACKLOG_PAGES = env("FOUND_BACKLOG_PAGES", 3, int) # first visit: newest 300 listings
DISCOVERY_SPAN = env("DISCOVERY_SPAN", 20_000_000, int)  # sample from roughly the last few weeks of listings
MINE_MINUTES = env("MINE_MINUTES", 14, float)            # run timeline (minutes from start)
FOUND_MINUTES = env("FOUND_MINUTES", 30, float)
DISCOVERY_MINUTES = env("DISCOVERY_MINUTES", 37, float)
VIBES_MIN = env("VIBES_MIN", 0, float)         # 0 = never filter on vibes, just rank and show it
RECHECK_MINUTES = env("RECHECK_MINUTES", 20, float)  # daily check that earlier finds are still for sale
PROFILE_REFRESH_DAYS = 7
PROFILE_MAX_PAGES = env("PROFILE_MAX_PAGES", 10_000, int)  # testing only
SUGGESTION_TTL_DAYS = 14
STATE_FILE = env("STATE_FILE", "state.json")
RUN_MODE = env("RUN_MODE", "full")  # "digest": commands, digest, sheet. "quick": recheck finds + sheet
DRY_RUN = env("DRY_RUN", "0") == "1"
VERBOSE = env("VERBOSE", "0") == "1"  # never set in GitHub: logs are public

GRADES = ["Mint (M)", "Near Mint (NM or M-)", "Very Good Plus (VG+)", "Very Good (VG)",
          "Good Plus (G+)", "Good (G)", "Fair (F)", "Poor (P)"]
SHORT = {"Mint (M)": "M", "Near Mint (NM or M-)": "NM", "Very Good Plus (VG+)": "VG+",
         "Very Good (VG)": "VG", "Good Plus (G+)": "G+", "Good (G)": "G", "Fair (F)": "F",
         "Poor (P)": "P"}
OK_GRADES = set(GRADES[: [SHORT[g] for g in GRADES].index(MIN_CONDITION) + 1])
MIN_SLEEVE = env("MIN_SLEEVE", "VG+")  # sleeve grade or better (no tatty sleeves)...
OK_SLEEVES = set(GRADES[: [SHORT[g] for g in GRADES].index(MIN_SLEEVE) + 1]) | {"Generic"}  # ...generic is fine
VGP = "Very Good Plus (VG+)"

EUROPE = {
    "Austria", "Belgium", "Bulgaria", "Croatia", "Cyprus", "Czech Republic", "Czechia", "Denmark",
    "Estonia", "Finland", "France", "Germany", "Greece", "Hungary", "Ireland", "Italy", "Latvia",
    "Lithuania", "Luxembourg", "Malta", "Netherlands", "Poland", "Portugal", "Romania", "Slovakia",
    "Slovenia", "Spain", "Sweden", "Norway", "Switzerland", "Iceland",
}

# Rough rates used only to pre-filter; every candidate is re-priced in GBP by Discogs.
ROUGH_GBP = {"GBP": 1, "EUR": 0.86, "USD": 0.79, "CAD": 0.57, "AUD": 0.52, "JPY": 0.0053,
             "CHF": 0.9, "SEK": 0.074, "NOK": 0.073, "DKK": 0.115, "NZD": 0.47, "PLN": 0.2}

START = time.time()
UK_TZ = ZoneInfo("Europe/London")


def log(msg):
    print(msg, flush=True)


def minutes():
    return (time.time() - START) / 60


def region(country):
    if country == "United Kingdom":
        return "UK"
    if country in EUROPE:
        return "EU"
    return "World"


# ---------------------------------------------------------------- discogs
_last_call = [0.0]
CALLS = Counter()


def discogs(path, params=None):
    """GET from the Discogs API, staying under 60 requests a minute."""
    url = "https://api.discogs.com" + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    for attempt in range(5):
        wait = 1.05 - (time.time() - _last_call[0])
        if wait > 0:
            time.sleep(wait)
        _last_call[0] = time.time()
        CALLS["discogs"] += 1
        req = urllib.request.Request(url, headers={
            "Authorization": f"Discogs token={DISCOGS_TOKEN}",
            "User-Agent": "FirstPressRecordFinder/2.0",
        })
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                if int(r.headers.get("X-Discogs-Ratelimit-Remaining", "60")) < 3:
                    time.sleep(10)
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 429:
                time.sleep(30)
                continue
            if e.code in (403, 404):
                return None
            if e.code >= 500:
                time.sleep(5 * (attempt + 1))
                continue
            raise
        except (urllib.error.URLError, TimeoutError):
            time.sleep(5 * (attempt + 1))
    return None


def pages(path, key, params=None, max_pages=10_000):
    params = dict(params or {}, per_page=100)
    page = 1
    while page <= max_pages:
        data = discogs(path, dict(params, page=page))
        if not data or not data.get(key):
            return
        yield from data[key]
        if page >= data["pagination"]["pages"]:
            return
        page += 1


# ---------------------------------------------------------------- telegram
def telegram(method, **params):
    if not TG_TOKEN:
        return None
    data = urllib.parse.urlencode(params).encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{TG_TOKEN}/{method}", data=data)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)
    except Exception as e:  # alerts must never crash a scan
        log(f"telegram {method} failed: {type(e).__name__}")
        return None


def say(text):
    """Send a message, split into Telegram-sized chunks on line breaks."""
    chunks, cur = [], ""
    for line in text.split("\n"):
        if len(cur) + len(line) + 1 > 3900:
            chunks.append(cur)
            cur = ""
        cur += line + "\n"
    if cur.strip():
        chunks.append(cur)
    for chunk in chunks:
        if DRY_RUN or not TG_CHAT:
            if VERBOSE:
                log("[telegram]\n" + chunk)
            continue
        telegram("sendMessage", chat_id=TG_CHAT, text=chunk, disable_web_page_preview="true")


def handle_commands(state):
    res = telegram("getUpdates", offset=state.get("tg_offset", 0), timeout=0)
    if not res or not res.get("ok"):
        return
    for upd in res["result"]:
        state["tg_offset"] = upd["update_id"] + 1
        msg = upd.get("message") or {}
        if str(msg.get("chat", {}).get("id")) != str(TG_CHAT):
            continue  # only listen to George
        text = (msg.get("text") or "").strip()
        cmd, _, arg = text.partition(" ")
        cmd, arg = cmd.lower().split("@")[0], arg.strip()
        sellers = state["sellers"]
        if cmd == "/add":
            names = [a.strip().strip("@") for a in arg.replace(",", " ").split() if a.strip()]
            if not names:
                say("Send it with a name, e.g. /add sellername")
            for name in names:
                user = discogs(f"/users/{urllib.parse.quote(name)}")
                if not user:
                    say(f"Couldn't find a Discogs user called {name}.")
                elif user["username"] in sellers:
                    sellers[user["username"]]["src"] = "mine"
                    say(f"Already watching {user['username']} - now checked every hour.")
                else:
                    sellers[user["username"]] = new_seller()
                    say(f"Now watching {user['username']} ({user.get('num_for_sale', '?')} for sale). "
                        "The first scan starts on the next run; big shops take a few hours.")
        elif cmd == "/remove" and arg:
            match = next((s for s in sellers if s.lower() == arg.strip("@").lower()), None)
            if match:
                del sellers[match]
                state.setdefault("removed", []).append(match)
                say(f"Stopped watching {match}.")
            else:
                say(f"I wasn't watching {arg}.")
        elif cmd == "/list":
            mine = sorted(n for n, v in sellers.items() if v["src"] == "mine")
            say("Your sellers:\n" + ("\n".join(mine) or "none yet") +
                f"\n\nPlus {len(sellers) - len(mine)} discovered sellers (see /status).")
        elif cmd == "/status":
            mine = {n: v for n, v in sellers.items() if v["src"] == "mine"}
            found = {n: v for n, v in sellers.items() if v["src"] == "found"}
            lines = [f"Your sellers ({len(mine)}, checked hourly):"]
            lines += [f"  {n}: {v.get('finds', 0)} finds" + ("" if v["swept"] else " (first scan in progress)")
                      for n, v in sorted(mine.items())]
            best = sorted(found.items(), key=lambda kv: -kv[1].get("finds", 0))[:10]
            lines.append(f"\nDiscovered sellers: {len(found)} of {POOL_TARGET} target, "
                         f"{sum(promoted(v) for v in found.values())} promoted to daily, "
                         f"{len(state.get('retired', {}))} retired")
            lines += [f"  {n}: {v.get('finds', 0)} finds" for n, v in best if v.get("finds")]
            p = state["profile"]
            lines.append(f"\nYour records price-checked this cycle: {state['watch'].get('cursor', 0)} "
                         f"of {len(p.get('prices', {}))}")
            lines.append(f"Waiting for the digest: {len(pending_finds(state))} finds, "
                         f"{len(state['watch_hits'])} cheap copies")
            say("\n".join(lines))
        elif cmd == "/digest":
            send_digest(state, forced=True)
        elif cmd in ("/help", "/start"):
            say(__doc__.split("Telegram commands (send them to your bot):")[1].strip())


# ---------------------------------------------------------------- profile
def refresh_profile(state):
    """Want list, your stock and your Discogs sales: what you sell and for how much."""
    p = state["profile"]
    if time.time() - p.get("t", 0) < PROFILE_REFRESH_DAYS * 86400:
        return
    wants, styles = [], Counter()
    want_pages = pages(f"/users/{DISCOGS_USER}/wants", "wants", max_pages=PROFILE_MAX_PAGES) if USE_WANTS else []
    for w in want_pages:
        wants.append(w["id"])
        info = w.get("basic_information") or {}
        for s in (info.get("styles") or []) + (info.get("genres") or []):
            styles[s] += 1
    prices = {}  # release id -> your price (stock), overwritten by actual sales
    for l in pages(f"/users/{DISCOGS_USER}/inventory", "listings", max_pages=PROFILE_MAX_PAGES):
        prices[str(l["release"]["id"])] = {"p": l["price"]["value"], "how": "listed at"}
    for o in pages("/marketplace/orders", "orders"):
        for item in o.get("items", []):
            prices[str(item["release"]["id"])] = {"p": item["price"]["value"], "how": "sold for"}
    if not wants and not prices:
        return  # Discogs hiccup; keep the old profile
    p.update({"t": time.time(), "wants": wants, "want_styles": dict(styles.most_common(300)),
              "prices": prices})
    state["watch"]["cursor"] = 0


def rebuild_styles(state):
    """Style weights from your want list plus the records you stock and sell."""
    p = state["profile"]
    styles = Counter(p.get("want_styles", {}))
    for rid in p.get("prices", {}):
        meta = state["releases"].get(rid)
        if meta:
            for s in meta["styles"] + meta["genres"]:
                styles[s] += 3  # your own records count more than wants
    total = sum(styles.values()) or 1
    p["styles"] = {s: round(c / total, 5) for s, c in styles.most_common(300)}


def fit(state, release_id):
    """0-1: how well a release matches what you want/sell."""
    p = state["profile"]
    rid = str(release_id)
    if rid in p.get("prices", {}):
        return 1.0
    if release_id in state["_want_set"]:
        return 0.9
    meta = release_meta(state, release_id)
    w = p.get("styles", {})
    top = max(w.values(), default=1)
    score = sum(w.get(s, 0) for s in meta.get("styles", []) + meta.get("genres", []))
    return round(min(score / (top * 1.5), 0.8), 2)


def release_meta(state, release_id):
    cache = state["releases"]
    key = str(release_id)
    if key not in cache or "have" not in cache[key]:
        r = discogs(f"/releases/{release_id}") or {}
        c = r.get("community") or {}
        artists = r.get("artists") or [{}]
        cache[key] = {"styles": r.get("styles") or [], "genres": r.get("genres") or [],
                      "have": c.get("have", 0), "want": c.get("want", 0),
                      "rating": (c.get("rating") or {}).get("average", 0),
                      "votes": (c.get("rating") or {}).get("count", 0),
                      "artist": (artists[0].get("name") or "").split(" (")[0]}
    return cache[key]



# ---------------------------------------------------------------- vibes
# A 0-10 "credibility" score for a record. Three signals, each 0-1:
#   heat   - Discogs collectors: how many want it vs how many already own it.
#            Cliff Richard / Foreigner ~0.07, Dire Straits 0.28, Talking Heads 0.5,
#            Slint 1.1, Can / Shuggie Otis 2+. Mainstream records everyone owns score low.
#   rating - Discogs community rating, shrunk towards average when few people rated it.
#   scene  - style/tag weights below.
# Plus MusicBrainz artist tags (joins scene) and ListenBrainz listens per listener
# ("devotion"): cult artists get replayed obsessively, background-music artists don't.
STYLE_VIBES = {
    # strong
    "Krautrock": 1, "Spiritual Jazz": 1, "Free Jazz": 0.9, "Avantgarde": 0.9, "Post-Punk": 0.9,
    "Library Music": 0.9, "Psychedelic": 0.85, "Psychedelic Rock": 0.8, "Space Rock": 0.85,
    "Shoegaze": 0.85, "Post Rock": 0.85, "Math Rock": 0.85, "Afrobeat": 0.9, "Jazz-Funk": 0.85,
    "Soul-Jazz": 0.85, "Modal": 0.85, "Hard Bop": 0.75, "Bossanova": 0.75, "MPB": 0.85,
    "Tropicalia": 0.95, "Deep Funk": 0.9, "Funk": 0.7, "Soul": 0.6, "Northern Soul": 0.85,
    "Dub": 0.85, "Roots Reggae": 0.75, "Rocksteady": 0.8, "Ska": 0.55, "Garage Rock": 0.75,
    "Experimental": 0.8, "Industrial": 0.75, "No Wave": 0.95, "Minimal": 0.7, "Ambient": 0.7,
    "Electro": 0.65, "Acid House": 0.7, "Deep House": 0.6, "Detroit Techno": 0.8, "Techno": 0.6,
    "Leftfield": 0.75, "Trip Hop": 0.6, "Abstract": 0.75, "Boom Bap": 0.7, "Conscious": 0.6,
    "Art Rock": 0.7, "Prog Rock": 0.55, "Post-Hardcore": 0.65, "Indie Rock": 0.55, "Lo-Fi": 0.75,
    "Folk": 0.55, "Psych Folk": 0.9, "Acid Folk": 0.9, "Cosmic Disco": 0.8, "Disco": 0.55,
    "Balearic": 0.8, "Field Recording": 0.8, "Musique Concrète": 0.9, "Contemporary Jazz": 0.55,
    "Fusion": 0.6, "Latin Jazz": 0.7, "Afro-Cuban": 0.75, "Highlife": 0.85, "Zouk": 0.6,
    "Punk": 0.65, "Hardcore": 0.55, "Noise": 0.7, "Drone": 0.75, "Synth-pop": 0.45, "New Wave": 0.35,
    # neutral-ish
    "Blues Rock": 0.0, "Classic Rock": -0.1, "Rock & Roll": 0.0, "Hard Rock": -0.05,
    "Pop Rock": -0.3, "Folk Rock": 0.2, "Country Rock": -0.2, "Heavy Metal": 0.0, "Ballad": -0.4,
    # weak
    "Soft Rock": -0.6, "AOR": -0.6, "Easy Listening": -0.9, "Schlager": -1, "Light Music": -0.8,
    "Big Band": -0.4, "Vocal": -0.4, "Musical": -0.7, "Soundtrack": 0.1, "Chanson": -0.2,
    "Europop": -0.7, "Eurodance": -0.6, "Novelty": -0.9, "Comedy": -0.9, "Holiday": -0.9,
    "Children's": -1, "Brass Band": -0.8, "Pipe & Drum": -1, "Polka": -1, "Country": -0.3,
    "Religious": -0.6, "Gospel": 0.2, "Opera": -0.4, "Romantic": -0.5, "Classical": -0.2,
    "Euro House": -0.4, "Hi NRG": -0.2, "Vaporwave": 0.2,
}


MB_UA = "FirstPressRecordFinder/2.0 (https://github.com/georgebbassett-firstpress/record-finder)"
_last_mb = [0.0]

# Extra MusicBrainz tag weights (MusicBrainz tags are lower-case, crowd-sourced).
TAG_VIBES = {
    "experimental rock": 0.8, "avant-garde": 0.9, "neo-psychedelia": 0.8, "progressive rock": 0.55,
    "art rock": 0.7, "post-punk": 0.9, "krautrock": 1, "spiritual jazz": 1, "free jazz": 0.9,
    "psychedelic rock": 0.8, "shoegaze": 0.85, "post-rock": 0.85, "math rock": 0.85, "afrobeat": 0.9,
    "jazz-funk": 0.85, "soul jazz": 0.85, "dub": 0.85, "no wave": 0.95, "library music": 0.9,
    "tropicália": 0.95, "tropicalia": 0.95, "mpb": 0.85, "northern soul": 0.85, "deep funk": 0.9,
    "cosmic disco": 0.8, "balearic": 0.8, "lo-fi": 0.75, "freak folk": 0.85, "psychedelic folk": 0.9,
    "garage rock": 0.75, "proto-punk": 0.9, "noise rock": 0.8, "industrial": 0.75, "ambient": 0.7,
    "soft rock": -0.6, "aor": -0.6, "easy listening": -0.9, "schlager": -1, "middle of the road": -0.8,
    "adult contemporary": -0.7, "pop": -0.3, "classic pop and rock": -0.2, "europop": -0.7,
    "crooner": -0.6, "christmas music": -0.9, "novelty": -0.9, "musicals": -0.7, "show tunes": -0.7,
    "pop rock": -0.3, "country": -0.3, "rock and roll": 0.0, "blues rock": 0.0, "hard rock": -0.05,
}


def artist_info(state, artist):
    """MusicBrainz tags + ListenBrainz listens per listener for an artist (cached 90 days).
    Both free, no key needed."""
    if not artist or artist.lower() in ("various", "unknown artist"):
        return None
    cache = state.setdefault("artists", {})
    hit = cache.get(artist)
    if hit and time.time() - hit["t"] < 90 * 86400:
        return hit
    hit = {"t": time.time(), "tags": [], "listens": 0, "users": 0}
    try:
        q = urllib.parse.urlencode({"query": f'artist:"{artist}"', "fmt": "json", "limit": 1})
        found = None
        for attempt in range(4):
            wait = 1.2 - (time.time() - _last_mb[0])  # MusicBrainz: 1 request a second
            if wait > 0:
                time.sleep(wait)
            _last_mb[0] = time.time()
            req = urllib.request.Request(f"https://musicbrainz.org/ws/2/artist?{q}", headers={"User-Agent": MB_UA})
            try:
                with urllib.request.urlopen(req, timeout=20) as r:
                    found = (json.load(r).get("artists") or [None])[0]
                break
            except urllib.error.HTTPError as e:
                if e.code != 503 or attempt == 3:
                    raise
                time.sleep(2 * (attempt + 1))  # throttled: back off and retry
        if found and found.get("score", 0) >= 90:
            tags = sorted(found.get("tags") or [], key=lambda t: -t.get("count", 0))
            hit["tags"] = [t["name"] for t in tags[:8]]
            body = json.dumps({"artist_mbids": [found["id"]]}).encode()
            req = urllib.request.Request("https://api.listenbrainz.org/1/popularity/artist", data=body,
                                         headers={"Content-Type": "application/json", "User-Agent": MB_UA})
            with urllib.request.urlopen(req, timeout=20) as r:
                pop = (json.load(r) or [{}])[0]
            hit["listens"] = pop.get("total_listen_count") or 0
            hit["users"] = pop.get("total_user_count") or 0
    except Exception:
        hit["t"] = time.time() - 89 * 86400  # failed: retry tomorrow rather than in 90 days
    cache[artist] = hit
    return hit


_STYLE_LOWER = None


def tag_vibe(tag):
    global _STYLE_LOWER
    if _STYLE_LOWER is None:
        _STYLE_LOWER = {k.lower(): v for k, v in STYLE_VIBES.items()}
    t = tag.lower()
    return TAG_VIBES.get(t, _STYLE_LOWER.get(t))


def vibes(state, release_id):
    """0-10 credibility score for a release, with the parts that made it."""
    meta = release_meta(state, release_id)
    import math
    have, want = meta.get("have", 0), meta.get("want", 0)
    heat = (math.log10((want + 10) / (have + 10)) + 1.3) / 1.8
    avg, n = meta.get("rating", 0), meta.get("votes", 0)
    shrunk = (avg * n + 3.9 * 20) / (n + 20)
    rating = (shrunk - 3.6) / 1.1
    weights = [STYLE_VIBES[s] for s in meta.get("styles", []) if s in STYLE_VIBES]
    art = artist_info(state, meta.get("artist"))
    if art:
        weights += [w for w in (tag_vibe(t) for t in art["tags"]) if w is not None]
    scene = (sum(weights) / len(weights) + 1) / 2 if weights else 0.5
    parts = {"heat": heat, "rating": rating, "scene": scene}
    if art and art["users"] > 300:
        devotion = art["listens"] / art["users"]  # Cliff Richard 10, Foreigner 22, Can 36, Mars Volta 82
        parts["devotion"] = (math.log10(max(devotion, 1)) - 1.0) / 0.9
        score = 0.40 * heat + 0.15 * rating + 0.25 * scene + 0.20 * parts["devotion"]
    else:
        score = 0.50 * heat + 0.20 * rating + 0.30 * scene
    parts = {k: round(max(0.0, min(1.0, v)), 2) for k, v in parts.items()}
    return round(max(0.0, min(1.0, score)) * 10, 1), parts

# ---------------------------------------------------------------- pricing
def suggestions(state, release_id):
    cache = state["suggestions"]
    key = str(release_id)
    hit = cache.get(key)
    if hit and time.time() - hit["t"] < SUGGESTION_TTL_DAYS * 86400:
        return hit["v"]
    data = discogs(f"/marketplace/price_suggestions/{release_id}") or {}
    values = {g: round(v["value"], 2) for g, v in data.items()
              if isinstance(v, dict) and v.get("currency") == "GBP"}
    cache[key] = {"t": time.time(), "v": values}
    return values


def rough_gbp(money):
    if not money:
        return None
    rate = ROUGH_GBP.get(money.get("currency"))
    return money["value"] * rate if rate else None


def shop_price(state, release_id, market):
    known = state["profile"].get("prices", {}).get(str(release_id))
    if known:
        return known["p"], known["how"]
    return round(market * SHOP_RATIO, 2), "est."


def needed_discount(price):
    """How far below Discogs a record must be, given its price (the sliding scale)."""
    if price > MAX_PRICE:
        return None
    if price > BUDGET_PRICE:
        return OVER_BUDGET_OFF
    if price <= SCALE_LOW_PRICE:
        return SCALE_LOW_OFF
    step = (price - SCALE_LOW_PRICE) / (BUDGET_PRICE - SCALE_LOW_PRICE)
    return SCALE_LOW_OFF + step * (BUDGET_OFF - SCALE_LOW_OFF)


def keyword_hit(title):
    t = (title or "").lower()
    return next((k for k in KEYWORDS if k in t), None)


def keyword_ok(price, market, slack=0.0):
    return market > 0 and price <= BUDGET_PRICE and 1 - price / market >= KEYWORD_OFF - slack


def worth_it(price, market, slack=0.0):
    need = needed_discount(price)
    return need is not None and market > 0 and 1 - price / market >= need - slack


def is_vinyl(fmt):
    """Discogs format strings: 'LP, Album', '7", Single', '2xLP + 2xCD', 'CD, Album'..."""
    parts = [p.strip() for p in (fmt or "").split("+")]
    return any(p.split(",")[0].strip().split("x")[-1] in ("LP", '7"', '10"', '12"', "Vinyl")
               or p.startswith(("LP", '7"', '10"', '12"')) for p in parts)


def evaluate(state, listing):
    """Return a find dict if the listing is underpriced, else None."""
    if listing.get("condition") not in OK_GRADES:
        return None
    if VINYL_ONLY and not is_vinyl(listing["release"].get("format")):
        return None
    if listing.get("sleeve_condition") not in OK_SLEEVES:
        return None
    where = region(listing.get("ships_from"))
    if not where:
        return None
    seller = listing.get("seller", {})
    stats = seller.get("stats") or {}
    try:
        if float(stats.get("rating") or 0) < MIN_SELLER_RATING or int(stats.get("total") or 0) < MIN_SELLER_TOTAL:
            return None
    except ValueError:
        return None

    default_post = {"UK": UK_POSTAGE, "EU": EU_POSTAGE}.get(where, WORLD_POSTAGE)
    price = rough_gbp(listing.get("price"))
    if price is None or price > MAX_PRICE * 1.15:
        return None
    post = rough_gbp(listing.get("shipping_price")) or default_post

    rid = listing["release"]["id"]
    market = suggestions(state, rid).get(listing["condition"])
    if not market:
        return None
    shop, how = shop_price(state, rid, market)
    kw = keyword_hit(listing["release"].get("description") or listing["release"].get("title"))
    if not (worth_it(price, market, slack=0.05) or (kw and keyword_ok(price, market, slack=0.05))):
        return None  # not close: skip the exact re-price

    exact = discogs(f"/marketplace/listings/{listing['id']}", {"curr_abbr": "GBP"})
    if not exact or exact.get("status") != "For Sale":
        return None
    price = exact["price"]["value"]
    post = (exact.get("shipping_price") or {}).get("value") or default_post
    cost = price + post
    if not (worth_it(price, market) or (kw and keyword_ok(price, market))):
        return None

    discount = 1 - price / market
    f = fit(state, rid)
    v, vparts = vibes(state, rid)
    if v < VIBES_MIN:
        return None
    rel = listing["release"]
    return {
        "id": listing["id"],
        "rid": rid,
        "title": rel.get("description") or f"{rel.get('artist')} - {rel.get('title')}",
        "media": SHORT.get(listing["condition"], listing["condition"]),
        "sleeve": SHORT.get(listing.get("sleeve_condition"), "generic" if listing.get("sleeve_condition") == "Generic" else "?"),
        "price": round(price, 2),
        "post": round(post, 2),
        "market": round(market, 2),
        "discount": round(discount, 2),
        "shop": shop,
        "shop_how": how,
        "margin": round(shop - cost, 2),
        "markup": round(shop / cost, 2),
        "fit": f,
        "vibes": v,
        "vibes_parts": vparts,
        "want": rid in state["_want_set"],
        "keyword": kw,
        "region": where,
        "country": listing.get("ships_from"),
        "seller": seller.get("username"),
        "rating": stats.get("rating"),
        "ratings": stats.get("total"),
        "comments": html.unescape(listing.get("comments") or "")[:140],
        "t": time.time(),
        "score": score(discount, f, where, stats, v),
        "sent": None,  # "instant" | "batch" | "digest"
    }


def score(discount, fit_, where, stats, vibes_=5.0):
    """Deal quality first, then vibes and fit with your shop, then UK and seller reputation."""
    s = discount * 50 + vibes_ * 2.5 + fit_ * 15
    s += {"UK": 10, "EU": 4}.get(where, 0)
    try:
        s += max(0.0, float(stats.get("rating") or 0) - 98) * 2.5  # 98% -> 0, 100% -> 5
    except ValueError:
        pass
    return round(s, 1)


# ---------------------------------------------------------------- still for sale?
def recheck_finds(state, budget):
    """Look up earlier finds again (least recently checked first). Sold, removed or
    re-priced-out listings are marked gone and drop out of the sheet and digest."""
    t0 = minutes()
    live = [f for f in state["finds"] if not f.get("gone")]
    live.sort(key=lambda f: f.get("checked", f["t"]))
    gone = 0
    for f in live:
        if minutes() - t0 >= budget or minutes() >= RUN_MINUTES:
            break
        d = discogs(f"/marketplace/listings/{f['id']}", {"curr_abbr": "GBP"})
        f["checked"] = time.time()
        if not d or d.get("status") != "For Sale":
            f["gone"] = True
            gone += 1
        elif abs(d["price"]["value"] - f["price"]) > 0.01:
            new = d["price"]["value"]
            if not (worth_it(new, f["market"]) or (f.get("keyword") and keyword_ok(new, f["market"]))):
                f["gone"] = True  # price went up: no longer a deal
                gone += 1
            else:
                f["price"] = round(new, 2)
                f["discount"] = round(1 - new / f["market"], 2)
                f["margin"] = round(f["shop"] - new - f["post"], 2)
                f["logged"] = False
                state["sheet_v"] = 0
    if gone:
        state["sheet_v"] = 0  # rewrite the sheet without them
    return gone


# ---------------------------------------------------------------- google sheet
GOOD_SLEEVES = {SHORT[g] for g in OK_SLEEVES if g in SHORT} | {"generic", "Generic"}


def tidy_finds(state, minutes_budget=8):
    """Bring older finds up to the current rules: drop tatty sleeves, add missing vibes."""
    before = len(state["finds"])
    state["finds"] = [f for f in state["finds"] if f.get("sleeve") in GOOD_SLEEVES]
    if len(state["finds"]) != before:
        state["sheet_v"] = 0  # sheet needs a full refresh
    t0 = minutes()
    for f in state["finds"]:
        if "vibes" not in f and minutes() - t0 < minutes_budget:
            f["vibes"], f["vibes_parts"] = vibes(state, f["rid"])
            f["logged"] = False
            state["sheet_v"] = 0


def _post_sheet(payload):
    req = urllib.request.Request(SHEET_WEBHOOK, data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as r:
        try:
            return json.loads(r.read() or b"{}")
        except ValueError:
            return {}


def seller_summary(state, live):
    """One row per seller: what's there to buy, what it costs as one parcel, what it's worth."""
    groups = {}
    for f in live:
        groups.setdefault(f["seller"], []).append(f)
    rows = []
    for name, g in groups.items():
        g.sort(key=lambda f: -f["margin"])
        spend = sum(f["price"] for f in g)
        post = max(f["post"] for f in g)  # one parcel: roughly the dearest single postage
        cost = spend + post
        value = sum(f["shop"] for f in g)
        vib = [f.get("vibes", 0) for f in g]
        coolest = max(g, key=lambda f: f.get("vibes", 0))
        info = state["sellers"].get(name, {})
        xmas = sum(1 for f in g if f.get("keyword"))
        rows.append([
            f'=HYPERLINK("https://www.discogs.com/seller/{name}/profile","{name}")',
            f"{g[0]['rating']}%", g[0].get("country") or g[0]["region"], len(g),
            round(spend, 2), round(post, 2), round(cost, 2), round(value, 2), round(value - cost, 2),
            round(sum(f["discount"] for f in g) / len(g), 2), round(sum(vib) / len(vib), 1),
            f"{g[0]['title']} (£{g[0]['price']:.2f}, margin £{g[0]['margin']:.0f})",
            f"{coolest['title']} ({coolest.get('vibes', 0):.0f}/10)",
            xmas or "", "yours" if info.get("src") == "mine" else "discovered",
            time.strftime("%d %b", time.localtime(max(f["t"] for f in g))),
        ])
    rows.sort(key=lambda r: -r[8])
    head = ["Seller", "Rating", "Ships from", "Records", "Records £", "Postage £ (one parcel)",
            "Total cost £", "Your shop value £", "Margin £", "Avg below Discogs", "Avg vibes",
            "Best margin", "Coolest", "Christmas", "Source", "Latest find"]
    return [head] + rows


def log_to_sheet(state):
    """Send finds to the sheet. After rule changes, rewrite the whole Finds tab."""
    if not SHEET_WEBHOOK or DRY_RUN:
        return
    try:
        live = [f for f in state["finds"] if not f.get("gone")]
        probe = _post_sheet({"finds": [], "mode": "probe", "rebuild": False})
        v = probe.get("v") or 1
        if state.get("sheet_v") != 2:
            if v < 2:
                # Sheet still runs the old script (no Vibes column): put vibes in the
                # record title instead, so it shows until the script is redeployed.
                todo = [f for f in live if not f.get("logged")]
                for i in range(0, len(todo), 300):
                    batch = todo[i:i + 300]
                    _post_sheet({"finds": [dict(f, title=f"{f['title']}  [vibes {f.get('vibes', 0):.0f}/10]")
                                           for f in batch]})
                    for f in batch:
                        f["logged"] = True
                return
            finds = live
            res = {}
            for i in range(0, max(len(finds), 1), 300):
                last = i + 300 >= len(finds)
                res = _post_sheet({"finds": finds[i:i + 300], "mode": "replace" if i == 0 else "append",
                                   "rebuild": last and v >= 3})  # v2 script would wipe George's controls
            if (res.get("v") or 0) >= 2:  # only once the sheet runs the v2+ script
                state["sheet_v"] = 2
                for f in finds:
                    f["logged"] = True
            return
        todo = [f for f in live if not f.get("logged")]
        for i in range(0, len(todo), 300):
            batch = todo[i:i + 300]
            _post_sheet({"finds": batch, "mode": "append", "rebuild": v >= 3})
            for f in batch:
                f["logged"] = True
    except Exception as e:
        log(f"sheet update failed: {type(e).__name__}")


# ---------------------------------------------------------------- messages
def flag(f):
    return {"UK": "🇬🇧", "EU": "🇪🇺"}.get(f["region"], "🌍") + ("" if f["region"] == "UK" else f" {f.get('country', '')}")


def find_line(f, short=False):
    star = "★ " if f["want"] else ""
    vib = f" · vibes {f['vibes']:.0f}/10" if "vibes" in f else ""
    line = (f"{star}{f['title']} [{f['media']}/{f['sleeve']}]{vib}\n"
            f"   £{f['price']:.2f}+£{f['post']:.0f} post · Discogs £{f['market']:.0f} "
            f"(-{f['discount']:.0%}) · your shop £{f['shop']:.0f} {f['shop_how']} → "
            f"margin £{f['margin']:.0f} ({f['markup']:.1f}×)")
    if not short:
        line += f"\n   https://www.discogs.com/sell/item/{f['id']}"
    return line


def instant_alert(f):
    text = (f"🔥 {flag(f)} {find_line(f, short=True)}\n"
            f"Seller: {f['seller']} ({f['rating']}%, {f['ratings']} ratings)\n")
    if f["comments"]:
        text += f"“{f['comments']}”\n"
    text += f"https://www.discogs.com/sell/item/{f['id']}"
    say(text)


def batch_alert(seller, finds):
    finds = sorted(finds, key=lambda f: -f["score"])
    f0 = finds[0]
    head = (f"📦 {flag(f0)} {seller} has {len(finds)} underpriced records "
            f"({f0['rating']}%, {f0['ratings']} ratings)\n"
            f"https://www.discogs.com/seller/{urllib.parse.quote(seller)}/profile\n")
    body = "\n".join(f"{i}. {find_line(f)}" for i, f in enumerate(finds[:25], 1))
    more = f"\n…and {len(finds) - 25} more in the digest." if len(finds) > 25 else ""
    say(head + "\n" + body + more)


def pending_finds(state):
    return [f for f in state["finds"] if not f.get("sent") and not f.get("gone")]


def send_digest(state, forced=False):
    now = datetime.now(UK_TZ)
    today = now.strftime("%Y-%m-%d")
    if not forced and (now.hour < DIGEST_HOUR or state.get("digest_date") == today):
        return
    allfinds = pending_finds(state)
    kwfinds = sorted([f for f in allfinds if f.get("keyword")], key=lambda f: -f["discount"])
    finds = sorted([f for f in allfinds if not f.get("keyword")], key=lambda f: -f["score"])
    hits = sorted(state["watch_hits"], key=lambda h: h["ratio"])
    state["digest_date"] = today
    if not finds and not hits and not kwfinds:
        if forced:
            say("Nothing new for the digest yet.")
        return
    parts = [f"🗞 Daily digest, {now.strftime('%a %d %b')}"]
    if finds:
        parts.append(f"\nBest finds from watched sellers ({len(finds)}):")
        for i, f in enumerate(finds[:DIGEST_SIZE], 1):
            parts.append(f"{i}. {flag(f)} {find_line(f)}\n   {f['seller']} ({f['rating']}%)")
        if len(finds) > DIGEST_SIZE:
            parts.append(f"…plus {len(finds) - DIGEST_SIZE} lower-ranked ones.")
    if kwfinds:
        parts.append(f"\n🎄 Christmas & other always-wanted titles ({len(kwfinds)}):")
        for f in kwfinds[:25]:
            parts.append(f"• {flag(f)} {find_line(f)}\n   {f['seller']} ({f['rating']}%)")
    if hits:
        parts.append("\nCheap copies of records you stock or have sold (lowest price on Discogs, any grade "
                     "or country, so check condition and seller):")
        for h in hits[:20]:
            tag = "your stock" if h["mine"] else "want list"
            parts.append(f"• {h['title']} — lowest £{h['low']:.2f} vs VG+ £{h['vgp']:.0f} "
                         f"({h['n']} for sale, {tag})\n   "
                         f"https://www.discogs.com/sell/release/{h['rid']}?ships_from=United+Kingdom")
    say("\n".join(parts))
    for f in finds + kwfinds:
        f["sent"] = "digest"
    state["watch_hits"] = []


# ---------------------------------------------------------------- seller pool
# Two kinds of seller:
#   "mine"  - sellers you added (or bought from). Checked every hour, never retired.
#   "found" - sellers the finder discovered itself. Split into 7 groups, one group
#             checked per day, so the whole pool is covered each week. Sellers that
#             produce finds are promoted to daily checks; ones that produce nothing
#             for RETIRE_AFTER_SCANS weekly checks are retired to make room.
def new_seller(src="mine"):
    return {"src": src, "swept": False, "page": 1, "hwm": 0, "batch_at": 0,
            "added": time.time(), "scans": 0, "finds": 0, "last": 0, "recent": []}


def group_of(name):
    return int(hashlib.md5(name.lower().encode()).hexdigest(), 16) % 7


def record_find(state, run, f):
    if f["id"] in state["_alerted"]:
        return
    state["_alerted"].add(f["id"])
    state["finds"].append(f)
    run["finds"] += 1
    info = state["sellers"].get(f["seller"])
    if info:
        info["finds"] = info.get("finds", 0) + 1
        info.setdefault("recent", []).append(f["t"])
    if (f["discount"] >= INSTANT_OFF and f["market"] - f["price"] >= INSTANT_MIN_GAP
            and run["instant"] < MAX_INSTANT_PER_RUN):
        f["sent"] = "instant"
        run["instant"] += 1
        instant_alert(f)


def scan_seller(state, name, info, run, deadline):
    """Check a seller's listings, newest first.

    First visit: work through their stock (all of it for your own sellers with
    up to BIG_SELLER listings, otherwise the newest few pages), resuming across
    runs. After that: only listings newer than the last one we saw.
    """
    t0 = minutes()
    old_hwm = info.get("hwm", 0)
    page = info.get("page", 1) if not info["swept"] else 1
    backlog = BIG_SELLER_BACKLOG_PAGES if info["src"] == "mine" else FOUND_BACKLOG_PAGES
    while minutes() < deadline and minutes() - t0 < PER_SELLER_MINUTES:
        data = discogs(f"/users/{urllib.parse.quote(name)}/inventory",
                       {"sort": "listed", "sort_order": "desc", "per_page": 100, "page": page})
        if not data or not data.get("listings"):
            info["swept"], info["page"] = True, 1
            break
        items = data["pagination"]["items"]
        if page == 1:
            info["hwm"] = max(info.get("hwm", 0), max(l["id"] for l in data["listings"]))
            state["max_listing"] = max(state.get("max_listing", 0), info["hwm"])
        listings = data["listings"] if not info["swept"] else [l for l in data["listings"] if l["id"] > old_hwm]
        for listing in listings:
            if minutes() >= deadline:
                break
            f = evaluate(state, listing)
            run["checked"] += 1
            if f:
                record_find(state, run, f)
        if minutes() >= deadline:
            break
        if info["swept"] and len(listings) < len(data["listings"]):
            break  # reached stock we'd already checked
        limit = data["pagination"]["pages"]
        if info["src"] != "mine" or items > BIG_SELLER:
            limit = min(limit, backlog)
        if page >= limit:
            info["swept"], info["page"] = True, 1
            break
        page += 1
        if not info["swept"]:
            info["page"] = page
    info["last"] = time.time()
    check_batch(state, name, info)


def check_batch(state, name, info):
    """One message when a seller has BATCH_THRESHOLD+ underpriced records."""
    cutoff = time.time() - 30 * 86400
    mine = [f for f in state["finds"] if f["seller"] == name and f["t"] > cutoff and not f.get("gone")]
    last = info.get("batch_at", 0)
    if len(mine) >= BATCH_THRESHOLD and (not last or len(mine) >= last + BATCH_REPEAT_STEP):
        batch_alert(name, mine)
        info["batch_at"] = len(mine)
        for f in mine:
            f["sent"] = f.get("sent") or "batch"


def promoted(info):
    month = time.time() - 30 * 86400
    return sum(1 for t in info.get("recent", []) if t > month) >= PROMOTE_FINDS


def due_found_sellers(state):
    """Discovered sellers to check today: today's group, plus promoted ones."""
    today = datetime.now(UK_TZ)
    start_of_day = today.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    due = []
    for name, info in state["sellers"].items():
        if info["src"] != "found" or info.get("last", 0) >= start_of_day:
            continue
        if DAILY_ALL or group_of(name) == today.weekday() or promoted(info) or not info["swept"]:
            due.append(name)
    # promoted first, then never-checked, then the rest
    due.sort(key=lambda n: (not promoted(state["sellers"][n]), state["sellers"][n]["swept"]))
    return due


def retire_idle(state):
    """Drop discovered sellers that never turn anything up, to make room for new ones."""
    retired = state.setdefault("retired", {})
    for name, info in list(state["sellers"].items()):
        if info["src"] == "found" and info.get("scans", 0) >= RETIRE_AFTER_SCANS and info.get("finds", 0) == 0:
            del state["sellers"][name]
            retired[name] = time.time()
    cutoff = time.time() - 120 * 86400  # give retired sellers another go after ~4 months
    for name in [n for n, t in retired.items() if t < cutoff]:
        del retired[name]


def discover_sellers(state, deadline):
    """Find new sellers by sampling recent listings through the official API.

    Picks random recent listing IDs and looks them up. Live listings tell us
    the seller, where they ship from and their rating; good UK/EU shops with
    enough stock join the pool. Busy sellers list more, so they turn up more.
    """
    found = [n for n, i in state["sellers"].items() if i["src"] == "found"]
    if len(found) >= POOL_TARGET:
        return
    top = state.get("max_listing", 0)
    if not top:
        return
    retired = state.setdefault("retired", {})
    rejected = state.setdefault("rejected", {})
    eu = sum(1 for n in found if state["sellers"][n].get("region") not in (None, "UK"))
    added = 0
    rng = __import__("random").Random()
    while minutes() < deadline and len(found) + added < POOL_TARGET:
        lid = top - rng.randint(0, DISCOVERY_SPAN) + rng.randint(0, 50_000)
        d = discogs(f"/marketplace/listings/{lid}")
        if not d or d.get("status") != "For Sale":
            continue
        state["max_listing"] = max(state["max_listing"], d["id"])
        seller = d.get("seller") or {}
        name = seller.get("username")
        if not name or name in state["sellers"] or name in retired or name in rejected:
            continue
        stats = seller.get("stats") or {}
        where = region(d.get("ships_from"))
        try:
            ok = (where and float(stats.get("rating") or 0) >= MIN_SELLER_RATING
                  and int(stats.get("total") or 0) >= MIN_SELLER_TOTAL_FOUND)
        except ValueError:
            ok = False
        if ok and where != "UK" and eu >= EU_SHARE * POOL_TARGET:
            ok = False
        if ok:
            user = discogs(f"/users/{urllib.parse.quote(name)}") or {}
            ok = (user.get("num_for_sale") or 0) >= MIN_STOCK
        if not ok:
            rejected[name] = time.time()
            continue
        info = new_seller("found")
        info["region"] = where
        state["sellers"][name] = info
        added += 1
        eu += where != "UK"
    if len(rejected) > 50_000:
        state["rejected"] = dict(sorted(rejected.items(), key=lambda kv: kv[1])[-30_000:])
    state.setdefault("discovered_total", 0)
    state["discovered_total"] += added
    return added


# ---------------------------------------------------------------- want list / stock watch
def watch_releases(state):
    """Price-check a rotating slice of your stock/sold records and want list."""
    p = state["profile"]
    mine = list(p.get("prices", {}).keys())
    ids = mine + ([str(w) for w in p.get("wants", []) if str(w) not in p.get("prices", {})]
                  if USE_WANTS else [])
    if not ids:
        return
    w = state["watch"]
    recent = w.setdefault("recent", {})
    week = time.time() - 7 * 86400
    for k in [k for k, t in recent.items() if t < week]:
        del recent[k]
    mine_set = set(mine)
    while minutes() < RUN_MINUTES:
        i = w.get("cursor", 0)
        if i >= len(ids):
            w["cursor"] = 0
            w["cycles"] = w.get("cycles", 0) + 1
            break
        rid = ids[i]
        w["cursor"] = i + 1
        if rid in mine_set:
            release_meta(state, rid)  # one-off, builds your style profile
        if rid in recent:
            continue
        stats = discogs(f"/marketplace/stats/{rid}", {"curr_abbr": "GBP"}) or {}
        low = (stats.get("lowest_price") or {}).get("value")
        n = stats.get("num_for_sale") or 0
        if not low or not n or n > WATCH_MAX_FOR_SALE:
            continue
        # Only spend a suggestions call when the lowest price is plausibly cheap.
        vgp = suggestions(state, rid).get(VGP)
        if not vgp or vgp < WATCH_MIN_VALUE or low > WATCH_RATIO * vgp or vgp - low < WATCH_MIN_GAP:
            continue
        recent[rid] = time.time()
        meta = discogs(f"/releases/{rid}") or {}
        title = f"{', '.join(a['name'] for a in meta.get('artists', [])[:2])} - {meta.get('title', rid)}"
        state["watch_hits"].append({"rid": rid, "title": title, "low": low, "vgp": vgp, "n": n,
                                    "ratio": round(low / vgp, 2), "mine": rid in mine_set})


# ---------------------------------------------------------------- state
def _keystream(key, n):
    out, i = b"", 0
    while len(out) < n:
        out += hashlib.sha256(f"{key}:{i}".encode()).digest()
        i += 1
    return out[:n]


def read_seller_file(path="sellers.enc"):
    """Seller list added from Claude chats. Scrambled with the Discogs token so the
    public repo doesn't reveal it."""
    try:
        raw = base64.b64decode(open(path).read())
    except FileNotFoundError:
        return []
    data = bytes(a ^ b for a, b in zip(raw, _keystream(DISCOGS_TOKEN, len(raw))))
    try:
        return json.loads(data)
    except ValueError:
        log("sellers.enc unreadable")
        return []


def load_state():
    try:
        with open(STATE_FILE) as f:
            state = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        state = {}
    for k, v in {"sellers": {}, "suggestions": {}, "releases": {}, "finds": [], "watch_hits": [],
                 "profile": {}, "watch": {}, "tg_offset": 0}.items():
        state.setdefault(k, v)
    for n in state.pop("foreign", []):  # sellers dropped for being outside UK/EU: bring back
        if n in state.get("removed", []):
            state["removed"].remove(n)
    removed = set(state.setdefault("removed", []))
    for s in SEED_SELLERS + read_seller_file():
        if s not in removed:
            state["sellers"].setdefault(s, new_seller())
    if state.get("rules_v") != RULES_VERSION:
        for info in state["sellers"].values():  # re-sweep stock under the new rules
            info["swept"], info["page"] = False, 1
        state["rules_v"] = RULES_VERSION
    for info in state["sellers"].values():
        base = new_seller(info.get("src", "mine"))
        if "seen" in info:  # migrate from the per-listing list to a high-water mark
            info["hwm"] = max(info["seen"], default=0)
            del info["seen"]
        for k, v in base.items():
            info.setdefault(k, v)
    state["_alerted"] = {f["id"] for f in state["finds"]} | set(state.pop("alerted", []))
    state["_want_set"] = set(state["profile"].get("wants", []))
    return state


def save_state(state):
    month = time.time() - 30 * 86400
    state["finds"] = [f for f in state["finds"] if f.get("t", 0) > month][-25000:]
    state["watch_hits"] = state["watch_hits"][-200:]
    week2 = time.time() - SUGGESTION_TTL_DAYS * 86400
    state["suggestions"] = {k: v for k, v in state["suggestions"].items() if v["t"] > week2}
    if len(state["releases"]) > 30000:
        state["releases"] = dict(list(state["releases"].items())[-20000:])
    out = {k: v for k, v in state.items() if not k.startswith("_")}
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(out, f)
    os.replace(tmp, STATE_FILE)


def main():
    state = load_state()
    run = {"checked": 0, "finds": 0, "instant": 0, "found_scanned": 0, "discovered": 0, "gone": 0}
    try:
        handle_commands(state)
        tidy_finds(state)
        if RUN_MODE == "quick":  # manual: is everything still for sale? then refresh the sheet
            run["gone"] = recheck_finds(state, RECHECK_MINUTES)
            save_state(state)
            log_to_sheet(state)
            return
        if RUN_MODE == "digest":
            send_digest(state)
            log_to_sheet(state)
            return
        refresh_profile(state)
        state["_want_set"] = set(state["profile"].get("wants", []))
        save_state(state)
        # 1. Your sellers, every hour (already-swept first so new stock is quick).
        mine = sorted((n for n, i in state["sellers"].items() if i["src"] == "mine"),
                      key=lambda n: state["sellers"][n]["swept"] is False)
        for name in mine:
            if minutes() >= MINE_MINUTES:
                break
            scan_seller(state, name, state["sellers"][name], run, MINE_MINUTES)
            save_state(state)
        handle_commands(state)
        # 2. Today's slice of discovered sellers.
        for name in due_found_sellers(state):
            if minutes() >= FOUND_MINUTES:
                break
            info = state["sellers"][name]
            scan_seller(state, name, info, run, FOUND_MINUTES)
            if info["swept"]:
                info["scans"] = info.get("scans", 0) + 1
                run["found_scanned"] += 1
            save_state(state)
        retire_idle(state)
        # 3. Grow the pool towards POOL_TARGET.
        run["discovered"] = discover_sellers(state, DISCOVERY_MINUTES) or 0
        save_state(state)
        run["gone"] = recheck_finds(state, RECHECK_MINUTES)
        save_state(state)
        handle_commands(state)
        # 4. Price-check your own records with what's left.
        watch_releases(state)
        rebuild_styles(state)
        handle_commands(state)
        send_digest(state)
        log_to_sheet(state)
    finally:
        save_state(state)
    # Counts only: the run log is public.
    log(f"sellers={len(state['sellers'])} found_scanned={run['found_scanned']} "
        f"discovered={run['discovered']} checked={run['checked']} finds={run['finds']} gone={run['gone']} "
        f"instant={run['instant']} watch_hits={len(state['watch_hits'])} "
        f"calls={CALLS['discogs']} minutes={minutes():.1f}")


if __name__ == "__main__":
    sys.exit(main())
