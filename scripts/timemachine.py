#!/usr/bin/env python3
"""Time Machine: replay each recommended trade thousands of times before you risk money, and say how often it would have worked.

For every pick it answers: how likely is it to win, to reach Target 1 / 2 / 3, to get stopped out, and what is the typical and the bad-case result?

  python3 swing.py timemachine run                       # every pick in trader/shortlist.json -> trader/timemachine.json
  python3 swing.py timemachine check TCS --entry 4105 --stop 3922

Three views, all using the same exit rules as the backtester and the exit planner (stop, trailing stop, time exit, your exit policy):
  1. SIMULATION (the headline win chance): the stock's own recent daily moves, including its overnight gaps (results days and news gaps
     are what hurt Indian swing trades), are reshuffled in blocks into thousands of possible futures, with the stock's past drift removed
     so a strong recent rally is not assumed to continue. Costs and slippage are charged.
  2. SIMULATION WITH PAST DRIFT (optimistic reference): same, but the stock's past trend is allowed to repeat.
  3. HISTORY: how this same chart pattern on this stock actually played out in its own past (only shown with 3+ examples), and the backtest
     record of the pattern when you have run the backtester.
Limits: assumes you get filled at the entry price (a buy-above setup may never trigger), does not model circuit locks, and the past
is not the future. Treat the numbers as odds, not promises. Not financial advice.
"""
import argparse
import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import trader_common as tc  # noqa: E402
import exits  # noqa: E402
import patterns  # noqa: E402


def day_tuples(bars, lookback=500):
    """Each past day as (overnight gap, high/open, low/open, close/open)."""
    use = bars[-(lookback + 1):]
    out = []
    for i in range(1, len(use)):
        p, b = use[i - 1], use[i]
        if p["c"] > 0 and b["o"] > 0:
            out.append((b["o"] / p["c"] - 1, b["h"] / b["o"] - 1, b["l"] / b["o"] - 1, b["c"] / b["o"] - 1))
    return out


def mean_daily_return(tuples):
    return sum((1 + g) * (1 + c) - 1 for g, _, _, c in tuples) / len(tuples) if tuples else 0.0


def percentile(sorted_vals, q):
    return sorted_vals[min(len(sorted_vals) - 1, int(q * len(sorted_vals)))]


def simulate(tuples, entry, stop, atr, cfg, n_paths=3000, block=5, seed=11, neutral=True, policy=None):
    """Monte Carlo of one trade through the real exit engine. Returns odds and R statistics (R = initial risk)."""
    if not tuples or entry <= stop:
        return {"paths": 0}
    rnd = random.Random(seed)
    bt = cfg["backtest"]
    hold, trail = bt["hold_days"], bt["trail_atr"]
    _, pol = exits.get_policy(cfg, policy)
    risk = entry - stop
    cost_r = (bt["cost_pct_round_trip"] + 2 * bt["slippage_pct_per_side"]) / 100.0 * entry / risk
    scale = 1.0 / (1.0 + mean_daily_return(tuples)) if neutral else 1.0
    length = hold + 2
    nets, reached, stopped = [], [0, 0, 0], 0
    for _ in range(n_paths):
        path = []
        while len(path) < length:
            s = rnd.randrange(len(tuples))
            path.extend(tuples[s:s + block])
        bars, prev_c = [], None
        for i, (gap, hi, lo, cl) in enumerate(path[:length]):
            o = entry if i == 0 else prev_c * (1 + gap) * scale
            h, l = o * (1 + max(hi, 0.0)), o * (1 + min(lo, 0.0))
            c = min(max(o * (1 + cl), l), h)
            bars.append({"d": "%04d" % i, "o": o, "h": h, "l": l, "c": c, "v": 1})
            prev_c = c
        r = exits.replay(bars, 0, entry, stop, atr, trail, hold, pol["partials"], pol["breakeven_r"])
        end = int(r["date"]) if "date" in r else len(bars) - 1
        top = max(b["h"] for b in bars[:end + 1])
        for k in range(3):
            if top >= entry + (k + 1) * risk:
                reached[k] += 1
        stopped += r["status"] == "STOPPED"
        nets.append(r["realised_r"] - cost_r)
    nets.sort()
    n = len(nets)
    return {"paths": n, "win_chance_pct": round(100.0 * sum(1 for x in nets if x > 0) / n, 1),
            "reach_t1_pct": round(100.0 * reached[0] / n, 1), "reach_t2_pct": round(100.0 * reached[1] / n, 1), "reach_t3_pct": round(100.0 * reached[2] / n, 1),
            "stopped_out_pct": round(100.0 * stopped / n, 1), "expected_r": round(sum(nets) / n, 2), "median_r": round(percentile(nets, 0.5), 2),
            "bad_case_r": round(percentile(nets, 0.05), 2), "good_case_r": round(percentile(nets, 0.95), 2),
            "worse_than_planned_pct": round(100.0 * sum(1 for x in nets if x < -1.1) / n, 1)}


def replay_history(bars, pattern, cfg, min_gap=10, policy=None):
    """Past occasions when this stock showed this pattern in 'triggered' state, run through the exit rules to their actual end."""
    bt = cfg["backtest"]
    _, pol = exits.get_policy(cfg, policy)
    out, last = [], -10 ** 6
    for i in range(260, len(bars) - 1):
        if i - last < min_gap:
            continue
        res = patterns.analyze_bars(bars[max(0, i - 299):i + 1], cfg, recent_days=0)
        det = [d for d in res.get("detections", []) if d["pattern"] == pattern and d["state"] == "triggered" and d["risk_ok"]]
        if not det:
            continue
        d, entry = det[0], bars[i + 1]["o"]
        if entry > d["pivot"] * (1 + cfg["patterns"]["max_extended_pct"] / 100.0) or entry <= d["stop"]:
            continue
        atr = tc.atr(bars[max(0, i - 29):i + 1], 14)
        r = exits.replay(bars, i + 1, entry, d["stop"], atr, bt["trail_atr"], bt["hold_days"], pol["partials"], pol["breakeven_r"])
        if r["status"] == "OPEN":
            continue
        out.append({"date": bars[i + 1]["d"], "r": round(r["realised_r"], 2), "status": r["status"]})
        last = i
    return out


