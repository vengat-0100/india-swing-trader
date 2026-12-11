"""Profiles, the web app's logins and API, live-quote cache, runs and the schedule. No network: quotes and runs are faked."""
import datetime
import http.client
import http.server
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
import urllib.parse

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
import trader_common as tc  # noqa: E402
import webapp  # noqa: E402
import report  # noqa: E402


class Isolated(unittest.TestCase):
    def setUp(self):
        self.old = {k: os.environ.get(k) for k in ("TRADER_DIR", "TRADER_PROFILE")}
        self.dir = tempfile.mkdtemp(prefix="app_")
        os.environ["TRADER_DIR"] = self.dir
        os.environ.pop("TRADER_PROFILE", None)
        webapp.SESSIONS.clear()
        webapp.FAILS.clear()
        webapp._quotes.clear()
        self._refresh = webapp.refresh_profile
        webapp.refresh_profile = lambda pid: None          # funds sync / monitor would need the network

    def tearDown(self):
        webapp.refresh_profile = self._refresh
        for k, v in self.old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.dir, ignore_errors=True)


class TestProfiles(Isolated):
    def test_without_a_registry_files_stay_where_they_were(self):
        self.assertIsNone(tc.profiles())
        self.assertEqual(tc.path("portfolio.json"), os.path.join(self.dir, "portfolio.json"))

    def test_personal_files_go_to_the_profile_and_market_files_stay_shared(self):
        tc.write_json("portfolio.json", {"capital0": 5})
        tc.write_json("scan.json", {"x": 1})
        reg = webapp.ensure_profiles()
        self.assertEqual([p["id"] for p in reg["profiles"]], ["p1", "p2"])
        self.assertEqual(tc.path("portfolio.json"), os.path.join(self.dir, "profiles", "p1", "portfolio.json"))
        self.assertEqual(tc.read_json("portfolio.json"), {"capital0": 5})               # moved into Profile 1
        self.assertEqual(tc.path("scan.json"), os.path.join(self.dir, "scan.json"))    # shared
        backups = [d for d in os.listdir(self.dir) if d.startswith("backup-before-profiles")]
        self.assertEqual(len(backups), 1)
        self.assertTrue(os.path.exists(os.path.join(self.dir, backups[0], "portfolio.json")))
        os.environ["TRADER_PROFILE"] = "p2"
        self.assertIsNone(tc.read_json("portfolio.json"))                             # Profile 2 starts empty
        os.environ["TRADER_PROFILE"] = "nope"
        with self.assertRaises(ValueError):
            tc.path("portfolio.json")

    def test_create_rename_switch(self):
        webapp.ensure_profiles()
        r = webapp.profile_action({"action": "create", "name": "  Mom's   account "})
        self.assertEqual(r["id"], "p3")
        webapp.profile_action({"action": "rename", "id": "p1", "name": "Paper"})
        webapp.profile_action({"action": "switch", "id": "p3"})
        reg = tc.profiles()
        self.assertEqual(reg["active"], "p3")
        self.assertEqual([p["name"] for p in reg["profiles"]], ["Paper", "Profile 2", "Mom's account"])
        for bad in ({"action": "rename", "id": "p9", "name": "x"}, {"action": "rename", "id": "p1", "name": "  "}, {"action": "explode", "id": "p1"}):
            with self.assertRaises(ValueError):
                webapp.profile_action(bad)

    def test_two_profiles_keep_their_own_money_and_holdings(self):
        webapp.ensure_profiles()
        webapp.budget("p1", {"action": "init", "amount": "100000", "mode": "paper"}, "u")
        webapp.budget("p2", {"action": "init", "amount": "500000", "mode": "live"}, "u")
        webapp.add_holding("p1", {"symbol": "tcs", "qty": "2", "price": "3000", "stop": "2800", "date": "2026-12-01"}, "u")
        with webapp.as_profile("p1"):
            pf1 = tc.read_json("portfolio.json")
        with webapp.as_profile("p2"):
            pf2 = tc.read_json("portfolio.json")
        self.assertEqual([p["symbol"] for p in pf1["positions"]], ["TCS"])
        self.assertEqual(pf2["positions"], [])
        self.assertEqual(pf2["capital0"], 500000.0)
        with self.assertRaises(ValueError):            # a second init would wipe the ledger
            webapp.budget("p1", {"action": "init", "amount": "1"}, "u")
        for bad in ({"symbol": "TCS", "qty": "0", "price": "1"}, {"symbol": "<script>", "qty": "1", "price": "1"},
                    {"symbol": "TCS", "qty": "1", "price": "100", "stop": "120"}, {"symbol": "TCS", "qty": "1", "price": "1", "date": "2999-01-01"}):
            with self.assertRaises(ValueError):
                webapp.add_holding("p1", bad, "u")
        with self.assertRaises(ValueError):            # the ledger's own rule: not more cash than you have
            webapp.add_holding("p1", {"symbol": "INFY", "qty": "1000", "price": "2000"}, "u")

    def test_report_shows_typed_in_holding_with_profit_and_loss(self):
        webapp.ensure_profiles()
        webapp.budget("p1", {"action": "init", "amount": "100000"}, "u")
        webapp.add_holding("p1", {"symbol": "TCS", "qty": "2", "price": "3000"}, "u")
        tc.write_json(tc._cache_file("TCS", "2y"), {"fetched": 0, "bars": [{"d": "2026-12-%02d" % i, "o": 1, "h": 1, "l": 1, "c": 3000 + 30 * i, "v": 1} for i in range(1, 11)]})
        with webapp.as_profile("p1"):
            d = report.build_data()
            page = report.render_html(d, app={"user": "u", "profiles": tc.profiles()["profiles"], "active": "p1", "next_run": "2026-12-11T18:30"})
        pos = d["positions"][0]
        self.assertEqual((pos["symbol"], pos["shares"], pos["last"]), ("TCS", 2, 3300))
        self.assertAlmostEqual(pos["pnl"], 600)
        self.assertIn("+Rs 600", page)
        self.assertIn("class=chart", page)
        self.assertIn("data-act=sell", page)
        self.assertIn("Add a holding", page)
        static = report.render_html(d)
        self.assertNotIn("app-js", static)              # the file stays read-only
        self.assertNotIn("data-act=sell", static)


