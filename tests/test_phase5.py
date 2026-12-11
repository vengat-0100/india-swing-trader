"""Offline tests for the combined bundle: India helpers, exit policies, monitor, report, autopilot, dispatcher, doctor."""
import copy
import datetime
import os
import random
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_phase1 import CFG, load, mk, ramp, scan, tc  # noqa: E402
from test_phase2 import bt  # noqa: E402

india = load("scripts", "india.py", "india_mod")
ex = load("scripts", "exits.py", "exits_mod")
mon = load("scripts", "monitor.py", "monitor_mod")
rep = load("scripts", "report.py", "report_mod")
wf = load("scripts", "workflow.py", "workflow_mod")
swing = load("scripts", "swing.py", "swing_mod")
doctor = load("scripts", "doctor.py", "doctor_mod")


class IsolatedDir(unittest.TestCase):
    def setUp(self):
        self.old = os.environ.get("TRADER_DIR")
        os.environ["TRADER_DIR"] = tempfile.mkdtemp(prefix="p5_")

    def tearDown(self):
        os.environ["TRADER_DIR"] = self.old


class TestIndiaHelpers(IsolatedDir):
    def test_indian_number_format(self):
        cases = {0: "0", 999: "999", 1000: "1,000", 12345: "12,345", 123456: "1,23,456", 1234567: "12,34,567", 123456789: "12,34,56,789", -2500000: "-25,00,000"}
        for n, text in cases.items():
            self.assertEqual(india.inr(n), text)
        self.assertEqual(india.inr(1234.5, 2), "1,234.50")
        self.assertEqual(india.crore(25_000_000), "2.50 Cr")
        self.assertEqual(india.crore(450_000), "4.50 L")

    def test_sessions_skip_weekends_and_holidays(self):
        fri = datetime.date(2026, 10, 30)
        self.assertEqual(india.add_sessions(fri, 1), datetime.date(2026, 11, 2))
        hol = {datetime.date(2026, 11, 2)}
        self.assertEqual(india.add_sessions(fri, 1, hol), datetime.date(2026, 11, 3))
        self.assertFalse(india.is_session(datetime.date(2026, 11, 1), set()))        # Sunday

    def test_holiday_import_roundtrip(self):
        f = os.path.join(tc.trader_dir(), "h.csv")
        with open(f, "w") as fh:
            fh.write("Date,Day,Description\n05-Nov-2026,Thu,Gurunanak Jayanti\n2026-12-25,Fri,Christmas\nbad,x,y\n")
        new, total = india.import_holidays(f)
        self.assertEqual((new, total), (2, 2))
        self.assertIn(datetime.date(2026, 12, 25), india.load_holidays())
        self.assertEqual(ex.add_sessions(datetime.date(2026, 11, 4), 1), datetime.date(2026, 11, 6))   # 5 Nov skipped

    def test_surveillance_import_replaces_one_list_only(self):
        f = os.path.join(tc.trader_dir(), "asm.csv")
        with open(f, "w") as fh:
            fh.write("Symbol,Stage\nabc,I\nXYZ,II\n")
        india.import_surveillance(f, "ASM")
        with open(f, "w") as fh:
            fh.write("SYMBOL\nGSMCO\n")
        india.import_surveillance(f, "GSM")
        with open(f, "w") as fh:
            fh.write("Symbol\nNEWASM\n")
        india.import_surveillance(f, "ASM")                                           # replaces the ASM list, keeps GSM
        surv = india.load_surveillance()
        self.assertEqual(set(surv), {"NEWASM", "GSMCO"})
        self.assertIn("surveillance", india.surveillance_block("GSMCO", surv, CFG))
        self.assertIsNone(india.surveillance_block("RELIANCE", surv, CFG))

    def test_circuit_detection(self):
        bars = mk([100.0] * 80)
        self.assertEqual(india.circuit_days(bars), 0)
        for k in (70, 75):                                         # two upper-circuit style days: +5% closing at the high
            prev = bars[k - 1]["c"]
            bars[k].update(o=prev, h=prev * 1.05, l=prev, c=prev * 1.05)
            bars[k + 1].update(o=bars[k]["c"], h=bars[k]["c"] * 1.005, l=bars[k]["c"] * 0.995, c=bars[k]["c"])
        self.assertEqual(india.circuit_days(bars), 2)
        calm = mk([100 * (1 + 0.003 * (i % 3)) for i in range(80)])
        self.assertEqual(india.circuit_days(calm), 0)
        locked = mk([100.0] * 80)
        locked[78].update(o=103, h=103, l=103, c=103)               # no-range day after a 3% move
        self.assertEqual(india.circuit_days(locked), 1)

    def test_results_seasons(self):
        self.assertEqual(india.results_season(datetime.date(2026, 10, 31)), "Q2 results season")
        self.assertEqual(india.results_season(datetime.date(2026, 5, 20)), "Q4 / annual results season")
        self.assertIsNone(india.results_season(datetime.date(2026, 12, 15)))
        self.assertIsNone(india.results_season(datetime.date(2026, 9, 1)))

    def test_known_result_dates_only_future(self):
        with open(tc.path("events.csv"), "w") as fh:
            fh.write("symbol,date,event\nTCS,2026-11-12,results\nOLD,2026-01-01,results\n")
        got = india.known_result_dates(datetime.date(2026, 10, 31))
        self.assertEqual(got, {"TCS": "2026-11-12"})

    BHAV = ("SYMBOL, SERIES, DATE1, PREV_CLOSE, TTL_TRD_QNTY, DELIV_QTY, DELIV_PER\n"
            "TCS, EQ, 28-Oct-2026, 100, 1000000, 600000, 60.00\n"
            "TCS, BE, 28-Oct-2026, 100, 10, 5, 50.00\n"
            "INFY, EQ, 28-Oct-2026, 100, 500000, -, -\n")

    def test_bhavcopy_and_delivery_summary(self):
        rows = india.parse_bhavcopy(self.BHAV)
        self.assertEqual(len(rows), 1)                             # BE series and the '-' delivery row are skipped
        self.assertEqual(rows[0]["deliv_pct"], 60.0)
        hist = [{"date": "2026-10-%02d" % (d + 1), "symbol": "TCS", "deliv_pct": str(40 + (d % 3)), "traded_qty": "1"} for d in range(20)]
        hist.append({"date": "2026-10-30", "symbol": "TCS", "deliv_pct": "62", "traded_qty": "1"})
        s = india.delivery_summary("TCS", hist)
        self.assertTrue(s["elevated"])
        self.assertIsNone(india.delivery_summary("NOPE", hist))
        india.add_delivery(rows)
        self.assertEqual(india.add_delivery(rows), 1)              # deduplicated


