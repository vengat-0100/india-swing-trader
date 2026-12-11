#!/usr/bin/env python3
"""The dashboard as a small web app: two (or more) profiles, typed-in budget and holdings, live prices, rerun buttons, a daily schedule.

  python3 swing.py app user add NAME     # create a login (asks for the password twice); also: user list | user remove NAME | user passwd NAME
  python3 swing.py app user add NAME --no-password   # log in with the user ID only (a personal dashboard on a trusted network)
  python3 swing.py app                   # serve on this computer only:  http://localhost:8800
  python3 swing.py app --lan             # also serve phones and laptops on your home network: http://<this PC's address>:8800
  python3 swing.py app --lan --open      # no login at all: anyone with the link (on your network) uses it and switches profiles

Everyone needs a user ID and password. Passwords are stored only as salted PBKDF2-SHA256 hashes in trader/app_users.json.
Plain HTTP: on --lan the password crosses your Wi-Fi unencrypted, so use it only on a network you trust and never forward the port to the
internet (for access from outside, use a private tunnel such as Tailscale).

Profiles: each has its own money (ledger, holdings, sizing, risk, news, dashboard); the market scan is shared. On first start the existing
ledger becomes "Profile 1" (a backup copy is kept) and an empty "Profile 2" is created; rename them in the page.
Schedule: the full routine (`swing.py run`) starts by itself at app.run_time (default 18:30 IST) on NSE trading days while the app runs.
Standard library only. Nothing here places orders. Not financial advice.
"""
import argparse
import contextlib
import datetime
import getpass
import hashlib
import hmac
import http.server
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
SWING = os.path.join(HERE, "swing.py")
sys.path.insert(0, HERE)
import trader_common as tc  # noqa: E402

USERS_FILE = "app_users.json"
COOKIE = "swing_sid"
SESSION_SECONDS = 7 * 86400
PBKDF2_ITER = 200000
MAX_FAILS, FAIL_WINDOW = 5, 60
QUOTE_SECONDS = 30
SYMBOL_RE = re.compile(r"^[A-Z0-9&_.-]{1,20}$")
USER_RE = re.compile(r"^[A-Za-z0-9_.-]{2,32}$")

# One lock for everything that sets TRADER_PROFILE in this process and reads or writes profile files: a home app has few users, and this
# keeps two requests for different profiles from ever reading each other's files.
LOCK = threading.RLock()


# ---------- users ----------
def load_users():
    return tc.read_json(USERS_FILE) or {"users": {}}


def save_users(u):
    p = tc.write_json(USERS_FILE, u)
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass


def hash_password(pw, salt=None, iterations=PBKDF2_ITER):
    salt = salt or secrets.token_bytes(16)
    return {"salt": salt.hex(), "iter": iterations, "hash": hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), salt, iterations).hex()}


def check_password(rec, pw):
    got = hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), bytes.fromhex(rec["salt"]), rec["iter"]).hex()
    return hmac.compare_digest(got, rec["hash"])


def set_user(name, pw, nopass=False):
    """nopass=True: the user logs in with the user ID alone (for a personal dashboard on a trusted network); set a password later with
    `swing.py app user passwd NAME`."""
    if not USER_RE.match(name or ""):
        raise ValueError("User ID: 2-32 letters, digits, dot, dash or underscore.")
    if not nopass and len(pw or "") < 8:
        raise ValueError("Password: at least 8 characters.")
    u = load_users()
    rec = {"nopass": True} if nopass else hash_password(pw)
    u["users"][name] = dict(rec, created=u["users"].get(name, {}).get("created") or tc.now_ist().isoformat(timespec="seconds"))
    save_users(u)


def verify_user(name, pw):
    rec = load_users()["users"].get(name or "")
    if not rec:
        hash_password(pw or "")          # same work either way, so a wrong user ID takes as long as a wrong password
        return False
    if rec.get("nopass"):
        return True
    return check_password(rec, pw or "")