class TestPasswords(Isolated):
    def test_only_hashes_are_stored(self):
        webapp.set_user("asha", "correct horse")
        raw = open(tc.path(webapp.USERS_FILE)).read()
        self.assertNotIn("correct horse", raw)
        self.assertTrue(webapp.verify_user("asha", "correct horse"))
        self.assertFalse(webapp.verify_user("asha", "wrong"))
        self.assertFalse(webapp.verify_user("nobody", "correct horse"))
        for name, pw in (("a", "longenough"), ("ok", "short"), ("bad name", "longenough")):
            with self.assertRaises(ValueError):
                webapp.set_user(name, pw)


class TestNoPassword(Isolated):
    def test_user_id_alone_logs_in_and_unknown_ids_do_not(self):
        webapp.set_user("Vengadesh", None, nopass=True)
        self.assertTrue(webapp.verify_user("Vengadesh", ""))
        self.assertFalse(webapp.verify_user("Someone", ""))
        webapp.set_user("Vengadesh", "now with one")     # a password can be added later
        self.assertFalse(webapp.verify_user("Vengadesh", ""))
        self.assertTrue(webapp.verify_user("Vengadesh", "now with one"))


class TestQuotes(Isolated):
    def test_cached_for_30_seconds_and_never_guessed(self):
        calls = []

        def fetch(s):
            calls.append(s)
            if s == "BAD":
                raise RuntimeError("no quote")
            return 123.4
        q = webapp.quotes(["TCS", "tcs", "BAD", "<x>"], fetch)
        self.assertEqual(sorted(q), ["BAD", "TCS"])
        self.assertEqual(q["TCS"]["price"], 123.4)
        self.assertIsNone(q["BAD"]["price"])            # no live quote and no cached bars: no price, not a guess
        webapp.quotes(["TCS"], fetch)
        self.assertEqual(calls.count("TCS"), 1)
        tc.write_json(tc._cache_file("OLD", "2y"), {"fetched": 0, "bars": [{"d": "2026-12-10", "o": 1, "h": 1, "l": 1, "c": 99.5, "v": 1}]})
        self.assertEqual(webapp.quote("OLD", lambda s: 1 / 0)["source"], "last close 2026-12-10")


class TestSchedule(Isolated):
    def test_next_run_skips_weekends_and_holidays(self):
        ist = tc.now_ist().tzinfo
        fri_eve = datetime.datetime(2026, 12, 11, 19, 0, tzinfo=ist)            # Friday after 18:30
        self.assertEqual(webapp.next_run(fri_eve, set(), (18, 30)).date(), datetime.date(2026, 12, 14))
        self.assertEqual(webapp.next_run(fri_eve, {datetime.date(2026, 12, 14)}, (18, 30)).date(), datetime.date(2026, 12, 15))
        thu_noon = datetime.datetime(2026, 12, 10, 12, 0, tzinfo=ist)
        self.assertEqual(webapp.next_run(thu_noon, set(), (18, 30)), thu_noon.replace(hour=18, minute=30))


class TestRunner(Isolated):
    def test_one_run_at_a_time(self):
        gate = threading.Event()

        def execute(args, pid, line):
            line("working")
            gate.wait(5)
            return 0, ["done"]
        r = webapp.Runner(execute)
        r.run_all("daily")
        with self.assertRaises(ValueError):
            r.run_all("weekly")
        self.assertTrue(r.status()["running"])
        gate.set()
        for _ in range(100):
            if not r.status()["running"]:
                break
            threading.Event().wait(0.02)
        self.assertEqual(r.status()["last"]["result"], "ok")


