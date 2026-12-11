"""Offline tests for event warnings, funds manager, Time Machine, split/bonus handling and the richer report."""
import copy
import datetime
import os
import random
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_phase1 import CFG, load, mk, osc, ramp, tc  # noqa: E402
from test_phase5 import IsolatedDir, india, ex, mon, rep, wf, swing  # noqa: E402

events = load("scripts", "events.py", "events_mod")
funds = load("scripts", "funds.py", "funds_mod")
tm = load("scripts", "timemachine.py", "tm_mod")
broker = load("scripts", "broker.py", "broker_p6")
risk = broker.load_risk()
alerts = load("scripts", "alerts.py", "alerts_p6")
D = datetime.date


class TestMarketEvents(IsolatedDir):
    def test_fo_expiry_is_last_tuesday_and_shifts_before_holidays(self):
        base = india.baseline_holidays()
        got = [str(d) for d in events.fo_expiries(D(2026, 11, 1), D(2027, 3, 31), base)]
        self.assertEqual(got, ["2026-11-24", "2026-12-29", "2027-01-25", "2027-02-23", "2027-03-30"])   # 26 Jan 2027 is Republic Day
        self.assertEqual(str(events.last_tuesday(2026, 12)), "2026-12-29")
        extra = base | {D(2026, 11, 24)}
        self.assertEqual(str(events.fo_expiries(D(2026, 11, 1), D(2026, 11, 30), extra)[0]), "2026-11-23")
        self.assertEqual(str(events.fo_expiries(D(2026, 11, 1), D(2026, 11, 30), extra | {D(2026, 11, 23)})[0]), "2026-11-20")

    def test_seed_file_has_the_verified_dates(self):
        dated, pending = events.load_market_events()
        have = {(r["type"], r["date"]): r for r in dated}
        self.assertIn(("rbi_policy", "2026-12-04"), have)
        self.assertIn(("rbi_policy", "2027-02-05"), have)
        self.assertEqual(have[("union_budget", "2027-02-01")]["status"], "expected")      # not officially confirmed yet
        self.assertTrue(any(p["type"] == "election" and p["status"] == "pending" for p in pending))

    def test_calendar_window_sorting_and_pending(self):
        cal, pending = events.market_calendar(D(2026, 11, 1), 40, india.baseline_holidays())
        self.assertEqual([e["type"] for e in cal], ["fo_expiry", "rbi_policy"])
        self.assertEqual(cal[0]["date"], "2026-11-24")
        self.assertEqual(cal[1]["sessions"], 25)
        self.assertEqual(len(pending), 1)
        cal2, _ = events.market_calendar(D(2027, 1, 20), 20, india.baseline_holidays())
        self.assertIn("union_budget", [e["type"] for e in cal2])

    def test_user_added_market_events(self):
        events.main(["add-market", "2027-02-20", "election_count", "Punjab counting day"])
        cal, _ = events.market_calendar(D(2027, 2, 10), 30, india.baseline_holidays())
        self.assertIn("election_count", [e["type"] for e in cal])
        with self.assertRaises(SystemExit):
            events.main(["add-market", "someday", "election", "x"])

    def test_action_classification_and_factors(self):
        self.assertEqual(events.classify_action("Dividend - Rs 5 Per Share"), "ex_dividend")
        self.assertEqual(events.classify_action("Bonus 1:1"), "bonus")
        self.assertEqual(events.classify_action("Face Value Split (Sub-Division) - From Rs 10/- To Rs 2/-"), "split")
        self.assertEqual(events.classify_action("Rights 1:5 @ Premium"), "rights")
        self.assertEqual(events.classify_action("Buy Back of Shares"), "buyback")
        self.assertEqual(events.classify_action("Annual General Meeting"), "other")
        self.assertEqual(events.action_factor("Bonus 1:1"), 2.0)
        self.assertEqual(events.action_factor("Bonus 3:2"), 2.5)
        self.assertEqual(events.action_factor("Face Value Split (Sub-Division) - From Rs 10/- To Rs 2/-"), 5.0)
        self.assertIsNone(events.action_factor("Dividend - Rs 5"))

    def test_import_nse_actions_and_per_stock_upcoming(self):
        f = os.path.join(tc.trader_dir(), "ca.csv")
        with open(f, "w") as fh:
            fh.write("SYMBOL,COMPANY NAME,SERIES,PURPOSE,FACE VALUE,EX-DATE,RECORD DATE\n"
                     "ABC,Abc Ltd,EQ,Bonus 1:1,10,12-Nov-2026,13-Nov-2026\n"
                     "ABC,Abc Ltd,EQ,Dividend - Rs 4 Per Share,10,20-Nov-2026,21-Nov-2026\n"
                     "XYZ,Xyz Ltd,EQ,Dividend - Rs 9 Per Share,10,12-Nov-2026,\n"
                     "OLD,Old Ltd,EQ,Bonus 1:1,10,not a date,\n")
        added, skipped = events.import_actions(f)
        self.assertEqual((added, skipped), (3, 1))
        evs = events.upcoming("ABC", "IT", D(2026, 11, 9), 30, india.baseline_holidays(), market=[], results={})
        self.assertEqual([e["type"] for e in evs], ["bonus", "ex_dividend"])
        self.assertEqual(evs[0]["severity"], "high")
        self.assertEqual(evs[0]["factor"], 2.0)
        self.assertEqual(len(events.upcoming("XYZ", "", D(2026, 11, 9), 30, set(), market=[], results={})), 1)      # only its own actions
        self.assertEqual(events.upcoming("ABC", "", D(2026, 11, 9), 2, set(), market=[], results={}), [])          # outside the horizon
        with open(f, "w") as fh:
            fh.write("A,B\n1,2\n")
        with self.assertRaises(ValueError):
            events.import_actions(f)

    def test_rbi_day_is_high_for_banks_and_medium_for_others(self):
        cal, _ = events.market_calendar(D(2026, 11, 20), 20, set())
        bank = [e for e in events.upcoming("HDFCBANK", "Financial Services", D(2026, 11, 20), 20, set(), market=cal, actions=[], results={}) if e["type"] == "rbi_policy"]
        it = [e for e in events.upcoming("TCS", "Information Technology", D(2026, 11, 20), 20, set(), market=cal, actions=[], results={}) if e["type"] == "rbi_policy"]
        self.assertEqual((bank[0]["severity"], it[0]["severity"]), ("high", "medium"))

    def test_results_dates_flow_in_and_near_high_filters(self):
        evs = events.upcoming("TCS", "", D(2026, 11, 9), 30, set(), market=[], actions=[], results={"TCS": "2026-11-11"})
        self.assertEqual(evs[0]["type"], "results")
        self.assertEqual(len(events.near_high(evs, 3)), 1)
        self.assertEqual(len(events.near_high(evs, 1)), 0)
        self.assertIn("HIGH", events.line(evs[0]))

    def test_cli_runs(self):
        self.assertEqual(events.main(["list", "--days", "60"]), 0)
        self.assertEqual(events.main(["upcoming", "TCS", "--sector", "IT"]), 0)
        self.assertEqual(events.main(["actions"]), 0)


