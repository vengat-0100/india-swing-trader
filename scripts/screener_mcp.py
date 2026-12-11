#!/usr/bin/env python3
"""Fundamentals from the screener-mcp server (github.com/LogeshR15/screener-mcp) running on your own machine.

The server reads Screener.in (and NSE) for you and returns structured data. This module talks to it over Streamable HTTP
(same client as the NSE MCP) and turns its replies into one fundamentals.csv row per stock. Compared with reading the pages directly it adds the
promoter PLEDGE % (from Screener's analysis) and a rule-based red-flag list, and it paces and caches requests for you.

Start the server (once per session) with HTTP transport:
    MCP_TRANSPORT=streamable-http MCP_HOST=127.0.0.1 PORT=8000 screener-mcp          # pip install screener-mcp   (no [ai] extra needed)
Then:  python3 swing.py screener probe       # checks the server, saves raw replies for one stock to trader/screener_probe/
       python3 swing.py screener flags SYM   # red flags for one stock
Used automatically by `swing.py fundamentals fetch` when config "screener_mcp.enabled" is true and the server answers.

Reply shapes were read from the server's source (every tool returns {status, data, warnings, missing_fields, ...}); they have not been run
against live Screener.in data from here, so use `screener probe` once and send me trader/screener_probe/ if a field comes out blank.
Screener.in terms apply: personal, low-volume use. Not financial advice.
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import nse_mcp  # noqa: E402
import trader_common as tc  # noqa: E402

DEFAULT_URL = "http://127.0.0.1:8000/mcp"


def conf(cfg):
    out = {"enabled": True, "url": DEFAULT_URL, "timeout": 90}
    out.update((cfg or {}).get("screener_mcp") or {})
    return out


def _unwrap(res):
    """Server envelope -> (data, warnings). Raises RuntimeError on status 'error' or no data."""
    if not isinstance(res, dict):
        raise RuntimeError("unexpected reply: %s" % str(res)[:100])
    if res.get("status") == "error" or res.get("data") is None:
        err = res.get("error") or {}
        raise RuntimeError(str(res.get("reason") or err.get("message") or "no data")[:140])
    return res["data"], list(res.get("warnings") or [])


def _rows(data):
    """{label: [values...]} from the server's {"rows":[{"label","values"}]} tables (label '+' suffix stripped)."""
    out = {}
    for r in (data or {}).get("rows", []) or []:
        lab = str(r.get("label", "")).rstrip("+ ").strip()
        if lab:
            out[lab] = r.get("values") or []
    return out


def _pick(rows, *names):
    for n in names:
        for k, v in rows.items():
            if k.lower().startswith(n.lower()):
                return v
    return None


def _num(v):
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(str(v).replace(",", "").replace("%", "").strip())
    except ValueError:
        return None


def _vals(series):
    return [_num(x) for x in (series or [])]


def _last(series):
    v = [x for x in _vals(series) if x is not None]
    return v[-1] if v else None


def _cagr3(series):
    """3-year compound growth in % from an annual series (oldest first): needs 4 positive-start points."""
    v = _vals(series)
    if len(v) < 4 or v[-1] is None or v[-4] is None or v[-4] <= 0 or v[-1] <= 0:
        return None
    return round(((v[-1] / v[-4]) ** (1 / 3.0) - 1) * 100, 1)


def _yoy(series):
    """Latest quarter vs the same quarter a year earlier (4 columns back), in %."""
    v = _vals(series)
    if len(v) < 5 or v[-1] is None or not v[-5]:
        return None
    return round(100.0 * (v[-1] - v[-5]) / abs(v[-5]), 1)


def _ratio(ov, *names):
    kr = (ov or {}).get("key_ratios") or {}
    for n in names:
        for k, v in kr.items():
            if k.lower().replace(" ", "").startswith(n.lower().replace(" ", "")):
                return _num(v)
    return None