class TestScanIndiaIntegration(IsolatedDir):
    def universe(self):
        n = 260
        uni = [{"symbol": s, "name": s, "sector": s} for s in ("A", "B", "C", "D", "E", "F", "G", "H", "I", "J", "K", "L")]
        bars = {u["symbol"]: mk(ramp(100, 140 + 6 * i, n), [2e6] * n) for i, u in enumerate(uni)}
        return uni, bars

    def test_circuit_prone_and_surveillance_stocks_are_excluded_but_reported(self):
        uni, bars = self.universe()
        top = bars["L"]
        for k in (200, 230):
            prev = top[k - 1]["c"]
            top[k].update(o=prev, h=prev * 1.1, l=prev, c=prev * 1.1)
        res = scan.run_scan(uni, bars, CFG, {"K": {"ASM"}})
        syms = [m["symbol"] for m in res["candidates"]]
        self.assertNotIn("L", syms)
        self.assertNotIn("K", syms)
        reasons = {e["symbol"]: e["reason"] for e in res["excluded"]}
        self.assertIn("circuit", reasons["L"])
        self.assertIn("ASM", reasons["K"])

    def pick_inputs(self, n=1):
        cands = [{"symbol": "A", "sector": "IT", "name": "A", "rs_pct": 90, "close": 100, "pct_from_high": -1}]
        fj = {"results": {"A": {"score": 80, "verdict": "PASS", "earnings_score": 50, "flags": []}}}
        pj = {"results": {"A": {"best": {"pattern": "vcp", "state": "setup", "entry": 100.0, "stop": 95.0, "quality": 70}}}}
        return {"candidates": cands}, fj, pj

    def test_unknown_results_date_in_season_is_flagged(self):
        s, f, p = self.pick_inputs()
        out = scan.build_shortlist(s, f, p, {"status": "risk-on"}, CFG, known_dates={}, season="Q2 results season")
        self.assertTrue(out["picks"][0]["results_date_unknown"])
        self.assertTrue(any("no known results date" in n for n in out["notes"]))
        out2 = scan.build_shortlist(s, f, p, {"status": "risk-on"}, CFG, known_dates={"A": "2026-11-10"}, season="Q2 results season")
        self.assertFalse(out2["picks"][0]["results_date_unknown"])
        self.assertEqual(out2["picks"][0]["results_date"], "2026-11-10")
        out3 = scan.build_shortlist(s, f, p, {"status": "risk-on"}, CFG, known_dates={}, season=None)
        self.assertFalse(out3["picks"][0]["results_date_unknown"])

    def test_shortlist_records_whether_fundamentals_were_checked(self):
        s, f, p = self.pick_inputs()
        self.assertTrue(scan.build_shortlist(s, f, p, {"status": "risk-on"}, CFG)["fundamentals_checked"])
        self.assertFalse(scan.build_shortlist(s, None, p, {"status": "risk-on"}, CFG, skip_fund=True)["fundamentals_checked"])


