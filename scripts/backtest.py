#!/usr/bin/env python3
"""Walk-forward backtest of the swing rules (technical gates + chart patterns) on NSE history.

  python3 swing.py backtest fetch              # download ~5y of daily bars for the universe + benchmark (cached)
  python3 swing.py backtest run                # simulate and print the report
  python3 swing.py backtest sweep              # small parameter grid, in-sample vs out-of-sample
  python3 swing.py backtest compare-exits      # same signals, different exit policies (trailing only vs partial profit-taking)
  python3 swing.py backtest montecarlo         # shuffle the trades many times: how bad can a drawdown get?
  python3 swing.py backtest validate           # fetch + run + pass/fail gates -> trader/backtest_verdict.json (shown on the summary page)
  options: --limit N (first N symbols), --rs 70, --no-regime, --trail 3, --hold 30, --max-positions 10, --patterns vcp,pullback

How it avoids fooling you: signals use only data up to the close; entries happen at the NEXT session's open
(plus slippage); stops fill at the stop or at the open if the stock gaps through; costs are charged; the last
`oos_fraction` of the period is reported separately as out-of-sample.

Survivorship: if trader/universe_history.csv (symbol,added,removed) exists, a stock is only tradable while it was an index member; price files for
delisted names dropped into trader/extra_history/SYMBOL.csv (date,open,high,low,close,volume) are included; a held stock whose data ends early is
sold at its last close less `delist_exit_haircut_pct`. Without these the bias remains and `validate` stress-tests it instead.

What it CANNOT test: fundamentals (no point-in-time data is available), so it validates the technical half only.
The universe is today's Nifty 500, so survivorship bias flatters the results. Not financial advice.
"""
import argparse
import bisect
import collections
import csv
import importlib.util
import itertools
import os
import random
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import trader_common as tc  # noqa: E402


def load_patterns():
    import patterns
    return patterns


# ---------- point-in-time universe (survivorship) ----------
def load_membership():
    """trader/universe_history.csv (symbol,added,removed; blank removed = still a member) -> {symbol: [(start, end)]}, or None if absent."""
    p = tc.path("universe_history.csv")
    if not os.path.exists(p):
        return None
    import nse_mcp
    out = {}
    for r in tc.read_csv_rows(p):
        r = {(k or "").strip().lower(): (v or "").strip() for k, v in r.items()}
        sym = r.get("symbol", "").upper()
        if not sym:
            continue
        start = nse_mcp.parse_date(r["added"]) if r.get("added") else "0000-00-00"
        end = nse_mcp.parse_date(r["removed"]) if r.get("removed") else "9999-12-31"
        out.setdefault(sym, []).append((start, end))
    return out


def is_member(membership, sym, D):
    """True when `sym` was an index member on date D. Symbols missing from the file are treated as always members (the file may be incomplete)."""
    if membership is None or sym not in membership:
        return True
    return any(a <= D <= b for a, b in membership[sym])


def load_extra_history(series):
    """Add price files for delisted/removed names from trader/extra_history/*.csv (date,open,high,low,close,volume). Returns how many were added."""
    folder = tc.path("extra_history")
    added = 0
    if not os.path.isdir(folder):
        return 0
    import nse_mcp
    for fn in sorted(os.listdir(folder)):
        if not fn.lower().endswith(".csv"):
            continue
        bars = []
        for r in tc.read_csv_rows(os.path.join(folder, fn)):
            r = {(k or "").strip().lower(): v for k, v in r.items()}
            try:
                bars.append({"d": nse_mcp.parse_date(r["date"]), "o": float(r["open"]), "h": float(r["high"]), "l": float(r["low"]),
                             "c": float(r["close"]), "v": float(r.get("volume") or 0)})
            except (KeyError, ValueError):
                continue
        bars.sort(key=lambda b: b["d"])
        if len(bars) >= 300:
            series[fn[:-4].upper()] = Series(bars)
            added += 1
    return added