# ---------- profiles ----------
def ensure_profiles():
    """Create the registry on first start: the existing ledger becomes Profile 1 (a backup copy stays), plus an empty Profile 2."""
    with LOCK:
        reg = tc.profiles()
        if reg:
            return reg
        base = tc.trader_dir()
        moved = [n for n in sorted(tc.PERSONAL_FILES) if os.path.exists(os.path.join(base, n))]
        if moved:
            backup = os.path.join(base, "backup-before-profiles-%s" % tc.now_ist().strftime("%Y%m%d-%H%M%S"))
            os.makedirs(backup, exist_ok=True)
            for n in moved:
                shutil.copy2(os.path.join(base, n), os.path.join(backup, n))
        now = tc.now_ist().isoformat(timespec="seconds")
        p1 = tc.profile_dir("p1")
        tc.profile_dir("p2")
        for n in moved:
            shutil.move(os.path.join(base, n), os.path.join(p1, n))
        reg = {"active": "p1", "profiles": [{"id": "p1", "name": "Profile 1", "created": now}, {"id": "p2", "name": "Profile 2", "created": now}]}
        tc.save_profiles(reg)
        return reg


def _clean_name(name):
    name = " ".join(str(name or "").split())[:40]
    if not name:
        raise ValueError("Give the profile a name.")
    return name


def profile_action(body):
    with LOCK:
        reg = ensure_profiles()
        act = body.get("action")
        ids = {p["id"] for p in reg["profiles"]}
        if act == "create":
            n = 1
            while "p%d" % n in ids:
                n += 1
            pid = "p%d" % n
            reg["profiles"].append({"id": pid, "name": _clean_name(body.get("name")), "created": tc.now_ist().isoformat(timespec="seconds")})
            tc.profile_dir(pid)
            tc.save_profiles(reg)
            return {"id": pid, "message": "Profile created."}
        pid = body.get("id")
        if pid not in ids:
            raise ValueError("Unknown profile.")
        if act == "rename":
            next(p for p in reg["profiles"] if p["id"] == pid)["name"] = _clean_name(body.get("name"))
        elif act == "switch":
            reg["active"] = pid
        else:
            raise ValueError("Unknown profile action.")
        tc.save_profiles(reg)
        return {"id": pid, "message": "Saved."}


@contextlib.contextmanager
def as_profile(pid):
    with LOCK:
        old = os.environ.get("TRADER_PROFILE")
        os.environ["TRADER_PROFILE"] = pid
        try:
            yield
        finally:
            if old is None:
                os.environ.pop("TRADER_PROFILE", None)
            else:
                os.environ["TRADER_PROFILE"] = old


def swing(args, pid=None, timeout=900):
    """Run `swing.py ARGS` for one profile (None = shared market step). Returns (exit code, output lines)."""
    env = dict(os.environ)
    env.pop("TRADER_PROFILE", None)
    if pid:
        env["TRADER_PROFILE"] = pid
    r = subprocess.run([sys.executable, SWING] + [str(a) for a in args], capture_output=True, text=True, timeout=timeout, env=env)
    return r.returncode, (r.stdout + r.stderr).strip().splitlines()


def refresh_profile(pid):
    """After a change to the money or holdings: refresh funds and the holdings review, then rebuild that profile's report file."""
    swing(["funds", "sync"], pid, timeout=300)
    with as_profile(pid):
        has_pos = bool((tc.read_json("portfolio.json") or {}).get("positions"))
    if has_pos:
        swing(["monitor"], pid, timeout=300)
    import report
    with as_profile(pid):
        report.write_report()


# ---------- money and holdings ----------
def _num(v, what, integer=False, positive=True):
    try:
        x = int(v) if integer else float(v)
    except (TypeError, ValueError):
        raise ValueError("%s must be a number." % what)
    if positive and x <= 0:
        raise ValueError("%s must be more than zero." % what)
    return x


def _symbol(v):
    s = str(v or "").strip().upper().replace(".NS", "")
    if not SYMBOL_RE.match(s):
        raise ValueError("Give the NSE symbol, e.g. TCS or M&M.")
    return s


def _date(v):
    if not v:
        return None
    try:
        d = datetime.date.fromisoformat(str(v))
    except ValueError:
        raise ValueError("Dates look like 2026-12-01.")
    if d > tc.now_ist().date():
        raise ValueError("The buy date cannot be in the future.")
    return d.isoformat()


