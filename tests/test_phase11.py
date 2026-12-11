"""Phase 11: automatic fundamentals (Screener.in public pages + NSE MCP sector P/E), offline with synthetic pages."""
import datetime
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
import trader_common as tc  # noqa: E402
import screener  # noqa: E402
import fundamentals as fnd  # noqa: E402

CFG = tc.load_config()
TODAY = datetime.date(2026, 11, 12)


def _table(sid, cols, rows):
    head = "<tr><th class=\"text\"></th>" + "".join("<th>%s</th>" % c for c in cols) + "</tr>"
    body = "".join("<tr><td class=\"text\"><button>%s&nbsp;<span>+</span></button></td>%s</tr>"
                   % (k, "".join("<td>%s</td>" % ("" if v is None else "{:,}".format(v)) for v in vals)) for k, vals in rows)
    return '<section id="%s"><table class="data-table"><thead>%s</thead><tbody>%s</tbody></table></section>' % (sid, head, body)


def page(lender=False, quarters=True, gnpa=None):
    q = [("Revenue" if lender else "Sales", [100, 105, 110, 115, 120]), ("Net Profit", [10, 11, 12, 13, 15])]
    if lender:
        q.append(("Gross NPA %", gnpa or [None] * 5))
    bs = [("Equity Capital", [50, 50]), ("Reserves", [150, 200]), ("Borrowings", [40, 50]), ("Total Assets", [600, 750])]
    if lender:
        bs.append(("Deposits", [300, 400]))
    return "".join([
        "<h1 class=\"h2\">Demo Ltd</h1>",
        '<ul id="top-ratios"><li><span class="name">Stock P/E</span><span class="value"><span class="number">24.5</span></span></li>'
        '<li><span class="name">ROCE</span><span class="value"><span class="number">22.1</span> %</span></li>'
        '<li><span class="name">ROE</span><span class="value"><span class="number">18.0</span> %</span></li></ul>',
        '<section id="peers"><a href="/market/IN08/" title="Broad Sector">IT</a><a href="/market/IN08/IN0801/" title="Sector">Information Technology</a></section>',
        _table("quarters", ["Sep 2025", "Dec 2025", "Mar 2026", "Jun 2026", "Sep 2026"], q) if quarters else '<section id="quarters"></section>',
        _table("profit-loss", ["Mar 2025", "Mar 2026", "TTM"], [("Sales", [400, 450, 470]), ("Interest", [4, 5, 5]),
                                                               ("Profit before tax", [55, 61, 65]), ("Net Profit", [40, 46, 50])])
        + '<table class="ranges-table"><tr><th>Compounded Sales Growth</th></tr><tr><td>5 Years:</td><td>12%</td></tr>'
          '<tr><td>3 Years:</td><td>14%</td></tr></table><table class="ranges-table"><tr><th>Compounded Profit Growth</th></tr>'
          '<tr><td>3 Years:</td><td>-3%</td></tr></table>',
        _table("balance-sheet", ["Mar 2025", "Mar 2026"], bs),
        _table("cash-flow", ["Mar 2025", "Mar 2026"], [("Cash from Operating Activity", [35, 41])]),
        _table("shareholding", ["Sep 2025", "Dec 2025", "Mar 2026", "Jun 2026", "Sep 2026"], [("Promoters", [55.0, 54.5, 54.0, 53.0, 52.5])]),
        '<section id="documents"></section>'])


class ParseTests(unittest.TestCase):
    def test_general_company_row(self):
        r = screener.parse(page(), "demo")
        self.assertEqual((r["symbol"], r["name"], r["sector"]), ("DEMO", "Demo Ltd", "Information Technology"))
        self.assertEqual((r["roce"], r["roe"], r["pe"]), (22.1, 18.0, 24.5))
        self.assertEqual((r["sales_cagr_3y"], r["profit_cagr_3y"]), (14.0, -3.0))          # the 3-year box, not 5-year
        self.assertEqual((r["sales_yoy_q"], r["pat_yoy_q"]), (20.0, 50.0))               # latest quarter vs 4 quarters back
        self.assertEqual((r["cfo"], r["net_profit"]), (41.0, 46.0))                      # last full year, TTM column dropped
        self.assertEqual(r["debt_to_equity"], 0.2)                                       # 50 / (50 + 200)
        self.assertEqual(r["interest_coverage"], 13.2)                                   # (61 + 5) / 5
        self.assertEqual((r["promoter_holding"], r["promoter_holding_change"]), (52.5, -2.5))
        self.assertIsNone(r["gnpa"])

    def test_lender_gets_npa_and_no_debt_ratios(self):
        r = screener.parse(page(lender=True, gnpa=[1.5, 1.4, 1.3, 1.2, 1.1]), "BANK")
        self.assertEqual(r["gnpa"], 1.1)
        self.assertNotIn("debt_to_equity", r)
        self.assertNotIn("interest_coverage", r)
        self.assertEqual(r["sales_yoy_q"], 20.0)                                         # 'Revenue' row for lenders

    def test_url_quotes_symbols(self):
        self.assertEqual(screener.url("m&m"), "https://www.screener.in/company/M%26M/consolidated/")
        self.assertEqual(screener.url("bajaj-auto", False), "https://www.screener.in/company/BAJAJ-AUTO/")


