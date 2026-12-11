#!/usr/bin/env python3
"""News check and results/event calendar for Indian swing trades.

  python3 swing.py news headlines TCS [--name "Tata Consultancy Services"] [--days 7]
  python3 swing.py news scan                 # headlines for every shortlist pick and open position -> trader/news.json
  python3 swing.py news calendar add TCS 2026-11-05 [--event results]
  python3 swing.py news calendar import board_meetings.csv   # CSV downloaded from the NSE/BSE board-meetings page
  python3 swing.py news calendar list [--days 30]
  python3 swing.py news calendar prune       # drop past events

The calendar is trader/events.csv (symbol,date,event); the scanner, risk, exit and alerts tools read it for the results blackout.
Headlines come from Google News RSS (titles only, with a keyword screen for risk words). Not financial advice.
"""
import argparse
import csv
import datetime
import os
import re
import sys
import urllib.parse
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import trader_common as tc  # noqa: E402

DATE_FORMATS = ("%Y-%m-%d", "%d-%b-%Y", "%d-%m-%Y", "%d/%m/%Y", "%d %b %Y", "%d-%B-%Y", "%d %B %Y")


def parse_date(text):
    t = (text or "").strip()
    for fmt in DATE_FORMATS:
        try:
            return datetime.datetime.strptime(t, fmt).date()
        except ValueError:
            continue
    return None


# ---------- headlines ----------
def rss_url(query):
    return "https://news.google.com/rss/search?q=%s&hl=en-IN&gl=IN&ceid=IN:en" % urllib.parse.quote(query)


def parse_rss(xml_text):
    root = ET.fromstring(xml_text)
    items = []
    for it in root.iter("item"):
        pub = it.findtext("pubDate")
        try:
            d = parsedate_to_datetime(pub).date().isoformat() if pub else None
        except (TypeError, ValueError):
            d = None
        src = it.find("source")
        items.append({"title": (it.findtext("title") or "").strip(), "link": (it.findtext("link") or "").strip(),
                      "date": d, "source": (src.text if src is not None else "") or ""})
    return items


def classify(title, cfg):
    t = title.lower()
    n = cfg["news"]
    return ([w for w in n["risk_words"] if re.search(r"\b" + re.escape(w), t)],
            [w for w in n["good_words"] if re.search(r"\b" + re.escape(w), t)])


def fetch_headlines(symbol, name, days, cfg):
    query = "%s share price NSE when:%dd" % (name or symbol, days)
    items = parse_rss(tc.http_get(rss_url(query)).decode("utf-8", "replace"))
    cutoff = (tc.now_ist().date() - datetime.timedelta(days=days)).isoformat()
    out = []
    for it in items:
        if it["date"] and it["date"] < cutoff:
            continue
        risk, good = classify(it["title"], cfg)
        it.update({"risk_words": risk, "good_words": good})
        out.append(it)
    out.sort(key=lambda x: x["date"] or "", reverse=True)
    return out


def summarize(items):
    return {"headlines": len(items), "risk_flagged": sum(1 for i in items if i["risk_words"]),
            "positive": sum(1 for i in items if i["good_words"])}


def cmd_headlines(args, cfg):
    items = fetch_headlines(args.symbol.upper(), args.name, args.days or cfg["news"]["lookback_days"], cfg)
    print("%s: %s" % (args.symbol.upper(), summarize(items)))
    for it in items[:15]:
        flag = ("  [RISK: %s]" % ", ".join(it["risk_words"])) if it["risk_words"] else ("  [+: %s]" % ", ".join(it["good_words"]) if it["good_words"] else "")
        print("  %s  %s (%s)%s" % (it["date"], it["title"], it["source"], flag))
    print("Keyword flags are a screen, not a verdict: read the story before acting.")
    return 0


def watched_symbols():
    syms = {}
    for p in (tc.read_json("shortlist.json") or {}).get("picks", []):
        syms[p["symbol"]] = p.get("name", "")
    for p in (tc.read_json("portfolio.json") or {}).get("positions", []):
        syms.setdefault(p["symbol"], "")
    return syms


def cmd_scan(args, cfg):
    syms = watched_symbols()
    if not syms:
        sys.exit("No shortlist picks or open positions to check.")
    days = cfg["news"]["lookback_days"]
    results = {}
    for s, name in syms.items():
        try:
            items = fetch_headlines(s, name, days, cfg)
            results[s] = {"summary": summarize(items), "flagged": [i for i in items if i["risk_words"]], "headlines": items[:10]}
        except Exception as e:  # noqa: BLE001
            results[s] = {"error": str(e)}
    tc.write_json("news.json", {"generated": tc.now_ist().isoformat(timespec="seconds"), "results": results})
    for s, r in results.items():
        if "error" in r:
            print("%-12s could not fetch news: %s" % (s, r["error"]))
            continue
        print("%-12s %s" % (s, r["summary"]))
        for it in r["flagged"][:3]:
            print("    RISK %s: %s" % (it["date"], it["title"]))
    return 0


