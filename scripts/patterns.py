#!/usr/bin/env python3
"""Daily-chart pattern detection for swing trades (days to weeks).

Detects: base breakout, volatility contraction (VCP-style), pullback to the 21/50 EMA, high tight flag, cup with handle, double bottom.
Each hit gets a state (triggered / setup / ...), a pivot, an entry, a suggested stop and a 0-100 quality score.

  python3 swing.py patterns check RELIANCE        # one stock, prints every pattern found
  python3 swing.py patterns scan                  # all candidates in trader/scan.json -> trader/patterns.json
  python3 swing.py patterns scan --tickers TCS,INFY

Run after the close. Not financial advice.
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import trader_common as tc  # noqa: E402

ACTIONABLE = ("triggered", "triggered_recent", "setup")


def context(bars):
    c = [b["c"] for b in bars]
    h = [b["h"] for b in bars]
    v = [b["v"] for b in bars]
    avg_vol50 = tc.mean(v[-51:-1])
    ctx = {
        "close": c[-1], "sma50": tc.sma(c, 50), "sma150": tc.sma(c, 150), "sma200": tc.sma(c, 200),
        "ema21": tc.ema_last(c, 21), "ema50": tc.ema_last(c, 50), "atr": tc.atr(bars, 14),
        "hi52": max(h[-252:]), "avg_vol50": avg_vol50,
        "vol_ratio": (v[-1] / avg_vol50) if avg_vol50 else 0.0,
    }
    ctx["stack"] = ctx["close"] > ctx["sma50"] > ctx["sma150"] > ctx["sma200"]
    return ctx


def _finish(name, state, entry, pivot, stop, quality, ctx, cfg, notes):
    risk = (entry - stop) / entry * 100.0 if entry > stop else 99.0
    return {"pattern": name, "state": state, "entry": round(entry, 2), "pivot": round(pivot, 2), "stop": round(stop, 2),
            "risk_pct": round(risk, 1), "risk_ok": risk <= cfg["max_risk_pct"], "quality": int(max(0, min(100, quality))),
            "vol_ratio": round(ctx["vol_ratio"], 2), "notes": notes}


def _base_quality(ctx, start):
    q = start
    if ctx["stack"]:
        q += 10
    if ctx["close"] >= 0.9 * ctx["hi52"]:
        q += 10
    return q


def _breakout_state(close, pivot, vr, need_vr, ext_pct):
    if close > pivot * (1 + ext_pct / 100.0):
        return "extended"
    if close > pivot:
        return "triggered" if vr >= need_vr else "weak_breakout"
    if close >= pivot * 0.97:
        return "setup"
    return None


def detect_breakout(bars, ctx, cfg):
    base = bars[-41:-1]
    pivot = max(b["h"] for b in base)
    low = min(b["l"] for b in base)
    depth = (pivot - low) / pivot
    if depth > cfg["max_base_depth"] or not (ctx["close"] > ctx["sma50"] > ctx["sma150"]):
        return None
    state = _breakout_state(ctx["close"], pivot, ctx["vol_ratio"], cfg["breakout_vol_ratio"], cfg["max_extended_pct"])
    if not state:
        return None
    last5 = bars[-5:]
    tight = (max(b["h"] for b in last5) - min(b["l"] for b in last5)) / ctx["close"] <= 0.04
    dry = tc.mean(b["v"] for b in bars[-5:]) < 0.8 * ctx["avg_vol50"]
    q = _base_quality(ctx, 40)
    q += 10 if depth <= 0.20 else 0
    q += 10 if tight else 0
    if state == "triggered":
        q += 15 if ctx["vol_ratio"] >= 2 else 10
    if state == "setup" and dry:
        q += 10
    entry = ctx["close"] if state != "setup" else pivot * 1.001
    stop = max(min(b["l"] for b in bars[-10:]), pivot - cfg["atr_stop_mult"] * ctx["atr"])
    stop = min(stop, pivot - 0.5 * ctx["atr"])
    notes = "40-day base %.0f%% deep, pivot %.2f, volume %.1fx average" % (depth * 100, pivot, ctx["vol_ratio"])
    return _finish("base_breakout", state, entry, pivot, stop, q, ctx, cfg, notes)


def detect_vcp(bars, ctx, cfg):
    if not (ctx["close"] > ctx["sma50"] > ctx["sma150"]):
        return None
    rngs = []
    for seg in (bars[-30:-20], bars[-20:-10], bars[-10:]):
        hi = max(b["h"] for b in seg)
        rngs.append((hi - min(b["l"] for b in seg)) / hi)
    r1, r2, r3 = rngs
    if not (r1 > r2 > r3 and r3 <= 0.08 and r1 >= 0.10):
        return None
    dry = tc.mean(b["v"] for b in bars[-10:]) <= cfg["vcp_dryup"] * ctx["avg_vol50"]
    pivot = max(b["h"] for b in bars[-10:-1])
    state = _breakout_state(ctx["close"], pivot, ctx["vol_ratio"], cfg["vcp_vol_ratio"], cfg["max_extended_pct"])
    if not state:
        return None
    q = _base_quality(ctx, 40)
    q += 10 if r3 <= 0.4 * r1 else 0
    q += 10 if dry else 0
    if state == "triggered":
        q += 15 if ctx["vol_ratio"] >= 2 else 10
    entry = ctx["close"] if state != "setup" else pivot * 1.001
    stop = max(min(b["l"] for b in bars[-10:]), pivot - cfg["atr_stop_mult"] * ctx["atr"])
    stop = min(stop, pivot - 0.5 * ctx["atr"])
    notes = "ranges tightening %.0f%% -> %.0f%% -> %.0f%%, volume %s" % (r1 * 100, r2 * 100, r3 * 100, "drying up" if dry else "not dry")
    return _finish("vcp", state, entry, pivot, stop, q, ctx, cfg, notes)


def detect_pullback(bars, ctx, cfg):
    if not (ctx["close"] > ctx["sma200"] and ctx["sma50"] > ctx["sma150"] > ctx["sma200"] and ctx["close"] >= 0.75 * ctx["hi52"]):
        return None
    lows3 = min(b["l"] for b in bars[-3:])
    ref = None
    for name, e in (("21 EMA", ctx["ema21"]), ("50 EMA", ctx["ema50"])):
        if lows3 <= e * 1.01 and ctx["close"] >= e * 0.99:
            ref = (name, e)
            break
    if not ref:
        return None
    if max(b["h"] for b in bars[-30:]) < ctx["ema21"] * 1.08:
        return None  # never extended, so this is not a pullback
    last, prev = bars[-1], bars[-2]
    trigger = last["c"] > prev["h"] and last["c"] > last["o"]
    dry = tc.mean(b["v"] for b in bars[-5:]) <= ctx["avg_vol50"]
    q = _base_quality(ctx, 45)
    q += 10 if dry else 0
    q += 5 if ref[0] == "21 EMA" else 0
    if trigger and (last["c"] - last["l"]) >= 0.5 * (last["h"] - last["l"]):
        q += 5
    state = "triggered" if trigger else "setup"
    pivot = prev["h"] if trigger else last["h"]
    entry = ctx["close"] if trigger else last["h"] * 1.001
    stop = lows3 - 0.25 * ctx["atr"]
    return _finish("pullback", state, entry, pivot, stop, q, ctx, cfg,
                   "pulled back to the %s in an uptrend, volume %s" % (ref[0], "light" if dry else "normal"))


def detect_flag(bars, ctx, cfg):
    if ctx["close"] <= ctx["sma50"]:
        return None
    pole, flag = bars[-30:-10], bars[-10:]
    lows, highs = [b["l"] for b in pole], [b["h"] for b in pole]
    i_low = min(range(len(pole)), key=lows.__getitem__)
    i_high = max(range(len(pole)), key=highs.__getitem__)
    if i_low >= i_high:
        return None
    pole_low, pole_high = lows[i_low], highs[i_high]
    if pole_high / pole_low - 1 < 0.20:
        return None
    pivot = max(b["h"] for b in bars[-10:-1])
    flag_low = min(b["l"] for b in flag)
    if (pivot - flag_low) / pivot > 0.10 or (pole_high - flag_low) / (pole_high - pole_low) > 0.5 or pivot < 0.9 * pole_high:
        return None
    state = _breakout_state(ctx["close"], pivot, ctx["vol_ratio"], cfg["vcp_vol_ratio"], cfg["max_extended_pct"])
    if not state:
        return None
    q = _base_quality(ctx, 40)
    q += 10 if (pole_high / pole_low - 1) >= 0.30 else 0
    q += 10 if (pivot - flag_low) / pivot <= 0.06 else 0
    if state == "triggered":
        q += 15 if ctx["vol_ratio"] >= 2 else 10
    entry = ctx["close"] if state != "setup" else pivot * 1.001
    stop = max(flag_low - 0.25 * ctx["atr"], pivot - cfg["atr_stop_mult"] * ctx["atr"])
    stop = min(stop, pivot - 0.5 * ctx["atr"])
    notes = "pole +%.0f%%, flag %.0f%% tight, pivot %.2f" % ((pole_high / pole_low - 1) * 100, (pivot - flag_low) / pivot * 100, pivot)
    return _finish("high_tight_flag", state, entry, pivot, stop, q, ctx, cfg, notes)


def detect_cup(bars, ctx, cfg):
    """Cup with handle: rounded 12-35% deep cup (35-100 bars), right rim near the left rim, short shallow handle in the upper half."""
    if not (ctx["close"] > ctx["sma150"] > ctx["sma200"]):
        return None
    best = None
    for hl in (6, 10, 15):
        for cl in (35, 50, 70, 100):
            if len(bars) < cl + hl + 5:
                continue
            cup, handle = bars[-(hl + cl):-hl], bars[-hl:]
            n = len(cup)
            third = n // 3
            left_high = max(b["h"] for b in cup[:third])
            bi = min(range(n), key=lambda i: cup[i]["l"])
            bottom = cup[bi]["l"]
            right_high = max(b["h"] for b in cup[-third:])
            depth = (left_high - bottom) / left_high
            if not (cfg["cup_min_depth"] <= depth <= cfg["cup_max_depth"]) or not (third <= bi <= n - third):
                continue
            if right_high < 0.9 * left_high:
                continue
            prior = bars[-(hl + cl + 40):-(hl + cl)]
            if len(prior) < 40 or max(b["h"] for b in prior) > left_high * 1.05:
                continue   # the left rim must be the high: otherwise this is just the tail of a deeper decline
            handle_high = max(b["h"] for b in handle[:-1])
            handle_low = min(b["l"] for b in handle)
            if (right_high - handle_low) / right_high > 0.12 or handle_low < bottom + 0.5 * (right_high - bottom):
                continue
            pivot = max(handle_high, right_high)
            state = _breakout_state(ctx["close"], pivot, ctx["vol_ratio"], cfg["breakout_vol_ratio"], cfg["max_extended_pct"])
            if not state:
                continue
            dry = tc.mean(b["v"] for b in handle) <= 0.85 * ctx["avg_vol50"]
            q = _base_quality(ctx, 40)
            q += 10 if depth <= 0.25 else 0
            q += 10 if dry else 0
            if state == "triggered":
                q += 15 if ctx["vol_ratio"] >= 2 else 10
            entry = ctx["close"] if state != "setup" else pivot * 1.001
            stop = max(handle_low - 0.25 * ctx["atr"], pivot - cfg["atr_stop_mult"] * ctx["atr"])
            stop = min(stop, pivot - 0.5 * ctx["atr"])
            notes = "cup %.0f%% deep over %d bars, handle %d bars, pivot %.2f" % (depth * 100, cl, hl, pivot)
            cand = _finish("cup_with_handle", state, entry, pivot, stop, q, ctx, cfg, notes)
            if best is None or cand["quality"] > best["quality"]:
                best = cand
    return best


def detect_double_bottom(bars, ctx, cfg):
    """W base: two lows within a few percent of each other, 15+ bars apart, with a middle peak well above them."""
    if not (ctx["close"] > ctx["sma150"] > ctx["sma200"]) or ctx["close"] <= ctx["sma50"]:
        return None
    w = bars[-70:]
    if len(w) < 70:
        return None
    lows = [b["l"] for b in w]
    base = len(w) - 27                       # second low must be recent: within the last ~25 sessions
    i2 = base + min(range(len(w) - 2 - base), key=lambda k: lows[base + k])
    if i2 - 14 < 5:
        return None
    i1 = min(range(i2 - 14), key=lows.__getitem__)
    l1, l2 = lows[i1], lows[i2]
    if abs(l2 - l1) / l1 * 100 > cfg["db_max_gap_pct"]:
        return None
    mid = max(b["h"] for b in w[i1:i2 + 1])
    if mid < max(l1, l2) * (1 + cfg["db_min_rise_pct"] / 100.0):
        return None
    state = _breakout_state(ctx["close"], mid, ctx["vol_ratio"], cfg["breakout_vol_ratio"], cfg["max_extended_pct"])
    if not state:
        return None
    v1 = tc.mean(b["v"] for b in w[max(0, i1 - 3):i1 + 4])
    v2 = tc.mean(b["v"] for b in w[max(0, i2 - 3):i2 + 4])
    q = _base_quality(ctx, 40)
    q += 10 if l2 >= l1 * 0.99 else 0          # second low holds at or above the first
    q += 10 if v2 < v1 else 0                  # selling pressure fading
    if state == "triggered":
        q += 15 if ctx["vol_ratio"] >= 2 else 10
    entry = ctx["close"] if state != "setup" else mid * 1.001
    stop = max(l2 - 0.25 * ctx["atr"], mid - cfg["atr_stop_mult"] * ctx["atr"])
    stop = min(stop, mid - 0.5 * ctx["atr"])
    notes = "lows %.2f and %.2f (%.1f%% apart), middle peak %.2f" % (l1, l2, abs(l2 - l1) / l1 * 100, mid)
    return _finish("double_bottom", state, entry, mid, stop, q, ctx, cfg, notes)


def _detect_all(bars, pc):
    ctx = context(bars)
    dets = [d for d in (detect_breakout(bars, ctx, pc), detect_vcp(bars, ctx, pc), detect_pullback(bars, ctx, pc),
                        detect_flag(bars, ctx, pc), detect_cup(bars, ctx, pc), detect_double_bottom(bars, ctx, pc)) if d]
    return dets, ctx


def _recent_triggers(bars, today_dets, ctx, pc, days):
    """Patterns that triggered 1..days sessions ago and are still buyable (not extended, stop not hit)."""
    seen = {d["pattern"] for d in today_dets if d["state"] in ("triggered", "setup")}  # weak/extended today must not hide an earlier valid trigger
    out = []
    for k in range(1, days + 1):
        if len(bars) - k < 210:
            break
        old, _ = _detect_all(bars[:-k], pc)
        for d in old:
            if d["state"] != "triggered" or d["pattern"] in seen:
                continue
            close = ctx["close"]
            if close > d["pivot"] * (1 + pc["max_extended_pct"] / 100.0) or close <= d["stop"]:
                continue
            seen.add(d["pattern"])
            r = _finish(d["pattern"], "triggered_recent", close, d["pivot"], d["stop"], d["quality"] - 5 * k, ctx, pc,
                        "triggered %d session(s) ago; %s" % (k, d["notes"]))
            r["days_ago"] = k
            out.append(r)
    return out


def analyze_bars(bars, cfg, recent_days=2):
    """Returns {"detections": [...], "best": best actionable detection or None}.
    recent_days: also report patterns that triggered in the last N sessions and are still buyable (0 = today only)."""
    if len(bars) < 210:
        return {"detections": [], "best": None, "error": "need 210+ daily bars"}
    pc = cfg["patterns"]
    dets, ctx = _detect_all(bars, pc)
    if recent_days:
        dets += _recent_triggers(bars, dets, ctx, pc, recent_days)
    ok = [d for d in dets if d["state"] in ACTIONABLE and d["risk_ok"]]
    ok.sort(key=lambda d: -d["quality"])
    return {"detections": dets, "best": ok[0] if ok else None, "as_of": bars[-1]["d"]}


def cmd_check(args, cfg):
    bars = tc.yahoo_daily(args.symbol.upper(), cache_hours=cfg["cache_hours"])
    res = analyze_bars(bars, cfg)
    print("%s as of %s: %d pattern(s)" % (args.symbol.upper(), res.get("as_of", "?"), len(res["detections"])))
    for d in res["detections"]:
        print("  %-16s %-14s entry %8.2f pivot %8.2f stop %8.2f risk %4.1f%% quality %3d  %s%s"
              % (d["pattern"], d["state"], d["entry"], d["pivot"], d["stop"], d["risk_pct"], d["quality"], d["notes"],
                 "" if d["risk_ok"] else "  [risk too wide]"))
    return 0


def cmd_scan(args, cfg):
    if args.tickers:
        syms = [t.strip().upper() for t in args.tickers.split(",") if t.strip()]
    else:
        scan = tc.read_json("scan.json")
        if not scan:
            sys.exit("No trader/scan.json. Run trader-scanner first, or pass --tickers.")
        syms = [m["symbol"] for m in scan["candidates"]]
    bars, errs = tc.fetch_many(syms, workers=cfg["workers"], cache_hours=cfg["cache_hours"])
    results = {s: analyze_bars(b, cfg) for s, b in bars.items()}
    tc.write_json("patterns.json", {"generated": tc.now_ist().isoformat(timespec="seconds"), "results": results})
    hits = [(s, r["best"]) for s, r in results.items() if r["best"]]
    hits.sort(key=lambda x: -x[1]["quality"])
    print("Checked %d stocks, %d with an actionable pattern (%d download errors)" % (len(results), len(hits), len(errs)))
    for s, d in hits[:20]:
        print("  %-12s %-14s %-9s entry %8.2f stop %8.2f risk %4.1f%% quality %3d" % (s, d["pattern"], d["state"], d["entry"], d["stop"], d["risk_pct"], d["quality"]))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("symbol")
    s = sub.add_parser("scan")
    s.add_argument("--tickers")
    args = ap.parse_args(argv)
    return {"check": cmd_check, "scan": cmd_scan}[args.cmd](args, tc.load_config())


if __name__ == "__main__":
    sys.exit(main())
