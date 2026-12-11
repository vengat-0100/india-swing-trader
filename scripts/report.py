#!/usr/bin/env python3
"""Build the end-of-run summary page: what the run did, what to buy and when, what to do with holdings, when to sell.

  python3 swing.py report        # rebuild trader/report.html and trader/report.md from the latest files

Reads whatever exists in trader/: run_log.json, regime.json, scan.json, shortlist.json, risk_plan.json, monitor.json, alerts.json,
news.json, insider.json, portfolio.json. Missing pieces are shown as 'not run', never silently dropped. Not financial advice.
"""
import argparse
import datetime
import html
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import trader_common as tc  # noqa: E402
import exits  # noqa: E402
import events as ev  # noqa: E402
from india import inr  # noqa: E402


def _clean(text):
    """Strip angle brackets from third-party text so it can never be read as markup in any viewer."""
    return str(text).replace("<", "").replace(">", "")


def _j(name, default=None):
    return tc.read_json(name, default)


def sell_plan(plan, cfg):
    """One-paragraph 'when to sell' for a planned trade under the active exit policy."""
    pname, pol = exits.get_policy(cfg)
    ex = cfg["backtest"]
    risk = plan["entry"] - plan["stop"]
    bits = ["Exit everything if it closes at/below the stop (Rs %.2f); a gap below fills at the open." % plan["stop"]]
    for r, f in pol["partials"]:
        bits.append("Sell %.0f%% at +%gR (Rs %.2f)." % (100 * f, r, plan["entry"] + r * risk))
    if pol["breakeven_r"] is not None:
        bits.append("After a close at +%gR move the stop up to your entry price." % pol["breakeven_r"])
    bits.append("Otherwise trail the stop at %.1f x ATR below the highest close (raise it after each close, never lower it)." % ex["trail_atr"])
    bits.append("Time exit: close of session %d (about %s)." % (ex["hold_days"], exits.add_sessions(tc.now_ist().date(), 1 + ex["hold_days"]).isoformat()))
    return " ".join(bits), pname


PATTERN_WORDS = {"base_breakout": "breaking out of a base", "vcp": "price swings tightening before a breakout", "pullback": "a dip to its moving average inside an uptrend",
                 "high_tight_flag": "a pause after a sharp run-up", "cup_with_handle": "a cup-with-handle base", "double_bottom": "a double-bottom base"}


def _fund_strengths(fres, n=3):
    """The strongest passed fundamental rules in plain words, e.g. 'ROCE 28%'."""
    out = []
    for r in sorted((fres or {}).get("rules", []), key=lambda r: -r["points"]):
        if not r["pass"] or r["value"] is None:
            continue
        lbl, v = r["rule"], r["value"]
        if lbl.startswith("ROCE"):
            out.append("ROCE %.0f%%" % v)
        elif lbl.startswith("ROE"):
            out.append("ROE %.0f%%" % v)
        elif lbl.startswith("Debt/equity"):
            out.append("debt/equity %.1f" % v)
        elif lbl.startswith("3y profit"):
            out.append("profit growing %.0f%% a year" % v)
        elif lbl.startswith("3y sales") or lbl.startswith("3y revenue"):
            out.append("sales growing %.0f%% a year" % v)
        elif lbl.startswith("Cash from operations"):
            out.append("cash flow %.1fx profit" % v)
        elif lbl.startswith("Piotroski"):
            out.append("Piotroski %.0f/9" % v)
        elif lbl.startswith("Latest quarter"):
            out.append("latest quarter sales and profit both up")
        elif lbl.startswith("Gross NPA"):
            out.append("gross NPA %.1f%%" % v)
        if len(out) >= n:
            break
    return out


def why_buy(pk, fres):
    pat = pk.get("pattern") or {}
    bits = []
    if pk.get("rs_pct") is not None:
        bits.append("outperforming %.0f%% of stocks over the past year" % pk["rs_pct"])
    word = PATTERN_WORDS.get(pat.get("pattern"), pat.get("pattern", ""))
    if word:
        bits.append("chart shows %s (%s)" % (word, "triggering now" if pat.get("state") in ("triggered", "triggered_recent") else "about to trigger"))
    st = _fund_strengths(fres)
    if st:
        bits.append("business strength: " + ", ".join(st))
    if pk.get("quality"):
        bits.append("quality score %.0f/100" % pk["quality"])
    dv = pk.get("delivery")
    if dv and dv.get("elevated"):
        bits.append("strong delivery buying (%.0f%%)" % dv["latest_pct"])
    if not bits:
        return "Passed every screen."
    text = "; ".join(bits)
    return text[0].upper() + text[1:] + "."


STATE_WORDS = {"setup": "about to trigger", "triggered": "triggering now", "triggered_recent": "triggering now"}

# What a failed non-core step means for the reader, so the warning is on the first screen and not only in the run log.
FAILED_STEP_MEANING = {
    "results dates": "Upcoming results dates were not checked: confirm each company's board-meeting date on NSE before buying.",
    "holidays": "The NSE holiday list did not load: the time-exit dates are estimates.",
    "fundamentals fetch": "Fundamentals were not refreshed: the business checks use older numbers.",
    "news": "News was not checked: read recent headlines for each pick before buying.",
    "deals": "Bulk and block deals were not checked.",
    "insider check": "Bulk and block deals were not checked against the picks.",
    "delivery": "Delivery (genuine buying) data was not checked.",
    "time machine": "Win chances were not computed.",
    "risk plan": "Position sizes were not computed: do not buy until the risk plan runs.",
    "funds": "Your funds were not refreshed: cash and deployable amounts may be out of date.",
    "monitor": "Your holdings were not checked today: review stops yourself.",
}


def _short_events(events, limit=4):
    return [ev.line(e) for e in events if e["severity"] in ("high", "medium") and e["type"] != "fo_expiry"][:limit] + \
           [ev.line(e) for e in events if e["type"] == "fo_expiry"][:1]


def fresh_status(cfg):
    import freshness
    return freshness.check()["status"]


