#!/usr/bin/env python3
"""Data-freshness check: is the newest price bar the bot sees the last completed NSE session?

  python3 swing.py freshness          # prints OK / STALE / VERY_STALE and writes trader/freshness.json

The last completed session is today once it is 18:00 IST or later (data vendors publish by then), otherwise the previous session.
Weekends and holidays on file (swing.py feeds holidays, or india holidays import FILE) are skipped. A stale feed looks exactly like a holiday you have not
imported, so the message tells you which to check. The summary page shows the result; VERY_STALE (3+ sessions behind) stops it from calling
anything actionable. Reads the benchmark date from regime.json and the newest stock bar from scan.json. Not financial advice.
"""
import datetime
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import trader_common as tc  # noqa: E402
import india  # noqa: E402

CLOSE_HOUR = 18


def expected_session(now=None, holidays=None, close_hour=CLOSE_HOUR):
    """Date of the last NSE session whose data should be available by `now` (IST)."""
    now = now or tc.now_ist()
    hol = india.load_holidays() if holidays is None else holidays
    d = now.date()
    if not (india.is_session(d, hol) and now.hour >= close_hour):
        d -= datetime.timedelta(days=1)
    while not india.is_session(d, hol):
        d -= datetime.timedelta(days=1)
    return d


def sessions_behind(as_of, expected, holidays=None):
    """How many sessions `as_of` lags `expected` (0 = current)."""
    hol = india.load_holidays() if holidays is None else holidays
    n, d = 0, as_of
    while d < expected:
        d += datetime.timedelta(days=1)
        if india.is_session(d, hol):
            n += 1
    return n


def data_as_of():
    """(date, source) of the newest data the bot holds: benchmark bar from regime.json, newest stock bar from scan.json."""
    found = []
    reg = tc.read_json("regime.json") or {}
    if reg.get("as_of"):
        found.append((reg["as_of"], "benchmark"))
    scan = tc.read_json("scan.json") or {}
    stock = [c["as_of"] for c in scan.get("candidates", []) if c.get("as_of")]
    if stock:
        found.append((max(stock), "stocks"))
    if not found:
        return None, None
    d, src = min(found)          # the OLDEST of the two newest: both must be current
    try:
        return datetime.date.fromisoformat(d), src
    except ValueError:
        return None, None


def check(now=None, holidays=None, as_of=None):
    """-> {status, as_of, expected, behind, text}. status: OK | STALE (1-2 sessions) | VERY_STALE (3+) | UNKNOWN."""
    exp = expected_session(now, holidays)
    src = None
    if as_of is None:
        as_of, src = data_as_of()
    if as_of is None:
        return {"status": "UNKNOWN", "as_of": None, "expected": exp.isoformat(), "behind": None,
                "text": "No data date found yet (run the scan first)."}
    behind = sessions_behind(as_of, exp, holidays)
    base = {"as_of": as_of.isoformat(), "expected": exp.isoformat(), "behind": behind, "source": src}
    if behind == 0:
        base.update(status="OK", text="Data is current (last session %s)." % as_of.isoformat())
    else:
        status = "VERY_STALE" if behind >= 3 else "STALE"
        base.update(status=status, text="Data is %d session(s) behind: newest bar %s, expected %s. If %s was a market holiday, import the holiday list "
                    "(swing.py feeds holidays); otherwise a data feed is failing (swing.py doctor)." % (behind, as_of.isoformat(), exp.isoformat(), exp.isoformat()))
    return base


def main(argv=None):
    res = check()
    tc.write_json("freshness.json", res)
    print("%s: %s" % (res["status"], res["text"]))
    return 0 if res["status"] in ("OK", "UNKNOWN") else 1


if __name__ == "__main__":
    sys.exit(main())
