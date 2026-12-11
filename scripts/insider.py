#!/usr/bin/env python3
"""Bulk and block deal tracker for NSE stocks.

  python3 swing.py insider fetch                  # try NSE's daily bulk + block deal files and add them to trader/deals.csv
  python3 swing.py insider import deals.csv --kind bulk     # add a CSV you downloaded from NSE/BSE
  python3 swing.py insider check [--tickers TCS,INFY] [--days 30]   # default: shortlist picks + open positions

Run `fetch` daily to build a history (the exchange files only show the latest session).
Bulk/block deals are large trades by any party; they are NOT promoter or insider (SEBI PIT) disclosures, which you must read on
the exchange website. Not financial advice.
"""
import argparse
import csv
import datetime
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import trader_common as tc  # noqa: E402

URLS = {"bulk": ("https://nsearchives.nseindia.com/content/equities/bulk.csv", "https://archives.nseindia.com/content/equities/bulk.csv"),
        "block": ("https://nsearchives.nseindia.com/content/equities/block.csv", "https://archives.nseindia.com/content/equities/block.csv")}
FIELDS = ["date", "symbol", "client", "side", "qty", "price", "kind"]
ALIASES = {"date": ("date", "tradedate", "dealdate"), "symbol": ("symbol", "nsecode"),
           "client": ("clientname", "client", "party", "nameofclient"), "side": ("buysell", "buyorsell", "side", "type", "bs"),
           "qty": ("quantitytraded", "quantity", "qty", "tradedquantity"),
           "price": ("tradepricewghtavgprice", "wghtavgtradeprice", "watp", "tradeprice", "price", "avgprice")}
DATE_FORMATS = ("%d-%b-%Y", "%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%d-%B-%Y")


def _date(text):
    for f in DATE_FORMATS:
        try:
            return datetime.datetime.strptime((text or "").strip(), f).date()
        except ValueError:
            continue
    return None


def _num(x):
    try:
        return float(str(x).replace(",", "").strip())
    except ValueError:
        return None


def parse_deals(rows, kind):
    """Normalise rows from an NSE/BSE deals CSV. Returns (deals, skipped)."""
    if not rows:
        return [], 0
    keys = {re.sub(r"[^a-z0-9]", "", k.lower()): k for k in rows[0].keys() if k}
    col = {f: next((keys[a] for a in al if a in keys), None) for f, al in ALIASES.items()}
    missing = [f for f in ("date", "symbol", "side", "qty", "price") if not col[f]]
    if missing:
        raise ValueError("Missing column(s) %s. Found: %s" % (", ".join(missing), ", ".join(rows[0].keys())))
    out, skipped = [], 0
    for r in rows:
        d, qty, px = _date(r[col["date"]]), _num(r[col["qty"]]), _num(r[col["price"]])
        side = (r[col["side"]] or "").strip().upper()[:1]
        sym = (r[col["symbol"]] or "").strip().upper()
        if not (d and qty and px and sym and side in ("B", "S")):
            skipped += 1
            continue
        out.append({"date": d.isoformat(), "symbol": sym, "client": (r.get(col["client"]) or "").strip() if col["client"] else "",
                    "side": "BUY" if side == "B" else "SELL", "qty": int(qty), "price": px, "kind": kind})
    return out, skipped


def load_deals():
    p = tc.path("deals.csv")
    return tc.read_csv_rows(p) if os.path.exists(p) else []