def build_data():
    cfg = tc.load_config()
    log = _j("run_log.json") or {}
    regime, scan, sl = _j("regime.json"), _j("scan.json"), _j("shortlist.json")
    rp, mon = _j("risk_plan.json"), _j("monitor.json")
    news = (_j("news.json") or {}).get("results", {})
    fund_res = (_j("fundamentals.json") or {}).get("results", {})
    tmres = (_j("timemachine.json") or {}).get("results", {})
    funds = _j("funds.json")
    cal, pending = ev.market_calendar(horizon_days=CAL_DAYS)
    ins = (_j("insider.json") or {}).get("results", {})
    plan_by = {d["symbol"]: d for d in (rp or {}).get("plan", [])}
    buys, blocked = [], []
    for pk in (sl or {}).get("picks", []):
        pl = pk.get("plan")
        if not pl:
            continue
        sp, pname = sell_plan(pl, cfg)
        d = plan_by.get(pk["symbol"])
        flags = []
        if pk.get("results_date") and not any(e["type"] == "results" for e in pk.get("events") or []):
            flags.append("Results on %s" % pk["results_date"])
        if pk.get("results_date_unknown"):
            flags.append("RESULTS DATE UNKNOWN (results season): confirm before buying")
        for f in pk.get("fundamental_flags", []):
            flags.append(f)
        for h in (news.get(pk["symbol"], {}).get("flagged") or [])[:2]:
            flags.append("News: " + _clean(h["title"])[:100])
        for f in ins.get(pk["symbol"], {}).get("flags", []):
            flags.append(f)
        dv = pk.get("delivery")
        if dv:
            flags.append("Delivery %.0f%% latest%s" % (dv["latest_pct"], " (above its recent average)" if dv["elevated"] else ""))
        tm = tmres.get(pk["symbol"])
        sim = (tm or {}).get("simulation") or {}
        row = {"win": sim.get("win_chance_pct") if sim.get("paths") else None, "exp_r": sim.get("expected_r") if sim.get("paths") else None, "win_drift": ((tm or {}).get("with_past_drift") or {}).get("win_chance_pct"),
               "why": why_buy(pk, fund_res.get(pk["symbol"])), "tm": tm, "events": _short_events(pk.get("events") or []),
               "symbol": pk["symbol"], "sector": pk["sector"], "pattern": (pk.get("pattern") or {}).get("pattern", ""),
               "state": (pk.get("pattern") or {}).get("state", ""), "score": pk["composite"], "plan": pl, "sell_plan": sp, "flags": flags,
               "verdict": d["verdict"] if d else "NOT SIZED", "shares": d["shares"] if d else None,
               "position": d.get("position_value") if d else None, "risk_rs": d.get("risk_rs") if d else None,
               "reasons": (d or {}).get("reasons", []), "warnings": (d or {}).get("warnings", [])}
        (blocked if row["verdict"] == "NO-GO" else buys).append(row)
    notes = list((sl or {}).get("notes", []))
    plog = _j("personal_run_log.json") or {}
    steps = log.get("steps", []) + [dict(x, personal=True) for x in plog.get("steps", [])]
    vetted = (sl or {}).get("fundamentals_checked", True)
    status = (regime or {}).get("status", "unknown")
    core = {"universe", "regime", "scan", "patterns", "shortlist"}
    broken = [x["name"] for x in steps if x["status"].startswith(("FAILED", "blocked")) and x["name"] in core]
    if broken:
        verdict, tone = ("RUN INCOMPLETE (%s did not finish): do not act on this page. Run `python3 swing.py doctor` to see which data source is failing."
                         % ", ".join(broken)), "bad"
    elif fresh_status(cfg) == "VERY_STALE":
        verdict, tone = "DATA IS STALE (3+ sessions old): do not act on this page until the data feeds are fixed. Run `python3 swing.py freshness` and `doctor`.", "bad"
    elif not sl:
        verdict, tone = "No shortlist yet. Run the weekly routine to build one.", "warn"
    elif not (sl.get("picks")):
        verdict, tone = ((notes[0] if notes else "No stock passes the screens right now. Nothing to buy."), "warn")
    elif not vetted:
        verdict, tone = "WATCHLIST ONLY: the fundamentals check was not run, so none of these is cleared to buy.", "warn"
    elif status == "risk-off":
        verdict, tone = "NO NEW BUYS: the market is risk-off.", "bad"
    elif not buys:
        verdict, tone = "Candidates exist but none is tradable today under your risk rules (see below).", "warn"
    else:
        verdict, tone = "%d candidate(s) cleared every check." % len(buys), "good"
    failed_steps = [(x["name"], FAILED_STEP_MEANING.get(x["name"], "This step failed, so its checks are missing from this page."))
                    for x in steps if x["status"].startswith(("FAILED", "blocked")) and x["name"] not in core]
    if tone == "good" and failed_steps:     # do not claim "every check" when some checks never ran
        verdict = "%d candidate(s) passed every check that ran, but %d step(s) failed: read the warnings before buying." % (len(buys), len(failed_steps))
        tone = "warn"
    holdings = (mon or {}).get("positions", [])
    todo = []           # (kind, sentence for report.md, columns for the dashboard table)
    for h in holdings:
        a = h.get("action")
        if a in ("EXIT", "SELL_PARTIAL"):
            todo.append(("SELL", "%s: %s" % (h["symbol"], h["todo"]), {"sym": h["symbol"], "what": h["todo"]}))
    for h in holdings:
        if h.get("action") in ("REDUCE_REVIEW", "PREPARE_EXIT", "REVIEW", "CHECK"):
            todo.append(("REVIEW", "%s: %s" % (h["symbol"], h["todo"]), {"sym": h["symbol"], "what": h["todo"]}))
    for h in holdings:
        if h.get("action") == "HOLD" and "Raise" in h.get("todo", ""):
            todo.append(("STOP", "%s: %s" % (h["symbol"], h["todo"]), {"sym": h["symbol"], "what": h["todo"]}))
    buys_allowed = bool(tone == "good" or (sl and sl.get("picks") and vetted and status != "risk-off"))
    if buys_allowed:
        for b in buys:
            if b["verdict"] in ("GO", "REDUCE") and b["shares"]:
                p = b["plan"]
                when = ("only if it trades above Rs %.2f (use a trigger/stop-limit buy)" % p["entry"] if b["state"] == "setup"
                        else "near Rs %.2f at the next open (skip if it gaps well above)" % p["entry"])
                trigger = b["state"] == "setup"
                n = b["shares"]
                todo.append(("BUY", "%s: buy %d share%s %s; right after the fill place a stop at Rs %.2f." % (b["symbol"], n, "" if n == 1 else "s", when, p["stop"]),
                             {"sym": b["symbol"], "price": p["entry"], "stop": p["stop"],
                              "what": "Buy %d share%s %s" % (n, "" if n == 1 else "s", "if it trades above" if trigger else "at the next open"),
                              "how": "trigger / stop-limit order" if trigger else "skip if it gaps well above",
                              "targets": [t["price"] for t in p["targets"][:3]]}))
    import validate
    import freshness
    import fundamentals as fnd
    import track
    rules_text, rules_tone = validate.status_line(_j("backtest_verdict.json"), cfg)
    fresh = freshness.check()
    fwd_text, fwd_tone = track.status_line(_j("track_report.json"))
    fs = fnd.status(cfg)
    notes_extra = []
    if fresh["status"] in ("STALE", "VERY_STALE"):
        notes_extra.append(("bad" if fresh["status"] == "VERY_STALE" else "warn", fresh["text"]))
    if fs["status"] in ("STALE", "OK") and fs.get("exists"):
        if fs["status"] == "STALE":
            notes_extra.append(("warn", fs["text"]))
    notes_extra.append((fwd_tone, fwd_text))
    positions = _positions(holdings)
    picks = [b for b in buys if b["verdict"] in ("GO", "REDUCE") and b["shares"]]
    reg = tc.profiles()
    pid = tc.active_profile()
    pname = next((p["name"] for p in (reg or {}).get("profiles", []) if p["id"] == pid), None)
    return {"profile": pname, "last_run": max(filter(None, [log.get("finished"), plog.get("finished")]), default=None),
            "positions": positions, "news": _news_items(news, positions, picks), "stock_cal": _stock_calendar(positions, picks),
            "rules_text": rules_text, "rules_tone": rules_tone, "extra_notes": notes_extra, "fresh": fresh,
            "generated": tc.now_ist().strftime("%a %d %b %Y, %H:%M IST"), "mode": log.get("mode", "report only"), "verdict": verdict, "tone": tone,
            "regime": regime, "breadth": (scan or {}).get("breadth_above_200dma_pct"), "buys": buys, "blocked": blocked, "notes": notes,
            "holdings": holdings, "todo": todo, "steps": steps, "failed_steps": failed_steps, "policy": cfg["exit"]["policy"], "alerts": (_j("alerts.json") or {}).get("alerts", []),
            "capital": ((rp or {}).get("portfolio") or {}).get("capital"), "excluded": (scan or {}).get("excluded", []),
            "scan_generated": (scan or {}).get("generated"), "funds": funds, "calendar": cal, "pending_events": pending,
            "buys_allowed": buys_allowed, "min_win": cfg["timemachine"]["min_win_chance_pct"]}


CAL_DAYS = 60
URGENCY = {"EXIT": 0, "SELL_PARTIAL": 1, "REDUCE_REVIEW": 2, "PREPARE_EXIT": 3, "REVIEW": 4, "CHECK": 5, "HOLD": 6}


def cached_bars(sym):
    """Daily bars already in the price cache (never a download: the page must open instantly). [] when there are none."""
    for rng in ("2y", "1y", "5y"):
        b = (_j(tc._cache_file(sym, rng)) or {}).get("bars")
        if b:
            return b
    return []


def _positions(reviews):
    """Every holding in the ledger, merged with today's monitor review, most urgent first. A holding typed in a minute ago has no
    review yet: it still shows, valued at the last cached close."""
    by = {r["symbol"]: r for r in reviews}
    out = []
    held = list((_j("portfolio.json") or {}).get("positions", []))
    known = {p["symbol"] for p in held}
    held += [{"symbol": r["symbol"], "shares": r.get("shares") or 0, "entry": r.get("entry") or r.get("last_close") or 0, "stop": r.get("trailing_stop")}
             for r in reviews if r["symbol"] not in known]               # reviewed by monitor but not in this ledger: still shown
    for p in held:
        r = by.get(p["symbol"], {})
        bars = cached_bars(p["symbol"]) if not r.get("last_close") else []
        last = r.get("last_close") or (bars[-1]["c"] if bars else None)
        cost = p["entry"] * p["shares"]
        if not p["entry"]:
            last = None
        row = {"symbol": p["symbol"], "shares": p["shares"], "entry": p["entry"], "entry_date": p.get("entry_date", ""),
               "stop": r.get("trailing_stop") or p.get("stop_now") or p.get("stop"), "sector": p.get("sector", ""),
               "action": r.get("action", "CHECK" if not r else "HOLD"), "todo": r.get("todo", "Not reviewed yet: the next run checks it."),
               "flags": r.get("flags", []), "events": r.get("events", []), "next_levels": r.get("next_levels"), "last": last, "cost": cost,
               "value": last * p["shares"] if last else None, "pnl": (last - p["entry"]) * p["shares"] if last else None,
               "pnl_pct": (last / p["entry"] - 1) * 100 if last else None, "targets": [t["price"] for t in (p.get("targets") or [])][:3]}
        out.append(row)
    out.sort(key=lambda x: URGENCY.get(x["action"], 9))
    return out


def _safe_link(url):
    return url if isinstance(url, str) and url.startswith(("https://", "http://")) else ""


def _news_items(news, positions, picks, per_stock=2):
    """Headlines for what you hold, then what you are about to buy: risk-flagged ones first, at most two per stock."""
    out, seen = [], set()
    for sym, kind in [(p["symbol"], "holding") for p in positions] + [(b["symbol"], "buy") for b in picks]:
        if sym in seen:
            continue
        seen.add(sym)
        r = news.get(sym) or {}
        flagged = r.get("flagged") or []
        rest = [h for h in r.get("headlines") or [] if h.get("title") not in {f.get("title") for f in flagged}]
        for h in (flagged + rest)[:per_stock]:
            out.append({"symbol": sym, "kind": kind, "title": _clean(h.get("title", ""))[:160], "link": _safe_link(h.get("link")),
                        "date": h.get("date", ""), "source": _clean(h.get("source", "")), "risk": h in flagged})
    return out


def _stock_calendar(positions, picks):
    """Results dates and corporate actions for every holding and buy, plus each holding's time-exit date."""
    out = []
    for sym, kind in [(p["symbol"], "holding") for p in positions] + [(b["symbol"], "buy") for b in picks]:
        try:
            evs = ev.upcoming(sym, market=[], horizon_days=CAL_DAYS)
        except Exception:  # noqa: BLE001 - a broken event file must not take the page down
            evs = []
        out += [{"date": e["date"], "days": e["days"], "name": "%s: %s" % (sym, e["name"]), "status": e.get("status", ""), "kind": kind} for e in evs]
    today = tc.now_ist().date()
    for p in positions:
        t = (p.get("next_levels") or {}).get("time_exit_about")
        if t:
            try:
                days = (datetime.date.fromisoformat(t) - today).days
            except ValueError:
                continue
            out.append({"date": t, "days": days, "name": "%s: time exit (sell what is left at the close)" % p["symbol"], "status": "", "kind": "holding"})
    return out


CAVEATS = ["Research support, not investment advice. You decide and carry the risk.",
           "Check the Rules status line above: rules count as proven only after `swing.py backtest validate` passes on real data. Targets are reference levels, the tested exit is a trailing stop.",
           "Data comes from unofficial feeds (Yahoo Finance, NSE, Google News): check anything that looks wrong.",
           "Stops do not protect against overnight gaps. Check circuit limits and ASM/GSM status on NSE before ordering.",
           "Win chance comes from replaying the trade thousands of times on the stock's own past moves with its past trend removed: it is odds, not a promise, and assumes you are filled at the entry price.",
           "Event dates marked expected or pending (Union Budget, elections) are not officially confirmed: check them. F&O expiry is computed from the NSE rule.",
           "Nothing here places orders."]


