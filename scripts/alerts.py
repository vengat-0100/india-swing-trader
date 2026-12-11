#!/usr/bin/env python3
"""End-of-day alerts for open positions and shortlist setups.

  python3 swing.py alerts check                       # print and store today's alerts (each alert is raised once)
  python3 swing.py alerts check --notify-cmd "python3 mynotify.py"   # also pipe the text to your own command's stdin
  python3 swing.py alerts check --all                 # ignore the already-sent memory and show everything again

Run it once after the close (cron / Task Scheduler). It uses daily bars, so it tells you what to do for the NEXT session;
it is not an intraday price watcher. It never places orders. Not financial advice.

Alerts: sell/exit signals, stop raised, close to stop, target reached, time exit approaching, results coming,
setup trigger hit or invalidated, market regime change.
"""
import argparse
import datetime
import importlib.util
import os
import shlex
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import trader_common as tc  # noqa: E402
import events as ev  # noqa: E402


def load_exit():
    import exits
    return exits


def upcoming_events(days, today):
    """{SYMBOL: 'results on 2026-11-04'} for events within `days` days."""
    p = tc.path("events.csv")
    out = {}
    if os.path.exists(p):
        for r in tc.read_csv_rows(p):
            try:
                d = datetime.date.fromisoformat(r["date"].strip())
            except (KeyError, ValueError):
                continue
            if 0 <= (d - today).days <= days:
                out[r["symbol"].strip().upper()] = "%s on %s" % (r.get("event") or "event", r["date"].strip())
    return out


def evaluate(positions, picks, bars_by_sym, regime, events_pos, events_pick, state, cfg, ex, monitor_rows=None, stock_events=None):
    """Build the list of alerts: [{key, level, symbol, message}]. Pure: all data comes in as arguments."""
    ac = cfg["alerts"]
    out = []

    def add(key, level, symbol, message):
        out.append({"key": key, "level": level, "symbol": symbol, "message": message})

    held = set()
    for pos in positions:
        sym = pos["symbol"].upper()
        held.add(sym)
        bars = bars_by_sym.get(sym)
        if not bars:
            add("nodata:%s:%s" % (sym, tc.now_ist().date()), "WARN", sym, "No price data for %s: check it manually." % sym)
            continue
        r = ex.review_position(pos, bars, cfg, events_pos.get(sym))
        ref = pos.get("entry_date", "")
        close = bars[-1]["c"]
        if r["action"] == "EXIT":
            add("exit:%s:%s" % (sym, ref), "SELL", sym, "EXIT %s: %s" % (sym, r["note"]))
            continue
        if r["action"] == "CHECK":
            add("check:%s:%s" % (sym, ref), "WARN", sym, "%s: %s" % (sym, r["note"]))
            continue
        if r["action"] == "SELL_PARTIAL":
            add("partial:%s:%s:%d" % (sym, ref, r["sell_shares"]), "SELL", sym, "SELL PART of %s: %s" % (sym, r["note"]))
        if r["action"] == "PREPARE_EXIT":
            add("prep:%s:%s" % (sym, ref), "WARN", sym, "%s: time exit due within 2 sessions (%d held)." % (sym, r["sessions_held"]))
        if events_pos.get(sym):
            add("event:%s:%s" % (sym, events_pos[sym]), "WARN", sym, "%s has %s: a gap can jump the stop. Decide whether to reduce or exit first." % (sym, events_pos[sym]))
        trail = r["trailing_stop"]
        current_stop = pos.get("stop_now", pos["stop"])
        if trail > current_stop + 0.05:
            level = tc.to_tick(trail, "down", cfg.get("tick_size", 0.05))
            add("stop:%s:%s" % (sym, level), "INFO", sym, "Raise the stop on %s to Rs %.2f (was %.2f). Close %.2f." % (sym, level, current_stop, close))
        if (close / trail - 1) * 100 <= ac["stop_proximity_pct"]:
            add("near:%s:%s" % (sym, bars[-1]["d"]), "WARN", sym, "%s closed within %.1f%% of its stop (%.2f)." % (sym, (close / trail - 1) * 100, trail))
        targets = pos.get("targets")
        if not targets:
            plan = tc.trade_plan(pos["entry"], pos["stop"], "triggered", cfg)
            targets = [t["price"] for t in plan["targets"]] if plan else []
        for i, price in enumerate(targets, 1):
            if close >= price:
                add("target:%s:%s:T%d" % (sym, ref, i), "INFO", sym,
                    "%s reached Target %d (Rs %.2f; close %.2f). The tested rule keeps trailing the stop; booking profit here is your call." % (sym, i, price, close))

    near = cfg["events"]["near_sessions"]
    for sym, evs in (stock_events or {}).items():
        for e in ev.near_high(evs, near):
            if e["type"] == "results":
                continue
            fac = (" Then run `swing.py broker split %s --factor %s`." % (sym, e.get("factor", "F"))) if e["type"] in ("bonus", "split") and sym in held else ""
            add("evt:%s:%s:%s" % (sym, e["type"], e["date"]), "WARN", sym, "%s: %s. %s%s" % (sym, ev.line(e), e["advice"], fac))
    for mr in monitor_rows or []:
        if mr.get("action") == "REDUCE_REVIEW":
            add("reduce:%s:%s" % (mr["symbol"], len(mr.get("flags", []))), "WARN", mr["symbol"], "%s: %s" % (mr["symbol"], mr["todo"]))
    for pk in picks:
        sym = pk["symbol"].upper()
        pl, pat = pk.get("plan"), pk.get("pattern") or {}
        bars = bars_by_sym.get(sym)
        if sym in held or not pl or not bars:
            continue
        close = bars[-1]["c"]
        if events_pick.get(sym):
            add("pick-event:%s:%s" % (sym, events_pick[sym]), "WARN", sym, "%s has %s: avoid a fresh entry before it." % (sym, events_pick[sym]))
        if close <= pl["stop"]:
            add("invalid:%s:%s" % (sym, bars[-1]["d"]), "WARN", sym, "%s closed at or below its stop (%.2f): the setup is invalid, drop it." % (sym, pl["stop"]))
        elif pat.get("state") == "setup" and close > pl["entry"]:
            if close <= pl["entry"] * (1 + ac["extended_pct"] / 100.0):
                add("trigger:%s:%s" % (sym, bars[-1]["d"]), "INFO", sym,
                    "%s closed above its trigger %.2f (close %.2f): entry condition met if volume was strong; plan stop %.2f." % (sym, pl["entry"], close, pl["stop"]))
            else:
                add("ran:%s:%s" % (sym, bars[-1]["d"]), "INFO", sym, "%s is already more than %.0f%% above its trigger: too late to chase." % (sym, ac["extended_pct"]))

    status = (regime or {}).get("status")
    if status and status != state.get("regime"):
        if state.get("regime"):
            add("regime:%s:%s" % (status, (regime or {}).get("as_of", "")), "WARN" if status == "risk-off" else "INFO", "MARKET",
                "Market regime changed from %s to %s%s." % (state["regime"], status, ": no new longs" if status == "risk-off" else ""))
    return out


