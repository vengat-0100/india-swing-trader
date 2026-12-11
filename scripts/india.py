#!/usr/bin/env python3
"""India-specific market helpers used by the other tools, plus a small CLI.

  python3 swing.py india season                       # are we inside a results season? (results dates matter most then)
  python3 swing.py india holidays import FILE.csv     # NSE trading-holiday list (a column named date) -> trader/holidays.csv
  python3 swing.py india holidays check               # the next 10 trading sessions given your holiday list
  python3 swing.py india surveillance import FILE.csv --list ASM    # ASM / GSM list downloaded from NSE
  python3 swing.py india surveillance list
  python3 swing.py india circuit TCS                  # recent circuit-lock days for a stock
  python3 swing.py india delivery fetch               # latest delivery-% file from NSE (best effort); builds history in trader/delivery.csv
  python3 swing.py india delivery import FILE.csv
  python3 swing.py india delivery show TCS

Not financial advice.
"""
import argparse
import csv
import datetime
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import trader_common as tc  # noqa: E402

DATE_FORMATS = ("%Y-%m-%d", "%d-%b-%Y", "%d-%m-%Y", "%d/%m/%Y", "%d %b %Y", "%d-%B-%Y", "%d %B %Y")


def parse_date(text):
    t = (text or "").strip()
    for f in DATE_FORMATS:
        try:
            return datetime.datetime.strptime(t, f).date()
        except ValueError:
            continue
    return None


def _key(k):
    return re.sub(r"[^a-z0-9]", "", (k or "").lower())


