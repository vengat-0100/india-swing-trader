"""Phase 12: fundamentals from the local screener-mcp server (offline, fake server client shaped like the real tool envelopes)."""
import datetime
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
import trader_common as tc  # noqa: E402
import fundamentals as fnd  # noqa: E402
import screener_mcp as sm  # noqa: E402

CFG = tc.load_config()
TODAY = datetime.date(2026, 12, 4)


def env(data, status="ok", **kw):
    return dict({"status": status, "partial": status != "ok", "warnings": [], "data": data}, **kw)


def rows(**kv):
    return {"rows": [{"label": k.replace("_", " "), "values": v} for k, v in kv.items()]}


OV = {"symbol": "DEMO", "name": "Demo Ltd", "sectors": ["Information Technology", "IT Services"],
      "key_ratios": {"Stock P/E": 24.5, "ROCE": 22.1, "ROE": 18.0, "Market Cap": 5000}}
PL = {"years": ["Mar 2022", "Mar 2023", "Mar 2024", "Mar 2025", "Mar 2026"],
      "rows": [{"label": "Sales+", "values": [200, 250, 300, 400, 450]}, {"label": "Interest", "values": [3, 3, 4, 4, 5]},
               {"label": "Profit before tax", "values": [30, 40, 50, 55, 61]}, {"label": "Net Profit+", "values": [20, 28, 35, 40, 46]}]}
BS = rows(Equity_Capital=[50, 50], Reserves=[150, 200], Borrowings=[40, 50], Total_Assets=[600, 750])
CF = rows(Cash_from_Operating_Activity=[30, 40])
QR = rows(Sales=[100, 105, 110, 115, 120], Net_Profit=[10, 11, 12, 13, 15])
SH = {"rows": [{"label": "Promoters", "values": [60.0, 59.9, 59.8, 59.5, 59.0]}],
      "pledge": {"status": "reported", "pledged_pct_of_promoter_holding": 12.5}}
FLAGS = {"flags": [{"check": "Promoter pledge", "severity": "warning", "finding": "pledged"}], "clean_checks": ["a", "b"]}


class Fake:
    def __init__(self, fail=(), down=False, empty=()):
        self.fail, self.down, self.empty, self.calls = set(fail), down, set(empty), []

    def tools(self):
        if self.down:
            raise RuntimeError("connection refused")
        return {"get_company_overview": {}, "get_financials": {}}

    def call(self, name, args=None):
        args = args or {}
        self.calls.append((name, args.get("statement")))
        if name in self.fail:
            raise RuntimeError("tool %s failed" % name)
        if name in self.empty:
            return {"status": "error", "partial": True, "data": None, "reason": "Cannot reach the data source", "warnings": []}
        if name == "get_company_overview":
            return env(OV)
        if name == "get_financials":
            return env({"profit_loss": PL, "balance_sheet": BS, "cash_flow": CF, "ratios": rows(Debt_to_equity=[0.2, 0.2])}[args["statement"]])
        if name == "get_quarterly_results":
            return env(QR)
        if name == "get_shareholding_pattern":
            return env(SH)
        if name == "analyze_red_flags":
            return env(FLAGS)
        raise AssertionError(name)