class TestServer(Isolated):
    def setUp(self):
        super().setUp()
        webapp.set_user("asha", "correct horse")
        webapp.ensure_profiles()
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), webapp.make_handler(webapp.Runner(lambda a, p, l: (0, [])), lambda s: 100.0))
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.port = self.srv.server_address[1]

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        super().tearDown()

    def req(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        c.request(method, path, body=body, headers=headers or {})
        r = c.getresponse()
        data = r.read().decode()
        c.close()
        return r, data

    def login(self, pw="correct horse"):
        return self.req("POST", "/login", urllib.parse.urlencode({"user": "asha", "password": pw}), {"Content-Type": "application/x-www-form-urlencoded"})

    def test_everything_needs_a_login(self):
        r, _ = self.req("GET", "/")
        self.assertEqual((r.status, r.getheader("Location")), (303, "/login"))
        r, _ = self.req("GET", "/api/profiles")
        self.assertEqual(r.status, 401)
        r, _ = self.req("POST", "/api/holding", "{}", {"X-Requested-With": "swing-app"})
        self.assertEqual(r.status, 401)

    def test_wrong_password_and_rate_limit(self):
        for _ in range(5):
            r, _ = self.login("nope")
            self.assertEqual(r.status, 401)
        r, _ = self.login()                                # even the right password waits after 5 failures
        self.assertEqual(r.status, 429)

    def test_logged_in_flow(self):
        r, _ = self.login()
        self.assertEqual(r.status, 303)
        cookie = r.getheader("Set-Cookie")
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        ck = {"Cookie": cookie.split(";")[0]}
        r, page = self.req("GET", "/?p=p2", headers=ck)
        self.assertEqual(r.status, 200)
        self.assertIn("id=prof", page)
        self.assertIn("frame-ancestors 'none'", r.getheader("Content-Security-Policy"))
        r, _ = self.req("POST", "/api/budget", json.dumps({"profile": "p2", "action": "init", "amount": 50000}), ck)
        self.assertEqual(r.status, 403)                                  # no X-Requested-With: refused
        h = dict(ck, **{"X-Requested-With": "swing-app", "Content-Type": "application/json"})
        r, _ = self.req("POST", "/api/budget", json.dumps({"profile": "p2", "action": "init", "amount": 50000}), dict(h, Origin="http://evil.example"))
        self.assertEqual(r.status, 403)                                  # another site's page: refused
        r, data = self.req("POST", "/api/budget", json.dumps({"profile": "p2", "action": "init", "amount": 50000}), h)
        self.assertEqual(r.status, 200, data)
        r, data = self.req("POST", "/api/holding", json.dumps({"profile": "p2", "symbol": "INFY", "qty": 3, "price": 1500}), h)
        self.assertEqual(r.status, 200, data)
        r, data = self.req("POST", "/api/holding", json.dumps({"profile": "p2", "symbol": "INFY", "qty": 3, "price": -1}), h)
        self.assertEqual(r.status, 400)
        self.assertIn("more than zero", json.loads(data)["error"])
        r, data = self.req("GET", "/api/quotes?symbols=INFY,TCS", headers=ck)
        self.assertEqual(json.loads(data)["quotes"]["INFY"]["price"], 100.0)
        r, data = self.req("GET", "/?p=p2", headers=ck)
        self.assertIn("INFY", data)
        r, data = self.req("GET", "/?p=p1", headers=ck)
        self.assertNotIn("data-sym='INFY'", data)                        # the other profile does not see it
        r, _ = self.req("GET", "/logout", headers=ck)
        r, _ = self.req("GET", "/api/profiles", headers=ck)
        self.assertEqual(r.status, 401)


class TestOpenAccess(TestServer):
    def setUp(self):
        Isolated.setUp(self)
        webapp.ensure_profiles()
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), webapp.make_handler(webapp.Runner(lambda a, p, l: (0, [])), lambda s: 100.0, open_access=True))
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.port = self.srv.server_address[1]

    def test_everything_needs_a_login(self):
        pass

    def test_wrong_password_and_rate_limit(self):
        pass

    def test_logged_in_flow(self):
        pass

    def test_no_login_but_other_sites_still_cannot_change_anything(self):
        r, page = self.req("GET", "/?p=p2")
        self.assertEqual(r.status, 200)
        self.assertIn("id=prof", page)
        self.assertNotIn("Log out", page)
        r, _ = self.req("GET", "/login")
        self.assertEqual(r.status, 303)
        body = json.dumps({"action": "switch", "id": "p2"})
        r, _ = self.req("POST", "/api/profiles", body, {"Content-Type": "application/json"})
        self.assertEqual(r.status, 403)                                  # no X-Requested-With: refused
        r, _ = self.req("POST", "/api/profiles", body, {"X-Requested-With": "swing-app", "Origin": "http://evil.example"})
        self.assertEqual(r.status, 403)
        r, _ = self.req("POST", "/api/profiles", body, {"X-Requested-With": "swing-app"})
        self.assertEqual(r.status, 200)
        self.assertEqual(tc.profiles()["active"], "p2")


if __name__ == "__main__":
    unittest.main()
