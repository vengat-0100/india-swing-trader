#!/usr/bin/env python3
"""Daily portfolio monitor: for every open position say HOLD, raise the stop, sell part, reduce or exit - and why.

  python3 swing.py monitor            # analyse trader/portfolio.json -> trader/monitor.json

Two layers, kept separate on purpose:
  RULES    (exits.py, the exit policy in config): stop hit, time exit, profit-target sales, stop to raise. These are what the backtester
           simulates (the baseline policy "trail" is the one it was built around).
  ADVISORY (this file): caution flags such as a close below the 50-day average, a heavy-volume down day, giving back half the peak
           gain, risk-off market, risk headlines, heavy selling in large deals, results coming. They are NOT backtested. Two or more
           flags turn a HOLD into "REDUCE_REVIEW" (a suggestion to trim about a third); you decide.

Reads (if present): regime.json, news.json, insider.json, events.csv, delivery.csv. Never places orders. Not financial advice.
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import trader_common as tc  # noqa: E402
import exits  # noqa: E402
import india  # noqa: E402
import events as ev  # noqa: E402


def caution_flags(pos, bars, rev, ctx, cfg, evs=None):
    """Advisory warnings (not backtested). Returns a list of short strings."""
    m = cfg["monitor"]
    flags = []
    c = [b["c"] for b in bars]
    if len(c) >= 50 and c[-1] < tc.sma(c, 50):
        flags.append("closed below its 50-day average")
    if len(c) >= 4 and c[-1] < c[-2] < c[-3] < c[-4]:
        flags.append("three lower closes in a row")
    if len(bars) >= 52:
        avgv = tc.mean(b["v"] for b in bars[-51:-1])
        last, prev = bars[-1], bars[-2]
        rng = last["h"] - last["l"]
        if avgv and last["c"] < prev["c"] and last["v"] >= m["distribution_volume"] * avgv and (rng == 0 or (last["c"] - last["l"]) <= 0.5 * rng):
            flags.append("heavy-volume down day (%.1fx average volume) closing in the lower half" % (last["v"] / avgv))
    peak, now = rev.get("peak_r"), rev.get("r_multiple")
    if peak is not None and now is not None and peak >= 1.0 and (peak - now) / peak * 100 >= m["giveback_pct"]:
        flags.append("gave back %.0f%% of its peak gain (peak %.1fR, now %.1fR)" % ((peak - now) / peak * 100, peak, now))
    reg = ctx.get("regime") or {}
    if reg.get("status") == "risk-off":
        flags.append("market regime is risk-off")
    sym = pos["symbol"].upper()
    n = (ctx.get("news") or {}).get(sym, {})
    if n.get("flagged"):
        flags.append("risk headline: %s" % n["flagged"][0]["title"][:90])
    ins = (ctx.get("insider") or {}).get(sym, {})
    for f in ins.get("flags", []):
        if "Heavy selling" in f:
            flags.append("heavy selling in large deals")
    if ctx.get("events", {}).get(sym):
        flags.append("event coming: %s" % ctx["events"][sym])
    near = [e for e in ev.near_high(evs or [], cfg["events"]["near_sessions"]) if e["type"] != "results"]
    if near:
        flags.append("event risk: " + "; ".join("%s on %s" % (e["name"][:50], e["date"]) for e in near[:2]))
    return flags


def analyze_position(pos, bars, cfg, ctx):
    sym = pos["symbol"].upper()
    rev = exits.review_position(pos, bars, cfg, ctx.get("events", {}).get(sym))
    if rev["action"] == "CHECK":
        rev.update({"flags": [], "todo": rev["note"], "rules_action": "CHECK"})
        return rev
    evs = ev.upcoming(sym, pos.get("sector", ""), horizon_days=cfg["events"]["horizon_days"], market=ctx.get("market_cal"),
                      actions=ctx.get("actions"), results=ctx.get("results"))
    rev["events"] = evs
    flags = caution_flags(pos, bars, rev, ctx, cfg, evs)
    rev["rules_action"] = rev["action"]
    rev["flags"] = flags
    m = cfg["monitor"]
    last = rev["last_close"]
    rev["unrealised"] = round((last - pos["entry"]) * pos["shares"], 2)
    rev["unrealised_pct"] = round((last / pos["entry"] - 1) * 100, 1)
    trim = max(1, int(round(m["trim_fraction"] * pos["shares"])))
    if rev["action"] in ("HOLD", "REVIEW", "PREPARE_EXIT") and len(flags) >= m["caution_flags_to_review"]:
        rev["action"] = "REDUCE_REVIEW"
        rev["sell_shares"] = trim
    stop = rev.get("trailing_stop")
    cur_stop = pos.get("stop_now", pos["stop"])
    act = rev["action"]
    if act == "EXIT":
        todo = "Sell all %d shares at the next open (or confirm your stop order already executed)." % pos["shares"]
    elif act == "SELL_PARTIAL":
        todo = "Sell %d share(s) at the next open, then set the stop on the rest to Rs %.2f." % (rev["sell_shares"], stop)
    elif act == "REDUCE_REVIEW":
        todo = ("Consider selling about %d share(s) (a third) and keeping the stop at Rs %.2f on the rest. This is advisory, not a tested rule: "
                "%d caution flags." % (rev["sell_shares"], stop, len(flags)))
    elif stop is not None and stop > cur_stop + 0.05:
        todo = "Raise your stop to Rs %.2f (now %.2f)." % (tc.to_tick(stop, "down", cfg.get("tick_size", 0.05)), cur_stop)
    else:
        todo = "No action: keep the stop at Rs %.2f." % (stop if stop is not None else cur_stop)
    if act in ("PREPARE_EXIT", "REVIEW"):
        todo += " " + rev["note"].split(". ")[-1]
    for e in evs:
        if e["type"] in ("bonus", "split") and e["sessions"] <= 3:
            todo += " %s on %s: after it, run `swing.py broker split %s --factor %s` so your entry and stops are adjusted." % (
                e["type"].capitalize(), e["date"], sym, e.get("factor", "F"))
    rev["todo"] = todo
    plan = tc.trade_plan(pos["entry"], pos["stop"], "triggered", cfg)
    reached = {int(e["r"]) for e in rev.get("partials_triggered", [])}
    left = cfg["backtest"]["hold_days"] - rev["sessions_held"]
    nxt = []
    if plan:
        for t in plan["targets"]:
            if last < t["price"] and int(t["r"]) not in reached:
                nxt.append("%s Rs %.2f" % (t["name"], t["price"]))
    if act not in ("EXIT",):
        rev["next_levels"] = {"stop": stop, "targets_ahead": nxt,
                              "time_exit_about": exits.add_sessions(tc.now_ist().date(), max(left, 0)).isoformat()}
    rev["sector"] = pos.get("sector", "")
    return rev


def build_context(cfg):
    news = (tc.read_json("news.json") or {}).get("results", {})
    insider = (tc.read_json("insider.json") or {}).get("results", {})
    today = tc.now_ist().date()
    events = {}
    p = tc.path("events.csv")
    if os.path.exists(p):
        for r in tc.read_csv_rows(p):
            d = india.parse_date(r.get("date", ""))
            if d and 0 <= (d - today).days <= cfg["shortlist"]["results_blackout_days"]:
                events[(r.get("symbol") or "").strip().upper()] = "%s on %s" % (r.get("event") or "event", d.isoformat())
    return {"regime": tc.read_json("regime.json"), "news": news, "insider": insider, "events": events,
            "market_cal": ev.market_calendar(horizon_days=cfg["events"]["horizon_days"])[0], "actions": ev.load_actions(), "results": india.known_result_dates()}


def summarize(rows):
    cnt = {}
    for r in rows:
        cnt[r["action"]] = cnt.get(r["action"], 0) + 1
    return {"positions": len(rows), "by_action": cnt, "unrealised_total": round(sum(r.get("unrealised", 0) for r in rows), 2)}


def cmd_run(args, cfg):
    pf = tc.read_json("portfolio.json") or {}
    positions = pf.get("positions", [])
    if not positions:
        tc.write_json("monitor.json", {"generated": tc.now_ist().isoformat(timespec="seconds"), "positions": [], "summary": summarize([])})
        print("No open positions to monitor.")
        return 0
    ctx = build_context(cfg)
    rows = []
    for pos in positions:
        try:
            bars = tc.yahoo_daily(pos["symbol"].upper(), cache_hours=cfg["cache_hours"])
            rows.append(analyze_position(pos, bars, cfg, ctx))
        except Exception as e:  # noqa: BLE001
            rows.append({"symbol": pos["symbol"], "action": "CHECK", "note": "Could not load prices: %s" % e, "todo": "Check this position manually.", "flags": []})
    out = {"generated": tc.now_ist().isoformat(timespec="seconds"), "policy": cfg["exit"]["policy"], "positions": rows, "summary": summarize(rows)}
    tc.write_json("monitor.json", out)
    order = {"EXIT": 0, "SELL_PARTIAL": 1, "REDUCE_REVIEW": 2, "PREPARE_EXIT": 3, "REVIEW": 4, "CHECK": 5, "HOLD": 6}
    for r in sorted(rows, key=lambda r: order.get(r["action"], 9)):
        print("%-12s %-13s %s" % (r["symbol"], r["action"], r["todo"]))
        for f in r.get("flags", []):
            print("             ! %s" % f)
    print("\nSummary:", out["summary"])
    print("Rule-based actions come from the exit policy '%s'; REDUCE_REVIEW and the ! flags are advisory (not backtested)." % cfg["exit"]["policy"])
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.parse_args(argv)
    return cmd_run(None, tc.load_config())


if __name__ == "__main__":
    sys.exit(main())
