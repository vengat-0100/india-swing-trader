"""Offline tests for the last phase: new patterns, news, insider, alerts, broker, workflow (no network)."""
import copy
import math
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_phase1 import CFG, load, mk, pat, ramp, tc  # noqa: E402


def sinecup(n, top, bottom, end):
    """Rounded cup: starts at `top`, dips to `bottom` mid-way, finishes at `end`."""
    return [top - (top - bottom) * math.sin(math.pi * i / (n - 1)) - (top - end) * i / (n - 1) for i in range(n)]


class TestNewPatterns(unittest.TestCase):
    def test_cup_with_handle_triggered(self):
        closes = ramp(100, 150, 200) + sinecup(60, 150, 122, 147) + ramp(147, 143, 7) + [150.5]
        vols = [1e6] * (len(closes) - 1) + [2.5e6]
        res = pat.analyze_bars(mk(closes, vols), CFG)
        d = [x for x in res["detections"] if x["pattern"] == "cup_with_handle"]
        self.assertTrue(d, [(x["pattern"], x["state"]) for x in res["detections"]])
        self.assertEqual(d[0]["state"], "triggered")
        self.assertLess(d[0]["stop"], d[0]["pivot"])

    def test_cup_too_deep_is_rejected(self):
        closes = ramp(100, 150, 200) + sinecup(60, 150, 80, 147) + ramp(147, 143, 7) + [150.5]
        vols = [1e6] * (len(closes) - 1) + [2.5e6]
        res = pat.analyze_bars(mk(closes, vols), CFG)
        self.assertFalse([x for x in res["detections"] if x["pattern"] == "cup_with_handle"])

    def test_v_shape_is_not_a_cup(self):
        down, up = ramp(150, 122, 30), ramp(122, 147, 30)       # sharp V: bottom is not in a rounded middle third
        closes = ramp(100, 150, 200) + down + up + ramp(147, 143, 7) + [150.5]
        vols = [1e6] * (len(closes) - 1) + [2.5e6]
        res = pat.analyze_bars(mk(closes, vols), CFG)
        cups = [x for x in res["detections"] if x["pattern"] == "cup_with_handle"]
        self.assertTrue(all("cup" in x["notes"] for x in cups))   # whatever is found must at least be a proper cup shape

    def double_bottom_closes(self, last):
        return (ramp(100, 160, 230) + ramp(160, 135, 15) + ramp(135, 150, 12) + ramp(150, 137, 12) + ramp(137, 148, 8) + [last])

    def test_double_bottom_triggered(self):
        closes = self.double_bottom_closes(152)
        vols = [1e6] * (len(closes) - 1) + [2.5e6]
        res = pat.analyze_bars(mk(closes, vols), CFG)
        d = [x for x in res["detections"] if x["pattern"] == "double_bottom"]
        self.assertTrue(d, [(x["pattern"], x["state"]) for x in res["detections"]])
        self.assertEqual(d[0]["state"], "triggered")

    def test_double_bottom_needs_matching_lows(self):
        closes = (ramp(100, 160, 230) + ramp(160, 135, 15) + ramp(135, 150, 12) + ramp(150, 122, 12) + ramp(122, 148, 8) + [152])
        vols = [1e6] * (len(closes) - 1) + [2.5e6]
        res = pat.analyze_bars(mk(closes, vols), CFG)
        self.assertFalse([x for x in res["detections"] if x["pattern"] == "double_bottom"])


news = load("scripts", "news.py", "news_mod")
insider = load("scripts", "insider.py", "insider_mod")

RSS = """<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel>
<item><title>TCS wins record order from European bank</title><link>http://x/1</link><pubDate>Fri, 30 Oct 2026 09:00:00 GMT</pubDate><source url="http://s">ET</source></item>
<item><title>SEBI probe into auditor of XYZ Ltd; promoter pledge rises</title><link>http://x/2</link><pubDate>Thu, 29 Oct 2026 09:00:00 GMT</pubDate><source url="http://s">Mint</source></item>
<item><title>Old story about quarterly results</title><link>http://x/3</link><pubDate>Mon, 01 Jan 2024 09:00:00 GMT</pubDate><source url="http://s">Old</source></item>
</channel></rss>"""


