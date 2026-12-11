#!/usr/bin/env python3
"""NSE website data feeds that the MCP servers do not cover: results dates (board meetings), bulk/block deals, trading holidays.

  python3 swing.py feeds probe                 # call each endpoint once, save the RAW reply in trader/feeds_probe/, say what parsed
  python3 swing.py feeds meetings [--days 45]  # board meetings -> results dates in trader/events.csv (the results blackout reads it)
  python3 swing.py feeds deals                 # bulk + block deals -> trader/deals.csv (fallback when the CSV files are gone)
  python3 swing.py feeds holidays              # NSE trading holidays -> trader/holidays.csv (merged with what you already have)

These are the JSON endpoints the nseindia.com website itself uses. They need a browser-like session (cookies from the home page first) and NSE can
change or block them at any time, and they are not an official API: if one fails the bot says so and keeps working with what it has. Endpoint
paths and field names below were NOT verifiable when this was written (the sandbox cannot reach NSE): run `feeds probe` once on your machine and send
trader/feeds_probe/*.json if a parser reports it could not understand a reply. Not financial advice.
"""
import argparse
import csv
import datetime
import gzip
import http.cookiejar
import json
import os
import sys
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import trader_common as tc  # noqa: E402
import india  # noqa: E402

HOME = "https://www.nseindia.com/"
BROWSER_UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36")
MEETINGS = HOME + "api/corporate-board-meetings?index=equities&from_date=%s&to_date=%s"
LARGE_DEALS = HOME + "api/snapshot-capital-market-largedeal"
HOLIDAYS = HOME + "api/holiday-master?type=trading"


class FeedError(RuntimeError):
    pass


class NseSession:
    """urllib session that first visits the home page so NSE hands out the cookies its API requires."""

    def __init__(self, timeout=20):
        self.timeout = timeout
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))
        self.primed = False

    def _get(self, url, referer=HOME):
        req = urllib.request.Request(url, headers={"User-Agent": BROWSER_UA, "Accept": "application/json, text/plain, */*",
                                                   "Accept-Language": "en-US,en;q=0.9", "Accept-Encoding": "gzip", "Referer": referer})
        with self.opener.open(req, timeout=self.timeout) as r:
            raw = r.read()
            if (r.headers.get("Content-Encoding") or "").lower() == "gzip":
                raw = gzip.decompress(raw)
            return raw.decode("utf-8", "replace")

    def get_json(self, url):
        last = None
        for attempt in range(2):
            try:
                if not self.primed:
                    self._get(HOME)
                    self.primed = True
                return json.loads(self._get(url))
            except Exception as e:  # noqa: BLE001
                last = e
                self.primed = False     # cookies may have expired: prime again on the retry
        raise FeedError("%s: %s" % (url, last))


def _records(obj):
    best = []

    def walk(o):
        nonlocal best
        if isinstance(o, list):
            if o and all(isinstance(x, dict) for x in o) and len(o) > len(best):
                best = o
            for x in o:
                walk(x)
        elif isinstance(o, dict):
            for v in o.values():
                walk(v)

    walk(obj)
    return best


def _field(row, *names):
    low = {str(k).lower().replace("_", "").replace(" ", ""): v for k, v in row.items()}
    for n in names:
        if n in low and low[n] not in (None, ""):
            return low[n]
    return None


def parse_meetings(reply):
    """Board-meeting reply -> [(SYMBOL, 'YYYY-MM-DD')] for meetings about financial results. Raises FeedError if no records."""
    rows = _records(reply)
    if not rows:
        raise FeedError("no list of records in the reply")
    out = []
    for r in rows:
        sym = _field(r, "bmsymbol", "symbol", "nsesymbol")
        raw = _field(r, "bmdate", "date", "meetingdate", "boardmeetingdate")
        text = " ".join(str(_field(r, k) or "") for k in ("bmpurpose", "purpose", "bmdesc", "desc", "description", "agenda")).lower()
        d = india.parse_date(str(raw)) if raw else None
        if not (sym and d):
            continue
        if "result" in text or "financial" in text or "audited" in text:
            out.append((str(sym).strip().upper(), d.isoformat()))
    return sorted(set(out), key=lambda x: (x[1], x[0]))


