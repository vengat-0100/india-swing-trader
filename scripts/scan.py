#!/usr/bin/env python3
"""India swing-trade scanner: universe -> liquidity + trend + relative strength -> shortlist.

  python3 swing.py scan universe     # download the Nifty 500 list to trader/universe.csv
  python3 swing.py scan regime       # is the market healthy enough to buy breakouts?
  python3 swing.py scan scan         # gates 0 and 3 over the universe -> trader/scan.json
  python3 swing.py scan shortlist    # merge scan + fundamentals + patterns -> trader/shortlist.json

Run after the 3:30 PM IST close. Daily bars only. Not financial advice.
"""
import argparse
import csv
import datetime
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import trader_common as tc  # noqa: E402
import india  # noqa: E402
import events as ev  # noqa: E402

MIN_BARS = 253


# ---------- universe ----------
def parse_universe(text):
    rows = []
    for r in csv.DictReader(text.splitlines()):
        r = {(k or "").strip().lower(): (v or "").strip() for k, v in r.items()}
        sym = r.get("symbol")
        if not sym or r.get("series", "EQ") not in ("EQ", ""):
            continue
        rows.append({"symbol": sym, "name": r.get("company name", ""), "sector": r.get("industry", "") or "Unknown"})
    return rows


def load_universe():
    p = tc.path("universe.csv")
    if not os.path.exists(p):
        sys.exit("No trader/universe.csv. Run: python3 swing.py scan universe")
    return [{"symbol": r["symbol"], "name": r.get("name", ""), "sector": r.get("sector", "Unknown")}
            for r in tc.read_csv_rows(p)]


def cmd_universe(args, cfg):
    try:
        raw = tc.http_get(cfg["universe_url"], headers={"Referer": "https://www.nseindia.com/"}).decode("utf-8-sig")
    except RuntimeError as e:
        print(e)
        print("\nCould not download the list. Download 'Nifty 500' constituents (CSV) from niftyindices.com,\n"
              "save it as trader/nifty500.csv and re-run with --file trader/nifty500.csv")
        return 1
    return _save_universe(parse_universe(raw))