def walk(seed, n=330):
    rnd = random.Random(seed)
    c, out = 100.0, []
    for _ in range(n):
        c *= 1 + rnd.gauss(0.0005, 0.015)
        out.append(c)
    return out


class TestExitPolicies(unittest.TestCase):
    def flat(self, n=60):
        return mk([100.0] * n)

    def test_policy_lookup(self):
        self.assertEqual(ex.get_policy(CFG)[0], "trail")
        self.assertEqual(ex.get_policy({}, "thirds")[0], "thirds")
        with self.assertRaises(ValueError):
            ex.get_policy({}, "yolo")
        for name, pol in ex.POLICIES.items():
            self.assertLessEqual(sum(f for _, f in pol["partials"]), 1.0 + 1e-9, name)

    def test_replay_partial_at_target_then_stopped_out(self):
        b = self.flat()
        b[12].update(o=104, h=111, l=103, c=106)          # touches +2R (entry 100, risk 5 -> 110)
        b[14].update(o=100, h=101, l=96, c=97)            # later falls through the trailed stop
        pol = ex.POLICIES["partial_half"]
        r = ex.replay(b, 10, 100.0, 95.0, 2.0, 3.0, 40, pol["partials"], pol["breakeven_r"])
        self.assertEqual(len(r["partials"]), 1)
        self.assertEqual(r["partials"][0]["price"], 110.0)
        self.assertEqual(r["status"], "STOPPED")
        self.assertGreater(r["realised_r"], 0.5 * 2.0 - 1.0)  # half banked at +2R beats the plain stop-out

    def test_gap_above_target_fills_at_the_open(self):
        b = self.flat()
        b[12].update(o=115, h=116, l=114, c=115)
        r = ex.replay(b, 10, 100.0, 95.0, 2.0, 3.0, 40, [(2.0, 0.5)], None)
        self.assertEqual(r["partials"][0]["price"], 115.0)

    def test_thirds_policy_finishes_at_third_target(self):
        b = self.flat()
        b[12].update(o=101, h=116, l=100.5, c=115)        # one session touches T1, T2 and T3 (105, 110, 115) without gapping past them
        pol = ex.POLICIES["thirds"]
        r = ex.replay(b, 10, 100.0, 95.0, 2.0, 3.0, 40, pol["partials"], pol["breakeven_r"])
        self.assertEqual(r["status"], "TARGETS_DONE")
        self.assertAlmostEqual(r["realised_r"], (1 + 2 + 3) / 3.0, places=3)

    def test_breakeven_raises_the_stop(self):
        b = self.flat(30)
        b[12].update(o=104, h=107, l=103, c=106)          # a close at +1.2R
        for k in range(13, 30):
            b[k].update(o=106, h=106.2, l=105.8, c=106)
        r = ex.replay(b, 10, 100.0, 95.0, 2.5, 3.0, 40, [], 1.0)
        self.assertGreaterEqual(r["stop"], 100.0)
        r0 = ex.replay(b, 10, 100.0, 95.0, 2.5, 3.0, 40, [], None)
        self.assertLess(r0["stop"], 100.0)

    def test_replay_matches_backtest_for_every_policy(self):
        base = copy.deepcopy(CFG["backtest"])
        base.update(min_rs_percentile=0, min_pattern_quality=0, use_regime=False, slippage_pct_per_side=0.0, cost_pct_round_trip=0.0)
        compared = 0
        for name, pol in ex.POLICIES.items():
            p = dict(base, policy=name)
            for seed in range(25):
                bars = mk(walk(seed))
                series = {"X": bt.Series(bars)}
                dates = series["X"].d
                entry = bars[251]["o"]
                stop = entry - 4.0
                sig = {"di": 250, "date": dates[250], "sym": "X", "rs_pct": 90, "pattern": "vcp", "quality": 80, "pivot": 1e9,
                       "stop": stop, "atr": 2.0, "fwd20": None, "bench_fwd20": None}
                trades, _ = bt.simulate([sig], series, dates, None, p)
                if not trades:
                    continue
                t = trades[0]
                r = ex.replay(bars, 251, entry, stop, 2.0, p["trail_atr"], p["hold_days"], pol["partials"], pol["breakeven_r"])
                if r["status"] == "OPEN":
                    self.assertEqual(t["reason"], "end_of_data")
                    continue
                self.assertEqual(t["exit_date"], r["date"], (name, seed))
                self.assertAlmostEqual(t["r"], r["realised_r"], delta=0.03, msg=(name, seed))
                compared += 1
        self.assertGreater(compared, 100)

    def held_after_target(self, n=60):
        """A position that hit +2R in session 45 and then holds above its breakeven stop."""
        b = self.flat(n)
        b[45].update(o=104, h=111, l=103, c=106)
        for k in range(46, n):
            b[k].update(o=106, h=106.3, l=105.7, c=106)
        return b

    def test_review_suggests_exact_partial_sale_and_respects_what_was_sold(self):
        b = self.held_after_target()
        pos = {"symbol": "X", "shares": 300, "bought_shares": 300, "entry": 100.0, "stop": 95.0, "entry_date": b[40]["d"]}
        cfg = copy.deepcopy(CFG)
        cfg["exit"]["policy"] = "partial_third"
        r = ex.review_position(pos, b, cfg)
        self.assertEqual((r["action"], r["sell_shares"]), ("SELL_PARTIAL", 100))
        self.assertIn("100 share", r["note"])
        done = dict(pos, shares=200)                       # a third already sold: nothing more is owed
        self.assertEqual(ex.review_position(done, b, cfg)["action"], "HOLD")
        self.assertEqual(ex.review_position(pos, b, CFG)["action"], "HOLD")      # baseline policy never asks for partials

    def test_backtest_partials_record_pieces_and_total_r(self):
        base = copy.deepcopy(CFG["backtest"])
        base.update(min_rs_percentile=0, min_pattern_quality=0, use_regime=False, slippage_pct_per_side=0.0, cost_pct_round_trip=0.0, policy="thirds")
        bars = mk([100.0] * 330)
        for k, px in enumerate([104, 109, 114, 119], start=251):
            bars[k].update(o=px - 1, h=px + 1, l=px - 2, c=px)
        bars[251].update(o=100.0, l=99.8)                      # entry exactly 100 -> risk 5 -> targets 105 / 110 / 115
        series = {"X": bt.Series(bars)}
        dates = series["X"].d
        sig = {"di": 250, "date": dates[250], "sym": "X", "rs_pct": 90, "pattern": "vcp", "quality": 80, "pivot": 1e9, "stop": 95.0,
               "atr": 2.0, "fwd20": None, "bench_fwd20": None}
        trades, _ = bt.simulate([sig], series, dates, None, base)
        t = trades[0]
        self.assertEqual(t["partials"], 3)
        self.assertEqual(t["reason"], "targets")
        self.assertAlmostEqual(t["r"], 2.0, delta=0.05)        # a third each at +1R, +2R, +3R