class TestSplitBonusAndCash(IsolatedDir):
    def ledger(self):
        broker.main(["init", "--capital", "1000000"])
        broker.main(["buy", "ABC", "--qty", "100", "--price", "1000", "--stop", "940", "--sector", "IT", "--date", "2026-10-01"])

    def test_split_adjusts_shares_prices_and_stops_but_not_value(self):
        self.ledger()
        before = tc.read_json("portfolio.json")
        broker.main(["stop", "ABC", "980"])
        self.assertEqual(broker.main(["split", "ABC", "--factor", "2"]), 0)
        p = tc.read_json("portfolio.json")["positions"][0]
        self.assertEqual((p["shares"], p["entry"], p["stop"], p["stop_now"], p["bought_shares"]), (200, 500.0, 470.0, 490.0, 200))
        self.assertAlmostEqual(tc.read_json("portfolio.json")["capital"], before["capital"], delta=1)
        with self.assertRaises(SystemExit):
            broker.main(["split", "ABC", "--factor", "1"])
        with self.assertRaises(SystemExit):
            broker.main(["split", "NOPE", "--factor", "2"])

    def test_deposit_and_withdraw(self):
        self.ledger()
        cash0 = tc.read_json("portfolio.json")["cash"]
        broker.main(["deposit", "50000"])
        self.assertAlmostEqual(tc.read_json("portfolio.json")["cash"], cash0 + 50000, delta=0.01)
        broker.main(["withdraw", "20000"])
        self.assertAlmostEqual(tc.read_json("portfolio.json")["cash"], cash0 + 30000, delta=0.01)
        with self.assertRaises(SystemExit):
            broker.main(["withdraw", "99999999"])
        with self.assertRaises(SystemExit):
            broker.main(["deposit", "-5"])

    def test_unadjusted_entry_is_caught_instead_of_giving_false_exit_advice(self):
        bars = mk([100.0] * 60)                       # history already adjusted for a 1:1 bonus (price 100 now, was 200)
        pos = {"symbol": "ABC", "shares": 50, "entry": 200.0, "stop": 188.0, "entry_date": bars[40]["d"]}
        r = ex.review_position(pos, bars, CFG)
        self.assertEqual(r["action"], "CHECK")
        self.assertIn("broker split ABC --factor 2.00", r["note"])
        ok = dict(pos, shares=100, entry=100.0, stop=94.0)
        self.assertEqual(ex.review_position(ok, bars, CFG)["action"], "HOLD")

    def test_open_risk_uses_the_raised_stop(self):
        self.assertEqual(risk.open_risk([{"entry": 100, "stop": 90, "stop_now": 105, "shares": 10}]), 0.0)
        self.assertEqual(risk.open_risk([{"entry": 100, "stop": 90, "shares": 10}]), 100.0)


