"""Offline tests for the Phase 1 skills (scanner, fundamentals, patterns).

They use synthetic price series and fixture CSVs, so they need no network:
    python3 -m unittest discover -s tests -v
"""
import datetime
import hashlib
import importlib.util
import math
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.environ["TRADER_DIR"] = tempfile.mkdtemp(prefix="trader_test_")


def load(folder, filename, name):
    p = os.path.join(ROOT, folder, filename)
    sys.path.insert(0, os.path.dirname(p))
    spec = importlib.util.spec_from_file_location(name, p)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


tc = load("scripts", "trader_common.py", "trader_common")
scan = load("scripts", "scan.py", "scan")
fund = load("scripts", "fundamentals.py", "fundamentals")
pat = load("scripts", "patterns.py", "patterns")
CFG = tc.load_config()


# ---------- synthetic data ----------
def ramp(a, b, n):
    return [a + (b - a) * i / (n - 1) for i in range(n)]


def mk(closes, vols=None, spread=0.005):
    bars, prev = [], closes[0]
    d0 = datetime.date(2025, 6, 1)
    for i, c in enumerate(closes):
        bars.append({"d": (d0 + datetime.timedelta(days=i)).isoformat(), "o": prev,
                     "h": max(prev, c) * (1 + spread), "l": min(prev, c) * (1 - spread), "c": c,
                     "v": vols[i] if vols else 1e6})
        prev = c
    return bars


def osc(center, amp, n, step=0.9):
    return [center + amp * math.sin(i * step) for i in range(n)]


def cycle(center, amp, n):
    """One full sine cycle: starts and ends at the centre, so segments join without gaps."""
    return [center + amp * math.sin(2 * math.pi * i / n) for i in range(n)]


class TestShared(unittest.TestCase):
    def test_single_shared_module(self):
        found = [os.path.join(dp, f) for dp, _, fs in os.walk(ROOT) for f in fs if f == "trader_common.py"]
        self.assertEqual(len(found), 1, found)

    def test_indicators(self):
        self.assertAlmostEqual(tc.sma([1, 2, 3, 4], 2), 3.5)
        self.assertAlmostEqual(tc.pct(110, 100), 0.10)
        self.assertAlmostEqual(tc.ema_last([5.0] * 30, 10), 5.0)


class TestPatterns(unittest.TestCase):
    def test_breakout_triggered(self):
        closes = ramp(100, 180, 215) + osc(177, 5, 40) + [186]
        vols = [1e6] * (len(closes) - 1) + [2.5e6]
        res = pat.analyze_bars(mk(closes, vols), CFG)
        d = [x for x in res["detections"] if x["pattern"] == "base_breakout"]
        self.assertTrue(d, res)
        self.assertEqual(d[0]["state"], "triggered")
        self.assertTrue(d[0]["risk_ok"])
        self.assertLess(d[0]["stop"], d[0]["entry"])

    def test_breakout_on_light_volume_is_not_triggered(self):
        closes = ramp(100, 180, 215) + osc(177, 5, 40) + [186]
        res = pat.analyze_bars(mk(closes), CFG)  # flat volume -> ratio ~1
        d = [x for x in res["detections"] if x["pattern"] == "base_breakout"]
        self.assertTrue(d)
        self.assertEqual(d[0]["state"], "weak_breakout")
        self.assertFalse(res["best"] and res["best"]["pattern"] == "base_breakout")

    def test_breakout_setup_below_pivot(self):
        closes = ramp(100, 180, 215) + osc(177, 5, 40) + [181]
        res = pat.analyze_bars(mk(closes), CFG)
        d = [x for x in res["detections"] if x["pattern"] == "base_breakout"]
        self.assertTrue(d, res)
        self.assertEqual(d[0]["state"], "setup")

    def test_downtrend_has_no_patterns(self):
        res = pat.analyze_bars(mk(ramp(200, 100, 260)), CFG)
        self.assertEqual(res["detections"], [])
        self.assertIsNone(res["best"])

    def test_vcp_setup(self):
        closes = ramp(100, 160, 220) + cycle(165, 13, 10) + cycle(165, 6.5, 10) + cycle(165, 2.5, 9) + [165]
        vols = [1e6] * 240 + [0.6e6] * 10
        res = pat.analyze_bars(mk(closes, vols), CFG)
        d = [x for x in res["detections"] if x["pattern"] == "vcp"]
        self.assertTrue(d, res)
        self.assertIn(d[0]["state"], ("setup", "triggered"))

    def test_high_tight_flag(self):
        closes = ramp(100, 150, 215) + ramp(150, 195, 20) + osc(191, 3, 9) + [198]
        vols = [1e6] * (len(closes) - 1) + [2.5e6]
        res = pat.analyze_bars(mk(closes, vols), CFG)
        d = [x for x in res["detections"] if x["pattern"] == "high_tight_flag"]
        self.assertTrue(d, res)
        self.assertEqual(d[0]["state"], "triggered")

    def test_pullback_to_ema(self):
        base = ramp(100, 200, 225) + ramp(200, 240, 10)       # long uptrend + sharp extension
        fall = ramp(240, 215, 12)                                 # orderly pullback
        closes = base + fall + [221]                              # bounce off the 21 EMA
        bars = mk(closes)
        ctx = pat.context(bars)
        res = pat.analyze_bars(bars, CFG)
        d = [x for x in res["detections"] if x["pattern"] == "pullback"]
        self.assertTrue(d, (res, ctx["ema21"], ctx["close"]))
        self.assertIn(d[0]["state"], ("setup", "triggered"))

    def test_too_wide_risk_is_not_best(self):
        cfg = tc.load_config()
        cfg["patterns"]["max_risk_pct"] = 0.5
        closes = ramp(100, 180, 215) + osc(177, 5, 40) + [186]
        vols = [1e6] * (len(closes) - 1) + [2.5e6]
        res = pat.analyze_bars(mk(closes, vols), cfg)
        self.assertIsNone(res["best"])

    def test_short_history(self):
        self.assertIn("error", pat.analyze_bars(mk(ramp(1, 2, 100)), CFG))