# ---------- fast per-stock series ----------
def rolling(arr, n, better):
    """Rolling extreme over the last n values (inclusive) using a monotonic deque."""
    out, dq = [], collections.deque()
    for i, x in enumerate(arr):
        while dq and better(x, arr[dq[-1]]):
            dq.pop()
        dq.append(i)
        if dq[0] <= i - n:
            dq.popleft()
        out.append(arr[dq[0]])
    return out


class Series:
    def __init__(self, bars):
        self.bars = bars
        self.d = [b["d"] for b in bars]
        self.o = [b["o"] for b in bars]
        self.h = [b["h"] for b in bars]
        self.l = [b["l"] for b in bars]
        self.c = [b["c"] for b in bars]
        self.v = [b["v"] for b in bars]
        self.pc, self.pv = [0.0], [0.0]
        for c, v in zip(self.c, self.v):
            self.pc.append(self.pc[-1] + c)
            self.pv.append(self.pv[-1] + c * v)
        self.hi52 = rolling(self.h, 252, lambda a, b: a >= b)
        self.lo52 = rolling(self.l, 252, lambda a, b: a <= b)
        self.idx = {d: i for i, d in enumerate(self.d)}

    def sma(self, n, i, back=0):
        e = i - back + 1
        return (self.pc[e] - self.pc[e - n]) / n

    def avg_value_cr(self, i):
        return (self.pv[i + 1] - self.pv[i - 19]) / 20.0 / 1e7

    def rs_raw(self, i):
        c = self.c
        return (0.4 * tc.pct(c[i], c[i - 63]) + 0.2 * tc.pct(c[i - 63], c[i - 126])
                + 0.2 * tc.pct(c[i - 126], c[i - 189]) + 0.2 * tc.pct(c[i - 189], c[i - 252]))

    def trend_ok(self, i, cfg):
        t, close = cfg["trend"], self.c[i]
        s50, s150, s200 = self.sma(50, i), self.sma(150, i), self.sma(200, i)
        return (close > s150 and close > s200 and s50 > s150 > s200 and s200 > self.sma(200, i, back=20)
                and close >= self.lo52[i] * (1 + t["min_above_52w_low_pct"] / 100.0)
                and close >= self.hi52[i] * (1 - t["max_below_52w_high_pct"] / 100.0))


def regime_status(s, i):
    if i < 220:
        return "unknown"
    close, s50, s200 = s.c[i], s.sma(50, i), s.sma(200, i)
    if close > s200 and s50 > s200 and s200 > s.sma(200, i, back=20):
        return "risk-on"
    return "caution" if close > s200 else "risk-off"


# ---------- signals ----------
def generate_signals(series, dates, bench, cfg, pat, min_rs, verbose=False, membership="auto"):
    lq = cfg["liquidity"]
    out = []
    if membership == "auto":
        membership = load_membership()
    for di, D in enumerate(dates):
        rows = []
        for sym, s in series.items():
            i = s.idx.get(D)
            if i is None or i < 252:
                continue
            if not is_member(membership, sym, D):
                continue
            if s.c[i] < lq["min_price"] or s.avg_value_cr(i) < lq["min_avg_traded_value_cr"]:
                continue
            rows.append((sym, i, s.rs_raw(i)))
        if len(rows) < 10:
            continue
        ranks = tc.percentile_ranks({sym: rs for sym, _, rs in rows})
        for sym, i, _ in rows:
            if ranks[sym] < min_rs:
                continue
            s = series[sym]
            if not s.trend_ok(i, cfg):
                continue
            bars = s.bars[max(0, i - 299):i + 1]
            res = pat.analyze_bars(bars, cfg, recent_days=0)
            atr = tc.atr(bars[-30:], 14)
            fwd = (s.c[i + 20] / s.c[i] - 1) if i + 20 < len(s.c) else None
            bfwd = None
            if bench and fwd is not None:
                bi = bisect.bisect_right(bench.d, D) - 1
                if 0 <= bi and bi + 20 < len(bench.c):
                    bfwd = bench.c[bi + 20] / bench.c[bi] - 1
            for d in res["detections"]:
                if d["state"] == "triggered" and d["risk_ok"]:
                    out.append({"di": di, "date": D, "sym": sym, "rs_pct": round(ranks[sym], 1), "pattern": d["pattern"],
                                "quality": d["quality"], "pivot": d["pivot"], "stop": d["stop"], "atr": atr,
                                "fwd20": fwd, "bench_fwd20": bfwd})
        if verbose and di % 100 == 0:
            print("  signals: day %d/%d, %d so far" % (di, len(dates), len(out)))
    return out