class TestBuildRow(unittest.TestCase):
    def test_row_from_tool_data(self):
        row, flags, warns = sm.fetch_row("demo", Fake(), tuple(fnd.SECTOR_INDEX))
        self.assertEqual(row["symbol"], "DEMO")
        self.assertEqual((row["roce"], row["roe"], row["pe"]), (22.1, 18.0, 24.5))
        self.assertEqual(row["sector"], "Information Technology")
        self.assertEqual(row["sales_cagr_3y"], round(((450 / 250.0) ** (1 / 3.0) - 1) * 100, 1))
        self.assertEqual(row["sales_yoy_q"], 20.0)           # 120 vs 100 four quarters earlier
        self.assertEqual(row["pat_yoy_q"], 50.0)
        self.assertEqual(row["cfo"], 40.0)
        self.assertEqual(row["debt_to_equity"], 0.2)         # the server's own ratio wins
        self.assertEqual(row["interest_coverage"], round((61 + 5) / 5.0, 1))
        self.assertEqual(row["promoter_pledge"], 12.5)
        self.assertEqual(row["promoter_holding"], 59.0)
        self.assertEqual(row["promoter_holding_change"], -1.0)
        self.assertEqual(len(flags), 1)

    def test_no_pledge_flag_is_not_a_pass_and_no_promoter_is(self):
        sh = dict(SH, pledge={"status": "not_flagged", "note": "x"})
        row = sm.build_row("D", OV, PL, BS, CF, QR, sh)
        self.assertIsNone(row["promoter_pledge"])             # "not flagged" may hide a small pledge: stays unchecked
        sh = {"rows": [], "pledge": {"status": "not_applicable"}}
        self.assertEqual(sm.build_row("D", OV, PL, BS, CF, QR, sh)["promoter_pledge"], 0.0)

    def test_lender_skips_leverage(self):
        bs = rows(Equity_Capital=[50, 50], Reserves=[150, 200], Borrowings=[400, 500], Deposits=[3000, 4000], Total_Assets=[6000, 7500])
        row = sm.build_row("B", dict(OV, sectors=["Financial Services"]), PL, bs, CF, QR, SH)
        self.assertNotIn("debt_to_equity", row)

    def test_short_history_gives_blank_not_zero(self):
        pl = {"rows": [{"label": "Sales", "values": [100, 110]}, {"label": "Net Profit", "values": [10, 11]}]}
        row = sm.build_row("D", OV, pl, BS, CF, rows(Sales=[1, 2], Net_Profit=[1, 2]), SH)
        self.assertIsNone(row["sales_cagr_3y"])
        self.assertIsNone(row["sales_yoy_q"])

    def test_error_envelope_raises(self):
        with self.assertRaises(RuntimeError):
            sm.fetch_row("D", Fake(empty=("get_company_overview",)))


class TestFetchIntegration(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        os.environ["TRADER_DIR"] = self.tmp

    def tearDown(self):
        os.environ.pop("TRADER_DIR", None)

    def test_fetch_uses_server_and_stores_flags(self):
        fake = Fake()
        fetched, kept, failed = fnd.fetch(["DEMO"], CFG, get=lambda u: (_ for _ in ()).throw(AssertionError("page read")), today=TODAY,
                                          pe_lookup=lambda ix: 30.0, mcp_client=fake)
        self.assertEqual((fetched, kept, failed), (["DEMO"], [], {}))
        rows_, _ = fnd.load_rows(tc.path("fundamentals.csv"))
        r = rows_[0]
        self.assertEqual(r["source"], "screener_mcp")
        self.assertEqual(float(r["promoter_pledge"]), 12.5)
        self.assertEqual(float(r["sector_pe"]), 30.0)                # sector P/E from the NSE index still fills in
        self.assertEqual(tc.read_json("screener_flags.json")["DEMO"]["flags"][0]["check"], "Promoter pledge")

    def test_server_down_falls_back_to_pages(self):
        import test_phase11 as p11
        pages = {"https://www.screener.in/company/DEMO/consolidated/": p11.page().encode()}
        get = lambda u: pages[u]  # noqa: E731
        fetched, kept, failed = fnd.fetch(["DEMO"], CFG, get=get, sleep=lambda s: None, today=TODAY, pe_lookup=lambda ix: None,
                                          mcp_client=Fake(down=True))
        self.assertEqual(fetched, ["DEMO"])
        rows_, _ = fnd.load_rows(tc.path("fundamentals.csv"))
        self.assertEqual(rows_[0]["source"], "screener_page")

    def test_one_failing_stock_falls_back_for_that_stock_only(self):
        import test_phase11 as p11
        pages = {"https://www.screener.in/company/DEMO/consolidated/": p11.page().encode()}
        fetched, kept, failed = fnd.fetch(["DEMO"], CFG, get=lambda u: pages[u], sleep=lambda s: None, today=TODAY,
                                          pe_lookup=lambda ix: None, mcp_client=Fake(empty=("get_quarterly_results",)))
        self.assertEqual(fetched, ["DEMO"])
        self.assertEqual(fnd.load_rows(tc.path("fundamentals.csv"))[0][0]["source"], "screener_page")

    def test_fetched_rows_refresh_weekly_manual_rows_win(self):
        old = (TODAY - datetime.timedelta(days=10)).isoformat()
        self.assertTrue(fnd.needs_fetch({"source": "screener_mcp", "as_of": old}, TODAY, 100))
        self.assertFalse(fnd.needs_fetch({"source": "manual", "as_of": old}, TODAY, 100))

    def test_disabled_in_config_means_no_server_use(self):
        cfg = dict(CFG, screener_mcp={"enabled": False})
        self.assertFalse(sm.available(cfg, Fake()))
        self.assertEqual(fnd._mcp_source(cfg, Fake()), (None, None))


if __name__ == "__main__":
    unittest.main()