class TestScanner(unittest.TestCase):
    def setUp(self):
        self.universe = [{"symbol": s, "name": s, "sector": sec} for s, sec in
                         [("UP1", "IT"), ("UP2", "IT"), ("UP3", "Auto"), ("WEAK", "Auto"), ("DOWN", "Metals"),
                          ("ILLIQ", "Metals"), ("SHORT", "Banks")]]
        n = 260
        self.bars = {
            "UP1": mk(ramp(100, 300, n), [2e6] * n),
            "UP2": mk(ramp(100, 250, n), [2e6] * n),
            "UP3": mk(ramp(100, 200, n), [2e6] * n),
            "WEAK": mk(ramp(100, 110, n), [2e6] * n),
            "DOWN": mk(ramp(200, 100, n), [2e6] * n),
            "ILLIQ": mk(ramp(100, 400, n), [1e3] * n),
            "SHORT": mk(ramp(100, 200, 100), [2e6] * 100),
        }

    def test_universe_parser(self):
        text = ("Company Name,Industry,Symbol,Series,ISIN Code\n"
                "Reliance Industries Ltd.,Oil Gas & Consumable Fuels,RELIANCE,EQ,INE002A01018\n"
                "Some Debt Series,Finance,XYZ,BE,INE000000000\n")
        rows = scan.parse_universe(text)
        self.assertEqual([r["symbol"] for r in rows], ["RELIANCE"])
        self.assertEqual(rows[0]["sector"], "Oil Gas & Consumable Fuels")

    def test_scan_gates(self):
        res = scan.run_scan(self.universe, self.bars, CFG)
        syms = [m["symbol"] for m in res["candidates"]]
        self.assertEqual(syms[0], "UP1")
        self.assertIn("UP2", syms)
        self.assertNotIn("DOWN", syms)       # fails trend
        self.assertNotIn("ILLIQ", syms)      # fails liquidity
        self.assertNotIn("SHORT", syms)      # not enough history
        self.assertNotIn("WEAK", syms)       # low relative strength
        self.assertEqual(res["analyzed"], 6)
        self.assertEqual(res["liquid"], 5)

    def test_percentiles(self):
        r = scan.percentile_ranks({"a": 1, "b": 2, "c": 3})
        self.assertEqual((r["a"], r["b"], r["c"]), (0.0, 50.0, 100.0))

    def test_regime(self):
        self.assertEqual(scan.regime_from_bars(mk(ramp(100, 200, 260)))["status"], "risk-on")
        self.assertEqual(scan.regime_from_bars(mk(ramp(200, 100, 260)))["status"], "risk-off")

    def _inputs(self):
        scan_json = {"candidates": [
            {"symbol": "A", "sector": "IT", "name": "A", "rs_pct": 95, "close": 100, "pct_from_high": -2},
            {"symbol": "B", "sector": "IT", "name": "B", "rs_pct": 90, "close": 100, "pct_from_high": -3},
            {"symbol": "C", "sector": "IT", "name": "C", "rs_pct": 85, "close": 100, "pct_from_high": -4},
            {"symbol": "D", "sector": "Auto", "name": "D", "rs_pct": 80, "close": 100, "pct_from_high": -5},
            {"symbol": "E", "sector": "Auto", "name": "E", "rs_pct": 99, "close": 100, "pct_from_high": -1}]}
        f = lambda s, v="PASS", q=80: {"score": q, "verdict": v, "earnings_score": 60, "flags": []}  # noqa: E731
        fund_json = {"results": {"A": f("A"), "B": f("B"), "C": f("C"), "D": f("D"), "E": f("E", "FAIL", 40)}}
        p = lambda q: {"best": {"pattern": "vcp", "state": "setup", "entry": 101, "stop": 95, "quality": q}}  # noqa: E731
        pats_json = {"results": {"A": p(80), "B": p(70), "C": p(90), "D": p(60), "E": p(95)}}
        return scan_json, fund_json, pats_json

    def test_shortlist_sector_cap_and_fundamental_filter(self):
        s, f, p = self._inputs()
        cfg = tc.load_config()
        cfg["shortlist"]["max_per_sector"] = 2
        out = scan.build_shortlist(s, f, p, {"status": "risk-on"}, cfg)
        syms = [r["symbol"] for r in out["picks"]]
        self.assertNotIn("E", syms)                     # fails fundamentals despite top RS
        self.assertEqual(sum(1 for r in out["picks"] if r["sector"] == "IT"), 2)
        self.assertIn("D", syms)

    def test_shortlist_blocked_in_risk_off(self):
        s, f, p = self._inputs()
        out = scan.build_shortlist(s, f, p, {"status": "risk-off"}, CFG)
        self.assertEqual(out["picks"], [])
        self.assertTrue(out["notes"])

    def test_shortlist_results_blackout(self):
        s, f, p = self._inputs()
        out = scan.build_shortlist(s, f, p, {"status": "risk-on"}, CFG, blackout={"A": "results on 2026-11-02"})
        self.assertNotIn("A", [r["symbol"] for r in out["picks"]])