def _tm_line(tm):
    sim = (tm or {}).get("simulation") or {}
    if not sim.get("paths"):
        return None
    drift = (tm.get("with_past_drift") or {}).get("win_chance_pct")
    return ("Win chance %.0f%% cautious (no further trend assumed), %s%% if its past trend repeats (trade replayed %s times) | reach T1 %.0f%% / T2 %.0f%% / T3 %.0f%% | "
            "stopped out %.0f%% | expected %+.2fR | bad case %.1fR" % (sim["win_chance_pct"], ("%.0f" % drift) if drift is not None else "?", inr(sim["paths"]),
                                                                    sim["reach_t1_pct"], sim["reach_t2_pct"], sim["reach_t3_pct"], sim["stopped_out_pct"],
                                                                    sim["expected_r"], sim["bad_case_r"]))


def _wc(tm):
    """Short win-chance text for the plain list: cautious figure first, optimistic figure second."""
    sim = (tm or {}).get("simulation") or {}
    if not sim.get("paths"):
        return "not computed"
    drift = (tm.get("with_past_drift") or {}).get("win_chance_pct")
    return "%.0f%% cautious" % sim["win_chance_pct"] + (", %.0f%% if its past trend repeats" % drift if drift is not None else "")


def _history_line(tm):
    out = []
    h = (tm or {}).get("own_history") or {}
    if "win_pct" in h:
        out.append("On this stock this pattern worked %d%% of %d past times (average %+.2fR)." % (h["win_pct"], h["n"], h["avg_r"]))
    b = (tm or {}).get("backtest_record")
    if b:
        out.append("Backtest record of this pattern: %d trades, %d%% winners, average %+.2fR." % (b["trades"], b["win_pct"], b["avg_r"]))
    return " ".join(out)


def _funds_lines(d):
    f = d.get("funds")
    if not f:
        return ["No ledger yet: run `swing.py broker init --capital N --mode paper` so the system can track your money."]
    need = sum(b["position"] or 0 for b in d["buys"] if b["verdict"] in ("GO", "REDUCE"))
    out = ["Account value Rs %s (money put in Rs %s): profit/loss Rs %s (%+.1f%%)" % (inr(f["equity"]), inr(f["money_put_in"]), inr(f["total_pnl"]), f["total_return_pct"]),
           "Invested %.1f%% of the account (Rs %s at cost) | cash Rs %s | can deploy now Rs %s (after a Rs %s reserve)" % (
               f["invested_pct"], inr(f["invested_at_cost"]), inr(f["cash"]), inr(f["deployable"]), inr(f["cash_reserve"])),
           "Open positions Rs %s (%+.1f%%) | closed trades Rs %s after charges | tax to set aside (estimate) Rs %s" % (
               inr(f["unrealised"]), f["unrealised_pct"], inr(f["realised_net_pre_tax"]), inr(f["tax_set_aside_estimate"])),
           "Open risk %.2f%% of the account (room for Rs %s more)" % (f["open_risk_pct"], inr(f["risk_room"]))]
    if need:
        out.append("This buy list needs Rs %s; you can deploy Rs %s%s" % (inr(need), inr(f["deployable"]), "." if need <= f["deployable"] + 1 else ": buy in the order shown until the money runs out."))
    return out


def _cal_lines(d):
    out = ["%s (%s): %s%s" % (e["date"], "today" if e["days"] == 0 else "tomorrow" if e["days"] == 1 else "in %d days" % e["days"], e["name"],
                             " - " + e["status"] if e["status"] in ("expected", "pending") else "") for e in d["calendar"]]
    out += ["Dates not announced yet: %s" % p["name"] for p in d["pending_events"]]
    return out


def render_md(d):
    L = ["# Swing trading report - %s" % d["generated"], "", "**%s**" % d["verdict"], ""] + ["WARNING: %s" % m for _, m in d.get("failed_steps", [])]
    L += ["", "Rules status: %s" % d["rules_text"], ""] + ["Note: %s" % t for _, t in d.get("extra_notes", [])] + [""]
    reg = d["regime"] or {}
    L.append("Market: %s%s" % (reg.get("status", "unknown"), (" | breadth %.0f%% of liquid stocks above 200 DMA" % d["breadth"]) if d["breadth"] is not None else ""))
    L += ["", "## Your funds"] + ["- " + x for x in _funds_lines(d)]
    L += ["", "## Do this now"]
    L += ["%d. [%s] %s" % (i, k, t) for i, (k, t, _) in enumerate(d["todo"], 1)] or ["Nothing to do today."]
    L += ["", "## Coming up (next 30 days)"] + ["- " + x for x in _cal_lines(d)] if (d["calendar"] or d["pending_events"]) else ["", "## Coming up", "- No market-wide events in the next 30 days."]
    L += ["", "## What to buy and when to sell"]
    if not d["buys"]:
        L.append("No tradable candidates.")
    for b in d["buys"]:
        p = b["plan"]
        L += ["", "### %s (%s) - %s, %s - %s" % (b["symbol"], b["sector"], b["pattern"].replace("_", " "), STATE_WORDS.get(b["state"], b["state"]), b["verdict"]),
              "- Why: " + b["why"],
              "- Entry: Rs %.2f - %s" % (p["entry"], p["entry_type"]),
              "- Size: %s | position Rs %s | risk Rs %s" % ("%d shares" % b["shares"] if b["shares"] else "not sized", inr(b["position"]) if b["position"] else "-", inr(b["risk_rs"]) if b["risk_rs"] else "-"),
              "- Stop loss: Rs %.2f (-%.1f%%)" % (p["stop"], p["risk_pct"]),
              "- Targets: " + " | ".join("%s Rs %.2f (+%.1f%%)" % (t["name"], t["price"], t["gain_pct"]) for t in p["targets"])]
        t = _tm_line(b["tm"])
        if t:
            L.append("- Odds: " + t)
        h = _history_line(b["tm"])
        if h:
            L.append("- History: " + h)
        L.append("- When to sell: " + b["sell_plan"])
        L += ["- Event risk: " + e for e in b["events"]] + ["- Check: " + f for f in b["flags"]] + ["- Note: " + r for r in b["reasons"]]
    if d["blocked"]:
        L += ["", "### Not tradable today"] + ["- %s: %s" % (b["symbol"], "; ".join(b["reasons"]) or b["verdict"]) for b in d["blocked"]]
    L += ["", "## Your holdings (exit policy: %s)" % d["policy"]]
    if not d["holdings"]:
        L.append("No open positions.")
    for h in d["holdings"]:
        L.append("- %s: %s. %s" % (h["symbol"], h["action"], h.get("todo", "")))
        L += ["    ! " + f for f in h.get("flags", [])]
        L += ["    event: " + x for x in _short_events(h.get("events") or [], 3)]
    L += ["", "## What this run did"]
    L += ["- %s: %s (%.0fs)" % (s["name"], s["status"], s.get("seconds", 0)) for s in d["steps"]] or ["- report only"]
    for n in d["notes"]:
        L.append("- NOTE: " + n)
    L += ["", "## Your stock list at a glance"]
    listed = [b for b in d["buys"] if b["verdict"] in ("GO", "REDUCE")]
    if not listed:
        L.append("Nothing to buy right now.")
    for i, b in enumerate(listed, 1):
        p, sim = b["plan"], ((b["tm"] or {}).get("simulation") or {})
        L += ["", "%d. %s (%s)" % (i, b["symbol"], b["sector"]), "   Why buy: " + b["why"],
              "   Buy at: Rs %.2f (%s)" % (p["entry"], "buy only above this price" if b["state"] == "setup" else "near this price at the next open"),
              "   Stop loss: Rs %.2f" % p["stop"],
              "   Target 1: Rs %.2f | Target 2: Rs %.2f | Target 3: Rs %.2f" % tuple(t["price"] for t in p["targets"][:3]),
              "   Win chance: %s | Risk : Reward = 1 : %.0f (to Target 2)" % (_wc(b["tm"]), p["targets"][1]["r"] if len(p["targets"]) > 1 else 2),
              "   Shares: %s | Rupees at risk: %s | Position: %s" % (b["shares"] or "-", ("Rs " + inr(b["risk_rs"])) if b["risk_rs"] else "-", ("Rs " + inr(b["position"])) if b["position"] else "-")]
        watch = b["events"][:2] + b["flags"][:2]
        if watch:
            L.append("   Watch out: " + " | ".join(watch))
    L += ["", "## Read this"] + ["- " + c for c in CAVEATS]
    return "\n".join(L)


