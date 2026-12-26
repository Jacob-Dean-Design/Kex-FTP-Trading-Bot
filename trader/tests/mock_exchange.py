"""A stand-in for api.polymarket.us, so every order path can be tested without a real order.
It checks signatures and answers in the shapes Polymarket's package describes."""
import asyncio, base64, json, threading, time, uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from nacl.signing import SigningKey
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

SEED = SigningKey.generate()
KEY, SECRET = "test-key-id", base64.b64encode(bytes(SEED)).decode()


def signed(h, method, path):
    try:
        assert h["X-PM-Access-Key"] == KEY and abs(time.time() * 1000 - int(h["X-PM-Timestamp"])) < 30000
        SEED.verify_key.verify((h["X-PM-Timestamp"] + method + path).encode(), base64.b64decode(h["X-PM-Signature"]))
        return True
    except Exception:
        return False


class Exchange:
    def __init__(self, port):
        self.lock = threading.RLock()
        self.cash, self.net, self.cost, self.orders, self.posts = 500.0, {}, {}, {}, []
        self.books, self.quiet_fill, self.fault = {}, False, None
        self.ws_send = True
        self.tell_fees, self.behind = True, 0                # say what fees were charged; account reads that still show the past
        self.delay, self.calls, self.news = 0.0, [], 0       # one trip in seconds, what was asked and when, account changes
        self.limit, self.refused, self.others = 0, [], 0     # most requests in any second (0: no limit), what was refused, other programs' requests a second
        self.turn_away = []                                  # path endings to refuse once each, as if the limit was reached
        self.chatty = 0                                      # more account messages after each change, 0.1 seconds apart
        ex = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a): pass

            def out(self, code, d):
                b = json.dumps(d).encode()
                self.send_response(code); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)

            def go(self, method):
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
                path = self.path.split("?")[0]
                time.sleep(ex.delay / 2); ex.calls.append((time.monotonic(), method, path))
                away = next((x for x in ex.turn_away if path.endswith(x)), None)
                if away: ex.turn_away.remove(away)
                if away or ex.over():
                    ex.refused.append((time.monotonic(), method, path))
                    return self.out(429, {"code": 8, "message": "rate limit exceeded"})
                if not signed(self.headers, method, path):
                    return self.out(401, {"message": "bad signature"})
                if path == "/v1/orders":
                    ex.posts.append(body)
                    if ex.fault == "drop":           # takes the order, then hangs up without answering
                        ex.fault = None; ex.place(body); self.close_connection = True; self.connection.close(); return
                    if ex.fault == "500":
                        ex.fault = None; return self.out(500, {"message": "oops"})
                    if ex.fault == "400":
                        ex.fault = None; return self.out(400, {"message": "insufficient funds"})
                with ex.lock:
                    answer = ex.route(method, path, body)
                    ex.news += method == "POST"
                time.sleep(ex.delay / 2); self.out(*answer)

            def do_GET(self): self.go("GET")
            def do_POST(self): self.go("POST")

        self.http = ThreadingHTTPServer(("127.0.0.1", port), H)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        threading.Thread(target=lambda: asyncio.run(self.stream(port + 1)), daemon=True).start()

    def over(self):
        """More than the limit in the last second, refused ones and other programs' included."""
        now = time.monotonic()
        return bool(self.limit) and sum(t > now - 1 for t, *_ in self.calls[-200:]) + self.others > self.limit

    async def stream(self, port):
        def check(c, req):
            if req.path not in ("/v1/ws/markets", "/v1/ws/private") or not signed(req.headers, "GET", req.path):
                return c.respond(401, "no")

        async def private(ws):
            seen = self.news
            for _ in range(3): assert json.loads(await ws.recv())["subscribe"]["subscriptionType"].startswith("SUBSCRIPTION_TYPE_")
            await ws.send('{"heartbeat": {}}')
            await ws.send(json.dumps({"requestId": "account-order", "orderSubscriptionSnapshot": {"orders": [], "eof": True}}))
            more = []
            while True:
                if self.news != seen:
                    seen = self.news; await ws.send(json.dumps({"requestId": "account-order", "orderSubscriptionUpdate": {"execution": {}}}))
                    more = [time.monotonic() + (i + 1) / 10 for i in range(self.chatty)]
                if more and time.monotonic() > more[0]:
                    more.pop(0); await ws.send(json.dumps({"requestId": "account-position", "positionSubscription": {}}))
                await asyncio.sleep(0.005)

        async def run(ws):
            if ws.request.path == "/v1/ws/private":
                try: return await private(ws)
                except ConnectionClosed: return
            last = {}
            slugs = set()
            async def read():
                async for m in ws:
                    m = json.loads(m)
                    if "subscribe" in m:
                        assert m["subscribe"]["subscriptionType"] == "SUBSCRIPTION_TYPE_MARKET_DATA"
                        slugs.update(m["subscribe"]["marketSlugs"])
            t = asyncio.create_task(read())
            while not t.done():
                for s in list(slugs):
                    if s in self.books and self.ws_send and (last.get(s) != self.books[s] or time.monotonic() - last.get(s + "t", 0) > 0.1):
                        last[s], last[s + "t"] = self.books[s], time.monotonic()
                        await ws.send(json.dumps({"requestId": "x", "marketData": {"marketSlug": s, "state": "MARKET_STATE_OPEN", **self.wire(s)}}))
                await asyncio.sleep(0.005)
        async with serve(run, "127.0.0.1", port, process_request=check):
            await asyncio.Future()

    def wire(self, slug):
        f = lambda rows: [{"px": {"value": "%.4f" % (p / 100), "currency": "USD"}, "qty": "%.4f" % q} for p, q in rows]
        return {"bids": f(self.books[slug][0]), "offers": f(self.books[slug][1]),
                "transactTime": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()) + ".123456789Z"}

    def show(self, o):
        amt = lambda c: {"value": "%.4f" % (c / 100), "currency": "USD"}
        return {"id": o["id"], "marketSlug": o["slug"], "intent": o["intent"], "price": amt(o["price"]), "quantity": o["qty"],
                "cumQuantity": o["cum"], "leavesQuantity": o["qty"] - o["cum"], "state": o["state"],
                "avgPx": amt(o["val"] / o["cum"]) if o["cum"] else None,
                **({"commissionNotionalTotalCollected": {"value": "%.2f" % round(o["fee"], 2), "currency": "USD"}} if self.tell_fees else {})}

    def place(self, b):
        yes = float(b["price"]["value"]) * 100
        o = {"id": uuid.uuid4().hex, "slug": b["marketSlug"], "intent": b["intent"], "price": yes, "qty": b["quantity"], "cum": 0.0, "val": 0.0, "fee": 0.0,
             "state": "ORDER_STATE_NEW"}
        self.orders[o["id"]] = o
        runs = self.match(o, True)
        if o["state"] != "ORDER_STATE_FILLED" and b["tif"].endswith("IMMEDIATE_OR_CANCEL"):
            o["state"] = "ORDER_STATE_CANCELED"; runs.append({"type": "EXECUTION_TYPE_CANCELED", "order": self.show(o)})
        return {"id": o["id"], "executions": runs if b.get("synchronousExecution") and not self.quiet_fill else []}

    def match(self, o, taker=False):
        # In Up terms, buying Up and selling Down lift offers; the other two hit bids.
        lifts = o["intent"] in ("ORDER_INTENT_BUY_LONG", "ORDER_INTENT_SELL_SHORT")
        bids, offers = self.books[o["slug"]]
        runs = []
        for p, q in list(offers if lifts else bids):
            if o["cum"] >= o["qty"] - 1e-9 or (p > o["price"] + 1e-6 if lifts else p < o["price"] - 1e-6): break
            got = round(min(q, o["qty"] - o["cum"]), 2)
            o["cum"] = round(o["cum"] + got, 2); o["val"] += got * p
            net = self.net.get(o["slug"], 0); own = p if "LONG" in o["intent"] else 100 - p
            self.net[o["slug"]] = round(net + (got if lifts else -got), 2)
            buy = "BUY" in o["intent"]
            was = round(o["fee"], 2); o["fee"] += 0.0695 * got * p / 100 * (1 - p / 100) if taker else 0
            self.cash -= (1 if buy else -1) * got * own / 100 + round(o["fee"], 2) - was
            c = self.cost.get(o["slug"], 0)
            self.cost[o["slug"]] = c + got * own / 100 if buy else c * (1 - got / abs(net) if net else 0)
            full = o["cum"] >= o["qty"] - 1e-9
            o["state"] = "ORDER_STATE_FILLED" if full else "ORDER_STATE_PARTIALLY_FILLED"
            runs.append({"type": "EXECUTION_TYPE_FILL" if full else "EXECUTION_TYPE_PARTIAL_FILL", "lastShares": "%.4f" % got,
                         "lastPx": {"value": "%.4f" % (p / 100), "currency": "USD"}, "order": self.show(o)})
        return runs

    def set(self, slug, bids, offers):
        with self.lock:
            self.books[slug] = (bids, offers)
            for o in self.orders.values():
                if o["slug"] == slug and o["state"] in ("ORDER_STATE_NEW", "ORDER_STATE_PARTIALLY_FILLED"):
                    self.news += bool(self.match(o))

    def route(self, method, path, b):
        live = ("ORDER_STATE_NEW", "ORDER_STATE_PARTIALLY_FILLED")
        if path == "/v1/orders": return 200, self.place(b)
        if path == "/v1/account/balances": return 200, {"balances": [{"buyingPower": self.cash, "currentBalance": self.cash}]}
        if path == "/v1/portfolio/positions":
            if self.behind: self.behind -= 1; return 200, self.past
            self.past = {"eof": True, "positions": {s: {"netPosition": str(round(n)), "netPositionDecimal": "%.4f" % n,
                         "cost": {"value": "%.4f" % self.cost[s], "currency": "USD"}} for s, n in self.net.items() if n}}
            return 200, self.past
        if path == "/v1/orders/open": return 200, {"orders": [self.show(o) for o in self.orders.values() if o["state"] in live]}
        parts = path.split("/")
        o = self.orders.get(parts[3]) if parts[2] == "order" else None
        if not o: return 404, {"message": "not found"}
        if method == "GET": return 200, {"order": self.show(o)}
        if o["state"] in live: o["state"] = "ORDER_STATE_CANCELED"
        return 200, {}
