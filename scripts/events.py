#!/usr/bin/env python3
"""Event-day warnings: Union Budget, RBI policy, F&O expiry, elections, and each stock's own ex-dividend / bonus / split / results dates.

  python3 swing.py events list [--days 45]                     # market-wide calendar (Budget, RBI, F&O expiry, elections)
  python3 swing.py events upcoming TCS [--sector IT]           # everything that can hit this stock soon
  python3 swing.py events add-market 2027-03-10 election_count "UP counting day" [--severity high]
  python3 swing.py events import-actions CORPORATE_ACTIONS.csv # NSE corporate-actions CSV (ex-dividend, bonus, split, ...)
  python3 swing.py events actions                              # stored corporate actions

Market-wide dates ship in data/market_events.csv (verified Oct 2026; status says confirmed / expected / pending) and can be extended in
trader/market_events.csv. Monthly F&O expiry is computed (NSE: last Tuesday of the month; the previous session if that is a holiday).
Results dates come from trader/events.csv (swing.py news calendar). Not financial advice.
"""
import argparse
import csv
import datetime
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import trader_common as tc  # noqa: E402
import india  # noqa: E402

SEED = os.path.join(HERE, "..", "data", "market_events.csv")
RATE_SENSITIVE = ("bank", "financ", "insurance", "realty", "real estate", "housing", "auto", "nbfc")
ADVICE = {
    "union_budget": "Index-wide gap risk. Avoid fresh entries in the 2 sessions before, consider a smaller size, and remember a stop can be gapped through.",
    "rbi_policy": "Rate decision day. Banks, NBFCs, housing finance, real estate and autos can move sharply; other sectors mildly.",
    "fo_expiry": "Monthly derivatives expiry. Expect swings and odd closes in F&O stocks; do not judge a breakout from an expiry-day candle.",
    "election_count": "Counting day can move the whole market. Reduce size or avoid new entries the day before.",
    "election_poll": "Polling day. Usually quieter than counting day, but watch for exit-poll reactions after the last phase.",
    "election": "Elections are coming but the dates are not announced yet. Add them when the Election Commission announces them.",
    "results": "Results day: gaps of 5-10% either way are common and can jump straight over a stop.",
    "ex_dividend": "On the ex-date the price drops by about the dividend. Stops and targets are not adjusted for you.",
    "bonus": "Mechanical price change on the ex-date. Afterwards run `swing.py broker split SYMBOL --factor F` or stops and targets will be wrong.",
    "split": "Mechanical price change on the ex-date. Afterwards run `swing.py broker split SYMBOL --factor F` or stops and targets will be wrong.",
    "rights": "Rights issue: read the exchange announcement; the price can adjust on the ex-date.",
    "buyback": "Buyback: read the announcement; it can support the price but the tender window and record date matter.",
    "demerger": "Demerger or merger: the price can adjust sharply on the ex-date. Read the exchange announcement.",
    "other": "Corporate action: read the exchange announcement.",
}
SEVERITY_ORDER = {"high": 0, "medium": 1, "low": 2}


def _d(text):
    return india.parse_date(text)


# ---------- market-wide events ----------
def last_tuesday(year, month):
    d = datetime.date(year + (month == 12), month % 12 + 1, 1) - datetime.timedelta(days=1)
    while d.weekday() != 1:
        d -= datetime.timedelta(days=1)
    return d


def fo_expiries(start, end, holidays=None):
    """NSE monthly F&O expiry dates in [start, end]: the last Tuesday of each month, moved back to the previous session on a holiday."""
    holidays = holidays or set()
    out, y, m = [], start.year, start.month
    while (y, m) <= (end.year, end.month):
        d = last_tuesday(y, m)
        while not india.is_session(d, holidays):
            d -= datetime.timedelta(days=1)
        if start <= d <= end:
            out.append(d)
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def load_market_events():
    """Shipped seed file plus the user's trader/market_events.csv (user rows win on the same date and type)."""
    rows = {}
    pending = []
    for p in (SEED, tc.path("market_events.csv")):
        if not os.path.exists(p):
            continue
        for r in tc.read_csv_rows(p):
            d = _d(r.get("date", ""))
            row = {"date": d.isoformat() if d else "", "type": (r.get("type") or "other").strip(), "name": (r.get("name") or "").strip(),
                   "severity": (r.get("severity") or "medium").strip().lower(), "status": (r.get("status") or "user").strip().lower(),
                   "source": (r.get("source") or "").strip(), "note": (r.get("note") or "").strip()}
            if not d:
                pending.append(row)
            else:
                rows[(row["date"], row["type"])] = row
    return sorted(rows.values(), key=lambda r: r["date"]), pending


def sessions_between(today, d, holidays=None):
    n, x = 0, today
    holidays = holidays or set()
    while x < d:
        x += datetime.timedelta(days=1)
        if india.is_session(x, holidays):
            n += 1
    return n


