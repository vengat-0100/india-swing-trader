#!/usr/bin/env python3
"""Check that this machine can reach each data source the tools use, and that the parsers still understand what comes back.

  python3 swing.py doctor

PASS = works. FAIL = does not (the message says what stops working and the manual fallback). INFO = optional files.
Run it first on a new machine, and send the output if something fails: it tells us which unofficial feed changed.
"""
import argparse
import datetime
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import trader_common as tc  # noqa: E402


def check_python():
    ok = sys.version_info >= (3, 8)
    return ("PASS" if ok else "FAIL", "Python %d.%d.%d" % sys.version_info[:3], "" if ok else "Python 3.8+ is required.")


def check_writable():
    try:
        p = tc.path(".doctor_write_test")
        with open(p, "w") as f:
            f.write("ok")
        os.remove(p)
        return "PASS", "can write to %s" % os.path.abspath(tc.trader_dir()), ""
    except OSError as e:
        return "FAIL", "cannot write to the trader folder: %s" % e, "Run from a folder you can write to, or set TRADER_DIR."


def check_prices(fetch, sym, label):
    try:
        bars = fetch(sym, "6mo")
        n = len(bars)
        ok = n >= 60 and bars[-1]["c"] > 0
        return ("PASS" if ok else "FAIL", "%s: %d daily bars, last %s" % (label, n, bars[-1]["d"] if n else "-"),
                "" if ok else "Too few bars: scanning and backtests will not work.")
    except Exception as e:  # noqa: BLE001
        return "FAIL", "%s: %s" % (label, str(e)[:140]), "Without price data nothing can run. Check the internet connection; Yahoo may be rate-limiting (wait and retry)."


def check_mcp(cfg, history=None):
    import nse_mcp
    history = history or nse_mcp.history
    if cfg.get("data_source", "auto") == "yahoo":
        return "INFO", "NSE MCP not used (data_source = yahoo)", ""
    try:
        b = history("RELIANCE", "1mo", cfg)
        return "PASS", "NSE MCP history (RELIANCE): %d bars, last %s" % (len(b), b[-1]["d"]), ""
    except Exception as e:  # noqa: BLE001
        return "FAIL", "NSE MCP: %s" % str(e)[:140], "Run `swing.py mcp probe` and send trader/mcp_probe/*.json; the bot falls back to Yahoo meanwhile."


def check_universe(get, cfg):
    import scan
    try:
        rows = scan.parse_universe(get(cfg["universe_url"]).decode("utf-8-sig"))
        ok = len(rows) >= 400
        return ("PASS" if ok else "FAIL", "Nifty 500 list: %d symbols" % len(rows),
                "" if ok else "Download the Nifty 500 CSV from niftyindices.com and run: swing.py scan universe --file FILE")
    except Exception as e:  # noqa: BLE001
        return "FAIL", "Nifty 500 list: %s" % str(e)[:140], "Download the Nifty 500 CSV from niftyindices.com and run: swing.py scan universe --file FILE"


def check_news(get):
    import news
    try:
        items = news.parse_rss(get(news.rss_url("Reliance Industries share price NSE when:7d")).decode("utf-8", "replace"))
        return ("PASS" if items else "FAIL", "Google News RSS: %d headlines" % len(items), "" if items else "News screening will be empty.")
    except Exception as e:  # noqa: BLE001
        return "FAIL", "Google News RSS: %s" % str(e)[:140], "News check unavailable; read headlines manually before buying."


def check_deals(get):
    import insider
    try:
        import csv
        text, err = None, None
        for url in insider.URLS["bulk"]:  # a primary and a mirror address: try each in turn, as insider fetch does
            try:
                text = get(url).decode("utf-8-sig", "replace")
                break
            except Exception as e:  # noqa: BLE001
                err = e
        if text is None:
            raise err
        rows = list(csv.DictReader(text.splitlines()))
        deals, _ = insider.parse_deals(rows, "bulk") if rows else ([], 0)
        return "PASS", "NSE bulk-deal file reachable: %d deals parsed (it may be empty on quiet days)" % len(deals), ""
    except Exception as e:  # noqa: BLE001
        return "FAIL", "NSE bulk-deal file: %s" % str(e)[:140], "Download the CSV manually and run: swing.py insider import FILE --kind bulk"


def check_delivery(get, holidays=None):
    import india
    d = tc.now_ist().date()
    tried = 0
    for back in range(0, 8):
        day = d - datetime.timedelta(days=back)
        if not india.is_session(day, holidays or set()):
            continue
        for tpl in india.DELIV_URLS:
            tried += 1
            try:
                rows = india.parse_bhavcopy(get(tpl % day.strftime("%d%m%Y")).decode("utf-8-sig", "replace"))
                if len(rows) > 100:
                    return "PASS", "NSE delivery file for %s: %d stocks" % (day, len(rows)), ""
            except Exception:  # noqa: BLE001
                continue
        if tried >= 6:
            break
    return "FAIL", "NSE delivery (bhavcopy) file not reachable", "Optional. Delivery % will be missing; import a downloaded file with: swing.py india delivery import FILE"


def info_files():
    out = []
    for name, why in (("fundamentals.csv", "needed for the fundamentals gate (`swing.py fundamentals fetch`, or export from Screener.in)"), ("events.csv", "results dates for the earnings blackout"),
                      ("holidays.csv", "NSE holidays for exact time-exit dates"), ("surveillance.csv", "ASM/GSM lists to exclude"),
                      ("portfolio.json", "your positions (created by `swing.py broker init`)")):
        out.append(("PASS" if os.path.exists(tc.path(name)) else "INFO", "%s %s" % (name, "present" if os.path.exists(tc.path(name)) else "not found"), "" if os.path.exists(tc.path(name)) else why))
    return out


def run_checks(fetch, get, cfg, mcp_history=None):
    res = [("python", *check_python()), ("writable", *check_writable()),
           ("prices", *check_prices(fetch, "RELIANCE", "Yahoo Finance (RELIANCE.NS)")),
           ("benchmark", *check_prices(fetch, cfg["benchmark"], "Benchmark %s" % cfg["benchmark"])),
           ("nse_mcp", *check_mcp(cfg, mcp_history)),
           ("universe", *check_universe(get, cfg)), ("news", *check_news(get)), ("deals", *check_deals(get)), ("delivery", *check_delivery(get))]
    for line in info_files():
        res.append(("file", *line))
    return res


def main(argv=None):
    argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter).parse_args(argv)
    cfg = tc.load_config()

    def fetch(sym, rng):
        return tc._download_yahoo(sym, rng)

    def get(url):
        return tc.http_get(url, retries=2, headers={"Referer": "https://www.nseindia.com/"})

    res = run_checks(fetch, get, cfg)
    for name, status, msg, fix in res:
        print("%-5s %s%s" % (status, msg, ("\n       -> " + fix) if fix else ""))
    tc.write_json("doctor.json", {"generated": tc.now_ist().isoformat(timespec="seconds"), "checks": [{"name": n, "status": s, "message": m, "fix": f} for n, s, m, f in res]})
    core_ok = all(s == "PASS" for n, s, _, _ in res if n in ("python", "writable", "prices", "benchmark"))
    fails = [n for n, s, _, _ in res if s == "FAIL"]
    print("\n%s" % ("Core data works. " + (("Optional feeds failing: %s (manual fallbacks above)." % ", ".join(fails)) if fails else "All feeds work.") if core_ok
                   else "Core price data is NOT working: fix the first FAIL above before running anything."))
    return 0 if core_ok else 1


if __name__ == "__main__":
    sys.exit(main())
