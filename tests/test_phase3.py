"""Offline tests for trader-risk, trader-exit and the Monte Carlo check (no network):
    python3 -m unittest discover -s tests -v
"""
import copy
import csv
import datetime
import os
import random
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_phase1 import CFG, load, mk, tc  # noqa: E402
from test_phase2 import bt  # noqa: E402

risk = load("scripts", "risk.py", "risk_mod")
ex = load("scripts", "exits.py", "exit_mod")


def pf(capital=1_000_000, positions=None, cash=None):
    positions = positions or []
    cash = capital - sum(p["shares"] * p["entry"] for p in positions) if cash is None else cash
    return {"capital": float(capital), "cash": float(cash), "positions": positions}


def pos(sym, sector, shares=100, entry=100.0, stop=95.0):
    return {"symbol": sym, "sector": sector, "shares": shares, "entry": entry, "stop": stop, "entry_date": "2026-10-01"}


class TestCosts(unittest.TestCase):
    def test_round_trip_cost_is_a_quarter_percent_or_so(self):
        c = risk.round_trip_costs(100.0, 100.0, 1000, CFG)       # Rs 1 lakh each way
        self.assertGreater(c / 100000, 0.0020)
        self.assertLess(c / 100000, 0.0030)

    def test_net_after_costs_and_tax(self):
        r = risk.net_after_costs_and_tax(100.0, 110.0, 1000, CFG)
        self.assertEqual(r["gross"], 10000.0)
        self.assertAlmostEqual(r["net"], (r["gross"] - r["costs"]) * 0.8, delta=0.05)

    def test_no_tax_on_a_loss(self):
        r = risk.net_after_costs_and_tax(100.0, 90.0, 1000, CFG)
        self.assertEqual(r["tax"], 0.0)
        self.assertLess(r["net"], -10000)


