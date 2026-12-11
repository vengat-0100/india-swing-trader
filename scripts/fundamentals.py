#!/usr/bin/env python3
"""Fundamental quality scorer for Indian stocks.

Reads trader/fundamentals.csv (fetched automatically from Screener.in public pages, exported from Screener.in, or filled by hand)
and scores each stock 0-100 against quality rules, with separate rules for banks/NBFCs and hard red flags.

  python3 swing.py fundamentals fetch                    # fill/refresh the CSV for scan candidates, shortlist and holdings
  python3 swing.py fundamentals fetch --tickers TCS,INFY
  python3 swing.py fundamentals template                 # writes a blank CSV with the right columns
  python3 swing.py fundamentals score --csv trader/fundamentals.csv
  python3 swing.py fundamentals score --csv x.csv --tickers TCS,INFY
  python3 swing.py fundamentals show TCS
  python3 swing.py fundamentals status                   # how old is the CSV, which shortlist/holdings stocks are missing from it

Output: trader/fundamentals.json. Not financial advice.
"""
import argparse
import datetime
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import trader_common as tc  # noqa: E402

FIELDS = ["symbol", "name", "sector", "sector_type", "roce", "roe", "roa", "debt_to_equity", "interest_coverage",
          "sales_cagr_3y", "profit_cagr_3y", "sales_yoy_q", "pat_yoy_q", "cfo", "net_profit", "cfo_to_pat",
          "piotroski", "promoter_holding", "promoter_holding_change", "promoter_pledge", "pe", "sector_pe",
          "gnpa", "car"]

# Normalised header (lowercase, letters/digits only) -> our field. Verify on your first export:
# the script prints any column it could not map.
ALIASES = {
    "symbol": ["symbol", "nsecode", "nsesymbol", "ticker"],
    "name": ["name", "companyname"],
    "sector": ["sector", "industry"],
    "sector_type": ["sectortype"],
    "roce": ["roce", "returnoncapitalemployed"],
    "roe": ["roe", "returnonequity"],
    "roa": ["roa", "returnonassets"],
    "debt_to_equity": ["debttoequity", "debtequity", "deratio"],
    "interest_coverage": ["interestcoverageratio", "interestcoverage"],
    "sales_cagr_3y": ["salesgrowth3years", "salescagr3y", "revenuegrowth3years"],
    "profit_cagr_3y": ["profitgrowth3years", "profitcagr3y", "patgrowth3years"],
    "sales_yoy_q": ["yoyquarterlysalesgrowth", "salesyoyq", "quarterlysalesgrowthyoy"],
    "pat_yoy_q": ["yoyquarterlyprofitgrowth", "patyoyq", "quarterlyprofitgrowthyoy"],
    "cfo": ["cashfromoperationslastyear", "cashfromoperations", "cfo", "operatingcashflow"],
    "net_profit": ["profitafterlastyear", "netprofitlastyear", "netprofit", "pat", "profitaftertax"],
    "cfo_to_pat": ["cfotopat", "cfopat"],
    "piotroski": ["piotroskiscore", "piotroski", "fscore"],
    "promoter_holding": ["promoterholding"],
    "promoter_holding_change": ["changeinpromoterholding", "promoterholdingchange", "changeinpromoterholding3years"],
    "promoter_pledge": ["pledgedpercentage", "promoterpledge", "pledge"],
    "pe": ["pricetoearning", "pe", "stockpe"],
    "sector_pe": ["industrype", "sectorpe"],
    "gnpa": ["grossnpa", "gnpa"],
    "car": ["capitaladequacyratio", "car"],
    "source": ["source"],                   # per-row bookkeeping written by `fetch`: manual / screener_page, and the date the row was read
    "as_of": ["asof"],
}
# Screener.in sector (NSE's own sector classification) -> NSE sectoral index whose official P/E stands in for "sector P/E".
# Sectors without a matching index fall back to the median P/E of same-sector rows in the CSV (see score_row).
SECTOR_INDEX = {"information technology": "NIFTY IT", "financial services": "NIFTY FINANCIAL SERVICES",
                "fast moving consumer goods": "NIFTY FMCG", "healthcare": "NIFTY HEALTHCARE INDEX",
                "automobile and auto components": "NIFTY AUTO", "metals & mining": "NIFTY METAL", "realty": "NIFTY REALTY",
                "oil gas & consumable fuels": "NIFTY OIL & GAS", "media entertainment & publication": "NIFTY MEDIA",
                "consumer durables": "NIFTY CONSUMER DURABLES", "chemicals": "NIFTY CHEMICALS", "power": "NIFTY ENERGY"}