class TestMonitor(IsolatedDir):
    def climbing(self, n=60, start=40):
        b = mk([100.0] * n)
        for k in range(start, n):
            px = 100 + (k - start) * 0.5
            b[k].update(o=px - 0.3, h=px + 0.4, l=px - 0.6, c=px)
        return b

    def pos(self, b, **kw):
        d = {"symbol": "X", "shares": 90, "bought_shares": 90, "entry": 100.0, "stop": 95.0, "entry_date": b[40]["d"], "sector": "IT"}
        d.update(kw)
        return d

    def test_quiet_winner_just_raises_the_stop(self):
        b = self.climbing()
        r = mon.analyze_position(self.pos(b), b, CFG, {})
        self.assertEqual(r["action"], "HOLD")
        self.assertEqual(r["flags"], [])
        self.assertIn("Raise your stop", r["todo"])
        self.assertIn("targets_ahead", r["next_levels"])

    def test_two_caution_flags_turn_hold_into_reduce_review(self):
        b = self.climbing()
        ctx = {"regime": {"status": "risk-off"}, "news": {"X": {"flagged": [{"title": "SEBI probe into promoters"}]}}}
        r = mon.analyze_position(self.pos(b), b, CFG, ctx)
        self.assertEqual(r["action"], "REDUCE_REVIEW")
        self.assertEqual(r["sell_shares"], 30)
        self.assertEqual(r["rules_action"], "HOLD")
        self.assertIn("advisory", r["todo"])
        one = mon.analyze_position(self.pos(b), b, CFG, {"regime": {"status": "risk-off"}})
        self.assertEqual(one["action"], "HOLD")                      # a single flag is only a warning
        self.assertEqual(len(one["flags"]), 1)

    def test_rule_exit_is_never_downgraded_by_flags(self):
        b = mk([100.0] * 60)
        b[50].update(o=90, h=91, l=88, c=89)
        r = mon.analyze_position(self.pos(b, entry_date=b[45]["d"]), b, CFG, {"regime": {"status": "risk-on"}})
        self.assertEqual(r["action"], "EXIT")
        self.assertIn("Sell all", r["todo"])

    def test_price_flags(self):
        b = self.climbing()
        for k in (-3, -2, -1):                                       # three lower closes, last one a heavy-volume weak close
            b[k].update(c=b[k - 1]["c"] - 1.0, o=b[k - 1]["c"], h=b[k - 1]["c"] + 0.1, l=b[k - 1]["c"] - 1.2)
        b[-1]["v"] = 4e6
        r = mon.analyze_position(self.pos(b), b, CFG, {})
        text = " | ".join(r["flags"])
        self.assertIn("three lower closes", text)
        self.assertIn("heavy-volume down day", text)

    def test_giveback_flag(self):
        b = self.climbing()
        for k in range(50, 60):
            b[k].update(c=112.0 if k < 55 else 103.0, o=110, h=113 if k < 55 else 105, l=108 if k < 55 else 102)
        r = mon.analyze_position(self.pos(b, entry_date=b[40]["d"]), b, CFG, {})
        self.assertTrue(any("gave back" in f for f in r["flags"]), r["flags"])

    def test_partial_policy_flows_through_to_the_monitor(self):
        b = mk([100.0] * 60)
        b[45].update(o=104, h=111, l=103, c=106)
        for k in range(46, 60):
            b[k].update(o=106, h=106.3, l=105.7, c=106)
        cfg = copy.deepcopy(CFG)
        cfg["exit"]["policy"] = "partial_third"
        r = mon.analyze_position(self.pos(b, shares=300, bought_shares=300), b, cfg, {})
        self.assertEqual((r["action"], r["sell_shares"]), ("SELL_PARTIAL", 100))
        self.assertIn("Sell 100 share", r["todo"])

    def test_cli_with_no_positions_is_not_an_error(self):
        self.assertEqual(mon.cmd_run(None, CFG), 0)
        self.assertEqual(tc.read_json("monitor.json")["positions"], [])

    def test_summary_counts(self):
        s = mon.summarize([{"action": "HOLD", "unrealised": 100.0}, {"action": "EXIT", "unrealised": -50.0}, {"action": "HOLD"}])
        self.assertEqual(s["by_action"], {"HOLD": 2, "EXIT": 1})
        self.assertEqual(s["unrealised_total"], 50.0)


