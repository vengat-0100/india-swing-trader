#!/usr/bin/env python3
"""Telegram assistant: asks you each trading morning what changed, updates your portfolio, then sends the dashboard. Text only.

  python3 swing.py telegram setup     # once: links the bot to YOUR chat (send /start to your bot when asked)
  python3 swing.py telegram test      # sends a test message
  python3 swing.py telegram run       # keeps running: the daily schedule + your replies (leave it on)

Create the bot with @BotFather in Telegram (send /newbot) and keep the token private: put it in the TELEGRAM_BOT_TOKEN environment variable or in
trader/telegram_token.txt. Only the chat that completed `setup` is ever answered. Nothing here places orders.

Daily schedule (IST, trading days; times in config "telegram"; a run missed because the computer slept still happens when it wakes, inside its window):
  08:45  "Good morning": asks (1) what you bought/sold, (2) money added or withdrawn, then sends the dashboard (swing.py daily)
  09:30  live check of the shortlist and your stops, sent as a short message
  18:30  full evening analysis (swing.py weekly = scan, picks, risk) so tomorrow's dashboard has fresh picks
  Sat 10:00  asks for your whole portfolio + cash again and replaces the ledger (Sun 10:00 reminder if not done)

What you can type (one per line):
  bought TCS 10 @ 4100            bought TCS 10 @ 4100 sl 3950        sold INFY 5 @ 1500
  added 50000   (also 50k, 1.5 lakh)      withdraw 20000      stop TCS 3950      none
Weekly portfolio: lines like  TCS 10 4100  (symbol, quantity, average price, optional stop) plus  cash 50000, or attach your broker's holdings CSV.
Every change is read back to you and saved only after you reply yes. Commands: /morning /weekly /report /status /cancel /help
"""
import argparse
import contextlib
import datetime
import io
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import trader_common as tc  # noqa: E402

API = "https://api.telegram.org"
HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULTS = {"morning": "08:45", "confirm": "09:30", "evening": "18:30", "evening_mode": "weekly", "weekly": "10:00"}
WINDOWS = {"morning": ("08:45", "11:30"), "confirm": ("09:30", "15:00"), "evening": ("18:30", "23:30"), "weekly": ("10:00", "20:00")}


def conf(cfg):
    out = dict(DEFAULTS)
    out.update((cfg or {}).get("telegram") or {})
    return out


# ---------------------------------------------------------------- parsing (pure functions)
SYM = r"[A-Za-z0-9&\-\.]{1,20}"
NUM = r"[\d,]+(?:\.\d+)?"
BUY_RE = re.compile(r"^(?:bought|buy|b)\s+(%s)\s+(\d+)\s*(?:shares?|qty|x)?\s*(?:@|at)\s*(?:rs\.?|₹)?\s*(%s)(?:\s+(?:stop|sl|stoploss)\s*(?:rs\.?|₹)?\s*(%s))?$" % (SYM, NUM, NUM), re.I)
SELL_RE = re.compile(r"^(?:sold|sell|s)\s+(%s)\s+(\d+)\s*(?:shares?|qty|x)?\s*(?:@|at)\s*(?:rs\.?|₹)?\s*(%s)$" % (SYM, NUM), re.I)
STOP_RE = re.compile(r"^(?:stop|sl)\s+(%s)\s+(?:@\s*|at\s+)?(?:rs\.?|₹)?\s*(%s)$" % (SYM, NUM), re.I)
ADD_RE = re.compile(r"^(?:added|add|deposit|deposited|topup|top up)\s+(.+)$", re.I)
OUT_RE = re.compile(r"^(?:withdraw|withdrew|withdrawn)\s+(.+)$", re.I)
CASH_RE = re.compile(r"^(?:cash|funds|free cash)\s*(?::|=)?\s*(.+)$", re.I)
HOLD_RE = re.compile(r"^(%s)[\s,]+(\d+)[\s,]+(?:rs\.?|₹)?\s*(%s)(?:[\s,]+(?:rs\.?|₹)?\s*(%s))?$" % (SYM, NUM, NUM), re.I)
NONE_WORDS = {"none", "no", "nothing", "nil", "n", "skip", "nope", "no change"}
YES_WORDS = {"yes", "y", "ok", "okay", "confirm", "save", "done", "correct", "yep"}
NO_WORDS = {"no", "n", "cancel", "wrong", "nope"}
MULT = {"k": 1e3, "l": 1e5, "lakh": 1e5, "lakhs": 1e5, "lac": 1e5, "lacs": 1e5, "cr": 1e7, "crore": 1e7}