# ---------- portfolio simulation ----------
def simulate(signals, series, dates, bench, p, ext_pct=5.0):
    """Day-by-day portfolio simulation. Exit rules and policy come from exits.POLICIES (same engine logic as exits.replay)."""
    import exits
    pname, pol = exits.get_policy({}, p.get("policy", "trail"))
    partials, be_r = pol["partials"], pol["breakeven_r"]
    slip = p["slippage_pct_per_side"] / 100.0
    by_day = collections.defaultdict(list)
    allowed = set(p["patterns"])
    for g in signals:
        if g["rs_pct"] >= p["min_rs_percentile"] and g["pattern"] in allowed and g["quality"] >= p["min_pattern_quality"]:
            by_day[g["di"]].append(g)
    cash = float(p["start_equity"])
    equity = cash
    pos, trades, curve, pending = {}, [], [], []

    def sell(sym, sh, px_raw, di, D, reason):
        nonlocal cash
        q = pos[sym]
        px = px_raw * (1 - slip)
        cost = sh * q["entry"] * p["cost_pct_round_trip"] / 100.0
        pnl = sh * (px - q["entry"]) - cost
        cash += sh * px - cost
        q["realised"] += pnl
        q["shares"] -= sh
        if q["shares"] <= 0:
            pos.pop(sym)
            trades.append({"sym": sym, "pattern": q["pattern"], "entry_date": q["entry_date"], "exit_date": D, "entry": round(q["entry"], 2),
                           "exit": round(px, 2), "shares": q["init"], "pnl": round(q["realised"], 2),
                           "r": round(q["realised"] / (q["init"] * q["risk_ps"]), 3), "days": di - q["di"], "reason": reason,
                           "partials": q["n_part"], "rs_pct": q["rs_pct"], "quality": q["quality"]})

    for di, D in enumerate(dates):
        # a) enter yesterday's signals at today's open
        if pending:
            pending.sort(key=lambda g: -(g["quality"] + 0.2 * g["rs_pct"]))
            for g in pending:
                if len(pos) >= p["max_positions"]:
                    break
                if g["sym"] in pos:
                    continue
                s = series[g["sym"]]
                j = s.idx.get(D)
                if j is None:
                    continue
                entry = s.o[j] * (1 + slip)
                if entry > g["pivot"] * (1 + ext_pct / 100.0) or entry <= g["stop"]:
                    continue
                risk_ps = entry - g["stop"]
                sh = int(min(equity * p["risk_per_trade_pct"] / 100.0 / risk_ps, equity * p["max_position_pct"] / 100.0 / entry, cash / entry))
                if sh < 1:
                    continue
                cash -= sh * entry
                pos[g["sym"]] = {"shares": sh, "init": sh, "entry": entry, "stop": g["stop"], "risk_ps": risk_ps, "atr": g["atr"], "hc": entry,
                                 "di": di, "entry_date": D, "pattern": g["pattern"], "rs_pct": g["rs_pct"], "quality": g["quality"],
                                 "last": entry, "realised": 0.0, "taken": set(), "frac_done": 0.0, "n_part": 0}
            pending = []
        # b) manage open positions with today's bar: stop -> profit targets -> time exit -> trail/breakeven update
        for sym in list(pos):
            q, s = pos[sym], series[sym]
            j = s.idx.get(D)
            if j is None:
                # series ended well before the end of the data: delisted / suspended. Exit at the last close less a haircut (assumption).
                if D > s.d[-1] and s.d[-1] < dates[-min(6, len(dates))]:
                    sell(sym, q["shares"], s.c[-1] * (1 - p.get("delist_exit_haircut_pct", 10.0) / 100.0), di, D, "data_ended")
                continue
            q["last"] = s.c[j]
            if s.l[j] <= q["stop"]:
                trailed = q["stop"] > q["entry"] - q["risk_ps"] + 1e-9
                sell(sym, q["shares"], s.o[j] if s.o[j] < q["stop"] else q["stop"], di, D, "trail_stop" if trailed else "stop")
                continue
            for r_mult, frac in partials:
                if sym not in pos or r_mult in q["taken"]:
                    continue
                tgt = q["entry"] + r_mult * q["risk_ps"]
                if s.h[j] < tgt:
                    continue
                q["taken"].add(r_mult)
                q["frac_done"] += frac
                sh = q["shares"] if q["frac_done"] >= 0.999 else min(int(frac * q["init"]), q["shares"])
                if sh >= 1:
                    q["n_part"] += 1
                    sell(sym, sh, s.o[j] if s.o[j] >= tgt else tgt, di, D, "targets" if sh == q["shares"] else "partial")
            if sym not in pos:
                continue
            if di - q["di"] >= p["hold_days"]:
                sell(sym, q["shares"], s.c[j], di, D, "time")
            else:
                q["hc"] = max(q["hc"], s.c[j])
                q["stop"] = max(q["stop"], q["hc"] - p["trail_atr"] * q["atr"])
                if be_r is not None and s.c[j] >= q["entry"] + be_r * q["risk_ps"]:
                    q["stop"] = max(q["stop"], q["entry"])
        # c) mark to market
        equity = cash + sum(q["shares"] * q["last"] for q in pos.values())
        curve.append((D, equity))
        # d) tonight's signals -> tomorrow's orders
        if by_day.get(di) and not (p["use_regime"] and _regime(bench, D) == "risk-off"):
            best = {}
            for g in by_day[di]:
                if g["sym"] not in best or g["quality"] > best[g["sym"]]["quality"]:
                    best[g["sym"]] = g
            pending = list(best.values())
    for sym in list(pos):  # still open at the end of the data
        sell(sym, pos[sym]["shares"], series[sym].c[-1], len(dates) - 1, dates[-1], "end_of_data")
    equity = cash
    if curve:
        curve[-1] = (curve[-1][0], equity)
    return trades, curve