class TestReport(IsolatedDir):
    def seed(self, regime="risk-on", vetted=True, picks=True, monitor=None):
        tc.write_json("regime.json", {"status": regime})
        tc.write_json("scan.json", {"breadth_above_200dma_pct": 58, "generated": "2026-10-31T17:00:00", "excluded": []})
        pl = tc.trade_plan(4103.02, 3921.98, "setup", CFG)
        pk = {"symbol": "TCS", "sector": "IT", "composite": 82.0, "plan": pl, "pattern": {"pattern": "vcp", "state": "setup"},
              "fundamental_flags": [], "results_date": "2026-11-12", "results_date_unknown": False, "delivery": {"latest_pct": 61, "elevated": True}}
        tc.write_json("shortlist.json", {"picks": [pk] if picks else [], "notes": [], "fundamentals_checked": vetted})
        tc.write_json("risk_plan.json", {"portfolio": {"capital": 1000000}, "plan": [
            {"symbol": "TCS", "verdict": "GO", "shares": 55, "position_value": 225000, "risk_rs": 9955, "reasons": [], "warnings": []}]})
        tc.write_json("news.json", {"results": {"TCS": {"flagged": [{"title": "<script>alert(1)</script> SEBI probe"}]}}})
        if monitor is not None:
            tc.write_json("monitor.json", {"positions": monitor})

    def test_buy_list_has_everything_the_user_asked_for(self):
        self.seed()
        d = rep.build_data()
        b = d["buys"][0]
        self.assertEqual((b["symbol"], b["verdict"], b["shares"]), ("TCS", "GO", 55))
        md = rep.render_md(d)
        for needle in ("Entry", "Stop loss", "T1", "T2", "T3", "When to sell", "Time exit", "trail", "Do this now", "55 shares"):
            self.assertIn(needle, md)
        self.assertIn("1 candidate(s) cleared every check", d["verdict"])
        self.assertEqual(d["todo"][0][0], "BUY")
        self.assertIn("only if it trades above", d["todo"][0][1])

    def test_risk_off_means_no_buy_instructions(self):
        self.seed(regime="risk-off")
        d = rep.build_data()
        self.assertEqual(d["tone"], "bad")
        self.assertFalse([t for t in d["todo"] if t[0] == "BUY"])

    def test_unvetted_list_is_a_watchlist_not_a_buy_list(self):
        self.seed(vetted=False)
        d = rep.build_data()
        self.assertIn("WATCHLIST ONLY", d["verdict"])
        self.assertFalse([t for t in d["todo"] if t[0] == "BUY"])

    def test_holdings_actions_come_first_and_ordered(self):
        mon_rows = [{"symbol": "AAA", "action": "HOLD", "todo": "Raise your stop to Rs 120.00 (now 110.00)."},
                    {"symbol": "BBB", "action": "REDUCE_REVIEW", "todo": "Consider selling about 30 share(s)."},
                    {"symbol": "CCC", "action": "EXIT", "todo": "Sell all 50 shares at the next open."}]
        self.seed(monitor=mon_rows)
        kinds = [k for k, _, _ in rep.build_data()["todo"]]
        self.assertEqual(kinds[:3], ["SELL", "REVIEW", "STOP"])
        self.assertEqual(kinds[-1], "BUY")

    def test_html_is_escaped_and_written(self):
        self.seed(monitor=[{"symbol": "X", "action": "HOLD", "todo": "<b>bold</b> & more", "flags": ["<i>x</i>"]}])
        d = rep.write_report()
        page = open(tc.path("report.html"), encoding="utf-8").read()
        self.assertNotIn("<script>", page)                       # a hostile headline never becomes markup
        self.assertNotIn("<b>bold</b>", page)
        self.assertIn("&lt;b&gt;bold&lt;/b&gt; &amp; more", page)
        self.assertIn("SEBI probe", page)
        self.assertIn("viewport", page)
        self.assertTrue(os.path.exists(tc.path("report.md")))
        self.assertIn("Rs 2,25,000", page)                      # Indian digit grouping

    def test_empty_directory_does_not_crash(self):
        d = rep.build_data()
        self.assertIn("No shortlist", d["verdict"])
        self.assertIn("Nothing to do", rep.render_md(d))
        self.assertTrue(rep.render_html(d))

    def test_notes_and_failed_steps_are_shown(self):
        self.seed()
        tc.write_json("run_log.json", {"mode": "weekly", "steps": [{"name": "scan", "status": "FAILED (exit code 1)", "seconds": 3.2, "tail": ["boom"]}]})
        page = rep.render_html(rep.build_data())
        self.assertIn("FAILED", page)
        self.assertIn("boom", page)


