#!/usr/bin/env python3
"""
KEX-FTP Trader: one-click trading for Up or Down markets on Polymarket US.

Run it with:   python kex_trader.py       (Windows)
               python3 kex_trader.py      (Mac or Linux)

It opens a page in your browser. The page and your API key stay on this computer.
Your KEX-FTP signals website can also send trades here, once you allow it in Settings.
The website never gets the key, and can't turn on real money or raise your limits.
It always starts in practice mode. Real orders are only sent after you connect a
key and turn on real money yourself, and only when you click, plus the take
profit orders you set.

Needs Python 3.10 or newer and page.html in the same folder. The first run
installs Polymarket's own Python package into your PolymarketUSTrader folder.
"""
import asyncio
import base64
import importlib
import json
import math
import os
import re
import ssl
import subprocess
import sys
import threading
import time
import uuid
import webbrowser
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA = Path(os.environ.get("UST_DATA", str(Path.home() / "PolymarketUSTrader")))
PORT = int(os.environ.get("UST_PORT", "8770"))
GATEWAY = os.environ.get("UST_GATEWAY", "https://gateway.polymarket.us")
API = os.environ.get("UST_API", "https://api.polymarket.us")
COINBASE = os.environ.get("UST_COINBASE", "https://api.exchange.coinbase.com")
PACKAGE = "polymarket-us==2.4.1"

# Fee rate for orders sent with an API key, which is how this app trades. Markets also list
# 0.11, the rate for trades in Polymarket's own app. The 70% rebate that ends Dec 31, 2026
# is left out, so real fees can be lower than shown.
FEE = 0.0695

ASSETS, WINDOWS = ("BTC",), (5,)          # the only market this app trades: Bitcoin, 5 minutes
ONLY, NAME = "KEX-FTP Trader only trades the Bitcoin 5 minute market", "cpc-btc-updown-5m-"
SITE = os.environ.get("UST_SITE", "https://jacob-dean-design.github.io")     # the only website that may send trades
SITE_PATHS = {"/api/buy", "/api/sell", "/api/tp", "/api/cancel", "/api/pick", "/api/settings", "/api/marks"}
SITE_SETTINGS = {"tp_on", "tp", "tp_unit", "tp_usd"}
# The chart comes from the website, or from the copy next to this file. The browser keeps it sealed off (sandbox),
# and lets it read public prices only.
CHART = next((f for f in (HERE / "chart.html", HERE.parent / "index.html") if f.exists()), None)
CHART_RULES = ("default-src 'none'; style-src 'unsafe-inline' https://fonts.googleapis.com; font-src https://fonts.gstatic.com; "
               "script-src 'unsafe-inline'; connect-src https://gateway.polymarket.us https://api.exchange.coinbase.com "
               "wss://ws-feed.exchange.coinbase.com https://data-api.binance.vision; frame-ancestors 'self'; sandbox allow-scripts")
PAGE_RULES = ("default-src 'none'; style-src 'unsafe-inline'; font-src data:; script-src 'unsafe-inline'; connect-src 'self'; "
              "frame-src 'self' %s; frame-ancestors 'none'" % SITE)
FRESH = 1.6             # seconds an account answer may be used for a sell without asking again
LISTENING = 4.5         # the same, while Polymarket US is telling us about every change
DEFAULTS = {
    "sizes": [5, 20, 50],     # the three buttons, dollars
    "one_click": True,        # Up and Down send at once; off = pick a side, then press the trade button
    "tp_on": True,            # place a take profit after each buy
    "tp_unit": "cents",       # or "dollars": profit after fees on the whole position
    "tp": 10,                 # cents above your entry price
    "tp_usd": 5.0,            # dollars to make
    "slip": 2,                # most cents a buy may go above the price you clicked
    "sell_slip": 20,          # most cents a sell may go below the price you clicked. Wider, because a sell is the way out
    "max_order": 100,         # largest single buy, dollars
    "site": False,            # let the KEX-FTP signals website send trades
    "site_day": 200,          # most the website may spend on buys in one day, dollars
}


class Refused(Exception):
    """The order was not placed. The text is shown to the user."""


class OutOfReach(Refused):
    """No price up to 99 cents makes that profit."""


class TooMany(Refused):
    """Polymarket US turned a request away because of its limit, so it did nothing with it."""


class Unknown(Exception):
    """An order was sent but no clear answer came back. It must never be sent again by itself."""


# ------------------------------------------------------------------ setup

def load_packages():
    """Import Polymarket's package, installing it on the first run."""
    if sys.version_info < (3, 10):
        stop("KEX-FTP Trader needs Python 3.10 or newer. Get it from https://www.python.org/downloads/")
    extras = DATA / "extras" / ("py%d%d" % sys.version_info[:2])

    def ready():
        importlib.invalidate_caches()
        try:
            import certifi, httpx, polymarket_us, websockets  # noqa: F401,E401
            return True
        except ImportError:
            return False

    if ready():
        return
    if extras.exists():
        sys.path.insert(0, str(extras))
        if ready():
            return
        sys.path.remove(str(extras))
    print("First run: installing Polymarket's Python package. This takes about a minute.")
    extras.mkdir(parents=True, exist_ok=True)
    code = subprocess.call([sys.executable, "-m", "pip", "install", "--upgrade", "--quiet",
                            "--target", str(extras), PACKAGE])
    sys.path.insert(0, str(extras))
    if code or not ready():
        stop("The package didn't install. Check your internet and run this again. "
             "If it keeps failing, send me the text above.")


def stop(message):
    print("\nPROBLEM: " + message)
    if sys.stdin and sys.stdin.isatty():
        input("\nPress Enter to close.")
    sys.exit(1)


def read_json(path, default):
    try:
        return json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return default


def write_json(path, value, private=False):
    """Write to a temporary file first, so a crash can't leave half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    if private:
        tmp.unlink(missing_ok=True)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(value))
    else:
        tmp.write_text(json.dumps(value), "utf-8")
    os.replace(tmp, path)


# ------------------------------------------------------------------ prices and sizes
# Prices are whole cents. Sizes are whole hundredths of a contract ("lots").

def cents(amount):
    v = amount.get("value") if isinstance(amount, dict) else amount
    return None if v in (None, "") else round(float(v) * 100, 4)


def lots(qty):
    return int(math.floor(float(qty or 0) * 100 + 1e-6))


def fee_dollars(price, size, rate):
    """Fee for an order that fills at once: rate x contracts x price x (1 - price)."""
    p = price / 100
    return rate * size / 100 * p * (1 - p)


def lots_for(dollars, price, rate):
    """Most contracts whose cost and fee stay within the total, even at the worst allowed price."""
    p = price / 100
    size = int(dollars / (p + rate * p * (1 - p)) * 100 + 1e-9)
    while size > 0 and size / 100 * p + math.ceil(fee_dollars(price, size, rate) * 100 - 1e-9) / 100 > dollars + 1e-9:
        size -= 1
    return size


def price_for_profit(usd, size, entry, fee, rate, bid=None):
    """Lowest whole-cent price that keeps this many dollars after fees when the whole position sells, or None.
    A sell that waits pays no fee. One at or under the best buyer's price would fill at once and pay it."""
    for price in range(1, 100):
        sell_fee = round(fee_dollars(price, size, rate), 2) if bid is not None and price <= bid else 0
        if size * (price - entry) / 1e4 - fee - sell_fee >= usd - 1e-9:
            return price
    return None


def other(side):
    return "DOWN" if side == "UP" else "UP"


def view(book, side):
    """(asks, bids) for one side, best first. A Down price is 100 minus the Up price."""
    if side == "UP":
        return book["offers"], book["bids"]
    return ([(100 - p, q) for p, q in book["bids"]], [(100 - p, q) for p, q in book["offers"]])


def parse_book(d):
    def rows(key, best):
        out = []
        for x in d.get(key) or []:
            p, q = cents(x["px"]), lots(x["qty"])
            if q > 0:
                out.append((int(round(p)), q))
        return sorted(out, reverse=best)
    at = None
    if d.get("transactTime"):
        at = parse_time(d["transactTime"])
    return {"bids": rows("bids", True), "offers": rows("offers", False), "time": at,
            "open": d.get("state") == "MARKET_STATE_OPEN"}


def parse_time(text):
    text = re.sub(r"(\.\d{6})\d+", r"\1", text).replace("Z", "+00:00")
    return datetime.fromisoformat(text).timestamp()


# ------------------------------------------------------------------ public prices

class Pace:
    """Polymarket US allows 25 requests a second from one internet connection. Open charts and your other programs
    count too, so this app stays well under that. Buys, sells and cancels always go first: routine checks are few,
    stop during a click, and rest for a while after the limit was reached."""
    ROUTINE = 6             # routine checks wait while there were this many requests in the last second
    CLICK = 18              # and so do the checks after a click's order has left

    def __init__(self):
        self.sent = deque(maxlen=100)
        self.hit = self.rest_until = -99.0      # clock times: last time the limit was reached, and when routine checks go on
        self.rest = 1
        self.hurry = False                      # a click's order hasn't left yet, so nothing before it waits
        self.told = threading.Event()           # set when Polymarket US says the account changed
        self.hooks = {"request": [lambda r: self.sent.append(time.monotonic())], "response": [self.answered]}

    def answered(self, response):
        if response.status_code == 429:
            now = time.monotonic()
            if now > self.rest_until:           # 2, 4, 8, then 15 seconds if it keeps happening
                self.rest = min(15, self.rest * 2) if now - self.hit < 30 else 2
                self.rest_until = now + self.rest
            self.hit = now

    def recent(self):
        now = time.monotonic()
        return sum(t > now - 1 for t in list(self.sent))

    def quiet(self):
        """Is there room for a routine check?"""
        return time.monotonic() > self.rest_until and self.recent() < self.ROUTINE

    def wait(self, order):
        """Before a request that belongs to a click. Polymarket US asks for a one second stop after its limit was
        reached. An order, a cancel and what has to be known before them wait for nothing else."""
        end, free = time.monotonic() + 1.5, order or self.hurry
        while time.monotonic() < end and (time.monotonic() - self.hit < 1.02 or not free and self.recent() >= self.CLICK):
            time.sleep(0.02)

    def looks(self, seconds):
        """When to look again for something that should change soon: when Polymarket US says so,
        and otherwise less and less often."""
        end, gap = time.monotonic() + seconds, 0.08
        while True:
            self.told.clear()
            yield
            left = end - time.monotonic()
            if left <= 0:
                return
            time.sleep(min(left, gap / 2))
            self.told.wait(min(left, gap / 2))
            gap = min(0.5, gap * 1.5)