def _regime(bench, D):
    if not bench:
        return "unknown"
    bi = bisect.bisect_right(bench.d, D) - 1
    return regime_status(bench, bi) if bi >= 0 else "unknown"


# ---------- reporting ----------
def drawdown(vals):
    peak, worst = vals[0], 0.0
    for v in vals:
        peak = max(peak, v)
        worst = min(worst, v / peak - 1)
    return worst * 100.0


def trade_stats(trades):
    n = len(trades)
    if not n:
        return {"trades": 0}
    rs = [t["r"] for t in trades]
    wins, losses = [r for r in rs if r > 0], [r for r in rs if r <= 0]
    gain, loss = sum(wins), -sum(losses)
    mean = sum(rs) / n
    se = (sum((r - mean) ** 2 for r in rs) / (n - 1)) ** 0.5 / n ** 0.5 if n > 1 else None
    return {"r_stderr": round(se, 3) if se is not None else None, "trades": n, "win_rate_pct": round(100.0 * len(wins) / n, 1), "avg_R": round(sum(rs) / n, 3),
            "avg_win_R": round(sum(wins) / len(wins), 2) if wins else 0.0, "avg_loss_R": round(sum(losses) / len(losses), 2) if losses else 0.0,
            "profit_factor": round(gain / loss, 2) if loss else None, "avg_days_held": round(sum(t["days"] for t in trades) / n, 1)}