# ---------- calendar ----------
def load_events():
    p = tc.path("events.csv")
    return tc.read_csv_rows(p) if os.path.exists(p) else []


def save_events(rows):
    rows = sorted({(r["symbol"].upper(), r["date"], r.get("event") or "event") for r in rows}, key=lambda x: (x[1], x[0]))
    with open(tc.path("events.csv"), "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["symbol", "date", "event"])
        w.writerows(rows)
    return len(rows)


def add_event(symbol, date, event="results"):
    d = parse_date(date)
    if not d:
        raise ValueError("Unrecognised date %r (use YYYY-MM-DD)" % date)
    rows = load_events() + [{"symbol": symbol.upper(), "date": d.isoformat(), "event": event}]
    return save_events(rows)


COLS = {"symbol": ("symbol", "nsecode", "nsesymbol"), "date": ("boardmeetingdate", "meetingdate", "date", "bmdate"),
        "purpose": ("purpose", "details", "event", "agenda")}


def import_board_meetings(path):
    """Add events from a downloaded board-meetings CSV. Rows about results/financials become 'results'."""
    rows = tc.read_csv_rows(path)
    if not rows:
        return 0, 0
    keys = {re.sub(r"[^a-z0-9]", "", k.lower()): k for k in rows[0].keys() if k}
    pick = {f: next((keys[a] for a in al if a in keys), None) for f, al in COLS.items()}
    if not pick["symbol"] or not pick["date"]:
        raise ValueError("Could not find symbol and date columns. Found: %s" % ", ".join(rows[0].keys()))
    existing, added, skipped = load_events(), 0, 0
    new = []
    for r in rows:
        d = parse_date(r[pick["date"]])
        sym = (r[pick["symbol"]] or "").strip().upper()
        if not d or not sym:
            skipped += 1
            continue
        purpose = (r.get(pick["purpose"]) or "").lower() if pick["purpose"] else ""
        event = "results" if any(w in purpose for w in ("result", "financial", "accounts")) else (purpose[:40].strip() or "board meeting")
        new.append({"symbol": sym, "date": d.isoformat(), "event": event})
        added += 1
    save_events(existing + new)
    return added, skipped


def cmd_calendar(args, cfg):
    if args.action == "add":
        if not (args.symbol and args.date):
            sys.exit("Usage: calendar add SYMBOL YYYY-MM-DD [--event results]")
        n = add_event(args.symbol, args.date, args.event)
        print("Saved. %d events in %s" % (n, tc.path("events.csv")))
    elif args.action == "import":
        if not args.symbol:
            sys.exit("Usage: calendar import FILE.csv")
        added, skipped = import_board_meetings(args.symbol)
        print("Imported %d event(s), skipped %d row(s) without a usable symbol/date." % (added, skipped))
    elif args.action == "prune":
        today = tc.now_ist().date().isoformat()
        keep = [r for r in load_events() if r["date"] >= today]
        print("Kept %d upcoming event(s)." % save_events(keep))
    else:
        today = tc.now_ist().date()
        horizon = today + datetime.timedelta(days=args.days or 30)
        rows = [r for r in load_events() if r["date"] and today.isoformat() <= r["date"] <= horizon.isoformat()]
        for r in sorted(rows, key=lambda r: r["date"]):
            print("%s  %-12s %s" % (r["date"], r["symbol"], r.get("event", "")))
        print("%d upcoming event(s) in the next %d days." % (len(rows), args.days or 30))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    h = sub.add_parser("headlines")
    h.add_argument("symbol")
    h.add_argument("--name")
    h.add_argument("--days", type=int)
    sub.add_parser("scan")
    c = sub.add_parser("calendar")
    c.add_argument("action", choices=["add", "import", "list", "prune"])
    c.add_argument("symbol", nargs="?")
    c.add_argument("date", nargs="?")
    c.add_argument("--event", default="results")
    c.add_argument("--days", type=int)
    args = ap.parse_args(argv)
    return {"headlines": cmd_headlines, "scan": cmd_scan, "calendar": cmd_calendar}[args.cmd](args, tc.load_config())


if __name__ == "__main__":
    sys.exit(main())
