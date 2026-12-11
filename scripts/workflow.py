#!/usr/bin/env python3
"""Autopilot: run every step in the right order, with no further commands from you, then print and save the final summary.

  python3 swing.py run                 # auto: full weekly pass if the last scan is older than 6 days (or missing), else the daily pass
  python3 swing.py weekly              # force the full pass:  universe -> regime -> scan -> fundamentals -> patterns -> shortlist -> time machine
                                       #                       -> news -> bulk/block deals -> delivery -> risk plan -> monitor -> alerts -> report
  python3 swing.py daily               # quick pass:           regime -> deals -> delivery -> news -> monitor -> alerts -> report
  options: --dry-run (show the plan)  --strict (block the shortlist if fundamentals are missing instead of making an unvetted watchlist)
           --stop-on-error (stop at the first failure; default is to carry on and report what failed)

A step that fails does not stop independent steps; steps that depend on it are marked 'blocked'. At the end it writes
trader/report.html (open in a browser) and prints: what it did, what to buy and when, what to do with holdings, when to sell.
The fundamentals step fetches Screener.in public pages into trader/fundamentals.csv (your own export wins while fresh); if that fails and no
CSV exists, the shortlist is labelled WATCHLIST ONLY (with --strict it is blocked instead).
Never places orders. Not financial advice.
"""
import argparse
import datetime
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SWING = os.path.join(HERE, "swing.py")
sys.path.insert(0, HERE)
import trader_common as tc  # noqa: E402

TAIL = 14
# Steps that read or write one person's money (ledger, sizing, news for their holdings, alerts). With profiles in use they run once per
# profile after the shared market steps; everything else (scan, fundamentals, patterns, shortlist, deals...) runs once for everybody.
PERSONAL_STEPS = {"track update", "news", "funds", "risk plan", "track log", "monitor", "alerts", "live check"}


def exists(name):
    return os.path.exists(tc.path(name))


def age_days(name):
    p = tc.path(name)
    return (time.time() - os.path.getmtime(p)) / 86400.0 if os.path.exists(p) else None


def has_positions():
    return bool((tc.read_json("portfolio.json") or {}).get("positions"))


def has_ledger():
    return "capital0" in (tc.read_json("portfolio.json") or {})


def choose_mode():
    a = age_days("scan.json")
    return "weekly" if a is None or a > 6 else "daily"


def S(name, argv, requires=(), skip=None, ok_if_skipped=False, note="", fallback=None):
    """fallback: {"when_missing": [step names], "argv": [...], "note": "..."} runs instead of blocking when only those requirements are unmet."""
    return {"name": name, "argv": argv, "requires": list(requires), "skip": skip, "ok_if_skipped": ok_if_skipped, "note": note, "fallback": fallback}


def holidays_step():
    return S("holidays", ["feeds", "holidays"], skip="holiday list refreshed recently" if (age_days("holidays.csv") or 99) < 30 else None, ok_if_skipped=True)


def track_update_step():
    return S("track update", ["track", "update"], skip=None if exists("recommendations.csv") else "no recommendations logged yet", ok_if_skipped=True)