def num(s):
    return float(s.replace(",", ""))


def parse_money(text, allow_zero=False):
    """'50,000' / '50k' / '1.5 lakh' / '₹50000' -> float, or None."""
    s = text.lower().replace("₹", "").replace("rs.", "").replace("rs", "").replace(",", "").strip()
    m = re.match(r"^([\d.]+)\s*(k|l|lakh|lakhs|lac|lacs|cr|crore)?$", s)
    if not m:
        return None
    try:
        v = float(m.group(1)) * MULT.get(m.group(2), 1)
    except ValueError:
        return None
    return v if (v > 0 or (allow_zero and v == 0)) else None


def parse_lines(text):
    """Free text -> (actions, bad_lines). Each action is a dict with kind: buy|sell|stop|deposit|withdraw."""
    actions, bad = [], []
    for raw in re.split(r"[\n;]+", text or ""):
        line = raw.strip().strip(".")
        if not line:
            continue
        m = BUY_RE.match(line)
        if m:
            actions.append({"kind": "buy", "symbol": m.group(1).upper(), "qty": int(m.group(2)), "price": num(m.group(3)),
                            "stop": num(m.group(4)) if m.group(4) else None})
            continue
        m = SELL_RE.match(line)
        if m:
            actions.append({"kind": "sell", "symbol": m.group(1).upper(), "qty": int(m.group(2)), "price": num(m.group(3))})
            continue
        m = STOP_RE.match(line)
        if m:
            actions.append({"kind": "stop", "symbol": m.group(1).upper(), "price": num(m.group(2))})
            continue
        m = ADD_RE.match(line) or OUT_RE.match(line)
        if m:
            amt = parse_money(m.group(1))
            if amt:
                actions.append({"kind": "deposit" if ADD_RE.match(line) else "withdraw", "amount": amt})
                continue
        bad.append(line)
    good = []
    for a in actions:
        if a["kind"] in ("buy", "sell") and (a["qty"] <= 0 or a["price"] <= 0):
            bad.append("quantity and price must be above zero: %s" % describe(a))
        else:
            good.append(a)
    return good, bad


def parse_holdings_text(text):
    """Lines 'TCS 10 4100 [stop]' + optional 'cash 50000' -> (rows, cash or None, bad_lines)."""
    rows, cash, bad = [], None, []
    for raw in re.split(r"[\n;]+", text or ""):
        line = raw.strip()
        if not line:
            continue
        m = CASH_RE.match(line)
        if m:
            cash = parse_money(m.group(1), allow_zero=True)
            if cash is None:
                bad.append(line)
            continue
        m = HOLD_RE.match(line)
        if m and int(m.group(2)) > 0 and num(m.group(3)) > 0:
            rows.append({"symbol": m.group(1).upper(), "quantity": int(m.group(2)), "avg price": num(m.group(3)),
                         "stop": num(m.group(4)) if m.group(4) else ""})
        else:
            bad.append(line)
    return rows, cash, bad


def inr(x):
    s = "%.2f" % x
    whole, _, frac = s.partition(".")
    head, tail = whole[:-3], whole[-3:]
    if head:
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        tail = ",".join(parts) + "," + tail
    return "₹" + tail + ("" if frac == "00" else "." + frac)


