#!/usr/bin/env python3
"""Exit planning and open-position review for swing trades.

Rules (settings from config "backtest" and "exit"; the SAME engine is used by the backtester):
  initial stop -> trailing stop = highest close since entry - trail_atr x ATR (only ever moves up)
  -> time exit after hold_days sessions. A gap below the stop fills at the open, not at the stop.
Exit POLICY (config exit.policy) adds optional profit-taking on top. Only "trail" is the baseline the backtest was built around;
compare the others with `swing.py backtest compare-exits` before using them.

  python3 swing.py exit plan TCS --entry 4100 [--stop 3900] [--shares 40]
  python3 swing.py exit review          # every position in trader/portfolio.json -> trader/exit_review.json
  python3 swing.py exit policies        # list the policies

Not financial advice.
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import trader_common as tc  # noqa: E402
import india  # noqa: E402

# partials: (target in R multiples of the initial risk, fraction of the ORIGINAL position sold there)
POLICIES = {
    "trail": {"partials": [], "breakeven_r": None,
              "label": "Trailing stop only. The baseline the backtest was built around."},
    "breakeven": {"partials": [], "breakeven_r": 1.0,
                  "label": "Trailing stop, and the stop moves to your entry price once a close reaches +1R."},
    "partial_third": {"partials": [(2.0, 1 / 3.0)], "breakeven_r": 1.0,
                      "label": "Sell a third at Target 2 (+2R), stop to breakeven after +1R, trail the rest."},
    "partial_half": {"partials": [(2.0, 0.5)], "breakeven_r": 1.0,
                     "label": "Sell half at Target 2 (+2R), stop to breakeven after +1R, trail the rest."},
    "scale_out": {"partials": [(1.0, 0.25), (2.0, 0.25), (3.0, 0.25)], "breakeven_r": 1.0,
                  "label": "Sell a quarter at each of Targets 1, 2, 3, keep a 25% runner on the trailing stop; breakeven stop after +1R."},
    "thirds": {"partials": [(1.0, 1 / 3.0), (2.0, 1 / 3.0), (3.0, 1 / 3.0)], "breakeven_r": 1.0,
               "label": "Sell a third at each of Targets 1, 2, 3 (fully out at Target 3); breakeven stop after +1R."},
}


def get_policy(cfg, name=None):
    name = name or cfg.get("exit", {}).get("policy", "trail")
    if name not in POLICIES:
        raise ValueError("Unknown exit policy %r. Choose one of: %s" % (name, ", ".join(POLICIES)))
    return name, POLICIES[name]


def add_sessions(date, n, holidays=None):
    """Date n trading sessions after `date` (weekends and holidays in trader/holidays.csv skipped)."""
    return india.add_sessions(date, n, india.load_holidays() if holidays is None else holidays)


def default_stop(bars, entry, cfg):
    """Same construction the pattern detector uses: recent swing low, capped at ATR_mult below entry, never above entry - 0.5 ATR."""
    a = tc.atr(bars[-30:], 14)
    stop = max(min(b["l"] for b in bars[-10:]), entry - cfg["patterns"]["atr_stop_mult"] * a)
    return min(stop, entry - 0.5 * a), a


def replay(bars, entry_idx, entry, stop, atr, trail_atr, hold_days, partials=(), breakeven_r=None):
    """Replay the exit rules over bars[entry_idx:], one session at a time. Order of checks each session (same as the backtester):
    stop (gap fills at the open) -> profit targets (limit fills; a gap above fills at the open) -> time exit -> trail/breakeven update.
    Returns status OPEN / STOPPED / TIME_EXIT / TARGETS_DONE, the stop for the next session, partial fills, and realised R so far."""
    risk = entry - stop
    hc, cur = entry, stop
    remaining, realised, events, taken = 1.0, 0.0, [], set()

    def done(status, j, price, **extra):
        out = {"status": status, "date": bars[j]["d"], "price": price, "stop": cur, "hc": hc, "held": j - entry_idx,
               "partials": events, "remaining": remaining, "realised_r": realised}
        out.update(extra)
        return out

    for j in range(entry_idx, len(bars)):
        b = bars[j]
        if b["l"] <= cur:
            px = b["o"] if b["o"] < cur else cur
            realised += remaining * (px - entry) / risk
            remaining = 0.0
            return done("STOPPED", j, px, gapped=b["o"] < cur, realised_r=realised)
        for r_mult, frac in partials:
            tgt = entry + r_mult * risk
            if r_mult in taken or b["h"] < tgt or remaining <= 1e-9:
                continue
            px = b["o"] if b["o"] >= tgt else tgt
            f = min(frac, remaining)
            realised += f * (px - entry) / risk
            remaining -= f
            taken.add(r_mult)
            events.append({"r": r_mult, "date": b["d"], "price": round(px, 2), "fraction": round(f, 4)})
        if remaining <= 1e-9:
            return done("TARGETS_DONE", j, events[-1]["price"], realised_r=realised)
        if j - entry_idx >= hold_days:
            realised += remaining * (b["c"] - entry) / risk
            remaining = 0.0
            return done("TIME_EXIT", j, b["c"], realised_r=realised)
        hc = max(hc, b["c"])
        cur = max(cur, hc - trail_atr * atr)
        if breakeven_r is not None and b["c"] >= entry + breakeven_r * risk:
            cur = max(cur, entry)
    return {"status": "OPEN", "stop": cur, "hc": hc, "held": len(bars) - 1 - entry_idx, "partials": events,
            "remaining": remaining, "realised_r": realised}


def entry_index(bars, entry_date):
    """Index of the entry session: the bar on entry_date, or the first one after it."""
    for i, b in enumerate(bars):
        if b["d"] >= entry_date:
            return i
    return None


def review_position(pos, bars, cfg, blackout=None, policy=None):
    ex = cfg["backtest"]
    pname, pol = get_policy(cfg, policy)
    idx = entry_index(bars, pos["entry_date"]) if pos.get("entry_date") else None
    if idx is None:
        return {"symbol": pos["symbol"], "action": "CHECK", "note": "Missing or future entry_date: add it to portfolio.json to track the trailing stop."}
    eb = bars[idx]
    if pos["entry"] > eb["h"] * 1.35 or pos["entry"] < eb["l"] / 1.35:
        ratio = pos["entry"] / eb["c"]
        return {"symbol": pos["symbol"], "action": "CHECK",
                "note": ("Your entry price (Rs %.2f) is far from the price history on %s (Rs %.2f). This usually means a bonus or split since you bought. "
                         "Run `swing.py broker split %s --factor %.2f` (shares x factor, entry and stops divided by it) and check again." % (pos["entry"], eb["d"], eb["c"], pos["symbol"], round(ratio, 2)))}
    atr = tc.atr(bars[max(0, idx - 29):idx + 1], 14) if idx >= 1 else tc.atr(bars[-30:], 14)
    init_stop = pos["stop"]
    res = replay(bars, idx, pos["entry"], init_stop, atr, ex["trail_atr"], ex["hold_days"], pol["partials"], pol["breakeven_r"])
    last = bars[-1]
    risk_ps = pos["entry"] - init_stop
    bought = pos.get("bought_shares") or pos["shares"]
    sold_frac = max(0.0, 1.0 - pos["shares"] / float(bought))
    due_frac = sum(e["fraction"] for e in res["partials"])
    out = {"symbol": pos["symbol"], "shares": pos["shares"], "entry": pos["entry"], "initial_stop": init_stop, "last_close": last["c"],
           "as_of": last["d"], "sessions_held": res["held"], "policy": pname,
           "r_multiple": round((last["c"] - pos["entry"]) / risk_ps, 2) if risk_ps > 0 else None, "atr_at_entry": round(atr, 2),
           "peak_r": round((res["hc"] - pos["entry"]) / risk_ps, 2) if risk_ps > 0 else None,
           "partials_triggered": res["partials"], "sell_shares": 0}
    if res["status"] in ("STOPPED", "TIME_EXIT", "TARGETS_DONE"):
        if res["status"] == "STOPPED":
            note = "Stop %.2f was hit on %s (fill about %.2f%s). If you still hold it, sell and check why the stop did not execute." % (
                res["stop"], res["date"], res["price"], ", gapped through the stop" if res["gapped"] else "")
        elif res["status"] == "TIME_EXIT":
            note = "Holding limit (%d sessions) reached on %s: the rules exit at the close." % (ex["hold_days"], res["date"])
        else:
            note = "All profit targets of the %s policy were reached (last on %s): the position is fully sold under that policy." % (pname, res["date"])
        out.update({"action": "EXIT", "note": note, "trailing_stop": round(res["stop"], 2), "sell_shares": pos["shares"]})
        return out
    stop = res["stop"]
    raised = stop > init_stop + 1e-9
    left = ex["hold_days"] - res["held"]
    notes = ["Stop for next session: %.2f (%.1f%% below the last close)%s." % (stop, 100 * (last["c"] / stop - 1), ", raised from the initial stop" if raised else ", still the initial stop"),
             "%d session(s) left before the time exit." % max(left, 0)]
    action = "HOLD"
    owed = due_frac - sold_frac
    if res["partials"] and owed > 0.02:
        n = max(1, min(pos["shares"], int(round(owed * bought))))
        hit = ", ".join("T%d" % int(e["r"]) for e in res["partials"])
        action = "SELL_PARTIAL"
        out["sell_shares"] = n
        notes.insert(0, "Policy %s: target(s) %s reached; sell %d share(s) (%.0f%% of the original position) at the next open, then keep trailing the stop." % (pname, hit, n, 100 * owed))
    if left <= 2:
        action = "PREPARE_EXIT" if action == "HOLD" else action
        notes.append("Time exit is due within 2 sessions.")
    if blackout:
        action = "REVIEW" if action == "HOLD" else action
        notes.append("Event risk: %s. Decide whether to reduce or exit before it; a gap can jump the stop." % blackout)
    out.update({"action": action, "trailing_stop": round(stop, 2), "note": " ".join(notes)})
    return out


def _policy_text(pol, entry, risk):
    bits = []
    for r, f in pol["partials"]:
        bits.append("sell %.0f%% at +%gR (Rs %.2f)" % (100 * f, r, entry + r * risk))
    if pol["breakeven_r"] is not None:
        bits.append("move the stop to your entry price after a close at +%gR" % pol["breakeven_r"])
    bits.append("trail the rest")
    return "; ".join(bits)


def cmd_plan(args, cfg):
    bars = tc.yahoo_daily(args.symbol.upper(), cache_hours=cfg["cache_hours"])
    entry, stop = args.entry, args.stop
    if stop is None:
        sl = tc.read_json("shortlist.json") or {}
        pick = next((p for p in sl.get("picks", []) if p["symbol"].upper() == args.symbol.upper()), None)
        if pick and pick.get("pattern") and pick["pattern"].get("stop"):
            stop = pick["pattern"]["stop"]
            print("Using the stop from the shortlist pattern (%s)." % pick["pattern"]["pattern"])
    a = tc.atr(bars[-30:], 14)
    if stop is None:
        stop, a = default_stop(bars, entry, cfg)
        print("No stop given: using swing-low/ATR stop.")
    risk_ps = entry - stop
    if risk_ps <= 0:
        sys.exit("Stop must be below entry.")
    ex = cfg["backtest"]
    pname, pol = get_policy(cfg)
    today = tc.now_ist().date()
    tp = tc.trade_plan(entry, stop, "triggered", cfg)
    print("%s exit plan (entry %.2f)" % (args.symbol.upper(), entry))
    print("  Initial stop : %.2f (%.1f%% below entry, 1R = %.2f per share)" % (stop, 100 * risk_ps / entry, risk_ps))
    print("  Targets      : %s" % " | ".join("%s %.2f" % (t["name"], t["price"]) for t in tp["targets"]))
    print("  Policy       : %s - %s" % (pname, _policy_text(pol, entry, risk_ps)))
    if pname != "trail":
        print("                 (profit-taking policies are not the backtest baseline: compare them with `backtest compare-exits`)")
    print("  Trailing stop: highest close since entry minus %.1f x ATR (ATR now %.2f = %.2f). It only moves up, checked after each close." % (ex["trail_atr"], a, ex["trail_atr"] * a))
    print("  Time exit    : close of session %d after entry (about %s)" % (ex["hold_days"], add_sessions(today, ex["hold_days"]).isoformat()))
    if not india.load_file_holidays():
        print("                 (only fixed national holidays known: import the NSE holiday list for exact dates)")
    print("  Gaps         : if the stock opens below the stop you are filled at the open, so the loss can exceed 1R.")
    if args.shares:
        print("  Risk         : about Rs %s at the initial stop for %d shares" % (india.inr(args.shares * risk_ps), args.shares))
    print("  Raise the stop by hand in your broker after each close (or use a GTT order); orders are not placed by this tool.")
    return 0


def cmd_review(args, cfg):
    pf = tc.read_json("portfolio.json")
    if not pf or not pf.get("positions"):
        sys.exit("No positions in trader/portfolio.json (add them with `swing.py broker buy ...`).")
    events = {}
    p = tc.path("events.csv")
    if os.path.exists(p):
        today = tc.now_ist().date()
        for r in tc.read_csv_rows(p):
            d = india.parse_date(r.get("date", ""))
            if d and 0 <= (d - today).days <= cfg["shortlist"]["results_blackout_days"]:
                events[r["symbol"].strip().upper()] = "%s on %s" % (r.get("event") or "event", d.isoformat())
    rows = []
    for pos in pf["positions"]:
        try:
            bars = tc.yahoo_daily(pos["symbol"].upper(), cache_hours=cfg["cache_hours"])
            rows.append(review_position(pos, bars, cfg, events.get(pos["symbol"].upper())))
        except Exception as e:  # noqa: BLE001
            rows.append({"symbol": pos["symbol"], "action": "CHECK", "note": "Could not load prices: %s" % e})
    tc.write_json("exit_review.json", {"generated": tc.now_ist().isoformat(timespec="seconds"), "positions": rows})
    for r in rows:
        print("%-12s %-13s %s%s" % (r["symbol"], r["action"], r.get("note", ""), "" if r.get("r_multiple") is None else "  [%.2fR]" % r["r_multiple"]))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("plan")
    p.add_argument("symbol")
    p.add_argument("--entry", type=float, required=True)
    p.add_argument("--stop", type=float)
    p.add_argument("--shares", type=int)
    sub.add_parser("review")
    sub.add_parser("policies")
    args = ap.parse_args(argv)
    cfg = tc.load_config()
    if args.cmd == "policies":
        cur = cfg["exit"]["policy"]
        for k, v in POLICIES.items():
            print("%s %-14s %s" % ("*" if k == cur else " ", k, v["label"]))
        print("(* = active; change with exit.policy in trader/config.json)")
        return 0
    return {"plan": cmd_plan, "review": cmd_review}[args.cmd](args, cfg)


if __name__ == "__main__":
    sys.exit(main())