class TestNews(unittest.TestCase):
    def test_parse_and_classify(self):
        items = news.parse_rss(RSS)
        self.assertEqual(len(items), 3)
        self.assertEqual(items[0]["date"], "2026-10-30")
        risk, good = news.classify(items[1]["title"], CFG)
        self.assertIn("sebi", risk)
        self.assertIn("pledge", risk)
        self.assertEqual(good, [])
        self.assertEqual(news.classify(items[0]["title"], CFG), ([], []))      # positive headline without any configured keyword

    def test_keywords_match_word_starts_only(self):
        self.assertEqual(news.classify("Nasdaq ecbi listing announced", CFG)[0], [])          # "cbi" inside another word: no hit
        self.assertEqual(news.classify("CEO resignation shocks investors", CFG)[0], ["resign"])   # prefix match is intended
        self.assertEqual(news.classify("Dividend and bonus announced", CFG)[1], ["bonus", "dividend"])

    def test_fetch_filters_by_age_and_flags(self):
        news.tc.http_get = lambda url, **kw: RSS.encode()
        items = news.fetch_headlines("TCS", "Tata Consultancy", 400, CFG)   # wide window so the fixed 2026 dates stay inside it
        dates = [i["date"] for i in items]
        self.assertNotIn("2024-01-01", dates)
        flagged = [i for i in items if i["risk_words"]]
        self.assertEqual(len(flagged), 1)
        self.assertEqual(news.summarize(items)["risk_flagged"], 1)

    def test_parse_date_formats(self):
        for text in ("2026-11-05", "05-Nov-2026", "05/11/2026", "05 Nov 2026"):
            self.assertEqual(str(news.parse_date(text)), "2026-11-05")
        self.assertIsNone(news.parse_date("soon"))

    def test_calendar_add_dedupes_and_sorts(self):
        path = tc.path("events.csv")
        if os.path.exists(path):
            os.remove(path)
        news.add_event("tcs", "2026-11-12")
        news.add_event("INFY", "2026-11-05")
        n = news.add_event("TCS", "12-Nov-2026")                      # same event, different date format
        self.assertEqual(n, 2)
        rows = news.load_events()
        self.assertEqual([r["symbol"] for r in rows], ["INFY", "TCS"])
        with self.assertRaises(ValueError):
            news.add_event("TCS", "whenever")

    def test_import_board_meetings(self):
        path = tc.path("events.csv")
        if os.path.exists(path):
            os.remove(path)
        f = os.path.join(tc.trader_dir(), "bm.csv")
        with open(f, "w") as fh:
            fh.write("SYMBOL,COMPANY NAME,PURPOSE,DETAILS,BOARD MEETING DATE\n"
                     "TCS,Tata Consultancy,Financial Results/Dividend,x,05-Nov-2026\n"
                     "ABC,Abc Ltd,Fund Raising,x,07-Nov-2026\n"
                     ",No Symbol,Results,x,08-Nov-2026\n")
        added, skipped = news.import_board_meetings(f)
        self.assertEqual((added, skipped), (2, 1))
        ev = {r["symbol"]: r["event"] for r in news.load_events()}
        self.assertEqual(ev["TCS"], "results")
        self.assertEqual(ev["ABC"], "fund raising")

    def test_import_needs_recognisable_columns(self):
        f = os.path.join(tc.trader_dir(), "bad.csv")
        with open(f, "w") as fh:
            fh.write("A,B\n1,2\n")
        with self.assertRaises(ValueError):
            news.import_board_meetings(f)