def parse_holidays(reply):
    """Holiday-master reply -> sorted ISO dates (trading holidays of the equity segment)."""
    if isinstance(reply, dict):
        for k in ("CM", "cm", "equities", "Equity", "data"):
            if k in reply and isinstance(reply[k], list):
                reply = reply[k]
                break
    rows = _records(reply)
    out = set()
    for r in rows:
        raw = _field(r, "tradingdate", "date", "holidaydate")
        d = india.parse_date(str(raw)) if raw else None
        if d:
            out.add(d.isoformat())
    if not out:
        raise FeedError("no holiday dates found in the reply")
    return sorted(out)


def parse_large_deals(reply):
    """Large-deal snapshot -> {'bulk': [rows], 'block': [rows]} (raw rows, parsed later by insider.parse_deals)."""
    out = {"bulk": [], "block": []}
    if isinstance(reply, dict):
        for k, v in reply.items():
            kl = str(k).lower()
            if isinstance(v, list) and v and all(isinstance(x, dict) for x in v):
                if "bulk" in kl:
                    out["bulk"] = v
                elif "block" in kl:
                    out["block"] = v
    if not out["bulk"] and not out["block"]:
        raise FeedError("no bulk/block lists in the reply: %s" % str(reply)[:140])
    return out


# ---------- commands ----------
def fmt(d):
    return d.strftime("%d-%m-%Y")


def cmd_meetings(args, cfg, sess):
    import news
    today = tc.now_ist().date()
    reply = sess.get_json(MEETINGS % (fmt(today - datetime.timedelta(days=1)), fmt(today + datetime.timedelta(days=args.days))))
    found = parse_meetings(reply)
    have = {(r["symbol"].upper(), r["date"]) for r in news.load_events()}
    new = [(s, d) for s, d in found if (s, d) not in have]
    if new:
        news.save_events(news.load_events() + [{"symbol": s, "date": d, "event": "results"} for s, d in new])
    print("Board meetings about results in the next %d days: %d found, %d new added to trader/events.csv" % (args.days, len(found), len(new)))
    return 0


def cmd_deals(args, cfg, sess):
    import insider
    got = parse_large_deals(sess.get_json(LARGE_DEALS))
    total = 0
    for kind, rows in got.items():
        if not rows:
            continue
        deals, skipped = insider.parse_deals(rows, kind)
        insider.add_deals(deals)
        total += len(deals)
        print("%s deals: %d parsed, %d skipped" % (kind, len(deals), skipped))
    print("deals.csv now holds %d rows" % len(insider.load_deals()))
    return 0 if total else 1


def cmd_holidays(args, cfg, sess):
    dates = parse_holidays(sess.get_json(HOLIDAYS))
    have = {d.isoformat() for d in india.load_file_holidays()}
    allv = sorted(have | set(dates))
    with open(tc.path("holidays.csv"), "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["date"])
        for d in allv:
            w.writerow([d])
    print("Holidays: %d from NSE, %d on file in total (trader/holidays.csv)" % (len(dates), len(allv)))
    return 0


def cmd_probe(args, cfg, sess):
    outdir = tc.path("feeds_probe")
    os.makedirs(outdir, exist_ok=True)
    today = tc.now_ist().date()
    jobs = [("meetings", MEETINGS % (fmt(today), fmt(today + datetime.timedelta(days=30))), parse_meetings),
            ("large_deals", LARGE_DEALS, parse_large_deals), ("holidays", HOLIDAYS, parse_holidays)]
    bad = 0
    for name, url, parser in jobs:
        try:
            reply = sess.get_json(url)
            with open(os.path.join(outdir, name + ".json"), "w", encoding="utf-8") as f:
                json.dump(reply, f, indent=1, ensure_ascii=False)
            res = parser(reply)
            print("OK         %-12s parsed %s" % (name, len(res) if hasattr(res, "__len__") else "ok"))
        except FeedError as e:
            bad += 1
            print("FAIL       %-12s %s" % (name, str(e)[:160]))
    print("\nRaw replies saved in %s" % os.path.abspath(outdir))
    return 1 if bad else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("probe")
    sub.add_parser("deals")
    sub.add_parser("holidays")
    sub.add_parser("meetings").add_argument("--days", type=int, default=45)
    args = ap.parse_args(argv)
    cfg = tc.load_config()
    try:
        return {"probe": cmd_probe, "meetings": cmd_meetings, "deals": cmd_deals, "holidays": cmd_holidays}[args.cmd](args, cfg, NseSession())
    except FeedError as e:
        print("FAILED:", e)
        return 1


if __name__ == "__main__":
    sys.exit(main())
