"""Phase 13: Telegram morning assistant (offline: fake Telegram, fake runner, temp ledger)."""
import argparse
import datetime
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
import trader_common as tc  # noqa: E402
import broker  # noqa: E402
import telegram_bot as tb  # noqa: E402

CFG = tc.load_config()
IST = tc.IST
CHAT = 4242


class FakeTg:
    def __init__(self):
        self.sent, self.files, self.docs = [], [], {}

    def send(self, chat, text):
        self.sent.append((chat, text))

    def send_file(self, chat, path, caption=""):
        self.files.append(os.path.basename(path))

    def download(self, fid):
        return self.docs[fid]


def msg(text="", doc=None, chat=CHAT):
    m = {"chat": {"id": chat}, "text": text}
    if doc:
        m["document"] = {"file_id": doc}
    return {"update_id": 1, "message": m}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        os.environ["TRADER_DIR"] = self.tmp
        self.tg, self.runs = FakeTg(), []
        self.bot = tb.Bot(self.tg, CFG, runner=lambda a, timeout=3600: (self.runs.append(a) or (0, "ok")), background=False, holidays=set())
        self.bot.st["chat_id"] = CHAT

    def tearDown(self):
        os.environ.pop("TRADER_DIR", None)

    def ledger(self, cash=100000):
        broker.cmd_init(argparse.Namespace(capital=cash, mode="paper", force=True), CFG, broker.load_risk())

    def last(self):
        return self.tg.sent[-1][1]


class TestParsing(unittest.TestCase):
    def test_trades_and_money(self):
        a, bad = tb.parse_lines("bought TCS 10 @ 4,100 sl 3950\nSold infy 5 at 1500\nstop tcs 4000\nadded 50k\nwithdraw 1.5 lakh\n")
        self.assertEqual(bad, [])
        self.assertEqual(a[0], {"kind": "buy", "symbol": "TCS", "qty": 10, "price": 4100.0, "stop": 3950.0})
        self.assertEqual(a[1], {"kind": "sell", "symbol": "INFY", "qty": 5, "price": 1500.0})
        self.assertEqual(a[2], {"kind": "stop", "symbol": "TCS", "price": 4000.0})
        self.assertEqual(a[3], {"kind": "deposit", "amount": 50000.0})
        self.assertEqual(a[4], {"kind": "withdraw", "amount": 150000.0})

    def test_unreadable_and_zero_lines_are_reported_not_guessed(self):
        a, bad = tb.parse_lines("bought TCS ten @ 4100\nbought TCS 0 @ 100\nhello")
        self.assertEqual(a, [])
        self.assertEqual(len(bad), 3)

    def test_money_forms(self):
        for s, v in (("50000", 50000), ("₹50,000", 50000), ("rs 2k", 2000), ("2 lakh", 200000), ("1.5 cr", 15000000)):
            self.assertEqual(tb.parse_money(s), v)
        self.assertIsNone(tb.parse_money("lots"))
        self.assertIsNone(tb.parse_money("0"))
        self.assertEqual(tb.parse_money("0", allow_zero=True), 0)

    def test_holdings_text(self):
        rows, cash, bad = tb.parse_holdings_text("TCS 10 4100\nINFY, 5, 1500, 1400\ncash 50000\nnonsense")
        self.assertEqual([r["symbol"] for r in rows], ["TCS", "INFY"])
        self.assertEqual(rows[1]["stop"], 1400.0)
        self.assertEqual(cash, 50000.0)
        self.assertEqual(bad, ["nonsense"])

    def test_inr_format(self):
        self.assertEqual(tb.inr(4100), "₹4,100")
        self.assertEqual(tb.inr(1234567.5), "₹12,34,567.50")