def _broker(pid, args, user):
    rc, out = swing(["broker"] + args, pid, timeout=300)
    msg = next((x for x in reversed(out) if x.strip()), "")
    if rc != 0:
        raise ValueError(msg or "The ledger refused the change.")
    refresh_profile(pid)
    return {"message": msg or "Saved."}


def budget(pid, body, user):
    act = body.get("action")
    amt = _num(body.get("amount"), "The amount")
    with as_profile(pid):
        has_ledger = "capital0" in (tc.read_json("portfolio.json") or {})
    if act == "init":
        if has_ledger:
            raise ValueError("This profile already has a ledger: add or withdraw money instead.")
        mode = body.get("mode") if body.get("mode") in ("paper", "live") else "paper"
        return _broker(pid, ["init", "--capital", amt, "--mode", mode], user)
    if act in ("deposit", "withdraw"):
        if not has_ledger:
            raise ValueError("Set a starting budget first.")
        return _broker(pid, [act, amt, "--note", "by %s in the app" % user], user)
    raise ValueError("Unknown budget action.")


def add_holding(pid, body, user):
    sym, qty, price = _symbol(body.get("symbol")), _num(body.get("qty"), "Quantity", integer=True), _num(body.get("price"), "Buy price")
    args = ["buy", sym, "--qty", qty, "--price", price, "--note", "entered by %s in the app" % user]
    d = _date(body.get("date"))
    if d:
        args += ["--date", d]
    if body.get("stop"):
        stop = _num(body.get("stop"), "Stop loss")
        if stop >= price:
            raise ValueError("The stop loss must be below the buy price.")
        args += ["--stop", stop]
    return _broker(pid, args, user)


def sell(pid, body, user):
    return _broker(pid, ["sell", _symbol(body.get("symbol")), "--qty", _num(body.get("qty"), "Quantity", integer=True),
                         "--price", _num(body.get("price"), "Sell price"), "--note", "by %s in the app" % user], user)


def move_stop(pid, body, user):
    return _broker(pid, ["stop", _symbol(body.get("symbol")), _num(body.get("price"), "Stop")], user)


# ---------- live prices ----------
_quotes, _qlock = {}, threading.Lock()


def market_open(now=None):
    now = now or tc.now_ist()
    return now.weekday() < 5 and (9, 15) <= (now.hour, now.minute) < (15, 30)


def quote(sym, fetch=None, now=None):
    """{price, source, time, live}. NSE's live quote (1-3 minutes behind) cached for 30 seconds; else the last cached close. Never a guess."""
    t = time.time()
    with _qlock:
        hit = _quotes.get(sym)
        if hit and t - hit[0] < QUOTE_SECONDS:
            return hit[1]
    stamp = tc.now_ist().strftime("%H:%M:%S")
    try:
        if fetch is None:
            import nse_mcp
            px = nse_mcp.live_quote(sym, tc.load_config())["price"]
        else:
            px = fetch(sym)
        is_open = market_open(now)
        q = {"price": float(px), "source": "NSE live" if is_open else "NSE (market closed)", "time": stamp, "live": is_open}
    except Exception:  # noqa: BLE001 - no live quote: fall back to the last close we already have
        import report
        bars = report.cached_bars(sym)
        q = ({"price": bars[-1]["c"], "source": "last close %s" % bars[-1]["d"], "time": stamp, "live": False} if bars
             else {"price": None, "source": "no price", "time": stamp, "live": False})
    with _qlock:
        _quotes[sym] = (t, q)
    return q


def quotes(symbols, fetch=None):
    syms = sorted({s for s in (x.strip().upper() for x in symbols) if SYMBOL_RE.match(s)})[:60]
    with ThreadPoolExecutor(6) as ex:
        return dict(zip(syms, ex.map(lambda s: quote(s, fetch), syms)))