def build_row(symbol, ov, pl, bs, cf, quarters, sh, ratios=None, prefer=()):
    """One fundamentals.csv row (fundamentals.FIELDS names) from the server's tool data. Missing values stay None."""
    sectors = (ov or {}).get("sectors") or []
    sector = next((x for x in sectors if str(x).strip().lower() in prefer), sectors[0] if sectors else "")   # prefer a name NSE has a sector index for
    row = {"symbol": symbol.upper(), "name": (ov or {}).get("name") or "",
           "sector": sector,
           "roce": _ratio(ov, "ROCE"), "roe": _ratio(ov, "ROE"), "pe": _ratio(ov, "Stock P/E", "P/E")}
    plr, bsr, cfr, qr = _rows(pl), _rows(bs), _rows(cf), _rows(quarters)
    sales = _pick(plr, "Sales", "Revenue")
    profit = _pick(plr, "Net Profit")
    row["sales_cagr_3y"], row["profit_cagr_3y"] = _cagr3(sales), _cagr3(profit)
    row["net_profit"] = _last(profit)
    row["cfo"] = _last(_pick(cfr, "Cash from Operating"))
    row["sales_yoy_q"] = _yoy(_pick(qr, "Sales", "Revenue"))
    row["pat_yoy_q"] = _yoy(_pick(qr, "Net Profit"))
    lender = any(k.lower().startswith("deposits") for k in bsr) or "financial" in " ".join(sectors).lower()
    rr = _rows(ratios) if ratios else {}
    de = _last(_pick(rr, "Debt to equity"))
    if de is None and not lender:
        borrow, eq, res = _last(_pick(bsr, "Borrowings")), _last(_pick(bsr, "Equity Capital")), _last(_pick(bsr, "Reserves"))
        if None not in (borrow, eq, res) and eq + res > 0:
            de = round(borrow / (eq + res), 2)
    if not lender:
        row["debt_to_equity"] = de
        interest, pbt = _last(_pick(plr, "Interest")), _last(_pick(plr, "Profit before tax"))
        if interest and pbt is not None:
            row["interest_coverage"] = round((pbt + interest) / interest, 1)
    assets = _last(_pick(bsr, "Total Assets", "Total"))
    if row["net_profit"] is not None and assets:
        row["roa"] = round(100.0 * row["net_profit"] / assets, 2)
    # shareholding: promoter % and its 4-quarter change; pledge from Screener's analysis
    shr = _rows(sh)
    prom = [x for x in _vals(_pick(shr, "Promoters", "Promoter")) if x is not None]
    if prom:
        row["promoter_holding"] = prom[-1]
        if len(prom) >= 5:
            row["promoter_holding_change"] = round(prom[-1] - prom[-5], 2)
    pledge = (sh or {}).get("pledge") or {}
    if pledge.get("status") == "reported":
        row["promoter_pledge"] = _num(pledge.get("pledged_pct_of_promoter_holding"))
    elif pledge.get("status") in ("not_flagged", "not_applicable"):
        row["promoter_pledge"] = 0.0 if pledge["status"] == "not_applicable" else None   # "not flagged" is not proof of zero: stays unchecked
    return row


def fetch_row(symbol, cl, prefer=()):
    """Call the five data tools for one stock. Returns (row, flags, warnings). Raises RuntimeError when the core data is unavailable."""
    warns = []

    def call(tool, **args):
        res = cl.call(tool, dict(symbol=symbol, **args))
        data, w = _unwrap(res)
        warns.extend(w)
        return data

    ov = call("get_company_overview")
    pl = call("get_financials", statement="profit_loss", years=6)
    bs = call("get_financials", statement="balance_sheet", years=6)
    cfd = call("get_financials", statement="cash_flow", years=6)
    q = call("get_quarterly_results")
    try:
        sh = call("get_shareholding_pattern")
    except Exception as e:  # noqa: BLE001 - pledge/promoter stay unchecked
        sh = None
        warns.append("shareholding unavailable: %s" % str(e)[:80])
    try:
        ratios = call("get_financials", statement="ratios", years=6)
    except Exception:  # noqa: BLE001
        ratios = None
    flags = []
    try:
        fl = call("analyze_red_flags")
        flags = fl.get("flags") or []
    except Exception as e:  # noqa: BLE001
        warns.append("red flags unavailable: %s" % str(e)[:80])
    return build_row(symbol, ov, pl, bs, cfd, q, sh, ratios, prefer), flags, warns


def available(cfg, cl=None):
    """True when the configured server answers and has the tools we need."""
    c = conf(cfg)
    if not c["enabled"]:
        return False
    try:
        cl = cl or nse_mcp.client(c["url"])
        return "get_company_overview" in cl.tools()
    except Exception:  # noqa: BLE001
        return False