def summarize_history(samples, min_samples):
    n = len(samples)
    if n < min_samples:
        return {"n": n}
    return {"n": n, "win_pct": round(100.0 * sum(1 for s in samples if s["r"] > 0) / n, 0), "avg_r": round(sum(s["r"] for s in samples) / n, 2)}


def pattern_record(pattern):
    """The backtest's record for this pattern, when a backtest has been run (n >= 20 trades)."""
    p = tc.path("backtest_trades.csv")
    if not os.path.exists(p):
        return None
    rs = [float(r["r"]) for r in tc.read_csv_rows(p) if r.get("pattern") == pattern]
    if len(rs) < 20:
        return None
    return {"trades": len(rs), "win_pct": round(100.0 * sum(1 for x in rs if x > 0) / len(rs), 0), "avg_r": round(sum(rs) / len(rs), 2)}


def evaluate(symbol, entry, stop, pattern, bars, cfg):
    tm = cfg["timemachine"]
    tuples = day_tuples(bars)
    atr = tc.atr(bars[-30:], 14)
    sim = simulate(tuples, entry, stop, atr, cfg, tm["paths"], tm["block_days"], tm["seed"], neutral=True)
    drift = simulate(tuples, entry, stop, atr, cfg, max(500, tm["paths"] // 2), tm["block_days"], tm["seed"] + 1, neutral=False)
    out = {"symbol": symbol, "entry": entry, "stop": stop, "pattern": pattern, "simulation": sim,
           "with_past_drift": {k: drift.get(k) for k in ("win_chance_pct", "expected_r")}, "backtest_record": pattern_record(pattern)}
    if pattern:
        try:
            out["own_history"] = summarize_history(replay_history(bars, pattern, cfg), tm["min_history_samples"])
        except Exception:  # noqa: BLE001
            out["own_history"] = {"n": 0}
    if sim.get("paths"):
        risk = entry - stop
        t2 = entry + 2 * risk
        out["reward_to_risk_t2"] = round((t2 - entry) / risk, 1)
    return out


def verdict_text(sim):
    if not sim.get("paths"):
        return "not computed"
    return "%.0f%% win chance, expected %+.2fR, bad case %.1fR" % (sim["win_chance_pct"], sim["expected_r"], sim["bad_case_r"])


def print_one(e):
    s = e["simulation"]
    print("%-12s win chance %4.0f%% | reach T1 %3.0f%% T2 %3.0f%% T3 %3.0f%% | stopped out %3.0f%% | expected %+.2fR | bad case %.1fR | with past drift: %s%%"
          % (e["symbol"], s["win_chance_pct"], s["reach_t1_pct"], s["reach_t2_pct"], s["reach_t3_pct"], s["stopped_out_pct"], s["expected_r"], s["bad_case_r"],
             e["with_past_drift"]["win_chance_pct"]))
    h = e.get("own_history") or {}
    if h.get("n", 0) >= 1 and "win_pct" in h:
        print("             this stock's own history of this pattern: %d times, %d%% worked, average %+.2fR" % (h["n"], h["win_pct"], h["avg_r"]))
    b = e.get("backtest_record")
    if b:
        print("             backtest record of the pattern: %d trades, %d%% winners, average %+.2fR" % (b["trades"], b["win_pct"], b["avg_r"]))


def cmd_run(args, cfg):
    sl = tc.read_json("shortlist.json")
    if not sl or not sl.get("picks"):
        print("No picks in trader/shortlist.json: nothing to replay.")
        tc.write_json("timemachine.json", {"generated": tc.now_ist().isoformat(timespec="seconds"), "results": {}})
        return 0
    results = {}
    for pk in sl["picks"]:
        pl = pk.get("plan")
        if not pl:
            continue
        try:
            bars = tc.yahoo_daily(pk["symbol"], cache_hours=cfg["cache_hours"])
            results[pk["symbol"]] = evaluate(pk["symbol"], pl["entry"], pl["stop"], (pk.get("pattern") or {}).get("pattern", ""), bars, cfg)
            print_one(results[pk["symbol"]])
        except Exception as e:  # noqa: BLE001
            print("%-12s could not be replayed: %s" % (pk["symbol"], e))
    tc.write_json("timemachine.json", {"generated": tc.now_ist().isoformat(timespec="seconds"), "policy": cfg["exit"]["policy"], "results": results})
    print("\nOdds, not promises: the simulation assumes you are filled at the entry price and ignores circuit locks. See the docstring of timemachine.py.")
    return 0


def cmd_check(args, cfg):
    bars = tc.yahoo_daily(args.symbol.upper(), cache_hours=cfg["cache_hours"])
    e = evaluate(args.symbol.upper(), args.entry, args.stop, args.pattern or "", bars, cfg)
    print_one(e)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("run")
    c = sub.add_parser("check")
    c.add_argument("symbol")
    c.add_argument("--entry", type=float, required=True)
    c.add_argument("--stop", type=float, required=True)
    c.add_argument("--pattern")
    args = ap.parse_args(argv)
    cfg = tc.load_config()
    return {"run": cmd_run, "check": cmd_check}[args.cmd](args, cfg)


if __name__ == "__main__":
    sys.exit(main())