class TestFunds(IsolatedDir):
    def make(self):
        broker.main(["init", "--capital", "1000000"])
        broker.main(["buy", "AAA", "--qty", "100", "--price", "1000", "--stop", "940", "--sector", "IT", "--date", "2026-10-01"])
        broker.main(["buy", "BBB", "--qty", "200", "--price", "500", "--stop", "470", "--sector", "Auto", "--date", "2026-10-02"])
        broker.main(["sell", "BBB", "--qty", "100", "--price", "560", "--date", "2026-10-20"])
        broker.main(["deposit", "100000"])

    def snap(self, prices):
        pf = tc.read_json("portfolio.json")
        return funds.snapshot(pf, broker.load_trades(), prices, CFG)

    def test_snapshot_arithmetic(self):
        self.make()
        s = self.snap({"AAA": 1100.0, "BBB": 540.0})
        self.assertEqual(s["money_put_in"], 1_100_000)
        self.assertEqual(s["invested_at_cost"], 100 * 1000 + 100 * 500)
        self.assertEqual(s["market_value"], 100 * 1100 + 100 * 540)
        self.assertEqual(s["unrealised"], 100 * 100 + 100 * 40)
        self.assertAlmostEqual(s["equity"], s["cash"] + s["market_value"], places=2)
        self.assertAlmostEqual(s["total_pnl"], s["equity"] - 1_100_000, places=2)
        self.assertGreater(s["realised_net_pre_tax"], 5000)                 # 100 x Rs 60 less charges
        self.assertAlmostEqual(s["tax_set_aside_estimate"], s["realised_net_pre_tax"] * 0.2, delta=0.05)
        self.assertEqual(s["closed_trades"], 1)
        self.assertAlmostEqual(s["invested_pct"] + s["cash_pct"], 100.0, delta=0.2)
        self.assertEqual({p["symbol"] for p in s["positions"]}, {"AAA", "BBB"})

    def test_losses_do_not_create_tax_and_missing_prices_fall_back_to_entry(self):
        broker.main(["init", "--capital", "100000"])
        broker.main(["buy", "AAA", "--qty", "10", "--price", "1000", "--stop", "940", "--date", "2026-10-01"])
        broker.main(["sell", "AAA", "--qty", "10", "--price", "900", "--date", "2026-10-05"])
        broker.main(["buy", "BBB", "--qty", "10", "--price", "500", "--stop", "470", "--date", "2026-10-06"])
        s = self.snap({})
        self.assertEqual(s["tax_set_aside_estimate"], 0.0)
        self.assertLess(s["realised_net_pre_tax"], -1000)
        self.assertEqual(s["market_value"], 5000.0)                         # BBB valued at its entry price

    def test_deployable_respects_reserve_and_invested_cap(self):
        self.make()
        s = self.snap({"AAA": 1000.0, "BBB": 500.0})
        self.assertLessEqual(s["deployable"], s["cash"] - s["cash_reserve"] + 0.01)
        cfg = copy.deepcopy(CFG)
        cfg["funds"]["max_invested_pct"] = 10
        pf = tc.read_json("portfolio.json")
        tight = funds.snapshot(pf, broker.load_trades(), {"AAA": 1000.0, "BBB": 500.0}, cfg)
        self.assertGreater(tight["invested_pct"], 10)
        self.assertEqual(tight["deployable"], 0.0)                              # already past the invested-share cap: nothing more to deploy

    def test_sync_updates_portfolio_for_sizing_and_logs_equity(self):
        self.make()
        orig = funds.latest_prices
        funds.latest_prices = lambda syms, cfg: ({s: 1100.0 for s in syms}, [])
        try:
            self.assertEqual(funds.main(["sync"]), 0)
        finally:
            funds.latest_prices = orig
        pf = tc.read_json("portfolio.json")
        f = tc.read_json("funds.json")
        self.assertEqual(pf["capital"], f["sizing_capital"])
        self.assertEqual(pf["deployable"], f["deployable"])
        self.assertTrue(os.path.exists(tc.path("equity_history.csv")))
        loaded = risk.load_portfolio(cfg=CFG)
        self.assertLessEqual(loaded["cash"], pf["deployable"] + 0.01)         # sizing can never spend more than the deployable cash
        self.assertEqual(loaded["capital"], pf["capital"])

    def test_requires_a_ledger(self):
        with self.assertRaises(SystemExit):
            funds.main(["status"])