class FetchTests(unittest.TestCase):
    def setUp(self):
        os.environ["TRADER_DIR"] = tempfile.mkdtemp()
        self.urls = []

    def get_from(self, pages):
        def get(url):
            self.urls.append(url)
            if url not in pages:
                raise RuntimeError("HTTP Error 404")
            return pages[url].encode()
        return get

    def run_fetch(self, syms, pages, pe=None, today=TODAY):
        return fnd.fetch(syms, CFG, get=self.get_from(pages), sleep=lambda s: None, today=today,
                         pe_lookup=pe or (lambda ix: 19.5))

    def rows(self):
        return {r["symbol"]: r for r in fnd.load_rows(tc.path("fundamentals.csv"))[0]}

    def test_fetch_writes_csv_that_scores(self):
        fetched, kept, failed = self.run_fetch(["DEMO", "GONE"], {screener.url("DEMO"): page()})
        self.assertEqual((fetched, kept, list(failed)), (["DEMO"], [], ["GONE"]))
        r = self.rows()["DEMO"]
        self.assertEqual((r["source"], r["as_of"], r["sector_pe"]), ("screener_page", "2026-11-12", "19.5"))
        res = fnd.score_row(r, CFG)
        self.assertNotEqual(res["verdict"], "INCOMPLETE")
        self.assertIn(True, [x["pass"] for x in res["rules"] if x["rule"].startswith("P/E within")])

    def test_standalone_page_when_consolidated_is_empty(self):
        self.run_fetch(["DEMO"], {screener.url("DEMO"): page(quarters=False), screener.url("DEMO", False): page()})
        self.assertEqual(self.urls, [screener.url("DEMO"), screener.url("DEMO", False)])
        self.assertIn("DEMO", self.rows())

    def test_lender_npa_comes_from_standalone_page(self):
        pages = {screener.url("BANK"): page(lender=True), screener.url("BANK", False): page(lender=True, gnpa=[2, 2, 2, 2, 1.8])}
        self.run_fetch(["BANK"], pages)
        self.assertEqual(self.rows()["BANK"]["gnpa"], "1.8")

    def test_fresh_rows_are_kept_and_stale_rows_refreshed(self):
        pages = {screener.url("DEMO"): page()}
        self.run_fetch(["DEMO"], pages)
        self.urls.clear()
        self.assertEqual(self.run_fetch(["DEMO"], pages, today=TODAY + datetime.timedelta(days=3))[1], ["DEMO"])
        self.assertEqual(self.urls, [])
        self.assertEqual(self.run_fetch(["DEMO"], pages, today=TODAY + datetime.timedelta(days=8))[0], ["DEMO"])

    def test_manual_export_wins_while_fresh(self):
        with open(tc.path("fundamentals.csv"), "w") as f:
            f.write("NSE Code,Name,ROCE,Pledged percentage\nDEMO,Demo Ltd,30,2\n")
        fetched, kept, _ = self.run_fetch(["DEMO", "NEW"], {screener.url("DEMO"): page(), screener.url("NEW"): page()},
                                          today=datetime.date.today())
        self.assertEqual((fetched, kept), (["NEW"], ["DEMO"]))
        rows = self.rows()
        self.assertEqual((rows["DEMO"]["roce"], rows["DEMO"]["promoter_pledge"], rows["DEMO"]["source"]), ("30", "2", "manual"))
        self.assertEqual(rows["DEMO"]["as_of"], datetime.date.today().isoformat())        # stamped once, survives later rewrites

    def test_failed_refresh_keeps_the_old_row(self):
        self.run_fetch(["DEMO"], {screener.url("DEMO"): page()})
        _, _, failed = self.run_fetch(["DEMO"], {}, today=TODAY + datetime.timedelta(days=30))
        self.assertIn("DEMO", failed)
        self.assertEqual(self.rows()["DEMO"]["as_of"], "2026-11-12")

    def test_rate_limit_waits_and_retries_then_slows_down(self):
        hits, waits = {"n": 0}, []

        def get(url):
            hits["n"] += 1
            if hits["n"] == 2:
                raise RuntimeError("GET failed for %s: HTTP Error 429: Too Many Requests" % url)
            return page().encode()
        fetched, _, failed = fnd.fetch(["A", "B", "C"], CFG, get=get, sleep=waits.append, today=TODAY, pe_lookup=lambda ix: None)
        self.assertEqual((fetched, failed), (["A", "B", "C"], {}))
        self.assertEqual(waits, [fnd.FETCH_DELAY_S, fnd.RATE_LIMIT_WAITS_S[0], 2 * fnd.FETCH_DELAY_S])

    def test_persistent_rate_limit_gives_up_on_that_stock(self):
        def get(url):
            raise RuntimeError("HTTP Error 429: Too Many Requests")
        waits = []
        _, _, failed = fnd.fetch(["A"], CFG, get=get, sleep=waits.append, today=TODAY, pe_lookup=lambda ix: None)
        self.assertIn("429", failed["A"])
        self.assertEqual(waits, list(fnd.RATE_LIMIT_WAITS_S))

    def test_nse_down_leaves_sector_pe_blank(self):
        def boom(ix):
            raise RuntimeError("NSE MCP unreachable")
        self.run_fetch(["DEMO"], {screener.url("DEMO"): page()}, pe=boom)
        self.assertEqual(self.rows()["DEMO"]["sector_pe"], "")

    def test_sector_pe_falls_back_to_peer_median(self):
        rows = [{"symbol": "S%d" % i, "sector": "Construction", "pe": str(10 + i)} for i in range(5)]
        med = fnd.sector_medians(rows, CFG)["construction"]
        self.assertEqual(med["pe"], 12)
        res = fnd.score_row({"symbol": "X", "sector": "Construction", "pe": "30"}, CFG, med)
        pe_rule = [x for x in res["rules"] if x["rule"].startswith("P/E within")][0]
        self.assertFalse(pe_rule["pass"])                                                # 30 > 1.5 x 12
        self.assertIn("median", pe_rule["rule"])


if __name__ == "__main__":
    unittest.main()