class Public:
    """Market names, start prices, results and Coinbase prices. No login."""

    def __init__(self, pace=None):
        import httpx
        self.http = httpx.Client(timeout=6, headers={"User-Agent": "us-trader/1.0", "Accept": "application/json"})
        self.pace = pace
        self.offset = 0.0

    def now(self):
        return time.time() + self.offset

    def get(self, url, **params):
        ours = self.pace and url.startswith(GATEWAY)
        if ours:
            self.pace.sent.append(time.monotonic())
        r = self.http.get(url, params=params or None)
        if ours:
            self.pace.answered(r)
        if url.startswith(GATEWAY) and r.headers.get("date"):
            try:
                from email.utils import parsedate_to_datetime
                off = parsedate_to_datetime(r.headers["date"]).timestamp() - time.time()
                self.offset = off if abs(off) > 2 else 0.0
            except (TypeError, ValueError):
                pass
        r.raise_for_status()
        return r.json()

    def market(self, asset, minutes, start):
        stamp = datetime.fromtimestamp(start, timezone.utc).strftime("%Y-%m-%d-%H%Mz")
        name = "%s-updown-%dm-%s" % (asset.lower(), minutes, stamp)
        m = self.get(GATEWAY + "/v1/events/slug/" + name)["event"]["markets"][0]
        beat = ((m.get("assetPriceTerms") or {}).get("priceToBeat") or {}).get("value")
        return {"slug": m["slug"], "asset": asset, "minutes": minutes, "start": start,
                "end": start + minutes * 60, "beat": float(beat) if beat else None,
                "rate": FEE,
                "min": max(1, lots(m.get("minimumTradeQty") or 0.01))}

    def book(self, slug):
        return parse_book(self.get(GATEWAY + "/v1/markets/%s/book" % slug)["marketData"])

    def quote(self, slug, start, end):
        """Best prices without a key, from the running minute of the price history. It refreshes every few
        seconds and doesn't say how many contracts are for sale, so it is only used for practice."""
        now = self.now()
        d = self.get(GATEWAY + "/v1/price-history", **{
            "symbol": slug, "timestamp.startTimestamp": int(start),
            "timestamp.endTimestamp": max(int(now), int(start) + 5), "fidelity": 1})
        rows = [x for x in d.get("history") or [] if x.get("longPrice") is not None and x.get("shortPrice") is not None]
        if not rows or now - float(rows[-1]["timestamp"]) > 75:
            raise ValueError("no fresh price")
        ask, bid = round(float(rows[-1]["longPrice"]) * 100), 100 - round(float(rows[-1]["shortPrice"]) * 100)
        if bid >= ask:
            raise ValueError("prices cross")
        return {"bids": [(bid, 100000)] if bid > 0 else [], "offers": [(ask, 100000)] if ask < 100 else [],
                "time": now, "open": now < end}

    def finished(self, asset, minutes, starts):
        """Which side won each of these markets, all in one request: {start: "UP" or "DOWN"}. Undecided ones are left out."""
        a = asset.lower()
        names = {"cpc%s-%s-updown-%dm-%s" % ("" if a == "btc" else a, a, minutes, datetime.fromtimestamp(
            t, timezone.utc).strftime("%Y-%m-%d-%H%Mz")): t for t in starts}
        out = {}
        for m in self.get(GATEWAY + "/v1/markets", slug=list(names), limit=len(names)).get("markets") or []:
            try:
                up, down = (float(x) for x in json.loads(m["outcomePrices"]))
            except (KeyError, TypeError, ValueError):
                continue
            if m.get("closed") and m.get("slug") in names and {up, down} == {0.0, 1.0}:
                out[names[m["slug"]]] = "UP" if up else "DOWN"
        return out

    def result(self, slug):
        """100 if Up won, 0 if Down won, None if not known yet."""
        import httpx
        try:
            v = self.get(GATEWAY + "/v1/markets/%s/settlement" % slug).get("settlement")
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 404:
                return None
            raise
        return None if v is None else round(float(v) * 100)

    def past_prices(self, m, end):
        d = self.get(GATEWAY + "/v1/price-history", **{
            "symbol": m["slug"], "timestamp.startTimestamp": int(m["start"]),
            "timestamp.endTimestamp": int(end), "fidelity": 1})
        return [(float(x["timestamp"]), (x["longPrice"] + 1 - x["shortPrice"]) * 50) for x in d.get("history") or []
                if x.get("longPrice") is not None and x.get("shortPrice") is not None]

    def coin_trades(self, asset, limit):
        raw = self.get(COINBASE + "/products/%s-USD/trades" % asset, limit=limit)
        return sorted((int(x["trade_id"]), parse_time(x["time"]), float(x["price"]), float(x["size"])) for x in raw)

    def coin_candles(self, asset, size):
        raw = self.get(COINBASE + "/products/%s-USD/candles" % asset, granularity=size)
        return sorted([int(t), float(o), float(h), float(l), float(c)] for t, l, h, o, c, v in raw)


