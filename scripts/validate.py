#!/usr/bin/env python3
"""Validation gate: did the backtest earn the right to be trusted? (pure functions + report helpers; run via `swing.py backtest validate`)

The backtest prints numbers; this module turns them into a verdict (VALIDATED / NOT_VALIDATED / INSUFFICIENT_DATA) with every check listed,
and writes trader/backtest_verdict.json. The summary page shows that verdict, so an unproven rule set can never look like a proven one.

What a pass means: the TECHNICAL rules (trend template, patterns, exits) had positive expectancy after costs and slippage on data the settings
were not tuned on, stayed positive after a survivorship stress, and Monte-Carlo drawdowns stayed bearable. It does NOT cover fundamentals (no
point-in-time data exists) and does not promise the future. The thresholds below are my judgement for a swing system: change them in
trader/config.json under "validation" if you disagree, but decide BEFORE you look at results.
"""
import datetime
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import trader_common as tc  # noqa: E402

DEFAULTS = {
    "min_trades_overall": 100, "min_trades_oos": 30,
    "min_oos_avg_r": 0.10, "min_oos_profit_factor": 1.3,
    "oos_confidence_z": 1.64,           # out-of-sample avg R minus z standard errors must still be > 0 (1.64 ~ 95% one-sided); 0 switches it off
    "max_oos_drop_vs_is": 0.5,          # out-of-sample avg R must keep at least this share of the in-sample avg R (when in-sample is positive)
    "max_drawdown_pct": 25.0,
    "mc_max_prob_loss_pct": 20.0, "mc_max_p5_drawdown_pct": 30.0,
    "min_years_positive_share": 0.6, "min_trades_per_year": 10,
    "ghost_pct": 5.0, "ghost_r": -1.5,   # survivorship stress: this % of trades are replaced by names that later collapsed/delisted
    "max_age_days": 45,
}


def vcfg(cfg):
    out = dict(DEFAULTS)
    out.update(cfg.get("validation", {}) or {})
    return out


def stress_stats(st, ghost_pct, ghost_r):
    """Expected stats if `ghost_pct`% of trades were instead losers that today's index list no longer contains (never in the data).
    Closed-form from win rate / average win / average loss; returns {avg_R, profit_factor}."""
    n = st.get("trades", 0)
    if not n:
        return {"avg_R": None, "profit_factor": None}
    f = ghost_pct / 100.0
    wr = st["win_rate_pct"] / 100.0
    gain = wr * n * st["avg_win_R"]
    loss = (1 - wr) * n * abs(st["avg_loss_R"])
    avg = (1 - f) * st["avg_R"] + f * ghost_r
    denom = (1 - f) * loss + f * n * abs(ghost_r)
    return {"avg_R": round(avg, 3), "profit_factor": round((1 - f) * gain / denom, 2) if denom else None}


def _chk(name, value, rule, ok):
    return {"name": name, "value": value, "rule": rule, "ok": bool(ok)}