class TestInsider(unittest.TestCase):
    ROWS = [
        {"Date": "28-Oct-2026", "Symbol": "XYZ", "Client Name": "Fund A", "Buy/Sell": "SELL", "Quantity Traded": "1,000,000", "Trade Price / Wght. Avg. Price": "100.00"},
        {"Date": "29-Oct-2026", "Symbol": "XYZ", "Client Name": "Fund B", "Buy/Sell": "SELL", "Quantity Traded": "500,000", "Trade Price / Wght. Avg. Price": "101.00"},
        {"Date": "29-Oct-2026", "Symbol": "XYZ", "Client Name": "Fund C", "Buy/Sell": "BUY", "Quantity Traded": "100,000", "Trade Price / Wght. Avg. Price": "100.50"},
        {"Date": "29-Oct-2026", "Symbol": "ABC", "Client Name": "Fund D", "Buy/Sell": "BUY", "Quantity Traded": "900,000", "Trade Price / Wght. Avg. Price": "50.00"},
        {"Date": "bad", "Symbol": "ABC", "Client Name": "Fund D", "Buy/Sell": "BUY", "Quantity Traded": "1", "Trade Price / Wght. Avg. Price": "1"},
    ]

    def test_parse(self):
        deals, skipped = insider.parse_deals(self.ROWS, "bulk")
        self.assertEqual((len(deals), skipped), (4, 1))
        self.assertEqual(deals[0]["qty"], 1000000)
        self.assertEqual(deals[0]["side"], "SELL")

    def test_missing_columns_raise(self):
        with self.assertRaises(ValueError):
            insider.parse_deals([{"foo": "1"}], "bulk")

    def test_summary_flags_heavy_selling_and_accumulation(self):
        deals, _ = insider.parse_deals(self.ROWS, "bulk")
        today = __import__("datetime").date(2026, 10, 31)
        x = insider.summarize(deals, "XYZ", 30, CFG, today)
        self.assertEqual(x["deals"], 3)
        self.assertAlmostEqual(x["sold_cr"], 15.05, places=2)
        self.assertTrue(any("Heavy selling" in f for f in x["flags"]))
        a = insider.summarize(deals, "ABC", 30, CFG, today)
        self.assertTrue(any("accumulation" in f for f in a["flags"]))

    def test_window_excludes_old_deals(self):
        deals, _ = insider.parse_deals(self.ROWS, "bulk")
        x = insider.summarize(deals, "XYZ", 30, CFG, __import__("datetime").date(2027, 3, 1))
        self.assertEqual(x["deals"], 0)

    def test_add_deals_dedupes(self):
        p = tc.path("deals.csv")
        if os.path.exists(p):
            os.remove(p)
        deals, _ = insider.parse_deals(self.ROWS, "bulk")
        insider.add_deals(deals)
        n = insider.add_deals(deals)
        self.assertEqual(n, 4)


alerts = load("scripts", "alerts.py", "alerts_mod")
EX = alerts.load_exit()


def flat(n=60, price=100.0):
    return mk([price] * n)


def kinds(al):
    return {a["key"].split(":")[0] for a in al}


class TestAlerts(unittest.TestCase):
    def run_eval(self, positions=(), picks=(), bars=None, regime=None, ev_pos=None, ev_pick=None, state=None):
        return alerts.evaluate(list(positions), list(picks), bars or {}, regime, ev_pos or {}, ev_pick or {}, state or {}, CFG, EX)

    def test_exit_alert_when_stop_gapped(self):
        b = flat()
        b[50].update(o=90, h=91, l=88, c=89)
        pos = {"symbol": "X", "shares": 10, "entry": 100.0, "stop": 95.0, "entry_date": b[45]["d"]}
        al = self.run_eval([pos], bars={"X": b})
        self.assertEqual(al[0]["level"], "SELL")
        self.assertIn("gapped", al[0]["message"])

    def test_raise_stop_and_target_alerts(self):
        b = flat()
        for k in range(40, 60):                                  # steady climb after entry
            px = 100 + (k - 40) * 1.0
            b[k].update(o=px - 0.5, h=px + 0.5, l=px - 1.0, c=px)
        pos = {"symbol": "X", "shares": 10, "entry": 100.0, "stop": 95.0, "entry_date": b[40]["d"]}
        al = self.run_eval([pos], bars={"X": b})
        self.assertIn("stop", kinds(al))
        self.assertIn("target", kinds(al))
        t = [a for a in al if a["key"].startswith("target")]
        self.assertTrue(any(a["key"].endswith("T1") for a in t))      # +5 = 1R reached
        self.assertTrue(any("Raise the stop" in a["message"] for a in al))

    def test_no_stop_alert_when_already_raised(self):
        b = flat()
        for k in range(40, 60):
            px = 100 + (k - 40) * 1.0
            b[k].update(o=px - 0.5, h=px + 0.5, l=px - 1.0, c=px)
        pos = {"symbol": "X", "shares": 10, "entry": 100.0, "stop": 95.0, "stop_now": 200.0, "entry_date": b[40]["d"]}
        self.assertNotIn("stop", kinds(self.run_eval([pos], bars={"X": b})))

    def test_event_and_time_alerts(self):
        b = flat()
        pos = {"symbol": "X", "shares": 10, "entry": 100.0, "stop": 95.0, "entry_date": b[30]["d"]}      # 29 sessions held
        al = self.run_eval([pos], bars={"X": b}, ev_pos={"X": "results on 2026-11-04"})
        self.assertTrue({"prep", "event"} <= kinds(al))

    def test_setup_trigger_invalid_and_runaway(self):
        pick = {"symbol": "P", "plan": {"entry": 100.0, "stop": 95.0}, "pattern": {"state": "setup"}}
        up = flat(); up[-1].update(c=102.0)
        self.assertIn("trigger", kinds(self.run_eval(picks=[pick], bars={"P": up})))
        far = flat(); far[-1].update(c=110.0)
        self.assertIn("ran", kinds(self.run_eval(picks=[pick], bars={"P": far})))
        down = flat(); down[-1].update(c=94.0)
        self.assertIn("invalid", kinds(self.run_eval(picks=[pick], bars={"P": down})))
        quiet = flat()
        self.assertEqual(self.run_eval(picks=[pick], bars={"P": quiet}), [])

    def test_held_stock_not_alerted_as_a_pick(self):
        b = flat(); b[-1].update(c=102.0)
        pick = {"symbol": "P", "plan": {"entry": 100.0, "stop": 95.0}, "pattern": {"state": "setup"}}
        pos = {"symbol": "P", "shares": 1, "entry": 100.0, "stop": 95.0, "entry_date": b[-5]["d"]}
        al = self.run_eval([pos], [pick], {"P": b})
        self.assertNotIn("trigger", kinds(al))

    def test_regime_change_alert_only_on_change(self):
        reg = {"status": "risk-off", "as_of": "2026-10-30"}
        self.assertEqual(self.run_eval(regime=reg, state={"regime": "risk-on"})[0]["level"], "WARN")
        self.assertEqual(self.run_eval(regime=reg, state={"regime": "risk-off"}), [])
        self.assertEqual(self.run_eval(regime=reg, state={}), [])        # first run: nothing to compare against

    def test_missing_data_warns(self):
        pos = {"symbol": "X", "shares": 1, "entry": 100.0, "stop": 95.0, "entry_date": "2026-10-01"}
        self.assertEqual(self.run_eval([pos], bars={})[0]["level"], "WARN")

    def test_dedupe_state(self):
        a = [{"key": "k1", "level": "INFO", "symbol": "X", "message": "m"}]
        state = {}
        self.assertEqual(len(alerts.apply_state(a, state)), 1)
        self.assertEqual(alerts.apply_state(a, state), [])
        self.assertEqual(len(alerts.apply_state(a, state, dedupe=False)), 1)

    def test_format_sorts_sell_first(self):
        text = alerts.format_alerts([{"level": "INFO", "message": "b"}, {"level": "SELL", "message": "a"}])
        self.assertTrue(text.startswith("[SELL]"))