# ---------- runs and the schedule ----------
class Runner:
    """One run at a time: the whole routine, or one step again. Keeps the live output tail for the page."""

    def __init__(self, execute=None):
        self.lock = threading.Lock()
        self.state = {"running": False, "label": "", "started": "", "tail": [], "last": None}
        self.execute = execute or self._execute

    def status(self):
        with self.lock:
            return json.loads(json.dumps(self.state))

    def start(self, label, job):
        with self.lock:
            if self.state["running"]:
                raise ValueError("A run is already going (%s). Wait for it to finish." % self.state["label"])
            self.state.update(running=True, label=label, started=tc.now_ist().strftime("%H:%M:%S"), tail=[])
        threading.Thread(target=self._go, args=(label, job), daemon=True).start()

    def _go(self, label, job):
        ok = False
        try:
            ok = job(self._line)
        except Exception as e:  # noqa: BLE001
            self._line("ERROR: %s" % e)
        with self.lock:
            self.state.update(running=False, last={"label": label, "finished": tc.now_ist().strftime("%d %b %H:%M"), "result": "ok" if ok else "had failures"})

    def _line(self, text):
        with self.lock:
            self.state["tail"] = (self.state["tail"] + [text])[-40:]

    @staticmethod
    def _execute(args, pid, line):
        env = dict(os.environ)
        env.pop("TRADER_PROFILE", None)
        if pid:
            env["TRADER_PROFILE"] = pid
        proc = subprocess.Popen([sys.executable, SWING] + args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1, env=env)
        tail = []
        for ln in proc.stdout:
            line(ln.rstrip())
            tail = (tail + [ln.rstrip()])[-14:]
        return proc.wait(), tail

    def run_all(self, what):
        args = {"auto": ["run"], "daily": ["daily"], "weekly": ["weekly"]}[what] + ["--no-prompt"]
        label = {"auto": "full routine", "daily": "quick daily pass", "weekly": "full weekly pass"}[what]
        self.start(label, lambda line: self.execute(args, None, line)[0] == 0)

    def rerun_step(self, name, pid):
        """Run one step from the last run again and put its new result into that run's log, then rebuild the report(s)."""
        rec, personal = None, False
        with as_profile(pid):
            plog = tc.read_json("personal_run_log.json") or {}
        log = tc.read_json("run_log.json") or {}
        for src, is_personal in ((plog, True), (log, False)):
            rec = next((s for s in src.get("steps", []) if s["name"] == name), None)
            if rec:
                personal = is_personal
                break
        if not rec or not rec.get("cmd", "").startswith("swing.py "):
            raise ValueError("No step called %r in the last run." % name)
        args = rec["cmd"].split()[1:]

        def job(line):
            t0 = time.time()
            rc, tail = self.execute(args, pid if personal else None, line)
            with LOCK:
                if personal:
                    with as_profile(pid):
                        lg = tc.read_json("personal_run_log.json") or {}
                        _update(lg, name, rc, tail, t0)
                        tc.write_json("personal_run_log.json", lg)
                else:
                    lg = tc.read_json("run_log.json") or {}
                    _update(lg, name, rc, tail, t0)
                    tc.write_json("run_log.json", lg)
                import report
                for p in ([pid] if personal else [x["id"] for x in ensure_profiles()["profiles"]]):
                    with as_profile(p):
                        report.write_report()
            return rc == 0
        self.start("rerun: %s" % name, job)


def _update(log, name, rc, tail, t0):
    for s in log.get("steps", []):
        if s["name"] == name:
            s.update(status="ok" if rc == 0 else "FAILED (exit code %d)" % rc, tail=tail, seconds=time.time() - t0,
                     rerun=tc.now_ist().isoformat(timespec="seconds"))


def run_time(cfg=None):
    t = ((cfg or tc.load_config()).get("app") or {}).get("run_time", "18:30")
    m = re.match(r"^(\d{1,2}):(\d{2})$", str(t))
    return (int(m.group(1)), int(m.group(2))) if m and int(m.group(1)) < 24 and int(m.group(2)) < 60 else (18, 30)


def next_run(now=None, holidays=None, at=None):
    """The next scheduled run: today at run_time if that is still ahead and today is a trading session, else the next session."""
    import india
    now = now or tc.now_ist()
    holidays = india.load_holidays() if holidays is None else holidays
    hh, mm = at or run_time()
    d = now.date()
    for _ in range(30):
        if india.is_session(d, holidays):
            cand = now.replace(year=d.year, month=d.month, day=d.day, hour=hh, minute=mm, second=0, microsecond=0)
            if cand > now:
                return cand
        d += datetime.timedelta(days=1)
    return None


