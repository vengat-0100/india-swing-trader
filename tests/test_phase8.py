"""Phase 8: validation gate, survivorship (point-in-time membership, delisted exits, stress test), corporate-action-adjusted data."""
import datetime
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
import trader_common as tc  # noqa: E402
import backtest as bt  # noqa: E402
import validate as vd  # noqa: E402

CFG = {}


def stats(n, wr, win, loss, avg=None):
    avg = avg if avg is not None else wr / 100 * win - (1 - wr / 100) * abs(loss)
    gain, ls = wr / 100 * n * win, (1 - wr / 100) * n * abs(loss)
    return {"trades": n, "win_rate_pct": wr, "avg_win_R": win, "avg_loss_R": -abs(loss), "avg_R": round(avg, 3), "profit_factor": round(gain / ls, 2)}


def good_report():
    return {"overall": stats(300, 45, 2.0, 1.0), "in_sample": stats(200, 45, 2.0, 1.0), "out_of_sample": stats(100, 45, 2.0, 1.0),
            "equity": {"max_drawdown_pct": -14.0}, "oos_starts": "2025-01-01",
            "by_year": {"2022": stats(60, 45, 2, 1), "2023": stats(80, 45, 2, 1), "2024": stats(80, 45, 2, 1), "2025": stats(80, 45, 2, 1)}}


MC_OK = {"paths": 100, "prob_losing_money_pct": 3.0, "max_drawdown_pct": {"bad_case_p5": -12.0}}


class GateTests(unittest.TestCase):
    def test_good_report_validates(self):
        v = vd.evaluate(good_report(), MC_OK, CFG, {"point_in_time": False})
        self.assertEqual(v["status"], "VALIDATED", v["failed"])
        self.assertIn("NOT corrected", v["survivorship_note"])

    def test_negative_expectancy_fails(self):
        r = good_report()
        r["out_of_sample"] = stats(100, 30, 2.0, 1.0)            # avg R about -0.1
        v = vd.evaluate(r, MC_OK, CFG, {})
        self.assertEqual(v["status"], "NOT_VALIDATED")
        self.assertIn("out-of-sample average R (after costs)", v["failed"])

    def test_few_trades_is_insufficient_not_pass(self):
        r = good_report()
        r["out_of_sample"] = stats(10, 60, 2.0, 1.0)
        self.assertEqual(vd.evaluate(r, MC_OK, CFG, {})["status"], "INSUFFICIENT_DATA")

    def test_edge_decay_out_of_sample_fails(self):
        r = good_report()
        r["in_sample"] = stats(200, 55, 2.5, 1.0)                # strong in-sample
        r["out_of_sample"] = stats(100, 40, 2.0, 1.0)            # avg R 0.2, well below half of in-sample
        v = vd.evaluate(r, MC_OK, CFG, {})
        self.assertIn("out-of-sample keeps in-sample edge", v["failed"])

    def test_deep_drawdown_and_montecarlo_fail(self):
        r = good_report()
        r["equity"] = {"max_drawdown_pct": -40.0}
        mc = {"paths": 100, "prob_losing_money_pct": 35.0, "max_drawdown_pct": {"bad_case_p5": -45.0}}
        v = vd.evaluate(r, mc, CFG, {})
        for name in ("max drawdown", "Monte-Carlo chance of losing money", "Monte-Carlo bad-case drawdown (p5)"):
            self.assertIn(name, v["failed"])

    def test_survivorship_stress_can_flip_a_marginal_pass(self):
        r = good_report()
        r["out_of_sample"] = stats(100, 40, 2.0, 1.0)            # avg R 0.2 -> passes plain gates
        r["in_sample"] = stats(200, 40, 2.0, 1.0)
        self.assertEqual(vd.evaluate(r, MC_OK, CFG, {})["status"], "VALIDATED")
        v = vd.evaluate(r, MC_OK, {"validation": {"ghost_pct": 20.0}}, {})   # if 1 in 5 trades were collapsed names
        self.assertIn("survivorship stress (out-of-sample avg R)", v["failed"])

    def test_luck_gate_rejects_noisy_edge(self):
        r = good_report()
        r["out_of_sample"] = dict(stats(100, 45, 2.0, 1.0), r_stderr=0.25)    # avg R 0.35, lower bound 0.35 - 0.41 < 0
        v = vd.evaluate(r, MC_OK, CFG, {})
        self.assertIn("out-of-sample edge is distinguishable from luck", v["failed"])
        r["out_of_sample"]["r_stderr"] = 0.10
        self.assertEqual(vd.evaluate(r, MC_OK, CFG, {})["status"], "VALIDATED")

    def test_trade_stats_has_stderr(self):
        st = bt.trade_stats([{"r": 1.0, "days": 5}, {"r": -1.0, "days": 5}, {"r": 2.0, "days": 5}, {"r": -0.5, "days": 5}])
        self.assertAlmostEqual(st["r_stderr"], 0.6884, places=3)

    def test_stress_math(self):
        st = stats(100, 50, 2.0, 1.0)                            # avg R 0.5
        s = vd.stress_stats(st, 10.0, -2.0)
        self.assertAlmostEqual(s["avg_R"], 0.9 * 0.5 + 0.1 * -2.0, places=3)
        self.assertLess(s["profit_factor"], st["profit_factor"])

    def test_config_overrides_thresholds(self):
        r = good_report()
        v = vd.evaluate(r, MC_OK, {"validation": {"min_oos_avg_r": 5.0}}, {})
        self.assertEqual(v["status"], "NOT_VALIDATED")

    def test_status_line_tones(self):
        today = datetime.date(2026, 11, 10)
        self.assertEqual(vd.status_line(None, CFG, today)[1], "warn")
        ok = {"status": "VALIDATED", "generated": "2026-11-01T10:00:00", "data_from": "a", "data_to": "b", "survivorship_note": "x"}
        self.assertEqual(vd.status_line(ok, CFG, today)[1], "good")
        old = dict(ok, generated="2026-08-01T10:00:00")
        self.assertIn("re-run", vd.status_line(old, CFG, today)[0])
        bad = {"status": "NOT_VALIDATED", "failed": ["max drawdown"], "generated": "2026-11-01T10:00:00"}
        self.assertEqual(vd.status_line(bad, CFG, today)[1], "bad")


class SurvivorshipTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        os.environ["TRADER_DIR"] = self.tmp

    def test_membership_file(self):
        with open(os.path.join(self.tmp, "universe_history.csv"), "w") as f:
            f.write("symbol,added,removed\nAAA,2020-01-01,2022-06-30\nBBB,2021-01-01,\n")
        m = bt.load_membership()
        self.assertTrue(bt.is_member(m, "AAA", "2022-06-30"))
        self.assertFalse(bt.is_member(m, "AAA", "2022-07-01"))
        self.assertFalse(bt.is_member(m, "BBB", "2020-12-31"))
        self.assertTrue(bt.is_member(m, "BBB", "2026-01-01"))
        self.assertTrue(bt.is_member(m, "ZZZ", "2026-01-01"))     # not in the file: lenient
        self.assertTrue(bt.is_member(None, "AAA", "1999-01-01"))  # no file: everyone

    def test_no_membership_file_returns_none(self):
        self.assertIsNone(bt.load_membership())

    def test_extra_history_loads_delisted_names(self):
        os.makedirs(os.path.join(self.tmp, "extra_history"))
        d = datetime.date(2022, 1, 3)
        rows = ["date,open,high,low,close,volume"]
        n = 0
        while n < 320:
            if d.weekday() < 5:
                rows.append("%s,10,11,9,10,1000" % d.isoformat())
                n += 1
            d += datetime.timedelta(days=1)
        open(os.path.join(self.tmp, "extra_history", "dead.csv"), "w").write("\n".join(rows))
        series = {}
        self.assertEqual(bt.load_extra_history(series), 1)
        self.assertIn("DEAD", series)

    def test_series_that_ends_early_is_force_sold_with_haircut(self):
        import datetime as dt
        dates, d = [], dt.date(2025, 1, 1)
        while len(dates) < 40:
            if d.weekday() < 5:
                dates.append(d.isoformat())
            d += dt.timedelta(days=1)
        def mk(n):
            return bt.Series([{"d": x, "o": 100.0, "h": 101.0, "l": 99.5, "c": 100.0, "v": 1e6} for x in dates[:n]])
        series = {"DEAD": mk(15), "LIVE": mk(40)}
        sig = [{"sym": "DEAD", "di": 5, "pivot": 100.0, "stop": 95.0, "atr": 2.0, "pattern": "base_breakout", "quality": 90, "rs_pct": 95,
                "fwd20": None, "bench_fwd20": None}]
        p = dict(tc.load_config()["backtest"], use_regime=False)
        trades, curve = bt.simulate(sig, series, dates, None, p)
        self.assertEqual(len(trades), 1)
        self.assertEqual(trades[0]["reason"], "data_ended")
        self.assertLess(trades[0]["r"], -0.5)                      # roughly -(10% haircut / 5% stop distance) = -2R, minus costs


if __name__ == "__main__":
    unittest.main()
