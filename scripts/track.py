#!/usr/bin/env python3
"""Recommendation tracker = the forward paper-trade: every shortlist pick is logged, then followed on daily bars until it resolves.

  python3 swing.py track log              # record today's shortlist picks (entry, stop, targets, score, simulated win chance) in trader/recommendations.csv
  python3 swing.py track update           # advance every open record with the newest daily bars (trigger, stop, T1/T2/T3, time exit)
  python3 swing.py track report [--month 2026-11]   # hit rates, average R, MAE/MFE, calibration of the win chance, forward-test readiness

How a record is followed (all on daily bars, conservative):
  setup picks     trigger when the day's high reaches the entry; filled at the entry (or the open if it gapped above), plus slippage
  other picks     filled at the next session's open
  not filled      skipped if the fill is more than `alerts.extended_pct` above the entry (no chasing), expired after `track.pending_days` sessions,
                  invalidated if the stop is hit before a trigger
  once filled     exit at the stop (or the open if it gapped below), at T3, or at the close of day `backtest.hold_days`; if a bar touches both the
                  stop and a target the STOP counts first. R is net of the round-trip cost assumption.
This follows the written plan (fixed stop, T1-T3), which is what the page tells you to place. The backtest uses a trailing stop, so numbers differ.
Win = net R above zero, the same definition the time machine's win chance uses. Records are never edited after they close. Not financial advice.
"""
import argparse
import collections
import csv
import datetime
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import trader_common as tc  # noqa: E402

FIELDS = ["id", "rec_date", "symbol", "sector", "pattern", "state", "entry", "stop", "t1", "t2", "t3", "score", "win_chance_pct", "expected_r",
          "risk_verdict", "vetted", "regime", "rules_status", "status", "fill_date", "fill_price", "exit_date", "exit_price", "exit_reason",
          "r", "mae_r", "mfe_r", "days", "t1_hit", "t2_hit", "t3_hit", "last_bar"]
ACTIVE = ("pending", "open")
FILE = "recommendations.csv"
DEFAULTS = {"pending_days": 10, "min_weeks": 8, "min_closed": 20, "calibration_gap_pts": 15, "min_forward_avg_r": 0.10}


def tcfg(cfg):
    out = dict(DEFAULTS)
    out.update(cfg.get("track", {}) or {})
    return out


def load():
    p = tc.path(FILE)
    return tc.read_csv_rows(p) if os.path.exists(p) else []