class TestMorningFlow(Base):
    def test_full_morning_with_confirmation(self):
        self.ledger()
        self.bot.start_morning()
        self.assertIn("1) Did you buy or sell", self.last())
        self.bot.handle(msg("bought TCS 10 @ 4100 sl 3950"))
        self.assertIn("Reply yes to save", self.last())
        self.assertEqual(broker.load_trades(), [])                 # nothing saved before "yes"
        self.bot.handle(msg("yes"))
        self.assertTrue(any("✓ BUY 10 TCS" in t for _, t in self.tg.sent))
        self.assertEqual(len(broker.load_trades()), 1)
        self.assertIn("2) Did you add or take out", self.last())
        self.bot.handle(msg("added 20000"))
        self.bot.handle(msg("yes"))
        self.assertEqual(self.runs, [["daily", "--no-prompt"]])     # the dashboard run starts after both answers
        self.assertEqual(self.bot.st["mode"], "idle")
        pf = tc.read_json("portfolio.json")
        self.assertEqual(pf["positions"][0]["symbol"], "TCS")

    def test_none_skips_both_questions(self):
        self.ledger()
        self.bot.start_morning()
        self.bot.handle(msg("none"))
        self.assertIn("2) Did you add", self.last())
        self.bot.handle(msg("no"))                                  # "no" also means nothing changed here
        self.assertEqual(self.runs, [["daily", "--no-prompt"]])

    def test_correction_before_saving(self):
        self.ledger()
        self.bot.start_morning()
        self.bot.handle(msg("bought TCS 10 @ 4100"))
        self.bot.handle(msg("no"))
        self.assertEqual(broker.load_trades(), [])
        self.bot.handle(msg("bought TCS 10 @ 4150"))
        self.bot.handle(msg("yes"))
        self.assertEqual(broker.load_trades()[0]["price"], "4150.0")

    def test_failed_line_is_reported(self):
        self.ledger(cash=1000)
        self.bot.start_morning()
        self.bot.handle(msg("bought TCS 10 @ 4100"))
        self.bot.handle(msg("yes"))
        self.assertTrue(any("✗ BUY 10 TCS" in t and "Not enough cash" in t for _, t in self.tg.sent))

    def test_selling_more_than_held_is_refused(self):
        self.ledger()
        self.bot.start_morning()
        self.bot.handle(msg("sold INFY 5 @ 1500"))
        self.bot.handle(msg("yes"))
        self.assertTrue(any("✗ SELL 5 INFY" in t for _, t in self.tg.sent))
        self.assertEqual(broker.load_trades(), [])

    def test_stranger_gets_no_reply_and_no_effect(self):
        self.ledger()
        self.bot.start_morning()
        n = len(self.tg.sent)
        self.bot.handle(msg("bought TCS 10 @ 4100", chat=999))
        self.bot.handle(msg("/report", chat=999))
        self.assertEqual(len(self.tg.sent), n)

    def test_no_ledger_goes_to_setup(self):
        self.bot.start_morning()
        self.assertIn("No portfolio on file yet", self.last())
        self.assertEqual(self.bot.st["mode"], "w1")

    def test_cancel(self):
        self.ledger()
        self.bot.start_morning()
        self.bot.handle(msg("/cancel"))
        self.assertEqual(self.bot.st["mode"], "idle")

    def test_state_survives_restart(self):
        self.ledger()
        self.bot.start_morning()
        self.bot.handle(msg("bought TCS 10 @ 4100"))
        again = tb.Bot(self.tg, CFG, runner=self.bot.runner, background=False, holidays=set())
        self.assertEqual((again.st["mode"], len(again.st["pending"])), ("q1c", 1))


class TestWeekly(Base):
    def test_text_upload_replaces_portfolio(self):
        self.ledger()
        self.bot.start_weekly()
        self.bot.handle(msg("TCS 10 4100\nINFY 5 1500 1400"))
        self.assertIn("free cash", self.last())
        self.bot.handle(msg("cash 50000"))
        self.assertIn("REPLACES", self.last())
        self.assertEqual(broker.load_trades(), [])
        self.bot.handle(msg("yes"))
        pf = tc.read_json("portfolio.json")
        self.assertEqual(sorted(p["symbol"] for p in pf["positions"]), ["INFY", "TCS"])
        self.assertEqual(pf["cash"], 50000)
        self.assertIn("Saved: 2 holding(s)", self.last())
        self.assertTrue(any(f.startswith("portfolio.json.bak") for f in os.listdir(self.tmp)))   # old ledger kept

    def test_csv_file_upload(self):
        self.ledger()
        self.tg.docs["f1"] = b"Instrument,Qty.,Avg. cost\nTCS,10,4100\nINFY,5,1500\n"
        self.bot.start_weekly()
        self.bot.handle(msg("", doc="f1"))
        self.assertIn("free cash", self.last())
        self.bot.handle(msg("cash 0"))
        self.bot.handle(msg("yes"))
        self.assertEqual(len(tc.read_json("portfolio.json")["positions"]), 2)

    def test_declining_keeps_old_portfolio(self):
        self.ledger()
        self.bot.start_weekly()
        self.bot.handle(msg("TCS 10 4100\ncash 100"))
        self.bot.handle(msg("no"))
        self.assertEqual(tc.read_json("portfolio.json")["positions"], [])


