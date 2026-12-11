"""Phase 10: holdings import, portfolio intake, the `all` run."""
import argparse
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
import trader_common as tc  # noqa: E402
import broker  # noqa: E402
import workflow as wf  # noqa: E402

CFG = tc.load_config()


class Iso(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        os.environ["TRADER_DIR"] = self.tmp
        self.risk = broker.load_risk()

    def write(self, name, text):
        p = os.path.join(self.tmp, name)
        open(p, "w").write(text)
        return p

    def ns(self, **kw):
        d = dict(portfolio=None, cash=None, no_prompt=False)
        d.update(kw)
        return argparse.Namespace(**d)


class ImportTests(Iso):
    def test_zerodha_style_headers_and_symbol_cleaning(self):
        p = self.write("h.csv", "Instrument,Qty.,Avg. cost,LTP,P&L\nRELIANCE,10,\"2,500.50\",2600,100\nINFY-EQ,5,1500,1600,50\nTotal,,,,\nBAD,x,y,,\n")
        rows, skipped = broker.parse_holdings(p)
        self.assertEqual([(r["symbol"], r["qty"], r["price"]) for r in rows], [("RELIANCE", 10, 2500.5), ("INFY", 5, 1500.0)])
        self.assertEqual(len(skipped), 2)

    def test_import_creates_ledger_with_cash_and_stops(self):
        p = self.write("h.csv", "symbol,quantity,average price,stop loss,sector\nTCS,10,4000,3800,IT\nHDFCBANK,20,1500,,Banks\n")
        pf, skipped, nostop = broker.import_holdings(p, 50000.0, False, "live", CFG, self.risk)
        self.assertEqual(sorted(x["symbol"] for x in pf["positions"]), ["HDFCBANK", "TCS"])
        self.assertEqual(pf["cash"], 50000.0)
        self.assertEqual(pf["capital"], 40000 + 30000 + 50000)
        self.assertEqual(nostop, ["HDFCBANK"])
        stops = {x["symbol"]: x["stop"] for x in pf["positions"]}
        self.assertEqual(stops["TCS"], 3800.0)
        self.assertEqual(stops["HDFCBANK"], 1395.0)           # default 7% below average

    def test_undated_holdings_are_tracked_from_the_last_session_and_dated_ones_keep_their_date(self):
        import freshness
        p = self.write("h.csv", "symbol,qty,avg price,buy date\nTCS,10,4000,15-Sep-2026\nINFY,5,1500,\n")
        pf, _, _ = broker.import_holdings(p, 0.0, False, "live", CFG, self.risk)
        d = {x["symbol"]: x["entry_date"] for x in pf["positions"]}
        self.assertEqual(d["TCS"], "2026-09-15")
        self.assertEqual(d["INFY"], freshness.expected_session().isoformat())

    def test_empty_shortlist_is_not_a_failure(self):
        import risk
        tc.write_json("shortlist.json", {"picks": []})
        self.assertEqual(risk.cmd_check(argparse.Namespace(capital=None), CFG), 0)
        os.remove(os.path.join(self.tmp, "shortlist.json"))
        with self.assertRaises(SystemExit):
            risk.cmd_check(argparse.Namespace(capital=None), CFG)

    def test_second_import_needs_replace_and_keeps_a_backup(self):
        p = self.write("h.csv", "symbol,qty,avg price\nTCS,10,4000\n")
        broker.import_holdings(p, 0.0, False, "live", CFG, self.risk)
        with self.assertRaises(SystemExit):
            broker.import_holdings(p, 0.0, False, "live", CFG, self.risk)
        p2 = self.write("h2.csv", "symbol,qty,avg price\nINFY,5,1500\n")
        pf, _, _ = broker.import_holdings(p2, 0.0, True, "live", CFG, self.risk)
        self.assertEqual([x["symbol"] for x in pf["positions"]], ["INFY"])
        self.assertTrue(any(".bak-" in f for f in os.listdir(self.tmp)))

    def test_unusable_file_exits_cleanly(self):
        p = self.write("h.csv", "foo,bar\n1,2\n")
        with self.assertRaises(SystemExit):
            broker.import_holdings(p, 0.0, False, "live", CFG, self.risk)


class IntakeTests(Iso):
    def test_no_portfolio_and_not_interactive_skips_without_asking(self):
        asked = []
        msg = wf.intake_portfolio(self.ns(), interactive=False, ask=lambda q: asked.append(q) or "")
        self.assertIn("skipped", msg)
        self.assertEqual(asked, [])

    def test_enter_skips_when_asked(self):
        msg = wf.intake_portfolio(self.ns(), interactive=True, ask=lambda q: "")
        self.assertIn("No portfolio provided", msg)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "portfolio.json")))

    def test_interactive_path_and_cash_loads_portfolio(self):
        p = self.write("h.csv", "symbol,qty,avg price\nTCS,10,4000\n")
        answers = iter([p, "25,000"])
        msg = wf.intake_portfolio(self.ns(), interactive=True, ask=lambda q: next(answers))
        self.assertIn("1 holding", msg)
        self.assertEqual(tc.read_json("portfolio.json")["cash"], 25000.0)

    def test_saved_ledger_is_used_and_not_asked_about(self):
        p = self.write("h.csv", "symbol,qty,avg price\nTCS,10,4000\n")
        broker.import_holdings(p, 0.0, False, "live", CFG, self.risk)
        asked = []
        msg = wf.intake_portfolio(self.ns(), interactive=True, ask=lambda q: asked.append(q) or "")
        self.assertIn("saved portfolio", msg)
        self.assertEqual(asked, [])

    def test_bad_path_continues_without_portfolio(self):
        msg = wf.intake_portfolio(self.ns(), interactive=True, ask=lambda q: "/nope/file.csv")
        self.assertIn("continuing without", msg)

    def test_portfolio_flag_replaces_ledger(self):
        p = self.write("h.csv", "symbol,qty,avg price\nTCS,10,4000\n")
        msg = wf.intake_portfolio(self.ns(portfolio=p, cash=1000.0), interactive=False)
        self.assertIn("1 holding", msg)


class AllModeTests(Iso):
    def test_portfolio_steps_skip_without_a_ledger_and_run_with_one(self):
        names = lambda: {s["name"]: s for s in wf.build_plan("weekly")}
        st = names()
        self.assertTrue(st["monitor"]["skip"] and st["alerts"]["skip"] and st["funds"]["skip"])
        p = self.write("h.csv", "symbol,qty,avg price\nTCS,10,4000\n")
        broker.import_holdings(p, 0.0, False, "live", CFG, self.risk)
        st = names()
        self.assertFalse(st["monitor"]["skip"])
        self.assertFalse(st["alerts"]["skip"])

    def test_validation_step_only_when_missing_or_stale(self):
        self.assertIsNone(wf.validation_step()["skip"])
        tc.write_json("backtest_verdict.json", {"status": "VALIDATED", "generated": tc.now_ist().isoformat(timespec="seconds"),
                                                "data_from": "a", "data_to": "b", "survivorship_note": ""})
        self.assertIsNotNone(wf.validation_step()["skip"])

    def test_every_new_step_maps_to_a_command(self):
        import swing
        for st in (wf.validation_step(), wf.live_step()):
            mod, _ = swing.resolve(st["argv"])
            self.assertTrue(os.path.exists(os.path.join(os.path.dirname(wf.__file__), mod + ".py")))


if __name__ == "__main__":
    unittest.main()