class TestAutopilot(IsolatedDir):
    class R:
        def __init__(self, rc=0):
            self.returncode, self.tail = rc, ["ok"]

    def names(self, steps):
        return [s["name"] for s in steps]

    def test_weekly_order(self):
        self.assertEqual(self.names(wf.build_plan("weekly")), ["universe", "holidays", "regime", "scan", "freshness", "track update", "fundamentals fetch", "fundamentals",
                                                              "fundamentals status", "results dates", "patterns", "shortlist", "time machine", "news", "deals",
                                                              "insider check", "delivery", "funds", "risk plan", "track log", "monitor", "alerts"])

    def test_every_step_maps_to_a_real_command(self):
        for mode in ("weekly", "daily"):
            for st in wf.build_plan(mode):
                mod, _ = swing.resolve(st["argv"])
                self.assertTrue(os.path.exists(os.path.join(os.path.dirname(wf.__file__), mod + ".py")), st["argv"])

    def test_missing_fundamentals_gives_an_unvetted_watchlist_by_default(self):
        def runner(argv):                                   # fetch and scoring both fail (no network, no CSV)
            calls.append(argv)
            return self.R(1 if argv[0] == "fundamentals" and argv[1] in ("fetch", "score") else 0)
        calls = []
        res = {r["name"]: r for r in wf.run_plan(wf.build_plan("weekly"), runner=runner)}
        self.assertEqual(res["shortlist"]["status"], "ok")
        self.assertIn("--skip-fundamentals", res["shortlist"]["cmd"])
        self.assertIn("UNVETTED", res["shortlist"]["note"])
        calls = []
        res = {r["name"]: r for r in wf.run_plan(wf.build_plan("weekly", strict=True), runner=runner)}
        self.assertTrue(res["shortlist"]["status"].startswith("blocked"))

    def test_fetched_fundamentals_give_a_vetted_shortlist(self):
        calls = []
        res = {r["name"]: r for r in wf.run_plan(wf.build_plan("weekly"), runner=lambda a: calls.append(a) or self.R(0))}
        self.assertIn(["fundamentals", "fetch"], calls)
        self.assertLess(calls.index(["fundamentals", "fetch"]), calls.index(["fundamentals", "score"]))
        self.assertEqual(res["shortlist"]["cmd"], "swing.py scan shortlist")
        self.assertNotIn("note", res["shortlist"])

    def test_one_failure_blocks_only_its_dependants(self):
        open(tc.path("fundamentals.csv"), "w").close()
        calls = []

        def runner(argv):
            calls.append(argv[:2])
            return self.R(1 if argv[:2] == ["patterns", "scan"] else 0)

        res = {r["name"]: r["status"] for r in wf.run_plan(wf.build_plan("weekly"), runner=runner)}
        self.assertTrue(res["patterns"].startswith("FAILED"))
        self.assertTrue(res["shortlist"].startswith("blocked"))
        self.assertTrue(res["risk plan"].startswith("blocked"))
        self.assertEqual(res["deals"], "ok")                       # independent steps still run
        self.assertEqual(res["delivery"], "ok")
        self.assertEqual(res["scan"], "ok")

    def test_stop_on_error_halts_everything(self):
        calls = []

        def runner(argv):
            calls.append(argv)
            return self.R(1)

        res = wf.run_plan(wf.build_plan("daily"), stop_on_error=True, runner=runner)
        self.assertEqual(len(calls), 1)
        self.assertTrue(all(r["status"].startswith(("FAILED", "blocked")) or r["status"] == "skipped" for r in res))

    def test_recent_universe_is_reused_and_does_not_block_scan(self):
        open(tc.path("universe.csv"), "w").close()
        res = {r["name"]: r["status"] for r in wf.run_plan(wf.build_plan("weekly"), runner=lambda a: self.R(0))}
        self.assertEqual(res["universe"], "skipped")
        self.assertEqual(res["scan"], "ok")

    def test_auto_mode_choice(self):
        self.assertEqual(wf.choose_mode(), "weekly")                # no scan yet
        tc.write_json("scan.json", {})
        self.assertEqual(wf.choose_mode(), "daily")
        old = os.path.getmtime(tc.path("scan.json")) - 10 * 86400
        os.utime(tc.path("scan.json"), (old, old))
        self.assertEqual(wf.choose_mode(), "weekly")

    def test_exceptions_in_a_step_are_contained(self):
        def boom(argv):
            raise RuntimeError("network down")
        res = wf.run_plan(wf.build_plan("daily"), runner=boom)
        self.assertTrue(any("network down" in r["status"] for r in res))

    def test_full_run_ends_with_the_report(self):
        tc.write_json("shortlist.json", {"picks": [], "notes": [], "fundamentals_checked": True})
        original = wf.stream_runner
        wf.stream_runner = lambda argv: self.R(0)
        try:
            rc = wf.main(["daily"])
        finally:
            wf.stream_runner = original
        self.assertEqual(rc, 0)
        self.assertTrue(os.path.exists(tc.path("report.html")))
        self.assertEqual(tc.read_json("run_log.json")["mode"], "daily")

    def test_dry_run_executes_nothing_and_writes_no_report(self):
        calls = []
        original = wf.stream_runner
        wf.stream_runner = lambda argv: calls.append(argv)
        try:
            self.assertEqual(wf.main(["weekly", "--dry-run"]), 0)
        finally:
            wf.stream_runner = original
        self.assertEqual(calls, [])
        self.assertFalse(os.path.exists(tc.path("report.html")))