class TestSizing(unittest.TestCase):
    def size(self, entry=100.0, stop=95.0, portfolio=None, cfg=None, **kw):
        return risk.size_position("XYZ", entry, stop, portfolio or pf(), cfg or CFG, **kw)

    def test_basic_go_risks_one_percent(self):
        d = self.size()
        self.assertEqual(d["verdict"], "GO")
        self.assertEqual(d["shares"], 2000)
        self.assertEqual(d["risk_rs"], 10000)
        self.assertEqual(d["risk_pct_of_capital"], 1.0)

    def test_position_cap_binds_on_tight_stop(self):
        d = self.size(stop=99.0)
        self.assertEqual(d["verdict"], "REDUCE")
        self.assertEqual(d["binding_limit"], "max position size")
        self.assertEqual(d["shares"], 2000)

    def test_wide_stop_is_rejected(self):
        d = self.size(stop=80.0)
        self.assertEqual(d["verdict"], "NO-GO")
        self.assertEqual(d["shares"], 0)

    def test_stop_above_entry_rejected(self):
        self.assertEqual(self.size(stop=105.0)["verdict"], "NO-GO")

    def test_portfolio_heat_limits_new_risk(self):
        held = [pos("A", "IT", 5500, 100.0, 90.0)]                # Rs 55,000 = 5.5% of capital at risk
        d = self.size(portfolio=pf(positions=held), sector="Auto")
        self.assertEqual(d["binding_limit"], "portfolio heat")
        self.assertEqual(d["shares"], 1000)                        # only 0.5% (Rs 5,000) of heat room left
        self.assertEqual(d["verdict"], "REDUCE")

    def test_no_heat_room_means_no_go(self):
        held = [pos("A", "IT", 6000, 100.0, 90.0)]                # 6% already at risk
        self.assertEqual(self.size(portfolio=pf(positions=held), sector="Auto")["verdict"], "NO-GO")

    def test_sector_position_limit(self):
        held = [pos("A", "IT", 10, 100, 95), pos("B", "IT", 10, 100, 95)]
        d = self.size(portfolio=pf(positions=held), sector="IT")
        self.assertEqual(d["verdict"], "NO-GO")
        self.assertTrue(any("IT" in r for r in d["reasons"]))

    def test_max_positions(self):
        held = [pos("S%d" % i, "Sec%d" % i, 10, 100, 95) for i in range(10)]
        self.assertEqual(self.size(portfolio=pf(positions=held), sector="New")["verdict"], "NO-GO")

    def test_regime_and_event_block(self):
        self.assertEqual(self.size(regime={"status": "risk-off"})["verdict"], "NO-GO")
        d = self.size(blackout="results on 2026-11-03")
        self.assertEqual(d["verdict"], "NO-GO")
        self.assertTrue(any("results" in r for r in d["reasons"]))

    def test_liquidity_limit(self):
        d = self.size(avg_volume=10000)                            # 2% of 10,000 shares = 200
        self.assertEqual(d["binding_limit"], "liquidity")
        self.assertEqual(d["shares"], 200)

    def test_cash_limit(self):
        d = self.size(portfolio=pf(capital=1_000_000, cash=50_000))
        self.assertEqual(d["binding_limit"], "cash")
        self.assertEqual(d["shares"], 500)

    def test_gap_warning(self):
        cfg = copy.deepcopy(CFG)
        cfg["risk"]["gap_pct"] = 20.0                              # a 20% gap on a 20% position = 4% of capital
        d = self.size(cfg=cfg)
        self.assertTrue(any("gap" in w.lower() for w in d["warnings"]))

    def test_levels_and_net_at_2r(self):
        d = self.size()
        self.assertEqual(d["levels"], {"T1": 105.0, "T2": 110.0, "T3": 115.0})
        self.assertGreater(d["net_at_T2"]["net"], 0)

    def test_plan_picks_accumulates_limits(self):
        mkpick = lambda s, sec: {"symbol": s, "sector": sec, "pattern": {"entry": 100.0, "stop": 95.0, "pattern": "vcp", "state": "setup"}}  # noqa: E731
        picks = [mkpick("A", "IT"), mkpick("B", "IT"), mkpick("C", "IT"), mkpick("D", "Auto")]
        plan = risk.plan_picks(picks, pf(), CFG, None, {})
        verdicts = {d["symbol"]: d["verdict"] for d in plan}
        self.assertEqual(verdicts["C"], "NO-GO")                   # third IT stock breaks the sector-position limit
        self.assertIn(verdicts["A"], ("GO", "REDUCE"))
        self.assertIn(verdicts["D"], ("GO", "REDUCE"))

    def test_plan_picks_respects_total_heat(self):
        mkpick = lambda s, sec: {"symbol": s, "sector": sec, "pattern": {"entry": 100.0, "stop": 95.0, "pattern": "vcp", "state": "setup"}}  # noqa: E731
        picks = [mkpick("S%d" % i, "Sec%d" % i) for i in range(8)]
        plan = risk.plan_picks(picks, pf(), CFG, None, {})
        total = sum(d["risk_rs"] for d in plan if d["shares"])
        self.assertLessEqual(total, 1_000_000 * 0.06 + 1)

    def test_portfolio_summary(self):
        s = risk.portfolio_summary(pf(positions=[pos("A", "IT", 100, 100, 95), pos("B", "Auto", 200, 50, 45)]), CFG)
        self.assertEqual(s["open_risk_rs"], 1500)
        self.assertEqual(s["positions"], 2)
        self.assertIn("IT", s["sector_exposure_pct"])