CSS = """:root{color-scheme:dark;--bg:#080d1a;--card:#101830;--card2:#0c1328;--ink:#e7ecf6;--mute:#8d99b8;--line:#1e2948;--head:#0d152c;
--good:#34d399;--good-bg:rgba(52,211,153,.13);--bad:#fb7185;--bad-bg:rgba(251,113,133,.13);--warn:#fbbf24;--warn-bg:rgba(251,191,36,.12);
--acc:#38bdf8;--acc-bg:rgba(56,189,248,.13);--vio:#a78bfa;--vio-bg:rgba(167,139,250,.14);--pink:#f472b6;--track:#1b2544}
*{box-sizing:border-box}html{background:var(--bg)}
body{margin:0;color:var(--ink);font:15px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;padding:22px 16px 56px;min-height:100vh;
background:radial-gradient(1100px 520px at 0% -8%,rgba(56,189,248,.13),transparent 60%),radial-gradient(900px 480px at 100% -4%,rgba(167,139,250,.13),transparent 62%),var(--bg)}
main{max-width:none;margin:0 auto}a{color:var(--acc)}code{background:var(--head);border:1px solid var(--line);border-radius:5px;padding:0 4px;font-size:.85em}
header{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:10px}
h1{font-size:1.55rem;margin:0;letter-spacing:-.01em;background:linear-gradient(90deg,var(--acc),var(--vio) 55%,var(--pink));-webkit-background-clip:text;background-clip:text;color:transparent}
.meta{display:flex;gap:8px;flex-wrap:wrap}.pill{border:1px solid var(--line);background:var(--card);border-radius:999px;padding:3px 11px;font-size:.8rem;color:var(--mute)}
h2{font-size:1.02rem;margin:26px 0 10px;display:flex;align-items:center;gap:8px}h3{font-size:.8rem;margin:0 0 10px;color:var(--mute);text-transform:uppercase;letter-spacing:.06em}
.mute{color:var(--mute);font-size:.85rem}.num{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
.hero{margin:16px 0 12px;border:1px solid var(--line);border-radius:16px;padding:16px 20px;font-size:1.08rem;font-weight:650;display:flex;gap:12px;align-items:center}
.hero::before{content:"";flex:none;width:12px;height:12px;border-radius:50%;background:var(--c);box-shadow:0 0 0 5px var(--cb)}
.hero.good{--c:var(--good);--cb:var(--good-bg);background:linear-gradient(110deg,var(--good-bg),var(--card) 70%)}
.hero.warn{--c:var(--warn);--cb:var(--warn-bg);background:linear-gradient(110deg,var(--warn-bg),var(--card) 70%)}
.hero.bad{--c:var(--bad);--cb:var(--bad-bg);background:linear-gradient(110deg,var(--bad-bg),var(--card) 70%)}
.banner{background:var(--card);border:1px solid var(--line);border-left:4px solid var(--warn);border-radius:12px;padding:10px 14px;margin:10px 0}
.banner.good{border-left-color:var(--good)}.banner.bad{border-left-color:var(--bad)}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin:12px 0 6px}
.kpi{position:relative;overflow:hidden;background:linear-gradient(160deg,var(--card),var(--card2));border:1px solid var(--line);border-radius:14px;padding:13px 15px 12px}
.kpi::before{content:"";position:absolute;inset:0 0 auto 0;height:3px;background:var(--c,var(--acc))}
.kpi b{display:block;font-size:.7rem;color:var(--mute);font-weight:650;text-transform:uppercase;letter-spacing:.06em}
.kpi span{display:block;font-size:1.35rem;font-weight:700;margin-top:3px;font-variant-numeric:tabular-nums;color:var(--c,var(--ink))}.kpi small{color:var(--mute);font-size:.8rem}
.grid{display:grid;grid-template-columns:minmax(0,2fr) minmax(0,1fr);gap:14px;align-items:start}
@media (max-width:920px){.grid{grid-template-columns:1fr}.grid>.side{order:-1}.grid .sp{display:none}}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:14px 16px;margin-bottom:14px}
.list{list-style:none;margin:0;padding:0}.list li{display:flex;gap:10px;padding:8px 0;border-top:1px solid var(--line);font-size:.9rem}.list li:first-child{border-top:0;padding-top:0}
.dot{flex:none;width:8px;height:8px;border-radius:50%;margin-top:7px;background:var(--c,var(--acc))}.dot.bad{--c:var(--bad)}.dot.warn{--c:var(--warn)}.dot.good{--c:var(--good)}
.when{flex:none;min-width:74px;color:var(--vio);font-weight:600;font-size:.82rem;font-variant-numeric:tabular-nums}
.tbl{background:var(--card);border:1px solid var(--line);border-radius:14px;overflow-x:auto}
table{width:100%;border-collapse:collapse;font-size:.88rem}
th{background:var(--head);color:var(--mute);font-size:.7rem;text-transform:uppercase;letter-spacing:.06em;font-weight:650;white-space:nowrap}
th,td{padding:10px 11px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}tr:last-child td{border-bottom:0}tbody tr:hover{background:rgba(56,189,248,.05)}
tr.skip td{opacity:.55}tr.skip td.keep{opacity:1}
.badge{display:inline-block;border-radius:7px;padding:2px 9px;font-size:.72rem;font-weight:750;letter-spacing:.04em;white-space:nowrap}
.b-BUY,.b-ok{background:var(--good-bg);color:var(--good)}.b-SELL,.b-SKIP,.b-EXIT,.b-SELL_PARTIAL,.b-FAILED{background:var(--bad-bg);color:var(--bad)}
.b-REVIEW,.b-WATCH,.b-WAIT,.b-REDUCE_REVIEW,.b-PREPARE_EXIT,.b-CHECK{background:var(--warn-bg);color:var(--warn)}
.b-STOP,.b-HOLD,.b-skipped{background:var(--acc-bg);color:var(--acc)}
.win{min-width:128px}.win .v{font-weight:750;font-size:1rem;font-variant-numeric:tabular-nums;color:var(--acc)}
.bar{position:relative;height:10px;border-radius:5px;background:var(--track);margin:5px 0 3px;overflow:hidden}
.bar i{position:absolute;left:0;top:0;bottom:0;border-radius:5px;background:linear-gradient(90deg,#0ea5e9,var(--acc))}.bar i.ghost{background:var(--vio);opacity:.42}
.bar u{position:absolute;top:0;bottom:0;width:2px;background:var(--ink)}
.trend{color:var(--vio);font-size:.8rem}.er{font-weight:700;font-variant-numeric:tabular-nums}.er .mute{font-weight:400}
@media (max-width:700px){.stack thead{display:none}.stack tr{display:grid;grid-template-columns:auto 1fr auto;grid-template-areas:"a s p" "w w t";gap:4px 10px;
padding:11px 12px;border-bottom:1px solid var(--line)}.stack tr:last-child{border-bottom:0}.stack td{border:0;padding:0}.stack td:nth-child(1){display:none}
.stack td:nth-child(2){grid-area:a}.stack td:nth-child(3){grid-area:s}.stack td:nth-child(4){grid-area:w}.stack td:nth-child(5){grid-area:p}
.stack td:nth-child(6){grid-area:t}.stack td:nth-child(6)::before{content:"stop ";color:var(--mute);font-size:.78rem}}
.tg div{white-space:nowrap;font-variant-numeric:tabular-nums}.tg em{font-style:normal;color:var(--mute);font-size:.75rem;margin-right:4px}
.pos{color:var(--good)}.neg{color:var(--bad)}.sym{font-weight:750;letter-spacing:.01em}.nw{white-space:nowrap}.stk{min-width:120px;max-width:180px}.flag{color:var(--warn);font-size:.85rem;margin:3px 0}
.why{max-width:170px;font-size:.76rem;margin-top:3px}
details summary{cursor:pointer;color:var(--acc);font-size:.84rem}details[open] summary{margin-bottom:6px}.det{min-width:280px;max-width:420px;font-size:.85rem}.det div{margin:4px 0}
pre{white-space:pre-wrap;font-size:.8rem;background:var(--card2);border:1px solid var(--line);border-radius:10px;padding:10px}
ul.cav{margin:6px 0;padding-left:18px}ul.cav li{margin:6px 0}.legend{font-size:.8rem;color:var(--mute);margin:8px 2px}
.key{display:inline-block;width:18px;height:8px;border-radius:4px;vertical-align:middle;margin:0 4px 0 10px}
.swipe{display:none}@media (max-width:700px){.swipe{display:block}}
.use{display:flex;height:14px;border-radius:7px;overflow:hidden;background:var(--track);margin:10px 0 6px}.use i{display:block;height:100%}
.tabs{display:flex;flex-wrap:wrap;gap:6px;margin:16px 0 6px;padding:6px;border:1px solid var(--line);border-radius:14px;background:rgba(16,24,48,.85);
position:sticky;top:8px;z-index:2;backdrop-filter:blur(8px)}
.tabs button{font:inherit;font-size:.88rem;font-weight:650;color:var(--mute);background:none;border:0;border-radius:10px;padding:7px 13px;cursor:pointer;white-space:nowrap}
.tabs button:hover{color:var(--ink);background:var(--head)}.tabs button[aria-selected=true]{color:#fff;background:linear-gradient(135deg,#0284c7,#7c3aed)}
.tabs button:focus-visible,.panel:focus-visible{outline:2px solid var(--acc);outline-offset:2px}
.cnt{display:inline-block;min-width:20px;padding:0 6px;margin-left:5px;border-radius:10px;background:var(--acc-bg);color:var(--acc);font-size:.72rem;text-align:center}
.cnt.badc{background:var(--bad-bg);color:var(--bad)}[aria-selected=true] .cnt{background:rgba(255,255,255,.2);color:#fff}
.btn{font:inherit;font-size:.86rem;font-weight:650;color:#fff;background:linear-gradient(135deg,#0284c7,#7c3aed);border:0;border-radius:9px;padding:8px 14px;cursor:pointer}
.btn:hover{filter:brightness(1.12)}.btn:disabled{opacity:.45;cursor:default}.btn.ghost{background:var(--head);color:var(--ink);border:1px solid var(--line)}
.btn.sm{padding:4px 9px;font-size:.78rem}.btns{display:flex;flex-wrap:wrap;gap:8px;margin:12px 0 6px}
.frm{display:flex;flex-wrap:wrap;gap:10px;align-items:flex-end}.frm label{display:flex;flex-direction:column;gap:4px;font-size:.78rem;color:var(--mute);min-width:140px;flex:1}
.frm input,.frm select,.prof select{font:inherit;font-size:.9rem;color:var(--ink);background:var(--card2);border:1px solid var(--line);border-radius:8px;padding:7px 9px}
.prof select{padding:2px 6px;margin:0 4px}.pill.prof{display:inline-flex;align-items:center;gap:4px;color:var(--ink)}
#toast{position:fixed;left:50%;bottom:22px;transform:translateX(-50%) translateY(30px);opacity:0;transition:.25s;background:var(--card);border:1px solid var(--good);
color:var(--ink);border-radius:12px;padding:10px 16px;z-index:9;max-width:90vw;pointer-events:none}#toast.show{opacity:1;transform:translateX(-50%)}#toast.bad{border-color:var(--bad)}
.chart{width:100%;height:170px;display:block;margin-top:8px;background:var(--card2);border:1px solid var(--line);border-radius:10px}.chartcap{margin-top:3px}
.live.on{color:var(--acc)}.live.off{color:var(--mute)}tfoot td{background:var(--head);border-top:2px solid var(--line);font-size:.95rem}
.newsgrid{display:grid;grid-template-columns:repeat(auto-fill,minmax(280px,1fr));gap:10px}
.news{background:var(--card);border:1px solid var(--line);border-left:3px solid var(--acc);border-radius:12px;padding:10px 12px;font-size:.88rem}
.news.risk{border-left-color:var(--bad)}.news a{color:var(--ink);text-decoration:none}.news a:hover{color:var(--acc);text-decoration:underline}
.nhead{display:flex;gap:6px;align-items:center;margin-bottom:4px}.tgs{font-size:.82rem;line-height:1.5}
#runlog{max-height:320px;overflow:auto}
.panel{padding-top:6px}.js .ptitle{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0)}.js .tabs{display:flex}.tabs{display:none}"""