class TestTimeMachine(unittest.TestCase):
    def walk(self, seed=3, drift=0.0008, vol=0.014, n=400):
        rnd = random.Random(seed)
        c, out = 100.0, []
        for _ in range(n):
            c *= 1 + rnd.gauss(drift, vol)
            out.append(c)
        return mk(out)

    def test_day_tuples_describe_gap_and_range(self):
        bars = mk([100, 102, 101, 105])
        t = tm.day_tuples(bars, 10)
        self.assertEqual(len(t), 3)
        self.assertAlmostEqual(t[0][0], 0.0)                                  # o equals the previous close in the helper data
        self.assertTrue(all(h >= 0 >= l for _, h, l, _ in t))

    def test_simulation_is_reproducible_and_ordered(self):
        bars = self.walk()
        t = tm.day_tuples(bars)
        a = tm.simulate(t, 100.0, 94.0, 1.5, CFG, 800, 5, 7)
        b = tm.simulate(t, 100.0, 94.0, 1.5, CFG, 800, 5, 7)
        self.assertEqual(a, b)
        self.assertGreaterEqual(a["reach_t1_pct"], a["reach_t2_pct"])
        self.assertGreaterEqual(a["reach_t2_pct"], a["reach_t3_pct"])
        self.assertLessEqual(a["bad_case_r"], a["median_r"])
        self.assertLessEqual(a["median_r"], a["good_case_r"])
        self.assertTrue(0 <= a["win_chance_pct"] <= 100)

    def test_past_drift_is_more_optimistic_than_drift_removed(self):
        t = tm.day_tuples(self.walk(drift=0.003))
        neutral = tm.simulate(t, 100.0, 94.0, 1.5, CFG, 1500, 5, 7, neutral=True)
        drift = tm.simulate(t, 100.0, 94.0, 1.5, CFG, 1500, 5, 7, neutral=False)
        self.assertGreater(drift["win_chance_pct"], neutral["win_chance_pct"] + 5)
        self.assertGreater(drift["expected_r"], neutral["expected_r"])

    def test_wider_stop_is_stopped_out_less_and_costs_hurt(self):
        t = tm.day_tuples(self.walk())
        tight = tm.simulate(t, 100.0, 97.0, 1.5, CFG, 1000, 5, 7)
        wide = tm.simulate(t, 100.0, 90.0, 1.5, CFG, 1000, 5, 7)
        self.assertGreater(tight["stopped_out_pct"], wide["stopped_out_pct"])
        free = copy.deepcopy(CFG)
        free["backtest"]["cost_pct_round_trip"] = 0.0
        free["backtest"]["slippage_pct_per_side"] = 0.0
        self.assertGreater(tm.simulate(t, 100.0, 94.0, 1.5, free, 800, 5, 7)["expected_r"], tm.simulate(t, 100.0, 94.0, 1.5, CFG, 800, 5, 7)["expected_r"])

    def test_dead_flat_stock_never_wins_after_costs(self):
        t = tm.day_tuples(mk([100.0] * 120))
        r = tm.simulate(t, 100.0, 95.0, 1.0, CFG, 200, 5, 1)
        self.assertEqual((r["win_chance_pct"], r["reach_t1_pct"], r["stopped_out_pct"]), (0.0, 0.0, 0.0))

    def test_bad_inputs_are_refused_not_guessed(self):
        self.assertEqual(tm.simulate([], 100.0, 95.0, 1.0, CFG)["paths"], 0)
        self.assertEqual(tm.simulate(tm.day_tuples(self.walk()), 100.0, 101.0, 1.0, CFG)["paths"], 0)

    def test_profit_taking_policy_changes_the_odds(self):
        t = tm.day_tuples(self.walk(drift=0.002))
        base = tm.simulate(t, 100.0, 94.0, 1.5, CFG, 1200, 5, 7, neutral=False, policy="trail")
        part = tm.simulate(t, 100.0, 94.0, 1.5, CFG, 1200, 5, 7, neutral=False, policy="thirds")
        self.assertNotEqual(base["expected_r"], part["expected_r"])
        self.assertGreaterEqual(part["win_chance_pct"], base["win_chance_pct"] - 1)      # banking early lifts the share of winners

    def test_own_history_replay_finds_a_planted_breakout(self):
        closes = ramp(100, 180, 260) + osc(177, 5, 40) + [186] + ramp(187, 200, 40)
        vols = [1e6] * 300 + [2.5e6] + [1e6] * 40
        samples = tm.replay_history(mk(closes, vols), "base_breakout", CFG)
        self.assertTrue(samples)
        self.assertTrue(all(isinstance(s["r"], float) for s in samples))
        self.assertEqual(tm.summarize_history(samples[:1], 3), {"n": 1})                  # too few examples to quote
        self.assertIn("win_pct", tm.summarize_history(samples * 3, 3))

    def test_backtest_record_needs_enough_trades(self):
        old = os.environ.get("TRADER_DIR")
        os.environ["TRADER_DIR"] = tempfile.mkdtemp(prefix="tm_")
        try:
            self.assertIsNone(tm.pattern_record("vcp"))
            with open(tc.path("backtest_trades.csv"), "w") as f:
                f.write("pattern,r\n" + "\n".join("vcp,%s" % (2.0 if i % 2 else -1.0) for i in range(30)))
            rec = tm.pattern_record("vcp")
            self.assertEqual((rec["trades"], rec["win_pct"]), (30, 50.0))
            self.assertIsNone(tm.pattern_record("pullback"))
        finally:
            os.environ["TRADER_DIR"] = old

    def test_evaluate_and_cli(self):
        bars = self.walk()
        e = tm.evaluate("TEST", 100.0, 94.0, "", bars, CFG)
        self.assertEqual(e["reward_to_risk_t2"], 2.0)
        self.assertIn("win_chance_pct", e["with_past_drift"])
        tm.print_one(e)
        self.assertIn("win chance", tm.verdict_text(e["simulation"]))