def group_stats(trades, key):
    g = collections.defaultdict(list)
    for t in trades:
        g[key(t)].append(t)
    return {k: trade_stats(v) for k, v in sorted(g.items())}


def build_report(trades, curve, signals, dates, bench, p):
    rep = {"params": {k: p[k] for k in ("min_rs_percentile", "use_regime", "trail_atr", "hold_days", "max_positions", "patterns", "policy",
                                        "cost_pct_round_trip", "slippage_pct_per_side")}}
    rep["overall"] = trade_stats(trades)
    cut = dates[int(len(dates) * (1 - p["oos_fraction"]))] if dates else None
    rep["in_sample"] = trade_stats([t for t in trades if t["entry_date"] < cut])
    rep["out_of_sample"] = trade_stats([t for t in trades if t["entry_date"] >= cut])
    rep["oos_starts"] = cut
    rep["by_pattern"] = group_stats(trades, lambda t: t["pattern"])
    rep["by_year"] = group_stats(trades, lambda t: t["entry_date"][:4])
    rep["by_exit"] = group_stats(trades, lambda t: t["reason"])
    if curve and len(curve) > 1:
        e0, e1 = curve[0][1], curve[-1][1]
        d0 = _to_date(curve[0][0])
        yrs = max((_to_date(curve[-1][0]) - d0).days / 365.25, 1e-9)
        rep["equity"] = {"start": round(e0), "end": round(e1), "cagr_pct": round(((e1 / e0) ** (1 / yrs) - 1) * 100, 1),
                         "max_drawdown_pct": round(drawdown([v for _, v in curve]), 1), "years": round(yrs, 2)}
        if bench:
            i0 = bisect.bisect_left(bench.d, curve[0][0])
            bc = bench.c[i0:]
            if len(bc) > 1:
                rep["benchmark_buy_hold"] = {"cagr_pct": round(((bc[-1] / bc[0]) ** (1 / yrs) - 1) * 100, 1),
                                             "max_drawdown_pct": round(drawdown(bc), 1)}
    ex = [g["fwd20"] - g["bench_fwd20"] for g in signals if g["fwd20"] is not None and g["bench_fwd20"] is not None]
    if ex:
        rep["signal_edge"] = {"signals": len(ex), "avg_20d_excess_vs_benchmark_pct": round(100 * sum(ex) / len(ex), 2),
                              "share_beating_benchmark_pct": round(100.0 * sum(1 for x in ex if x > 0) / len(ex), 1)}
    return rep


def _to_date(s):
    import datetime
    return datetime.date.fromisoformat(s)


def print_report(rep):
    print("\n=== BACKTEST ===")
    print("params:", rep["params"])
    for k in ("overall", "in_sample", "out_of_sample"):
        print("%-14s %s" % (k, rep[k]))
    print("(out-of-sample starts %s - judge the rules on this line, not on overall)" % rep["oos_starts"])
    for k in ("by_pattern", "by_exit", "by_year"):
        print("\n" + k)
        for name, st in rep[k].items():
            print("  %-16s %s" % (name, st))
    if "equity" in rep:
        print("\nequity:", rep["equity"])
    if "benchmark_buy_hold" in rep:
        print("benchmark buy&hold:", rep["benchmark_buy_hold"])
    if "signal_edge" in rep:
        print("signal edge (independent of exit rules):", rep["signal_edge"])
    print("\nCAVEATS: survivorship bias unless trader/universe_history.csv is supplied (today's index members), no fundamentals gate, costs/slippage are assumptions.")


