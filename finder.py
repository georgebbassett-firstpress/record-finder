"""First Press record finder.

Scans the Discogs inventories of a watchlist of sellers, compares each
listing with Discogs' suggested price for its condition, and sends a
Telegram alert for anything priced well below market value.

The seller watchlist and all finds live in a private state file (kept in
the GitHub Actions cache), never in this repository or in the run logs,
because the repository is public.

Telegram commands (send them to your bot):
  /add <seller>     start watching a Discogs seller
  /remove <seller>  stop watching a seller
  /list             show watched sellers
  /status           show scan progress
  /help             show these commands
"""

import html
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

# ---------------------------------------------------------------- settings
DISCOGS_TOKEN = os.environ["DISCOGS_TOKEN"]
TG_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TG_CHAT = os.environ.get("TELEGRAM_CHAT_ID", "")
SEED_SELLERS = [s.strip() for s in os.environ.get("SELLERS", "").split(",") if s.strip()]

# A record is flagged when ALL of these hold:
MIN_MARKUP = float(os.environ.get("MIN_MARKUP", "1.5"))        # suggested price >= 1.5x (price + postage)
MIN_PROFIT = float(os.environ.get("MIN_PROFIT", "6"))          # at least £6 between cost and suggested price
MIN_CONDITION = os.environ.get("MIN_CONDITION", "VG+")         # media grade or better
MIN_SELLER_RATING = float(os.environ.get("MIN_SELLER_RATING", "98"))  # seller feedback %
MIN_SELLER_TOTAL = int(os.environ.get("MIN_SELLER_TOTAL", "10"))      # seller feedback count
DEFAULT_POSTAGE = float(os.environ.get("DEFAULT_POSTAGE", "5"))       # used when a listing has none

RUN_MINUTES = float(os.environ.get("RUN_MINUTES", "45"))       # stop before the next hourly run
SUGGESTION_TTL_DAYS = 14
STATE_FILE = os.environ.get("STATE_FILE", "state.json")
DRY_RUN = os.environ.get("DRY_RUN") == "1"
VERBOSE = os.environ.get("VERBOSE") == "1"  # never set this in GitHub: logs are public

GRADES = ["Mint (M)", "Near Mint (NM or M-)", "Very Good Plus (VG+)", "Very Good (VG)",
          "Good Plus (G+)", "Good (G)", "Fair (F)", "Poor (P)"]
SHORT = {"Mint (M)": "M", "Near Mint (NM or M-)": "NM", "Very Good Plus (VG+)": "VG+",
         "Very Good (VG)": "VG", "Good Plus (G+)": "G+", "Good (G)": "G", "Fair (F)": "F",
         "Poor (P)": "P"}
OK_GRADES = set(GRADES[: [SHORT[g] for g in GRADES].index(MIN_CONDITION) + 1])

# Rough rates used only to pre-filter; every candidate is re-priced in GBP by Discogs.
ROUGH_GBP = {"GBP": 1, "EUR": 0.86, "USD": 0.79, "CAD": 0.57, "AUD": 0.52, "JPY": 0.0053,
             "CHF": 0.9, "SEK": 0.074, "NZD": 0.47, "MXN": 0.04, "BRL": 0.14, "ZAR": 0.043}

START = time.time()


def log(msg):
    print(msg, flush=True)


def out_of_time():
    return time.time() - START > RUN_MINUTES * 60


# ---------------------------------------------------------------- discogs
_last_call = [0.0]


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
        req = urllib.request.Request(url, headers={
            "Authorization": f"Discogs token={DISCOGS_TOKEN}",
            "User-Agent": "FirstPressRecordFinder/1.0",
        })
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                remaining = int(r.headers.get("X-Discogs-Ratelimit-Remaining", "60"))
                if remaining < 3:
                    time.sleep(10)
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 429:
                time.sleep(30)
                continue
            if e.code == 404:
                return None
            if e.code >= 500:
                time.sleep(5 * (attempt + 1))
                continue
            raise
        except (urllib.error.URLError, TimeoutError):
            time.sleep(5 * (attempt + 1))
    return None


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
    if DRY_RUN or not TG_CHAT:
        if VERBOSE:
            log("[telegram] " + text)
        return
    telegram("sendMessage", chat_id=TG_CHAT, text=text, disable_web_page_preview="true")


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
        cmd, arg = cmd.lower().split("@")[0], arg.strip().strip("@")
        sellers = state["sellers"]
        if cmd == "/add" and arg:
            for name in [a.strip() for a in arg.replace(",", " ").split() if a.strip()]:
                user = discogs(f"/users/{urllib.parse.quote(name)}")
                if not user:
                    say(f"Couldn't find a Discogs user called {name}.")
                elif user["username"] in sellers:
                    say(f"Already watching {user['username']}.")
                else:
                    sellers[user["username"]] = {"seen": [], "swept": False, "page": 1}
                    say(f"Now watching {user['username']} "
                        f"({user.get('num_for_sale', '?')} for sale). First scan starts within the hour.")
        elif cmd == "/remove" and arg:
            match = next((s for s in sellers if s.lower() == arg.lower()), None)
            if match:
                del sellers[match]
                say(f"Stopped watching {match}.")
            else:
                say(f"I wasn't watching {arg}.")
        elif cmd == "/list":
            say("Watching:\n" + ("\n".join(sorted(sellers)) or "nobody yet - send /add <seller>"))
        elif cmd == "/status":
            lines = [f"{s}: {len(v['seen'])} checked" + ("" if v["swept"] else " (first scan in progress)")
                     for s, v in sorted(sellers.items())]
            say("\n".join(lines) or "No sellers yet.")
        elif cmd in ("/help", "/start"):
            say(__doc__.split("Telegram commands (send them to your bot):")[1].strip())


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