def apply_state(alerts, state, dedupe=True):
    """Drop alerts already raised (by key) and remember the new ones."""
    sent = state.setdefault("sent", {})
    fresh = []
    for a in alerts:
        if dedupe and a["key"] in sent:
            continue
        sent[a["key"]] = tc.now_ist().date().isoformat()
        fresh.append(a)
    return fresh


def india_known(today):
    import india
    return india.known_result_dates(today)


def format_alerts(alerts):
    order = {"SELL": 0, "WARN": 1, "INFO": 2}
    lines = ["[%s] %s" % (a["level"], a["message"]) for a in sorted(alerts, key=lambda a: order.get(a["level"], 3))]
    return "\n".join(lines)


def cmd_check(args, cfg):
    ex = load_exit()
    pf = tc.read_json("portfolio.json") or {}
    positions = pf.get("positions", [])
    picks = (tc.read_json("shortlist.json") or {}).get("picks", [])
    if not positions and not picks:
        sys.exit("Nothing to watch: no open positions in portfolio.json and no shortlist picks.")
    symbols = {p["symbol"].upper() for p in positions} | {p["symbol"].upper() for p in picks}
    bars = {}
    for s in sorted(symbols):
        try:
            bars[s] = tc.yahoo_daily(s, cache_hours=cfg["cache_hours"])
        except Exception:  # noqa: BLE001
            pass
    today = tc.now_ist().date()
    cal, acts, res = ev.market_calendar(today, cfg["events"]["horizon_days"])[0], ev.load_actions(), india_known(today)
    sector_of = {p["symbol"].upper(): p.get("sector", "") for p in positions + picks}
    stock_events = {s: ev.upcoming(s, sector_of.get(s, ""), today, cfg["events"]["horizon_days"], market=cal, actions=acts, results=res) for s in symbols}
    regime = tc.read_json("regime.json")
    state = tc.read_json("alerts_state.json") or {}
    alerts = evaluate(positions, picks, bars, regime, upcoming_events(cfg["shortlist"]["results_blackout_days"], today),
                      upcoming_events(cfg["alerts"]["event_days"], today), state, cfg, ex,
                      (tc.read_json("monitor.json") or {}).get("positions"), stock_events)
    fresh = apply_state(alerts, state, dedupe=not args.all)
    if regime and regime.get("status"):
        state["regime"] = regime["status"]
    tc.write_json("alerts_state.json", state)
    tc.write_json("alerts.json", {"generated": tc.now_ist().isoformat(timespec="seconds"), "alerts": fresh})
    text = format_alerts(fresh) if fresh else "No new alerts."
    print(text)
    if args.notify_cmd and fresh:
        try:
            subprocess.run(shlex.split(args.notify_cmd), input=text, text=True, timeout=30, check=False)
        except Exception as e:  # noqa: BLE001
            print("notify command failed: %s" % e)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("--notify-cmd")
    c.add_argument("--all", action="store_true")
    args = ap.parse_args(argv)
    return cmd_check(args, tc.load_config())


if __name__ == "__main__":
    sys.exit(main())