def _e(x):
    return html.escape(str(x))


def _rs(x):
    return ("Rs " + inr(x)) if x else "-"


def _decision(b, d):
    """BUY only for a sized GO/REDUCE pick on a day buys are allowed; the win-chance gate itself lives in risk.size_position."""
    if b["verdict"] in ("GO", "REDUCE") and b["shares"]:
        return ("BUY", "") if d["buys_allowed"] else ("WATCH", "Buys are off today (see the banner above).")
    if b["verdict"] == "NO-GO":
        if d["min_win"] is not None and b["win"] is None:
            return "SKIP", "Win chance n/a"
        if d["min_win"] is not None and b["win"] < d["min_win"]:
            return "SKIP", "Win chance below %.0f%%" % d["min_win"]
        first = (b["reasons"] or ["Failed a risk rule."])[0]
        return "SKIP", first if len(first) <= 72 else first[:70].rsplit(" ", 1)[0] + "..."
    return "WAIT", "Not sized yet: run `swing.py risk check`."


def _details(b):
    p = b["plan"]
    rows = ["<div><b>Why:</b> %s</div>" % _e(b["why"]), "<div><b>Entry type:</b> %s</div>" % _e(p["entry_type"])]
    t = _tm_line(b["tm"])
    if t:
        rows.append("<div><b>Odds:</b> %s</div>" % _e(t))
    hist = _history_line(b["tm"])
    if hist:
        rows.append("<div class=mute>%s</div>" % _e(hist))
    rows.append("<div><b>When to sell:</b> %s</div>" % _e(b["sell_plan"]))
    rows += ["<div class=flag>&#128197; %s</div>" % _e(x) for x in b["events"]]
    rows += ["<div class=flag>&#9888; %s</div>" % _e(f) for f in b["flags"] + b["reasons"] + b["warnings"]]
    rows.append(_chart(b["symbol"], p["entry"], p["stop"], [t["price"] for t in p["targets"][:3]]))
    return "<details><summary>View</summary><div class=det>%s</div></details>" % "".join(rows)


def _win_cell(b, min_win):
    w = b["win"]
    if w is None:
        return "<td class='win keep'><span class='v neg'>n/a</span><div class=mute>not computed</div></td>"
    dr = b["win_drift"]
    ghost = ("<i class=ghost style='width:%.0f%%'></i>" % max(0, min(100, dr))) if dr is not None else ""
    tick = ("<u style='left:%.0f%%'></u>" % min_win) if min_win is not None else ""
    return ("<td class='win keep'><span class=v>%.0f%%</span><div class=bar>%s<i style='width:%.0f%%'></i>%s</div>%s</td>"
            % (w, ghost, max(0, min(100, w)), tick, ("<div class=trend>%.0f%% if trend repeats</div>" % dr) if dr is not None else ""))


def _er_cell(b):
    r = b.get("exp_r")
    if r is None:
        return "<td class=num>-</td>"
    return "<td class='num er %s'>%+.2fR<div class=mute>per trade</div></td>" % ("pos" if r > 0 else "neg" if r < 0 else "", r)


def _candidates_table(d):
    # BUY rows first, otherwise the shortlist's own ranking: the same order as the "Do this now" list
    rows = sorted(d["buys"] + d["blocked"], key=lambda b: _decision(b, d)[0] != "BUY")
    if not rows:
        return "<div class=banner>No trade candidates on the shortlist.</div>"
    h = ["<p class='mute swipe'>Swipe the table sideways to see every column.</p>",
         "<div class=tbl><table><thead><tr><th>#</th><th>Stock</th><th>Setup</th><th>Win chance</th><th class=num>Expected</th><th class=num>Entry</th>"
         "<th class=num>Stop</th><th>Targets</th><th class=num>Size</th><th>Decision</th><th>Details</th></tr></thead><tbody>"]
    for i, b in enumerate(rows, 1):
        p = b["plan"]
        dec, why = _decision(b, d)
        rr = p["targets"][1]["r"] if len(p["targets"]) > 1 else None
        tg = "".join("<div><em>%s</em>Rs %.2f <span class=pos>+%.1f%%</span></div>" % (_e(t["name"]), t["price"], t["gain_pct"]) for t in p["targets"][:3])
        size = ("<div>%d share%s</div><div class=mute>%s</div><div class=neg>risk %s</div>" % (b["shares"], "" if b["shares"] == 1 else "s", _rs(b["position"]), _rs(b["risk_rs"]))
                if b["shares"] else "-")
        h.append("<tr class='%s'><td class=mute>%d</td><td class=stk><span class=sym>%s</span><div class=mute>%s &middot; score %.0f</div></td>"
                 "<td class=nw>%s<div class=mute>%s</div></td>%s%s"
                 % ("" if dec == "BUY" else "skip", i, _e(b["symbol"]), _e(b["sector"]), b["score"], _e(b["pattern"].replace("_", " ")),
                    _e(STATE_WORDS.get(b["state"], b["state"])), _win_cell(b, d["min_win"]), _er_cell(b)))
        bars = cached_bars(b["symbol"])
        h.append("<td class=num>Rs %.2f<div class=mute>%s</div><div class=mute>now %s</div></td>" % (
            p["entry"], "buy above this" if b["state"] == "setup" else "at next open", _live(b["symbol"], bars[-1]["c"] if bars else None)))
        h.append("<td class=num>Rs %.2f<div class=neg>-%.1f%%</div></td>" % (p["stop"], p["risk_pct"]))
        h.append("<td class=tg>%s%s</td><td class=num>%s</td>" % (tg, ("<div class=mute>risk : reward 1 : %.1f</div>" % rr) if rr else "", size))
        h.append("<td class=keep><span class='badge b-%s'>%s</span>%s</td><td class=keep>%s</td></tr>" % (
            dec, dec, ("<div class='mute why'>%s</div>" % _e(why)) if why else "", _details(b)))
    h.append("</tbody></table></div>")
    h.append("<div class=legend>Win chance bars:<span class=key style='background:var(--acc)'></span>cautious (no further trend assumed)"
             "<span class=key style='background:var(--vio);opacity:.6'></span>if its past trend repeats. <b>Expected</b> = average result per trade in R "
             "(1R = the rupees you risk); below zero means the replays lost money on average.</div>")
    if d["min_win"] is None:
        h.append("<div class=legend>Decision rule: BUY when every risk check passes. Win chance is shown for information only (no minimum is set; "
                 "set <code>timemachine.min_win_chance_pct</code> in trader/config.json to require one). Win chance = share of thousands of replays of this "
                 "trade, on the stock's own past moves, that ended in profit.</div>")
    else:
        h.append("<div class=legend>Decision rule: BUY only when every risk check passes <b>and</b> the cautious win chance is at least %.0f%% "
                 "(the white tick on each bar). Win chance = share of thousands of replays of this trade, on the stock's own past moves, that ended in profit.</div>" % d["min_win"])
    return "".join(h)


def _tiles(tiles):
    return "<div class=kpis>%s</div>" % "".join("<div class=kpi style='--c:var(--%s)'><b>%s</b><span>%s</span><small>%s</small></div>" % (c, t, v, s)
                                                for t, v, s, c in tiles)


def _kpis(d):
    f = d.get("funds")
    status = (d["regime"] or {}).get("status", "unknown")
    picks = [b for b in d["buys"] if _decision(b, d)[0] == "BUY"]
    n_all = len(d["buys"]) + len(d["blocked"])
    tiles = [("Market", _e(status), ("breadth %.0f%% above 200 DMA" % d["breadth"]) if d["breadth"] is not None else "",
              "good" if status == "risk-on" else "bad" if status == "risk-off" else "warn"),
             ("Buy signals", "%d / %d" % (len(picks), n_all),
              ("win chance &ge; %.0f%% and risk checks passed" % d["min_win"]) if d["min_win"] is not None else "risk checks passed", "acc")]
    ers = [b["exp_r"] for b in picks if b.get("exp_r") is not None]
    if ers:
        avg = sum(ers) / len(ers)
        tiles.append(("Expected per trade", "%+.2fR" % avg, "average of the buy list" + (": a small loss" if avg < 0 else ""), "bad" if avg < 0 else "good"))
    if f:
        tiles += [("Account value", _rs(f["equity"]), "<span class=%s>%+.1f%% total</span>" % ("pos" if f["total_return_pct"] >= 0 else "neg", f["total_return_pct"]), "vio"),
                  ("Can deploy now", _rs(f["deployable"]), "cash %s" % _rs(f["cash"]), "acc"),
                  ("Open risk", "%.2f%%" % f["open_risk_pct"], "of the account", "pink")]
    elif d.get("capital"):
        tiles.append(("Capital", _rs(d["capital"]), "no ledger yet", "vio"))
    return _tiles(tiles)


def _warnings(d):
    """Everything to read before acting, worst first: failed steps, rules status, data notes, shortlist notes."""
    items = [("bad", m) for _, m in d.get("failed_steps", [])]
    items.append((d["rules_tone"], "Rules status: " + d["rules_text"]))
    items += list(d.get("extra_notes", []))
    items += [("warn", n) for n in d["notes"]]
    return "<ul class=list>%s</ul>" % "".join("<li><span class='dot %s'></span><span>%s</span></li>" % (_e(t), _e(x)) for t, x in items)


def _coming_up(d, limit=6):
    rows = ["<li><span class=when>%s</span><span>%s<div class=mute>%s%s</div></span></li>" % (
        _e(e["date"][5:]), _e(e["name"]), "today" if e["days"] == 0 else "tomorrow" if e["days"] == 1 else "in %d days" % e["days"],
        (" &middot; " + _e(e["status"])) if e["status"] in ("expected", "pending") else "") for e in d["calendar"][:limit]]
    rows += ["<li><span class=when>TBA</span><span>%s</span></li>" % _e(p["name"]) for p in d["pending_events"][:2]]
    return "<ul class=list>%s</ul>" % "".join(rows) if rows else "<div class=mute>No market events in the next 30 days.</div>"