# ---------- Indian number formatting ----------
def inr(x, decimals=0):
    """Indian digit grouping: 1234567 -> '12,34,567'."""
    neg = x < 0
    s = "%.*f" % (decimals, abs(x))
    whole, _, frac = s.partition(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        whole = ",".join(parts + [tail])
    out = whole + ("." + frac if frac else "")
    return "-" + out if neg else out


def crore(x):
    """Rupees as lakh/crore text: 12,500,000 -> '1.25 Cr'."""
    a = abs(x)
    if a >= 1e7:
        return "%.2f Cr" % (x / 1e7)
    if a >= 1e5:
        return "%.2f L" % (x / 1e5)
    return inr(x)


# ---------- trading holidays ----------
def baseline_holidays(today=None):
    """Fixed-date national holidays the NSE always observes on weekdays (26 Jan, 15 Aug, 2 Oct, 25 Dec), for last year to two years ahead.
    Everything else (Holi, Diwali, Eid and so on moves every year) must come from the NSE list: swing.py india holidays import FILE."""
    y = (today or tc.now_ist().date()).year
    return {datetime.date(yy, m, d) for yy in range(y - 1, y + 3) for m, d in ((1, 26), (8, 15), (10, 2), (12, 25))}


def load_file_holidays():
    p = tc.path("holidays.csv")
    out = set()
    if os.path.exists(p):
        for r in tc.read_csv_rows(p):
            col = next((k for k in r if _key(k) in ("date", "tradingdate", "holidaydate")), None) or next(iter(r), None)
            d = parse_date(r.get(col, "")) if col else None
            if d:
                out.add(d)
    return out


def load_holidays():
    """Holidays on file plus the fixed national baseline."""
    return load_file_holidays() | baseline_holidays()


def is_session(d, holidays=None):
    return d.weekday() < 5 and d not in (holidays or set())


def add_sessions(d, n, holidays=None):
    """The date n trading sessions after d (weekends and listed holidays skipped)."""
    holidays = holidays or set()
    while n > 0:
        d += datetime.timedelta(days=1)
        if is_session(d, holidays):
            n -= 1
    return d


def import_holidays(path):
    new = set()
    for r in tc.read_csv_rows(path):
        col = next((k for k in r if _key(k) in ("date", "tradingdate", "holidaydate")), None) or next(iter(r), None)
        d = parse_date(r.get(col, "")) if col else None
        if d:
            new.add(d)
    allh = sorted(load_file_holidays() | new)
    with open(tc.path("holidays.csv"), "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["date"])
        for d in allh:
            w.writerow([d.isoformat()])
    return len(new), len(allh)


# ---------- surveillance lists (ASM / GSM) ----------
def load_surveillance():
    """{SYMBOL: {'ASM', 'GSM', ...}} from trader/surveillance.csv (symbol,list,note)."""
    p = tc.path("surveillance.csv")
    out = {}
    if os.path.exists(p):
        for r in tc.read_csv_rows(p):
            out.setdefault((r.get("symbol") or "").strip().upper(), set()).add((r.get("list") or "").strip().upper())
    out.pop("", None)
    return out


def import_surveillance(path, list_name):
    """Replace the entries of one list (ASM, GSM...) with the symbols in a downloaded CSV."""
    rows = tc.read_csv_rows(path)
    if not rows:
        return 0
    col = next((k for k in rows[0] if _key(k) in ("symbol", "nsecode", "nsesymbol", "securitysymbol", "scripsymbol")), None)
    if not col:
        raise ValueError("No symbol column found. Columns: %s" % ", ".join(rows[0].keys()))
    syms = sorted({(r[col] or "").strip().upper() for r in rows if (r[col] or "").strip()})
    keep = []
    p = tc.path("surveillance.csv")
    if os.path.exists(p):
        keep = [r for r in tc.read_csv_rows(p) if (r.get("list") or "").upper() != list_name.upper()]
    with open(p, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["symbol", "list", "note"])
        for r in keep:
            w.writerow([r["symbol"], r["list"], r.get("note", "")])
        for s in syms:
            w.writerow([s, list_name.upper(), ""])
    return len(syms)


def surveillance_block(symbol, surv, cfg):
    hit = sorted(surv.get(symbol.upper(), set()) & {x.upper() for x in cfg["india"]["block_lists"]})
    return "On the NSE %s surveillance list" % "/".join(hit) if hit else None


# ---------- circuit-lock detection ----------
def circuit_days(bars, lookback=60):
    """Days in the last `lookback` sessions that look like a circuit hit: a close within 0.15 points of a 5/10/20% move
    sitting at the day's extreme, or a no-range day after a move of 2%+. NSE price bands are not available from price data,
    so this is an inference: it tells you the stock has recently been locking, which means a stop may not be executable."""
    n = 0
    for i in range(max(1, len(bars) - lookback), len(bars)):
        b, p = bars[i], bars[i - 1]
        if p["c"] <= 0:
            continue
        ret = (b["c"] / p["c"] - 1) * 100
        near_band = any(abs(abs(ret) - band) <= 0.15 for band in (5, 10, 20))
        at_extreme = (ret > 0 and b["c"] >= b["h"] * 0.9985) or (ret < 0 and b["c"] <= b["l"] * 1.0015)
        locked = b["h"] == b["l"] and abs(ret) >= 2
        if (near_band and at_extreme) or locked:
            n += 1
    return n


# ---------- results seasons ----------
SEASONS = (((1, 10), (2, 14), "Q3 results season"), ((4, 10), (5, 30), "Q4 / annual results season"),
           ((7, 10), (8, 14), "Q1 results season"), ((10, 10), (11, 14), "Q2 results season"))


def results_season(d=None):
    """Listed companies must report quarterly results within 45 days of quarter end (60 for the March quarter), so these windows
    are when most stocks announce. Returns the season's name or None."""
    d = d or tc.now_ist().date()
    for (m1, d1), (m2, d2), name in SEASONS:
        if (m1, d1) <= (d.month, d.day) <= (m2, d2):
            return name
    return None


def known_result_dates(today=None):
    """{SYMBOL: 'YYYY-MM-DD'} of upcoming dated events in trader/events.csv."""
    today = today or tc.now_ist().date()
    p = tc.path("events.csv")
    out = {}
    if os.path.exists(p):
        for r in tc.read_csv_rows(p):
            d = parse_date(r.get("date", ""))
            if d and d >= today:
                out.setdefault((r.get("symbol") or "").strip().upper(), d.isoformat())
    return out


# ---------- delivery percentage ----------
DELIV_URLS = ("https://nsearchives.nseindia.com/products/content/sec_bhavdata_full_%s.csv",
              "https://archives.nseindia.com/products/content/sec_bhavdata_full_%s.csv")
DELIV_FIELDS = ["date", "symbol", "deliv_pct", "traded_qty"]


def parse_bhavcopy(text):
    """Rows of NSE's full bhavcopy (EQ series): date, symbol, delivery %, traded quantity."""
    reader = csv.DictReader(text.splitlines())
    out = []
    for r in reader:
        k = {_key(a): (b or "").strip() for a, b in r.items() if a}
        if k.get("series", "EQ") != "EQ":
            continue
        d = parse_date(k.get("date1", "") or k.get("date", ""))
        try:
            pct = float(k.get("delivper", ""))
            qty = float(k.get("ttltrdqnty", "0").replace(",", "") or 0)
        except ValueError:
            continue
        if d and k.get("symbol"):
            out.append({"date": d.isoformat(), "symbol": k["symbol"].upper(), "deliv_pct": pct, "traded_qty": int(qty)})
    return out


def load_delivery():
    p = tc.path("delivery.csv")
    return tc.read_csv_rows(p) if os.path.exists(p) else []


def add_delivery(new):
    rows = {(r["date"], r["symbol"]): r for r in load_delivery()}
    for r in new:
        rows[(r["date"], r["symbol"])] = {k: str(v) for k, v in r.items()}
    out = sorted(rows.values(), key=lambda r: (r["date"], r["symbol"]))
    with open(tc.path("delivery.csv"), "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=DELIV_FIELDS)
        w.writeheader()
        w.writerows(out)
    return len(out)


def delivery_summary(symbol, rows=None, days=20):
    """Latest delivery %, its average over the previous sessions, and whether it is elevated. None if no data."""
    rows = load_delivery() if rows is None else rows
    mine = sorted((r for r in rows if r["symbol"].upper() == symbol.upper()), key=lambda r: r["date"])
    if not mine:
        return None
    latest = float(mine[-1]["deliv_pct"])
    prev = [float(r["deliv_pct"]) for r in mine[-(days + 1):-1]]
    avg = sum(prev) / len(prev) if prev else None
    return {"date": mine[-1]["date"], "latest_pct": round(latest, 1), "avg_pct": round(avg, 1) if avg is not None else None,
            "sessions": len(prev) + 1, "elevated": bool(avg is not None and latest >= max(45.0, 1.2 * avg))}


def cmd_delivery_fetch(args, cfg):
    day = tc.now_ist().date()
    got = 0
    for back in range(0, args.days + 5):
        d = day - datetime.timedelta(days=back)
        if not is_session(d, load_holidays()):
            continue
        stamp = d.strftime("%d%m%Y")
        for tpl in DELIV_URLS:
            try:
                text = tc.http_get(tpl % stamp, headers={"Referer": "https://www.nseindia.com/"}, retries=1).decode("utf-8-sig", "replace")
                rows = parse_bhavcopy(text)
                if rows:
                    n = add_delivery(rows)
                    print("%s: %d rows added (delivery.csv holds %d)" % (d, len(rows), n))
                    got += 1
                    break
            except Exception:  # noqa: BLE001
                continue
        if got >= args.days:
            break
    if not got:
        print("Could not fetch delivery data. Download the bhavcopy file from NSE and run: swing.py india delivery import FILE")
        return 1
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("season")
    h = sub.add_parser("holidays")
    h.add_argument("action", choices=["import", "check"])
    h.add_argument("file", nargs="?")
    s = sub.add_parser("surveillance")
    s.add_argument("action", choices=["import", "list"])
    s.add_argument("file", nargs="?")
    s.add_argument("--list", dest="list_name", default="ASM")
    c = sub.add_parser("circuit")
    c.add_argument("symbol")
    d = sub.add_parser("delivery")
    d.add_argument("action", choices=["fetch", "import", "show"])
    d.add_argument("arg", nargs="?")
    d.add_argument("--days", type=int, default=1)
    args = ap.parse_args(argv)
    cfg = tc.load_config()
    if args.cmd == "season":
        name = results_season()
        print(("Inside the %s: most stocks announce results now; know each pick's date before buying." % name) if name else "Not inside a results season.")
    elif args.cmd == "holidays":
        if args.action == "import":
            if not args.file:
                sys.exit("Usage: india holidays import FILE.csv")
            new, total = import_holidays(args.file)
            print("Added %d holiday date(s); %d on file." % (new, total))
        else:
            hol = load_holidays()
            on_file = len(load_file_holidays())
            d, out = tc.now_ist().date(), []
            while len(out) < 10:
                d = add_sessions(d, 1, hol)
                out.append(d.isoformat())
            print("%d holiday(s) on file plus the fixed national ones. Next 10 sessions: %s" % (on_file, ", ".join(out)))
            if not on_file:
                print("Only the fixed holidays (26 Jan, 15 Aug, 2 Oct, 25 Dec) are known: import the NSE trading-holiday list for Holi, Diwali, Eid and the rest.")
    elif args.cmd == "surveillance":
        if args.action == "import":
            if not args.file:
                sys.exit("Usage: india surveillance import FILE.csv --list ASM")
            print("Loaded %d symbol(s) into the %s list." % (import_surveillance(args.file, args.list_name), args.list_name.upper()))
        else:
            surv = load_surveillance()
            for sym, lists in sorted(surv.items()):
                print("%-12s %s" % (sym, ", ".join(sorted(lists))))
            print("%d symbol(s) on surveillance lists." % len(surv))
    elif args.cmd == "circuit":
        n = circuit_days(tc.yahoo_daily(args.symbol.upper(), cache_hours=cfg["cache_hours"]))
        print("%s: %d circuit-like day(s) in the last 60 sessions%s" % (args.symbol.upper(), n, " (exits may be blocked: avoid)" if n >= cfg["india"]["circuit_days_block"] else ""))
    elif args.cmd == "delivery":
        if args.action == "fetch":
            return cmd_delivery_fetch(args, cfg)
        if args.action == "import":
            if not args.arg:
                sys.exit("Usage: india delivery import FILE.csv")
            with open(args.arg, encoding="utf-8-sig") as f:
                rows = parse_bhavcopy(f.read())
            print("Imported %d rows; delivery.csv holds %d." % (len(rows), add_delivery(rows)))
        else:
            s = delivery_summary(args.arg or "")
            print(s if s else "No delivery data for that symbol (run `india delivery fetch` daily to build history).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