# ---------- data loading and CLI ----------
def load_data(cfg, limit=None, fetch=True):
    uni_path = tc.path("universe.csv")
    if not os.path.exists(uni_path):
        sys.exit("No trader/universe.csv. Run: python3 swing.py scan universe")
    syms = [r["symbol"] for r in tc.read_csv_rows(uni_path)]
    if limit:
        syms = syms[:limit]
    rng = cfg["backtest"]["years"]
    print("Loading %s of daily history for %d stocks (cached/incremental)..." % (rng, len(syms)))
    bars, errs = tc.fetch_many(syms, workers=cfg["workers"], rng=rng, cache_hours=12)
    if errs:
        print("  %d symbols failed to download (ignored)" % len(errs))
    series = {s: Series(b) for s, b in bars.items() if len(b) >= 300}
    bench = None
    for sym in (cfg["benchmark"], cfg["benchmark_fallback"]):
        try:
            bench = Series(tc.yahoo_daily(sym, rng=rng, cache_hours=12))
            break
        except Exception as e:  # noqa: BLE001
            print("  benchmark %s failed: %s" % (sym, e))
    if not bench:
        print("  WARNING: no benchmark - regime filter and benchmark comparison are disabled")
    dates = sorted({d for s in series.values() for d in s.d})
    return series, dates, bench


def params_from(args, cfg):
    p = dict(cfg["backtest"])
    if args.rs is not None:
        p["min_rs_percentile"] = args.rs
    if args.no_regime:
        p["use_regime"] = False
    if args.trail is not None:
        p["trail_atr"] = args.trail
    if args.hold is not None:
        p["hold_days"] = args.hold
    if args.max_positions is not None:
        p["max_positions"] = args.max_positions
    if getattr(args, "policy", None):
        p["policy"] = args.policy
    if args.patterns:
        p["patterns"] = [x.strip() for x in args.patterns.split(",")]
        names = {"breakout": "base_breakout", "flag": "high_tight_flag"}
        p["patterns"] = [names.get(x, x) for x in p["patterns"]]
    return p


def cmd_fetch(args, cfg):
    load_data(cfg, args.limit)
    return 0


def cmd_run(args, cfg):
    pat = load_patterns()
    series, dates, bench = load_data(cfg, args.limit)
    p = params_from(args, cfg)
    print("Generating signals over %d trading days..." % len(dates))
    sig = generate_signals(series, dates, bench, cfg, pat, p["min_rs_percentile"], verbose=True)
    trades, curve = simulate(sig, series, dates, bench, p)
    rep = build_report(trades, curve, sig, dates, bench, p)
    save_run(rep, trades)
    print_report(rep)
    print("\nWrote", tc.path("backtest_report.json"), "and", tc.path("backtest_trades.csv"))
    return 0


def save_run(rep, trades):
    tc.write_json("backtest_report.json", rep)
    with open(tc.path("backtest_trades.csv"), "w", newline="") as f:
        if trades:
            w = csv.DictWriter(f, fieldnames=list(trades[0].keys()))
            w.writeheader()
            w.writerows(trades)


def cmd_validate(args, cfg):
    """Fetch, backtest with the configured (untuned) settings, then apply the pass/fail gates in validate.py."""
    import validate
    pat = load_patterns()
    series, dates, bench = load_data(cfg, args.limit)
    extra = load_extra_history(series)
    if extra:
        dates = sorted({d for s_ in series.values() for d in s_.d})
        print("  included %d delisted/removed stock(s) from trader/extra_history/" % extra)
    p = params_from(args, cfg)
    print("Generating signals over %d trading days..." % len(dates))
    sig = generate_signals(series, dates, bench, cfg, pat, p["min_rs_percentile"], verbose=True)
    trades, curve = simulate(sig, series, dates, bench, p)
    rep = build_report(trades, curve, sig, dates, bench, p)
    save_run(rep, trades)
    mc = monte_carlo([t["r"] for t in trades], cfg["risk"]["risk_per_trade_pct"], 3000)
    tc.write_json("montecarlo.json", mc)
    uni = {r["symbol"] for r in tc.read_csv_rows(tc.path("universe.csv"))}
    surv = {"point_in_time": load_membership() is not None, "universe": len(uni), "extra_symbols": len(set(series) - uni) if not extra else extra}
    verdict = validate.build_verdict(rep, mc, cfg, surv, dates)
    tc.write_json("backtest_verdict.json", verdict)
    print_report(rep)
    validate.print_verdict(verdict)
    print("\nWrote %s. Run this with the settings fixed in advance: re-running after tweaking until it passes defeats the test."
          % tc.path("backtest_verdict.json"))
    return 0