def _funds_panel(d):
    f = d["funds"]
    eq = f["equity"] or 1
    need = sum(b["position"] or 0 for b in d["buys"] if _decision(b, d)[0] == "BUY")
    inv, plan = 100.0 * f["invested_at_cost"] / eq, 100.0 * min(need, f["deployable"]) / eq
    tiles = _tiles([("Account value", _rs(f["equity"]), "money put in %s" % _rs(f["money_put_in"]), "vio"),
                    ("Profit / loss", _rs(f["total_pnl"]) if f["total_pnl"] else "Rs 0", "%+.1f%% total" % f["total_return_pct"], "good" if f["total_pnl"] >= 0 else "bad"),
                    ("Invested", "%.1f%%" % f["invested_pct"], "Rs %s at cost" % inr(f["invested_at_cost"] or 0), "acc"),
                    ("Cash", _rs(f["cash"]), "reserve %s" % _rs(f["cash_reserve"]), "pink"),
                    ("Tax set aside", _rs(f["tax_set_aside_estimate"]) if f["tax_set_aside_estimate"] else "Rs 0", "estimate", "warn")])
    bar = ("<div class=card><h3>How the account would be used</h3><div class=use><i style='width:%.1f%%;background:var(--vio)'></i>"
           "<i style='width:%.1f%%;background:var(--acc)'></i></div><div class=legend><span class=key style='background:var(--vio)'></span>invested %.0f%%"
           "<span class=key style='background:var(--acc)'></span>today's buy list %.0f%%<span class=key style='background:var(--track)'></span>left in cash %.0f%%</div></div>"
           % (inv, plan, inv, plan, max(0.0, 100 - inv - plan)))
    lines = "<div class=card><h3>Details</h3><ul class=list>%s</ul></div>" % "".join("<li><span class=dot></span><span>%s</span></li>" % _e(x) for x in _funds_lines(d))
    return tiles + bar + lines


def _step_badge(status):
    k = "FAILED" if status.startswith(("FAILED", "blocked")) else "skipped" if status.startswith("skipped") else "ok"
    return "<span class='badge b-%s'>%s</span>" % (k, _e(status))


def _chart(sym, entry=None, stop=None, targets=(), days=125):
    """Six months of closes as an inline SVG line, with entry (blue), stop (red) and targets (green dashed). '' when no bars are cached."""
    bars = cached_bars(sym)[-days:]
    if len(bars) < 5:
        return ""
    closes = [b["c"] for b in bars]
    levels = [x for x in [entry, stop] + list(targets) if x]
    lo, hi = min(closes + levels), max(closes + levels)
    pad = (hi - lo) * 0.06 or 1
    lo, hi = lo - pad, hi + pad
    W, H, L = 560.0, 170.0, 4.0
    x = lambda i: L + (W - L - 64) * i / (len(closes) - 1)          # noqa: E731
    y = lambda v: 8 + (H - 16) * (hi - v) / (hi - lo)               # noqa: E731
    pts = " ".join("%.1f,%.1f" % (x(i), y(c)) for i, c in enumerate(closes))
    up = closes[-1] >= closes[0]
    parts = ["<svg class=chart viewBox='0 0 %d %d' preserveAspectRatio=none role=img aria-label='%s price, last %d sessions'>" % (W, H, _e(sym), len(closes)),
             "<polyline points='%s %.1f,%.1f %.1f,%.1f' fill='%s' stroke=none opacity=.12></polyline>" % (pts, x(len(closes) - 1), H, x(0), H, "#34d399" if up else "#fb7185"),
             "<polyline points='%s' fill=none stroke='%s' stroke-width=1.8 vector-effect=non-scaling-stroke></polyline>" % (pts, "#34d399" if up else "#fb7185")]
    for v, col, lab, dash in ([(entry, "#38bdf8", "entry", "")] if entry else []) + ([(stop, "#fb7185", "stop", "")] if stop else []) + \
            [(t, "#34d399", "T%d" % (i + 1), "4 4") for i, t in enumerate(targets) if t]:
        parts.append("<line x1=%.1f x2=%.1f y1=%.1f y2=%.1f stroke='%s' stroke-width=1 stroke-dasharray='%s' vector-effect=non-scaling-stroke></line>"
                     "<text x=%.1f y=%.1f fill='%s' font-size=10>%s %s</text>" % (L, W - 62, y(v), y(v), col, dash, W - 58, y(v) + 3.5, col, lab, inr(v)))
    parts.append("</svg><div class='mute chartcap'>%s to %s &middot; last close Rs %s</div>" % (_e(bars[0]["d"]), _e(bars[-1]["d"]), inr(closes[-1])))
    return "".join(parts)


def _live(sym, fallback):
    """A price the app refreshes every 30 seconds; in the static file it stays the last close."""
    return "<span class=live data-sym='%s'>%s</span>" % (_e(sym), ("Rs %.2f" % fallback) if fallback else "-")


def _holdings_table(d, app=False):
    pos = d.get("positions") or []
    if not pos:
        return "<div class=banner>No holdings yet.%s</div>" % (" Add one with the form above." if app else " Record one with `swing.py broker buy`.")
    h = ["<div class=tbl><table><thead><tr><th>Stock</th><th class=num>Qty</th><th class=num>Avg buy</th><th class=num>Current price</th>"
         "<th class=num>Value</th><th class=num>Profit / loss</th><th class=num>Stop</th><th>Action</th><th>Details</th>%s</tr></thead><tbody>"
         % ("<th></th>" if app else "")]
    cost = sum(p["cost"] for p in pos)
    for p in pos:
        pnl, pct = p["pnl"], p["pnl_pct"]
        tone = "pos" if (pnl or 0) >= 0 else "neg"
        notes = "".join("<div class=flag>&#9888; %s</div>" % _e(f) for f in p["flags"])
        notes += "".join("<div class=flag>&#128197; %s</div>" % _e(x) for x in _short_events(p["events"] or [], 3))
        nl = p.get("next_levels")
        if nl:
            notes += "<div class=mute>Targets ahead %s &middot; time exit about %s</div>" % (_e(", ".join(nl["targets_ahead"]) or "none"), _e(nl["time_exit_about"]))
        chart = _chart(p["symbol"], p["entry"], p["stop"], p["targets"])
        det = "<details><summary>View</summary><div class=det><div>%s</div>%s%s</div></details>" % (_e(p["todo"]), notes, chart) if (chart or notes or p["todo"]) else ""
        h.append("<tr data-qty='%d' data-entry='%.4f'><td class=stk><span class=sym>%s</span><div class=mute>%s%s</div></td><td class=num>%d</td>"
                 "<td class=num>Rs %.2f</td><td class=num>%s</td><td class='num val'>%s</td><td class='num pl %s'>%s<div class=plp>%s</div></td>"
                 "<td class='num neg'>%s</td><td><span class='badge b-%s'>%s</span></td><td class=keep>%s</td>%s</tr>" % (
                     p["shares"], p["entry"], _e(p["symbol"]), " &middot; ".join(_e(x) for x in (p["sector"], ("since %s" % p["entry_date"]) if p["entry_date"] else "") if x), "",
                     p["shares"], p["entry"], _live(p["symbol"], p["last"]), _rs(p["value"]), tone,
                     ("%sRs %s" % ("-" if pnl < 0 else "+", inr(abs(pnl)))) if pnl is not None else "-", ("%+.2f%%" % pct) if pct is not None else "",
                     ("Rs %.2f" % p["stop"]) if p["stop"] else "-", _e(p["action"]), _e(p["action"].replace("_", " ")), det,
                     ("<td class=nw><button class='btn sm' data-act=sell data-sym='%s' data-qty='%d'>Sell</button> "
                      "<button class='btn sm ghost' data-act=stop data-sym='%s'>Stop</button></td>" % (_e(p["symbol"]), p["shares"], _e(p["symbol"]))) if app else ""))
    val = sum(p["value"] or p["cost"] for p in pos)
    pnl = val - cost
    h.append("</tbody><tfoot><tr class=total data-cost='%.2f'><td><b>Portfolio</b><div class=mute>%d holding%s</div></td><td></td><td class=num>Rs %s<div class=mute>invested</div></td>"
             "<td></td><td class='num tval'>Rs %s</td><td class='num tpl %s'>%sRs %s<div class=tplp>%+.2f%%</div></td><td colspan=%d></td></tr></tfoot></table></div>"
             % (cost, len(pos), "" if len(pos) == 1 else "s", inr(cost), inr(val), "pos" if pnl >= 0 else "neg", "-" if pnl < 0 else "+", inr(abs(pnl)),
                (pnl / cost * 100) if cost else 0, 4 if app else 3))
    h.append("<div class=legend>Current price: %s</div>" % ("live NSE quote, refreshed every 30 seconds (NSE runs 1-3 minutes behind; updated <span id=qstamp>-</span>); "
                                                             "grey prices are the last close because no live quote was available"
                                                             if app else "last close from the latest run. Start the app (`swing.py app`) for live prices."))
    return "".join(h)


def _table(head, rows, cls=""):
    return ("<div class='tbl %s'><table><thead><tr>%s</tr></thead><tbody>%s</tbody></table></div>"
            % (cls, "".join("<th%s>%s</th>" % ((" class=num", h[1:]) if h.startswith(">") else ("", h)) for h in head), "".join(rows)))


TABS_JS = """(function(){document.documentElement.classList.add('js');
var tabs=[].slice.call(document.querySelectorAll('[role=tab]'));
function show(id,focus){var ok=false;tabs.forEach(function(t){var on=t.getAttribute('data-tab')===id;ok=ok||on;
t.setAttribute('aria-selected',on);t.tabIndex=on?0:-1;document.getElementById(t.getAttribute('aria-controls')).hidden=!on;if(on&&focus)t.focus();});
if(ok){try{history.replaceState(null,'','#'+id);}catch(e){}}return ok;}
tabs.forEach(function(t,i){t.addEventListener('click',function(){show(t.getAttribute('data-tab'));window.scrollTo(0,0);});
t.addEventListener('keydown',function(e){var k=e.key==='ArrowRight'?1:e.key==='ArrowLeft'?-1:0;if(!k)return;e.preventDefault();
show(tabs[(i+k+tabs.length)%tabs.length].getAttribute('data-tab'),true);});});
[].forEach.call(document.querySelectorAll('[data-go]'),function(a){a.addEventListener('click',function(e){e.preventDefault();show(a.getAttribute('data-go'));window.scrollTo(0,0);});});
if(!show((location.hash||'').slice(1)))show(tabs[0].getAttribute('data-tab'));})();"""