class TestFundamentals(unittest.TestCase):
    GOOD = {"symbol": "GOOD", "sector": "IT Services", "roce": "28", "roe": "22", "debt_to_equity": "0.1",
            "interest_coverage": "40", "sales_cagr_3y": "16", "profit_cagr_3y": "18", "sales_yoy_q": "14",
            "pat_yoy_q": "20", "cfo": "900", "net_profit": "1000", "piotroski": "8", "promoter_pledge": "0",
            "promoter_holding_change": "0.1", "pe": "24", "sector_pe": "28"}

    def test_good_company_passes(self):
        r = fund.score_row(self.GOOD, CFG)
        self.assertEqual(r["verdict"], "PASS")
        self.assertGreaterEqual(r["score"], 90)
        self.assertAlmostEqual(r["coverage"], 1.0)

    def test_cfo_to_pat_derived(self):
        r = fund.score_row(dict(self.GOOD), CFG)
        rule = [x for x in r["rules"] if x["rule"].startswith("Cash from operations")][0]
        self.assertAlmostEqual(rule["value"], 0.9)

    def test_pledge_is_hard_fail(self):
        row = dict(self.GOOD, promoter_pledge="40")
        r = fund.score_row(row, CFG)
        self.assertEqual(r["verdict"], "FAIL")
        self.assertTrue(r["flags"])

    def test_profit_without_cash_is_hard_fail(self):
        row = dict(self.GOOD, cfo="200")
        self.assertEqual(fund.score_row(row, CFG)["verdict"], "FAIL")

    def test_missing_data_is_incomplete_not_pass(self):
        row = {"symbol": "THIN", "sector": "Auto", "roce": "30", "debt_to_equity": "0.2"}
        r = fund.score_row(row, CFG)
        self.assertEqual(r["verdict"], "INCOMPLETE")
        self.assertLess(r["coverage"], 0.6)

    def test_bank_uses_financial_rules(self):
        row = {"symbol": "BANKX", "sector": "Private Sector Bank", "roa": "1.8", "roe": "16", "gnpa": "1.5", "car": "18",
               "sales_cagr_3y": "15", "profit_cagr_3y": "22", "sales_yoy_q": "12", "pat_yoy_q": "18",
               "promoter_pledge": "0", "promoter_holding_change": "0"}
        r = fund.score_row(row, CFG)
        self.assertEqual(r["type"], "financial")
        self.assertEqual(r["verdict"], "PASS")
        self.assertFalse(any("Debt/equity" in x["rule"] for x in r["rules"]))

    def test_screener_style_headers_and_numbers(self):
        raw = {"Name": "Tata Consultancy", "NSE Code": "tcs", "ROCE": "58.5 %", "Debt to equity": "0.09",
               "Sales growth 3Years": "13.2", "Profit growth 3Years": "12.9", "Piotroski score": "7",
               "Pledged percentage": "0.00", "Mystery Column": "1"}
        mapped, unmapped = fund.map_row(raw)
        self.assertEqual(mapped["symbol"], "tcs")
        self.assertEqual(fund.num(mapped["roce"]), 58.5)
        self.assertEqual(unmapped, ["Mystery Column"])

    def test_csv_roundtrip(self):
        p = os.path.join(tc.trader_dir(), "f.csv")
        with open(p, "w") as f:
            f.write("NSE Code,Name,ROCE,Debt to equity,Pledged percentage\nabc,ABC Ltd,20,0.3,0\n")
        rows, _ = fund.load_rows(p)
        self.assertEqual(rows[0]["symbol"], "ABC")


if __name__ == "__main__":
    unittest.main()