class TestRichReport(IsolatedDir):
    def seed(self, funds_on=True):
        cfg = tc.load_config()
        pl = tc.trade_plan(4103.02, 3921.98, "setup", cfg)
        evs = events.upcoming("TCS", "Information Technology", D(2027, 1, 28), 40, set(), market=events.market_calendar(D(2027, 1, 28), 40, set())[0], actions=[], results={"TCS": "2027-02-02"})
        pk = {"symbol": "TCS", "sector": "Information Technology", "composite": 82.0, "rs_pct": 94, "quality": 88, "plan": pl,
              "pattern": {"pattern": "vcp", "state": "setup"}, "fundamental_flags": [], "results_date": "2027-02-02", "results_date_unknown": False,
              "delivery": {"latest_pct": 61, "elevated": True}, "events": evs}
        tc.write_json("regime.json", {"status": "risk-on"})
        tc.write_json("scan.json", {"breadth_above_200dma_pct": 58, "excluded": []})
        tc.write_json("shortlist.json", {"picks": [pk], "notes": [], "fundamentals_checked": True})
        tc.write_json("risk_plan.json", {"portfolio": {"capital": 1000000}, "plan": [{"symbol": "TCS", "verdict": "GO", "shares": 55, "position_value": 225000, "risk_rs": 9955, "reasons": [], "warnings": []}]})
        tc.write_json("fundamentals.json", {"results": {"TCS": {"rules": [
            {"rule": "ROCE >= 15%", "points": 15, "value": 28.0, "pass": True}, {"rule": "Debt/equity <= 1.0", "points": 10, "value": 0.1, "pass": True},
            {"rule": "3y profit growth >= 15%", "points": 10, "value": 18.0, "pass": True}, {"rule": "Piotroski F-score >= 6", "points": 10, "value": 8.0, "pass": True},
            {"rule": "P/E within 1.5x of sector P/E", "points": 5, "value": 24.0, "pass": False}]}}})
        sim = tm.simulate(tm.day_tuples(TestTimeMachine().walk()), pl["entry"] / 41, pl["stop"] / 41, 1.5, cfg, 300, 5, 7)
        tc.write_json("timemachine.json", {"results": {"TCS": {"simulation": dict(sim, paths=3000), "with_past_drift": {"win_chance_pct": 52.0, "expected_r": 0.3},
                                                          "own_history": {"n": 4, "win_pct": 75.0, "avg_r": 1.1}, "backtest_record": {"trades": 120, "win_pct": 41.0, "avg_r": 0.2}}}})
        if funds_on:
            tc.write_json("funds.json", {"equity": 1104500.0, "money_put_in": 1000000.0, "total_pnl": 104500.0, "total_return_pct": 10.45, "invested_pct": 42.3,
                                         "invested_at_cost": 460000.0, "cash": 637000.0, "deployable": 400000.0, "cash_reserve": 110450.0, "unrealised": 31500.0,
                                         "unrealised_pct": 6.8, "realised_net_pre_tax": 73000.0, "tax_set_aside_estimate": 14600.0, "open_risk_pct": 2.1, "risk_room": 40000.0})

    def test_plain_list_has_everything_requested(self):
        self.seed()
        md = rep.render_md(rep.build_data())
        tail = md.split("## Your stock list at a glance")[1]
        for needle in ("Why buy:", "Buy at: Rs 4103.05", "Stop loss: Rs 3921.95", "Target 1:", "Target 2:", "Target 3:", "Win chance:", "Risk : Reward = 1 : 2",
                       "Shares: 55", "ROCE 28%", "Watch out:", "% cautious, 52% if its past trend repeats"):
            self.assertIn(needle, tail)
        self.assertLess(md.index("## Your stock list at a glance"), md.index("## Read this"))     # the list closes the report

    def test_funds_calendar_odds_and_event_sections(self):
        self.seed()
        d = rep.build_data()
        md = rep.render_md(d)
        for needle in ("## Your funds", "Account value Rs 11,04,500", "can deploy now Rs 4,00,000", "tax to set aside (estimate) Rs 14,600",
                       "Win chance", "52% if its past trend repeats", "cautious (no further trend assumed)", "worked 75% of 4 past times", "Backtest record of this pattern", "Event risk:"):
            self.assertIn(needle, md)
        self.assertIn("This buy list needs Rs 2,25,000; you can deploy Rs 4,00,000.", md)
        page = rep.render_html(d)
        self.assertIn("Trade candidates", page)                 # one table, every candidate with its win chance
        self.assertIn("Win chance", page)
        self.assertIn("34%", page)
        self.assertIn("no minimum is set", page)                # win-chance gate is off by default

    def test_without_a_ledger_it_says_how_to_start(self):
        self.seed(funds_on=False)
        self.assertIn("broker init", rep.render_md(rep.build_data()))

    def test_when_the_list_needs_more_than_the_deployable_cash(self):
        self.seed()
        f = tc.read_json("funds.json")
        f["deployable"] = 100000.0
        tc.write_json("funds.json", f)
        self.assertIn("buy in the order shown until the money runs out", rep.render_md(rep.build_data()))

    def test_why_buy_wording(self):
        pk = {"rs_pct": 94, "quality": 88, "pattern": {"pattern": "vcp", "state": "setup"}, "delivery": {"elevated": True, "latest_pct": 61}}
        text = rep.why_buy(pk, {"rules": [{"rule": "ROCE >= 15%", "points": 15, "value": 28.0, "pass": True}]})
        self.assertTrue(text.startswith("Outperforming 94% of stocks"))
        self.assertIn("about to trigger", text)
        self.assertIn("ROCE 28%", text)
        self.assertEqual(rep.why_buy({}, None), "Passed every screen.")