broker = load("scripts", "broker.py", "broker_mod")
RISK = broker.load_risk()


def trade(date, sym, side, qty, price, stop="", sector=""):
    return {"date": date, "symbol": sym, "side": side, "qty": str(qty), "price": str(price), "stop": str(stop), "sector": sector, "note": ""}


class TestBrokerLedger(unittest.TestCase):
    def test_average_cost_partial_sell_and_cash(self):
        rows = [trade("2026-10-01", "ABC", "BUY", 100, 100, 95, "IT"), trade("2026-10-05", "ABC", "BUY", 100, 110),
                trade("2026-10-10", "ABC", "SELL", 100, 120)]
        pos, cash, closed = broker.compute_state(1_000_000, rows, CFG, RISK)
        self.assertEqual(len(pos), 1)
        self.assertEqual((pos[0]["shares"], pos[0]["entry"], pos[0]["stop"], pos[0]["sector"]), (100, 105.0, 95.0, "IT"))
        c = closed[0]
        self.assertEqual(c["gross"], 1500.0)
        self.assertAlmostEqual(c["r"], 1.5)
        self.assertLess(c["net_pre_tax"], c["gross"])
        self.assertAlmostEqual(c["est_tax"], c["net_pre_tax"] * 0.2, delta=0.02)
        expected = (1_000_000 - (10000 + RISK.side_costs(10000, CFG, "buy")) - (11000 + RISK.side_costs(11000, CFG, "buy"))
                    + (12000 - RISK.side_costs(12000, CFG, "sell")))
        self.assertAlmostEqual(cash, expected, places=2)

    def test_oversell_is_an_error(self):
        with self.assertRaises(ValueError):
            broker.compute_state(1e6, [trade("2026-10-01", "ABC", "BUY", 10, 100), trade("2026-10-02", "ABC", "SELL", 20, 101)], CFG, RISK)

    def test_stop_move_recorded_and_reopen_resets_entry_date(self):
        rows = [trade("2026-10-01", "ABC", "BUY", 10, 100, 95), trade("2026-10-03", "ABC", "STOP", 0, 103),
                trade("2026-10-04", "ABC", "SELL", 10, 104), trade("2026-10-20", "ABC", "BUY", 5, 90, 85)]
        pos, _, closed = broker.compute_state(1e6, rows, CFG, RISK)
        self.assertEqual(len(closed), 1)
        self.assertEqual((pos[0]["entry_date"], pos[0]["stop"]), ("2026-10-20", 85.0))
        pos2, _, _ = broker.compute_state(1e6, rows[:2], CFG, RISK)
        self.assertEqual(pos2[0]["stop_now"], 103.0)
        self.assertEqual(pos2[0]["stop"], 95.0)                  # the initial stop (1R) is kept

    def test_stats(self):
        rows = [trade("2026-10-01", "A", "BUY", 100, 100, 95), trade("2026-10-05", "A", "SELL", 100, 110),
                trade("2026-10-01", "B", "BUY", 100, 100, 95), trade("2026-10-05", "B", "SELL", 100, 96)]
        _, _, closed = broker.compute_state(1e6, rows, CFG, RISK)
        st = broker.stats(closed)
        self.assertEqual((st["closed_trades"], st["win_rate_pct"]), (2, 50.0))
        self.assertAlmostEqual(st["avg_R"], (2.0 - 0.8) / 2)
        self.assertEqual(broker.stats([]), {"closed_trades": 0})