def _event(d, today, kind, etype, name, severity, status="", note="", holidays=None):
    return {"date": d.isoformat(), "days": (d - today).days, "sessions": sessions_between(today, d, holidays), "kind": kind, "type": etype, "name": name,
            "severity": severity, "status": status, "advice": ADVICE.get(etype, ADVICE["other"]), "note": note}


def market_calendar(today=None, horizon_days=45, holidays=None):
    """Market-wide events (Budget, RBI, F&O expiry, elections) in the next horizon_days, soonest first, plus undated pending events."""
    today = today or tc.now_ist().date()
    holidays = india.load_holidays() if holidays is None else holidays
    end = today + datetime.timedelta(days=horizon_days)
    out = []
    dated, pending = load_market_events()
    for r in dated:
        d = _d(r["date"])
        if today <= d <= end:
            out.append(_event(d, today, "market", r["type"], r["name"], r["severity"], r["status"], r["note"], holidays))
    for d in fo_expiries(today, end, holidays):
        out.append(_event(d, today, "market", "fo_expiry", "F&O monthly expiry (last Tuesday; previous session if a holiday)", "medium", "computed", "", holidays))
    out.sort(key=lambda e: (e["date"], SEVERITY_ORDER.get(e["severity"], 3)))
    return out, pending


# ---------- corporate actions ----------
ACTION_FIELDS = ["symbol", "type", "ex_date", "detail", "factor"]


def classify_action(purpose):
    p = (purpose or "").lower()
    if "bonus" in p:
        return "bonus"
    if "split" in p or "sub-division" in p or "sub division" in p or "face value" in p:
        return "split"
    if "dividend" in p:
        return "ex_dividend"
    if "rights" in p:
        return "rights"
    if "buy back" in p or "buyback" in p:
        return "buyback"
    if "demerger" in p or "merger" in p or "scheme of arrangement" in p or "amalgamation" in p:
        return "demerger"
    return "other"


def action_factor(purpose):
    """Share-count factor for a bonus or split when the text allows it (bonus 1:1 -> 2.0, split Rs 10 -> Rs 2 -> 5.0), else None."""
    p = purpose or ""
    m = re.search(r"bonus[^0-9]*(\d+)\s*:\s*(\d+)", p, re.I)
    if m:
        new, held = float(m.group(1)), float(m.group(2))
        return round(1 + new / held, 4) if held else None
    m = re.search(r"from\s*(?:rs\.?|re\.?|inr)?\s*([\d.]+).{0,40}?to\s*(?:rs\.?|re\.?|inr)?\s*([\d.]+)", p, re.I)
    if m and float(m.group(2)) > 0:
        return round(float(m.group(1)) / float(m.group(2)), 4)
    return None


def load_actions():
    p = tc.path("corporate_actions.csv")
    return tc.read_csv_rows(p) if os.path.exists(p) else []