class TestEventWiring(IsolatedDir):
    def budget_event(self):
        cal, _ = events.market_calendar(D(2027, 1, 28), 10, set())
        return [e for e in events.upcoming("AAA", "", D(2027, 1, 28), 10, set(), market=cal, actions=[], results={}) if e["type"] == "union_budget"]

    def test_risk_warns_about_events_in_the_entry_window(self):
        evs = self.budget_event()
        self.assertEqual(evs[0]["sessions"], 2)
        pk = {"symbol": "AAA", "sector": "IT", "events": evs, "pattern": {"entry": 100.0, "stop": 95.0, "pattern": "vcp", "state": "setup"},
              "plan": tc.trade_plan(100.0, 95.0, "setup", CFG)}
        d = risk.plan_picks([pk], {"capital": 1e6, "cash": 1e6, "positions": []}, CFG, None, {})[0]
        self.assertTrue(any("Event risk" in w and "Budget" in w for w in d["warnings"]))
        self.assertIn(d["verdict"], ("GO", "REDUCE"))                       # a warning, not a block

    def test_monitor_flags_and_split_instruction(self):
        bars = mk([100.0] * 60)
        pos = {"symbol": "AAA", "shares": 90, "bought_shares": 90, "entry": 100.0, "stop": 95.0, "entry_date": bars[40]["d"], "sector": "IT"}
        split = {"date": "2027-01-29", "days": 1, "sessions": 1, "kind": "stock", "type": "bonus", "name": "bonus ex-date: Bonus 1:1", "severity": "high",
                 "status": "", "advice": events.ADVICE["bonus"], "note": "", "factor": 2.0}
        ctx = {"market_cal": [], "actions": [], "results": {}, "events": {}}
        orig = mon.ev.upcoming
        mon.ev.upcoming = lambda *a, **k: [split] + self.budget_event()
        try:
            r = mon.analyze_position(pos, bars, CFG, ctx)
        finally:
            mon.ev.upcoming = orig
        self.assertTrue(any(f.startswith("event risk") for f in r["flags"]))
        self.assertIn("broker split AAA --factor 2.0", r["todo"])
        self.assertEqual(len(r["events"]), 2)

    def test_alerts_raise_event_warnings_once_per_event(self):
        ex_mod = alerts.load_exit()
        bars = mk([100.0] * 60)
        pos = {"symbol": "AAA", "shares": 10, "entry": 100.0, "stop": 95.0, "entry_date": bars[40]["d"]}
        evs = self.budget_event()
        out = alerts.evaluate([pos], [], {"AAA": bars}, None, {}, {}, {}, CFG, ex_mod, None, {"AAA": evs})
        warn = [a for a in out if a["key"].startswith("evt:")]
        self.assertEqual(len(warn), 1)
        self.assertIn("Union Budget", warn[0]["message"])
        self.assertEqual(alerts.apply_state(warn, {}) and len(warn), 1)
        none = alerts.evaluate([pos], [], {"AAA": bars}, None, {}, {}, {}, CFG, ex_mod, None, {"AAA": []})
        self.assertFalse([a for a in none if a["key"].startswith("evt:")])