def at(day, hh, mm, base=datetime.date(2026, 12, 7)):                    # 7 Dec 2026 is a Monday
    d = base + datetime.timedelta(days=day)
    return datetime.datetime(d.year, d.month, d.day, hh, mm, tzinfo=IST)


class TestSchedule(Base):
    def test_morning_confirm_evening_once_per_day_on_trading_days(self):
        self.ledger()
        self.bot.tick(at(0, 8, 30))
        self.assertEqual(self.tg.sent, [])                                   # too early
        self.bot.tick(at(0, 8, 46))
        self.assertIn("Good morning", self.last())
        n = len(self.tg.sent)
        self.bot.tick(at(0, 8, 50))
        self.assertEqual(len(self.tg.sent), n)                               # not asked twice
        self.bot.tick(at(0, 9, 31))
        self.assertIn(["confirm"], self.runs)
        self.bot.tick(at(0, 18, 31))
        self.assertIn(["weekly", "--no-prompt"], self.runs)

    def test_late_wake_still_runs_inside_window_but_not_after(self):
        self.ledger()
        self.bot.tick(at(1, 10, 55))                                        # laptop woke late
        self.assertTrue(any("Good morning" in t for _, t in self.tg.sent))
        self.bot2 = tb.Bot(FakeTg(), CFG, runner=self.bot.runner, background=False, holidays=set())
        self.bot2.st["chat_id"], self.bot2.st["last"] = CHAT, {}
        self.bot2.tick(at(2, 12, 0))
        self.assertFalse(any("Good morning" in t for _, t in self.bot2.tg.sent))   # morning window closed at 11:30

    def test_weekend_and_holiday_have_no_morning(self):
        self.ledger()
        self.bot.tick(at(5, 8, 50))                                          # Saturday
        self.assertNotIn("Good morning", " ".join(t for _, t in self.tg.sent))
        hol = tb.Bot(FakeTg(), CFG, runner=self.bot.runner, background=False, holidays={datetime.date(2026, 12, 8)})
        hol.st["chat_id"], hol.st["last"] = CHAT, {}
        hol.tick(at(1, 8, 50))
        self.assertEqual(hol.tg.sent, [])

    def test_saturday_asks_for_portfolio_and_sunday_reminds_if_not_done(self):
        self.ledger()
        self.bot.tick(at(5, 10, 5))
        self.assertIn("Weekend update", self.last())
        self.bot.tick(at(6, 10, 5))
        self.assertIn("Weekend update", self.last())
        self.bot.st["last"]["weekly_done"] = at(6, 9, 0).date().isoformat()
        n = len(self.tg.sent)
        self.bot.st["last"].pop("weekly_remind")
        self.bot.tick(at(6, 10, 6))
        self.assertEqual(len(self.tg.sent), n)                               # done: no reminder

    def test_busy_run_is_not_started_twice(self):
        self.ledger()
        self.bot.lock.acquire()
        self.bot.busy = "the evening analysis"
        self.bot.run_dashboard()
        self.assertIn("Still busy", self.last())
        self.bot.lock.release()


class TestDashboardSend(Base):
    def test_report_text_and_html_sent(self):
        self.ledger()
        open(tc.path("report.md"), "w").write("**NO TRADE today**\nMarket is sideways.")
        open(tc.path("report.html"), "w").write("<html></html>")
        self.bot.handle(msg("/report"))
        self.assertIn("NO TRADE today", self.last())
        self.assertNotIn("**", self.last())
        self.assertEqual(self.tg.files, ["report.html"])


if __name__ == "__main__":
    unittest.main()
