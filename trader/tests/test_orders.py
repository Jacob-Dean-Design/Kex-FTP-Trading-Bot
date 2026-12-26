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
        ex.books[SLUG] = (BIDS, ASKS); ex.quiet_fill = False; ex.fault = None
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
    for side, seen, bid, wire in (("UP", 52, 50, "0.48"), ("DOWN", 50, 48, "0.54")):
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
    t = fresh(); go(t, "/api/buy", side="UP", total=20, seen=52); ex.books[SLUG] = ([(30, 100)], ASKS)
    assert "back in place" in no("nothing was sold", go, t, "/api/sell", side="UP", seen=50, share=1)
    a = sync(t); assert [o["price"] for o in a["orders"]] == [62] and a["held"]


def test_sell_when_take_profit_already_filled():
    t = fresh(); go(t, "/api/buy", side="UP", total=20, seen=52)
    ex.set(SLUG, [(63, 500)], [(65, 500)]); time.sleep(.3)
    no("already sold", go, t, "/api/sell", side="UP", seen=63, share=1); assert ex.net[SLUG] == 0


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
    no("new market", go, t, "/api/buy", slug="old", side="UP", total=5, seen=52)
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


if __name__ == "__main__":
    want = sys.argv[1:]; bad = 0
    for k, f in list(globals().items()):
        if k.startswith("test_") and (not want or k in want):
            try: f(); print("ok  ", k)
            except Exception as e:
                import traceback; bad += 1; print("FAIL", k); traceback.print_exc()
    sys.exit(bool(bad))