def make_client(cfg):
    c = conf(cfg)
    cl = nse_mcp.McpClient(c["url"], timeout=c["timeout"])
    return cl


def save_flags(flags_by_symbol):
    p = tc.path("screener_flags.json")
    cur = tc.read_json("screener_flags.json") or {}
    cur.update(flags_by_symbol)
    tc.write_json("screener_flags.json", cur)
    return p


def cmd_probe(args, cfg):
    c = conf(cfg)
    cl = nse_mcp.McpClient(c["url"], timeout=c["timeout"])
    try:
        names = cl.tools()
    except Exception as e:  # noqa: BLE001
        print("Cannot reach the screener-mcp server at %s: %s" % (c["url"], e))
        print("Start it first:  MCP_TRANSPORT=streamable-http MCP_HOST=127.0.0.1 PORT=8000 screener-mcp   (pip install screener-mcp)")
        return 1
    need = ["get_company_overview", "get_financials", "get_quarterly_results", "get_shareholding_pattern", "analyze_red_flags"]
    miss = [n for n in need if n not in names]
    print("Server answers at %s with %d tools." % (c["url"], len(names)) + ("  MISSING: " + ", ".join(miss) if miss else "  All tools we use are present."))
    sym = (args.symbol or "TCS").upper()
    out_dir = tc.path("screener_probe")
    os.makedirs(out_dir, exist_ok=True)
    tools = [("get_company_overview", {}), ("get_financials", {"statement": "profit_loss", "years": 6}),
             ("get_financials", {"statement": "balance_sheet", "years": 6}), ("get_financials", {"statement": "cash_flow", "years": 6}),
             ("get_financials", {"statement": "ratios", "years": 6}), ("get_quarterly_results", {}),
             ("get_shareholding_pattern", {}), ("analyze_red_flags", {})]
    bad = 0
    for tool, extra in tools:
        tag = tool + ("_" + extra["statement"] if "statement" in extra else "")
        try:
            res = cl.call(tool, dict(symbol=sym, **extra))
            ok = True
        except Exception as e:  # noqa: BLE001
            res, ok = {"error": " ".join(str(e).split())[:600]}, False
            bad += 1
        with open(os.path.join(out_dir, "%s_%s.json" % (sym, tag)), "w", encoding="utf-8") as f:
            json.dump(res, f, indent=1, ensure_ascii=False)
        print("  %-34s %s" % (tag, "ok" if ok else "FAILED: " + res["error"][:90]))
    if not bad:
        try:
            row, flags, warns = fetch_row(sym, cl)
            blank = [k for k, v in row.items() if v is None]
            print("\nBuilt row for %s: %d fields filled, blank: %s" % (sym, sum(v is not None for v in row.values()), ", ".join(blank) or "none"))
        except Exception as e:  # noqa: BLE001
            print("\nCould not build a row: %s" % e)
    print("\nSaved raw replies to %s. If anything shows blank or FAILED, send me that folder." % out_dir)
    return 1 if bad == len(tools) else 0


def cmd_flags(args, cfg):
    cl = make_client(cfg)
    try:
        res = cl.call("analyze_red_flags", {"symbol": args.symbol.upper()})
        data, _ = _unwrap(res)
    except Exception as e:  # noqa: BLE001
        print("No red-flag data for %s: %s" % (args.symbol, e))
        return 1
    flags = data.get("flags") or []
    print("%s: %d red flag(s), %d clean check(s)." % (args.symbol.upper(), len(flags), len(data.get("clean_checks") or [])))
    for f in flags:
        print("  [%s] %s: %s" % (f.get("severity", "?"), f.get("check", ""), f.get("finding", "")))
    save_flags({args.symbol.upper(): {"date": tc.now_ist().date().isoformat(), "flags": flags}})
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("probe", help="check the screener-mcp server and save raw replies for one stock")
    p.add_argument("symbol", nargs="?", default="TCS")
    f = sub.add_parser("flags", help="rule-based red flags for one stock")
    f.add_argument("symbol")
    args = ap.parse_args(argv)
    return {"probe": cmd_probe, "flags": cmd_flags}[args.cmd](args, tc.load_config())


if __name__ == "__main__":
    sys.exit(main())