def build_plan(mode, strict=False):
    unvetted_fallback = None if strict else {
        "when_missing": ["fundamentals"], "argv": ["scan", "shortlist", "--skip-fundamentals"],
        "note": "UNVETTED: fundamentals missing (fetch and CSV both unavailable), so this is a watchlist, not a buy list"}
    if mode == "weekly":
        steps = [
            S("universe", ["scan", "universe"], skip="already downloaded recently" if (age_days("universe.csv") or 99) < 30 else None, ok_if_skipped=True),
            holidays_step(),
            S("regime", ["scan", "regime"]),
            S("scan", ["scan", "scan"], requires=["universe"]),
            S("freshness", ["freshness"], requires=["scan"]),
            track_update_step(),
            S("fundamentals fetch", ["fundamentals", "fetch"], requires=["scan"]),
            S("fundamentals", ["fundamentals", "score"], requires=["scan"]),            # scores whatever CSV exists, even if the fetch failed
            S("fundamentals status", ["fundamentals", "status"]),
            S("results dates", ["feeds", "meetings"]),
            S("patterns", ["patterns", "scan"], requires=["scan"]),
            S("shortlist", ["scan", "shortlist"], requires=["scan", "patterns", "fundamentals"], fallback=unvetted_fallback),
            S("time machine", ["timemachine", "run"], requires=["shortlist"]),
            S("news", ["news", "scan"], requires=["shortlist"]),
            S("deals", ["insider", "fetch"]),
            S("insider check", ["insider", "check"], requires=["shortlist"]),
            S("delivery", ["india", "delivery", "fetch"]),
            S("funds", ["funds", "sync"], skip=None if has_ledger() else "no ledger yet (swing.py broker init --capital N)"),
            S("risk plan", ["risk", "check"], requires=["shortlist"]),
            S("track log", ["track", "log"], requires=["shortlist"]),
            S("monitor", ["monitor"], skip=None if has_positions() else "no open positions"),
            S("alerts", ["alerts", "check"], skip=None if (has_positions() or exists("shortlist.json")) else "nothing to watch"),
        ]
        return steps
    if mode == "daily":
        return [
            holidays_step(),
            S("regime", ["scan", "regime"]),
            S("freshness", ["freshness"], requires=["regime"]),
            track_update_step(),
            S("deals", ["insider", "fetch"]),
            S("delivery", ["india", "delivery", "fetch"]),
            S("news", ["news", "scan"], skip=None if (has_positions() or exists("shortlist.json")) else "nothing to watch"),
            S("funds", ["funds", "sync"], skip=None if has_ledger() else "no ledger yet (swing.py broker init --capital N)"),
            S("monitor", ["monitor"], skip=None if has_positions() else "no open positions"),
            S("alerts", ["alerts", "check"], skip=None if (has_positions() or exists("shortlist.json")) else "nothing to watch"),
        ]
    raise ValueError(mode)


class Result:
    def __init__(self, rc, tail=None):
        self.returncode, self.tail = rc, tail or []