class TestExit(unittest.TestCase):
    def bars(self, n=40, price=100.0):
        return mk([price] * n)

    def test_add_sessions_skips_weekends(self):
        fri = datetime.date(2026, 10, 30)
        self.assertEqual(fri.weekday(), 4)
        self.assertEqual(ex.add_sessions(fri, 1), datetime.date(2026, 11, 2))
        self.assertEqual(ex.add_sessions(fri, 5), datetime.date(2026, 11, 6))

    def test_replay_open_trail_only_moves_up(self):
        b = self.bars()
        for k, px in enumerate([104, 108, 112], start=10):
            b[k].update(o=px - 1, h=px + 0.5, l=px - 1.5, c=px)
        for k in range(13, 20):
            b[k].update(o=110, h=111, l=109, c=110)                # pullback that stays above the trailing stop
        r = ex.replay(b[:20], 10, 100.0, 95.0, 2.0, 3.0, 30)     # only the bars we shaped
        self.assertEqual(r["status"], "OPEN")
        self.assertAlmostEqual(r["stop"], 112 - 6.0)               # highest close 112 minus 3 ATR; the pullback did not lower it

    def test_replay_gap_through_stop_fills_at_open(self):
        b = self.bars()
        b[12].update(o=90.0, h=91.0, l=88.0, c=89.0)
        r = ex.replay(b, 10, 100.0, 95.0, 2.0, 3.0, 30)
        self.assertEqual((r["status"], r["price"], r["gapped"]), ("STOPPED", 90.0, True))

    def test_replay_time_exit(self):
        r = ex.replay(self.bars(60), 10, 100.0, 95.0, 2.0, 3.0, 30)
        self.assertEqual(r["status"], "TIME_EXIT")
        self.assertEqual(r["held"], 30)

    def test_replay_matches_backtest_engine(self):
        """The planner must exit exactly where the backtested simulation exits (same rules, no frictions)."""
        p = copy.deepcopy(CFG["backtest"])
        p.update(min_rs_percentile=0, min_pattern_quality=0, use_regime=False, slippage_pct_per_side=0.0, cost_pct_round_trip=0.0)
        compared = 0
        for seed in range(40):
            rnd = random.Random(seed)
            c, closes = 100.0, []
            for _ in range(330):
                c *= 1 + rnd.gauss(0, 0.015)
                closes.append(c)
            bars = mk(closes)
            series = {"X": bt.Series(bars)}
            dates, bench = series["X"].d, None
            entry = bars[251]["o"]
            stop = entry - 4.0
            sig = {"di": 250, "date": dates[250], "sym": "X", "rs_pct": 90, "pattern": "vcp", "quality": 80, "pivot": 1e9,
                   "stop": stop, "atr": 2.0, "fwd20": None, "bench_fwd20": None}
            trades, _ = bt.simulate([sig], series, dates, bench, p)
            if not trades:
                continue
            t = trades[0]
            r = ex.replay(bars, 251, entry, stop, 2.0, p["trail_atr"], p["hold_days"])
            if r["status"] == "OPEN":
                self.assertEqual(t["reason"], "end_of_data")
            else:
                self.assertEqual(t["exit_date"], r["date"], seed)
                self.assertAlmostEqual(t["exit"], r["price"], places=2, msg=str(seed))
            compared += 1
        self.assertGreater(compared, 30)

    def test_review_hold_and_event_advisory(self):
        bars = self.bars(60)
        position = {"symbol": "X", "shares": 10, "entry": 100.0, "stop": 95.0, "entry_date": bars[40]["d"]}
        r = ex.review_position(position, bars, CFG)
        self.assertEqual(r["action"], "HOLD")
        self.assertEqual(r["sessions_held"], 19)
        r2 = ex.review_position(position, bars, CFG, blackout="results on 2026-11-04")
        self.assertEqual(r2["action"], "REVIEW")

    def test_review_time_exit_and_stopped(self):
        bars = self.bars(60)
        old = {"symbol": "X", "shares": 10, "entry": 100.0, "stop": 95.0, "entry_date": bars[5]["d"]}
        self.assertEqual(ex.review_position(old, bars, CFG)["action"], "EXIT")
        bars[50].update(o=90, h=91, l=88, c=89)
        recent = {"symbol": "X", "shares": 10, "entry": 100.0, "stop": 95.0, "entry_date": bars[45]["d"]}
        r = ex.review_position(recent, bars, CFG)
        self.assertEqual(r["action"], "EXIT")
        self.assertIn("gapped", r["note"])

    def test_review_prepare_exit_near_time_limit(self):
        bars = self.bars(60)
        position = {"symbol": "X", "shares": 10, "entry": 100.0, "stop": 95.0, "entry_date": bars[30]["d"]}   # 29 sessions held
        self.assertEqual(ex.review_position(position, bars, CFG)["action"], "PREPARE_EXIT")

    def test_review_without_entry_date(self):
        r = ex.review_position({"symbol": "X", "shares": 1, "entry": 100.0, "stop": 95.0}, self.bars(), CFG)
        self.assertEqual(r["action"], "CHECK")

    def test_default_stop_below_entry(self):
        bars = mk([100 + (i % 5) for i in range(60)])
        stop, atr = ex.default_stop(bars, 103.0, CFG)
        self.assertLess(stop, 103.0 - 0.5 * atr + 1e-9)