def _save_universe(rows):
    if not rows:
        print("No rows parsed from the universe file.")
        return 1
    with open(tc.path("universe.csv"), "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["symbol", "name", "sector"])
        w.writeheader()
        w.writerows(rows)
    print("Saved %d symbols to %s" % (len(rows), tc.path("universe.csv")))
    return 0


# ---------- market regime ----------
def regime_from_bars(bars):
    c = [b["c"] for b in bars]
    if len(c) < 210:
        return {"status": "unknown", "reason": "not enough benchmark history"}
    close, s50, s200 = c[-1], tc.sma(c, 50), tc.sma(c, 200)
    s200_prev = tc.sma(c, 200, end=len(c) - 20)
    if close > s200 and s50 > s200 and s200 > s200_prev:
        status = "risk-on"
    elif close > s200:
        status = "caution"
    else:
        status = "risk-off"
    return {"status": status, "close": round(close, 2), "sma50": round(s50, 2), "sma200": round(s200, 2),
            "sma200_rising": s200 > s200_prev, "as_of": bars[-1]["d"]}


def cmd_regime(args, cfg):
    bars = None
    for sym in (cfg["benchmark"], cfg["benchmark_fallback"]):
        try:
            bars = tc.yahoo_daily(sym, cache_hours=cfg["cache_hours"])
            name = sym
            break
        except Exception as e:  # noqa: BLE001
            print("benchmark %s failed: %s" % (sym, e))
    if not bars:
        return 1
    reg = regime_from_bars(bars)
    reg["benchmark"] = name
    tc.write_json("regime.json", reg)
    print("Market regime (%s): %s" % (name, reg["status"]))
    print({k: v for k, v in reg.items() if k not in ("status", "benchmark")})
    return 0


# ---------- scan ----------
def analyze(bars, cfg):
    """Liquidity + trend-template metrics for one stock, or None if there is not enough history."""
    if len(bars) < MIN_BARS:
        return None
    c = [b["c"] for b in bars]
    h = [b["h"] for b in bars]
    low = [b["l"] for b in bars]
    v = [b["v"] for b in bars]
    close = c[-1]
    avg_val_cr = tc.mean(c[i] * v[i] for i in range(-20, 0)) / 1e7
    s50, s150, s200 = tc.sma(c, 50), tc.sma(c, 150), tc.sma(c, 200)
    s200_prev = tc.sma(c, 200, end=len(c) - 20)
    hi52, lo52 = max(h[-252:]), min(low[-252:])
    rs_raw = (0.4 * tc.pct(c[-1], c[-64]) + 0.2 * tc.pct(c[-64], c[-127])
              + 0.2 * tc.pct(c[-127], c[-190]) + 0.2 * tc.pct(c[-190], c[-253]))
    t = cfg["trend"]
    checks = {
        "above_150_200": close > s150 and close > s200,
        "ma_stack": s50 > s150 > s200,
        "sma200_rising": s200 > s200_prev,
        "above_52w_low": close >= lo52 * (1 + t["min_above_52w_low_pct"] / 100.0),
        "near_52w_high": close >= hi52 * (1 - t["max_below_52w_high_pct"] / 100.0),
    }
    lq = cfg["liquidity"]
    return {
        "close": round(close, 2), "avg_value_cr": round(avg_val_cr, 2), "rs_raw": rs_raw,
        "high52": round(hi52, 2), "low52": round(lo52, 2),
        "pct_from_high": round((close / hi52 - 1) * 100, 1),
        "above_200": close > s200, "circuit_days": india.circuit_days(bars),
        "trend_checks": checks, "trend_ok": all(checks.values()),
        "liquid": avg_val_cr >= lq["min_avg_traded_value_cr"] and close >= lq["min_price"],
        "as_of": bars[-1]["d"],
    }


percentile_ranks = tc.percentile_ranks


def run_scan(universe, bars_by_symbol, cfg, surv=None):
    metrics = {}
    for u in universe:
        bars = bars_by_symbol.get(u["symbol"])
        m = analyze(bars, cfg) if bars else None
        if m:
            m.update({"symbol": u["symbol"], "sector": u["sector"], "name": u["name"]})
            metrics[u["symbol"]] = m
    liquid = {s: m for s, m in metrics.items() if m["liquid"]}
    ranks = percentile_ranks({s: m["rs_raw"] for s, m in liquid.items()})
    for s, m in liquid.items():
        m["rs_pct"] = round(ranks[s], 1)
    cands, excluded = [], []
    for m in liquid.values():
        if not (m["trend_ok"] and m["rs_pct"] >= cfg["trend"]["rs_min_percentile"]):
            continue
        reason = None
        if m["circuit_days"] >= cfg["india"]["circuit_days_block"]:
            reason = "circuit-prone: %d circuit-like days in 60 sessions (a stop may not execute)" % m["circuit_days"]
        elif surv:
            reason = india.surveillance_block(m["symbol"], surv, cfg)
        if reason:
            excluded.append({"symbol": m["symbol"], "reason": reason})
        else:
            cands.append(m)
    cands.sort(key=lambda m: -m["rs_pct"])
    breadth = 100.0 * sum(m["above_200"] for m in liquid.values()) / len(liquid) if liquid else 0.0
    return {"analyzed": len(metrics), "liquid": len(liquid), "passed_trend": sum(m["trend_ok"] for m in liquid.values()),
            "breadth_above_200dma_pct": round(breadth, 1), "excluded": excluded, "candidates": cands}


def cmd_scan(args, cfg):
    universe = load_universe()
    if args.limit:
        universe = universe[:args.limit]
    syms = [u["symbol"] for u in universe]
    print("Fetching daily bars for %d stocks (this takes a few minutes the first time)..." % len(syms))
    bars, errs = tc.fetch_many(syms, workers=cfg["workers"], cache_hours=cfg["cache_hours"])
    if len(errs) > 0.3 * len(syms):
        print("WARNING: %d of %d downloads failed - probably rate limiting. Wait and re-run (cache keeps the good ones)."
              % (len(errs), len(syms)))
    res = run_scan(universe, bars, cfg, india.load_surveillance())
    res.update({"universe_size": len(universe), "download_errors": len(errs),
                "generated": tc.now_ist().isoformat(timespec="seconds"), "regime": tc.read_json("regime.json")})
    tc.write_json("scan.json", res)
    print("Analyzed %d | liquid %d | trend template %d | candidates (RS>=%d) %d | breadth %.0f%% above 200 DMA"
          % (res["analyzed"], res["liquid"], res["passed_trend"], cfg["trend"]["rs_min_percentile"], len(res["candidates"]),
             res["breadth_above_200dma_pct"]))
    if res["excluded"]:
        print("Excluded %d strong stock(s): %s" % (len(res["excluded"]), "; ".join("%s (%s)" % (e["symbol"], e["reason"].split(":")[0]) for e in res["excluded"][:8])))
    for m in res["candidates"][:15]:
        print("  %-12s RS %5.1f  %9.2f  %5.1f%% from high  %s" % (m["symbol"], m["rs_pct"], m["close"], m["pct_from_high"], m["sector"]))
    print("Wrote", tc.path("scan.json"))
    return 0


# ---------- shortlist ----------
def results_blackout(days):
    p = tc.path("events.csv")
    out = {}
    if os.path.exists(p):
        today = tc.now_ist().date()
        for r in tc.read_csv_rows(p):
            try:
                d = datetime.date.fromisoformat(r["date"].strip())
            except (KeyError, ValueError):
                continue
            if 0 <= (d - today).days <= days:
                out[r["symbol"].strip().upper()] = "%s on %s" % (r.get("event", "event") or "event", r["date"].strip())
    return out


def build_shortlist(scan, fund, pats, regime, cfg, skip_fund=False, skip_pat=False, ignore_regime=False, blackout=None,
                    known_dates=None, season=None):
    sl = cfg["shortlist"]
    rg = cfg["regime"]
    blackout = blackout or {}
    notes = []
    top = sl["top"]
    breadth = scan.get("breadth_above_200dma_pct")
    if not ignore_regime:
        if regime and regime.get("status") == "risk-off":
            return {"picks": [], "notes": ["Market regime is risk-off (benchmark below its 200 DMA): no new longs. Use --ignore-regime to override."]}
        if breadth is not None and breadth < rg["min_breadth_any"]:
            return {"picks": [], "notes": ["Market breadth is very weak (only %.0f%% of liquid stocks above their 200 DMA): no new longs." % breadth]}
        if breadth is not None and breadth < rg["min_breadth_full"]:
            top = min(top, rg["reduced_top"])
            notes.append("Breadth is thin (%.0f%% above 200 DMA): list cut to %d names." % (breadth, top))
    if not fund and not skip_fund:
        sys.exit("No trader/fundamentals.json. Run trader-fundamentals first (or pass --skip-fundamentals).")
    if not pats and not skip_pat:
        sys.exit("No trader/patterns.json. Run trader-patterns first (or pass --skip-patterns).")
    w = sl["weights"]
    rows = []
    for m in scan["candidates"]:
        s = m["symbol"]
        if s.upper() in blackout:
            notes.append("%s skipped: %s" % (s, blackout[s.upper()]))
            continue
        f = (fund or {}).get("results", {}).get(s)
        if not skip_fund:
            if not f or f["verdict"] != "PASS" or f["score"] < sl["min_quality"]:
                continue
        best = ((pats or {}).get("results", {}).get(s) or {}).get("best")
        if not skip_pat and not best:
            continue
        rows.append({"symbol": s, "sector": m["sector"], "name": m["name"], "rs_pct": m["rs_pct"],
                     "quality": f["score"] if f else 0.0, "earnings": f.get("earnings_score", 0.0) if f else 0.0,
                     "setup_quality": best["quality"] if best else 0.0, "close": m["close"],
                     "pct_from_high": m["pct_from_high"], "pattern": best,
                     "plan": tc.trade_plan(best["entry"], best["stop"], best["state"], cfg) if best else None, "fundamental_flags": (f or {}).get("flags", [])})
    # With 8+ candidates, rank each component against the others so differently-scaled scores weigh equally;
    # with fewer, percentile ranks are too coarse and the raw 0-100 scores are used.
    use_ranks = len(rows) >= 8
    if use_ranks:
        rk = {c: tc.percentile_ranks({r["symbol"]: r[c] for r in rows}) for c in ("quality", "earnings", "setup_quality")}
    for r in rows:
        q = rk["quality"][r["symbol"]] if use_ranks else r["quality"]
        e = rk["earnings"][r["symbol"]] if use_ranks else r["earnings"]
        st = rk["setup_quality"][r["symbol"]] if use_ranks else r["setup_quality"]
        wsum = w["rs"] + (0 if skip_fund else w["quality"] + w["earnings"]) + (0 if skip_pat else w["setup"])
        total = (w["rs"] * r["rs_pct"] + (0 if skip_fund else w["quality"] * q + w["earnings"] * e)
                 + (0 if skip_pat else w["setup"] * st)) / wsum
        r["composite"] = round(total, 1)
    rows.sort(key=lambda r: -r["composite"])
    for r in rows:
        r["results_date"] = (known_dates or {}).get(r["symbol"].upper())
        r["results_date_unknown"] = bool(season and not r["results_date"])
    picks, per_sector = [], {}
    for r in rows:
        if per_sector.get(r["sector"], 0) >= sl["max_per_sector"]:
            continue
        per_sector[r["sector"]] = per_sector.get(r["sector"], 0) + 1
        picks.append(r)
        if len(picks) >= top:
            break
    unknown = [r["symbol"] for r in picks if r["results_date_unknown"]]
    if unknown:
        notes.append("%s: %d pick(s) have no known results date (%s). Confirm each date before buying: `swing.py news calendar add SYMBOL YYYY-MM-DD`."
                     % (season, len(unknown), ", ".join(unknown)))
    return {"picks": picks, "notes": notes, "considered": len(rows), "scores_rank_normalised": use_ranks,
            "fundamentals_checked": not skip_fund, "patterns_checked": not skip_pat, "season": season}


def cmd_shortlist(args, cfg):
    scan = tc.read_json("scan.json")
    if not scan:
        sys.exit("No trader/scan.json. Run: python3 swing.py scan scan")
    out = build_shortlist(scan, tc.read_json("fundamentals.json"), tc.read_json("patterns.json"),
                          tc.read_json("regime.json"), cfg, args.skip_fundamentals, args.skip_patterns,
                          args.ignore_regime, results_blackout(cfg["shortlist"]["results_blackout_days"]),
                          india.known_result_dates(), india.results_season())
    rows_d = india.load_delivery()
    cal, acts, res = ev.market_calendar(horizon_days=cfg["events"]["horizon_days"])[0], ev.load_actions(), india.known_result_dates()
    for pk in out["picks"]:
        pk["delivery"] = india.delivery_summary(pk["symbol"], rows_d) if rows_d else None
        pk["events"] = ev.upcoming(pk["symbol"], pk.get("sector", ""), horizon_days=cfg["events"]["horizon_days"], market=cal, actions=acts, results=res)
    out["generated"] = tc.now_ist().isoformat(timespec="seconds")
    tc.write_json("shortlist.json", out)
    for n in out["notes"]:
        print("NOTE:", n)
    print("Shortlist: %d stock(s)" % len(out["picks"]))
    for i, r in enumerate(out["picks"], 1):
        p = r["pattern"] or {}
        print("%2d. %s (%s) | score %.1f | RS %.0f | quality %.0f | %s %s" % (i, r["symbol"], r["sector"], r["composite"], r["rs_pct"], r["quality"], p.get("pattern", "-"), p.get("state", "")))
        pl = r.get("plan")
        if pl:
            print("    Entry  Rs %.2f  - %s" % (pl["entry"], pl["entry_type"]))
            print("    Stop   Rs %.2f  (-%.1f%%)" % (pl["stop"], pl["risk_pct"]))
            print("    " + " | ".join("%s Rs %.2f (+%.1f%%)" % (t["name"], t["price"], t["gain_pct"]) for t in pl["targets"]))
            extra = []
            if r.get("results_date"):
                extra.append("results %s" % r["results_date"])
            elif r.get("results_date_unknown"):
                extra.append("RESULTS DATE UNKNOWN")
            d = r.get("delivery")
            if d:
                extra.append("delivery %.0f%%%s" % (d["latest_pct"], " (elevated)" if d["elevated"] else ""))
            if extra:
                print("    " + " | ".join(extra))
            soon = ev.near_high(r.get("events") or [], cfg["events"]["near_sessions"])
            for e in soon[:2]:
                print("    EVENT: " + ev.line(e))
        else:
            print("    (no entry/stop levels: pattern check was skipped)")
    print("Wrote", tc.path("shortlist.json"))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    u = sub.add_parser("universe")
    u.add_argument("--file", help="use a Nifty 500 CSV you downloaded yourself")
    sub.add_parser("regime")
    s = sub.add_parser("scan")
    s.add_argument("--limit", type=int, help="only scan the first N symbols (testing)")
    sl = sub.add_parser("shortlist")
    sl.add_argument("--skip-fundamentals", action="store_true")
    sl.add_argument("--skip-patterns", action="store_true")
    sl.add_argument("--ignore-regime", action="store_true")
    args = ap.parse_args(argv)
    cfg = tc.load_config()
    if args.cmd == "universe" and args.file:
        with open(args.file, encoding="utf-8-sig") as f:
            return _save_universe(parse_universe(f.read()))
    return {"universe": cmd_universe, "regime": cmd_regime, "scan": cmd_scan, "shortlist": cmd_shortlist}[args.cmd](args, cfg)


if __name__ == "__main__":
    sys.exit(main())
