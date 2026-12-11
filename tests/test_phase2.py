"""Offline tests for the optimisation pass and the backtester (synthetic data only):
    python3 -m unittest discover -s tests -v
"""
import copy
import os
import random
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_phase1 import CFG, ROOT, fund, mk, osc, pat, ramp, scan, tc, load  # noqa: E402

bt = load("scripts", "backtest.py", "backtest")
patmod = bt.load_patterns()


class TestIncrementalCache(unittest.TestCase):
    def bars(self, closes, start=0):
        return [{"d": "2026-01-%02d" % (start + i + 1), "o": c, "h": c, "l": c, "c": c, "v": 1} for i, c in enumerate(closes)]

    def test_merge_appends_new_bars(self):
        old, new = self.bars([10, 11, 12, 13]), self.bars([12, 13, 14, 15], start=2)
        m = tc.merge_bars(old, new, keep=100)
        self.assertEqual([b["c"] for b in m], [10, 11, 12, 13, 14, 15])

    def test_merge_refuses_after_split_adjustment(self):
        old, new = self.bars([100, 110, 120, 130]), self.bars([60, 65, 70], start=2)  # history re-adjusted 2:1
        self.assertIsNone(tc.merge_bars(old, new, keep=100))

    def test_merge_refuses_when_gap_too_long(self):
        self.assertIsNone(tc.merge_bars(self.bars([1, 2, 3]), self.bars([4, 5], start=20), keep=100))

    def test_merge_trims_to_keep(self):
        m = tc.merge_bars(self.bars(list(range(1, 11))), self.bars([9, 10, 11, 12], start=8), keep=5)
        self.assertEqual(len(m), 5)
        self.assertEqual(m[-1]["c"], 12)


class TestOptimisations(unittest.TestCase):
    def test_recent_trigger_still_buyable(self):
        closes = ramp(100, 180, 215) + osc(177, 5, 40) + [186, 187, 188]
        vols = [1e6] * (len(closes) - 3) + [2.5e6, 1e6, 1e6]
        res = pat.analyze_bars(mk(closes, vols), CFG)
        names = {(d["pattern"], d["state"]) for d in res["detections"]}
        self.assertIn(("base_breakout", "triggered_recent"), names, res["detections"])
        d = [x for x in res["detections"] if x["state"] == "triggered_recent"][0]
        self.assertEqual(d["days_ago"], 2)
        self.assertEqual(d["entry"], 188)          # entry is today's close, not the old trigger price
        today_only = pat.analyze_bars(mk(closes, vols), CFG, recent_days=0)
        self.assertFalse([x for x in today_only["detections"] if x["state"] == "triggered_recent"])

    def test_recent_trigger_dropped_if_stop_hit(self):
        closes = ramp(100, 180, 215) + osc(177, 5, 40) + [186, 187, 160]
        vols = [1e6] * (len(closes) - 3) + [2.5e6, 1e6, 1e6]
        res = pat.analyze_bars(mk(closes, vols), CFG)
        self.assertFalse([x for x in res["detections"] if x["state"] == "triggered_recent"])

    def test_sector_relative_rescues_low_roce_sector(self):
        rows = [{"symbol": "S%d" % i, "sector": "Capital Goods", "roce": str(v)} for i, v in enumerate([8, 9, 10, 11, 12.5])]
        meds = fund.sector_medians(rows, CFG)["capital goods"]
        self.assertEqual(meds["roce"], 10)
        row = {"symbol": "X", "sector": "Capital Goods", "roce": "13"}
        plain = fund.score_row(row, CFG)
        rel = fund.score_row(row, CFG, meds)
        pr = [x for x in plain["rules"] if x["rule"].startswith("ROCE")][0]
        rr = [x for x in rel["rules"] if x["rule"].startswith("ROCE")][0]
        self.assertFalse(pr["pass"])
        self.assertTrue(rr["pass"])

    def test_sector_relative_does_not_rescue_junk(self):
        meds = {"roce": 3.0}
        r = fund.score_row({"symbol": "J", "sector": "X", "roce": "6"}, CFG, meds)   # 2x median but far below the bar
        self.assertFalse([x for x in r["rules"] if x["rule"].startswith("ROCE")][0]["pass"])

    def test_sector_medians_need_enough_peers(self):
        rows = [{"symbol": "A", "sector": "IT", "roce": "20"}, {"symbol": "B", "sector": "IT", "roce": "22"}]
        self.assertEqual(fund.sector_medians(rows, CFG), {})

    def test_breadth_and_thin_market_rules(self):
        n = 260
        uni = [{"symbol": "U%d" % i, "name": "", "sector": "S%d" % i} for i in range(10)]
        bars = {u["symbol"]: mk(ramp(100, 200, n), [2e6] * n) for u in uni[:3]}
        bars.update({u["symbol"]: mk(ramp(200, 100, n), [2e6] * n) for u in uni[3:]})
        res = scan.run_scan(uni, bars, CFG)
        self.assertAlmostEqual(res["breadth_above_200dma_pct"], 30.0)
        cands = [{"symbol": "A", "sector": "IT", "name": "A", "rs_pct": 90, "close": 1, "pct_from_high": 0}]
        fj = {"results": {"A": {"score": 80, "verdict": "PASS", "earnings_score": 50, "flags": []}}}
        pj = {"results": {"A": {"best": {"pattern": "vcp", "state": "setup", "entry": 1, "stop": 0.9, "quality": 70}}}}
        thin = scan.build_shortlist({"candidates": cands, "breadth_above_200dma_pct": 30}, fj, pj, {"status": "risk-on"}, CFG)
        self.assertEqual(len(thin["picks"]), 1)
        self.assertTrue(any("thin" in n for n in thin["notes"]))
        weak = scan.build_shortlist({"candidates": cands, "breadth_above_200dma_pct": 20}, fj, pj, {"status": "risk-on"}, CFG)
        self.assertEqual(weak["picks"], [])

    def test_rank_normalisation_with_many_candidates(self):
        cands, fr, pr = [], {}, {}
        for i in range(10):
            s = "S%d" % i
            cands.append({"symbol": s, "sector": "Sec%d" % i, "name": s, "rs_pct": 80, "close": 1, "pct_from_high": 0})
            fr[s] = {"score": 70 + i, "verdict": "PASS", "earnings_score": 10 * i, "flags": []}
            pr[s] = {"best": {"pattern": "vcp", "state": "setup", "entry": 1, "stop": .9, "quality": 60 + i}}
        out = scan.build_shortlist({"candidates": cands}, {"results": fr}, {"results": pr}, {"status": "risk-on"}, CFG)
        self.assertTrue(out["scores_rank_normalised"])
        self.assertEqual(out["picks"][0]["symbol"], "S9")