class TestHonestStatus(IsolatedDir):
    def test_failed_fetches_report_failure_not_success(self):
        insider = load("scripts", "insider.py", "insider_p5")
        insider.tc.http_get = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("offline"))
        import nsefeeds
        nsefeeds.NseSession.get_json = lambda self, url: (_ for _ in ()).throw(nsefeeds.FeedError("offline"))
        self.assertEqual(insider.cmd_fetch(None, CFG), 1)
        india.tc.http_get = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("offline"))

        class A:
            days = 1
        self.assertEqual(india.cmd_delivery_fetch(A(), CFG), 1)

    def test_report_refuses_to_look_confident_after_a_broken_run(self):
        tc.write_json("run_log.json", {"mode": "weekly", "steps": [
            {"name": "regime", "status": "FAILED (exit code 1)", "seconds": 1}, {"name": "scan", "status": "blocked: needs universe", "seconds": 0}]})
        d = rep.build_data()
        self.assertEqual(d["tone"], "bad")
        self.assertIn("RUN INCOMPLETE", d["verdict"])
        self.assertIn("do not act", d["verdict"])
        self.assertFalse([t for t in d["todo"] if t[0] == "BUY"])


class TestDispatcher(unittest.TestCase):
    def test_resolve(self):
        self.assertEqual(swing.resolve(["run"]), ("workflow", ["auto"]))
        self.assertEqual(swing.resolve(["weekly", "--dry-run"]), ("workflow", ["weekly", "--dry-run"]))
        self.assertEqual(swing.resolve(["exit", "review"]), ("exits", ["review"]))
        self.assertEqual(swing.resolve(["scan", "scan"]), ("scan", ["scan"]))
        with self.assertRaises(KeyError):
            swing.resolve(["nope"])

    def test_unknown_and_help(self):
        self.assertEqual(swing.main(["nope"]), 2)
        self.assertEqual(swing.main([]), 0)

    def test_every_registered_module_has_a_main(self):
        import importlib
        for cmd, mod in swing.MODULES.items():
            self.assertTrue(callable(getattr(importlib.import_module(mod), "main", None)), cmd)