def stream_runner(argv, timeout=3600):
    """Run `swing.py <argv>`, echo its output live and keep the last lines."""
    proc = subprocess.Popen([sys.executable, SWING] + argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
    tail = []
    start = time.time()
    for line in proc.stdout:
        sys.stdout.write("   | " + line)
        tail.append(line.rstrip())
        tail = tail[-TAIL:]
        if time.time() - start > timeout:
            proc.kill()
            tail.append("(killed: step exceeded %d s)" % timeout)
            break
    proc.wait()
    return Result(proc.returncode, tail)


def run_plan(steps, dry_run=False, stop_on_error=False, runner=stream_runner, prior_status=None):
    """prior_status: {step name: status} from an earlier plan (the shared market steps), so personal steps can depend on them."""
    status = dict(prior_status or {})
    results = []
    halted = False
    for st in steps:
        name, t0 = st["name"], time.time()
        rec = {"name": name, "cmd": "swing.py " + " ".join(st["argv"]), "seconds": 0.0, "tail": []}
        bad = [r for r in st["requires"] if not (status.get(r, "").startswith("ok") or status.get(r, "") == "dry run"
                                                 or (status.get(r, "") == "skipped" and r in ok_skipped(steps)))]
        argv, note, fb = st["argv"], st["note"], st.get("fallback")
        if bad and fb and set(bad) <= set(fb["when_missing"]):
            argv, note, bad = fb["argv"], fb["note"], []
            rec["cmd"] = "swing.py " + " ".join(argv)
        if halted:
            rec["status"] = "blocked: an earlier step failed"
        elif st["skip"]:
            rec["status"] = "skipped"
            rec["why"] = st["skip"]
            print("-- skip %s (%s)" % (name, st["skip"]))
        elif bad:
            rec["status"] = "blocked: needs %s" % ", ".join(bad)
            print("-- blocked %s (needs %s)" % (name, ", ".join(bad)))
        elif dry_run:
            rec["status"] = "dry run"
            print("== would run: %s" % rec["cmd"])
        else:
            print("\n== %s: %s" % (name, rec["cmd"]))
            if note:
                print("   NOTE: " + note)
            try:
                r = runner(argv)
                rec["tail"] = getattr(r, "tail", [])
                rec["status"] = "ok" if r.returncode == 0 else "FAILED (exit code %d)" % r.returncode
            except Exception as e:  # noqa: BLE001
                rec["status"] = "FAILED (%s)" % e
            if rec["status"].startswith("FAILED") and stop_on_error:
                halted = True
        rec["seconds"] = time.time() - t0
        if note and rec["status"] == "ok":
            rec["note"] = note
        status[name] = rec["status"] if rec["status"] != "skipped" else "skipped"
        results.append(rec)
    return results


def ok_skipped(steps):
    return {s["name"] for s in steps if s["ok_if_skipped"]}


def market_hours_note():
    now = tc.now_ist()
    if now.weekday() < 5 and (9, 15) <= (now.hour, now.minute) < (15, 45):
        return "The NSE session is still open: today's candle is excluded, so everything below is as of the previous close. Run again after 4 PM IST."
    return None


def intake_portfolio(args, interactive=None, ask=input):
    """Portfolio intake before every run. Uses a file given with --portfolio, else the saved ledger, else asks (only when a person is at the
    keyboard) for a holdings CSV; Enter skips. Without any portfolio the portfolio steps are skipped, nothing fails. Returns a one-line status."""
    interactive = sys.stdin.isatty() and not args.no_prompt if interactive is None else interactive
    import broker
    cfg, risk = tc.load_config(), broker.load_risk()
    if args.portfolio:
        pf, skipped, _ = broker.import_holdings(args.portfolio, args.cash or 0.0, True, "live", cfg, risk)
        return "Portfolio loaded from %s: %d holding(s), cash Rs %s." % (args.portfolio, len(pf["positions"]), broker.inr(pf["cash"]))
    if has_ledger():
        pf = tc.read_json("portfolio.json")
        return "Using your saved portfolio: %d holding(s), cash Rs %s." % (len(pf.get("positions", [])), broker.inr(pf.get("cash", 0)))
    if interactive:
        print("Do you hold any stocks right now? Give the path to a holdings CSV (columns like symbol, quantity, average price; a Zerodha/Groww export works),")
        path = ask("or press Enter to skip: ").strip().strip("'\"")
        if path:
            if not os.path.exists(path):
                return "File not found (%s): continuing without a portfolio." % path
            cash = ask("Free cash in your account in Rs (Enter = 0): ").strip().replace(",", "")
            try:
                pf, skipped, nostop = broker.import_holdings(path, float(cash or 0), False, "live", cfg, risk)
            except SystemExit as e:
                return "Could not load the file (%s): continuing without a portfolio." % e
            return "Portfolio loaded: %d holding(s), cash Rs %s.%s" % (len(pf["positions"]), broker.inr(pf["cash"]),
                                                                      (" No stop given for %s: using 7%% below average, set real ones with `broker stop`." % ", ".join(nostop)) if nostop else "")
    return "No portfolio provided: portfolio steps are skipped (add one any time with `broker import FILE`)."


def run_profile_steps(mode, args, prior_status, runner=stream_runner):
    """The personal steps for the active profile (TRADER_PROFILE), re-planned so skips reflect this profile's own ledger, then its report."""
    plan = build_plan("weekly" if mode == "all" else mode, args.strict) + [live_step()]
    personal = [s for s in plan if s["name"] in PERSONAL_STEPS]
    started = tc.now_ist()
    results = run_plan(personal, args.dry_run, args.stop_on_error, runner=runner, prior_status=prior_status)
    if not args.dry_run:
        tc.write_json("personal_run_log.json", {"profile": tc.active_profile(), "started": started.isoformat(timespec="seconds"),
                                                 "finished": tc.now_ist().isoformat(timespec="seconds"), "steps": results})
    return results


def run_with_profiles(steps, mode, args, started, warn, reg, runner=stream_runner):
    """Shared market steps once, then every profile's personal steps and report. Returns (all results, the active profile's report data)."""
    market = [s for s in steps if s["name"] not in PERSONAL_STEPS]
    results = run_plan(market, args.dry_run, args.stop_on_error, runner=runner)
    if not args.dry_run:
        tc.write_json("run_log.json", {"mode": mode, "started": started.isoformat(timespec="seconds"), "finished": tc.now_ist().isoformat(timespec="seconds"),
                                       "market_open_warning": warn, "steps": results})
    prior = {r["name"]: r["status"] for r in results}
    import report
    keep = os.environ.get("TRADER_PROFILE")
    active, d = reg.get("active"), None
    try:
        for p in reg["profiles"]:
            os.environ["TRADER_PROFILE"] = p["id"]
            print("\n" + "-" * 70 + "\nProfile: %s\n" % p["name"] + "-" * 70)
            mine = run_profile_steps(mode, args, prior, runner=runner)
            results = results + [dict(r, profile=p["id"]) for r in mine]
            if not args.dry_run:
                dd = report.write_report()
                if p["id"] == (keep or active):
                    d = dd
    finally:
        if keep is None:
            os.environ.pop("TRADER_PROFILE", None)
        else:
            os.environ["TRADER_PROFILE"] = keep
    if args.dry_run:
        print("\n(dry run: nothing executed)")
    return results, d


def validation_step():
    import validate
    v = tc.read_json("backtest_verdict.json")
    fresh = bool(v) and validate.status_line(v, tc.load_config())[1] != "warn"     # warn = missing, stale or too few trades: run again
    return S("validate", ["backtest", "validate"], skip="rules were validated recently" if fresh else None, ok_if_skipped=True,
             note="Runs the 5-year backtest and pass/fail gates: this one takes several minutes. It repeats only when the verdict is missing or older than 45 days.")


def live_step():
    return S("live check", ["confirm"], skip=None if market_hours_note() else "market is closed", ok_if_skipped=True)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("mode", nargs="?", default="auto", choices=["auto", "weekly", "daily", "all"])
    ap.add_argument("--portfolio", help="holdings CSV to load (replaces the saved portfolio)")
    ap.add_argument("--cash", type=float, help="free cash in Rs, used with --portfolio")
    ap.add_argument("--no-prompt", action="store_true", help="never ask questions (scheduled runs)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--strict", action="store_true")
    ap.add_argument("--stop-on-error", action="store_true")
    args = ap.parse_args(argv)
    mode = choose_mode() if args.mode == "auto" else args.mode
    warn = market_hours_note()
    print("Mode: %s%s" % (mode, " (chosen automatically)" if args.mode == "auto" else ""))
    if warn:
        print("NOTE: " + warn)
    if not args.dry_run:
        print(intake_portfolio(args) + "\n")
    started = tc.now_ist()
    steps = build_plan("weekly" if mode == "all" else mode, args.strict)
    if mode == "all":
        steps = steps + [validation_step()]
    steps = steps + [live_step()]
    reg = tc.profiles()
    if reg:
        results, d = run_with_profiles(steps, mode, args, started, warn, reg)
    else:
        results = run_plan(steps, args.dry_run, args.stop_on_error, runner=stream_runner)
        log = {"mode": mode, "started": started.isoformat(timespec="seconds"), "finished": tc.now_ist().isoformat(timespec="seconds"),
               "market_open_warning": warn, "steps": results}
        if args.dry_run:
            print("\n(dry run: nothing executed)")
            return 0
        tc.write_json("run_log.json", log)
        import report
        d = report.write_report()
    if d is None:
        return 0
    print("\n" + "=" * 70 + "\nFINAL SUMMARY\n" + "=" * 70)
    print(report.render_md(d))
    print("\nSaved: %s (open in a browser) and %s" % (os.path.abspath(tc.path("report.html")), os.path.abspath(tc.path("report.md"))))
    failed = [r["name"] for r in results if r["status"].startswith("FAILED")]
    if failed:
        print("\nSome steps failed: %s. Run `python3 swing.py doctor` to check your data sources." % ", ".join(failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
