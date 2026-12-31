"""Run:  python tests/test_orders.py   (needs polymarket-us installed). Never contacts Polymarket US."""
import os, sys, tempfile, time
from pathlib import Path
sys.path[:0] = [str(Path(__file__).parent), str(Path(__file__).parent.parent)]
os.environ["UST_DATA"] = tempfile.mkdtemp()
PORT = int(os.environ.get("TEST_PORT", "9311"))      # set it to run parts side by side
os.environ["UST_API"] = "http://127.0.0.1:%d" % PORT
os.environ["NO_PROXY"] = "127.0.0.1"
import mock_exchange as mx
import kex_trader as u

START = int(time.time() // 300 * 300)
SLUG = "cpc-btc-updown-5m-" + time.strftime("%Y-%m-%d-%H%Mz", time.gmtime(START + 300))   # always has time left


class Pub:
    now = staticmethod(time.time)


ex = mx.Exchange(PORT)
_connect = None
import websockets.asyncio.client as wc
_connect = wc.connect
wc.connect = lambda url, **k: _connect(url.replace(":%d" % PORT, ":%d" % (PORT + 1)), **k)      # the mock's stream is one port up

BIDS, ASKS = [(50, 100), (49, 100), (40, 500)], [(52, 100), (53, 100), (60, 500)]
n = 0


def fresh(tp=True, real=True, **s):
    """A clean account and trader."""
    with ex.lock:
        ex.cash, ex.net, ex.cost, ex.orders, ex.posts = 500.0, {}, {}, {}, []
        ex.books[SLUG] = (BIDS, ASKS); ex.quiet_fill = False; ex.fault = None; ex.delay = 0.0; ex.calls = []; ex.tell_fees = True; ex.behind = 0
        ex.limit = ex.others = ex.chatty = 0; ex.refused, ex.turn_away = [], []
    for f in Path(os.environ["UST_DATA"]).glob("*.json"): f.unlink()
    t = u.Trader(Pub(), threads=False)
    t.market = {"slug": SLUG, "asset": "BTC", "minutes": 5, "start": START + 300, "end": START + 600, "beat": 1.0, "rate": 0.0695, "min": 1}
    t.settings = {**u.DEFAULTS, "tp_on": tp, **s}
    t.connect(mx.KEY, mx.SECRET, False)
    end = time.time() + 5
    while not t.live(SLUG) and time.time() < end: time.sleep(0.02)
    assert t.live(SLUG), t.stream.error
    if real: t.set_mode({"mode": "real", "agree": True})
    t.refresh()
    return t


def go(t, path, **d):
    global n
    n += 1
    return t.action(path, {"click": str(n), "mode": t.mode, "slug": SLUG, **d})


def no(text, f, *a, **k):
    try: f(*a, **k)
    except u.Refused as e: assert text.lower() in str(e).lower(), "%r not in %r" % (text, str(e)); return str(e)
    raise AssertionError("not refused: " + text)


def sync(t): t.protect("real"); return t.refresh("real")


def move(t, bids, asks):
    ex.set(SLUG, bids, asks)
    end = time.time() + 3
    while (t.books[SLUG]["bids"][0][0], t.books[SLUG]["offers"][0][0]) != (bids[0][0], asks[0][0]):
        assert time.time() < end; time.sleep(0.02)


def test_buy_up_places_take_profit():
    t = fresh(); r = go(t, "/api/buy", side="UP", total=20, seen=52)
    b, tp = ex.posts
    assert b["intent"] == "ORDER_INTENT_BUY_LONG" and b["price"]["value"] == "0.54" and b["tif"].endswith("IMMEDIATE_OR_CANCEL")
    assert b["manualOrderIndicator"].endswith("MANUAL") and tp["manualOrderIndicator"].endswith("AUTOMATIC")
    assert tp["intent"] == "ORDER_INTENT_SELL_LONG" and tp["price"]["value"] == "0.62" and tp["tif"].endswith("TILL_CANCEL")
    assert tp["quantity"] == b["quantity"] and 500 - ex.cash <= 20, r
    assert "Bought" in r["text"] and not r["warn"]
    h = t.state()["held"][0]; assert abs(h["entry"] - 52) < .01 and h["tp"] == [62] and h["tp_size"] == h["size"]
    move(t, [(62, 500)], [(64, 500)]); a = sync(t)
    assert not a["held"] and not a["orders"] and ex.cash > 500 and not t.tracks["real"]
    assert t.log["real"][-1]["what"] == "Take profit" and t.log["real"][-1]["gain"] > 0


def test_buy_down_uses_up_prices_on_the_wire():
    t = fresh(); go(t, "/api/buy", side="DOWN", total=20, seen=50)      # Down ask = 100 - 50
    b, tp = ex.posts
    assert b["intent"] == "ORDER_INTENT_BUY_SHORT" and b["price"]["value"] == "0.48", b      # Down 52 at most
    assert tp["intent"] == "ORDER_INTENT_SELL_SHORT" and tp["price"]["value"] == "0.40", tp  # Down 60
    h = t.state()["held"][0]; assert h["side"] == "DOWN" and abs(h["entry"] - 50) < .01 and h["bid"] == 48
    move(t, [(36, 500)], [(38, 500)]); a = sync(t); assert not a["held"] and ex.cash > 500


def test_total_is_never_exceeded():
    for side, seen in (("UP", 52), ("DOWN", 50)):
        for total in (1, 5, 7.37, 60, 100):
            t = fresh(tp=False); go(t, "/api/buy", side=side, total=total, seen=seen)
            assert total * .9 < 500 - ex.cash <= total + 1e-9, (side, total, 500 - ex.cash)


def test_price_moved_or_thin():
    t = fresh(); no("moved to 52", go, t, "/api/buy", side="UP", total=20, seen=48); assert not ex.posts
    ex.books[SLUG] = (BIDS, [(52, 3)]); time.sleep(.3)
    r = go(t, "/api/buy", side="UP", total=20, seen=52); assert "rest didn't fill" in r["text"]
    assert ex.posts[1]["quantity"] == 3
    t = fresh(); ex.books[SLUG] = (BIDS, [(70, 100)])       # moves after the click, before the order lands
    no("before the order arrived", go, t, "/api/buy", side="UP", total=20, seen=52); assert not t.tracks["real"]


def test_sell_all_cancels_take_profit_first():
    for side, seen, bid, wire in (("UP", 52, 50, "0.30"), ("DOWN", 50, 48, "0.72")):
        t = fresh(); go(t, "/api/buy", side=side, total=20, seen=seen); size = ex.posts[0]["quantity"]
        r = go(t, "/api/sell", side=side, seen=bid, share=1); s = ex.posts[-1]
        assert s["price"]["value"] == wire and s["quantity"] == size, s
        a = sync(t); assert not a["held"] and not a["orders"] and "Sold" in r["text"], a


def test_sell_half_puts_take_profit_back():
    t = fresh(); go(t, "/api/buy", side="UP", total=20, seen=52); size = ex.net[SLUG]
    go(t, "/api/sell", side="UP", seen=50, share=.5); a = sync(t)
    assert abs(ex.net[SLUG] - size / 2) < .02 and [o["price"] for o in a["orders"]] == [62]
    assert a["orders"][0]["size"] == a["held"][SLUG]["size"]


def test_failed_sell_puts_take_profit_back():
    t = fresh(); go(t, "/api/buy", side="UP", total=20, seen=52); ex.books[SLUG] = ([(29, 100)], ASKS)
    assert "back in place" in no("nothing was sold", go, t, "/api/sell", side="UP", seen=50, share=1)
    a = sync(t); assert [o["price"] for o in a["orders"]] == [62] and a["held"]


def falls(bids, asks):
    """The price moves after the click, just before the sell lands."""
    real = ex.place
    def place(body, *a, **k):
        if "SELL" in body["intent"] and body["tif"].endswith("CANCEL") and "IMMEDIATE" in body["tif"]: ex.books[SLUG] = (bids, asks)
        return real(body, *a, **k)
    ex.place = place; return real


def test_a_sell_follows_a_falling_price():
    for side, seen, bid, sees in (("UP", 52, 50, lambda n: ([(50 - n, 500)], [(53 - n, 500)])), ("DOWN", 50, 48, lambda n: ([(49 + n, 500)], [(52 + n, 500)]))):
        for drop in (0, 3, 9, 20):
            t = fresh(); go(t, "/api/buy", side=side, total=20, seen=seen); real = falls(*sees(drop))                     # on its way
            try: r = go(t, "/api/sell", side=side, seen=bid, share=1)
            finally: ex.place = real
            assert "at %.1f" % (bid - drop) in r["text"] and flat() and not sync(t)["orders"], (side, drop, r)
    t = fresh(); go(t, "/api/buy", side="UP", total=20, seen=52); move(t, [(36, 500)], [(38, 500)]); go(t, "/api/sell", side="UP", seen=50, share=1); assert flat()   # the app knew, the page didn't yet
    t = fresh(); go(t, "/api/buy", side="UP", total=20, seen=52); move(t, [(29, 500)], [(31, 500)]); n = len(ex.posts)
    no("dropped to 29", go, t, "/api/sell", side="UP", seen=50, share=1); assert len(ex.posts) == n and [o["price"] for o in sync(t)["orders"]] == [62]            # too far: nothing touched
    go(t, "/api/sell", side="UP", seen=29, share=1); assert flat()                                                                                                  # the next click takes it
    t = fresh(sell_slip=99); go(t, "/api/buy", side="UP", total=20, seen=52); move(t, [(3, 500)], [(5, 500)]); go(t, "/api/sell", side="UP", seen=50, share=1); assert flat() and ex.posts[-1]["price"]["value"] == "0.01"
    t = fresh(sell_slip=0); go(t, "/api/buy", side="UP", total=20, seen=52); move(t, [(49, 500)], [(51, 500)]); no("dropped to 49", go, t, "/api/sell", side="UP", seen=50, share=1)
    t = fresh(); no("moved to 52", go, t, "/api/buy", side="UP", total=20, seen=49); assert not ex.posts                                                           # buys are as strict as before
    for bad in (-1, 100, "x"): no("check those numbers", t.action, "/api/settings", {"sell_slip": bad})
    t.action("/api/settings", {"sell_slip": 35}); assert t.settings["sell_slip"] == 35 and t.settings["slip"] == 2


def test_a_sell_never_meets_your_own_waiting_buy():
    t = fresh(tp=False); go(t, "/api/buy", side="UP", total=20, seen=52); go(t, "/api/buy", side="UP", total=5, kind="limit", limit=45)
    go(t, "/api/sell", side="UP", seen=50, share=1); assert flat() and ex.posts[-1]["price"]["value"] == "0.46"
    t = fresh(tp=False); go(t, "/api/buy", side="DOWN", total=20, seen=50); go(t, "/api/buy", side="DOWN", total=5, kind="limit", limit=40)
    go(t, "/api/sell", side="DOWN", seen=48, share=1); assert flat() and ex.posts[-1]["price"]["value"] == "0.59"


def test_closing_while_the_price_falls_fast():
    import threading
    closed = strict = 0
    for k in range(20):
        t = fresh(); go(t, "/api/buy", side="UP", total=20, seen=52); ex.delay = .04; stop = threading.Event()
        def fall():
            for p in range(49, 33, -1):
                if stop.wait(.012): return
                ex.set(SLUG, [(p, 500)], [(p + 2, 500)])
        w = threading.Thread(target=fall); w.start(); time.sleep(k * .004)
        r = go(t, "/api/sell", side="UP", seen=50, share=1); stop.set(); w.join(); ex.delay = 0
        assert "Sold" in r["text"] and flat() and not sync(t)["orders"], (k, r); closed += 1; strict += float(r["text"].split(" at ")[1].split("¢")[0]) < 48
    print("     closed %d of %d in a fast fall. With 2 cents of room %d of them would have been refused" % (closed, 20, strict))


def test_sell_when_take_profit_already_filled():
    t = fresh(); go(t, "/api/buy", side="UP", total=20, seen=52)
    ex.set(SLUG, [(63, 500)], [(65, 500)]); time.sleep(.3)
    no("already sold", go, t, "/api/sell", side="UP", seen=63, share=1); assert ex.net[SLUG] == 0


USD = {"tp_unit": "dollars", "tp_usd": 5.0}


def resting(t): return [(o["price"], o["size"] - o["filled"]) for o in sync(t)["orders"] if o["action"] == "SELL"]


def test_price_for_profit_is_the_lowest_that_works():
    import random
    rnd, none = random.Random(4), 0
    for _ in range(4000):
        size, entry, usd = rnd.randint(1, 30000), rnd.uniform(1, 98), round(rnd.uniform(.01, 60), 2)
        bid = rnd.choice([None, rnd.randint(1, 98)]); fee = round(u.fee_dollars(entry, size, u.FEE), 2)
        keeps = lambda p: size * (p - entry) / 1e4 - fee - (round(u.fee_dollars(p, size, u.FEE), 2) if bid and p <= bid else 0)
        good = [p for p in range(1, 100) if keeps(p) >= usd - 1e-9]; got = u.price_for_profit(usd, size, entry, fee, u.FEE, bid)
        assert got == (good[0] if good else None), (size, entry, usd, bid, got); none += got is None
    assert 0 < none < 4000


def test_dollar_take_profit_makes_that_much():
    for side, seen in (("UP", 52), ("DOWN", 50)):
        for told in (True, False):
            t = fresh(**USD); ex.tell_fees = told; had = ex.cash
            r = go(t, "/api/buy", side=side, total=20, seen=seen); (price, size), = resting(t)
            assert size == t.acct["real"]["held"][SLUG]["size"] and "Take profit at %d¢" % price in r["text"] and not r["warn"], r
            row, = t.state()["held"]; assert 5 <= row["tp_gain"] < 5 + size / 1e4 + 1e-9, row
            yes = price if side == "UP" else 100 - price
            for p in (yes - 1, yes) if side == "UP" else (yes + 1, yes):       # one cent short of it nothing sells
                ex.set(SLUG, [(p, 500)], [(p + 2, 500)]) if side == "UP" else ex.set(SLUG, [(p - 2, 500)], [(p, 500)])
                assert (ex.net[SLUG] == 0) == (p == yes)
            assert abs((ex.cash - had) - row["tp_gain"]) < .006 and ex.cash - had >= 5 - 1e-6, ex.cash - had


def test_dollar_take_profit_out_of_reach_is_said():
    t = fresh(**USD); r = go(t, "/api/buy", side="UP", total=3, seen=52); assert len(ex.posts) == 1 and not resting(t)
    assert "can't make $5.00" in r["warn"] and "The most is $2." in r["warn"] and t.acct["real"]["held"], r
    t = fresh(tp_unit="dollars", tp_usd=.5); go(t, "/api/buy", side="UP", total=3, seen=52); old = resting(t); assert old
    assert "can't make" in no("The most is", go, t, "/api/tp", side="UP", usd=50) and resting(t) == old             # the old one stays


def test_dollar_take_profit_covers_the_whole_position():
    for behind in (0, 3):                                               # also when the account is slow to show the new contracts
        t = fresh(**USD); had = ex.cash; go(t, "/api/buy", side="UP", total=20, seen=52); (first, _), = resting(t); ex.behind = behind
        go(t, "/api/buy", side="UP", total=20, seen=52); ex.behind = 0; (price, size), = resting(t)
        assert price < first and size == round(ex.net[SLUG] * 100), (first, price, size)
        ex.set(SLUG, [(price, 900)], [(price + 2, 500)]); assert ex.net[SLUG] == 0 and 5 <= ex.cash - had < 5.8, ex.cash - had


def test_dollar_take_profit_filling_while_it_is_replaced():
    import threading
    for k in range(12):
        t = fresh(**USD); go(t, "/api/buy", side="UP", total=20, seen=52); (first, half), = resting(t); ex.delay = .01
        w = threading.Timer(.012 + k * .006, lambda: ex.set(SLUG, [(first, 15)], [(first + 2, 500)])); w.start()
        go(t, "/api/buy", side="UP", total=20, seen=52); w.join(); ex.delay = 0
        for _ in range(3): sync(t)
        left = sum(q for _, q in resting(t)); assert ex.net[SLUG] >= 0 and left <= round(ex.net[SLUG] * 100), (k, ex.net[SLUG], left)
        ex.set(SLUG, [(98, 900)], [(99, 900)]); assert ex.net[SLUG] >= 0, (k, ex.net[SLUG])


def test_dollar_take_profit_on_a_limit_buy_filling_in_parts():
    t = fresh(**USD); had = ex.cash; go(t, "/api/buy", side="UP", total=20, seen=52, kind="limit", limit=50); assert not resting(t)
    ex.set(SLUG, [(48, 100)], [(50, 25)]); sync(t); ex.set(SLUG, [(48, 100)], [(50, 100)])
    for _ in range(3): sync(t)
    (price, size), = resting(t); assert size == round(ex.net[SLUG] * 100) and t.state()["held"][0]["fee"] == 0      # it waited, so it paid no fee
    ex.set(SLUG, [(price, 900)], [(price + 2, 500)]); assert 5 <= ex.cash - had < 5 + size / 1e4 + 1e-6, ex.cash - had


def test_take_profit_shown_at_the_click_is_used():
    t = fresh(); go(t, "/api/buy", side="UP", total=20, seen=52, exit={"on": True, "unit": "dollars", "value": 4}); assert resting(t)[0][0] != 62
    t = fresh(**USD); go(t, "/api/buy", side="UP", total=20, seen=52, exit={"on": True, "unit": "cents", "value": 7}); assert resting(t)[0][0] == 59
    t = fresh(); go(t, "/api/buy", side="UP", total=20, seen=52, exit={"on": False}); assert not resting(t)
    for bad in ({"on": True}, {"on": True, "unit": "dollars", "value": 0}, {"on": True, "unit": "cents", "value": 2.5}, {"on": True, "unit": "x", "value": 5}, {"on": True, "unit": "dollars", "value": float("nan")}):
        t = fresh(); no("Nothing was sent", go, t, "/api/buy", side="UP", total=20, seen=52, exit=bad); assert not ex.posts
    t = fresh(); go(t, "/api/buy", side="UP", total=20, seen=52); go(t, "/api/tp", side="UP", usd=6); assert t.state()["held"][0]["tp_gain"] >= 6 and len(resting(t)) == 1
    for bad in ({"tp_unit": "euros"}, {"tp_usd": 0}, {"tp_usd": "nan"}): no("Check those numbers", t.action, "/api/settings", bad)
    go(t, "/api/settings", tp_unit="dollars", tp_usd=2.5); assert t.settings["tp_usd"] == 2.5


def test_dollar_take_profit_in_practice():
    t = fresh(real=False, **USD); cash = t.practice.cash; r = go(t, "/api/buy", side="UP", total=20, seen=52); assert not ex.posts and not r["warn"], r
    p = t.state()["held"][0]["tp"][0]; ex.set(SLUG, [(p, 500)], [(p + 2, 500)]); end = time.time() + 3
    while t.books[SLUG]["bids"][0][0] != p and time.time() < end: time.sleep(.02)
    if hasattr(t.practice, "tick"): t.practice.tick()
    t.protect("practice"); t.refresh("practice"); assert t.practice.held == {} and t.practice.cash - cash >= 5 - 1e-6, (t.practice.held, t.practice.cash - cash)


def test_change_and_remove_take_profit():
    t = fresh(); go(t, "/api/buy", side="UP", total=20, seen=52)
    go(t, "/api/tp", side="UP", price=70); a = sync(t); assert [o["price"] for o in a["orders"]] == [70]
    go(t, "/api/tp", side="UP", price=None); a = sync(t); assert not a["orders"] and a["held"]


def test_lost_answer_is_never_sent_twice():
    for fault in ("drop", "500"):
        t = fresh(); ex.fault = fault
        no("may or may not", go, t, "/api/buy", side="UP", total=20, seen=52); assert len(ex.posts) == 1
        sync(t); no("Waiting to hear", go, t, "/api/buy", side="UP", total=20, seen=52)
        t.unsure_at -= 6; sync(t); assert not t.unsure and bool(t.acct["real"]["held"]) == (fault == "drop")
        assert len(ex.posts) == 1
    t = fresh(); ex.fault = "400"; no("insufficient funds", go, t, "/api/buy", side="UP", total=20, seen=52); assert not t.unsure


def test_lost_sell_blocks_every_other_sell():
    for tp in (True, False):
        t = fresh(tp=tp); go(t, "/api/buy", side="UP", total=20, seen=52); ex.fault = "500"
        no("may or may not", go, t, "/api/sell", side="UP", seen=50, share=1); n = len(ex.posts)
        sync(t); no("last sell", go, t, "/api/sell", side="UP", seen=50, share=1)
        no("last sell", go, t, "/api/tp", side="UP", price=70); assert len(ex.posts) == n
        t.unsure_at -= 6; sync(t); go(t, "/api/sell", side="UP", seen=50, share=1); assert ex.net[SLUG] == 0


def test_fill_without_execution_details():
    t = fresh(); ex.quiet_fill = True; go(t, "/api/buy", side="DOWN", total=20, seen=50)
    assert ex.posts[1]["price"]["value"] == "0.40"


def test_limit_buy_gets_take_profit_when_it_fills():
    t = fresh(); r = go(t, "/api/buy", side="UP", total=20, kind="limit", limit=45)
    assert "Limit order placed" in r["text"] and len(ex.posts) == 1
    ex.set(SLUG, [(43, 9)], [(45, 10)]); sync(t); assert ex.posts[1]["quantity"] == 10 and ex.posts[1]["price"]["value"] == "0.55"
    ex.set(SLUG, [(43, 9)], [(44, 500)]); a = sync(t); assert sum(p["quantity"] for p in ex.posts[1:]) == ex.net[SLUG]
    n0 = len(ex.posts); sync(t); sync(t); assert len(ex.posts) == n0


def test_limit_buy_can_be_canceled():
    t = fresh(); go(t, "/api/buy", side="UP", total=20, kind="limit", limit=45)
    go(t, "/api/cancel", id=t.acct["real"]["orders"][0]["id"]); a = sync(t); assert not a["orders"] and not t.tracks["real"]


def test_guards():
    t = fresh()
    no("over your $100", go, t, "/api/buy", side="UP", total=101, seen=52)
    no("Add an amount", go, t, "/api/buy", side="UP", total=0, seen=52)
    no("Add an amount", go, t, "/api/buy", side="UP", total=float("nan"), seen=52)
    no("new market", go, t, "/api/buy", slug="cpc-btc-updown-5m-2026-01-01-0000z", side="UP", total=5, seen=52)
    no("out of date", go, t, "/api/buy", side="UP", total=5, seen=52, mode="practice")
    ex.cash = 3; t.refresh(); no("$3.00 available", go, t, "/api/buy", side="UP", total=5, seen=52); ex.cash = 500; t.refresh()
    assert not ex.posts
    d = {"click": "same", "mode": "real", "slug": SLUG, "side": "UP", "total": 5, "seen": 52}
    t.action("/api/buy", d); no("already handled", t.action, "/api/buy", d); assert len(ex.posts) == 2
    no("You hold Up", go, t, "/api/buy", side="DOWN", total=5, seen=50)
    move(t, [(60, 100)], [(62, 100)]); no("take profit at 62", go, t, "/api/buy", side="UP", total=5, seen=62)


def test_real_needs_live_prices_and_consent():
    t = fresh(real=False); no("Confirm", t.set_mode, {"mode": "real"}); assert t.mode == "practice"
    t.set_mode({"mode": "real", "agree": True}); t.stream.close(); time.sleep(.6)
    no("Live prices", go, t, "/api/buy", side="UP", total=5, seen=52); assert not ex.posts
    t.disconnect(); assert t.mode == "practice"; no("Connect your", t.set_mode, {"mode": "real", "agree": True})
    no("didn't accept", t.connect, "wrong", mx.SECRET, False); no("full key", t.connect, "x", "abc", False)


def test_practice_never_reaches_the_account():
    t = fresh(real=False); go(t, "/api/buy", side="DOWN", total=20, seen=50); assert not ex.posts
    h = t.state()["held"][0]; assert h["tp"] == [60]
    t.on_book(SLUG, u.parse_book({"state": "MARKET_STATE_OPEN", **{k: v for k, v in ex.wire(SLUG).items() if k != "transactTime"}}))
    t.stream.close(); t.books[SLUG] = {"bids": [(36, 99999)], "offers": [(38, 99999)], "open": True, "time": None}
    t.practice.account(); t.protect("practice"); a = t.refresh("practice")
    assert not a["held"] and a["cash"] > 1000 and t.log["practice"][-1]["what"] == "Take profit" and not ex.posts


def test_key_file():
    t = fresh(real=False); t.connect(mx.KEY, mx.SECRET, True); f = u.DATA / "key.json"
    assert f.stat().st_mode & 0o777 == 0o600 and mx.SECRET not in str(t.state()); t.action("/api/forget", {}); assert not f.exists()


def sent_after(f):
    """Seconds from a click until its order reaches the exchange, and the trips made before it."""
    ex.calls = []; at = time.monotonic(); f()
    i = max(k for k, c in enumerate(ex.calls) if c[1:] == ("POST", "/v1/orders") and ex.posts[-1]["tif"].endswith("IMMEDIATE_OR_CANCEL")) if ex.posts[-1]["tif"].endswith("IMMEDIATE_OR_CANCEL") else [k for k, c in enumerate(ex.calls) if c[1:] == ("POST", "/v1/orders")][0]
    return ex.calls[i][0] - at, [c[2] for c in ex.calls[:i]]


def test_orders_leave_without_extra_trips():
    t = fresh(); ex.delay = .04; t.refresh()
    s, trips = sent_after(lambda: go(t, "/api/buy", side="UP", total=20, seen=52)); print("     buy  %.0f ms" % (s * 1e3)); assert not trips and s < .03 + .02, (s, trips)
    s, trips = sent_after(lambda: go(t, "/api/sell", side="UP", seen=50, share=1)); print("     sell with a take profit  %.0f ms" % (s * 1e3)); assert s < .2 and flat(), (s, trips)
    t = fresh(tp=False); go(t, "/api/buy", side="UP", total=20, seen=52); time.sleep(.1); t.refresh(); ex.delay = .04      # the routine check after a change
    s, trips = sent_after(lambda: go(t, "/api/sell", side="UP", seen=50, share=1)); print("     sell  %.0f ms" % (s * 1e3)); assert not trips and s < .05 and flat(), (s, trips)


def flat(): return abs(ex.net.get(SLUG, 0)) < 1e-9


def test_sell_reads_again_when_the_account_is_old():
    t = fresh(tp=False); go(t, "/api/buy", side="UP", total=20, seen=52); at, n0 = t.acct_at["real"]; t.acct_at["real"] = (at - 5, n0)
    ex.net[SLUG] = 10.0; go(t, "/api/sell", side="UP", seen=50, share=1); assert ex.posts[-1]["quantity"] == 10 and flat()      # sold elsewhere meanwhile
    t = fresh(tp=False); go(t, "/api/buy", side="UP", total=20, seen=52); t.orders_sent += 1; ex.net[SLUG] = 10.0
    go(t, "/api/sell", side="UP", seen=50, share=1); assert ex.posts[-1]["quantity"] == 10 and flat()                            # an order went out since


def test_take_profit_filling_during_a_sell_never_oversells():
    import threading
    for k in range(12):
        t = fresh(); go(t, "/api/buy", side="UP", total=20, seen=52); size = ex.net[SLUG]; ex.delay = .02; lo = [0]
        def part(): time.sleep(k * .006); ex.set(SLUG, [(62, 7), (50, 500)], [(64, 500)]); time.sleep(.001); ex.books[SLUG] = ([(50, 500)], [(64, 500)])
        w = threading.Thread(target=part); w.start()
        try: go(t, "/api/sell", side="UP", seen=50, share=1)
        except u.Refused as e: print("    ", k, e)
        w.join(); assert ex.net[SLUG] >= 0, ex.net; a = sync(t); held = a["held"].get(SLUG, {}).get("size", 0)
        assert sum(o["size"] - o["filled"] for o in a["orders"]) <= held and ex.net[SLUG] in (0, size - 7, size), (k, ex.net, size)


def test_background_take_profit_is_seen_by_the_next_sell():
    t = fresh(); go(t, "/api/buy", side="UP", total=20, kind="limit", limit=45)
    ex.set(SLUG, [(43, 500)], [(45, 10)]); t.refresh(); t.protect("real")                                # the take profit goes out after the last account read
    go(t, "/api/sell", side="UP", seen=43, share=1); assert flat() and not [o for o in sync(t)["orders"] if o["action"] == "SELL"]


def test_account_change_is_noticed_at_once():
    t = fresh(); end = time.time() + 3
    while not t.account_stream.up and time.time() < end: time.sleep(.01)
    time.sleep(.2); t.recheck.clear(); at = time.monotonic(); ex.news += 1; assert t.recheck.wait(1) and time.monotonic() - at < .1


def busiest(calls):
    """Most requests in any one second."""
    at = [c[0] for c in calls]; return max(sum(a <= b < a + 1 for b in at) for a in at) if at else 0


def in_background(t):
    import threading
    on = [True]
    def loop():
        while on[0]: t.watch_account(); time.sleep(.15)
    threading.Thread(target=loop, daemon=True).start(); return lambda: on.__setitem__(0, False)


def test_change_heard_after_the_last_read_is_read_again():
    t = fresh(tp=False); go(t, "/api/buy", side="UP", total=20, seen=52); time.sleep(.1); t.refresh(); assert t.listening()
    ex.net[SLUG] = 10.0; ex.news += 1; time.sleep(.1)                                                            # sold in another app, a moment ago
    go(t, "/api/sell", side="UP", seen=50, share=1); assert ex.posts[-1]["quantity"] == 10 and flat()


def test_take_profit_filled_between_the_two_account_answers():
    for _ in range(3):
        t = fresh(); go(t, "/api/buy", side="UP", total=20, seen=52); t.refresh(); ex.set(SLUG, [(62, 500)], [(64, 500)])
        ex.behind = 1; assert not t.refresh()["held"]                          # the positions answer was from before, the orders answer from after
        ex.behind = 0; no("already closed", go, t, "/api/sell", side="UP", seen=62, share=1); assert flat()


def test_dragging_moves_one_take_profit():
    t = fresh(); go(t, "/api/buy", side="UP", total=20, seen=52); first = ex.net[SLUG]
    t.settings["tp"] = 20; go(t, "/api/buy", side="UP", total=10, seen=52); second = round(ex.net[SLUG] - first, 2); f = lambda q: round(q * 100)
    assert sorted(resting(t)) == [(62, f(first)), (72, f(second))]
    n0 = len(ex.posts); r = go(t, "/api/tp", side="UP", price=70, **{"from": 62}); assert "moved to 70" in r["text"] and len(ex.posts) == n0 + 1      # one order, and the other stays
    assert sorted(resting(t)) == [(70, f(first)), (72, f(second))]
    no("stayed at 70", go, t, "/api/tp", side="UP", price=50, **{"from": 70})                                                       # the price is there already: it would sell at once
    no("just changed", go, t, "/api/tp", side="UP", price=80, **{"from": 62}); no("from 1 to 99", go, t, "/api/tp", side="UP", price=100, **{"from": 70})
    assert sorted(resting(t)) == [(70, f(first)), (72, f(second))] and len(ex.posts) == n0 + 1
    ex.turn_away = ["/v1/orders"]; no("back at 70", go, t, "/api/tp", side="UP", price=80, **{"from": 70}); assert sorted(resting(t)) == [(70, f(first)), (72, f(second))]
    ex.fault = "drop"; no("didn't confirm", go, t, "/api/tp", side="UP", price=81, **{"from": 70}); left = sum(o["qty"] - o["cum"] for o in ex.orders.values() if o["state"] == "ORDER_STATE_NEW"); assert left <= ex.net[SLUG] + 1e-6, (left, ex.net)
    t = fresh(); go(t, "/api/buy", side="DOWN", total=20, seen=50); go(t, "/api/tp", side="DOWN", price=66, **{"from": 60}); assert ex.posts[-1]["price"]["value"] == "0.34"
    t = fresh(real=False); go(t, "/api/buy", side="UP", total=20, seen=52); go(t, "/api/tp", side="UP", price=66, **{"from": 62}); assert [o["price"] for o in t.refresh()["orders"]] == [66] and not ex.posts


def test_a_moved_take_profit_is_placed_once_when_the_next_check_fails():
    t = fresh(); go(t, "/api/buy", side="UP", total=20, seen=52); real = t.refresh; n0 = len(ex.posts)
    def bad(*a, **k):
        if len(ex.posts) > n0: raise u.Refused("no answer")
        return real(*a, **k)
    t.refresh = bad; assert "moved to 70" in go(t, "/api/tp", side="UP", price=70, **{"from": 62})["text"]; t.refresh = real
    assert len(ex.posts) == n0 + 1 and [p for p, _ in resting(t)] == [70]


def test_take_profit_filling_while_it_is_dragged_never_oversells():
    import threading
    for k in range(14):
        t = fresh(); go(t, "/api/buy", side="UP", total=20, seen=52); t.settings["tp"] = 20; go(t, "/api/buy", side="UP", total=10, seen=52); ex.delay = .01
        w = threading.Timer(k * .005, lambda: ex.set(SLUG, [(62, [7, 900][k % 2])], [(64, 500)])); w.start()
        try: go(t, "/api/tp", side="UP", price=66, **{"from": 62})
        except u.Refused as e: pass
        w.join(); ex.delay = 0; [sync(t) for _ in range(2)]; left = sum(q for _, q in resting(t)); assert 0 <= left <= round(ex.net[SLUG] * 100), (k, left, ex.net)
        ex.set(SLUG, [(98, 900)], [(99, 900)]); assert ex.net[SLUG] >= 0, (k, ex.net)


def test_buys_of_the_open_position():
    t = fresh(tp=False); t.coin["BTC"].append((time.time(), 90000.5)); go(t, "/api/buy", side="UP", total=20, seen=52); b = t.state()["held"][0]["buys"]
    assert len(b) == 1 and b[0]["price"] == 52 and b[0]["spot"] == 90000.5 and abs(b[0]["t"] - time.time()) < 2
    go(t, "/api/sell", side="UP", seen=50, share=1); t.coin["BTC"].clear(); go(t, "/api/buy", side="UP", total=5, seen=52); b = t.state()["held"][0]["buys"]; assert len(b) == 1 and b[0]["spot"] is None      # only the position held now
    go(t, "/api/buy", side="UP", total=5, seen=52); assert len(t.state()["held"][0]["buys"]) == 2


def test_finished_markets():
    t = fresh(real=False); asked = []; starts = t.last_starts(); assert len(starts) == 8 and starts[0] + 300 <= time.time() and not (starts[0] % 300)
    def finished(asset, minutes, s): asked.append(s); return {x: "UP" for x in s[1:]} if len(asked) == 1 else {x: "DOWN" if x == s[0] else "UP" for x in s}
    t.public = type("P", (), {"now": staticmethod(lambda: starts[0] + 300 + 20), "finished": staticmethod(finished)})(); t.pace.sent.clear()
    t.watch_finished(); assert [x["won"] for x in t.state()["finished"]] == [None] + ["UP"] * 7
    t.watch_finished(); assert len(asked) == 1; t.asked[("BTC", 5)] -= 9; t.watch_finished(); assert t.state()["finished"][0]["won"] == "DOWN"; t.asked[("BTC", 5)] -= 99; t.watch_finished(); assert len(asked) == 2      # all known, so it stops asking
    row = lambda name, price, closed=True: {"slug": name, "outcomePrices": price, "closed": closed}; p = u.Public.__new__(u.Public); names = []
    p.get = lambda url, **k: names.extend(k["slug"]) or {"markets": [row(k["slug"][0], '["0","1"]'), row(k["slug"][1], '["1","0"]'), row(k["slug"][2], '["0.4","0.6"]'), row(k["slug"][3], '["1","0"]', False), row("else", '["1","0"]'), {"slug": k["slug"][0]}]}
    assert p.finished("BTC", 5, starts[:4]) == {starts[0]: "DOWN", starts[1]: "UP"} and names[0].startswith("cpc-btc-updown-5m-20"); names.clear(); p.finished("ETH", 15, starts[:4]); assert names[0].startswith("cpceth-eth-updown-15m-")


def test_quiet_when_nothing_happens():
    t = fresh(); go(t, "/api/buy", side="UP", total=5, seen=52)
    for c in (40, 41, 42): go(t, "/api/buy", side="UP", total=5, kind="limit", limit=c)
    stop = in_background(t); time.sleep(1.6); ex.calls = []; time.sleep(6.2); stop()        # four resting orders
    print("     %.1f requests a second" % (len(ex.calls) / 6.2)); assert len(ex.calls) <= 9 and not [c for c in ex.calls if "/order/" in c[2]], ex.calls


def test_fast_in_and_out_stays_under_the_limit():
    for others, trip in ((0, .02), (8, .02), (5, .06)):
        t = fresh(); ex.delay, ex.limit, ex.others, ex.chatty = trip, 25, others, 12; stop = in_background(t); time.sleep(.5); ex.calls = []; slow = 0
        for _ in range(4):
            go(t, "/api/buy", side="UP", total=5, seen=52); time.sleep(.3)
            slow = max(slow, sent_after_quietly(lambda: go(t, "/api/sell", side="UP", seen=50, share=1))); assert flat(); time.sleep(.3)
        stop(); print("     busiest second %d requests, slowest sell left after %.0f ms" % (busiest(ex.calls), slow * 1e3))
        assert not ex.refused and busiest(ex.calls) <= 18 and slow < .15 + 3 * trip and not t.acct_error, (ex.refused, slow, t.acct_error); time.sleep(.3)


def sent_after_quietly(f):
    at = time.monotonic(); f(); return [c[0] for c in list(ex.calls) if c[2] == "/v1/orders"][-1] - at


def test_sell_goes_through_when_a_cancel_or_check_is_turned_away():
    for away in (["/cancel"], ["/open", "/positions"], ["/cancel", "/cancel"]):
        t = fresh(); go(t, "/api/buy", side="UP", total=20, seen=52); tp = [o for o in ex.orders.values() if o["state"] == "ORDER_STATE_NEW"][0]["id"]
        ex.turn_away = list(away); posts = len(ex.posts); r = go(t, "/api/sell", side="UP", seen=50, share=1)
        assert "Sold" in r["text"] and flat() and len(ex.posts) == posts + 1 and not ex.turn_away and ex.orders[tp]["state"] == "ORDER_STATE_CANCELED", r
    t = fresh(); go(t, "/api/buy", side="UP", total=20, seen=52); ex.turn_away = ["/" + tp for tp in [o["id"] for o in ex.orders.values()]]
    go(t, "/api/sell", side="UP", seen=50, share=1); assert flat()


def test_no_take_profit_comes_back_for_contracts_that_are_gone():
    """The sell goes through, but the account can't be read right after it or still shows the past."""
    real_place, real_get = ex.place, u.Real.positions
    for share, seen, trouble in ((1, 50, "away"), (.5, 50, "away"), (1, 50, "past"), (.5, 50, "past")):
        t = fresh(); go(t, "/api/buy", side="UP", total=20, seen=52); size, past = ex.net[SLUG], t.refresh()["held"]
        def place(body, *a, **k):
            r = real_place(body, *a, **k)
            if body.get("tif") != "TIME_IN_FORCE_GOOD_TILL_CANCEL" and trouble == "away": ex.turn_away = ["/open", "/positions"] * 4
            if body.get("tif") != "TIME_IN_FORCE_GOOD_TILL_CANCEL" and trouble == "past": u.Real.positions = lambda s, *a, **k: {x: dict(h) for x, h in past.items()}
            return r
        ex.place = place
        try: r = go(t, "/api/sell", side="UP", seen=seen, share=share)
        finally: ex.place, u.Real.positions = real_place, real_get; ex.turn_away = []
        time.sleep(1.2); t.pace.rest_until = 0
        left, waits = round(ex.net[SLUG] or 0, 2), round(sum(q for _, q in resting(t)) / 100, 2)
        assert "Sold" in r["text"] and waits == left and abs(left - size * (1 - share)) < .02, (share, trouble, left, waits, r)


def test_only_the_bitcoin_5_minute_market_and_older_trades_can_still_be_closed():
    t = fresh(); assert t.action("/api/pick", {"asset": "BTC", "minutes": 5}) == {} and t.market["slug"] == SLUG and (t.asset, t.minutes) == ("BTC", 5)
    for asset, minutes in (("ETH", 5), ("BTC", 15), ("XRP", 5), (None, None)): no("only trades the bitcoin 5 minute", t.action, "/api/pick", {"asset": asset, "minutes": minutes})
    old = "cpceth-eth-updown-15m-" + SLUG[-16:]; assert u.Trader.end_of(old) > time.time()
    no("only trades the bitcoin 5 minute market, so nothing was sent", t.action, "/api/buy", {"click": "x1", "mode": "real", "slug": old, "side": "UP", "total": 20, "seen": 52, "kind": "market"}); assert not ex.posts
    ex.books[old] = (BIDS, ASKS); ex.net[old], ex.cost[old] = 20, 10.4; t.refresh()                                       # bought with an older version
    end = time.time() + 5
    t.want()
    while not t.live(old) and time.time() < end: time.sleep(.05)
    assert t.live(old), "no live prices for the older trade"
    assert any(h["slug"] == old and h["bid"] == 50 for h in t.state()["held"])
    t.action("/api/tp", {"click": "x2", "mode": "real", "slug": old, "side": "UP", "price": 70}); assert [o["price"] for o in t.refresh()["orders"]] == [70]
    r = t.action("/api/sell", {"click": "x3", "mode": "real", "slug": old, "side": "UP", "seen": 50, "share": 1}); a = t.refresh(); assert "Sold" in r["text"] and not a["held"] and not a["orders"]


def test_an_order_turned_away_is_never_sent_again():
    t = fresh(); ex.turn_away = ["/v1/orders"]; no("nothing was bought", go, t, "/api/buy", side="UP", total=20, seen=52)
    time.sleep(.3); assert not ex.posts and len(ex.refused) == 1 and not t.unsure and not t.tracks["real"]
    at = time.monotonic(); go(t, "/api/buy", side="UP", total=20, seen=52); assert time.monotonic() - at > .6      # a new click waits out the one second stop
    ex.turn_away = ["/v1/orders"]; ex.refused = []; said = no("nothing was sold", go, t, "/api/sell", side="UP", seen=50, share=1)
    assert "take profit is back" in said and sum(c[2] == "/v1/orders" for c in ex.refused) == 1
    a = sync(t); h = a["held"][SLUG]["size"]; assert [o["size"] for o in a["orders"]] == [h]


def test_routine_checks_rest_after_the_limit_without_an_error():
    t = fresh(); t.looked_at -= 9; t.pace.sent.clear(); ex.turn_away = ["/open", "/balances", "/positions"]; t.watch_account(); assert ex.refused and not t.acct_error
    n0 = len(ex.calls); t.looked_at -= 9; t.pace.sent.clear(); t.watch_account(); assert len(ex.calls) == n0                                # resting
    t.pace.rest_until = 0; t.pace.sent.clear(); t.acct_at["real"] = (time.monotonic() - 30, t.orders_sent); t.looked_at -= 9; ex.turn_away = ["/open"]; t.watch_account(); assert "may be old" in t.acct_error
    t.pace.rest_until = 0; t.looked_at -= 9; t.pace.sent.clear(); t.watch_account(); assert t.acct_error is None


def test_pages_hear_every_change_at_once():
    import threading
    t = fresh(); time.sleep(.2); got, on = [], [True]
    w = threading.Thread(target=lambda: [got.append((time.monotonic(), d)) for d in t.updates(lambda: on[0])], daemon=True); w.start(); time.sleep(.3); took = []
    for p in (51, 52, 53, 54, 55, 56, 57, 58, 59, 60):
        at = time.monotonic(); ex.set(SLUG, [(p - 2, 500)], [(p, 500)]); end = at + 1
        while not (got[-1][1]["book"] and got[-1][1]["book"]["offers"][0][0] == p) and time.monotonic() < end: time.sleep(.001)
        took.append(time.monotonic() - at)
    print("     price change to page  %.0f ms, slowest %.0f ms" % (sum(took) / len(took) * 1e3, max(took) * 1e3)); assert max(took) < .15
    n0 = len(got); time.sleep(1.2); assert len(got) > n0; on[0] = False; assert mx.SECRET not in str(got[-1])


if __name__ == "__main__":
    want = sys.argv[1:]; bad = 0
    for k, f in list(globals().items()):
        if k.startswith("test_") and (not want or k in want):
            try: f(); print("ok  ", k)
            except Exception as e:
                import traceback; bad += 1; print("FAIL", k); traceback.print_exc()
    sys.exit(bool(bad))