def bars(points, size):
    """[(time, price)] in time order to [time, open, high, low, close] candles."""
    out = []
    for t, p in points:
        k = int(t // size * size)
        if out and out[-1][0] == k:
            b = out[-1]
            b[2], b[3], b[4] = max(b[2], p), min(b[3], p), p
        else:
            o = out[-1][4] if out else p
            out.append([k, o, max(o, p), min(o, p), p])
    return out


# ------------------------------------------------------------------ live prices with a key

class Stream:
    """Polymarket US live order books. The public web address can be about 30 seconds old,
    so real orders are only allowed while this stream is up."""
    path = "/v1/ws/markets"

    def __init__(self, key_id, secret, on_book):
        self.key_id, self.secret, self.on_book = key_id, secret, on_book
        self.wanted = set()
        self.got = {}            # slug -> clock time of its last book on this connection
        self.up = False
        self.error = None
        self.closed = False
        threading.Thread(target=lambda: asyncio.run(self.run()), daemon=True).start()

    def live(self, slug):
        return self.up and slug in self.got

    def close(self):
        self.closed = True

    async def run(self):
        import certifi
        from polymarket_us.auth import create_auth_headers
        from websockets.asyncio.client import connect
        path, wait = self.path, 1
        url = API.replace("https://", "wss://").replace("http://", "ws://") + path
        tls = ssl.create_default_context(cafile=certifi.where()) if url.startswith("wss") else None
        while not self.closed:
            try:
                headers = create_auth_headers(self.key_id, self.secret, "GET", path)
                # The connection is checked every 5 seconds, so a dead one is noticed quickly.
                async with connect(url, additional_headers=headers, ssl=tls, open_timeout=10,
                                   ping_interval=5, ping_timeout=5, max_size=4_000_000) as ws:
                    self.up, self.error, wait = True, None, 1
                    await self.serve(ws)
            except Exception as e:
                code = getattr(getattr(e, "response", None), "status_code", None)
                self.error = ("Polymarket US refused the live price connection (%s)." % code if code
                              else "Live prices dropped. Reconnecting.")
            self.up = False
            self.got = {}
            if not self.closed:
                await asyncio.sleep(wait)
                wait = min(15, wait * 2)

    async def serve(self, ws):
        have, asked = set(), {}
        while not self.closed:
            # Ask again if a market that is open has sent nothing, in case it was asked for too early.
            for slug in [s for s in have if s not in self.got and time.monotonic() - asked[s] > 5]:
                await ws.send(json.dumps({"unsubscribe": {"requestId": "book-" + slug}}))
                have.discard(slug)
            for slug in self.wanted - have:
                asked[slug] = time.monotonic()
                await ws.send(json.dumps({"subscribe": {
                    "requestId": "book-" + slug, "subscriptionType": "SUBSCRIPTION_TYPE_MARKET_DATA",
                    "marketSlugs": [slug]}}))
            for slug in have - self.wanted:
                await ws.send(json.dumps({"unsubscribe": {"requestId": "book-" + slug}}))
                self.got.pop(slug, None)
            have = set(self.wanted)
            try:
                text = await asyncio.wait_for(ws.recv(), 0.25)
            except asyncio.TimeoutError:
                continue
            msg = json.loads(text)
            if msg.get("error"):
                self.error = "Live prices: " + str(msg["error"])[:200]
            d = msg.get("marketData")
            if not d or d.get("marketSlug") not in self.wanted:
                continue
            book = parse_book(d)
            if book["bids"] and book["offers"] and book["bids"][0][0] >= book["offers"][0][0]:
                self.got.pop(d["marketSlug"], None)     # can't be right: don't trade on it
                continue
            self.got[d["marketSlug"]] = time.monotonic()
            self.on_book(d["marketSlug"], book)


class AccountStream(Stream):
    """Tells us the moment an order, position or balance changes. The account is then read again the normal
    way, so nothing here depends on what the message says."""
    path = "/v1/ws/private"
    heard = False           # it has told us something on this connection, so it works

    def sure(self):
        return self.up and self.heard

    async def serve(self, ws):
        self.heard = False
        self.on_book(None, True)            # something may have changed while it was away
        for kind in ("ORDER", "POSITION", "ACCOUNT_BALANCE"):
            await ws.send(json.dumps({"subscribe": {
                "requestId": "account-" + kind.lower(), "subscriptionType": "SUBSCRIPTION_TYPE_" + kind}}))
        while not self.closed:
            try:
                msg = json.loads(await asyncio.wait_for(ws.recv(), 1))
            except asyncio.TimeoutError:
                continue
            if "heartbeat" not in msg and not msg.get("error"):
                self.heard = True
                # A new balance alone doesn't change what can be sold.
                self.on_book(None, not any(k.startswith("accountBalances") for k in msg))


# ------------------------------------------------------------------ the two accounts
# Both give and take the same simple orders:
#   id, slug, side (UP/DOWN), action (BUY/SELL), price (cents for that side), size and filled (lots),
#   avg (cents for that side), state (open/done/rejected), why

class Real:
    """Your Polymarket US account."""
    name = "real"

    def __init__(self, key_id, secret, pace=None):
        import httpx
        from polymarket_us import PolymarketUS
        self.pace = pace or Pace()
        # The package's own repeats are off: they don't know the limit was reached, or that a click is waiting.
        self.api, self.fast = (PolymarketUS(key_id=key_id, secret_key=secret, gateway_base_url=GATEWAY,
                                            api_base_url=API, timeout=10.0, max_retries=0) for _ in range(2))
        # Opening a new secure connection takes several trips. Orders and cancels get their own, kept open,
        # so a click never waits for one or for an account read. The package's own setting closes it after 5 seconds.
        for client in (self.api, self.fast):
            client._http.close()
            client._http = httpx.Client(timeout=10.0, limits=httpx.Limits(keepalive_expiry=120), event_hooks=self.pace.hooks)
        self.pool = ThreadPoolExecutor(6, "account")
        self.used = 0.0                 # clock time the order connection was last used
        self.speed = {"link": None, "order": None}      # milliseconds: one trip, and the last order

    def warm(self):
        """Keep the order connection open, and time one trip. This only reads the balance."""
        if time.monotonic() - self.used < 15 or not self.pace.quiet():
            return
        self.used, start = time.monotonic(), time.perf_counter()
        try:
            self.fast.account.balances()
            self.speed["link"] = round((time.perf_counter() - start) * 1000)
        except Exception:
            self.speed["link"] = None   # the account reads report real problems

    @staticmethod
    def plain(e):
        import polymarket_us as pm
        if isinstance(e, pm.AuthenticationError):
            return "Polymarket US didn't accept the key. Check that both parts were copied fully."
        if isinstance(e, pm.RateLimitError):
            return "Polymarket US is limiting requests from your internet connection. Try again in a few seconds."
        return "Polymarket US said: " + str(getattr(e, "message", e))[:300]

    def ask(self, call, *args, routine=False, cancel=False):
        """Reads and cancels. Both are safe to repeat, so a click tries again when the limit was reached. Orders never come here."""
        import polymarket_us as pm
        lost = False
        for rest in (1, 2, 3, None):
            if not routine:
                self.pace.wait(cancel)
            try:
                return call(*args)
            except pm.RateLimitError as e:
                if routine or not rest:
                    raise TooMany(self.plain(e))
                time.sleep(rest - 1)                  # the wait above adds the first second
            except pm.APIStatusError as e:
                if lost or e.status_code < 500:
                    raise Refused(self.plain(e))
                lost = True
            except pm.APIError:
                if lost:
                    raise Refused("Can't reach Polymarket US right now.")
                lost = True
        raise Refused("Can't reach Polymarket US right now.")

    def submit(self, slug, side, action, price, size, now, auto=False):
        import polymarket_us as pm
        yes = price if side == "UP" else 100 - price     # the API always wants the Up price
        body = {"marketSlug": slug, "type": "ORDER_TYPE_LIMIT",
                "intent": "ORDER_INTENT_%s_%s" % (action, "LONG" if side == "UP" else "SHORT"),
                "price": {"value": "%.2f" % (yes / 100), "currency": "USD"}, "quantity": size / 100,
                "tif": "TIME_IN_FORCE_IMMEDIATE_OR_CANCEL" if now else "TIME_IN_FORCE_GOOD_TILL_CANCEL",
                "manualOrderIndicator": "MANUAL_ORDER_INDICATOR_" + ("AUTOMATIC" if auto else "MANUAL")}
        if now:
            body.update(synchronousExecution=True, maxBlockTime="5")
        self.pace.wait(True)
        self.used, start = time.monotonic(), time.perf_counter()
        try:
            self.pace.hurry = False
            answer = self.fast.orders.create(body)    # the package never repeats this by itself
            if now:
                self.speed["order"] = round((time.perf_counter() - start) * 1000)
        except pm.InternalServerError:
            raise Unknown()
        except pm.RateLimitError:                     # turned away before it got in. Still never sent again by itself
            raise TooMany("Polymarket US is limiting requests from your internet connection and turned this order away, "
                          "so nothing was %s. Click again to send a new one." % ("bought" if action == "BUY" else "sold"))
        except pm.APIStatusError as e:
            if e.status_code in (408, 409):
                raise Unknown()
            raise Refused(self.plain(e))
        except (pm.APIError, ValueError):             # no answer, or one that can't be read
            raise Unknown()
        oid = answer.get("id") if isinstance(answer, dict) else None
        if not oid:
            raise Unknown()
        base = {"id": oid, "slug": slug, "side": side, "action": action, "price": price,
                "size": size, "filled": 0, "avg": None, "state": "open", "why": None}
        try:
            o = self.from_executions(base, answer.get("executions") or [])
        except (AttributeError, KeyError, TypeError, ValueError):
            o = base                                  # it was accepted, so ask for it by its number
        if o["state"] == "open":
            for _ in self.pace.looks(4 if now else 0.6):
                try:
                    o = self.order(oid, base)
                    if o["state"] != "open" or not now:
                        break                         # finished, or accepted and waiting
                except TooMany:
                    break                             # it is in, so the next routine check follows it
                except Refused:
                    pass                              # not listed yet
        return o

    def from_executions(self, base, runs):
        o, size, value = dict(base), 0, 0.0
        for x in runs:
            kind = x.get("type")
            if kind in ("EXECUTION_TYPE_PARTIAL_FILL", "EXECUTION_TYPE_FILL"):
                got = lots(x.get("lastShares"))
                size += got
                value += got * self.own(base, cents(x.get("lastPx")))
            if kind == "EXECUTION_TYPE_FILL" or kind in ("EXECUTION_TYPE_CANCELED", "EXECUTION_TYPE_EXPIRED"):
                o["state"] = "done"
            if kind == "EXECUTION_TYPE_REJECTED":
                o["state"] = "rejected"
                o["why"] = str(x.get("orderRejectReason") or x.get("text") or "no reason given")
        o["filled"], o["avg"] = size, value / size if size else None
        return o

    @staticmethod
    def own(o, yes):
        """An Up price as a price for the order's side. The API documents prices as Up prices.
        If that would break the order's own limit, the number was already for this side."""
        if yes is None:
            return o["price"]
        if o["side"] == "UP":
            return yes
        flip = 100 - yes
        ok = (lambda p: p <= o["price"] + 0.01) if o["action"] == "BUY" else (lambda p: p >= o["price"] - 0.01)
        return flip if ok(flip) or not ok(yes) else yes

    def read_order(self, x, base=None):
        intent = x.get("intent") or ""
        side = base["side"] if base else "DOWN" if intent.endswith("SHORT") else "UP"
        action = base["action"] if base else "SELL" if "SELL" in intent else "BUY"
        yes = cents(x.get("price"))
        price = base["price"] if base else None if yes is None else yes if side == "UP" else 100 - yes
        o = {"id": x.get("id") or base["id"], "slug": x.get("marketSlug") or base["slug"], "side": side,
             "action": action, "price": price, "size": lots(x.get("quantity")) or (base or {}).get("size", 0),
             "filled": lots(x.get("cumQuantity")), "avg": None, "why": None}
        said = cents(x.get("commissionNotionalTotalCollected"))
        o["fee"] = None if said is None else said / 100
        if o["filled"]:
            o["avg"] = self.own(o, cents(x.get("avgPx")))
        state = x.get("state") or ""
        o["state"] = ("rejected" if state.endswith("REJECTED") else
                      "done" if state.endswith(("_FILLED", "CANCELED", "EXPIRED")) and "PARTIALLY" not in state
                      else "open")
        return o

    def order(self, oid, base=None, api=None, routine=False):
        return self.read_order(self.ask((api or self.api).orders.retrieve, oid, routine=routine)["order"], base)

    def cancel(self, o):
        """Cancel, then wait until the exchange says the order is finished."""
        try:
            self.used = time.monotonic()
            self.ask(self.fast.orders.cancel, o["id"], {"marketSlug": o["slug"]}, cancel=True)
        except TooMany:
            raise
        except Refused:
            pass                                      # it may have just filled, so look
        for _ in self.pace.looks(4):
            got = self.order(o["id"], o, self.fast)
            if got["state"] != "open":
                return got
        raise Refused("Polymarket US hasn't confirmed the cancel yet. Try again in a moment.")

    def positions(self, routine=False):
        held, cursor = {}, None
        for _ in range(20):
            d = self.ask(self.api.portfolio.positions, {"limit": 100, **({"cursor": cursor} if cursor else {})},
                         routine=routine)
            for slug, p in (d.get("positions") or {}).items():
                net = float(p.get("netPositionDecimal") or p.get("netPosition") or 0)
                size = lots(abs(net))
                if size and not p.get("expired") and "-updown-" in slug:
                    cost = cents(p.get("cost"))
                    held[slug] = {"side": "UP" if net > 0 else "DOWN", "size": size,
                                  "entry": abs(cost) / size * 100 if cost else None}
            cursor = d.get("nextCursor")
            if d.get("eof", True) or not cursor:
                break
        return held

    def account(self, routine=False, cash=True):
        """Cash, positions and open orders, asked for at the same time."""
        jobs = [self.pool.submit(self.positions, routine), self.pool.submit(self.ask, self.api.orders.list, routine=routine)]
        if cash:
            jobs.append(self.pool.submit(self.ask, self.api.account.balances, routine=routine))
        held, orders, b = jobs[0], jobs[1], jobs[2].result()["balances"] if cash else None
        orders = [self.read_order(x) for x in orders.result().get("orders") or []
                  if "-updown-" in (x.get("marketSlug") or "")]
        return {"cash": float((b[0] if b else {}).get("buyingPower") or 0) if cash else None, "held": held.result(),
                "orders": [o for o in orders if o["state"] == "open"]}


class Practice:
    """Fake money against the prices on screen."""
    name = "practice"

    def __init__(self, saved, book_of, rate_of):
        self.book_of, self.rate_of = book_of, rate_of
        self.lock = threading.RLock()
        self.cash = saved.get("cash", 1000.0)
        self.held = saved.get("held", {})
        self.orders = saved.get("orders", {})

    def dump(self):
        with self.lock:
            keep = {k: o for k, o in self.orders.items() if o["state"] == "open"}
            return {"cash": self.cash, "held": dict(self.held), "orders": keep}

    def reserved(self):
        return sum((o["size"] - o["filled"]) * o["price"] / 1e4 for o in self.orders.values()
                   if o["state"] == "open" and o["action"] == "BUY")

    def fill(self, o, price, size, rate):
        sign = -1 if o["action"] == "BUY" else 1
        fee = round(fee_dollars(price, size, rate), 2)
        self.cash += sign * size * price / 1e4 - fee
        o["fee"] = o.get("fee", 0) + fee
        h = self.held.get(o["slug"], {"side": o["side"], "size": 0, "entry": 0})
        if sign < 0:
            h["entry"] = (h["entry"] * h["size"] + price * size) / (h["size"] + size)
            h["size"] += size
            self.held[o["slug"]] = h
        else:
            h["size"] -= size
            if h["size"] <= 0:
                self.held.pop(o["slug"], None)
        o["avg"] = ((o["avg"] or 0) * o["filled"] + price * size) / (o["filled"] + size)
        o["filled"] += size
        if o["filled"] >= o["size"]:
            o["state"] = "done"

    def match(self, o, resting):
        book = self.book_of(o["slug"])
        if not book or not book["open"]:
            return
        asks, bids = view(book, o["side"])
        buy = o["action"] == "BUY"
        for price, size in asks if buy else bids:
            if o["state"] != "open" or (price > o["price"] if buy else price < o["price"]):
                break
            size = min(size, o["size"] - o["filled"])
            if not buy:
                size = min(size, self.held.get(o["slug"], {}).get("size", 0))
            if size > 0:
                self.fill(o, o["price"] if resting else price, size, 0 if resting else self.rate_of(o["slug"]))

    def submit(self, slug, side, action, price, size, now, auto=False):
        with self.lock:
            h = self.held.get(slug)
            if action == "BUY" and size * price / 1e4 > self.cash - self.reserved() + 1e-9:
                raise Refused("Not enough practice cash.")
            if action == "SELL" and (not h or h["side"] != side or h["size"] < size):
                raise Refused("You don't hold that many.")
            o = {"id": uuid.uuid4().hex, "slug": slug, "side": side, "action": action, "price": price,
                 "size": size, "filled": 0, "avg": None, "state": "open", "why": None}
            self.match(o, False)
            if now and o["state"] == "open":
                o["state"] = "done"
            self.orders[o["id"]] = o
            return dict(o)

    def order(self, oid, base=None):
        with self.lock:
            if oid not in self.orders:
                raise Refused("That order is gone.")
            return dict(self.orders[oid])

    def cancel(self, o):
        with self.lock:
            got = self.orders.get(o["id"])
            if not got:
                raise Refused("That order is gone.")
            if got["state"] == "open":
                got["state"] = "done"
            return dict(got)

    def account(self, routine=False, cash=True):
        with self.lock:
            for o in self.orders.values():
                if o["state"] == "open":
                    self.match(o, True)
            return {"cash": self.cash - self.reserved(), "held": {k: dict(v) for k, v in self.held.items()},
                    "orders": [dict(o) for o in self.orders.values() if o["state"] == "open"]}

    def settle(self, slug, up):
        """Pay out a finished market. Returns (side, lots, cents paid) or None."""
        with self.lock:
            for o in self.orders.values():
                if o["slug"] == slug and o["state"] == "open":
                    o["state"] = "done"
            h = self.held.pop(slug, None)
            if not h:
                return None
            pays = up if h["side"] == "UP" else 100 - up
            self.cash += h["size"] * pays / 1e4
            return h["side"], h["size"], pays, h["entry"]


# ------------------------------------------------------------------ the trader

class Trader:
    def __init__(self, public=None, threads=True):
        self.pace = Pace()
        self.public = public or Public(self.pace)
        self.settings = {**DEFAULTS, **read_json(DATA / "settings.json", {})}
        self.marks = {"t": 0, **read_json(DATA / "marks.json", {})}
        self.asset, self.minutes = "BTC", 5
        self.market, self.next = None, None
        self.rates = {}
        self.books = {}                  # slug -> book
        self.book_at = {}                # slug -> clock time it arrived
        self.points = {}                 # slug -> deque of (time, Up mid price)
        self.seeded = set()
        self.coin = {a: deque(maxlen=60000) for a in ASSETS}
        self.coin_id = dict.fromkeys(ASSETS, 0)
        self.candle_cache = {}
        self.stream = None
        self.key_name = None
        saved = read_json(DATA / "practice.json", {})
        self.practice = Practice(saved, self.books.get, lambda s: self.rates.get(s, FEE))
        self.real = None
        self.mode = "practice"
        self.acct = {}                   # mode -> last account answer
        self.acct_at = {}                # mode -> (clock time it was asked for, orders sent before it)
        self.account_stream = None
        self.recheck = threading.Event() # set when Polymarket US says the account changed
        self.told_at = self.moved_at = 0.0   # clock times of its last message, and of the last about an order or position
        self.looked_at = 0.0             # clock time the real account was last asked for
        self.kept = None                 # practice account as last saved
        self.won = {}                    # (asset, minutes, start) -> the side that won
        self.finished = deque(maxlen=500)    # orders we canceled and know the outcome of
        self.changed = threading.Condition()
        self.book_no = self.state_no = 0 # counted up on every change, so pages can be told at once
        self.acct_error = None
        self.tracks = {m: read_json(DATA / ("tracks-%s.json" % m), []) for m in ("practice", "real")}
        self.entries = {m: read_json(DATA / ("entries-%s.json" % m), {}) for m in ("practice", "real")}
        self.log = {m: read_json(DATA / ("history-%s.json" % m), []) for m in ("practice", "real")}
        self.orders_sent = 0             # an account answer from before the latest order is thrown away
        self.unsure_at = 0.0
        self.unsure = False              # an order's outcome is unknown: no buys until the account is re-read
        self.unsure_sell = False         # and it was a sell: no more sells either, or the same contracts could go twice
        self.lock = threading.RLock()    # one order action at a time
        self.busy = threading.Lock()
        self.seen_clicks = deque(maxlen=200)
        self.site_lock = threading.Lock()
        self.site_spent = read_json(DATA / "website.json", {})
        self.error = None
        self.asked = {}
        if threads:
            key = read_json(DATA / "key.json", None)
            if key:
                try:
                    self.connect(key["key_id"], key["secret"], False)
                except (Refused, KeyError) as e:
                    self.acct_error = "Your saved key didn't connect. %s" % e
            for job, wait in ((self.watch_market, 0.5), (self.watch_books, 0.5), (self.watch_coin, 1),
                              (self.watch_account, 0.15), (self.watch_results, 5), (self.watch_link, 2),
                              (self.watch_finished, 2)):
                threading.Thread(target=self.forever, args=(job, wait), daemon=True).start()

    @staticmethod
    def forever(job, wait):
        while True:
            try:
                job()
            except Exception as e:
                if os.environ.get("UST_DEBUG"):
                    import traceback
                    traceback.print_exc()
                else:
                    print("%s: %s" % (job.__name__, type(e).__name__))
                time.sleep(1)
            time.sleep(wait)

    def touch(self, book=False):
        """Wake every open page: a price or something else changed."""
        with self.changed:
            if book:
                self.book_no += 1
            else:
                self.state_no += 1
            self.changed.notify_all()

    def watch_link(self):
        real = self.real
        if real:
            real.warm()

    @property
    def broker(self):
        return self.real if self.mode == "real" else self.practice

    # ---- background jobs

    def watch_market(self):
        now = self.public.now()
        asset, span = self.asset, self.minutes * 60
        start = int(now // span * span)
        m = self.market
        try:
            if not m or (m["asset"], m["minutes"], m["start"]) != (asset, self.minutes, start):
                n = self.next
                if n and (n["asset"], n["minutes"], n["start"]) == (asset, self.minutes, start):
                    m = n
                else:
                    m = self.public.market(asset, self.minutes, start)
            elif m["beat"] is None and time.monotonic() - self.asked.get("beat", 0) > 5:
                self.asked["beat"] = time.monotonic()
                m = self.public.market(asset, self.minutes, start)
            if (asset, span) == (self.asset, self.minutes * 60):
                if m is not self.market:
                    self.market = m
                    self.touch()
                self.rates[m["slug"]] = m["rate"]
                self.want()
            if start + span - now < 60 and (not self.next or self.next["start"] != start + span
                                            or self.next["asset"] != asset or self.next["minutes"] * 60 != span):
                self.next = self.public.market(asset, self.minutes, start + span)
                self.rates[self.next["slug"]] = self.next["rate"]
                self.want()
            self.error = None
        except Exception:
            self.error = "Can't load the current %s market. Trying again." % asset
            raise

    def slugs(self):
        out = {m["slug"] for m in (self.market, self.next) if m}
        for a in self.acct.values():
            out |= {s for s in a["held"] if self.end_of(s) > self.public.now()}
            out |= {o["slug"] for o in a["orders"] if self.end_of(o["slug"]) > self.public.now()}
        return out

    @staticmethod
    def end_of(slug):
        f = re.search(r"-updown-(\d+)m-(\d{4}-\d\d-\d\d-\d{4})z$", slug)
        if not f:
            return 0
        return datetime.strptime(f[2], "%Y-%m-%d-%H%M").replace(tzinfo=timezone.utc).timestamp() + int(f[1]) * 60

    def want(self):
        if self.stream:
            self.stream.wanted = self.slugs()

    def on_book(self, slug, book):
        old = self.books.get(slug)
        if old and old["time"] and book["time"] and book["time"] < old["time"]:
            return
        self.books[slug], self.book_at[slug] = book, time.monotonic()
        if book["bids"] and book["offers"]:
            mid = (book["bids"][0][0] + book["offers"][0][0]) / 2
            self.points.setdefault(slug, deque(maxlen=20000)).append((self.public.now(), mid))
        self.touch(True)

    def live(self, slug):
        return bool(self.stream and self.stream.live(slug))

    def watch_books(self):
        """Without a key, practice prices come from the public price history."""
        self.want()
        for slug in self.slugs():
            opens = self.end_of(slug) - int(re.search(r"-(\d+)m-", slug)[1]) * 60
            if self.live(slug) or self.public.now() < opens + 1 or time.monotonic() - self.asked.get(slug, 0) < 2:
                continue
            self.asked[slug] = time.monotonic()
            try:
                self.on_book(slug, self.public.quote(slug, opens, self.end_of(slug)))
            except Exception:
                pass                         # the page says when prices are missing or old
        for slug in [s for s in self.books if self.end_of(s) < self.public.now() - 1800]:
            for d in (self.books, self.book_at, self.points, self.asked):
                d.pop(slug, None)
        m = self.market
        if m and m["slug"] not in self.seeded:
            self.seeded.add(m["slug"])
            if self.public.now() - m["start"] > 60:
                now = self.public.now()
                first = (self.points.get(m["slug"]) or [(now, 0)])[0][0]
                old = [x for x in self.public.past_prices(m, now) if m["start"] <= x[0] < first]
                self.points[m["slug"]] = deque(old + list(self.points.get(m["slug"], [])), maxlen=20000)

    def watch_coin(self):
        a = self.asset
        rows = self.public.coin_trades(a, 100 if self.coin_id[a] else 1000)
        if self.coin_id[a] and rows and rows[0][0] > self.coin_id[a] + 1:
            rows = self.public.coin_trades(a, 1000)
        for i, t, p, _ in rows:
            if i > self.coin_id[a]:
                self.coin[a].append((t, p))
                self.coin_id[a] = i

    def on_account(self, _, moved):
        """Polymarket US says something on the account changed."""
        self.told_at = time.monotonic()
        if moved:
            self.moved_at = self.told_at
        self.recheck.set()
        self.pace.told.set()

    def listening(self):
        return bool(self.account_stream and self.account_stream.sure())

    def due(self):
        """Seconds until the real account should be read again. Changes come in bunches, so one read covers
        a bunch. In between, Polymarket US tells us about changes, so a check every 3 seconds is enough."""
        gap = 0.4 if self.told_at > self.looked_at else 3 if self.listening() and not self.unsure else 0.95
        return self.looked_at + gap - time.monotonic()

    def watch_account(self):
        self.recheck.wait(max(0.05, min(0.85, self.due())) if self.real else 0.85)
        self.recheck.clear()
        self.protect("practice")
        self.refresh("practice")
        kept = self.practice.dump()
        if kept != self.kept:
            write_json(DATA / "practice.json", kept)
            self.kept = json.loads(json.dumps(kept))
        if not self.real or self.due() > 0 or self.busy.locked() or not self.pace.quiet():
            return                       # a click goes first and reads the account itself
        try:
            self.protect("real")
            self.acct_error = None
        except TooMany as e:             # nothing to do about it, unless it lasts
            if time.monotonic() - self.acct_at.get("real", (-99, 0))[0] > 20:
                self.acct_error = "%s Your balance and positions may be old." % e
        except Refused as e:
            self.acct_error = str(e)

    def refresh(self, mode=None, routine=False, cash=True):
        """Read the account. Right after a click, cash can wait for the next routine check."""
        mode = mode or self.mode
        broker = self.real if mode == "real" else self.practice
        if not broker:
            raise Refused("Connect your account first.")
        before, asked = self.orders_sent, time.monotonic()
        if mode == "real":
            self.looked_at = asked
        old = (self.acct.get(mode) or {}).get("cash")
        a = broker.account(routine, cash or old is None)     # not under the lock, so a click never waits for it
        if a["cash"] is None:
            a["cash"], self.told_at = old, time.monotonic()
        if mode == "real" and a["held"]:
            # Orders and positions are asked for side by side. If a resting sell filled in between, the order is gone
            # but its contracts still show, and could be sold a second time. So read the positions once more.
            known = [*(self.acct.get(mode) or {"orders": []})["orders"], *self.tracks[mode]]
            gone = {o["id"] for o in known if o["action"] == "SELL"} - {o["id"] for o in a["orders"]} - set(self.finished)
            if gone:
                a["held"] = broker.positions(routine)
        with self.lock:
            same = broker is (self.real if mode == "real" else self.practice)
            if same and before == self.orders_sent:
                new = a != self.acct.get(mode)
                self.acct[mode], self.acct_at[mode] = a, (asked, before)
                if new:
                    self.touch()
                if mode == "real" and time.monotonic() - self.unsure_at > 5:
                    self.unsure = False
            return a

    def last_starts(self):
        """The last 8 finished markets of the kind on show, newest first."""
        span = self.minutes * 60
        now = int(self.public.now() // span * span)
        return [now - span * i for i in range(1, 9)]

    def watch_finished(self):
        """Did the last markets finish Up or Down? One request covers all of them, and only while one is missing."""
        kind, starts = (self.asset, self.minutes), self.last_starts()
        missing = [t for t in starts if (*kind, t) not in self.won]
        if not missing:
            return
        since = self.public.now() - missing[0] - kind[1] * 60          # since the newest missing one ended
        pause = 5 if since < 90 else 30
        if since < 3 or time.monotonic() - self.asked.get(kind, -99) < pause or self.busy.locked() or not self.pace.quiet():
            return
        self.asked[kind] = time.monotonic()
        self.won.update({(*kind, t): side for t, side in self.public.finished(*kind, starts).items()})
        for k in list(self.won)[:-400]:
            del self.won[k]
        self.touch()

    def watch_results(self):
        """Practice trades that ran to the end are paid by Polymarket's published result."""
        for slug, h in list(self.practice.held.items()):
            end = self.end_of(slug)
            # Asking too early makes "not found" stick for minutes, so wait and ask slowly.
            if self.public.now() < end + 75 or time.monotonic() - self.asked.get("r" + slug, -99) < 45:
                continue
            self.asked["r" + slug] = time.monotonic()
            up = self.public.result(slug)
            if up is not None:
                with self.lock:
                    got = self.practice.settle(slug, up)
                    if got:
                        side, size, pays, entry = got
                        self.note("practice", "Result", slug, side, size, pays, (pays - entry) * size / 1e4)

    # ---- take profit

    def track(self, mode, o, tp, usd=None, now=False):
        t = {"id": o["id"], "slug": o["slug"], "side": o["side"], "action": o["action"], "price": o["price"],
             "size": o["size"], "tp": tp, "usd": usd, "now": now, "fee": 0.0, "covered": 0, "logged": 0, "value": 0.0, "tries": 0, "end": self.end_of(o["slug"])}
        self.tracks[mode].append(t)
        self.save_tracks(mode)
        return t

    def save_tracks(self, mode):
        write_json(DATA / ("tracks-%s.json" % mode), self.tracks[mode])

    def follow(self, mode, t, o):
        """Take in an order's latest state: write down new fills and cover them with a take profit."""
        broker = self.real if mode == "real" else self.practice
        new = o["filled"] - t["logged"]
        if new > 0:
            value = o["filled"] * (o["avg"] or o["price"])
            price = (value - t["value"]) / new          # price of just the new part
            t["logged"], t["value"] = o["filled"], value
            key = t["slug"] + t["side"]
            mine = self.entries[mode].setdefault(key, [0, 0.0, 0.0])
            if len(mine) < 3:                           # saved by an older version, without fees
                mine.append(self.usual_fee(t["slug"], mine[0], mine[1] / mine[0]) if mine[0] else 0.0)
            if t["action"] == "BUY":
                fee = self.usual_fee(t["slug"], o["filled"], o["avg"] or o["price"])
                if mode == "practice":
                    fee = o.get("fee") or 0.0
                elif o.get("fee") is not None:          # a buy that waited may have paid less, one click never does
                    fee = max(fee, o["fee"]) if t.get("now") else o["fee"]
                mine[0] += new
                mine[1] += new * price
                mine[2] += fee - t.get("fee", 0.0)
                t["fee"] = fee
                self.note(mode, "Buy", t["slug"], t["side"], new, price)
            else:
                entry = mine[1] / mine[0] if mine[0] else None
                self.note(mode, "Take profit" if t.get("is_tp") else "Sell", t["slug"], t["side"], new, price,
                          None if entry is None else (price - entry) * new / 1e4)
                if mine[0]:
                    mine[2] -= mine[2] / mine[0] * min(new, mine[0])
                    mine[1] -= mine[1] / mine[0] * min(new, mine[0])
                    mine[0] = max(0, mine[0] - new)
        need = o["filled"] - t["covered"]
        warn = None
        if t["action"] == "BUY" and (t["tp"] or t.get("usd")) and need > 0:
            self.save_tracks(mode)
            try:
                if t.get("usd"):
                    size, goal = self.dollar_plan(mode, t["slug"], t["side"], t["usd"], need)
                else:
                    size, goal = need, min(99, math.ceil((o["avg"] or o["price"]) + t["tp"] - 1e-6))
                self.orders_sent += 1
                tp = broker.submit(t["slug"], t["side"], "SELL", goal, size, False, auto=True)
                if tp["state"] == "rejected":
                    raise Refused(tp["why"])
                t["covered"], t["goal"] = t["covered"] + need, goal
                mine = self.track(mode, tp, None)
                mine["is_tp"] = True
                self.follow(mode, mine, tp)
            except OutOfReach as e:
                t["covered"] += need
                warn = "%s No new take profit was set." % e
            except Refused as e:
                t["tries"] += 1
                if t["tries"] >= 4:
                    t["covered"] += need
                    warn = "No take profit is set on %s: %s" % (t["side"].title(), e)
            except Unknown:
                t["covered"] += need                    # it may be there, so never send a second one
                self.unsure, self.unsure_at, self.unsure_sell = mode == "real", time.monotonic(), True
                warn = "Polymarket US didn't confirm the take profit. Check your open orders."
        if new > 0:
            self.entries[mode] = {k: v for k, v in self.entries[mode].items()
                                  if self.end_of(re.sub("(UP|DOWN)$", "", k)) > self.public.now() - 7200}
            write_json(DATA / ("entries-%s.json" % mode), self.entries[mode])
        done = o["state"] != "open" and (t["covered"] >= o["filled"] or not (t["tp"] or t.get("usd"))
                                         or t["action"] == "SELL")
        if done and t in self.tracks[mode]:
            self.tracks[mode].remove(t)
        self.save_tracks(mode)
        if warn:
            self.note(mode, warn)
        return warn

    def usual_fee(self, slug, size, price):
        return round(fee_dollars(price, size, self.rates.get(slug, FEE)), 2)

    def paid(self, mode, slug, h):
        """Your entry price and the fees paid for the whole position."""
        mine = self.entries[mode].get(slug + h["side"])
        if mine and mine[0] == h["size"]:
            price = mine[1] / mine[0]
            return price, mine[2] if len(mine) > 2 else self.usual_fee(slug, h["size"], price)
        return h["entry"], None if h["entry"] is None else self.usual_fee(slug, h["size"], h["entry"])

    def goal(self, slug, side, size, entry, fee, usd):
        """The price that makes this many dollars after fees, or OutOfReach."""
        if entry is None:
            raise Refused("Your entry price isn't known, so set this take profit in cents.")
        book = self.books.get(slug)
        bids = view(book, side)[1] if book else []
        price = price_for_profit(usd, size, entry, fee, self.rates.get(slug, FEE), bids[0][0] if bids else None)
        if price is None:
            most = size * (99 - entry) / 1e4 - fee
            raise OutOfReach("%s %s can't make $%.2f after fees, even at 99¢.%s" % (
                amount(size), side.title(), usd, " The most is $%.2f." % most if most > 0.005 else ""))
        return price

    def dollar_plan(self, mode, slug, side, usd, new):
        """How many to sell and at what price, so the whole position makes this many dollars.
        A first buy needs nothing else. After another buy, the waiting take profit is replaced by one for everything."""
        a, mine = self.acct.get(mode) or {"held": {}, "orders": []}, self.entries[mode][slug + side]
        h = a["held"].get(slug)
        waiting = any(o["slug"] == slug and o["side"] == side and o["action"] == "SELL" for o in a["orders"])
        if mine[0] == new and not waiting and (not h or h["size"] <= new):
            return new, self.goal(slug, side, new, mine[1] / mine[0], mine[2], usd)
        for _ in self.pace.looks(1.2):                  # until the account shows the new contracts too
            h = self.refresh(mode)["held"].get(slug)
            if h and h["side"] == side and h["size"] >= mine[0]:
                break
        if not h or h["side"] != side:
            raise Refused("Polymarket US doesn't show the position yet.")
        entry, fee = self.paid(mode, slug, h)
        price = self.goal(slug, side, h["size"], entry, fee, usd)    # before touching the one that is waiting
        size = self.freed(slug, side, mode)
        if size != h["size"]:
            price = self.goal(slug, side, size, entry, fee * size / h["size"], usd)
        return size, price

    def protect(self, mode):
        """Follow orders that are still working. The list of open orders shows them all in one request,
        so only an order that left the list is asked for by itself."""
        broker = self.real if mode == "real" else self.practice
        tracks = list(self.tracks[mode])
        listed = {o["id"]: o for o in self.refresh(mode, True)["orders"]} if mode == "real" else {}
        for t in tracks:
            o = None
            if self.public.now() <= t["end"] + 120:
                try:
                    o = listed.get(t["id"]) or (broker.order(t["id"], t, routine=True) if mode == "real" else broker.order(t["id"], t))
                except TooMany:
                    raise
                except Refused:
                    continue
                if mode == "real" and o["filled"] > t["logged"]:
                    self.told_at = time.monotonic()     # positions may have been read just before this, so look once more
            with self.lock:
                if t not in self.tracks[mode]:
                    continue
                if o:
                    self.follow(mode, t, o)
                else:
                    self.tracks[mode].remove(t)
                    self.save_tracks(mode)

    def note(self, mode, what, slug=None, side=None, size=None, price=None, gain=None):
        self.log[mode].append({"t": time.time(), "what": what, "slug": slug, "side": side,
                               "size": size, "price": price, "gain": gain, "spot": self.spot_of(slug)})
        del self.log[mode][:-500]
        self.touch()
        write_json(DATA / ("history-%s.json" % mode), self.log[mode])

    def spot_of(self, slug):
        """The coin's price right now, or None if we don't have a fresh one."""
        f = re.search(r"([a-z]+)-updown-", slug or "")
        coin = self.coin.get(f[1].upper()) if f else None
        return coin[-1][1] if coin and self.public.now() - coin[-1][0] < 15 else None

    def buys_of(self, mode, slug, side):
        """The buys that made the position held now, from your history."""
        left, out = 0, []
        for x in self.log[mode]:
            if x["slug"] != slug or x["side"] != side or not x["size"]:
                continue
            if x["what"] == "Buy":
                left += x["size"]
                out.append({"t": x["t"], "price": x["price"], "spot": x.get("spot")})
            else:
                left -= x["size"]
                if left <= 0:
                    left, out = 0, []
        return out[-20:]

    # ---- clicks

    def usable(self, slug):
        """The book to trade on, or a refusal."""
        if self.mode == "real" and not self.live(slug):
            raise Refused("Live prices aren't connected, so nothing was sent.")
        book = self.books.get(slug)
        if not book:
            raise Refused("Prices haven't loaded yet, so nothing was sent.")
        if not book["open"] or self.public.now() >= self.end_of(slug):
            raise Refused("This market isn't open for trading.")
        return book

    def click(self, d, act):
        """Runs one order click at a time and ignores the same click arriving twice."""
        cid = str(d.get("click") or "")
        if not cid or cid in self.seen_clicks:
            raise Refused("That click was already handled.")
        if d.get("mode") != self.mode:
            raise Refused("The page was out of date, so nothing was sent.")
        if not self.busy.acquire(blocking=False):
            raise Refused("Your last order is still being sent.")
        try:
            self.seen_clicks.append(cid)
            with self.lock:
                self.pace.hurry = True
                return act(d)
        finally:
            self.pace.hurry = False
            self.busy.release()

    def buy(self, d):
        s, m = self.settings, self.market
        slug, side = d.get("slug"), d.get("side")
        if side not in ("UP", "DOWN"):
            raise Refused("Choose Up or Down.")
        if not str(slug).startswith(NAME):
            raise Refused(ONLY + ", so nothing was sent.")
        if not m or slug != m["slug"]:
            raise Refused("A new market just started, so nothing was sent. Check the price and click again.")
        total = round(float(d.get("total") or 0), 2)
        if not math.isfinite(total) or total <= 0:
            raise Refused("Add an amount first.")
        if total > s["max_order"]:
            raise Refused("That is over your $%g limit for one order. You can change it in Settings." % s["max_order"])
        if self.mode == "real" and self.unsure:
            raise Refused("Waiting to hear what happened to your last order.")
        book = self.usable(slug)
        a = self.acct.get(self.mode)
        if not a:
            raise Refused("Your account hasn't loaded yet.")
        if total > a["cash"] + 1e-9:
            raise Refused("You have $%.2f available." % a["cash"])
        held = a["held"].get(slug)
        if held and held["side"] != side:
            raise Refused("You hold %s in this market. Sell it before buying %s." % (
                held["side"].title(), side.title()))
        asks, _ = view(book, side)
        limit = d.get("kind") == "limit"
        if limit:
            cap = int(d.get("limit") or 0)
            if not 1 <= cap <= 99:
                raise Refused("Set a limit price from 1 to 99 cents.")
        else:
            seen = float(d.get("seen") or 0)
            if not asks:
                raise Refused("Nobody is selling %s right now." % side.title())
            cap = min(99, int(seen + s["slip"]))
            if asks[0][0] > cap:
                raise Refused("The price moved to %d¢, so nothing was bought." % asks[0][0])
        mine = [o["price"] for o in a["orders"] if o["slug"] == slug and o["side"] == side and o["action"] == "SELL"]
        if mine and cap >= min(mine):
            cap = math.ceil(min(mine)) - 1             # never trade with your own take profit
            if not limit and (not asks or asks[0][0] > cap):
                raise Refused("Your own take profit at %d¢ is in the way of this buy." % min(mine))
        size = lots_for(total, cap, m["rate"])
        if size < m["min"]:
            raise Refused("That amount is too small.")
        tp, usd = self.exit_plan(d.get("exit"))
        out = self.send(slug, side, "BUY", cap, size, not limit, tp, usd)
        del out["filled"]                               # only sell() needs it
        return out

    def exit_plan(self, seen):
        """(cents above entry, dollars to make): what the page showed at the click, or else the settings."""
        s = self.settings
        if seen is None:
            seen = {"on": s["tp_on"], "unit": s["tp_unit"], "value": s["tp_usd" if s["tp_unit"] == "dollars" else "tp"]}
        if seen.get("on") is not True:
            return None, None
        value = float(seen.get("value") or 0)
        if seen.get("unit") == "dollars" and 0.01 <= value <= 10000:
            return None, round(value, 2)
        if seen.get("unit") == "cents" and 1 <= value <= 98 and value == int(value):
            return int(value), None
        raise Refused("Check your take profit first. Nothing was sent.")

    def send(self, slug, side, action, price, size, now, tp=None, usd=None):
        mode = self.mode
        self.orders_sent += 1
        try:
            o = self.broker.submit(slug, side, action, price, size, now)
        except Unknown:
            self.unsure, self.unsure_at = mode == "real", time.monotonic()
            self.unsure_sell = action == "SELL"
            self.note(mode, "No clear answer to a %s. Check your positions." % action.lower())
            raise Refused("Polymarket US didn't answer clearly, so the order may or may not have gone through. "
                          "It was not sent again. Check your positions below before you click again.")
        if o["state"] == "rejected":
            raise Refused("Polymarket US rejected the order: %s" % o["why"])
        t = self.track(mode, o, tp, usd, now)
        warn = self.follow(mode, t, o)
        try:
            self.refresh(mode, cash=False)
        except Refused:
            pass
        word = "Bought" if action == "BUY" else "Sold"
        if o["filled"]:
            text = "%s %s %s at %.1f¢" % (word, amount(o["filled"]), side.title(), o["avg"] or price)
            if now and mode == "real" and self.real.speed["order"]:
                text += " in %.2f seconds" % (self.real.speed["order"] / 1000)
            if o["filled"] < size and now:
                text += ". The rest didn't fill"
            elif o["state"] == "open":
                text += ". The rest is waiting"
        elif now:
            raise Refused("The price moved before the order arrived, so nothing was %s." % word.lower())
        else:
            text = "Limit order placed: %s %s at %d¢" % (amount(size), side.title(), price)
        if t.get("goal"):
            text += ". Take profit at %d¢" % t["goal"]
        return {"text": text + ".", "warn": warn, "filled": o["filled"]}

    def current(self, mode=None, resting=False):
        """The account, asked for again unless the last answer is fresh and newer than our last order.
        With a resting sell to cancel first, freed() asks again anyway, so a recent change can wait for that."""
        mode = mode or self.mode
        at, sent = self.acct_at.get(mode, (-99, -1))
        a, good = self.acct.get(mode), FRESH
        if mode == "real" and self.listening():
            good = LISTENING if self.moved_at < at or resting else 0
        return a if a and sent == self.orders_sent and time.monotonic() - at < good else self.refresh(mode)

    def holding(self, d):
        slug = d.get("slug")
        if self.mode == "real" and self.unsure and self.unsure_sell:
            raise Refused("Checking what happened to your last sell, so nothing was sent. Try again in a few seconds.")
        had = self.acct.get(self.mode) or {"orders": []}
        a = self.current(resting=any(o["slug"] == slug and o["side"] == d.get("side") and o["action"] == "SELL" for o in had["orders"]))
        h = a["held"].get(slug)
        if not h or h["side"] != d.get("side"):
            raise Refused("That position is already closed.")
        return slug, h

    def freed(self, slug, side, mode=None, price=None):
        """Cancel resting sells so the contracts are free, and return how many can be sold.
        With a price, only the sells resting at that price are canceled, and the others keep their contracts.
        The account is read again while the cancel is on its way, so the two don't add up."""
        mode = mode or self.mode
        a, broker, done, sold = self.current(mode, True), self.real if mode == "real" else self.practice, set(), 0
        h, loose = a["held"].get(slug), 0
        size = h["size"] if h and h["side"] == side else 0
        for _ in range(3):
            sells = [o for o in a["orders"] if o["slug"] == slug and o["side"] == side
                     and o["action"] == "SELL" and o["id"] not in done]
            resting = [o for o in sells if price is None or abs(o["price"] - price) < 0.01]
            if not resting:
                break
            with ThreadPoolExecutor(1) as side_job:
                read = side_job.submit(broker.account, cash=False)
                for o in resting:
                    self.orders_sent += 1
                    got = broker.cancel(o)          # returns once the exchange says it is finished
                    self.finished.append(o["id"])
                    done.add(o["id"])
                    sold += max(0, got["filled"] - o["filled"])
                    loose += o["size"] - got["filled"]
                    for t in [t for t in self.tracks[mode] if t["id"] == o["id"]]:
                        self.follow(mode, t, got)
                a = read.result()                   # may show another resting sell: go around again
            now = a["held"].get(slug)
            size = min(size, now["size"]) if now and now["side"] == side else 0
        else:
            raise Refused("Your sell orders keep changing. Try again in a moment.")
        size = min(size, h["size"] - sold) if h else 0
        if price is not None:
            if not done:
                raise Refused("That take profit just changed, so nothing was moved.")
            size = min(loose, size - sum(o["size"] - o["filled"] for o in sells))
        if size <= 0:
            raise Refused("Your take profit already sold it.")
        return size

    def sell(self, d):
        slug, h = self.holding(d)
        side = h["side"]
        _, bids = view(self.usable(slug), side)
        if not bids:
            raise Refused("Nobody is buying %s right now, so your take profit was left in place." % side.title())
        floor = max(1, math.ceil(float(d.get("seen") or 0) - self.settings["sell_slip"]))
        if bids[0][0] < floor:
            raise Refused("The price dropped to %d¢, so nothing was sold. Click again to accept it." % bids[0][0])
        # Every buyer above the floor pays their own price. Stop above a waiting buy of your own, so you never trade with yourself.
        mine = max((int(o["price"]) for o in self.acct[self.mode]["orders"] if o["slug"] == slug and o["side"] == side
                    and o["action"] == "BUY"), default=0)
        if mine < bids[0][0]:
            floor = max(floor, mine + 1)
        share = min(1.0, max(0.01, float(d.get("share") or 1)))
        want = max(1, int(h["size"] * share))
        had = next((o["price"] for o in (self.acct[self.mode]["orders"]) if o["slug"] == slug
                    and o["side"] == side and o["action"] == "SELL"), None)
        free = self.freed(slug, side)
        size = min(want, free)
        try:
            out = self.send(slug, side, "SELL", floor, size, True)
        except Refused as e:
            text = str(e)
            if had:
                # Put the take profit back, unless the sell may have gone through.
                try:
                    if self.unsure:
                        raise Refused("")
                    self.place_tp(slug, side, int(had), min(free, self.refresh()["held"][slug]["size"]))
                    text += " Your take profit is back in place."
                except (Refused, KeyError):
                    text += " Your take profit was taken off."
            raise Refused(text)
        # The account may not have answered since, or may still show what was just sold. A take profit for contracts
        # that are gone would open the other side, so it never covers more than were free minus what this sell took.
        h = self.acct[self.mode]["held"].get(slug)
        left = min(h["size"], free - out.pop("filled")) if h and h["side"] == side else 0
        if left > 0 and had:
            try:
                self.place_tp(slug, side, int(had), left)
            except Refused as e:
                out["warn"] = "%s left with no take profit. %s" % (amount(left), e)
        return out

    def place_tp(self, slug, side, price, size):
        self.orders_sent += 1
        try:
            o = self.broker.submit(slug, side, "SELL", price, size, False, auto=True)
        except Unknown:
            self.unsure, self.unsure_at = self.mode == "real", time.monotonic()
            self.unsure_sell = True
            raise Refused("Polymarket US didn't confirm the take profit. Check your open orders.")
        if o["state"] == "rejected":
            raise Refused("The take profit was rejected: %s" % o["why"])
        t = self.track(self.mode, o, None)
        t["is_tp"] = True
        self.follow(self.mode, t, o)
        try:
            self.refresh(cash=False)
        except Refused:
            pass                                        # the order is in, so this must not look like a failure

    def move_tp(self, d):
        """A take profit dragged to a new price on the chart. Only the orders at the old price move."""
        slug, h = self.holding(d)
        side, old, new = h["side"], float(d["from"]), int(d["price"])
        if not 1 <= new <= 99:
            raise Refused("Set a price from 1 to 99 cents.")
        _, bids = view(self.usable(slug), side)
        if bids and bids[0][0] >= new:                  # it would sell at once, which a drag shouldn't do by accident
            raise Refused("%s is already at %d¢, so your take profit stayed at %d¢. To sell now, press Sell %s." % (
                side.title(), bids[0][0], old, side.title()))
        size = self.freed(slug, side, price=old)
        try:
            self.place_tp(slug, side, new, size)
        except Refused as e:
            if self.unsure and self.unsure_sell:
                raise                                   # it may be there, so never send a second one
            try:
                self.place_tp(slug, side, int(old), size)
            except Refused:
                raise Refused("%s Your take profit was taken off." % e)
            raise Refused("%s It is back at %d¢." % (e, old))
        return {"text": "Take profit moved to %d¢ for %s %s." % (new, amount(size), side.title())}

    def set_tp(self, d):
        if d.get("from") is not None:
            return self.move_tp(d)
        slug, h = self.holding(d)
        side, price, usd = h["side"], d.get("price"), d.get("usd")
        if usd is not None:
            usd = round(float(usd), 2)
            if not 0.01 <= usd <= 10000:
                raise Refused("Set a profit of at least 1 cent.")
            entry, fee = self.paid(self.mode, slug, h)
            price = self.goal(slug, side, h["size"], entry, fee, usd)
        elif price is not None and not 1 <= int(price) <= 99:
            raise Refused("Set a price from 1 to 99 cents.")
        self.usable(slug)
        size = self.freed(slug, side)
        if price is None:
            self.refresh(cash=False)
            return {"text": "Take profit removed."}
        if usd is not None and size != h["size"]:
            try:
                price = self.goal(slug, side, size, entry, fee * size / h["size"], usd)
            except OutOfReach as e:
                raise Refused("%s Your old take profit had just sold some, and the rest has none now." % e)
        self.place_tp(slug, side, int(price), size)
        return {"text": "Take profit set at %d¢ for %s %s." % (int(price), amount(size), side.title())}

    def cancel(self, d):
        a = self.refresh()
        o = next((o for o in a["orders"] if o["id"] == d.get("id")), None)
        if not o:
            raise Refused("That order is already finished.")
        self.orders_sent += 1
        got = self.broker.cancel(o)
        self.finished.append(o["id"])
        for t in [t for t in self.tracks[self.mode] if t["id"] == o["id"]]:
            self.follow(self.mode, t, got)
        self.refresh(cash=False)
        return {"text": "Order canceled."}

    # ---- account and settings

    def connect(self, key_id, secret, remember):
        key_id, secret = str(key_id or "").strip(), "".join(str(secret or "").split())
        try:
            if len(base64.b64decode(secret, validate=True)) not in (32, 64) or not key_id:
                raise ValueError
        except ValueError:
            raise Refused("That doesn't look like a full key. Copy the Key ID and the Secret Key again.")
        real = Real(key_id, secret, self.pace)
        first = real.account()                         # proves the key works, changes nothing
        with self.lock:
            self.disconnect()
            self.real, self.acct["real"] = real, first
            self.key_name = key_id[-4:]
            self.stream = Stream(key_id, secret, self.on_book)
            self.account_stream = AccountStream(key_id, secret, self.on_account)
            self.acct_error = None
            self.want()
        if remember:
            write_json(DATA / "key.json", {"key_id": key_id, "secret": secret}, private=True)
        return {"text": "Connected."}

    def disconnect(self):
        self.mode = "practice"
        for stream in (self.stream, self.account_stream):
            if stream:
                stream.close()
        self.stream = self.account_stream = self.real = self.key_name = None
        self.touch()
        self.acct.pop("real", None)
        self.unsure = False

    def set_mode(self, d):
        with self.lock:
            if d.get("mode") == "real":
                if not self.real:
                    raise Refused("Connect your Polymarket US key first.")
                if d.get("agree") is not True:
                    raise Refused("Confirm first.")
                self.mode = "real"
                self.refresh()
            else:
                self.mode = "practice"
        self.touch()
        return {}

    def save_settings(self, d):
        s = dict(self.settings)
        try:
            for k in ("one_click", "tp_on", "site"):
                if k in d:
                    s[k] = d[k] is True
            if "sizes" in d:
                sizes = [round(float(x), 2) for x in d["sizes"]]
                if len(sizes) != 3 or not all(0.01 <= x <= 100000 for x in sizes):
                    raise ValueError
                s["sizes"] = sizes
            if "tp_unit" in d:
                if d["tp_unit"] not in ("cents", "dollars"):
                    raise ValueError
                s["tp_unit"] = d["tp_unit"]
            if "tp_usd" in d:
                s["tp_usd"] = round(float(d["tp_usd"]), 2)
                if not 0.01 <= s["tp_usd"] <= 10000:
                    raise ValueError
            for k, low, high in (("tp", 1, 98), ("slip", 0, 10), ("sell_slip", 0, 99)):
                if k in d:
                    s[k] = int(d[k])
                    if not low <= s[k] <= high:
                        raise ValueError
            for k in ("max_order", "site_day"):
                if k in d:
                    s[k] = round(float(d[k]), 2)
                    if not 1 <= s[k] <= 100000:
                        raise ValueError
        except (TypeError, ValueError):
            raise Refused("Check those numbers and try again.")
        self.settings = s
        write_json(DATA / "settings.json", s)
        self.touch()
        return {"text": "Saved."}

    def save_marks(self, d):
        """Lines and zones drawn on the chart, shared by this page and the website. The last change wins."""
        try:
            new = {"t": float(d["t"])}
            if not 0 < new["t"] < (time.time() + 86400) * 1000:
                raise ValueError
            for coin in ("btc", "eth", "sol"):
                new[coin] = []
                for m in d.get(coin) or []:
                    keep = {k: float(m[k]) for k in ("a", "b") if m.get(k) is not None}
                    if m["k"] not in ("s", "r") or "a" not in keep or not all(0 < v < 1e9 for v in keep.values()):
                        raise ValueError
                    new[coin].append({"k": m["k"], **keep})
                if len(new[coin]) > 30:
                    raise ValueError
        except (AttributeError, KeyError, TypeError, ValueError):
            raise Refused("Those drawings can't be saved.")
        with self.lock:
            if new["t"] > self.marks["t"]:
                self.marks = new
                write_json(DATA / "marks.json", new)
        self.touch()
        return {}

    def pick(self, d):
        """There is one market now. The website and pages from before that may still ask."""
        if d.get("asset") not in ASSETS or d.get("minutes") not in WINDOWS:
            raise Refused(ONLY + ".")
        return {}

    def from_site(self, path, d):
        """What the website may ask for. It can trade inside your limits. It can't touch the key,
        turn on real money, or change the limits."""
        if path not in SITE_PATHS:
            raise Refused("Do that in the KEX-FTP Trader page on your computer.")
        if path == "/api/settings" and not set(d) <= SITE_SETTINGS:
            raise Refused("Change that in the KEX-FTP Trader page on your computer.")
        if path == "/api/buy" and d.get("kind") not in (None, "market"):
            raise Refused("Place limit orders in the KEX-FTP Trader page on your computer.")
        if path != "/api/buy":
            return self.action(path, d)
        with self.site_lock:
            try:
                total = float(d.get("total") or 0)
            except (TypeError, ValueError):
                raise Refused("Add an amount first.")
            mode, today = self.mode, time.strftime("%Y-%m-%d")
            spent = self.site_spent.get(mode) or {}
            used = spent.get("sum", 0) if spent.get("day") == today else 0
            if not math.isfinite(total) or used + total > self.settings["site_day"] + 1e-9:
                raise Refused("That would pass your $%g daily limit for buys from the website. $%.2f is used today. "
                              "You can change it in the KEX-FTP Trader page on your computer." % (
                                  self.settings["site_day"], used))
            # Counted before sending, and given back only when it is certain nothing was bought.
            self.site_spent[mode] = {"day": today, "sum": round(used + total, 2)}
            write_json(DATA / "website.json", self.site_spent)
            try:
                return self.action(path, d)
            except Refused:
                if not self.unsure:
                    self.site_spent[mode] = {"day": today, "sum": used}
                    write_json(DATA / "website.json", self.site_spent)
                raise

    def action(self, path, d):
        jobs = {"/api/buy": self.buy, "/api/sell": self.sell, "/api/tp": self.set_tp, "/api/cancel": self.cancel}
        if path in jobs:
            return self.click(d, jobs[path])
        if path == "/api/key":
            return self.connect(d.get("key_id"), d.get("secret"), d.get("remember") is True)
        if path == "/api/forget":
            with self.lock:
                self.disconnect()
                (DATA / "key.json").unlink(missing_ok=True)
            return {"text": "Key removed from this computer."}
        if path == "/api/mode":
            return self.set_mode(d)
        if path == "/api/settings":
            return self.save_settings(d)
        if path == "/api/marks":
            return self.save_marks(d)
        if path == "/api/pick":
            return self.pick(d)
        raise Refused("Unknown request.")

    # ---- what the page shows

    def updates(self, allowed):
        """Everything a page shows, sent the moment it changes, and at least once a second."""
        book_no = state_no = -1
        while allowed():
            with self.changed:
                self.changed.wait_for(lambda: (self.book_no, self.state_no) != (book_no, state_no), 1)
                full, (book_no, state_no) = self.state_no != state_no, (self.book_no, self.state_no)
            out = self.state()
            if not full:
                del out["history"], out["marks"]
            yield out
            time.sleep(0.015)               # joins changes that arrive together

    def state(self):
        now, m, mode = self.public.now(), self.market, self.mode
        a = self.acct.get(mode) or {"cash": None, "held": {}, "orders": []}
        out = {"now": now, "mode": mode, "asset": self.asset, "minutes": self.minutes, "settings": self.settings,
               "key": self.key_name, "saved": (DATA / "key.json").exists(), "cash": a["cash"],
               "error": self.error, "acct_error": self.acct_error if self.key_name or self.acct_error else None,
               "stream_error": self.stream.error if self.stream else None, "unsure": self.unsure,
               "speed": self.real.speed if self.real else None,
               "history": self.log[mode][-100:][::-1], "marks": self.marks, "market": None, "book": None}
        coin = self.coin[self.asset]
        out["spot"] = coin[-1][1] if coin else None
        if m:
            out["market"] = {k: m[k] for k in ("slug", "asset", "minutes", "start", "end", "beat", "rate")}
            b = self.books.get(m["slug"])
            if b:
                out["book"] = {"bids": b["bids"][:7], "offers": b["offers"][:7], "open": b["open"],
                               "live": self.live(m["slug"]),
                               "age": max(0, now - b["time"]) if b["time"] else None}
        rows = []
        for slug, h in a["held"].items():
            b, end = self.books.get(slug), self.end_of(slug)
            bids = view(b, h["side"])[1] if b and end > now else []
            tps = [o for o in a["orders"] if o["slug"] == slug and o["side"] == h["side"] and o["action"] == "SELL"]
            entry, fee = self.paid(mode, slug, h)
            covered = sum(o["size"] - o["filled"] for o in tps)
            gain = None if entry is None or not tps else sum(
                (o["size"] - o["filled"]) * (o["price"] - entry) for o in tps) / 1e4 - fee * covered / h["size"]
            rows.append({"slug": slug, "side": h["side"], "size": h["size"], "entry": entry, "fee": fee, "tp_gain": gain,
                         "tps": [{"price": p, "size": sum(o["size"] - o["filled"] for o in tps if o["price"] == p)}
                                 for p in sorted({o["price"] for o in tps})],
                         "buys": self.buys_of(mode, slug, h["side"]),
                         "bid": bids[0][0] if bids else None, "end": end,
                         "tp": sorted({o["price"] for o in tps}),
                         "tp_size": covered})
        out["held"] = sorted(rows, key=lambda r: r["end"])
        out["orders"] = a["orders"]
        kind = (self.asset, self.minutes)
        out["finished"] = [{"start": t, "won": self.won.get((*kind, t))} for t in self.last_starts()]
        return out

    def candles(self, what, size):
        if what in ("UP", "DOWN"):
            if size not in (5, 15, 60):
                raise Refused("Unknown candle size.")
            m = self.market
            pts = list(self.points.get(m["slug"], ())) if m else []
            return bars([(t, p if what == "UP" else 100 - p) for t, p in pts], size)
        if size in (5, 15):
            return bars(list(self.coin[self.asset]), size)[-400:]
        if size not in (60, 300, 900):
            raise Refused("Unknown candle size.")
        key = (self.asset, size)
        at, rows = self.candle_cache.get(key, (-99, []))
        if time.monotonic() - at > 3:
            rows = self.public.coin_candles(*key)
            self.candle_cache[key] = (time.monotonic(), rows)
        rows = [list(r) for r in rows]
        coin = self.coin[self.asset]
        if rows and coin and coin[-1][0] >= rows[-1][0]:
            k, p = int(coin[-1][0] // size * size), coin[-1][1]
            if k > rows[-1][0]:
                rows.append([k, p, p, p, p])
            rows[-1][2:] = [max(rows[-1][2], p), min(rows[-1][3], p), p]
        return rows


def amount(size):
    return ("%.2f" % (size / 100)).rstrip("0").rstrip(".")


# ------------------------------------------------------------------ the page

def handler(trader, port):
    hosts = {"127.0.0.1:%d" % port, "localhost:%d" % port}

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"          # keeps the connection open, so clicks arrive sooner
        disable_nagle_algorithm = True         # send small answers at once
        wbufsize = 65536                       # and in one piece

        def log_message(self, *a):
            pass

        def reply(self, code, body, kind="application/json", rules=PAGE_RULES):
            if not isinstance(body, bytes):
                body = json.dumps(body).encode()
            self.send_response(code)
            for k, v in (("Content-Type", kind), ("Content-Length", str(len(body))), ("Cache-Control", "no-store"),
                         ("X-Frame-Options", "DENY" if rules is PAGE_RULES else "SAMEORIGIN"),
                         ("X-Content-Type-Options", "nosniff"), ("Content-Security-Policy", rules)):
                self.send_header(k, v)
            if self.headers.get("Origin") == SITE:
                self.send_header("Access-Control-Allow-Origin", SITE)
                self.send_header("Vary", "Origin")
            self.end_headers()
            self.wfile.write(body)

        def site(self):
            """True for the KEX-FTP website, False for this app's own page, None for anything else.
            Browsers set Origin themselves, so another website can't pretend to be this one."""
            if self.headers.get("Host") not in hosts:
                return None
            origin = self.headers.get("Origin")
            if origin == SITE:
                return True
            if origin is None:
                return False if self.command == "GET" and self.headers.get("Sec-Fetch-Site") in (
                    None, "none", "same-origin") else None
            return False if origin.startswith("http://") and origin[7:] in hosts else None

        def live(self, site):
            """One long answer: a line for every change."""
            self.close_connection = True
            self.connection.settimeout(10)
            self.send_response(200)
            for k, v in (("Content-Type", "application/x-ndjson"), ("Cache-Control", "no-store"), ("Connection", "close"),
                         ("X-Content-Type-Options", "nosniff")) + ((
                             ("Access-Control-Allow-Origin", SITE), ("Vary", "Origin")) if site else ()):
                self.send_header(k, v)
            self.end_headers()
            try:
                for d in trader.updates(lambda: not site or trader.settings["site"]):
                    self.wfile.write(json.dumps(d).encode() + b"\n")
                    self.wfile.flush()
            except OSError:
                pass                               # the page was closed

        def do_OPTIONS(self):
            if not self.site():
                return self.reply(403, {"error": "Blocked."})
            self.send_response(204)
            for k, v in (("Access-Control-Allow-Origin", SITE), ("Vary", "Origin"), ("Content-Length", "0"),
                         ("Access-Control-Allow-Methods", "GET, POST"), ("Access-Control-Allow-Headers", "Content-Type"),
                         ("Access-Control-Allow-Private-Network", "true"), ("Access-Control-Max-Age", "600")):
                self.send_header(k, v)
            self.end_headers()

        def do_GET(self):
            site = self.site()
            if site is None:
                return self.reply(403, {"error": "Blocked."})
            if site:
                if self.path not in ("/api/state", "/api/live"):
                    return self.reply(404, {"error": "Not found."})
                if not trader.settings["site"]:
                    return self.reply(403, {"error": "Not allowed yet.", "allow": False})
                return self.live(True) if self.path == "/api/live" else self.reply(200, trader.state())
            if self.path == "/api/live":
                return self.live(False)
            if self.path == "/":
                return self.reply(200, (HERE / "page.html").read_bytes(), "text/html; charset=utf-8")
            if self.path == "/chart" and CHART:
                return self.reply(200, CHART.read_bytes(), "text/html; charset=utf-8", CHART_RULES)
            if self.path == "/api/state":
                return self.reply(200, trader.state())
            f = re.fullmatch(r"/api/candles\?of=(COIN|UP|DOWN)&size=(\d+)", self.path)
            if f:
                try:
                    return self.reply(200, trader.candles(f[1], int(f[2])))
                except Refused as e:
                    return self.reply(400, {"error": str(e)})
                except Exception:
                    return self.reply(502, {"error": "Can't load candles right now."})
            self.reply(404, {"error": "Not found."})

        def do_POST(self):
            # Only this page and the KEX-FTP website may send orders, not other sites open in the browser.
            try:
                size = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                size = -1
            site = self.site()
            if (site is None or self.headers.get("Origin") is None
                    or self.headers.get("Content-Type") != "application/json"
                    or not 0 <= size <= 10000):
                self.close_connection = True
                return self.reply(403, {"error": "Blocked."})
            raw = self.rfile.read(size)
            try:
                d = json.loads(raw)
                if not isinstance(d, dict):
                    raise ValueError
                if site and not trader.settings["site"]:
                    return self.reply(403, {"error": "Not allowed yet.", "allow": False})
                self.reply(200, (trader.from_site if site else trader.action)(self.path, d) or {})
            except Refused as e:
                self.reply(400, {"error": str(e)})
            except (TypeError, ValueError, OverflowError):
                self.reply(400, {"error": "Check the numbers and try again."})

    return H


def main():
    if not (HERE / "page.html").exists():
        stop("page.html is missing. Unzip the whole folder, then run this again.")
    load_packages()
    try:
        server = ThreadingHTTPServer(("127.0.0.1", PORT), handler(None, PORT))
    except OSError:
        stop("KEX-FTP Trader is already open at http://127.0.0.1:%d" % PORT)
    DATA.mkdir(parents=True, exist_ok=True)
    trader = Trader()
    server.RequestHandlerClass = handler(trader, PORT)
    url = "http://127.0.0.1:%d" % PORT
    print("KEX-FTP Trader is open at %s\nKeep this window open while you trade. Press Ctrl+C to stop." % url)
    if not os.environ.get("UST_NO_BROWSER"):
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("Stopped. Take profit orders already placed stay on Polymarket US.")


if __name__ == "__main__":
    main()