def _news_html(d):
    items = d.get("news") or []
    if not items:
        return "<div class=mute>No headlines for your holdings or today's buys (the news step has not run, or found nothing).</div>"
    out = []
    for n in items:
        title = ("<a href='%s' target=_blank rel='noopener noreferrer'>%s</a>" % (_e(n["link"]), _e(n["title"]))) if n["link"] else _e(n["title"])
        out.append("<div class='news %s'><div class=nhead><span class=sym>%s</span><span class='badge b-%s'>%s</span>%s</div><div>%s</div>"
                   "<div class=mute>%s%s</div></div>" % ("risk" if n["risk"] else "", _e(n["symbol"]), "HOLD" if n["kind"] == "holding" else "BUY",
                                                         "holding" if n["kind"] == "holding" else "buying", " <span class='badge b-SELL'>risk words</span>" if n["risk"] else "",
                                                         title, _e(n["source"]), (" &middot; " + _e(n["date"])) if n["date"] else ""))
    return "<div class=newsgrid>%s</div>" % "".join(out)


def _calendar_rows(d, app=None):
    rows = [dict(e, kind="market") for e in d["calendar"]] + list(d.get("stock_cal") or [])
    if app and app.get("next_run"):
        nr = app["next_run"]
        rows.append({"date": nr[:10], "days": (datetime.date.fromisoformat(nr[:10]) - tc.now_ist().date()).days,
                     "name": "Scheduled run at %s IST" % nr[11:16], "status": "", "kind": "run"})
    rows.sort(key=lambda e: e["date"])
    label = {"market": ("WAIT", "market"), "holding": ("HOLD", "holding"), "buy": ("BUY", "buy list"), "run": ("STOP", "app")}
    out = ["<tr><td class=num>%s</td><td>%s</td><td><span class='badge b-%s'>%s</span></td><td>%s%s</td></tr>" % (
        _e(e["date"]), "today" if e["days"] == 0 else "tomorrow" if e["days"] == 1 else "in %d days" % e["days"], label[e["kind"]][0], label[e["kind"]][1], _e(e["name"]),
        (" <span class='badge b-WAIT'>%s</span>" % _e(e["status"])) if e.get("status") in ("expected", "pending") else "") for e in rows]
    out += ["<tr><td class=num>?</td><td>not announced</td><td><span class='badge b-WAIT'>market</span></td><td>%s</td></tr>" % _e(p["name"]) for p in d["pending_events"]]
    return out


def _forms_holdings():
    return ("<div class=card><h3>Add a holding</h3><form class=frm data-api='/api/holding'>"
            "<label>Stock symbol<input name=symbol required placeholder='e.g. TCS' autocapitalize=characters></label>"
            "<label>Quantity<input name=qty type=number min=1 step=1 required></label>"
            "<label>Buy price (Rs)<input name=price type=number min=0.01 step=0.01 required></label>"
            "<label>Bought on<input name=date type=date></label>"
            "<label>Stop loss (Rs, optional)<input name=stop type=number min=0.01 step=0.01></label>"
            "<button class=btn type=submit>Save holding</button></form>"
            "<div class=legend>Saved to this profile's ledger as a buy (cash goes down by qty x price). Later this can sync from your broker instead.</div></div>")


def _forms_budget(d):
    if not d.get("funds"):
        return ("<div class=card><h3>Set your budget</h3><form class=frm data-api='/api/budget'><input type=hidden name=action value=init>"
                "<label>Starting capital (Rs)<input name=amount type=number min=1000 step=1 required></label>"
                "<label>Mode<select name=mode><option value=paper>Paper (practice)</option><option value=live>Real money</option></select></label>"
                "<button class=btn type=submit>Create ledger</button></form></div>")
    return ("<div class=card><h3>Change your budget</h3><form class=frm data-api='/api/budget'>"
            "<label>Action<select name=action><option value=deposit>Add money</option><option value=withdraw>Withdraw money</option></select></label>"
            "<label>Amount (Rs)<input name=amount type=number min=1 step=1 required></label>"
            "<button class=btn type=submit>Save</button></form>"
            "<div class=legend>Position sizes and the risk limits are worked out from this profile's money on the next run.</div></div>")


def _header(d, app):
    last = ("last run %s" % _e(d["last_run"][:16].replace("T", " "))) if d.get("last_run") else "no run yet"
    if not app:
        return ("<header><h1>Swing Trading Dashboard</h1><div class=meta>%s<span class=pill>%s</span><span class=pill>generated %s</span>"
                "<span class=pill>data: %s</span></div></header>" % (("<span class='pill prof'>%s</span>" % _e(d["profile"])) if d.get("profile") else "",
                                                                       last, _e(d["generated"]), _e(((d.get("fresh") or {}).get("status") or "?").lower())))
    opts = "".join("<option value='%s'%s>%s</option>" % (_e(p["id"]), " selected" if p["id"] == app["active"] else "", _e(p["name"])) for p in app["profiles"])
    nxt = ("<span class=pill>next run <b data-eta='%s'>%s</b></span>" % (_e(app["next_run"]), _e(app["next_run"][:16].replace("T", " ")))) if app.get("next_run") else ""
    return ("<header><h1>Swing Trading Dashboard</h1><div class=meta><span class='pill prof'>Profile <select id=prof aria-label='Profile'>%s</select>"
            "<button class='btn sm ghost' id=prof-rename type=button>Rename</button><button class='btn sm ghost' id=prof-new type=button>+ New</button></span>"
            "<span class=pill>%s</span>%s<span class=pill>data: %s</span>%s</div></header>"
            % (opts, last, nxt, _e(((d.get("fresh") or {}).get("status") or "?").lower()),
               "" if app.get("open") else "<span class=pill>%s &middot; <a href='/logout'>Log out</a></span>" % _e(app["user"])))


def render_html(d, app=None):
    """The dashboard as tabs: Today, Buy list, Holdings, Funds, Calendar, Run details, Read this.
    app: None for the static file; from the web app a dict (user, profiles, active, next_run) that adds the inputs, live prices and run buttons.
    Without JavaScript every panel is shown in order, so nothing is ever hidden from the reader."""
    tabs = []                                            # (id, label, count or None, html)

    today = ["<div class='hero %s'>%s</div>" % (d["tone"], _e(d["verdict"])), _kpis(d), "<div class=grid><div>", "<h2>Do this now</h2>"]
    if d["todo"]:
        today.append(_table(["#", "Action", "Stock", "What to do", ">Price", ">Stop after fill", ">Targets"], [
            "<tr><td class=mute>%d</td><td><span class='badge b-%s'>%s</span></td><td class=sym>%s</td><td>%s%s</td><td class=num>%s</td><td class='num neg'>%s</td><td class='num pos tgs'>%s</td></tr>"
            % (i, k, k, _e(c["sym"]), _e(c["what"]), ("<div class=mute>%s</div>" % _e(c["how"])) if c.get("how") else "",
               ("Rs %.2f" % c["price"]) if c.get("price") else "-", ("Rs %.2f" % c["stop"]) if c.get("stop") else "-",
               "<br>".join("T%d Rs %.2f" % (j, t) for j, t in enumerate(c.get("targets") or [], 1)) or "-")
            for i, (k, t, c) in enumerate(d["todo"], 1)], "stack"))
        today.append("<p class=mute>Why, win chance, chart and when to sell for each stock: <a href='#buy' data-go=buy>Buy list</a>.</p>")
    else:
        today.append("<div class=banner>Nothing to do today.</div>")
    today.append("<h2>News: your holdings and today's buys</h2>" + _news_html(d))
    today.append("</div><div class=side><h2 class=sp>&nbsp;</h2><div class=card><h3>Read before you act</h3>%s</div>" % _warnings(d))
    today.append("<div class=card><h3>Coming up</h3>%s</div></div></div>" % _coming_up(d))
    tabs.append(("today", "Today", len(d["todo"]) or None, "".join(today)))

    tabs.append(("buy", "Buy list", len(d["buys"]) + len(d["blocked"]) or None,
                 "<p class=mute>Trade candidates in recommendation order (buys first, then the shortlist's ranking): decision, size, entry, stop, targets, "
                 "win chance and expected result. Open <b>View</b> on a row for why, when to sell and the price chart.</p>" + _candidates_table(d)))
    tabs.append(("holdings", "Holdings", len(d.get("positions") or []) or None,
                 (_forms_holdings() if app else "") + "<p class=mute>Most urgent first. Exit policy: %s</p>" % _e(d["policy"]) + _holdings_table(d, bool(app))))
    if d.get("funds") or app:
        tabs.append(("funds", "Funds", None, (_forms_budget(d) if app else "") + (_funds_panel(d) if d.get("funds") else "")))

    cal_rows = _calendar_rows(d, app)
    tabs.append(("calendar", "Calendar", len(cal_rows) or None,
                 "<p class=mute>Everything coming up in the next %d days: market events, results and corporate actions of your holdings and buys, "
                 "time exits%s.</p>" % (CAL_DAYS, ", the next scheduled run" if app else "") +
                 (_table(["Date", "When", "For", "Event"], cal_rows) if cal_rows else "<div class=banner>Nothing coming up.</div>")))

    step_rows = ["<tr><td>%s%s</td><td>%s</td><td class=num>%.0fs</td>%s</tr>" % (
        _e(s["name"]), " <span class=mute>(this profile)</span>" if s.get("personal") else "", _step_badge(s["status"]), s.get("seconds", 0),
        ("<td><button class='btn sm ghost' data-step='%s'>Rerun</button></td>" % _e(s["name"])) if app else "") for s in d["steps"]]
    if not step_rows:
        step_rows = ["<tr><td colspan=%d class=mute>report only (no run log)</td></tr>" % (4 if app else 3)]
    failed = sum(1 for s in d["steps"] if s["status"].startswith(("FAILED", "blocked")))
    run = ["<div class=card><h3>Runs</h3><div>Last run: <b>%s</b>%s</div>" % (
        _e(d["last_run"][:16].replace("T", " ")) if d.get("last_run") else "never",
        (" &middot; next scheduled run: <b data-eta='%s'>%s</b>" % (_e(app["next_run"]), _e(app["next_run"][:16].replace("T", " ")))) if app and app.get("next_run") else "")]
    if app:
        run.append("<div class=btns><button class=btn data-run=auto>Run now</button><button class='btn ghost' data-run=daily>Quick daily pass</button>"
                   "<button class='btn ghost' data-run=weekly>Full weekly pass (about 20 min)</button></div><div id=runstate class=mute></div><pre id=runlog hidden></pre>")
    run.append("</div>")
    run.append(_table(["Step", "Status", ">Time"] + ([""] if app else []), step_rows))
    run += ["<details><summary>%s output</summary><pre class=mute>%s</pre></details>" % (_e(s["name"]), _e("\n".join(s["tail"])))
            for s in d["steps"] if s.get("tail")]
    tabs.append(("run", "Run details", ("%d failed" % failed) if failed else None, "".join(run)))

    tabs.append(("read", "Read this", None, "<div class=card><ul class=cav>" + "".join("<li>%s</li>" % _e(c) for c in CAVEATS) + "</ul></div>"))

    h = ["<!doctype html><html lang=en><head><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1,viewport-fit=cover'>",
         "<meta name=theme-color content='#080d1a'><title>Swing Dashboard</title><style>%s</style></head><body data-profile='%s'><main>"
         % (CSS, _e(app["active"]) if app else ""), _header(d, app), "<nav class=tabs role=tablist aria-label='Dashboard sections'>"]
    for tid, label, count, _ in tabs:
        h.append("<button type=button role=tab id='t-%s' data-tab='%s' aria-controls='p-%s' aria-selected=false>%s%s</button>"
                 % (tid, tid, tid, _e(label), (" <span class='cnt%s'>%s</span>" % (" badc" if tid == "run" else "", _e(count))) if count else ""))
    h.append("</nav>")
    for tid, label, _, body in tabs:
        h.append("<section class=panel id='p-%s' role=tabpanel aria-labelledby='t-%s' tabindex=0><h2 class=ptitle>%s</h2>%s</section>" % (tid, tid, _e(label), body))
    h.append("</main><div id=toast role=status aria-live=polite></div><script id=tabs-js>%s</script>" % TABS_JS)
    if app:
        h.append("<script id=app-js>%s</script>" % APP_JS)
    h.append("</body></html>")
    return "".join(h)


