"""Phase 7: NSE MCP data source - protocol client, parsers, source switching, circuit breaker. Uses a local fake MCP server."""
import datetime
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
os.environ["NO_PROXY"] = "127.0.0.1,localhost"
os.environ["no_proxy"] = "127.0.0.1,localhost"
import trader_common as tc  # noqa: E402
import nse_mcp  # noqa: E402


def weekdays_back(n, end):
    out, d = [], end
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d -= datetime.timedelta(days=1)
    return sorted(out)


class Fake(BaseHTTPRequestHandler):
    sse = False
    split_at = None      # ISO date: from here on the series is divided by split_factor (unadjusted split/bonus)
    split_factor = 2.0
    actions = []         # rows returned by get_corporate_actions
    fail_actions = False
    calls = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        Fake.calls.append(body.get("method"))
        if "id" not in body:
            self.send_response(202)
            self.end_headers()
            return
        m, p = body["method"], body.get("params") or {}
        if m == "initialize":
            res = {"protocolVersion": "2025-03-26", "capabilities": {}, "serverInfo": {"name": "fake"}}
        elif m == "tools/list":
            res = {"tools": [{"name": "get_stock_history", "inputSchema": {"properties": {"symbol": {}, "endDate": {}}, "required": ["symbol"]}},
                             {"name": "get_corporate_actions", "inputSchema": {"properties": {"symbol": {}, "from_date": {}, "to_date": {}}, "required": ["symbol"]}}]}
        elif m == "tools/call" and p["name"] == "get_corporate_actions":
            if Fake.fail_actions:
                res = {"content": [{"type": "text", "text": "upstream error"}], "isError": True}
            else:
                res = {"content": [{"type": "text", "text": json.dumps({"symbol": p["arguments"]["symbol"], "actions": Fake.actions})}]}
        elif m == "tools/call" and p["name"] == "get_stock_history":
            end = datetime.date.fromisoformat(p["arguments"]["endDate"])
            days = [d for d in weekdays_back(65, end)]
            rows = []
            for d in days:
                base = 100.0 + (d - datetime.date(2020, 1, 1)).days * 0.01
                if Fake.split_at and d.isoformat() >= Fake.split_at:
                    base /= Fake.split_factor
                rows.append({"Date": d.strftime("%d-%b-%Y"), "Open": base, "High": base * 1.01, "Low": base * 0.99,
                             "Close": "%.2f" % base, "Volume": "1,500,000"})
            nxt = (days[0] - datetime.timedelta(days=1)).isoformat()
            res = {"content": [{"type": "text", "text": json.dumps({"symbol": p["arguments"]["symbol"], "data": rows, "next_end_date": nxt})}]}
        else:
            res = {"content": [{"type": "text", "text": "boom"}], "isError": True}
        payload = json.dumps({"jsonrpc": "2.0", "id": body["id"], "result": res})
        self.send_response(200)
        self.send_header("Mcp-Session-Id", "abc")
        if Fake.sse:
            data = ("event: message\ndata: %s\n\n" % payload).encode()
            self.send_header("Content-Type", "text/event-stream")
        else:
            data = payload.encode()
            self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class McpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = HTTPServer(("127.0.0.1", 0), Fake)
        cls.url = "http://127.0.0.1:%d/mcp" % cls.srv.server_port
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def setUp(self):
        Fake.sse, Fake.split_at, Fake.split_factor, Fake.actions, Fake.fail_actions, Fake.calls = False, None, 2.0, [], False, []
        nse_mcp._clients.clear()
        self.tmp = tempfile.mkdtemp()
        os.environ["TRADER_DIR"] = self.tmp
        with open(os.path.join(self.tmp, "config.json"), "w") as f:
            json.dump({"nse_mcp": {"bhavcopy_url": self.url, "live_url": self.url}}, f)
        tc._mcp_state.update({"fails": 0, "down_until": 0.0})
        for k in ("nse_mcp", "yahoo", "mcp_failed"):
            tc.SOURCE_STATS[k] = 0

    def test_history_json_pages_back(self):
        b = nse_mcp.history("RELIANCE", "6mo", tc.load_config())
        self.assertGreater(len(b), 110)                      # several 3-month pages stitched together
        self.assertEqual([x["d"] for x in b], sorted({x["d"] for x in b}))
        self.assertEqual(b[0]["v"], 1500000.0)
        self.assertEqual(Fake.calls.count("initialize"), 1)  # one session reused

    def test_history_sse_reply(self):
        Fake.sse = True
        b = nse_mcp.history("TCS", "1mo", tc.load_config())
        self.assertTrue(b and b[-1]["c"] > 0)

    def test_unadjusted_split_is_refused(self):
        Fake.split_at = (tc.now_ist().date() - datetime.timedelta(days=20)).isoformat()
        with self.assertRaises(nse_mcp.McpDataError):
            nse_mcp.history("SPLITCO", "1mo", tc.load_config())

    def test_parser_rejects_garbage(self):
        with self.assertRaises(nse_mcp.McpDataError):
            nse_mcp.parse_bars({"message": "no data"})
        with self.assertRaises(nse_mcp.McpDataError):
            nse_mcp.parse_bars([{"foo": 1, "bar": 2}])

    def test_parser_flexible_columns_and_dates(self):
        rows = [{"TIMESTAMP": "2026-11-06", "OPEN_PRICE": "10", "HIGH_PRICE": "11", "LOW_PRICE": "9", "CLOSE_PRICE": "10.5", "TTL_TRD_QNTY": "1,000"},
                {"TIMESTAMP": "2026-11-09", "OPEN_PRICE": "10.5", "HIGH_PRICE": "12", "LOW_PRICE": "10", "CLOSE_PRICE": "11", "TTL_TRD_QNTY": "2,000"}]
        b = nse_mcp.parse_bars({"result": {"rows": rows}})
        self.assertEqual([x["c"] for x in b], [10.5, 11.0])
        self.assertEqual(b[1]["v"], 2000.0)

    def test_tool_error_is_mcp_error(self):
        with self.assertRaises(nse_mcp.McpError):
            nse_mcp.client(self.url).call("nope")

    def test_quote_parser(self):
        self.assertEqual(nse_mcp.parse_quote({"data": {"lastPrice": "1,234.5"}})["price"], 1234.5)
        with self.assertRaises(nse_mcp.McpDataError):
            nse_mcp.parse_quote({"data": {"x": 1}})

    def test_dispatch_auto_topup_uses_mcp_and_full_uses_yahoo(self):
        yahoo_calls = []
        orig = tc._download_yahoo
        tc._download_yahoo = lambda s, r: yahoo_calls.append((s, r)) or [{"d": "2026-01-01", "o": 1, "h": 1, "l": 1, "c": 1, "v": 1}]
        try:
            tc._download("RELIANCE", "1mo")
            self.assertEqual(yahoo_calls, [])
            self.assertEqual(tc.SOURCE_STATS["nse_mcp"], 1)
            tc._download("RELIANCE", "2y")
            self.assertEqual(yahoo_calls, [("RELIANCE", "2y")])
            tc._download("^NSEI", "1mo")                      # indices always Yahoo
            self.assertEqual(len(yahoo_calls), 2)
        finally:
            tc._download_yahoo = orig

    def test_fallback_to_yahoo_on_split_refusal(self):
        Fake.split_at = (tc.now_ist().date() - datetime.timedelta(days=20)).isoformat()
        orig = tc._download_yahoo
        tc._download_yahoo = lambda s, r: [{"d": "2026-01-01", "o": 1, "h": 1, "l": 1, "c": 1, "v": 1}]
        try:
            self.assertEqual(tc._download("SPLITCO", "1mo")[0]["d"], "2026-01-01")
            self.assertEqual(tc.SOURCE_STATS["yahoo"], 1)
        finally:
            tc._download_yahoo = orig

    def test_circuit_breaker_pauses_dead_server(self):
        with open(os.path.join(self.tmp, "config.json"), "w") as f:
            json.dump({"nse_mcp": {"bhavcopy_url": "http://127.0.0.1:9/mcp"}}, f)   # nothing listens
        orig = tc._download_yahoo
        tc._download_yahoo = lambda s, r: [{"d": "2026-01-01", "o": 1, "h": 1, "l": 1, "c": 1, "v": 1}]
        try:
            for _ in range(5):
                tc._download("RELIANCE", "1mo")
            self.assertEqual(tc.SOURCE_STATS["mcp_failed"], 3)    # tried 3 times, then paused
            self.assertEqual(tc.SOURCE_STATS["yahoo"], 5)
        finally:
            tc._download_yahoo = orig

    # ---- Step 2: split / bonus adjustment ----
    def _ex(self, days_ago=20):
        return tc.now_ist().date() - datetime.timedelta(days=days_ago)

    def test_split_with_action_is_adjusted(self):
        ex = self._ex()
        Fake.split_at, Fake.split_factor = ex.isoformat(), 5.0
        Fake.actions = [{"Symbol": "X", "Purpose": "Face Value Split (Sub-Division) - From Rs 10/- Per Share To Rs 2/- Per Share", "Ex-Date": ex.strftime("%d-%b-%Y")}]
        b = nse_mcp.history("X", "1mo", tc.load_config())
        self.assertLess(max(abs(y["c"] / x["c"] - 1) for x, y in zip(b, b[1:])), 0.05)     # no jump left
        pre = [x for x in b if x["d"] < ex.isoformat()]
        self.assertTrue(pre and pre[0]["v"] > 1500000 * 4.9)                                # volume scaled up x5

    def test_bonus_1_to_4_is_adjusted_even_though_below_the_jump_threshold(self):
        ex = self._ex()
        Fake.split_at, Fake.split_factor = ex.isoformat(), 1.25      # -20%: invisible to the gap check
        Fake.actions = [{"Symbol": "X", "Purpose": "Bonus 1:4", "Ex-Date": ex.isoformat()}]
        b = nse_mcp.history("X", "1mo", tc.load_config())
        self.assertLess(max(abs(y["c"] / x["c"] - 1) for x, y in zip(b, b[1:])), 0.05)

    def test_small_bonus_without_action_is_caught_by_requiring_actions(self):
        Fake.fail_actions = True
        with self.assertRaises(nse_mcp.McpDataError):
            nse_mcp.history("X", "1mo", tc.load_config())

    def test_unparseable_split_is_refused(self):
        ex = self._ex()
        Fake.split_at = ex.isoformat()
        Fake.actions = [{"Symbol": "X", "Purpose": "Split of equity shares", "Ex-Date": ex.isoformat()}]
        with self.assertRaises(nse_mcp.McpDataError):
            nse_mcp.history("X", "1mo", tc.load_config())

    def test_demerger_in_window_is_refused(self):
        Fake.actions = [{"Symbol": "X", "Purpose": "Demerger - Scheme of Arrangement", "Ex-Date": self._ex().isoformat()}]
        with self.assertRaises(nse_mcp.McpDataError):
            nse_mcp.history("X", "1mo", tc.load_config())

    def test_dividends_and_old_actions_are_ignored(self):
        Fake.actions = [{"Symbol": "X", "Purpose": "Dividend - Rs 5 Per Share", "Ex-Date": self._ex().isoformat()},
                        {"Symbol": "X", "Purpose": "Bonus 1:1", "Ex-Date": "2015-01-01"}]
        b = nse_mcp.history("X", "1mo", tc.load_config())
        self.assertTrue(b)

    def test_events_factor_parses_real_nse_split_wording(self):
        import events as ev
        self.assertEqual(ev.action_factor("Face Value Split (Sub-Division) - From Rs 10/- Per Share To Rs 2/- Per Share"), 5.0)
        self.assertEqual(ev.action_factor("Face Value Split - From Re 1/- Per Share To Re 0.50 Per Share"), 2.0)
        self.assertEqual(ev.action_factor("Bonus 1:1"), 2.0)

    def test_action_parser_reads_flexible_columns(self):
        acts = nse_mcp.parse_actions({"data": [{"SYMBOL": "A", "PURPOSE": "Bonus 2:1", "EX-DATE": "05-Nov-2026"},
                                                {"SYMBOL": "B", "PURPOSE": "Interim Dividend", "EX-DATE": "05-Nov-2026"}]})
        self.assertEqual(len(acts), 1)
        self.assertEqual((acts[0]["kind"], acts[0]["factor"], acts[0]["date"]), ("bonus", 3.0, "2026-11-05"))

    def test_yahoo_only_mode_never_touches_mcp(self):
        with open(os.path.join(self.tmp, "config.json"), "w") as f:
            json.dump({"data_source": "yahoo", "nse_mcp": {"bhavcopy_url": self.url}}, f)
        orig = tc._download_yahoo
        tc._download_yahoo = lambda s, r: [{"d": "2026-01-01", "o": 1, "h": 1, "l": 1, "c": 1, "v": 1}]
        try:
            tc._download("RELIANCE", "1mo")
            self.assertEqual(Fake.calls, [])
        finally:
            tc._download_yahoo = orig


if __name__ == "__main__":
    unittest.main()