def scheduler(runner, stop=lambda: False, sleep=time.sleep):
    target = next_run()
    while not stop():
        now = tc.now_ist()
        if target and now >= target:
            if not runner.status()["running"]:
                try:
                    runner.run_all("auto")
                except ValueError:
                    pass
            target = next_run(now + datetime.timedelta(minutes=1))
        sleep(30)


# ---------- web ----------
SESSIONS, FAILS = {}, {}
SEC_HEADERS = {"X-Frame-Options": "DENY", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", "Cache-Control": "no-store",
               "Content-Security-Policy": "default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src 'self' data:; "
                                          "connect-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"}

LOGIN_PAGE = """<!doctype html><html lang=en><head><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>
<meta name=theme-color content='#080d1a'><title>Swing Dashboard - log in</title><style>
body{margin:0;min-height:100vh;display:grid;place-items:center;background:radial-gradient(900px 500px at 10%% -10%%,rgba(56,189,248,.15),transparent 60%%),
radial-gradient(800px 500px at 100%% 0,rgba(167,139,250,.15),transparent 60%%),#080d1a;color:#e7ecf6;font:15px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
form{background:#101830;border:1px solid #1e2948;border-radius:16px;padding:26px 24px;width:min(340px,90vw);display:flex;flex-direction:column;gap:12px}
h1{margin:0 0 4px;font-size:1.35rem;background:linear-gradient(90deg,#38bdf8,#a78bfa,#f472b6);-webkit-background-clip:text;background-clip:text;color:transparent}
label{display:flex;flex-direction:column;gap:4px;font-size:.8rem;color:#8d99b8}input{font:inherit;color:#e7ecf6;background:#0c1328;border:1px solid #1e2948;border-radius:9px;padding:9px 10px}
button{font:inherit;font-weight:650;color:#fff;background:linear-gradient(135deg,#0284c7,#7c3aed);border:0;border-radius:9px;padding:10px;cursor:pointer}
.err{color:#fb7185;font-size:.88rem}</style></head><body><form method=post action='/login'><h1>Swing Trading Dashboard</h1>%s
<label>User ID<input name=user autocomplete=username required autofocus></label><label>Password (leave empty if your login has none)<input name=password type=password autocomplete=current-password></label>
<button type=submit>Log in</button></form></body></html>"""


OPEN_USER = "open access"


