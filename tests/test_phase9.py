"""Phase 9: freshness, NSE web feeds, recommendation tracker (forward paper test), live confirmation, fundamentals status."""
import datetime
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
import trader_common as tc  # noqa: E402
import freshness as fr  # noqa: E402
import nsefeeds as nf  # noqa: E402
import track as tr  # noqa: E402
import confirm as cf  # noqa: E402
import fundamentals as fd  # noqa: E402

CFG = tc.load_config()
D = datetime.date
NO_HOL = set()


def at(y, m, d, h):
    return datetime.datetime(y, m, d, h, 0, tzinfo=tc.IST)


class Isolated(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        os.environ["TRADER_DIR"] = self.tmp


class FreshnessTests(Isolated):
    def test_expected_session_before_and_after_close(self):
        # Tue 10 Nov 2026
        self.assertEqual(fr.expected_session(at(2026, 11, 10, 10), NO_HOL), D(2026, 11, 9))
        self.assertEqual(fr.expected_session(at(2026, 11, 10, 19), NO_HOL), D(2026, 11, 10))

    def test_weekend_and_holiday_are_skipped(self):
        self.assertEqual(fr.expected_session(at(2026, 11, 14, 20), NO_HOL), D(2026, 11, 13))      # Saturday evening -> Friday
        self.assertEqual(fr.expected_session(at(2026, 11, 10, 19), {D(2026, 11, 10)}), D(2026, 11, 9))

    def test_check_levels(self):
        now = at(2026, 11, 10, 19)
        self.assertEqual(fr.check(now, NO_HOL, as_of=D(2026, 11, 10))["status"], "OK")
        r = fr.check(now, NO_HOL, as_of=D(2026, 11, 9))
        self.assertEqual((r["status"], r["behind"]), ("STALE", 1))
        self.assertEqual(fr.check(now, NO_HOL, as_of=D(2026, 11, 5))["status"], "VERY_STALE")
        self.assertIn("holiday", r["text"])

    def test_holiday_does_not_count_as_behind(self):
        r = fr.check(at(2026, 11, 10, 19), {D(2026, 11, 10)}, as_of=D(2026, 11, 9))
        self.assertEqual(r["status"], "OK")

    def test_data_as_of_uses_the_older_of_benchmark_and_stocks(self):
        tc.write_json("regime.json", {"as_of": "2026-11-10"})
        tc.write_json("scan.json", {"candidates": [{"as_of": "2026-11-06"}, {"as_of": "2026-11-09"}]})
        self.assertEqual(fr.data_as_of()[0], D(2026, 11, 9))

    def test_unknown_without_files(self):
        self.assertEqual(fr.check(at(2026, 11, 10, 19), NO_HOL)["status"], "UNKNOWN")


class FeedTests(Isolated):
    def test_meetings_keep_only_results_rows(self):
        reply = {"data": [{"bm_symbol": "TCS", "bm_date": "12-Nov-2026", "bm_purpose": "Financial Results", "bm_desc": "Quarterly results"},
                          {"bm_symbol": "INFY", "bm_date": "13-Nov-2026", "bm_purpose": "Fund Raising"},
                          {"bm_symbol": "ITC", "bm_date": "bad", "bm_purpose": "Financial Results"}]}
        self.assertEqual(nf.parse_meetings(reply), [("TCS", "2026-11-12")])
        with self.assertRaises(nf.FeedError):
            nf.parse_meetings({"nothing": 1})

    def test_holidays_and_large_deals(self):
        h = nf.parse_holidays({"CM": [{"tradingDate": "19-Nov-2026", "description": "x"}, {"tradingDate": "25-Dec-2026"}], "FO": []})
        self.assertEqual(h, ["2026-11-19", "2026-12-25"])
        got = nf.parse_large_deals({"BULK_DEALS_DATA": [{"symbol": "A"}], "BLOCK_DEALS_DATA": [{"symbol": "B"}], "SHORT_DEALS_DATA": []})
        self.assertEqual((len(got["bulk"]), len(got["block"])), (1, 1))
        with self.assertRaises(nf.FeedError):
            nf.parse_large_deals({"x": 1})

    def test_api_deal_rows_parse_through_insider(self):
        import insider
        rows = [{"date": "10-Nov-2026", "symbol": "ABC", "name": "ABC Ltd", "clientName": "FUND X", "buySell": "BUY", "qty": "100000", "watp": "250.5"}]
        deals, skipped = insider.parse_deals(rows, "bulk")
        self.assertEqual((len(deals), skipped, deals[0]["side"], deals[0]["price"]), (1, 0, "BUY", 250.5))


def bar(d, o, h, l, c):
    return {"d": d, "o": o, "h": h, "l": l, "c": c, "v": 1e6}


def rec(state="setup", entry=100.0, stop=95.0, rec_date="2026-01-02", **kw):
    r = {k: "" for k in tr.FIELDS}
    r.update(id="X|%s|p" % rec_date, rec_date=rec_date, symbol="X", pattern="p", state=state, entry=entry, stop=stop,
             t1=entry + (entry - stop), t2=entry + 2 * (entry - stop), t3=entry + 3 * (entry - stop), status="pending", win_chance_pct=50)
    r.update(kw)
    return r


def days(start, n):
    d, out = datetime.date.fromisoformat(start), []
    while len(out) < n:
        d += datetime.timedelta(days=1)
        if d.weekday() < 5:
            out.append(d.isoformat())
    return out


class TrackTests(Isolated):
    def test_setup_triggers_hits_t3_and_closes_with_positive_r(self):
        ds = days("2026-01-02", 6)
        bars = [bar(ds[0], 99, 99.5, 98, 99), bar(ds[1], 99.5, 101, 99, 100.8), bar(ds[2], 101, 106, 100.5, 105), bar(ds[3], 105, 111, 104, 110),
                bar(ds[4], 110, 116, 109, 115)]
        r = tr.advance(rec(), bars, CFG)
        self.assertEqual((r["status"], r["exit_reason"]), ("closed", "t3"))
        self.assertEqual((r["t1_hit"], r["t2_hit"], r["t3_hit"]), ("yes", "yes", "yes"))
        self.assertGreater(float(r["r"]), 2.5)
        self.assertGreaterEqual(float(r["mfe_r"]), 3.0)

    def test_stop_wins_when_a_bar_touches_stop_and_target(self):
        ds = days("2026-01-02", 4)
        bars = [bar(ds[0], 99, 101, 98, 100.5), bar(ds[1], 100.5, 112, 94, 100)]     # fills day 1; day 2 range covers T1..T3 and the stop
        r = tr.advance(rec(), bars, CFG)
        self.assertEqual(r["exit_reason"], "stop")
        self.assertEqual(r["t1_hit"], "no")
        self.assertLess(float(r["r"]), -1.0)       # costs make a full stop slightly worse than -1R

    def test_gap_down_through_stop_exits_at_the_open(self):
        ds = days("2026-01-02", 4)
        bars = [bar(ds[0], 99, 101, 98, 100.5), bar(ds[1], 90, 91, 89, 90)]
        r = tr.advance(rec(), bars, CFG)
        self.assertEqual(r["exit_reason"], "stop")
        self.assertLess(float(r["exit_price"]), 91)
        self.assertLess(float(r["r"]), -1.9)

    def test_extended_gap_up_is_missed_not_chased(self):
        ds = days("2026-01-02", 3)
        r = tr.advance(rec(), [bar(ds[0], 110, 112, 109, 111)], CFG)
        self.assertEqual(r["status"], "missed")

    def test_never_triggered_expires(self):
        ds = days("2026-01-02", 15)
        r = tr.advance(rec(), [bar(d, 97, 98.5, 96, 97.5) for d in ds], CFG)
        self.assertEqual(r["status"], "expired")

    def test_stop_before_trigger_invalidates(self):
        ds = days("2026-01-02", 3)
        r = tr.advance(rec(), [bar(ds[0], 96, 97, 94, 95)], CFG)
        self.assertEqual(r["status"], "invalidated")

    def test_non_setup_fills_next_open_and_time_exit(self):
        ds = days("2026-01-02", 40)
        bars = [bar(d, 100.5, 102, 99.5, 101) for d in ds]
        r = tr.advance(rec(state="breakout"), bars, CFG)
        self.assertEqual((r["status"], r["exit_reason"]), ("closed", "time"))
        self.assertEqual(int(r["days"]), CFG["backtest"]["hold_days"])

    def test_incremental_updates_match_one_pass(self):
        ds = days("2026-01-02", 12)
        bars = [bar(d, 100.5, 102.5 + i * 0.3, 99.5, 101 + i * 0.2) for i, d in enumerate(ds)]
        one = tr.advance(rec(), list(bars), CFG)
        two = rec()
        tr.advance(two, bars[:5], CFG)
        tr.advance(two, bars, CFG)
        for k in ("status", "fill_date", "exit_date", "exit_reason", "r", "mae_r", "mfe_r", "days"):
            self.assertEqual(str(one[k]), str(two[k]), k)

    def test_log_dedupes_and_records_context(self):
        pl = {"entry": 100.0, "stop": 95.0, "targets": [{"name": "T1", "price": 105.0}, {"name": "T2", "price": 110.0}, {"name": "T3", "price": 115.0}]}
        tc.write_json("shortlist.json", {"generated": "2026-11-10T08:00:00+05:30", "fundamentals_checked": False, "picks": [
            {"symbol": "AAA", "sector": "IT", "composite": 78, "plan": pl, "pattern": {"pattern": "pullback", "state": "setup"}}]})
        tc.write_json("timemachine.json", {"results": {"AAA": {"simulation": {"win_chance_pct": 61.2, "expected_r": 0.3}}}})
        tc.write_json("regime.json", {"status": "risk-on"})
        self.assertEqual(tr.log_picks(), (1, 0))
        self.assertEqual(tr.log_picks(), (0, 1))
        row = tr.load()[0]
        self.assertEqual((row["win_chance_pct"], row["vetted"], row["regime"], row["rules_status"]), ("61.2", "no", "risk-on", "NOT_RUN"))

    def test_report_calibration_and_readiness(self):
        rows = []
        for i in range(30):
            win = i % 2 == 0
            rows.append(rec(rec_date="2026-01-%02d" % (i % 28 + 1), status="closed", r=1.5 if win else -1.1, exit_reason="t3" if win else "stop",
                            t1_hit="yes" if win else "no", t2_hit="yes" if win else "no", t3_hit="yes" if win else "no", mae_r=-0.3, mfe_r=1.0,
                            days=10, win_chance_pct=80, exit_date="2026-03-05", regime="risk-on", risk_verdict="GO"))
        rep = tr.build_report(rows, CFG, today=D(2026, 4, 1))
        self.assertEqual(rep["overall"]["n"], 30)
        self.assertEqual(rep["hit_rates_pct"]["T1"], 50.0)
        cal = rep["calibration"][0]
        self.assertEqual((cal["predicted_pct"], cal["actual_pct"], cal["reliable"]), (80.0, 50.0, True))
        self.assertEqual(rep["forward_test"]["status"], "POOR")                      # 80% stated, 50% actual: overstated
        rep2 = tr.build_report(rows[:5], CFG, today=D(2026, 1, 20))
        self.assertEqual(rep2["forward_test"]["status"], "NOT_ENOUGH_DATA")
        self.assertEqual(tr.status_line(None)[1], "warn")


class ConfirmTests(Isolated):
    POS = [{"symbol": "AAA", "entry": 100.0, "stop": 95.0, "shares": 10}]

    def pick(self, state="setup"):
        return {"symbol": "BBB", "plan": {"entry": 200.0, "stop": 190.0}, "pattern": {"state": state}}

    def ev(self, qa, qb):
        return {a["symbol"]: a for a in cf.evaluate(self.POS, [self.pick()], {"AAA": qa, "BBB": qb}, CFG)}

    def test_position_states(self):
        self.assertEqual(self.ev(94.0, 190.0)["AAA"]["level"], "high")
        self.assertIn("STOP BREACHED", self.ev(94.0, 190.0)["AAA"]["message"])
        self.assertEqual(self.ev(96.0, 190.0)["AAA"]["level"], "medium")
        self.assertEqual(self.ev(110.0, 190.0)["AAA"]["level"], "ok")
        self.assertIn("+2.0R", self.ev(110.0, 190.0)["AAA"]["message"])

    def test_pick_states(self):
        self.assertIn("TRIGGERED", self.ev(110.0, 201.0)["BBB"]["message"])
        self.assertIn("CLOSE", self.ev(110.0, 201.0)["BBB"]["message"])                  # intraday touch is not the tested signal
        self.assertIn("EXTENDED", self.ev(110.0, 215.0)["BBB"]["message"])
        self.assertIn("INVALIDATED", self.ev(110.0, 189.0)["BBB"]["message"])
        self.assertIn("Waiting", self.ev(110.0, 190.5)["BBB"]["message"])

    def test_no_quote_never_guesses(self):
        a = self.ev(None, None)
        self.assertEqual((a["AAA"]["level"], a["BBB"]["level"]), ("info", "info"))

    def test_get_quotes_stops_when_server_unreachable(self):
        calls = []

        def boom(s):
            calls.append(s)
            raise RuntimeError("<urlopen error Tunnel connection failed>")
        q, err = cf.get_quotes(["A", "B", "C"], CFG, fetch=boom)
        self.assertEqual(len(calls), 1)
        self.assertIsNone(q["A"])


class FundamentalsStatusTests(Isolated):
    def test_missing_stale_and_coverage(self):
        self.assertEqual(fd.status(CFG)["status"], "MISSING")
        p = tc.path("fundamentals.csv")
        with open(p, "w") as f:
            f.write("symbol,roce\nAAA,20\n")
        tc.write_json("shortlist.json", {"picks": [{"symbol": "AAA"}, {"symbol": "ZZZ"}]})
        res = fd.status(CFG)
        self.assertEqual((res["status"], res["missing"]), ("STALE", ["ZZZ"]))
        old = fd.status(CFG, today=D.today() + datetime.timedelta(days=200))
        self.assertIn("days old", old["text"])
        tc.write_json("shortlist.json", {"picks": [{"symbol": "AAA"}]})
        self.assertEqual(fd.status(CFG)["status"], "OK")


if __name__ == "__main__":
    unittest.main()