class TestTradePlan(unittest.TestCase):
    def test_to_tick(self):
        self.assertEqual(tc.to_tick(100.02, "up"), 100.05)
        self.assertEqual(tc.to_tick(100.07, "down"), 100.05)
        self.assertEqual(tc.to_tick(100.03, "nearest"), 100.05)
        self.assertEqual(tc.to_tick(100.05, "up"), 100.05)       # already on the tick: unchanged
        self.assertEqual(tc.to_tick(4105.0, "down"), 4105.0)

    def test_plan_has_entry_stop_three_targets_on_tick(self):
        pl = tc.trade_plan(4100.02, 3899.98, "setup", CFG)
        self.assertEqual(pl["entry"], 4100.05)                     # entry rounds up, stop rounds down
        self.assertEqual(pl["stop"], 3899.95)
        self.assertEqual([t["name"] for t in pl["targets"]], ["T1", "T2", "T3"])
        risk = pl["entry"] - pl["stop"]
        for t, r in zip(pl["targets"], (1, 2, 3)):
            self.assertAlmostEqual(t["price"], pl["entry"] + r * risk, delta=0.05)
            self.assertAlmostEqual(t["price"] * 20, round(t["price"] * 20), places=6)      # lands on a 0.05 tick
        self.assertLess(pl["targets"][0]["price"], pl["targets"][1]["price"])
        self.assertLess(pl["targets"][1]["price"], pl["targets"][2]["price"])
        self.assertIn("above", pl["entry_type"])

    def test_triggered_entry_wording_and_bad_stop(self):
        self.assertIn("near", tc.trade_plan(100.0, 95.0, "triggered", CFG)["entry_type"])
        self.assertIsNone(tc.trade_plan(100.0, 100.0, "setup", CFG))

    def test_custom_target_multiples(self):
        cfg = copy.deepcopy(CFG)
        cfg["shortlist"]["targets_r"] = [1.5, 3.0, 4.5]
        pl = tc.trade_plan(100.0, 95.0, "triggered", cfg)
        self.assertEqual([t["price"] for t in pl["targets"]], [107.5, 115.0, 122.5])

    def test_every_shortlist_pick_carries_a_plan(self):
        scan = load("scripts", "scan.py", "scan_mod")
        cands = [{"symbol": "A", "sector": "IT", "name": "A", "rs_pct": 90, "close": 100, "pct_from_high": -2}]
        fj = {"results": {"A": {"score": 80, "verdict": "PASS", "earnings_score": 50, "flags": []}}}
        pj = {"results": {"A": {"best": {"pattern": "vcp", "state": "setup", "entry": 100.02, "stop": 94.98, "quality": 70}}}}
        out = scan.build_shortlist({"candidates": cands}, fj, pj, {"status": "risk-on"}, CFG)
        pl = out["picks"][0]["plan"]
        self.assertEqual(pl["entry"], 100.05)
        self.assertEqual(pl["stop"], 94.95)
        self.assertEqual(len(pl["targets"]), 3)

    def test_risk_plan_uses_the_tick_rounded_levels(self):
        pk = {"symbol": "A", "sector": "IT", "pattern": {"entry": 100.02, "stop": 94.98, "pattern": "vcp", "state": "setup"},
              "plan": tc.trade_plan(100.02, 94.98, "setup", CFG)}
        d = risk.plan_picks([pk], pf(), CFG, None, {})[0]
        self.assertEqual((d["entry"], d["stop"]), (100.05, 94.95))
        self.assertEqual(list(d["levels"]), ["T1", "T2", "T3"])

    def test_win_chance_gate_blocks_buys_under_the_minimum(self):
        def pk(sym):
            return {"symbol": sym, "sector": sym, "pattern": {"entry": 100.0, "stop": 95.0, "pattern": "vcp", "state": "setup"},
                    "plan": tc.trade_plan(100.0, 95.0, "setup", CFG)}
        self.assertIsNone(CFG["timemachine"]["min_win_chance_pct"])                        # off by default
        off = risk.plan_picks([pk("A"), pk("B"), pk("C")], pf(), CFG, None, {}, win_chances={"A": 80.0, "B": 10.0})
        self.assertEqual([d["verdict"] for d in off], ["GO", "GO", "GO"])
        cfg = copy.deepcopy(CFG)
        cfg["timemachine"]["min_win_chance_pct"] = 75                                         # turned on in config.json
        plan = risk.plan_picks([pk("A"), pk("B"), pk("C")], pf(), cfg, None, {}, win_chances={"A": 80.0, "B": 74.9})
        self.assertEqual([d["verdict"] for d in plan], ["GO", "NO-GO", "NO-GO"])
        self.assertIn("below the 75% minimum", plan[1]["reasons"][0])
        self.assertIn("not computed", plan[2]["reasons"][0])
        self.assertEqual(risk.plan_picks([pk("A")], pf(), cfg, None, {})[0]["verdict"], "GO")   # no win data passed: gate off