def evaluate(state, listing):
    """Return a find dict if the listing is underpriced, else None."""
    if listing.get("condition") not in OK_GRADES:
        return None
    seller = listing.get("seller", {})
    stats = seller.get("stats") or {}
    try:
        if float(stats.get("rating") or 0) < MIN_SELLER_RATING or int(stats.get("total") or 0) < MIN_SELLER_TOTAL:
            return None
    except ValueError:
        return None

    price = rough_gbp(listing.get("price"))
    if price is None:
        return None
    post = rough_gbp(listing.get("shipping_price")) or DEFAULT_POSTAGE

    sugg = suggestions(state, listing["release"]["id"])
    market = sugg.get(listing["condition"])
    if not market:
        return None
    if market < MIN_MARKUP * (price + post) * 0.9 or market - (price + post) < MIN_PROFIT * 0.9:
        return None  # not close, skip the exact re-price

    # Exact GBP figures straight from Discogs.
    exact = discogs(f"/marketplace/listings/{listing['id']}", {"curr_abbr": "GBP"})
    if not exact or exact.get("status") != "For Sale":
        return None
    price = exact["price"]["value"]
    post = (exact.get("shipping_price") or {}).get("value") or DEFAULT_POSTAGE
    cost = price + post
    if market < MIN_MARKUP * cost or market - cost < MIN_PROFIT:
        return None

    rel = listing["release"]
    return {
        "id": listing["id"],
        "title": rel.get("description") or f"{rel.get('artist')} - {rel.get('title')}",
        "media": SHORT.get(listing["condition"], listing["condition"]),
        "sleeve": SHORT.get(listing.get("sleeve_condition"), listing.get("sleeve_condition") or "?"),
        "price": round(price, 2),
        "post": round(post, 2),
        "market": round(market, 2),
        "markup": round(market / cost, 2),
        "seller": seller.get("username"),
        "rating": stats.get("rating"),
        "ratings": stats.get("total"),
        "ships_from": listing.get("ships_from"),
        "comments": html.unescape(listing.get("comments") or "")[:160],
        "found": time.strftime("%Y-%m-%d %H:%M"),
    }


def alert(find):
    text = (
        f"💿 {find['title']}\n"
        f"{find['media']} / sleeve {find['sleeve']}\n"
        f"£{find['price']:.2f} + £{find['post']:.2f} post → suggested £{find['market']:.2f} "
        f"({find['markup']:.1f}×)\n"
        f"Seller: {find['seller']} ({find['rating']}%, {find['ratings']} ratings, {find['ships_from']})\n"
    )
    if find["comments"]:
        text += f"“{find['comments']}”\n"
    text += f"https://www.discogs.com/sell/item/{find['id']}"
    say(text)


# ---------------------------------------------------------------- scanning
def scan_seller(state, name, info, totals):
    """Check a seller's listings, newest first.

    Before a seller's first full sweep is finished we work through every
    page, resuming where the last run stopped. After that, each run only
    reads new listings until it reaches ones it has already checked.
    """
    seen = set(info["seen"])
    page = info.get("page", 1) if not info["swept"] else 1
    while not out_of_time():
        data = discogs(f"/users/{urllib.parse.quote(name)}/inventory",
                       {"sort": "listed", "sort_order": "desc", "per_page": 100, "page": page})
        if not data or not data.get("listings"):
            info["swept"], info["page"] = True, 1
            break
        new = [l for l in data["listings"] if l["id"] not in seen]
        for listing in new:
            if out_of_time():
                break
            find = evaluate(state, listing)
            seen.add(listing["id"])
            totals["checked"] += 1
            if find and find["id"] not in state["alerted"]:
                state["alerted"].append(find["id"])
                state["finds"].append(find)
                totals["finds"] += 1
                alert(find)
        if out_of_time():
            break
        last_page = data["pagination"]["pages"]
        if info["swept"] and not new:
            break  # caught up with older, already-checked stock
        if page >= last_page:
            info["swept"], info["page"] = True, 1
            break
        page += 1
        if not info["swept"]:
            info["page"] = page
    # keep the seen list bounded to the newest 20k ids
    info["seen"] = sorted(seen)[-20000:]


def load_state():
    try:
        with open(STATE_FILE) as f:
            state = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        state = {}
    state.setdefault("sellers", {})
    state.setdefault("suggestions", {})
    state.setdefault("alerted", [])
    state.setdefault("finds", [])
    state.setdefault("tg_offset", 0)
    for s in SEED_SELLERS:
        state["sellers"].setdefault(s, {"seen": [], "swept": False, "page": 1})
    return state


def save_state(state):
    state["alerted"] = state["alerted"][-5000:]
    state["finds"] = state["finds"][-2000:]
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(state, f)
    os.replace(tmp, STATE_FILE)


def main():
    state = load_state()
    handle_commands(state)
    save_state(state)
    totals = {"checked": 0, "finds": 0}
    try:
        # Sellers still on their first sweep go last so new stock is checked first.
        order = sorted(state["sellers"].items(), key=lambda kv: not kv[1]["swept"])
        for name, info in order:
            if out_of_time():
                break
            scan_seller(state, name, info, totals)
            save_state(state)
            handle_commands(state)  # pick up /add etc. sent mid-run
    finally:
        save_state(state)
    # Counts only: the run log is public.
    log(f"sellers={len(state['sellers'])} checked={totals['checked']} finds={totals['finds']} "
        f"minutes={(time.time() - START) / 60:.1f}")


if __name__ == "__main__":
    sys.exit(main())