def make_handler(runner, quote_fetch=None, open_access=False):
    """open_access: no login at all; anyone who can reach the address uses the dashboard (and picks the profile in the header)."""
    class Handler(http.server.BaseHTTPRequestHandler):
        server_version = "SwingDashboard"
        sys_version = ""

        def log_message(self, fmt, *args):
            if not self.path.startswith("/api/quotes") and not self.path.startswith("/api/run"):
                sys.stderr.write("%s %s\n" % (tc.now_ist().strftime("%H:%M:%S"), fmt % args))

        # -- plumbing --
        def _send(self, code, body, ctype="text/html; charset=utf-8", headers=None):
            data = body.encode("utf-8") if isinstance(body, str) else body
            self.send_response(code)
            for k, v in dict(SEC_HEADERS, **(headers or {})).items():
                self.send_header(k, v)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _json(self, code, obj):
            self._send(code, json.dumps(obj), "application/json")

        def _redirect(self, to, headers=None):
            self._send(303, "", headers=dict({"Location": to}, **(headers or {})))

        def _user(self):
            if open_access:
                return OPEN_USER
            raw = self.headers.get("Cookie", "")
            for part in raw.split(";"):
                k, _, v = part.strip().partition("=")
                if k == COOKIE:
                    s = SESSIONS.get(v)
                    if s and s["exp"] > time.time() and s["user"] in load_users()["users"]:
                        return s["user"]
                    SESSIONS.pop(v, None)
            return None

        def _ip(self):
            return self.client_address[0]

        def _limited(self):
            now = time.time()
            FAILS[self._ip()] = [t for t in FAILS.get(self._ip(), []) if now - t < FAIL_WINDOW]
            return len(FAILS[self._ip()]) >= MAX_FAILS

        def _body(self, limit=65536):
            n = int(self.headers.get("Content-Length") or 0)
            if n > limit:
                raise ValueError("Request too large.")
            return self.rfile.read(n).decode("utf-8", "replace") if n else ""

        def _same_origin(self):
            origin = self.headers.get("Origin")
            if not origin:
                return True
            return urllib.parse.urlparse(origin).netloc == self.headers.get("Host", "")

        def _profile(self, pid):
            reg = ensure_profiles()
            pid = pid or reg["active"]
            if not any(p["id"] == pid for p in reg["profiles"]):
                raise ValueError("Unknown profile.")
            return pid, reg

        # -- GET --
        def do_GET(self):
            url = urllib.parse.urlparse(self.path)
            qs = urllib.parse.parse_qs(url.query)
            if url.path == "/login":
                return self._redirect("/") if open_access else self._send(200, LOGIN_PAGE % "")
            if url.path == "/logout":
                for part in self.headers.get("Cookie", "").split(";"):
                    k, _, v = part.strip().partition("=")
                    if k == COOKIE:
                        SESSIONS.pop(v, None)
                return self._redirect("/login", {"Set-Cookie": "%s=; Max-Age=0; Path=/; HttpOnly; SameSite=Strict" % COOKIE})
            if url.path == "/favicon.ico":
                return self._send(204, "")
            user = self._user()
            if not user:
                if url.path.startswith("/api/"):
                    return self._json(401, {"error": "Please log in."})
                return self._redirect("/login")
            try:
                if url.path == "/":
                    pid, reg = self._profile((qs.get("p") or [None])[0])
                    import report
                    nr = next_run()
                    with as_profile(pid):
                        page = report.render_html(report.build_data(), app={"user": user, "open": open_access, "profiles": reg["profiles"], "active": pid,
                                                                            "next_run": nr.isoformat(timespec="minutes") if nr else None})
                    return self._send(200, page)
                if url.path == "/api/profiles":
                    reg = ensure_profiles()
                    return self._json(200, reg)
                if url.path == "/api/run":
                    return self._json(200, runner.status())
                if url.path == "/api/quotes":
                    syms = (qs.get("symbols") or [""])[0].split(",")
                    return self._json(200, {"quotes": quotes(syms, quote_fetch), "time": tc.now_ist().strftime("%H:%M:%S")})
            except ValueError as e:
                return self._json(400, {"error": str(e)})
            return self._send(404, "Not found")

        # -- POST --
        def do_POST(self):
            url = urllib.parse.urlparse(self.path)
            if url.path == "/login":
                if self._limited():
                    return self._send(429, LOGIN_PAGE % "<div class=err>Too many tries. Wait a minute.</div>")
                try:
                    form = urllib.parse.parse_qs(self._body(4096))
                except ValueError:
                    return self._send(400, LOGIN_PAGE % "<div class=err>Bad request.</div>")
                name, pw = (form.get("user") or [""])[0].strip(), (form.get("password") or [""])[0]
                if verify_user(name, pw):
                    tok = secrets.token_urlsafe(32)
                    SESSIONS[tok] = {"user": name, "exp": time.time() + SESSION_SECONDS}
                    return self._redirect("/", {"Set-Cookie": "%s=%s; Max-Age=%d; Path=/; HttpOnly; SameSite=Strict" % (COOKIE, tok, SESSION_SECONDS)})
                FAILS.setdefault(self._ip(), []).append(time.time())
                return self._send(401, LOGIN_PAGE % "<div class=err>Wrong user ID or password.</div>")
            user = self._user()
            if not user:
                return self._json(401, {"error": "Please log in."})
            if self.headers.get("X-Requested-With") != "swing-app" or not self._same_origin():
                return self._json(403, {"error": "Refused: not sent from the dashboard."})
            try:
                body = json.loads(self._body() or "{}")
                if not isinstance(body, dict):
                    raise ValueError("Bad request.")
                if url.path == "/api/profiles":
                    return self._json(200, profile_action(body))
                pid, _ = self._profile(body.get("profile"))
                if url.path == "/api/run":
                    if body.get("step"):
                        runner.rerun_step(str(body["step"]), pid)
                        return self._json(200, {"message": "Running %s again..." % body["step"]})
                    what = body.get("what", "auto")
                    if what not in ("auto", "daily", "weekly"):
                        raise ValueError("Unknown run.")
                    runner.run_all(what)
                    return self._json(200, {"message": "Run started."})
                route = {"/api/budget": budget, "/api/holding": add_holding, "/api/sell": sell, "/api/stop": move_stop}.get(url.path)
                if not route:
                    return self._json(404, {"error": "Not found."})
                return self._json(200, route(pid, body, user))
            except (ValueError, json.JSONDecodeError) as e:
                return self._json(400, {"error": str(e)})
            except subprocess.TimeoutExpired:
                return self._json(504, {"error": "That took too long. Try again."})

    return Handler