class TestMonteCarlo(unittest.TestCase):
    def test_positive_expectancy_mostly_wins(self):
        rs = [2.0, -1.0, 2.5, -1.0, 1.5, -1.0, -1.0, 3.0] * 10
        r = bt.monte_carlo(rs, 1.0, n_paths=500)
        self.assertGreater(r["final_return_pct"]["median"], 0)
        self.assertLess(r["prob_losing_money_pct"], 10)

    def test_negative_expectancy_mostly_loses(self):
        rs = [-1.0, -1.0, 0.5, -1.0, 0.8, -1.0] * 10
        r = bt.monte_carlo(rs, 1.0, n_paths=500)
        self.assertLess(r["final_return_pct"]["median"], 0)
        self.assertGreater(r["prob_losing_money_pct"], 80)

    def test_deterministic_and_risk_scales_drawdown(self):
        rs = [2.0, -1.0, -1.0, 1.0, -1.0, 3.0] * 8
        a, b = bt.monte_carlo(rs, 1.0, 300), bt.monte_carlo(rs, 1.0, 300)
        self.assertEqual(a, b)
        big = bt.monte_carlo(rs, 3.0, 300)
        self.assertLess(big["max_drawdown_pct"]["median"], a["max_drawdown_pct"]["median"])

    def test_empty(self):
        self.assertEqual(bt.monte_carlo([], 1.0)["paths"], 0)

    def test_cli_reads_trades_file(self):
        with open(tc.path("backtest_trades.csv"), "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["sym", "r"])
            for i in range(40):
                w.writerow(["X", 2.0 if i % 3 == 0 else -1.0])
        self.assertEqual(bt.main(["montecarlo", "--paths", "200"]), 0)
        self.assertTrue(os.path.exists(tc.path("montecarlo.json")))


if __name__ == "__main__":
    unittest.main()