def import_actions(path):
    """Add rows from an NSE corporate-actions CSV (columns like SYMBOL, PURPOSE, EX-DATE). Returns (added, skipped)."""
    rows = tc.read_csv_rows(path)
    if not rows:
        return 0, 0
    keys = {re.sub(r"[^a-z0-9]", "", k.lower()): k for k in rows[0] if k}
    col = {"symbol": next((keys[k] for k in ("symbol", "nsecode") if k in keys), None),
           "purpose": next((keys[k] for k in ("purpose", "subject", "details", "action") if k in keys), None),
           "ex": next((keys[k] for k in ("exdate", "exdt", "exdateofaction") if k in keys), None)}
    if not (col["symbol"] and col["purpose"] and col["ex"]):
        raise ValueError("Need SYMBOL, PURPOSE and EX-DATE columns. Found: %s" % ", ".join(rows[0].keys()))
    have = {(r["symbol"], r["type"], r["ex_date"]): r for r in load_actions()}
    added = skipped = 0
    for r in rows:
        d, sym = _d(r[col["ex"]]), (r[col["symbol"]] or "").strip().upper()
        if not d or not sym:
            skipped += 1
            continue
        etype = classify_action(r[col["purpose"]])
        f = action_factor(r[col["purpose"]]) if etype in ("bonus", "split") else None
        have[(sym, etype, d.isoformat())] = {"symbol": sym, "type": etype, "ex_date": d.isoformat(), "detail": (r[col["purpose"]] or "").strip()[:120],
                                             "factor": "" if f is None else f}
        added += 1
    with open(tc.path("corporate_actions.csv"), "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=ACTION_FIELDS)
        w.writeheader()
        w.writerows(sorted(have.values(), key=lambda r: (r["ex_date"], r["symbol"])))
    return added, skipped


# ---------- per-stock view ----------
def upcoming(symbol, sector="", today=None, horizon_days=45, holidays=None, market=None, actions=None, results=None):
    """Everything that can hit one stock in the next horizon_days: market events, its corporate actions, its results date."""
    today = today or tc.now_ist().date()
    holidays = india.load_holidays() if holidays is None else holidays
    market = market_calendar(today, horizon_days, holidays)[0] if market is None else market
    sym = symbol.upper()
    out = []
    sens = any(k in (sector or "").lower() for k in RATE_SENSITIVE)
    for e in market:
        e = dict(e)
        if e["type"] == "rbi_policy":
            e["severity"] = "high" if sens else "medium"
        out.append(e)
    end = today + datetime.timedelta(days=horizon_days)
    for a in (load_actions() if actions is None else actions):
        d = _d(a.get("ex_date", ""))
        if a.get("symbol", "").upper() == sym and d and today <= d <= end:
            sev = "high" if a["type"] in ("bonus", "split", "demerger") else ("medium" if a["type"] in ("rights", "buyback") else "low")
            e = _event(d, today, "stock", a["type"], "%s ex-date: %s" % (a["type"].replace("_", " "), a.get("detail", "")[:70]), sev, "from NSE import", "", holidays)
            if a.get("factor"):
                e["factor"] = float(a["factor"])
            out.append(e)
    res = india.known_result_dates(today) if results is None else results
    if sym in res:
        d = _d(res[sym])
        if d and today <= d <= end:
            out.append(_event(d, today, "stock", "results", "Results", "high", "from your calendar", "", holidays))
    out.sort(key=lambda e: (e["date"], SEVERITY_ORDER.get(e["severity"], 3)))
    return out


def near_high(events, sessions=3):
    """High-severity events within the next few sessions (these deserve a loud warning)."""
    return [e for e in events if e["severity"] == "high" and e["sessions"] <= sessions]


def line(e):
    when = "today" if e["days"] == 0 else ("tomorrow" if e["days"] == 1 else "in %d days" % e["days"])
    return "%s: %s on %s (%s)" % (e["severity"].upper(), e["name"], e["date"], when)


# ---------- CLI ----------
def cmd_list(args, cfg):
    cal, pending = market_calendar(horizon_days=args.days)
    print("Market-wide events, next %d days:" % args.days)
    for e in cal:
        print("  %s  %-6s %-12s %s%s" % (e["date"], e["severity"], e["type"], e["name"], "  [%s]" % e["status"] if e["status"] else ""))
    if not cal:
        print("  none in this window")
    for p in pending:
        print("  PENDING (no date yet): %s\n      %s" % (p["name"], p["note"]))
    if not india.load_holidays():
        print("(No holiday list loaded: expiry dates assume no holidays. See: swing.py india holidays import FILE)")
    return 0


def cmd_upcoming(args, cfg):
    ev = upcoming(args.symbol, args.sector or "", horizon_days=args.days)
    for e in ev:
        print("  %s (%s sessions)  %-6s %s\n      %s" % (e["date"], e["sessions"], e["severity"], e["name"], e["advice"]))
    print("%d event(s) for %s in the next %d days." % (len(ev), args.symbol.upper(), args.days))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    ls = sub.add_parser("list")
    ls.add_argument("--days", type=int, default=45)
    up = sub.add_parser("upcoming")
    up.add_argument("symbol")
    up.add_argument("--sector")
    up.add_argument("--days", type=int, default=45)
    am = sub.add_parser("add-market")
    am.add_argument("date")
    am.add_argument("type")
    am.add_argument("name")
    am.add_argument("--severity", default="high", choices=["high", "medium", "low"])
    ia = sub.add_parser("import-actions")
    ia.add_argument("file")
    sub.add_parser("actions")
    args = ap.parse_args(argv)
    cfg = tc.load_config()
    if args.cmd == "list":
        return cmd_list(args, cfg)
    if args.cmd == "upcoming":
        return cmd_upcoming(args, cfg)
    if args.cmd == "add-market":
        d = _d(args.date)
        if not d:
            sys.exit("Unrecognised date %r (use YYYY-MM-DD)." % args.date)
        p = tc.path("market_events.csv")
        new = not os.path.exists(p)
        with open(p, "a", encoding="utf-8", newline="") as f:
            w = csv.writer(f)
            if new:
                w.writerow(["date", "type", "name", "severity", "status", "source", "note"])
            w.writerow([d.isoformat(), args.type, args.name, args.severity, "user", "added by you", ""])
        print("Added %s %s on %s." % (args.type, args.name, d))
        return 0
    if args.cmd == "import-actions":
        added, skipped = import_actions(args.file)
        print("Imported %d corporate action(s), skipped %d." % (added, skipped))
        return 0
    for a in load_actions():
        print("%s  %-12s %-12s %s %s" % (a["ex_date"], a["symbol"], a["type"], a["detail"], ("(x%s)" % a["factor"]) if a.get("factor") else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