def describe(a):
    k = a["kind"]
    if k == "buy":
        return "BUY %d %s @ %s%s" % (a["qty"], a["symbol"], inr(a["price"]), (" (stop %s)" % inr(a["stop"])) if a.get("stop") else "")
    if k == "sell":
        return "SELL %d %s @ %s" % (a["qty"], a["symbol"], inr(a["price"]))
    if k == "stop":
        return "STOP for %s at %s" % (a["symbol"], inr(a["price"]))
    return "%s %s" % ("ADD cash" if k == "deposit" else "WITHDRAW cash", inr(a["amount"]))


def reply_kind(text):
    t = (text or "").strip().lower().rstrip(".!")
    if t in YES_WORDS:
        return "yes"
    if t in NO_WORDS:
        return "no"
    if t in NONE_WORDS:
        return "none"
    return "text"


# ---------------------------------------------------------------- Telegram client (stdlib)
class Tg:
    def __init__(self, token, timeout=35):
        self.token, self.timeout = token, timeout

    def _call(self, method, params=None, files=None):
        url = "%s/bot%s/%s" % (API, self.token, method)
        if files:
            boundary = uuid.uuid4().hex
            body = b""
            for k, v in (params or {}).items():
                body += ("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n" % (boundary, k, v)).encode("utf-8")
            for k, (fname, data) in files.items():
                body += ("--%s\r\nContent-Disposition: form-data; name=\"%s\"; filename=\"%s\"\r\nContent-Type: application/octet-stream\r\n\r\n" % (boundary, k, fname)).encode("utf-8")
                body += data + b"\r\n"
            body += ("--%s--\r\n" % boundary).encode("utf-8")
            req = urllib.request.Request(url, data=body, headers={"Content-Type": "multipart/form-data; boundary=" + boundary})
        else:
            req = urllib.request.Request(url, data=json.dumps(params or {}).encode("utf-8"), headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout + (params or {}).get("timeout", 0)) as r:
                out = json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            raise RuntimeError("Telegram %s: HTTP %s" % (method, e.code))
        except Exception as e:  # noqa: BLE001
            raise RuntimeError("Telegram %s: %s" % (method, type(e).__name__))
        if not out.get("ok"):
            raise RuntimeError("Telegram %s: %s" % (method, out.get("description", "error")))
        return out["result"]

    def updates(self, offset, wait=20):
        return self._call("getUpdates", {"offset": offset, "timeout": wait})

    def send(self, chat_id, text):
        text = text or " "
        for i in range(0, len(text), 3900):
            self._call("sendMessage", {"chat_id": chat_id, "text": text[i:i + 3900], "disable_web_page_preview": True})

    def send_file(self, chat_id, path, caption=""):
        with open(path, "rb") as f:
            self._call("sendDocument", {"chat_id": chat_id, "caption": caption[:900]}, {"document": (os.path.basename(path), f.read())})

    def download(self, file_id):
        info = self._call("getFile", {"file_id": file_id})
        with urllib.request.urlopen("%s/file/bot%s/%s" % (API, self.token, info["file_path"]), timeout=self.timeout) as r:
            return r.read()


def load_token():
    t = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if t:
        return t
    for p in (tc.path("telegram_token.txt"), os.path.expanduser("~/.swing_telegram_token")):
        if os.path.exists(p):
            with open(p, encoding="utf-8") as f:
                t = f.read().strip()
            if t:
                return t
    return ""