def cmd_sweep(args, cfg):
    pat = load_patterns()
    series, dates, bench = load_data(cfg, args.limit)
    base = params_from(args, cfg)
    grid = {"min_rs_percentile": [60, 70, 80, 90], "use_regime": [True, False], "trail_atr": [2.5, 3.0, 4.0], "hold_days": [20, 30, 45]}
    sig = generate_signals(series, dates, bench, cfg, pat, min(grid["min_rs_percentile"]), verbose=True)
    rows = []
    for combo in itertools.product(*grid.values()):
        p = dict(base, **dict(zip(grid.keys(), combo)))
        trades, curve = simulate(sig, series, dates, bench, p)
        rep = build_report(trades, curve, sig, dates, bench, p)
        rows.append((combo, rep))
    rows.sort(key=lambda r: -(r[1]["in_sample"].get("avg_R", -9)))
    print("\nrs  regime trail hold | IN-SAMPLE n avgR PF | OUT-OF-SAMPLE n avgR PF | CAGR  maxDD")
    for combo, rep in rows[:15]:
        a, b, e = rep["in_sample"], rep["out_of_sample"], rep.get("equity", {})
        print("%3d  %-5s  %.1f  %3d | %4d %6.2f %5s | %4d %6.2f %5s | %5s %6s" % (
            combo[0], combo[1], combo[2], combo[3], a.get("trades", 0), a.get("avg_R", 0), a.get("profit_factor"),
            b.get("trades", 0), b.get("avg_R", 0), b.get("profit_factor"), e.get("cagr_pct"), e.get("max_drawdown_pct")))
    print("\nRanked by IN-SAMPLE only. Pick settings from that column, then confirm they still work out-of-sample.\n"
          "With %d combinations tested, some will look good by luck - prefer settings that sit in a broad plateau of good\n"
          "results, not a single lucky cell, and avoid changing them after seeing out-of-sample numbers." % len(rows))
    return 0


def cmd_compare_exits(args, cfg):
    import exits
    pat = load_patterns()
    series, dates, bench = load_data(cfg, args.limit)
    base = params_from(args, cfg)
    sig = generate_signals(series, dates, bench, cfg, pat, base["min_rs_percentile"], verbose=True)
    print("\npolicy          | trades | IN-SAMPLE avgR PF | OUT-OF-SAMPLE n avgR PF win% | avg days | CAGR   maxDD")
    for name in exits.POLICIES:
        p = dict(base, policy=name)
        trades, curve = simulate(sig, series, dates, bench, p)
        rep = build_report(trades, curve, sig, dates, bench, p)
        a, b, o, e = rep["in_sample"], rep["out_of_sample"], rep["overall"], rep.get("equity", {})
        print("%-15s | %6d | %12.2f %5s | %13d %5.2f %5s %4s | %8s | %6s %6s" % (
            name, o.get("trades", 0), a.get("avg_R", 0), a.get("profit_factor"), b.get("trades", 0), b.get("avg_R", 0),
            b.get("profit_factor"), b.get("win_rate_pct"), o.get("avg_days_held"), e.get("cagr_pct"), e.get("max_drawdown_pct")))
    print("\nSame signals, same costs, different exits. Prefer the policy that is better OUT-OF-SAMPLE and not only in-sample; a policy that\n"
          "just lowers drawdown while cutting average R sharply is a trade-off, not a free improvement. Profit-taking usually raises the win\n"
          "rate and lowers the average winner. Pick one, set exit.policy in trader/config.json, and keep it.")
    return 0