FETCHED_SOURCES = ("screener_page", "screener_mcp")   # rows written by `fetch` (a manual export is never in this list)
FETCH_REFRESH_DAYS = 7       # a fetched row is re-read after this many days
FETCH_DELAY_S = 2.0          # pause between page requests (be polite to Screener.in)
RATE_LIMIT_WAITS_S = (30, 60)  # on HTTP 429 wait this long, then retry the same page; afterwards the pace slows down
LOOKUP = {a: f for f, al in ALIASES.items() for a in al}
FINANCIAL_WORDS = ("bank", "nbfc", "finance", "financial", "insurance", "housing finance", "lending")


def norm(h):
    return re.sub(r"[^a-z0-9]", "", (h or "").lower())


def num(x):
    if x is None:
        return None
    s = str(x).strip().replace(",", "").replace("%", "").replace("\u20b9", "").replace("Cr.", "").strip()
    if s in ("", "-", "NA", "N/A", "nan", "None"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def map_row(raw):
    out, unmapped = {}, []
    for k, v in raw.items():
        f = LOOKUP.get(norm(k))
        if f:
            out[f] = v
        elif k:
            unmapped.append(k)
    return out, unmapped


def is_financial(r):
    st = (r.get("sector_type") or "").strip().lower()
    if st:
        return st.startswith("fin")
    sec = (r.get("sector") or "").lower()
    return any(w in sec for w in FINANCIAL_WORDS)


def clamp(x, lo, hi):
    return max(lo, min(hi, x))


def score_row(r, cfg, medians=None):
    """r: dict of parsed numbers/strings -> result dict.
    medians: {field: sector median} (only for sectors with enough peers). A stock that misses an absolute bar still
    passes ROCE/ROE/growth rules if it is well above its own sector median and not far below the bar."""
    c = cfg["fundamentals"]
    n = {k: num(r.get(k)) for k in FIELDS if k not in ("symbol", "name", "sector", "sector_type")}
    if n["cfo_to_pat"] is None and n["cfo"] is not None and n["net_profit"]:
        n["cfo_to_pat"] = n["cfo"] / n["net_profit"]
    fin = is_financial(r)
    both_q = None
    if n["sales_yoy_q"] is not None and n["pat_yoy_q"] is not None:
        both_q = n["sales_yoy_q"] > 0 and n["pat_yoy_q"] > 0

    rules = []  # (label, points, value, passed or None when data missing)

    def rule(label, pts, value, test, rel=None, thr=None):
        ok = None if value is None else bool(test(value))
        if ok is False and rel and thr and medians and medians.get(rel, 0) > 0:
            if value >= c["sector_rel_mult"] * medians[rel] and value >= c["sector_rel_floor"] * thr:
                ok, label = True, label + " (via sector median %.1f)" % medians[rel]
        rules.append((label, pts, value, ok))

    if fin:
        rule("ROA >= %.1f%%" % c["fin_min_roa"], 20, n["roa"], lambda v: v >= c["fin_min_roa"])
        rule("ROE >= %d%%" % c["fin_min_roe"], 15, n["roe"], lambda v: v >= c["fin_min_roe"], "roe", c["fin_min_roe"])
        rule("Gross NPA <= %.1f%%" % c["fin_max_gnpa"], 15, n["gnpa"], lambda v: v <= c["fin_max_gnpa"])
        rule("Capital adequacy >= %d%%" % c["fin_min_car"], 10, n["car"], lambda v: v >= c["fin_min_car"])
        rule("3y revenue growth >= %d%%" % c["min_sales_cagr_3y"], 10, n["sales_cagr_3y"], lambda v: v >= c["min_sales_cagr_3y"], "sales_cagr_3y", c["min_sales_cagr_3y"])
        rule("3y profit growth >= %d%%" % c["min_profit_cagr_3y"], 10, n["profit_cagr_3y"], lambda v: v >= c["min_profit_cagr_3y"], "profit_cagr_3y", c["min_profit_cagr_3y"])
        rules.append(("Latest quarter revenue and profit both growing YoY", 10, both_q, None if both_q is None else both_q))
        rule("Promoter pledge <= %d%%" % c["max_pledge"], 5, n["promoter_pledge"], lambda v: v <= c["max_pledge"])
        rule("Promoter holding not falling (>-%dpp)" % c["max_promoter_drop_pp"], 5, n["promoter_holding_change"],
             lambda v: v >= -c["max_promoter_drop_pp"])
    else:
        rule("ROCE >= %d%%" % c["min_roce"], 15, n["roce"], lambda v: v >= c["min_roce"], "roce", c["min_roce"])
        rule("Debt/equity <= %.1f" % c["max_debt_to_equity"], 10, n["debt_to_equity"], lambda v: v <= c["max_debt_to_equity"])
        rule("Interest cover >= %.0fx" % c["min_interest_coverage"], 5, n["interest_coverage"], lambda v: v >= c["min_interest_coverage"])
        rule("3y sales growth >= %d%%" % c["min_sales_cagr_3y"], 10, n["sales_cagr_3y"], lambda v: v >= c["min_sales_cagr_3y"], "sales_cagr_3y", c["min_sales_cagr_3y"])
        rule("3y profit growth >= %d%%" % c["min_profit_cagr_3y"], 10, n["profit_cagr_3y"], lambda v: v >= c["min_profit_cagr_3y"], "profit_cagr_3y", c["min_profit_cagr_3y"])
        rules.append(("Latest quarter sales and profit both growing YoY", 10, both_q, None if both_q is None else both_q))
        rule("Cash from operations / profit >= %.1f" % c["min_cfo_to_pat"], 15, n["cfo_to_pat"], lambda v: v >= c["min_cfo_to_pat"])
        rule("Piotroski F-score >= %d" % c["min_piotroski"], 10, n["piotroski"], lambda v: v >= c["min_piotroski"])
        rule("Promoter pledge <= %d%%" % c["max_pledge"], 5, n["promoter_pledge"], lambda v: v <= c["max_pledge"])
        rule("Promoter holding not falling (>-%dpp)" % c["max_promoter_drop_pp"], 5, n["promoter_holding_change"],
             lambda v: v >= -c["max_promoter_drop_pp"])
        pe_ok = None
        sector_pe, pe_label = n["sector_pe"], ""
        if not sector_pe and medians and medians.get("pe", 0) > 0:
            sector_pe, pe_label = medians["pe"], " (median of this file's sector peers %.1f)" % medians["pe"]
        if n["pe"] is not None and sector_pe:
            pe_ok = n["pe"] <= c["max_pe_vs_sector"] * sector_pe
        rules.append(("P/E within %.1fx of sector P/E%s" % (c["max_pe_vs_sector"], pe_label), 5,
                      None if pe_ok is None else n["pe"], pe_ok))
    total = sum(p for _, p, _, _ in rules)
    avail = sum(p for _, p, _, ok in rules if ok is not None)
    earned = sum(p for _, p, _, ok in rules if ok)
    coverage = avail / total if total else 0.0
    score = round(100.0 * earned / avail, 1) if avail else 0.0

    flags = []
    if n["promoter_pledge"] is not None and n["promoter_pledge"] > c["hard_max_pledge"]:
        flags.append("Promoter pledge %.0f%% (hard limit %d%%)" % (n["promoter_pledge"], c["hard_max_pledge"]))
    if n["promoter_holding_change"] is not None and n["promoter_holding_change"] < -c["hard_promoter_drop_pp"]:
        flags.append("Promoter holding down %.1fpp" % -n["promoter_holding_change"])
    if not fin and n["cfo_to_pat"] is not None and n["cfo_to_pat"] < c["hard_min_cfo_to_pat"]:
        flags.append("Profit not backed by cash (CFO/PAT %.2f)" % n["cfo_to_pat"])
    if not fin and n["interest_coverage"] is not None and n["interest_coverage"] < c["hard_min_interest_coverage"]:
        flags.append("Weak interest cover (%.1fx)" % n["interest_coverage"])
    if n["pat_yoy_q"] is not None and n["pat_yoy_q"] < c["hard_min_pat_yoy_q"]:
        flags.append("Latest quarter profit down %.0f%% YoY" % -n["pat_yoy_q"])

    if flags:
        verdict = "FAIL"
    elif coverage < c["min_coverage"]:
        verdict = "INCOMPLETE"
    elif score >= c["pass_score"]:
        verdict = "PASS"
    elif score >= c["watch_score"]:
        verdict = "WATCH"
    else:
        verdict = "FAIL"

    earn = 0.0
    parts = []
    if n["pat_yoy_q"] is not None:
        parts.append(clamp(n["pat_yoy_q"] * 2, 0, 100))
    if n["sales_yoy_q"] is not None:
        parts.append(clamp(n["sales_yoy_q"] * 4, 0, 100))
    if parts:
        earn = round(sum(parts) / len(parts), 1)
    return {"score": score, "coverage": round(coverage, 2), "verdict": verdict, "flags": flags, "type": "financial" if fin else "general",
            "earnings_score": earn,
            "rules": [{"rule": lbl, "points": p, "value": v, "pass": ok} for lbl, p, v, ok in rules]}


def sector_medians(rows, cfg):
    """{sector: {field: median}} for sectors with at least sector_min_peers rows holding that field."""
    import statistics
    c = cfg["fundamentals"]
    by = {}
    for r in rows:
        sec = (r.get("sector") or "").strip().lower()
        if sec:
            by.setdefault(sec, []).append(r)
    out = {}
    for sec, rs in by.items():
        for f in ("roce", "roe", "sales_cagr_3y", "profit_cagr_3y", "pe"):
            vals = [x for x in (num(r.get(f)) for r in rs) if x is not None]
            if len(vals) >= c["sector_min_peers"]:
                out.setdefault(sec, {})[f] = statistics.median(vals)
    return out


def cmd_template(args, cfg):
    p = tc.path("fundamentals.csv")
    if os.path.exists(p) and not args.force:
        print(p, "already exists (use --force to overwrite)")
        return 1
    with open(p, "w", encoding="utf-8") as f:
        f.write(",".join(FIELDS) + "\n")
    print("Wrote blank template", p)
    return 0


def load_rows(csv_path):
    rows, unmapped = [], set()
    for raw in tc.read_csv_rows(csv_path):
        m, um = map_row(raw)
        unmapped.update(um)
        if m.get("symbol"):
            m["symbol"] = m["symbol"].strip().upper()
            rows.append(m)
    return rows, sorted(unmapped)


def cmd_score(args, cfg):
    p = args.csv or tc.path("fundamentals.csv")
    if not os.path.exists(p):
        sys.exit("CSV not found: %s. Run `template` or export from Screener.in (see SKILL.md)." % p)
    rows, unmapped = load_rows(p)
    if not rows:
        sys.exit("No rows with a symbol column (NSE Code / Symbol). Add an NSE Code column to your export.")
    want = {t.strip().upper() for t in args.tickers.split(",")} if args.tickers else None
    meds = sector_medians(rows, cfg)
    results = {}
    for r in rows:
        if want and r["symbol"] not in want:
            continue
        res = score_row(r, cfg, meds.get((r.get("sector") or "").strip().lower()))
        res["name"] = r.get("name", "")
        results[r["symbol"]] = res
    tc.write_json("fundamentals.json", {"generated": tc.now_ist().isoformat(timespec="seconds"), "source_csv": p, "results": results})
    if unmapped:
        print("Columns not used (check the mapping if one of these should count):", ", ".join(unmapped))
    counts = {}
    for r in results.values():
        counts[r["verdict"]] = counts.get(r["verdict"], 0) + 1
    print("Scored %d stocks: %s" % (len(results), counts))
    for s, r in sorted(results.items(), key=lambda kv: -kv[1]["score"])[:20]:
        print("  %-12s %5.1f  %-10s cover %.0f%%  %s" % (s, r["score"], r["verdict"], 100 * r["coverage"], "; ".join(r["flags"])))
    return 0


def cmd_show(args, cfg):
    data = tc.read_json("fundamentals.json")
    r = (data or {}).get("results", {}).get(args.symbol.upper())
    if not r:
        sys.exit("%s not in trader/fundamentals.json" % args.symbol)
    print("%s: %s (score %.1f, coverage %.0f%%, %s rules)" % (args.symbol.upper(), r["verdict"], r["score"], 100 * r["coverage"], r["type"]))
    for x in r["rules"]:
        mark = "n/a" if x["pass"] is None else ("PASS" if x["pass"] else "FAIL")
        print("  [%-4s] %-52s value=%s" % (mark, x["rule"], x["value"]))
    for f in r["flags"]:
        print("  RED FLAG:", f)
    return 0


EXPORT_HELP = """How to refresh fundamentals:
  Automatic: python3 swing.py fundamentals fetch   (reads Screener.in public company pages; the weekly run does this for you).
  It cannot read pledge %, Piotroski or capital adequacy. For those, use a Screener.in export (rows you export always win over fetched rows):
  1. Screener.in -> Screens -> create a screen with the ratios you want (ROCE, ROE, Debt/Equity, Sales/Profit growth, Promoter holding, Pledge, P/E ...).
  2. Run it on your universe (or paste the shortlist tickers), click Export, save as trader/fundamentals.csv.
  3. python3 swing.py fundamentals score   (it prints any column it could not map).
  Refresh after each results season (about every 90 days)."""


def status(cfg, csv_path=None, today=None):
    """Age and coverage of the fundamentals CSV. Pure-ish: reads files, returns a dict."""
    import datetime
    p = csv_path or tc.path("fundamentals.csv")
    max_age = (cfg.get("fundamentals") or {}).get("max_age_days", 100)
    out = {"max_age_days": max_age, "path": p}
    if not os.path.exists(p):
        out.update(exists=False, status="MISSING", text="No fundamentals file: every shortlist is a WATCHLIST only. Run `swing.py fundamentals fetch` (or export from Screener.in).")
        return out
    today = today or tc.now_ist().date()
    rows, _ = load_rows(p)
    have = {r["symbol"] for r in rows}
    want = {pk["symbol"].upper() for pk in (tc.read_json("shortlist.json") or {}).get("picks", [])}
    want |= {x["symbol"].upper() for x in (tc.read_json("portfolio.json") or {}).get("positions", [])}
    missing = sorted(want - have)
    file_date = datetime.date.fromtimestamp(os.path.getmtime(p))
    dates = [_row_date(r, file_date) for r in rows if not want or r["symbol"] in want] or [file_date]
    age = (today - min(dates)).days                       # the oldest row that matters
    out.update(exists=True, age_days=age, rows=len(rows), missing=missing, covered=len(want) - len(missing), wanted=len(want))
    problems = []
    if age > max_age:
        problems.append("the oldest data is %d days old (limit %d): run `swing.py fundamentals fetch` or re-export" % (age, max_age))
    if missing:
        problems.append("%d of %d shortlist/holding stocks are not in it (%s)" % (len(missing), len(want), ", ".join(missing[:6])))
    out["status"] = "STALE" if problems else "OK"
    out["text"] = ("Fundamentals: " + "; ".join(problems) + ".") if problems else "Fundamentals data is at most %d days old and covers all %d shortlist/holding stocks." % (age, len(want))
    return out


def cmd_status(args, cfg):
    res = status(cfg, args.csv)
    tc.write_json("fundamentals_status.json", res)
    print("%s: %s" % (res["status"], res["text"]))
    if res["status"] != "OK":
        print("\n" + EXPORT_HELP)
    return 0      # informational: the summary page shows the status; a stale file must not mark the run as failed


def _row_date(r, default):
    try:
        return datetime.date.fromisoformat((r.get("as_of") or "").strip())
    except ValueError:
        return default


def fetch_targets():
    """Symbols the system needs fundamentals for: scan candidates, shortlist picks and holdings."""
    syms = [c["symbol"] for c in (tc.read_json("scan.json") or {}).get("candidates", [])]
    syms += [pk["symbol"] for pk in (tc.read_json("shortlist.json") or {}).get("picks", [])]
    syms += [x["symbol"] for x in (tc.read_json("portfolio.json") or {}).get("positions", [])]
    return list(dict.fromkeys(x.strip().upper() for x in syms if x))


def fetch_page(symbol, get=None):
    """Consolidated page first; companies without subsidiaries only have the standalone page."""
    import screener
    get = get or (lambda u: tc.http_get(u, retries=1))        # 404 / 429 are handled by the caller, not retried blindly
    page = get(screener.url(symbol, True)).decode("utf-8", "replace")
    consolidated = screener.has_data(page)
    if not consolidated:
        page = get(screener.url(symbol, False)).decode("utf-8", "replace")
    if not screener.has_data(page):
        raise RuntimeError("no results table on the Screener.in page")
    row = screener.parse(page, symbol)
    if consolidated and row["gnpa"] is None and screener.is_lender(page):   # lenders report NPA on the standalone page only
        try:
            row["gnpa"] = screener.gross_npa(get(screener.url(symbol, False)).decode("utf-8", "replace"))
        except Exception:  # noqa: BLE001 - NPA stays "not checked"
            pass
    return row


def needs_fetch(r, today, max_age):
    """Manual rows win while fresh; fetched rows are re-read weekly."""
    if not r:
        return True
    age = (today - _row_date(r, today)).days
    return age > (FETCH_REFRESH_DAYS if r.get("source") in FETCHED_SOURCES else max_age)


def write_rows(p, rows):
    import csv
    cols = FIELDS + ["source", "as_of"]
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for r in sorted(rows.values(), key=lambda x: x["symbol"]):
            w.writerow({k: ("" if r.get(k) is None else r.get(k)) for k in cols})
    os.replace(tmp, p)                 # never leave a half-written CSV behind


def _mcp_source(cfg, mcp_client=None):
    """(client, module) when the local screener-mcp server is enabled and answering, else (None, None)."""
    try:
        import screener_mcp
        cl = mcp_client or screener_mcp.make_client(cfg)
        return (cl, screener_mcp) if screener_mcp.available(cfg, cl) else (None, None)
    except Exception:  # noqa: BLE001 - never block the page-scraping fallback
        return None, None


def fetch(symbols, cfg, get=None, sleep=time.sleep, today=None, pe_lookup=None, mcp_client=None):
    """Fill trader/fundamentals.csv for `symbols`: company data from Screener.in pages, sector P/E from the NSE MCP index valuation.
    Returns (fetched, kept, failed{symbol: error})."""
    p = tc.path("fundamentals.csv")
    today = today or tc.now_ist().date()
    max_age = cfg["fundamentals"].get("max_age_days", 100)
    rows = {}
    if os.path.exists(p):
        file_date = datetime.date.fromtimestamp(os.path.getmtime(p)).isoformat()
        for r in load_rows(p)[0]:
            r.setdefault("source", "")
            if not r["source"]:                     # a hand/Screener export: stamp it once so its age survives later rewrites
                r["source"], r["as_of"] = "manual", r.get("as_of") or file_date
            rows[r["symbol"]] = r
    fetched, kept, failed = [], [], {}
    delay = FETCH_DELAY_S
    mcp_cl, smod = _mcp_source(cfg, mcp_client)
    if mcp_cl:
        print("  Using the local screener-mcp server (adds promoter pledge and red flags).")
    flags_out = {}
    for i, sym in enumerate(symbols):
        if not needs_fetch(rows.get(sym), today, max_age):
            kept.append(sym)
            continue
        if fetched or failed:
            sleep(delay)
        row, err = None, None
        if mcp_cl:
            try:
                row, flags, warns = smod.fetch_row(sym, mcp_cl, tuple(SECTOR_INDEX))
                row.update(source="screener_mcp", as_of=today.isoformat())
                flags_out[sym] = {"date": today.isoformat(), "flags": flags}
                rows[sym] = row
                fetched.append(sym)
                print("  %-12s ok via screener-mcp (%d/%d)%s" % (sym, i + 1, len(symbols), "  [%d red flag(s)]" % len(flags) if flags else ""))
                continue
            except Exception as e:  # noqa: BLE001 - fall back to reading the page directly
                err = str(e)[:120]
                print("  %-12s screener-mcp failed (%s): trying the page directly" % (sym, err))
                row = None
        for wait in RATE_LIMIT_WAITS_S + (None,):
            try:
                row = fetch_page(sym, get)
                break
            except Exception as e:  # noqa: BLE001 - one bad page must not stop the rest; the old row (if any) is kept
                err = str(e)[:120]
                if "429" not in err or wait is None:
                    break
                print("  %-12s rate-limited by Screener.in: waiting %ds" % (sym, wait))
                sleep(wait)
                delay = max(delay, 2 * FETCH_DELAY_S)              # slower for the rest of the run
        if row is None:
            failed[sym] = err
            print("  %-12s failed: %s" % (sym, err))
            continue
        row.update(source="screener_page", as_of=today.isoformat())
        rows[sym] = row
        fetched.append(sym)
        print("  %-12s ok (%d/%d)" % (sym, i + 1, len(symbols)))
    if flags_out:
        try:
            smod.save_flags(flags_out)
        except Exception:  # noqa: BLE001 - flags are a bonus
            pass
    if fetched:
        add_sector_pe(rows, fetched, cfg, pe_lookup)
    if rows:
        write_rows(p, rows)
    return fetched, kept, failed


def add_sector_pe(rows, symbols, cfg, lookup=None):
    """Fill sector_pe on fetched rows from the NSE MCP sector index P/E (one call per sector). Returns {sector: pe or None}."""
    if lookup is None:
        import nse_mcp
        lookup = lambda ix: nse_mcp.index_pe(ix, cfg)          # noqa: E731
    got = {}
    for sym in symbols:
        r = rows.get(sym)
        if not r or r.get("source") not in FETCHED_SOURCES or num(r.get("sector_pe")):
            continue
        ix = SECTOR_INDEX.get((r.get("sector") or "").strip().lower())
        if not ix:
            continue
        if ix not in got:
            try:
                got[ix] = lookup(ix)
            except Exception as e:  # noqa: BLE001 - NSE down: the scorer falls back to the peer median
                print("  NSE sector P/E for %s unavailable: %s" % (ix, str(e)[:80]))
                got[ix] = None
        if got[ix]:
            r["sector_pe"] = got[ix]
    return got


def cmd_fetch(args, cfg):
    syms = [t.strip().upper() for t in args.tickers.split(",") if t.strip()] if args.tickers else fetch_targets()
    if not syms:
        print("Nothing to fetch: no scan candidates, shortlist or holdings yet. Run `swing.py scan scan` first or pass --tickers.")
        return 0
    print("Reading %d company page(s) from Screener.in, sector P/E from NSE (about %ds)..." % (len(syms), int(len(syms) * (FETCH_DELAY_S + 1))))
    fetched, kept, failed = fetch(syms, cfg)
    print("Fetched %d, kept %d up-to-date row(s), failed %d. Wrote %s" % (len(fetched), len(kept), len(failed), tc.path("fundamentals.csv")))
    print("Not on the public page (checked only if you add a Screener export): promoter pledge, Piotroski score, capital adequacy.")
    return 1 if failed and not fetched and not kept else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("template")
    t.add_argument("--force", action="store_true")
    s = sub.add_parser("score")
    s.add_argument("--csv")
    s.add_argument("--tickers")
    sh = sub.add_parser("show")
    sh.add_argument("symbol")
    fe = sub.add_parser("fetch", help="read fundamentals from Screener.in public pages into trader/fundamentals.csv")
    fe.add_argument("--tickers")
    st = sub.add_parser("status")
    st.add_argument("--csv")
    args = ap.parse_args(argv)
    return {"template": cmd_template, "fetch": cmd_fetch, "score": cmd_score, "show": cmd_show, "status": cmd_status}[args.cmd](args, tc.load_config())


if __name__ == "__main__":
    sys.exit(main())