def lan_address():
    """This computer's address on the home network (no packet is sent: connecting a UDP socket only picks the route)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            return s.getsockname()[0]
    except OSError:
        return None


# ---------- CLI ----------
def ask_password(name):
    a = getpass.getpass("Password for %s (8+ characters): " % name)
    if a != getpass.getpass("Same password again: "):
        sys.exit("The two passwords differ. Nothing saved.")
    return a


def cmd_user(args):
    if args.action == "list":
        users = load_users()["users"]
        print("\n".join("  %s (since %s)%s" % (n, u.get("created", "?")[:10], ", no password" if u.get("nopass") else "")
                        for n, u in sorted(users.items())) or "  (no users yet)")
        return 0
    if not args.name:
        sys.exit("Give the user ID, e.g. `swing.py app user %s NAME`." % args.action)
    if args.action == "remove":
        u = load_users()
        if u["users"].pop(args.name, None) is None:
            sys.exit("No user %s." % args.name)
        save_users(u)
        print("Removed %s." % args.name)
        return 0
    if args.action == "passwd" and args.name not in load_users()["users"]:
        sys.exit("No user %s: add it with `swing.py app user add %s`." % (args.name, args.name))
    if args.action == "add" and args.name in load_users()["users"]:
        sys.exit("%s already exists: use `user passwd %s` to change the password." % (args.name, args.name))
    try:
        if args.no_password and args.action == "add":
            set_user(args.name, None, nopass=True)
        else:
            set_user(args.name, ask_password(args.name))
    except ValueError as e:
        sys.exit(str(e))
    print("Saved %s%s." % (args.name, " (no password: anyone who can open the page and types this ID gets in)" if args.no_password else ""))
    return 0


def cmd_serve(args):
    if not args.open and not load_users()["users"]:
        if not sys.stdin.isatty():
            sys.exit("No users yet. Create one first: python3 swing.py app user add NAME")
        print("No users yet: create the first login.")
        name = input("User ID: ").strip()
        try:
            set_user(name, ask_password(name))
        except ValueError as e:
            sys.exit(str(e))
    reg = ensure_profiles()
    runner = Runner()
    host = "0.0.0.0" if args.lan else "127.0.0.1"
    srv = http.server.ThreadingHTTPServer((host, args.port), make_handler(runner, open_access=args.open))
    threading.Thread(target=scheduler, args=(runner,), daemon=True).start()
    nr = next_run()
    print("Swing dashboard running. Profiles: %s." % ", ".join(p["name"] for p in reg["profiles"]))
    print("  On this computer:  http://localhost:%d" % args.port)
    if args.lan:
        ip = lan_address()
        print("  On your network:   http://%s:%d   (same Wi-Fi only; plain HTTP, so use a network you trust)" % (ip or "<this PC's address>", args.port))
    if args.open:
        print("  OPEN: no login. Anyone who can reach these addresses can see and change both profiles.")
    print("  Next scheduled run: %s IST. Press Ctrl+C to stop." % (nr.strftime("%a %d %b %H:%M") if nr else "none"))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    return 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] == "user":
        ap = argparse.ArgumentParser(prog="swing.py app user")
        ap.add_argument("action", choices=["add", "list", "remove", "passwd"])
        ap.add_argument("name", nargs="?")
        ap.add_argument("--no-password", action="store_true", help="log in with the user ID only (trusted network)")
        return cmd_user(ap.parse_args(argv[1:]))
    ap = argparse.ArgumentParser(prog="swing.py app", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--lan", action="store_true", help="also serve other devices on your home network")
    ap.add_argument("--port", type=int, default=8800)
    ap.add_argument("--open", action="store_true", help="no login: anyone who can reach the address uses the dashboard")
    return cmd_serve(ap.parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