def monte_carlo(rs, risk_pct, n_paths=5000, seed=7, n_trades=None):
    """Bootstrap the backtest's R-multiples into many alternative trade sequences.
    Each trade changes equity by risk_pct% x R. Returns the spread of outcomes and drawdowns.
    Trades are treated as independent; real losses cluster in bad markets, so true drawdowns can be worse."""
    if not rs:
        return {"paths": 0}
    rnd = random.Random(seed)
    n = n_trades or len(rs)
    finals, dds = [], []
    for _ in range(n_paths):
        eq = peak = 1.0
        worst = 0.0
        for _ in range(n):
            eq *= max(0.0, 1 + risk_pct / 100.0 * rnd.choice(rs))
            peak = max(peak, eq)
            worst = min(worst, eq / peak - 1)
        finals.append(eq - 1)
        dds.append(worst)
    finals.sort()
    dds.sort()

    def q(a, f):
        return round(100 * a[min(len(a) - 1, int(f * len(a)))], 1)

    return {"paths": n_paths, "trades_per_path": n, "risk_per_trade_pct": risk_pct,
            "final_return_pct": {"p5": q(finals, 0.05), "median": q(finals, 0.5), "p95": q(finals, 0.95)},
            "max_drawdown_pct": {"median": q(dds, 0.5), "bad_case_p5": q(dds, 0.05), "worst": q(dds, 0.0)},
            "prob_losing_money_pct": round(100.0 * sum(1 for f in finals if f < 0) / len(finals), 1),
            "prob_drawdown_over_20pct": round(100.0 * sum(1 for d in dds if d < -0.20) / len(dds), 1)}


def cmd_montecarlo(args, cfg):
    path = tc.path("backtest_trades.csv")
    if not os.path.exists(path):
        sys.exit("No trader/backtest_trades.csv. Run `backtest run` first.")
    rs = [float(r["r"]) for r in tc.read_csv_rows(path)]
    if len(rs) < 30:
        print("WARNING: only %d trades - the result below is not reliable." % len(rs))
    risk = args.risk if args.risk is not None else cfg["risk"]["risk_per_trade_pct"]
    res = monte_carlo(rs, risk, args.paths)
    tc.write_json("montecarlo.json", res)
    print("Monte Carlo from %d backtest trades, %.1f%% risked per trade, %d shuffled paths:" % (len(rs), risk, args.paths))
    for k, v in res.items():
        print("  %-26s %s" % (k, v))
    print("Plan for the 'bad_case_p5' drawdown, not the median. Real drawdowns can be deeper (losses cluster; costs/gaps are approximate).")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["fetch", "run", "sweep", "montecarlo", "compare-exits", "validate"])
    ap.add_argument("--policy", help="exit policy: trail, breakeven, partial_third, partial_half, scale_out, thirds")
    ap.add_argument("--risk", type=float, help="percent of equity risked per trade for montecarlo")
    ap.add_argument("--paths", type=int, default=5000)
    ap.add_argument("--limit", type=int)
    ap.add_argument("--rs", type=float)
    ap.add_argument("--no-regime", action="store_true")
    ap.add_argument("--trail", type=float)
    ap.add_argument("--hold", type=int)
    ap.add_argument("--max-positions", type=int)
    ap.add_argument("--patterns")
    args = ap.parse_args(argv)
    return {"fetch": cmd_fetch, "run": cmd_run, "sweep": cmd_sweep, "montecarlo": cmd_montecarlo, "compare-exits": cmd_compare_exits, "validate": cmd_validate}[args.cmd](args, tc.load_config())


if __name__ == "__main__":
    sys.exit(main())