def trending(seed, n=330, slope=0.0016):
    rnd = random.Random(seed)
    c, out = 100.0, []
    for _ in range(n):
        c *= 1 + slope + rnd.gauss(0, 0.01)
        out.append(c)
    return out


class TestBacktestEngine(unittest.TestCase):
    def test_series_matches_live_scanner(self):
        bars = mk(trending(3, 330), [2e6] * 330)
        s = bt.Series(bars)
        for i in (260, 300, 329):
            live = scan.analyze(bars[:i + 1], CFG)
            self.assertEqual(s.trend_ok(i, CFG), live["trend_ok"], i)
            self.assertAlmostEqual(s.rs_raw(i), live["rs_raw"], places=9)
            self.assertAlmostEqual(s.hi52[i], live["high52"], delta=0.01)
            self.assertAlmostEqual(s.lo52[i], live["low52"], delta=0.01)
            self.assertAlmostEqual(s.avg_value_cr(i), live["avg_value_cr"], delta=0.01)

    def test_regime_status(self):
        up, down = bt.Series(mk(ramp(100, 200, 300))), bt.Series(mk(ramp(200, 100, 300)))
        self.assertEqual(bt.regime_status(up, 299), "risk-on")
        self.assertEqual(bt.regime_status(down, 299), "risk-off")

    def _world(self, n_syms=1, regime_down=False):
        series = {"S%d" % i: bt.Series(mk([100.0] * 300)) for i in range(n_syms)}
        dates = series["S0"].d
        bench = bt.Series(mk(ramp(200, 100, 300) if regime_down else ramp(100, 200, 300)))
        return series, dates, bench

    def _params(self, **kw):
        p = copy.deepcopy(CFG["backtest"])
        p.update(min_rs_percentile=0, min_pattern_quality=0, use_regime=False, hold_days=5)
        p.update(kw)
        return p

    def _sig(self, di, sym="S0", pivot=100.0, stop=95.0):
        return {"di": di, "date": "x", "sym": sym, "rs_pct": 90, "pattern": "vcp", "quality": 80, "pivot": pivot,
                "stop": stop, "atr": 2.0, "fwd20": None, "bench_fwd20": None}

    def test_enters_next_session_open_not_signal_close(self):
        series, dates, bench = self._world()
        s = series["S0"]
        s.o[251] = 101.0                       # tomorrow's open differs from the 100 close
        trades, _ = bt.simulate([self._sig(250)], series, dates, bench, self._params())
        self.assertEqual(len(trades), 1)
        self.assertEqual(trades[0]["entry_date"], dates[251])
        self.assertAlmostEqual(trades[0]["entry"], 101.0 * 1.001, places=2)

    def test_gap_through_stop_fills_at_open_and_loses_more_than_1R(self):
        series, dates, bench = self._world()
        s = series["S0"]
        s.o[252], s.h[252], s.l[252], s.c[252] = 90.0, 91.0, 88.0, 89.0
        trades, _ = bt.simulate([self._sig(250)], series, dates, bench, self._params())
        t = trades[0]
        self.assertEqual(t["reason"], "stop")
        self.assertAlmostEqual(t["exit"], 90.0 * 0.999, places=2)
        self.assertLess(t["r"], -1.5)

    def test_time_exit_and_costs(self):
        series, dates, bench = self._world()
        trades, curve = bt.simulate([self._sig(250)], series, dates, bench, self._params())
        t = trades[0]
        self.assertEqual(t["reason"], "time")
        self.assertEqual(t["days"], 5)
        self.assertLess(t["pnl"], 0)            # flat price: slippage and costs make it a small loss
        self.assertAlmostEqual(curve[-1][1], self._params()["start_equity"] + sum(x["pnl"] for x in trades), delta=1.0)
        zero = self._params(cost_pct_round_trip=0.0, slippage_pct_per_side=0.0)
        t0 = bt.simulate([self._sig(250)], series, dates, bench, zero)[0][0]
        self.assertAlmostEqual(t0["pnl"], 0.0, places=0)

    def test_trailing_stop_locks_in_gains(self):
        series, dates, bench = self._world()
        s = series["S0"]
        for k, px in enumerate([104, 108, 112, 116, 120], start=251):
            s.o[k], s.h[k], s.l[k], s.c[k] = px - 1, px + 0.5, px - 1.5, px
        s.o[256], s.h[256], s.l[256], s.c[256] = 119, 119.5, 110, 111      # reversal hits the trailed stop (120 - 3*2 = 114)
        p = self._params(hold_days=30)
        t = bt.simulate([self._sig(250)], series, dates, bench, p)[0][0]
        self.assertEqual(t["reason"], "trail_stop")
        self.assertGreater(t["r"], 0)

    def test_max_positions_cap(self):
        series, dates, bench = self._world(n_syms=3)
        sigs = [self._sig(250, "S%d" % i) for i in range(3)]
        trades, _ = bt.simulate(sigs, series, dates, bench, self._params(max_positions=2))
        self.assertEqual(len(trades), 2)

    def test_regime_filter_blocks_entries(self):
        series, dates, bench = self._world(regime_down=True)
        p = self._params()
        p["use_regime"] = True
        self.assertEqual(bt.simulate([self._sig(250)], series, dates, bench, p)[0], [])
        p["use_regime"] = False
        self.assertEqual(len(bt.simulate([self._sig(250)], series, dates, bench, p)[0]), 1)

    def test_gap_above_pivot_skips_entry(self):
        series, dates, bench = self._world()
        series["S0"].o[251] = 110.0            # gaps 10% over the pivot: too late to chase
        self.assertEqual(bt.simulate([self._sig(250)], series, dates, bench, self._params())[0], [])

    def test_drawdown_and_stats(self):
        self.assertAlmostEqual(bt.drawdown([100, 120, 90, 130]), -25.0)
        st = bt.trade_stats([{"r": 2, "days": 4}, {"r": -1, "days": 6}, {"r": -1, "days": 5}])
        self.assertEqual(st["trades"], 3)
        self.assertAlmostEqual(st["avg_R"], 0.0)
        self.assertAlmostEqual(st["profit_factor"], 1.0)