APP_JS = r"""(function(){
var P=document.body.getAttribute('data-profile');
function api(path,body){return fetch(path,{method:body?'POST':'GET',credentials:'same-origin',
 headers:{'Content-Type':'application/json','X-Requested-With':'swing-app'},body:body?JSON.stringify(body):undefined})
 .then(function(r){if(r.status===401){location.href='/login';throw new Error('Please log in again.');}
 return r.json().then(function(j){if(!r.ok||j.error)throw new Error(j.error||r.statusText);return j;});});}
var T=document.getElementById('toast');
function toast(m,bad){T.textContent=m;T.className='show'+(bad?' bad':'');clearTimeout(T._t);T._t=setTimeout(function(){T.className='';},bad?7000:3500);}
function reload(){setTimeout(function(){location.reload();},700);}
[].forEach.call(document.querySelectorAll('form[data-api]'),function(f){f.addEventListener('submit',function(e){e.preventDefault();
 var b={profile:P},fd=new FormData(f);fd.forEach(function(v,k){b[k]=v;});var btn=f.querySelector('button');btn.disabled=true;toast('Saving...');
 api(f.getAttribute('data-api'),b).then(function(j){toast(j.message||'Saved');reload();}).catch(function(err){toast(err.message,true);btn.disabled=false;});});});
function price(sym){var el=document.querySelector('.live[data-sym="'+sym+'"]');var v=el&&parseFloat((el.textContent||'').replace(/[^0-9.]/g,''));return v||'';}
document.addEventListener('click',function(e){var b=e.target.closest('button');if(!b)return;
 var act=b.getAttribute('data-act'),sym=b.getAttribute('data-sym');
 if(act==='sell'){var q=prompt('Sell how many '+sym+' shares?',b.getAttribute('data-qty'));if(!q)return;var px=prompt('At what price (Rs)?',price(sym));if(!px)return;
  toast('Saving...');api('/api/sell',{profile:P,symbol:sym,qty:q,price:px}).then(function(j){toast(j.message);reload();}).catch(function(err){toast(err.message,true);});}
 else if(act==='stop'){var s=prompt('New stop loss for '+sym+' (Rs)?');if(!s)return;
  api('/api/stop',{profile:P,symbol:sym,price:s}).then(function(j){toast(j.message);reload();}).catch(function(err){toast(err.message,true);});}
 else if(b.hasAttribute('data-run')||b.hasAttribute('data-step')){var body={profile:P};
  if(b.hasAttribute('data-run'))body.what=b.getAttribute('data-run');else body.step=b.getAttribute('data-step');
  api('/api/run',body).then(function(j){toast(j.message);poll();}).catch(function(err){toast(err.message,true);});}
 else if(b.id==='prof-new'){var n=prompt('Name for the new profile?');if(!n)return;
  api('/api/profiles',{action:'create',name:n}).then(function(j){location.href='/?p='+encodeURIComponent(j.id);}).catch(function(err){toast(err.message,true);});}
 else if(b.id==='prof-rename'){var r=prompt('New name for this profile?');if(!r)return;
  api('/api/profiles',{action:'rename',id:P,name:r}).then(function(){reload();}).catch(function(err){toast(err.message,true);});}});
var sel=document.getElementById('prof');if(sel)sel.addEventListener('change',function(){
 api('/api/profiles',{action:'switch',id:sel.value}).then(function(){location.href='/?p='+encodeURIComponent(sel.value)+location.hash;}).catch(function(err){toast(err.message,true);});});
var RS=document.getElementById('runstate'),RL=document.getElementById('runlog'),pt=null,wasRunning=false;
function poll(){api('/api/run').then(function(j){
 [].forEach.call(document.querySelectorAll('[data-run],[data-step]'),function(x){x.disabled=j.running;});
 if(j.running){wasRunning=true;if(RS)RS.textContent='Running: '+j.label+' (started '+j.started+')';if(RL){RL.hidden=false;RL.textContent=j.tail.join('\n');RL.scrollTop=RL.scrollHeight;}
  clearTimeout(pt);pt=setTimeout(poll,2000);}
 else{if(RS)RS.textContent=j.last?('Last: '+j.last.label+' finished '+j.last.finished+' ('+j.last.result+')'):'';
  if(wasRunning){toast('Run finished: '+(j.last?j.last.result:''));reload();}}}).catch(function(){});}
poll();
function fmt(n){var s=Math.abs(n).toFixed(0),l=s.slice(-3),r=s.slice(0,-3);return (r?r.replace(/\B(?=(\d{2})+(?!\d))/g,',')+',':'')+l;}
function quotes(){var syms={};[].forEach.call(document.querySelectorAll('.live[data-sym]'),function(e){syms[e.getAttribute('data-sym')]=1;});
 var list=Object.keys(syms);if(!list.length)return;
 api('/api/quotes?symbols='+encodeURIComponent(list.join(','))).then(function(j){var q=j.quotes;
  [].forEach.call(document.querySelectorAll('.live[data-sym]'),function(e){var x=q[e.getAttribute('data-sym')];if(!x||x.price==null)return;
   e.textContent='Rs '+x.price.toFixed(2);e.title=x.source+' at '+x.time;e.className='live '+(x.live?'on':'off');});
  var tv=0,tc=0,any=false;
  [].forEach.call(document.querySelectorAll('tr[data-qty]'),function(tr){var el=tr.querySelector('.live');var x=q[el.getAttribute('data-sym')];
   var qty=+tr.getAttribute('data-qty'),en=+tr.getAttribute('data-entry');tc+=qty*en;
   if(!x||x.price==null){tv+=qty*en;return;}any=true;var v=qty*x.price,pl=v-qty*en,pc=(x.price/en-1)*100;tv+=v;
   tr.querySelector('.val').textContent='Rs '+fmt(v);var c=tr.querySelector('.pl');c.className='num pl '+(pl>=0?'pos':'neg');
   c.firstChild.textContent=(pl<0?'-':'+')+'Rs '+fmt(pl);c.querySelector('.plp').textContent=(pc>=0?'+':'')+pc.toFixed(2)+'%';});
  var tot=document.querySelector('tr.total');if(tot&&any){var tpl=tv-tc;tot.querySelector('.tval').textContent='Rs '+fmt(tv);
   var t=tot.querySelector('.tpl');t.className='num tpl '+(tpl>=0?'pos':'neg');t.firstChild.textContent=(tpl<0?'-':'+')+'Rs '+fmt(tpl);
   t.querySelector('.tplp').textContent=(tpl>=0?'+':'')+(tc?tpl/tc*100:0).toFixed(2)+'%';}
  var st=document.getElementById('qstamp');if(st)st.textContent=j.time;}).catch(function(){});}
quotes();setInterval(quotes,30000);
function eta(){[].forEach.call(document.querySelectorAll('[data-eta]'),function(e){var ms=new Date(e.getAttribute('data-eta'))-new Date();
 if(isNaN(ms))return;if(ms<=0){e.textContent='due now';return;}var m=Math.round(ms/60000),h=Math.floor(m/60),dd=Math.floor(h/24);
 e.textContent=e.getAttribute('data-eta').slice(0,16).replace('T',' ')+' (in '+(dd?dd+'d ':'')+(h%24?h%24+'h ':'')+(m%60)+'m)';});}
eta();setInterval(eta,30000);})();"""


def write_report():
    d = build_data()
    with open(tc.path("report.md"), "w", encoding="utf-8") as f:
        f.write(render_md(d))
    with open(tc.path("report.html"), "w", encoding="utf-8") as f:
        f.write(render_html(d))
    return d


def main(argv=None):
    argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter).parse_args(argv)
    d = write_report()
    print(render_md(d))
    print("\nOpen this in a browser: %s" % os.path.abspath(tc.path("report.html")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