def evaluate(rep, mc, cfg, survivorship):
    """Backtest report + Monte-Carlo result -> verdict dict. `survivorship` = {"point_in_time": bool, "extra_symbols": int, "universe": n}."""
    v = vcfg(cfg)
    ov, ins, oos = rep.get("overall", {}), rep.get("in_sample", {}), rep.get("out_of_sample", {})
    checks = []
    n_all, n_oos = ov.get("trades", 0), oos.get("trades", 0)
    enough = n_all >= v["min_trades_overall"] and n_oos >= v["min_trades_oos"]
    checks.append(_chk("enough trades", "%d overall, %d out-of-sample" % (n_all, n_oos),
                       ">= %d overall and >= %d out-of-sample" % (v["min_trades_overall"], v["min_trades_oos"]), enough))
    if not enough:
        return {"status": "INSUFFICIENT_DATA", "checks": checks, "failed": ["enough trades"],
                "summary": "Too few trades to judge (%d overall, %d out-of-sample). Use a larger universe or longer history; do not trade on this." % (n_all, n_oos)}
    checks.append(_chk("out-of-sample average R (after costs)", oos.get("avg_R"), ">= %.2f" % v["min_oos_avg_r"], (oos.get("avg_R") or -9) >= v["min_oos_avg_r"]))
    z, se = v["oos_confidence_z"], oos.get("r_stderr")
    if z and se is not None:
        low = (oos.get("avg_R") or 0) - z * se
        checks.append(_chk("out-of-sample edge is distinguishable from luck", "avg R %.2f, lower bound %.2f" % (oos.get("avg_R") or 0, low),
                           "avg R - %.2f x std error > 0" % z, low > 0))
    pf = oos.get("profit_factor")
    checks.append(_chk("out-of-sample profit factor", pf, ">= %.1f" % v["min_oos_profit_factor"], pf is None or pf >= v["min_oos_profit_factor"]))
    if (ins.get("avg_R") or 0) > 0:
        keep = (oos.get("avg_R") or 0) / ins["avg_R"]
        checks.append(_chk("out-of-sample keeps in-sample edge", "%.0f%% of in-sample avg R" % (keep * 100),
                           ">= %.0f%%" % (v["max_oos_drop_vs_is"] * 100), keep >= v["max_oos_drop_vs_is"]))
    eq = rep.get("equity", {})
    if eq:
        checks.append(_chk("max drawdown", "%.1f%%" % eq["max_drawdown_pct"], "within -%.0f%%" % v["max_drawdown_pct"], eq["max_drawdown_pct"] >= -v["max_drawdown_pct"]))
    years = {y: s for y, s in rep.get("by_year", {}).items() if s.get("trades", 0) >= v["min_trades_per_year"]}
    if len(years) >= 3:
        pos = sum(1 for s in years.values() if s["avg_R"] > 0)
        checks.append(_chk("profitable years", "%d of %d" % (pos, len(years)), ">= %.0f%% of years (with >= %d trades)" % (v["min_years_positive_share"] * 100, v["min_trades_per_year"]),
                           pos / len(years) >= v["min_years_positive_share"]))
    if mc and mc.get("paths"):
        checks.append(_chk("Monte-Carlo chance of losing money", "%.1f%%" % mc["prob_losing_money_pct"], "<= %.0f%%" % v["mc_max_prob_loss_pct"], mc["prob_losing_money_pct"] <= v["mc_max_prob_loss_pct"]))
        checks.append(_chk("Monte-Carlo bad-case drawdown (p5)", "%.1f%%" % mc["max_drawdown_pct"]["bad_case_p5"], "within -%.0f%%" % v["mc_max_p5_drawdown_pct"],
                           mc["max_drawdown_pct"]["bad_case_p5"] >= -v["mc_max_p5_drawdown_pct"]))
    s = stress_stats(oos, v["ghost_pct"], v["ghost_r"])
    checks.append(_chk("survivorship stress (out-of-sample avg R)", s["avg_R"],
                       "> 0 if %.0f%% of trades were collapsed names at %.1fR" % (v["ghost_pct"], v["ghost_r"]), (s["avg_R"] or -9) > 0))
    failed = [c["name"] for c in checks if not c["ok"]]
    pit = survivorship.get("point_in_time")
    note = ("Survivorship: %s." % ("point-in-time membership file used" if pit else "NOT corrected (today's index members only); only the stress test above covers it"))
    bh, eq = rep.get("benchmark_buy_hold"), rep.get("equity")
    if bh and eq:
        note += " Context: strategy CAGR %.1f%% (max DD %.1f%%) vs benchmark buy&hold %.1f%% (max DD %.1f%%)." % (
            eq["cagr_pct"], eq["max_drawdown_pct"], bh["cagr_pct"], bh["max_drawdown_pct"])
    if not failed:
        return {"status": "VALIDATED", "checks": checks, "failed": [], "survivorship_note": note,
                "summary": "Technical rules passed every gate (fundamentals are not backtestable). %s" % note}
    return {"status": "NOT_VALIDATED", "checks": checks, "failed": failed, "survivorship_note": note,
            "summary": "Failed: %s. Paper-trade only; do not risk real money on these rules as they stand." % "; ".join(failed)}


def build_verdict(rep, mc, cfg, survivorship, dates):
    verdict = evaluate(rep, mc, cfg, survivorship)
    verdict.update({"generated": tc.now_ist().isoformat(timespec="seconds"),
                    "data_from": dates[0] if dates else None, "data_to": dates[-1] if dates else None,
                    "oos_starts": rep.get("oos_starts"), "universe": survivorship.get("universe"),
                    "point_in_time": bool(survivorship.get("point_in_time")), "extra_symbols": survivorship.get("extra_symbols", 0),
                    "data_source_stats": {k: v for k, v in tc.SOURCE_STATS.items() if k != "last_mcp_error"}})
    return verdict


def status_line(verdict, cfg, today=None):
    """One honest sentence for the summary page: (text, tone)."""
    if not verdict:
        return "RULES NOT VALIDATED: the backtest has not been run. Run `swing.py backtest validate` before risking real money (paper-trade meanwhile).", "warn"
    today = today or tc.now_ist().date()
    try:
        age = (today - datetime.date.fromisoformat(verdict["generated"][:10])).days
    except (KeyError, ValueError):
        age = 9999
    st = verdict.get("status")
    if st == "VALIDATED":
        if age > vcfg(cfg)["max_age_days"]:
            return "Rules were validated %d days ago: re-run `swing.py backtest validate` (markets change). %s" % (age, verdict.get("survivorship_note", "")), "warn"
        return "Rules passed the backtest gates (%s to %s). %s Technical half only." % (verdict.get("data_from"), verdict.get("data_to"), verdict.get("survivorship_note", "")), "good"
    if st == "INSUFFICIENT_DATA":
        return "RULES NOT VALIDATED: %s" % verdict.get("summary", ""), "warn"
    return "RULES FAILED VALIDATION (%s). Treat every pick as an experiment: paper-trade only." % "; ".join(verdict.get("failed", [])), "bad"


def print_verdict(verdict):
    print("\n=== VALIDATION: %s ===" % verdict["status"])
    for c in verdict["checks"]:
        print("  [%s] %-46s %-28s (rule: %s)" % ("PASS" if c["ok"] else "FAIL", c["name"], c["value"], c["rule"]))
    print("\n" + verdict["summary"])