class TestDoctor(IsolatedDir):
    RSS = b"<rss><channel><item><title>x</title><link>l</link><pubDate>Fri, 30 Oct 2026 09:00:00 GMT</pubDate></item></channel></rss>"

    def universe_csv(self):
        rows = ["Company Name,Industry,Symbol,Series,ISIN Code"] + ["Co%d,Industry,SYM%d,EQ,INE%d" % (i, i, i) for i in range(500)]
        return "\n".join(rows).encode()

    def test_all_good(self):
        bars = mk(ramp(100, 130, 130))

        def get(url):
            if "news.google" in url:
                return self.RSS
            if "ind_nifty500" in url:
                return self.universe_csv()
            if "bhavdata" in url:
                return ("SYMBOL, SERIES, DATE1, TTL_TRD_QNTY, DELIV_PER\n" + "\n".join("S%d, EQ, 28-Oct-2026, 100, 50" % i for i in range(200))).encode()
            return b"Date,Symbol,Client Name,Buy/Sell,Quantity Traded,Trade Price / Wght. Avg. Price\n"

        res = doctor.run_checks(lambda s, r: bars, get, CFG, mcp_history=lambda s, r, c: bars)
        status = {n: s for n, s, _, _ in res if n != "file"}
        self.assertEqual(set(status.values()), {"PASS"}, res)

    def test_failures_are_reported_with_fallbacks(self):
        def fetch(s, r):
            raise RuntimeError("blocked")

        def get(url):
            raise RuntimeError("timeout")

        res = doctor.run_checks(fetch, get, CFG, mcp_history=lambda s, r, c: (_ for _ in ()).throw(RuntimeError("blocked")))
        bad = {n: (m, f) for n, s, m, f in res if s == "FAIL"}
        self.assertIn("prices", bad)
        self.assertIn("universe", bad)
        self.assertIn("scan universe --file", bad["universe"][1])
        self.assertIn("insider import", bad["deals"][1])
        self.assertIn("india delivery import", bad["delivery"][1])

    def test_main_exit_code_reflects_core_data(self):
        orig = doctor.tc._download_yahoo
        doctor.tc._download_yahoo = lambda s, r: (_ for _ in ()).throw(RuntimeError("blocked"))
        doctor.tc.http_get = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("blocked"))
        try:
            self.assertEqual(doctor.main([]), 1)
        finally:
            doctor.tc._download_yahoo = orig


class TestBrokerBoughtShares(IsolatedDir):
    def test_positions_carry_bought_shares_after_a_partial_sale(self):
        broker = load("scripts", "broker.py", "broker_p5")
        risk = broker.load_risk()
        rows = [{"date": "2026-10-01", "symbol": "ABC", "side": "BUY", "qty": "300", "price": "100", "stop": "95", "sector": "IT", "note": ""},
                {"date": "2026-10-05", "symbol": "ABC", "side": "SELL", "qty": "100", "price": "110", "stop": "", "sector": "", "note": ""}]
        pos, _, _ = broker.compute_state(1e6, rows, CFG, risk)
        self.assertEqual((pos[0]["shares"], pos[0]["bought_shares"]), (200, 300))
        pos_info = dict(pos[0], symbol="ABC")
        bars = mk([100.0] * 60)
        bars[45].update(o=104, h=111, l=103, c=106)
        for k in range(46, 60):
            bars[k].update(o=106, h=106.3, l=105.7, c=106)
        pos_info["entry_date"] = bars[40]["d"]
        cfg = copy.deepcopy(CFG)
        cfg["exit"]["policy"] = "partial_third"
        self.assertEqual(ex.review_position(pos_info, bars, cfg)["action"], "HOLD")      # the third was already sold


if __name__ == "__main__":
    unittest.main()