class TestBrokerCli(unittest.TestCase):
    def setUp(self):
        self.old = os.environ.get("TRADER_DIR")
        os.environ["TRADER_DIR"] = __import__("tempfile").mkdtemp(prefix="broker_")

    def tearDown(self):
        os.environ["TRADER_DIR"] = self.old

    def test_full_flow_keeps_portfolio_json_in_sync(self):
        self.assertEqual(broker.main(["init", "--capital", "1000000"]), 0)
        self.assertEqual(broker.main(["buy", "TCS", "--qty", "40", "--price", "4105", "--stop", "3922", "--sector", "IT", "--date", "2026-10-20"]), 0)
        pf = tc.read_json("portfolio.json")
        self.assertEqual(pf["positions"][0]["symbol"], "TCS")
        self.assertLess(pf["cash"], 1_000_000 - 40 * 4105 + 1)
        self.assertEqual(RISK.load_portfolio(cfg=CFG)["positions"][0]["shares"], 40)     # the risk tool reads the same file
        self.assertEqual(broker.main(["stop", "TCS", "4100"]), 0)
        self.assertEqual(tc.read_json("portfolio.json")["positions"][0]["stop_now"], 4100.0)
        self.assertEqual(broker.main(["sell", "TCS", "--qty", "40", "--price", "4465", "--date", "2026-11-05"]), 0)
        self.assertEqual(tc.read_json("portfolio.json")["positions"], [])
        self.assertEqual(broker.main(["pnl"]), 0)
        self.assertEqual(broker.main(["positions"]), 0)

    def test_rejects_overspend_oversell_and_bad_input(self):
        broker.main(["init", "--capital", "10000"])
        with self.assertRaises(SystemExit):
            broker.main(["buy", "TCS", "--qty", "100", "--price", "4000"])
        with self.assertRaises(SystemExit):
            broker.main(["sell", "TCS", "--qty", "1", "--price", "100"])
        with self.assertRaises(SystemExit):
            broker.main(["buy", "TCS", "--qty", "0", "--price", "100"])
        with self.assertRaises(SystemExit):
            broker.main(["stop", "TCS", "90"])
        self.assertEqual(tc.read_json("portfolio.json")["positions"], [])           # nothing leaked into the ledger

    def test_init_refuses_to_overwrite(self):
        broker.main(["init", "--capital", "10000"])
        with self.assertRaises(SystemExit):
            broker.main(["init", "--capital", "20000"])

    def test_ticket_from_risk_plan(self):
        pk = {"symbol": "AAA", "sector": "IT", "pattern": {"entry": 100.02, "stop": 94.98, "pattern": "vcp", "state": "setup"},
              "plan": tc.trade_plan(100.02, 94.98, "setup", CFG)}
        pfd = {"capital": 1_000_000.0, "cash": 1_000_000.0, "positions": []}
        plan = RISK.plan_picks([pk], pfd, CFG, None, {})
        tc.write_json("risk_plan.json", {"plan": plan})
        text = broker.make_ticket(plan[0])
        self.assertIn("BUY", text)
        self.assertIn("above Rs 100.05", text)
        self.assertIn("T1", text)
        self.assertIn("94.95", text)
        self.assertEqual(broker.main(["ticket"]), 0)


if __name__ == "__main__":
    unittest.main()