class TestBacktestPipeline(unittest.TestCase):
    def test_signal_generation_finds_breakout_and_end_to_end_run(self):
        n = 256
        series = {"BRK": bt.Series(mk(ramp(100, 180, 215) + osc(177, 5, 40) + [186], [2e6] * 255 + [5e6]))}
        for i in range(12):
            series["T%d" % i] = bt.Series(mk(ramp(100, 150 + 5 * i, n), [2e6] * n))
        dates = sorted(series["BRK"].d)
        bench = bt.Series(mk(ramp(100, 200, n)))
        sigs = bt.generate_signals(series, dates, bench, CFG, patmod, min_rs=0)
        brk = [g for g in sigs if g["sym"] == "BRK" and g["pattern"] == "base_breakout"]
        self.assertTrue(brk)
        self.assertEqual(brk[-1]["date"], dates[-1])
        self.assertLess(brk[-1]["stop"], brk[-1]["pivot"])

        os.environ["TRADER_DIR"] = tc.trader_dir()
        p = copy.deepcopy(CFG["backtest"])
        trades, curve = bt.simulate(sigs, series, dates, bench, p)
        rep = bt.build_report(trades, curve, sigs, dates, bench, p)
        self.assertIn("in_sample", rep)
        self.assertIn("out_of_sample", rep)
        self.assertIn("benchmark_buy_hold", rep)

    def test_report_handles_no_trades(self):
        rep = bt.build_report([], [], [], ["2026-01-01"], None, copy.deepcopy(CFG["backtest"]))
        self.assertEqual(rep["overall"]["trades"], 0)


if __name__ == "__main__":
    unittest.main()