def save(rows):
    with open(tc.path(FILE), "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def _f(x, default=None):
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


# ---------- log ----------
def log_picks():
    """Append the current shortlist to the record. Returns (added, skipped_duplicates)."""
    sl = tc.read_json("shortlist.json") or {}
    picks = sl.get("picks") or []
    tm = (tc.read_json("timemachine.json") or {}).get("results", {})
    plan_by = {d["symbol"]: d for d in (tc.read_json("risk_plan.json") or {}).get("plan", [])}
    regime = (tc.read_json("regime.json") or {}).get("status", "")
    rules = (tc.read_json("backtest_verdict.json") or {}).get("status", "NOT_RUN")
    rec_date = (sl.get("generated") or tc.now_ist().isoformat())[:10]
    rows = load()
    active = {(r["symbol"], r["pattern"]) for r in rows if r["status"] in ACTIVE}
    have = {r["id"] for r in rows}
    added = dup = 0
    for pk in picks:
        pl, pat = pk.get("plan"), (pk.get("pattern") or {})
        if not pl:
            continue
        rid = "%s|%s|%s" % (pk["symbol"], rec_date, pat.get("pattern", ""))
        if rid in have or (pk["symbol"], pat.get("pattern", "")) in active:
            dup += 1
            continue
        t = {x["name"]: x["price"] for x in pl.get("targets", [])}
        sim = ((tm.get(pk["symbol"]) or {}).get("simulation")) or {}
        rows.append({"id": rid, "rec_date": rec_date, "symbol": pk["symbol"], "sector": pk.get("sector", ""), "pattern": pat.get("pattern", ""),
                     "state": pat.get("state", ""), "entry": pl["entry"], "stop": pl["stop"], "t1": t.get("T1", ""), "t2": t.get("T2", ""), "t3": t.get("T3", ""),
                     "score": pk.get("composite", ""), "win_chance_pct": sim.get("win_chance_pct", ""), "expected_r": sim.get("expected_r", ""),
                     "risk_verdict": (plan_by.get(pk["symbol"]) or {}).get("verdict", ""), "vetted": "yes" if sl.get("fundamentals_checked", True) else "no",
                     "regime": regime, "rules_status": rules, "status": "pending"})
        added += 1
    save(rows)
    return added, dup


# ---------- follow one record ----------
def advance(rec, bars, cfg):
    """Move one record forward using daily bars (oldest first). Mutates and returns rec."""
    tk = tcfg(cfg)
    slip = cfg["backtest"]["slippage_pct_per_side"] / 100.0
    cost = cfg["backtest"]["cost_pct_round_trip"] / 100.0
    ext = cfg["alerts"]["extended_pct"] / 100.0
    hold = cfg["backtest"]["hold_days"]
    entry, stop = _f(rec["entry"]), _f(rec["stop"])
    targets = [_f(rec.get("t1")), _f(rec.get("t2")), _f(rec.get("t3"))]
    if rec["status"] not in ACTIVE or not entry or not stop or entry <= stop:
        if rec["status"] in ACTIVE:
            rec["status"] = "invalid"
        return rec
    after = rec["rec_date"] if rec["status"] == "pending" else (rec.get("last_bar") or rec.get("fill_date") or rec["rec_date"])
    future = [b for b in bars if b["d"] > after]
    fill_idx = None if rec["status"] == "pending" else 0
    fill = _f(rec.get("fill_price"))
    hits = {1: rec.get("t1_hit") == "yes", 2: rec.get("t2_hit") == "yes", 3: rec.get("t3_hit") == "yes"}
    mae, mfe = _f(rec.get("mae_r"), 0.0), _f(rec.get("mfe_r"), 0.0)
    seen_open = 0 if rec["status"] == "pending" else int(_f(rec.get("days"), 0))
    for i, b in enumerate(future):
        if rec["status"] == "pending":
            if i >= tk["pending_days"]:
                rec["status"] = "expired"
                break
            if rec["state"] == "setup":
                if b["h"] < entry:
                    if b["l"] <= stop:
                        rec["status"] = "invalidated"
                        break
                    continue
                px = max(b["o"], entry) * (1 + slip)
            else:
                if i > 0:
                    rec["status"] = "expired"
                    break
                px = b["o"] * (1 + slip)
            if px > entry * (1 + ext) or px <= stop:
                rec["status"] = "missed"
                break
            fill, rec["fill_date"], rec["fill_price"], rec["status"] = px, b["d"], round(px, 6), "open"
            seen_open = 0
            first_bar = True
        else:
            seen_open += 1
            first_bar = False
        risk = fill - stop
        mae = min(mae, (b["l"] - fill) / risk)
        if not first_bar:
            mfe = max(mfe, (b["h"] - fill) / risk)
        exit_px = reason = None
        if b["l"] <= stop:
            exit_px, reason = (b["o"] if b["o"] < stop else stop), "stop"
        elif not first_bar:
            for k, t in enumerate(targets, 1):
                if t and b["h"] >= t:
                    hits[k] = True
            if hits[3] and targets[2]:
                exit_px, reason = max(b["o"], targets[2]) if b["o"] >= targets[2] else targets[2], "t3"
        if exit_px is None and seen_open >= hold:
            exit_px, reason = b["c"], "time"
        rec["last_bar"] = b["d"]
        if exit_px is not None:
            net = exit_px * (1 - slip)
            rec.update(status="closed", exit_date=b["d"], exit_price=round(net, 2), exit_reason=reason, days=seen_open,
                       r=round((net - fill) / risk - fill * cost / risk, 3))
            break
        rec["days"] = seen_open
    for k in (1, 2, 3):
        rec["t%d_hit" % k] = "yes" if hits[k] else ("no" if rec["status"] in ("closed",) else rec.get("t%d_hit" % k, ""))
    rec["mae_r"], rec["mfe_r"] = round(mae, 3), round(mfe, 3)
    return rec


def update_all(cfg, bars_for=None):
    bars_for = bars_for or (lambda s: tc.yahoo_daily(s, rng="1y", cache_hours=3))
    rows, changed, errors = load(), 0, []
    for r in rows:
        if r["status"] not in ACTIVE:
            continue
        before = (r["status"], r.get("days"))
        try:
            advance(r, bars_for(r["symbol"]), cfg)
        except Exception as e:  # noqa: BLE001 - one bad symbol must not stop the rest
            errors.append("%s: %s" % (r["symbol"], str(e)[:80]))
            continue
        changed += (r["status"], r.get("days")) != before
    save(rows)
    return changed, errors


# ---------- report ----------
def _stats(rs):
    n = len(rs)
    if not n:
        return {"n": 0}
    w = [x for x in rs if x > 0]
    l = [x for x in rs if x <= 0]
    return {"n": n, "win_pct": round(100.0 * len(w) / n, 1), "avg_r": round(sum(rs) / n, 3), "total_r": round(sum(rs), 2),
            "profit_factor": round(sum(w) / -sum(l), 2) if l and sum(l) else None}


def build_report(rows, cfg, today=None):
    tk = tcfg(cfg)
    today = today or tc.now_ist().date()
    closed = [r for r in rows if r["status"] == "closed" and _f(r.get("r")) is not None]
    rs = [_f(r["r"]) for r in closed]
    filled = [r for r in rows if r["status"] in ("open", "closed")]
    rep = {"generated": tc.now_ist().isoformat(timespec="seconds"), "records": len(rows),
           "by_status": dict(collections.Counter(r["status"] for r in rows)), "overall": _stats(rs)}
    n = len(closed)
    if n:
        rep["hit_rates_pct"] = {"T1": round(100.0 * sum(r["t1_hit"] == "yes" for r in closed) / n, 1),
                                "T2": round(100.0 * sum(r["t2_hit"] == "yes" for r in closed) / n, 1),
                                "T3": round(100.0 * sum(r["t3_hit"] == "yes" for r in closed) / n, 1),
                                "stop": round(100.0 * sum(r["exit_reason"] == "stop" for r in closed) / n, 1),
                                "time_exit": round(100.0 * sum(r["exit_reason"] == "time" for r in closed) / n, 1)}
        rep["avg_days_held"] = round(sum(_f(r["days"], 0) for r in closed) / n, 1)
        rep["avg_mae_r"] = round(sum(_f(r["mae_r"], 0) for r in closed) / n, 2)
        rep["avg_mfe_r"] = round(sum(_f(r["mfe_r"], 0) for r in closed) / n, 2)
        rep["avg_win_r"] = round(sum(x for x in rs if x > 0) / max(1, sum(1 for x in rs if x > 0)), 2)
        rep["avg_loss_r"] = round(sum(x for x in rs if x <= 0) / max(1, sum(1 for x in rs if x <= 0)), 2)
    if rows:
        rep["fill_rate_pct"] = round(100.0 * len(filled) / len(rows), 1)
    for name, key in (("by_pattern", lambda r: r["pattern"]), ("by_regime", lambda r: r["regime"]), ("by_verdict", lambda r: r["risk_verdict"] or "?"),
                      ("by_month", lambda r: (r.get("exit_date") or "")[:7])):
        g = collections.defaultdict(list)
        for r in closed:
            g[key(r)].append(_f(r["r"]))
        rep[name] = {k: _stats(v) for k, v in sorted(g.items())}
    # calibration: does a stated 60% win chance win about 60% of the time?
    cal = []
    for lo, hi in ((0, 40), (40, 55), (55, 70), (70, 101)):
        b = [r for r in closed if _f(r.get("win_chance_pct")) is not None and lo <= _f(r["win_chance_pct"]) < hi]
        if b:
            pred = sum(_f(r["win_chance_pct"]) for r in b) / len(b)
            act = 100.0 * sum(1 for r in b if _f(r["r"]) > 0) / len(b)
            cal.append({"bucket": "%d-%d%%" % (lo, min(hi, 100)), "n": len(b), "predicted_pct": round(pred, 1), "actual_pct": round(act, 1),
                        "gap_pts": round(act - pred, 1), "reliable": len(b) >= 10})
    rep["calibration"] = cal
    first = min((r["rec_date"] for r in rows), default=None)
    weeks = ((today - datetime.date.fromisoformat(first)).days / 7.0) if first else 0.0
    rep["forward_test"] = readiness(rep, weeks, n, tk)
    return rep


def readiness(rep, weeks, n_closed, tk):
    """Verdict on the paper-trade: NOT_ENOUGH_DATA / ACCEPTABLE / POOR."""
    base = {"weeks": round(weeks, 1), "closed": n_closed, "need_weeks": tk["min_weeks"], "need_closed": tk["min_closed"]}
    if weeks < tk["min_weeks"] or n_closed < tk["min_closed"]:
        base.update(status="NOT_ENOUGH_DATA", text="Keep paper-trading: %.0f of %d weeks and %d of %d closed trades so far." % (
            weeks, tk["min_weeks"], n_closed, tk["min_closed"]))
        return base
    avg = rep["overall"]["avg_r"]
    gaps = [c["gap_pts"] for c in rep["calibration"] if c["reliable"]]
    bad_cal = [g for g in gaps if g < -tk["calibration_gap_pts"]]
    problems = []
    if avg < tk["min_forward_avg_r"]:
        problems.append("average R %.2f is below %.2f" % (avg, tk["min_forward_avg_r"]))
    if bad_cal:
        problems.append("win chance overstated by %.0f points in a bucket" % -min(bad_cal))
    if problems:
        base.update(status="POOR", text="Forward test is poor: %s. Do not scale up to real money." % "; ".join(problems))
    else:
        base.update(status="ACCEPTABLE", text="Forward test acceptable over %.0f weeks and %d trades (avg R %.2f). If the backtest also passed, a small real position size is reasonable; "
                    "this is evidence, not a guarantee." % (weeks, n_closed, avg))
    return base


def status_line(rep):
    """(text, tone) for the summary page."""
    if not rep or not rep.get("records"):
        return "Forward paper-test: not started (picks are logged automatically by `swing.py weekly`).", "warn"
    ft = rep["forward_test"]
    tone = {"ACCEPTABLE": "good", "POOR": "bad"}.get(ft["status"], "warn")
    o = rep["overall"]
    extra = (" Closed %d: win %.0f%%, avg R %.2f." % (o["n"], o["win_pct"], o["avg_r"])) if o.get("n") else ""
    return "Forward paper-test: %s%s" % (ft["text"], extra), tone


def print_report(rep):
    print("Recommendations: %d  %s  fill rate %s%%" % (rep["records"], rep["by_status"], rep.get("fill_rate_pct")))
    print("Closed trades:", rep["overall"])
    for k in ("hit_rates_pct", "avg_days_held", "avg_win_r", "avg_loss_r", "avg_mae_r", "avg_mfe_r"):
        if k in rep:
            print("  %-16s %s" % (k, rep[k]))
    for name in ("by_pattern", "by_regime", "by_verdict", "by_month"):
        if rep.get(name):
            print("\n" + name)
            for k, v in rep[name].items():
                print("  %-16s %s" % (k, v))
    if rep["calibration"]:
        print("\nWin chance calibration (stated vs actual):")
        for c in rep["calibration"]:
            print("  %-8s n=%-3d stated %5.1f%%  actual %5.1f%%  gap %+.1f pts%s" % (c["bucket"], c["n"], c["predicted_pct"], c["actual_pct"], c["gap_pts"],
                                                                            "" if c["reliable"] else "  (n < 10: not reliable)"))
    print("\nForward test: %s - %s" % (rep["forward_test"]["status"], rep["forward_test"]["text"]))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("log")
    sub.add_parser("update")
    sub.add_parser("report").add_argument("--month")
    args = ap.parse_args(argv)
    cfg = tc.load_config()
    if args.cmd == "log":
        added, dup = log_picks()
        print("Logged %d new pick(s); %d already tracked." % (added, dup))
    elif args.cmd == "update":
        changed, errors = update_all(cfg)
        print("Updated records: %d changed." % changed)
        for e in errors:
            print("  could not update", e)
        return 1 if errors and not changed else 0
    else:
        rows = load()
        if args.month:
            rows = [r for r in rows if (r.get("exit_date") or r["rec_date"]).startswith(args.month)]
        rep = build_report(rows if args.month else load(), cfg)
        tc.write_json("track_report.json", rep)
        print_report(rep)
    return 0


if __name__ == "__main__":
    sys.exit(main())