def add_deals(new):
    rows = load_deals() + [{k: str(v) for k, v in d.items()} for d in new]
    seen, uniq = set(), []
    for r in rows:
        key = tuple(r[f] for f in FIELDS)
        if key not in seen:
            seen.add(key)
            uniq.append(r)
    uniq.sort(key=lambda r: (r["date"], r["symbol"]))
    with open(tc.path("deals.csv"), "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(uniq)
    return len(uniq)


def summarize(deals, symbol, days, cfg, today=None):
    """Net bulk/block activity for one symbol over the last `days` days."""
    today = today or tc.now_ist().date()
    cutoff = (today - datetime.timedelta(days=days)).isoformat()
    ic = cfg["insider"]
    buy = sell = 0.0
    parties = {}
    n = 0
    for d in deals:
        if d["symbol"].upper() != symbol.upper() or d["date"] < cutoff:
            continue
        val = float(d["qty"]) * float(d["price"])
        n += 1
        if d["side"] == "BUY":
            buy += val
        else:
            sell += val
        who = (d.get("client") or "unknown")
        parties.setdefault(who, 0.0)
        parties[who] += val if d["side"] == "BUY" else -val
    buy_cr, sell_cr = buy / 1e7, sell / 1e7
    flags = []
    if sell_cr >= ic["min_value_cr"] and sell_cr > ic["heavy_sell_ratio"] * max(buy_cr, 1e-9):
        flags.append("Heavy selling in large deals: Rs %.1f Cr sold vs Rs %.1f Cr bought" % (sell_cr, buy_cr))
    if buy_cr >= ic["min_value_cr"] and buy_cr > ic["heavy_sell_ratio"] * max(sell_cr, 1e-9):
        flags.append("Net accumulation in large deals: Rs %.1f Cr bought vs Rs %.1f Cr sold" % (buy_cr, sell_cr))
    top = sorted(parties.items(), key=lambda kv: -abs(kv[1]))[:3]
    return {"deals": n, "bought_cr": round(buy_cr, 2), "sold_cr": round(sell_cr, 2), "net_cr": round(buy_cr - sell_cr, 2),
            "top_parties": [{"client": k, "net_cr": round(v / 1e7, 2)} for k, v in top], "flags": flags}


def cmd_fetch(args, cfg):
    total_new, fetched, failed = 0, 0, []
    for kind, urls in URLS.items():
        ok, err = False, None
        for url in urls:
            try:
                text = tc.http_get(url, headers={"Referer": "https://www.nseindia.com/"}, retries=1).decode("utf-8-sig", "replace")
                rows = list(csv.DictReader(text.splitlines()))
                deals, skipped = parse_deals(rows, kind)
                add_deals(deals)
                total_new += len(deals)
                fetched += 1
                ok = True
                print("%s deals: %d parsed, %d skipped" % (kind, len(deals), skipped))
                break
            except Exception as e:  # noqa: BLE001
                err = e
        if not ok:
            failed.append((kind, err))
    if failed:        # the CSV files are gone or blocked: try the website's JSON feed once for whatever is missing
        try:
            import nsefeeds
            got = nsefeeds.parse_large_deals(nsefeeds.NseSession().get_json(nsefeeds.LARGE_DEALS))
            for kind, err in list(failed):
                if got.get(kind):
                    deals, skipped = parse_deals(got[kind], kind)
                    add_deals(deals)
                    fetched += 1
                    failed.remove((kind, err))
                    print("%s deals (website feed): %d parsed, %d skipped" % (kind, len(deals), skipped))
        except Exception as e:  # noqa: BLE001
            print("Website feed also failed: %s" % str(e)[:140])
    for kind, err in failed:
        print("Could not fetch %s deals: %s\n  Download the CSV from the NSE/BSE website and run: insider.py import FILE --kind %s" % (kind, err, kind))
    print("deals.csv now holds %d rows" % len(load_deals()))
    return 0 if fetched else 1


def cmd_import(args, cfg):
    deals, skipped = parse_deals(tc.read_csv_rows(args.file), args.kind)
    n = add_deals(deals)
    print("Imported %d deal(s), skipped %d. deals.csv holds %d rows." % (len(deals), skipped, n))
    return 0


def cmd_check(args, cfg):
    if args.tickers:
        syms = [t.strip().upper() for t in args.tickers.split(",") if t.strip()]
    else:
        syms = sorted({p["symbol"] for p in (tc.read_json("shortlist.json") or {}).get("picks", [])}
                      | {p["symbol"] for p in (tc.read_json("portfolio.json") or {}).get("positions", [])})
    if not syms:
        sys.exit("Nothing to check: pass --tickers or build a shortlist / portfolio first.")
    deals = load_deals()
    if not deals:
        print("No deals stored yet. Run `insider fetch` (daily) or import a CSV; an empty history is not a clean bill of health.")
    days = args.days or cfg["insider"]["lookback_days"]
    out = {}
    for s in syms:
        out[s] = summarize(deals, s, days, cfg)
        r = out[s]
        print("%-12s %2d deal(s) | bought Rs %.1f Cr | sold Rs %.1f Cr | net Rs %.1f Cr" % (s, r["deals"], r["bought_cr"], r["sold_cr"], r["net_cr"]))
        for f in r["flags"]:
            print("    FLAG:", f)
    tc.write_json("insider.json", {"generated": tc.now_ist().isoformat(timespec="seconds"), "days": days, "results": out})
    print("Reminder: check promoter/insider (SEBI PIT) disclosures and pledge changes on the exchange site; deals here are not those.")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("fetch")
    i = sub.add_parser("import")
    i.add_argument("file")
    i.add_argument("--kind", choices=["bulk", "block"], default="bulk")
    c = sub.add_parser("check")
    c.add_argument("--tickers")
    c.add_argument("--days", type=int)
    args = ap.parse_args(argv)
    return {"fetch": cmd_fetch, "import": cmd_import, "check": cmd_check}[args.cmd](args, tc.load_config())


if __name__ == "__main__":
    sys.exit(main())