class TestAutopilotNewSteps(IsolatedDir):
    def test_new_steps_and_their_dependencies(self):
        steps = {s["name"]: s for s in wf.build_plan("weekly")}
        self.assertEqual(steps["time machine"]["requires"], ["shortlist"])
        self.assertIn("no ledger", steps["funds"]["skip"])
        names = [s["name"] for s in wf.build_plan("weekly")]
        self.assertLess(names.index("funds"), names.index("risk plan"))       # sizing must see the latest account value
        self.assertLess(names.index("shortlist"), names.index("time machine"))
        tc.write_json("portfolio.json", {"capital0": 100000, "positions": []})
        self.assertIsNone({s["name"]: s for s in wf.build_plan("weekly")}["funds"]["skip"])
        daily = [s["name"] for s in wf.build_plan("daily")]
        self.assertLess(daily.index("funds"), daily.index("monitor"))

    def test_every_step_maps_to_a_registered_command(self):
        for mode in ("weekly", "daily"):
            for st in wf.build_plan(mode):
                mod, _ = swing.resolve(st["argv"])
                self.assertTrue(os.path.exists(os.path.join(os.path.dirname(wf.__file__), mod + ".py")), st["argv"])
        for cmd in ("events", "funds", "timemachine"):
            self.assertIn(cmd, swing.MODULES)


if __name__ == "__main__":
    unittest.main()
