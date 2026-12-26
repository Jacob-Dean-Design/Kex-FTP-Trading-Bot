"""Run:  python tests/test_website.py   Checks what other websites, and the KEX-FTP website, can do. Never contacts Polymarket US."""
import json, threading, urllib.request, urllib.error
import test_orders as o
u, ex = o.u, o.ex
t = o.fresh()
srv = u.ThreadingHTTPServer(("127.0.0.1", 0), None); port = srv.server_address[1]
srv.RequestHandlerClass = u.handler(t, port); threading.Thread(target=srv.serve_forever, daemon=True).start()
n = 0


def call(path, body=None, origin=u.SITE, method=None, **h):
    head = {"Content-Type": "application/json", **({"Origin": origin} if origin else {}), **h}
    q = urllib.request.Request("http://127.0.0.1:%d%s" % (port, path), None if body is None else json.dumps(body).encode(), head, method=method)
    try: r = urllib.request.urlopen(q)
    except urllib.error.HTTPError as e: r = e
    raw = r.read()
    return r.status, json.loads(raw) if raw[:1] == b"{" else raw, r.headers


def buy(total=5, origin=u.SITE, **h):
    global n; n += 1
    return call("/api/buy", {"click": "w%d" % n, "mode": t.mode, "slug": o.SLUG, "side": "UP", "total": total, "seen": 52, **h.pop("d", {})}, origin, **h)


mine = "http://127.0.0.1:%d" % port
c, d, h = call("/api/state"); assert c == 403 and d["allow"] is False and h["Access-Control-Allow-Origin"] == u.SITE        # off until allowed
assert buy()[0] == 403 and not ex.posts
assert call("/api/settings", {"site": True})[0] == 403 and not t.settings["site"]                                             # it can't allow itself
assert call("/api/settings", {"site": True}, mine)[0] == 200 and t.settings["site"]
for bad in ("https://evil.example", "null", "https://jacob-dean-design.github.io.evil.example", "http://jacob-dean-design.github.io", "http://127.0.0.1:1", None):
    c, _, h = buy(origin=bad); assert c == 403 and not h["Access-Control-Allow-Origin"], bad
    if bad: assert call("/api/state", origin=bad)[0] == 403 and call("/api/buy", None, bad, "OPTIONS")[0] == 403
assert call("/api/state", origin=None, **{"Sec-Fetch-Site": "cross-site"})[0] == 403
assert buy(Host="evil.example:%d" % port)[0] == 403 and buy(**{"Content-Type": "text/plain"})[0] == 403 and not ex.posts
c, _, h = call("/api/buy", None, u.SITE, "OPTIONS"); assert c == 204 and h["Access-Control-Allow-Origin"] == u.SITE
for bad in ("https://evil.example", "null"): assert call("/api/live", origin=bad)[0] == 403
live = urllib.request.urlopen(urllib.request.Request(mine + "/api/live", headers={"Origin": u.SITE})); first = json.loads(live.readline()); assert first["mode"] == "real" and "history" in first and live.headers["Access-Control-Allow-Origin"] == u.SITE
call("/api/settings", {"site": False}, mine); end = o.time.time() + 4
while live.readline() and o.time.time() < end: pass
assert o.time.time() < end and call("/api/live")[0] == 403; call("/api/settings", {"site": True}, mine)                                   # turning the website off ends it
for path, body in (("/api/mode", {"mode": "real", "agree": True}), ("/api/key", {"key_id": "x", "secret": "y"}), ("/api/forget", {}), ("/api/settings", {"max_order": 9999}), ("/api/settings", {"tp": 5, "site_day": 9999})):
    assert call(path, body)[0] == 400, path
assert t.settings["max_order"] == 100 and t.settings["site_day"] == 200 and call("/")[0] == 404
assert u.DATA and o.mx.SECRET not in json.dumps(call("/api/state")[1])
assert buy(d={"kind": "limit", "limit": 50})[0] == 400 and buy(101)[0] == 400 and not ex.posts
c, d, _ = buy(); assert c == 200 and d["text"].startswith("Bought") and len(ex.posts) == 2, d                                  # the buy and its take profit
assert t.site_spent["real"]["sum"] == 5
goal = {"mode": "real", "slug": o.SLUG, "side": "UP", "price": 70}
for bad in ("https://evil.example", "null", None): assert call("/api/tp", {"click": "e", **goal}, bad)[0] == 403 and len(ex.posts) == 2, bad   # only the KEX-FTP website may
assert call("/api/tp", {"click": "l1", **goal})[0] == 200 and ex.posts[-1]["price"]["value"] == "0.70"
c, d, _ = call("/api/sell", {"click": "s1", "mode": "real", "slug": o.SLUG, "side": "UP", "seen": 50, "share": 1}); assert c == 200 and "Sold" in d["text"], d
assert call("/api/settings", {"tp_on": False, "tp": 7})[0] == 200 and t.settings["tp"] == 7
call("/api/settings", {"site_day": 12}, mine); assert buy()[0] == 200; c, d, _ = buy(); assert c == 400 and "daily limit" in d["error"], d
sent = len(ex.posts); assert buy(total=float("nan"))[0] == 400 and len(ex.posts) == sent and t.site_spent["real"]["sum"] == 10
assert call("/api/buy", {"click": "own", "mode": "real", "slug": o.SLUG, "side": "UP", "total": 5, "seen": 52}, mine)[0] == 200    # the app's own page isn't counted
c, page, h = call("/", origin=None, **{"Sec-Fetch-Site": "none"}); assert c == 200 and h["X-Frame-Options"] == "DENY" and "frame-ancestors 'none'" in h["Content-Security-Policy"]
assert b'sandbox="allow-scripts"' in page                                                                                     # the chart runs sealed off
c, page, h = call("/chart", origin=None, **{"Sec-Fetch-Site": "same-origin"}); assert c == 200 and b"KEX-FTP" in page and "sandbox allow-scripts;" in h["Content-Security-Policy"] + ";" and "127.0.0.1" not in h["Content-Security-Policy"]
assert call("/chart", origin="https://evil.example")[0] == 403
# Drawings: kept for both pages, newest wins, and nothing but lines and zones gets in.
import time
now = time.time() * 1000; mark = {"t": now, "btc": [{"k": "s", "a": 90000}, {"k": "r", "a": 91000.5, "b": 91200}], "eth": [], "sol": []}
for bad in ("https://evil.example", "null", None): assert call("/api/marks", mark, bad)[0] == 403 and not t.marks.get("btc"), bad
assert call("/api/marks", mark)[0] == 200 and call("/api/state")[1]["marks"]["btc"] == mark["btc"] and u.read_json(u.DATA / "marks.json", {})["btc"] == mark["btc"]
assert call("/api/marks", {**mark, "t": now - 5, "btc": []}, mine)[0] == 200 and t.marks["btc"] == mark["btc"]                  # older
for bad in ({"t": now * 2}, {"t": "x"}, {}, {"btc": [{"k": "<b>", "a": 1}]}, {"btc": [{"k": "s"}]}, {"btc": [{"k": "s", "a": -1}]}, {"btc": [{"k": "s", "a": float("nan")}]}, {"btc": [{"k": "s", "a": 1}] * 31}, {"btc": "zz"}):
    assert call("/api/marks", {**mark, "t": now + 9, **bad} if bad else {})[0] == 400 and t.marks["btc"] == mark["btc"], bad
assert call("/api/marks", {**mark, "t": now + 9, "btc": [], "note": "x" * 50}, mine)[0] == 200 and t.marks["btc"] == [] and "note" not in t.marks
print("ok   website checks")