# ---------------------------------------------------------------- the assistant
def run_swing(args, timeout=3600):
    """Run `swing.py <args>` in a child process: (returncode, output)."""
    try:
        p = subprocess.run([sys.executable, os.path.join(HERE, "swing.py")] + args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           timeout=timeout, env=os.environ.copy())
        return p.returncode, p.stdout.decode("utf-8", "replace")
    except subprocess.TimeoutExpired:
        return 1, "timed out after %d minutes" % (timeout // 60)
    except Exception as e:  # noqa: BLE001
        return 1, str(e)


class Bot:
    def __init__(self, tg, cfg, runner=run_swing, background=True, holidays=None):
        self.tg, self.cfg, self.c = tg, cfg, conf(cfg)
        self.runner, self.background, self.holidays = runner, background, holidays
        self.lock = threading.Lock()
        self.busy = ""
        st = tc.read_json("telegram_state.json", {}) or {}
        self.st = {"chat_id": st.get("chat_id") or self.c.get("chat_id"), "offset": st.get("offset", 0), "mode": st.get("mode", "idle"),
                   "pending": st.get("pending", []), "hold_rows": st.get("hold_rows", []), "hold_cash": st.get("hold_cash"),
                   "last": st.get("last", {})}

    # -- persistence / sending
    def save(self):
        tc.write_json("telegram_state.json", self.st)

    def say(self, text):
        if self.st["chat_id"]:
            self.tg.send(self.st["chat_id"], text)

    def set_mode(self, mode, **kw):
        self.st["mode"] = mode
        self.st.update(kw)
        self.save()

    # -- applying changes to the ledger (uses the same code as `swing.py broker ...`)
    def apply(self, actions):
        import broker
        cfg, risk = tc.load_config(), broker.load_risk()
        out = []
        for a in actions:
            buf = io.StringIO()
            ns = argparse.Namespace(symbol=a.get("symbol", ""), qty=a.get("qty", 0), price=a.get("price", 0), date=None, note="telegram",
                                    stop=a.get("stop"), sector=None, amount=a.get("amount", 0))
            try:
                with contextlib.redirect_stdout(buf):
                    if a["kind"] in ("buy", "sell"):
                        broker.cmd_trade(ns, cfg, risk, a["kind"].upper())
                    elif a["kind"] in ("deposit", "withdraw"):
                        broker.cmd_cash(ns, cfg, risk, a["kind"].upper())
                    else:
                        broker.cmd_stop(ns, cfg, risk)
                out.append((a, True, buf.getvalue().strip()))
            except SystemExit as e:
                out.append((a, False, str(e.code)))
            except Exception as e:  # noqa: BLE001
                out.append((a, False, "%s" % e))
        return out

    def has_ledger(self):
        return os.path.exists(tc.path("portfolio.json"))

    # -- flows
    def start_morning(self):
        if not self.has_ledger():
            return self.start_weekly(first=True)
        self.set_mode("q1", pending=[])
        self.say("Good morning!\n\n1) Did you buy or sell anything since yesterday?\nReply one per line, like:\nbought TCS 10 @ 4100\nsold INFY 5 @ 1500\nOr reply: none")

    def start_weekly(self, first=False):
        self.set_mode("w1", hold_rows=[], hold_cash=None, pending=[])
        head = "No portfolio on file yet. " if first else "Weekend update. "
        self.say(head + "Send your whole portfolio so everything stays correct.\n\nOne holding per line: SYMBOL quantity average-price [stop]\nTCS 10 4100\nINFY 5 1500 1400\n\nThen your free cash: cash 50000\n(or attach your broker's holdings CSV file)\nReply /cancel to skip.")

    def ask_budget(self):
        self.set_mode("q2", pending=[])
        self.say("2) Did you add or take out any money?\nExamples: added 50000   or   withdraw 20000\nOr reply: none")

    def confirm_text(self, actions):
        return "I understood:\n" + "\n".join("• " + describe(a) for a in actions) + "\n\nReply yes to save, or send the corrected lines."

    def handle_trades(self, text, stage):
        kind = reply_kind(text)
        if stage in ("q1c", "q2c") and kind == "yes":
            res = self.apply(self.st["pending"])
            lines = [("✓ " if ok else "✗ ") + describe(a) + ("" if ok else " — " + msg) for a, ok, msg in res]
            self.say("\n".join(lines))
            if stage == "q1c":
                self.ask_budget()
            else:
                self.run_dashboard()
            return
        if stage in ("q1c", "q2c") and kind == "no":
            self.set_mode("q1" if stage == "q1c" else "q2", pending=[])
            self.say("OK, nothing saved. Send the lines again, or reply none.")
            return
        if kind in ("none", "no") and stage in ("q1", "q2"):
            self.ask_budget() if stage == "q1" else self.run_dashboard()
            return
        actions, bad = parse_lines(text)
        if bad or not actions:
            self.say("I could not read:\n" + "\n".join("• " + b for b in bad or [text.strip()[:80]]) +
                     "\n\nUse: bought TCS 10 @ 4100 / sold INFY 5 @ 1500 / added 50000 / withdraw 20000 / stop TCS 3950 / none")
            return
        self.set_mode("q1c" if stage in ("q1", "q1c") else "q2c", pending=actions)
        self.say(self.confirm_text(actions))

    def handle_weekly(self, text, doc_bytes=None):
        rows, cash, bad = parse_holdings_text(text) if text else ([], None, [])
        if doc_bytes is not None:
            import broker
            tmp = tc.path("telegram_upload.csv")
            with open(tmp, "wb") as f:
                f.write(doc_bytes)
            parsed, skipped = broker.parse_holdings(tmp)
            rows = [{"symbol": r["symbol"], "quantity": r["qty"], "avg price": r["price"], "stop": r["stop"]} for r in parsed]
            bad = ["skipped: %s" % s for s in skipped]
        if self.st["mode"] == "w1c":
            kind = reply_kind(text)
            if kind == "yes":
                return self.finish_weekly()
            if kind == "no":
                self.set_mode("w1", hold_rows=[], hold_cash=None)
                return self.say("OK, nothing saved. Send your holdings again.")
        if bad:
            self.say("I could not read:\n" + "\n".join("• " + b for b in bad) + "\n\nFormat: TCS 10 4100 (symbol, quantity, average price) and cash 50000")
            if not rows and cash is None:
                return
        if rows:
            self.st["hold_rows"] = rows
        if cash is not None:
            self.st["hold_cash"] = cash
        self.save()
        if not self.st["hold_rows"]:
            return self.say("Send your holdings, one per line: TCS 10 4100")
        if self.st["hold_cash"] is None:
            return self.say("Got %d holding(s). Now your free cash: cash 50000 (send cash 0 if none)." % len(self.st["hold_rows"]))
        self.set_mode("w1c")
        cost = sum(r["quantity"] * r["avg price"] for r in self.st["hold_rows"])
        self.say("I understood:\n" + "\n".join("• %d %s @ %s" % (r["quantity"], r["symbol"], inr(r["avg price"])) for r in self.st["hold_rows"]) +
                 "\n\nCash: %s\nInvested at cost: %s\n\nThis REPLACES your saved portfolio (the old one is backed up). Reply yes to save." % (inr(self.st["hold_cash"]), inr(cost)))

    def finish_weekly(self):
        import broker
        import csv
        tmp = tc.path("telegram_holdings.csv")
        with open(tmp, "w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=["symbol", "quantity", "avg price", "stop"])
            w.writeheader()
            w.writerows(self.st["hold_rows"])
        mode = (tc.read_json("portfolio.json", {}) or {}).get("mode", "live")
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                pf, skipped, nostop = broker.import_holdings(tmp, float(self.st["hold_cash"]), True, mode, tc.load_config(), broker.load_risk())
        except SystemExit as e:
            self.set_mode("idle")
            return self.say("Could not save: %s" % e.code)
        self.st["last"]["weekly_done"] = tc.now_ist().date().isoformat()
        self.set_mode("idle", hold_rows=[], hold_cash=None)
        msg = "Saved: %d holding(s), cash %s, total %s." % (len(pf["positions"]), inr(pf["cash"]), inr(pf["capital"]))
        if nostop:
            msg += "\nNo stop given for: %s. They use a default stop 7%% below your average price. Set real ones with: stop SYMBOL PRICE" % ", ".join(nostop)
        self.say(msg)

    # -- running the analysis
    def _work(self, label, fn):
        if not self.lock.acquire(blocking=False):
            return self.say("Still busy with: %s. Try again in a few minutes." % self.busy)
        self.busy = label

        def go():
            try:
                fn()
            except Exception as e:  # noqa: BLE001
                self.say("%s failed: %s" % (label, str(e)[:200]))
            finally:
                self.busy = ""
                self.lock.release()
        if self.background:
            threading.Thread(target=go, daemon=True).start()
        else:
            go()

    def run_dashboard(self):
        self.set_mode("idle")
        self.say("Thanks. Updating the dashboard now, this takes a few minutes…")

        def job():
            rc, out = self.runner(["daily", "--no-prompt"])
            self.send_dashboard(rc, out)
        self._work("the morning dashboard", job)

    def send_dashboard(self, rc=0, out=""):
        md = tc.path("report.md")
        if os.path.exists(md):
            with open(md, encoding="utf-8") as f:
                text = f.read()
            self.say(text.replace("**", "")[:7000])
        else:
            self.say("No report found. Output tail:\n" + out[-600:])
        html = tc.path("report.html")
        if os.path.exists(html) and self.st["chat_id"]:
            self.tg.send_file(self.st["chat_id"], html, "Full dashboard: open in a browser")
        if rc not in (0, None):
            self.say("Some steps failed. The report above still shows what worked.")

    def run_evening(self):
        mode = self.c["evening_mode"] if self.c["evening_mode"] in ("weekly", "daily", "auto") else "weekly"

        def job():
            rc, out = self.runner([mode, "--no-prompt"])
            if rc not in (0, None):
                self.say("Evening analysis finished with problems. Send /report to see the latest dashboard, or check the log.")
        self._work("the evening analysis", job)

    def run_confirm(self):
        def job():
            rc, out = self.runner(["confirm"], timeout=600)
            body = out.strip()
            if body:
                self.say("Live check (9:30):\n" + body[-1500:])
        self._work("the live check", job)

    # -- incoming messages
    def handle(self, upd):
        msg = upd.get("message") or {}
        chat = (msg.get("chat") or {}).get("id")
        if chat is None or str(chat) != str(self.st["chat_id"]):
            return                                     # strangers get no reply at all
        text = (msg.get("text") or "").strip()
        doc = msg.get("document")
        low = text.lower()
        if low.startswith("/"):
            cmd = low.split()[0].split("@")[0]
            return self.command(cmd)
        mode = self.st["mode"]
        if doc and mode in ("w1", "w1c", "idle"):
            if mode == "idle":
                self.set_mode("w1", hold_rows=[], hold_cash=None)
            try:
                data = self.tg.download(doc["file_id"])
            except Exception as e:  # noqa: BLE001
                return self.say("Could not download the file: %s" % e)
            return self.handle_weekly("", doc_bytes=data)
        if mode in ("q1", "q1c", "q2", "q2c"):
            return self.handle_trades(text, mode)
        if mode in ("w1", "w1c"):
            return self.handle_weekly(text)
        # idle: understand a trade line anyway
        actions, bad = parse_lines(text)
        if actions and not bad:
            self.set_mode("q1c", pending=actions)
            return self.say(self.confirm_text(actions))
        self.say("I am here. Send /morning for the daily update, /report for the latest dashboard, /help for what I understand.")

    def command(self, cmd):
        if cmd == "/start":
            return self.say("Hello! I am linked to this chat. /help shows what I can do.")
        if cmd == "/help":
            return self.say(__doc__.split("What you can type", 1)[1].split("Every change", 1)[0].strip() if "What you can type" in __doc__ else "See README.")
        if cmd == "/morning":
            return self.start_morning()
        if cmd == "/weekly":
            return self.start_weekly()
        if cmd == "/cancel":
            self.set_mode("idle", pending=[], hold_rows=[], hold_cash=None)
            return self.say("Cancelled. Nothing was saved.")
        if cmd == "/report":
            return self.send_dashboard()
        if cmd == "/status":
            pf = tc.read_json("portfolio.json")
            if not pf:
                return self.say("No portfolio yet. Send /weekly.")
            return self.say("Portfolio: %d open position(s), cash %s, total %s.\nBot state: %s%s" % (
                len(pf.get("positions", [])), inr(pf.get("cash", 0)), inr(pf.get("capital", 0)), self.st["mode"], (" · busy: " + self.busy) if self.busy else ""))
        self.say("Unknown command. /help")

    # -- the daily schedule
    def tick(self, now=None):
        now = now or tc.now_ist()
        d = now.date().isoformat()
        hhmm = "%02d:%02d" % (now.hour, now.minute)
        last = self.st["last"]
        import india
        hol = india.load_holidays() if self.holidays is None else self.holidays
        session = india.is_session(now.date(), hol)

        def due(task, when=None):
            lo, hi = WINDOWS[task]
            lo = when or self.c.get(task, lo)
            return lo <= hhmm < hi and last.get(task) != d
        if session and due("morning"):
            if self.st["mode"] != "idle":
                self.st["mode"] = "idle"                     # a stale conversation from yesterday never blocks today
            last["morning"] = d
            self.save()
            self.start_morning()
        if session and due("confirm"):
            last["confirm"] = d
            self.save()
            self.run_confirm()
        if session and due("evening"):
            last["evening"] = d
            self.save()
            self.run_evening()
        if now.weekday() == 5 and due("weekly"):
            last["weekly"] = d
            self.save()
            self.start_weekly()
        if now.weekday() == 6 and hhmm >= self.c["weekly"] and hhmm < "20:00" and last.get("weekly_remind") != d and \
                last.get("weekly_done", "") < (now.date() - datetime.timedelta(days=1)).isoformat():
            last["weekly_remind"] = d
            self.save()
            self.start_weekly()


def serve(bot, stop=lambda: False, sleep=time.sleep):
    bot.say("Bot is running. Morning check-in at %s IST on trading days." % bot.c["morning"])
    errors = 0
    while not stop():
        try:
            for upd in bot.tg.updates(bot.st["offset"], wait=20):
                bot.st["offset"] = upd["update_id"] + 1
                bot.save()
                bot.handle(upd)
            bot.tick()
            errors = 0
        except RuntimeError as e:
            errors += 1
            print("%s (retry %d)" % (e, errors), flush=True)
            sleep(min(60, 5 * errors))


# ---------------------------------------------------------------- commands
def need_token():
    tok = load_token()
    if not tok:
        sys.exit("No bot token. Create a bot with @BotFather, then set the TELEGRAM_BOT_TOKEN environment variable (or put the token in %s)." % tc.path("telegram_token.txt"))
    return tok


def cmd_setup(args, cfg):
    tg = Tg(need_token())
    bot = Bot(tg, cfg)
    print("Open Telegram, find your bot, and send it the message /start (waiting up to 3 minutes)…")
    end = time.time() + 180
    offset = bot.st["offset"]
    while time.time() < end:
        for upd in tg.updates(offset, wait=10):
            offset = upd["update_id"] + 1
            msg = upd.get("message") or {}
            if (msg.get("text") or "").strip().lower().startswith("/start"):
                bot.st["chat_id"], bot.st["offset"] = msg["chat"]["id"], offset
                bot.save()
                bot.say("Linked. I will only ever answer this chat. Next: python3 swing.py telegram run")
                print("Linked to your chat. Now run: python3 swing.py telegram run")
                return 0
    print("Did not receive /start. Check the token and try again.")
    return 1


def cmd_test(args, cfg):
    bot = Bot(Tg(need_token()), cfg)
    if not bot.st["chat_id"]:
        print("Run `telegram setup` first.")
        return 1
    bot.say("Test message from your swing bot.")
    print("Sent.")
    return 0


def cmd_run(args, cfg):
    bot = Bot(Tg(need_token()), cfg)
    if not bot.st["chat_id"]:
        print("Not linked yet. Run `python3 swing.py telegram setup` first.")
        return 1
    print("Running. Leave this window open (and keep the computer awake). Ctrl+C to stop.")
    try:
        serve(bot)
    except KeyboardInterrupt:
        print("Stopped.")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for n in ("setup", "test", "run"):
        sub.add_parser(n)
    args = ap.parse_args(argv)
    return {"setup": cmd_setup, "test": cmd_test, "run": cmd_run}[args.cmd](args, tc.load_config())


if __name__ == "__main__":
    sys.exit(main())
