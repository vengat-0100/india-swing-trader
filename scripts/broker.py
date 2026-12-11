#!/usr/bin/env python3
"""Trade ledger and order tickets - paper trading or a journal of trades you placed yourself.

NO LIVE ORDERS: this tool never connects to a broker. It records trades you make (paper, or real ones you placed by hand),
keeps trader/portfolio.json up to date for the risk, exit and alerts tools, and prints order tickets to copy into your broker app.

  python3 swing.py broker init --capital 1000000 [--mode paper|live]
  python3 swing.py broker buy TCS --qty 40 --price 4105 --stop 3922 [--sector IT] [--date 2026-11-02]
  python3 swing.py broker sell TCS --qty 20 --price 4465
  python3 swing.py broker import holdings.csv [--cash 200000]   # load your current holdings (Zerodha/Groww/any CSV: symbol, qty, avg price [, stop, date, sector])
  python3 swing.py broker stop TCS 4100         # record a raised stop
  python3 swing.py broker split TCS --factor 2  # after a bonus 1:1 or a split: shares x2, entry and stops /2
  python3 swing.py broker deposit 100000        # add money (or: withdraw 50000) (trailing)
  python3 swing.py broker positions
  python3 swing.py broker pnl                   # closed trades: win rate, average R, P&L after charges and estimated tax
  python3 swing.py broker ticket [TCS]          # order ticket(s) from trader/risk_plan.json

Use one TRADER_DIR for paper and a separate one for real money so the two never mix. Not financial advice.
"""
import argparse
import csv
import datetime
import importlib.util
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import trader_common as tc  # noqa: E402
from india import inr  # noqa: E402

FIELDS = ["date", "symbol", "side", "qty", "price", "stop", "sector", "note"]


def load_risk():
    import risk
    return risk


def load_trades():
    p = tc.path("trades.csv")
    return tc.read_csv_rows(p) if os.path.exists(p) else []


def append_trade(row):
    p = tc.path("trades.csv")
    new = not os.path.exists(p)
    with open(p, "a", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        if new:
            w.writeheader()
        w.writerow({k: row.get(k, "") for k in FIELDS})


def compute_state(capital0, trades, cfg, risk):
    """Replay the ledger -> (positions, cash, closed_trades). Average-cost accounting, charges from the risk module's cost model."""
    cash = float(capital0)
    pos, closed = {}, []
    for t in trades:
        sym, side, qty, px = t["symbol"].upper(), t["side"].upper(), float(t["qty"] or 0), float(t["price"] or 0)
        if side == "BUY":
            imported = (t.get("note") or "") == "imported holding"      # bought earlier, charges already paid: do not charge them again
            cash -= qty * px + (0.0 if imported else risk.side_costs(qty * px, cfg, "buy"))
            p = pos.get(sym)
            if not p:
                p = pos[sym] = {"symbol": sym, "shares": 0, "bought": 0, "avg": 0.0, "entry_date": t["date"], "stop": None, "stop_now": None, "sector": ""}
            p["avg"] = (p["avg"] * p["shares"] + px * qty) / (p["shares"] + qty)
            p["shares"] += int(qty)
            p["bought"] += int(qty)
            if t.get("stop") and p["stop"] is None:
                p["stop"] = float(t["stop"])
            if t.get("sector"):
                p["sector"] = t["sector"]
        elif side == "SELL":
            p = pos.get(sym)
            if not p or qty > p["shares"] + 1e-9:
                raise ValueError("Ledger error: selling %d %s but only %d held (%s)" % (qty, sym, p["shares"] if p else 0, t["date"]))
            cash += qty * px - risk.side_costs(qty * px, cfg, "sell")
            gross = (px - p["avg"]) * qty
            costs = risk.round_trip_costs(p["avg"], px, qty, cfg)
            net = gross - costs
            tax = max(0.0, net) * cfg["tax"]["stcg_pct"] / 100.0
            r = (px - p["avg"]) / (p["avg"] - p["stop"]) if p["stop"] and p["avg"] > p["stop"] else None
            closed.append({"symbol": sym, "entry_date": p["entry_date"], "exit_date": t["date"], "qty": int(qty), "avg": round(p["avg"], 2),
                           "exit": px, "gross": round(gross, 2), "costs": round(costs, 2), "net_pre_tax": round(net, 2),
                           "est_tax": round(tax, 2), "net_after_tax": round(net - tax, 2), "r": None if r is None else round(r, 2)})
            p["shares"] -= int(qty)
            if p["shares"] == 0:
                del pos[sym]
        elif side == "DEPOSIT":
            cash += px
        elif side == "WITHDRAW":
            cash -= px
        elif side == "SPLIT":
            p = pos.get(sym)
            if p and px > 0:
                p["shares"] = int(round(p["shares"] * px))
                p["bought"] = int(round(p["bought"] * px))
                p["avg"] /= px
                for k in ("stop", "stop_now"):
                    if p[k] is not None:
                        p[k] = round(p[k] / px, 4)
        elif side == "STOP":
            if sym in pos:
                pos[sym]["stop_now"] = px
                if pos[sym]["stop"] is None:
                    pos[sym]["stop"] = px
    positions = []
    for p in pos.values():
        row = {"symbol": p["symbol"], "shares": p["shares"], "entry": round(p["avg"], 2), "stop": p["stop"] if p["stop"] is not None else round(p["avg"] * 0.93, 2),
               "sector": p["sector"], "entry_date": p["entry_date"], "bought_shares": p["bought"]}
        if p["stop_now"] is not None:
            row["stop_now"] = p["stop_now"]
        positions.append(row)
    return positions, cash, closed


def sync(cfg, risk):
    pf = tc.read_json("portfolio.json")
    if not pf or "capital0" not in pf:
        sys.exit("Run `broker init --capital X` first.")
    positions, cash, closed = compute_state(pf["capital0"], load_trades(), cfg, risk)
    invested = sum(p["shares"] * p["entry"] for p in positions)
    pf.update({"positions": positions, "cash": round(cash, 2), "capital": round(cash + invested, 2)})
    tc.write_json("portfolio.json", pf)
    return pf, closed


def stats(closed):
    n = len(closed)
    if not n:
        return {"closed_trades": 0}
    wins = [c for c in closed if c["net_pre_tax"] > 0]
    rs = [c["r"] for c in closed if c["r"] is not None]
    return {"closed_trades": n, "win_rate_pct": round(100.0 * len(wins) / n, 1),
            "avg_R": round(sum(rs) / len(rs), 2) if rs else None,
            "net_pre_tax": round(sum(c["net_pre_tax"] for c in closed), 2),
            "est_tax": round(sum(c["est_tax"] for c in closed), 2),
            "net_after_tax": round(sum(c["net_after_tax"] for c in closed), 2)}


# ---------- commands ----------
def cmd_init(args, cfg, risk):
    if os.path.exists(tc.path("portfolio.json")) and not args.force:
        sys.exit("portfolio.json already exists (use --force to start over; the ledger trades.csv is NOT deleted).")
    tc.write_json("portfolio.json", {"capital0": args.capital, "capital": args.capital, "cash": args.capital, "mode": args.mode, "positions": []})
    print("Created %s ledger with Rs %s (%s mode). Keep paper and real trades in separate TRADER_DIR folders." % (tc.path("portfolio.json"), inr(args.capital), args.mode))
    return 0


HOLD_COLS = {"symbol": ("symbol", "instrument", "scrip", "stock", "ticker", "tradingsymbol", "securityname"),
             "qty": ("qty", "quantity", "shares", "holdings", "netqty", "totalqty", "qtyavailable"),
             "price": ("avgprice", "averageprice", "avgcost", "averagecost", "buyprice", "buyavg", "avgbuyprice", "averagebuyprice", "price", "costprice"),
             "stop": ("stop", "stoploss", "sl", "stoplossprice"),
             "date": ("date", "buydate", "purchasedate", "boughton"),
             "sector": ("sector", "industry")}


def _clean_symbol(x):
    x = (x or "").strip().upper().replace("NSE:", "").replace("BSE:", "")
    for suf in (".NS", ".BO", "-EQ", "-BE"):
        if x.endswith(suf):
            x = x[: -len(suf)]
    return x if x and all(c.isalnum() or c in "&-_" for c in x) else ""


def parse_holdings(path):
    """Holdings CSV -> (rows [{symbol, qty, price, stop, date, sector}], skipped [reason]). Understands common broker export headers."""
    import nse_mcp
    rows, skipped = [], []
    for raw in tc.read_csv_rows(path):
        low = {"".join(ch for ch in str(k).lower() if ch.isalnum()): v for k, v in raw.items() if k}
        got = {}
        for field, names in HOLD_COLS.items():
            for n in names:
                if low.get(n) not in (None, ""):
                    got[field] = str(low[n]).replace(",", "").strip()
                    break
        sym = _clean_symbol(got.get("symbol"))
        try:
            qty, price = int(float(got["qty"])), float(got["price"])
        except (KeyError, ValueError):
            skipped.append("%s: quantity or average price not readable" % (got.get("symbol") or "row"))
            continue
        if not sym or qty <= 0 or price <= 0:
            skipped.append("%s: not a holding" % (got.get("symbol") or "row"))
            continue
        row = {"symbol": sym, "qty": qty, "price": price, "stop": "", "date": "", "sector": got.get("sector", "")}
        try:
            row["stop"] = float(got["stop"]) if got.get("stop") else ""
        except ValueError:
            pass
        try:
            row["date"] = nse_mcp.parse_date(got["date"]) if got.get("date") else ""
        except ValueError:
            pass
        rows.append(row)
    return rows, skipped


def import_holdings(path, cash, replace, mode, cfg, risk):
    """Create the ledger from a holdings file: capital = cost of the holdings + free cash. Returns (positions_loaded, skipped)."""
    rows, skipped = parse_holdings(path)
    if not rows:
        sys.exit("No usable holdings in %s (need columns like symbol, quantity, average price)." % path)
    if os.path.exists(tc.path("portfolio.json")):
        if not replace:
            sys.exit("A portfolio already exists. Use --replace to start from this file (the old ledger is kept as a backup).")
        stamp = tc.now_ist().strftime("%Y%m%d-%H%M%S")
        for f in ("portfolio.json", "trades.csv"):
            if os.path.exists(tc.path(f)):
                os.replace(tc.path(f), tc.path(f) + ".bak-" + stamp)
    invested = sum(r["qty"] * r["price"] for r in rows)
    tc.write_json("portfolio.json", {"capital0": round(invested + cash, 2), "capital": round(invested + cash, 2), "cash": cash, "mode": mode, "positions": []})
    import freshness
    today = freshness.expected_session().isoformat()      # no purchase date given: track (and trail the stop) from the last completed session
    for r in rows:
        append_trade({"date": r["date"] or today, "symbol": r["symbol"], "side": "BUY", "qty": r["qty"], "price": r["price"], "stop": r["stop"],
                      "sector": r["sector"], "note": "imported holding"})
    pf, _ = sync(cfg, risk)
    return pf, skipped, [r["symbol"] for r in rows if r["stop"] == ""]


def cmd_import(args, cfg, risk):
    pf, skipped, nostop = import_holdings(args.file, args.cash, args.replace, args.mode, cfg, risk)
    print("Imported %d holding(s); cash Rs %s; total Rs %s." % (len(pf["positions"]), inr(pf["cash"]), inr(pf["capital"])))
    for sk in skipped:
        print("  skipped", sk)
    print("Holdings without a purchase date are tracked from the last close; add a date column for older purchases so the trailing stop starts at your real entry.")
    if nostop:
        print("No stop in the file for: %s. They use a default stop 7%% below your average price: set real ones with `broker stop SYMBOL PRICE`." % ", ".join(nostop))
    return 0


def cmd_trade(args, cfg, risk, side):
    if args.qty <= 0 or args.price <= 0:
        sys.exit("Quantity and price must be positive.")
    pf = tc.read_json("portfolio.json") or sys.exit("Run `broker init --capital X` first.")
    row = {"date": args.date or tc.now_ist().date().isoformat(), "symbol": args.symbol.upper(), "side": side, "qty": args.qty,
           "price": args.price, "stop": getattr(args, "stop", "") or "", "sector": getattr(args, "sector", "") or "", "note": args.note or ""}
    trades = load_trades() + [{k: str(v) for k, v in row.items()}]
    try:
        _, cash, _ = compute_state(pf["capital0"], trades, cfg, risk)
    except ValueError as e:
        sys.exit(str(e))
    if side == "BUY" and cash < -1e-6:
        sys.exit("Not enough cash for this buy (it would leave Rs %s)." % inr(cash))
    append_trade(row)
    sync(cfg, risk)
    print("Recorded %s %d %s @ %s." % (side, args.qty, row["symbol"], args.price))
    return 0


def cmd_cash(args, cfg, risk, side):
    if args.amount <= 0:
        sys.exit("The amount must be positive.")
    pf = tc.read_json("portfolio.json") or sys.exit("Run `broker.py init --capital X` first.")
    row = {"date": tc.now_ist().date().isoformat(), "symbol": "CASH", "side": side, "qty": 0, "price": args.amount, "note": args.note or ""}
    try:
        _, cash, _ = compute_state(pf["capital0"], load_trades() + [{k: str(v) for k, v in row.items()}], cfg, risk)
    except ValueError as e:
        sys.exit(str(e))
    if cash < -1e-6:
        sys.exit("Not enough cash to withdraw that much.")
    append_trade(row)
    sync(cfg, risk)
    print("Recorded %s of Rs %s." % (side.lower(), inr(args.amount)))
    return 0


def cmd_split(args, cfg, risk):
    pf = tc.read_json("portfolio.json") or sys.exit("Run `broker.py init --capital X` first.")
    if args.factor <= 0 or abs(args.factor - 1) < 1e-9:
        sys.exit("The factor must be positive and not 1 (a 1:1 bonus is factor 2.0; a split from Rs 10 to Rs 2 is factor 5.0).")
    if not any(p["symbol"] == args.symbol.upper() for p in pf.get("positions", [])):
        sys.exit("No open position in %s." % args.symbol.upper())
    append_trade({"date": args.date or tc.now_ist().date().isoformat(), "symbol": args.symbol.upper(), "side": "SPLIT", "qty": 0, "price": args.factor,
                  "note": "split/bonus adjustment x%s" % args.factor})
    sync(cfg, risk)
    print("Adjusted %s for a x%s share-count change: shares up, entry and stops down by the same factor. Total value is unchanged." % (args.symbol.upper(), args.factor))
    return 0


def cmd_stop(args, cfg, risk):
    pf = tc.read_json("portfolio.json") or sys.exit("Run `broker init --capital X` first.")
    if not any(p["symbol"] == args.symbol.upper() for p in pf.get("positions", [])):
        sys.exit("No open position in %s." % args.symbol.upper())
    append_trade({"date": tc.now_ist().date().isoformat(), "symbol": args.symbol.upper(), "side": "STOP", "qty": 0, "price": args.price, "note": "stop moved"})
    sync(cfg, risk)
    print("Stop for %s recorded at %s." % (args.symbol.upper(), args.price))
    return 0


def cmd_positions(args, cfg, risk):
    pf, _ = sync(cfg, risk)
    print("Mode %s | cash Rs %s | equity at cost Rs %s" % (pf.get("mode"), inr(pf["cash"]), inr(pf["capital"])))
    for p in pf["positions"]:
        print("  %-12s %5d @ %-9s stop %-9s %s  since %s" % (p["symbol"], p["shares"], p["entry"], p.get("stop_now", p["stop"]), p.get("sector", ""), p["entry_date"]))
    if not pf["positions"]:
        print("  (no open positions)")
    return 0


def cmd_pnl(args, cfg, risk):
    _, closed = sync(cfg, risk)
    for k, v in stats(closed).items():
        print("%-18s %s" % (k, v))
    for c in closed[-10:]:
        print("  %-10s %s -> %s  %d @ %s -> %s  net Rs %s  R %s" % (c["symbol"], c["entry_date"], c["exit_date"], c["qty"], c["avg"], c["exit"], inr(c["net_pre_tax"]), c["r"]))
    print("Charges use the cost model in config; tax is an estimate (short-term rate, losses not carried forward). Not tax advice.")
    return 0


def make_ticket(d):
    lines = ["%s - BUY %d shares (delivery / CNC)" % (d["symbol"], d["shares"])]
    state = d.get("state")
    if state == "setup":
        lines.append("  Entry : only if it trades above Rs %.2f (stop-limit/trigger buy), ideally after a strong close; do not buy early." % d["entry"])
    else:
        lines.append("  Entry : near Rs %.2f at the next open; skip it if it gaps well above." % d["entry"])
    lines.append("  Stop  : Rs %.2f (%.1f%% below). Place a stop-loss / GTT order right after the buy fills." % (d["stop"], d.get("stop_pct", 0)))
    if d.get("levels"):
        lines.append("  Targets: " + " | ".join("%s Rs %.2f" % kv for kv in d["levels"].items()) + " (reference; the tested exit trails the stop)")
    lines.append("  Risk  : Rs %s (%.2f%% of capital); position Rs %s (%.1f%% of capital); round-trip charges about Rs %s"
                 % (inr(d["risk_rs"]), d["risk_pct_of_capital"], inr(d["position_value"]), d["position_pct"], inr(d["round_trip_cost_rs"])))
    lines.append("  Check before ordering: circuit band / ASM-GSM status, results date, order size vs daily volume, your cash.")
    return "\n".join(lines)


def cmd_ticket(args, cfg, risk):
    plan = (tc.read_json("risk_plan.json") or {}).get("plan")
    if not plan:
        sys.exit("No trader/risk_plan.json. Run `risk check` first.")
    rows = [d for d in plan if d["shares"] and (not args.symbol or d["symbol"] == args.symbol.upper())]
    if not rows:
        sys.exit("No sized (GO/REDUCE) trade to print a ticket for.")
    print("ORDER TICKETS - copy into your broker app by hand; nothing is sent from here.\n")
    for d in rows:
        print(make_ticket(d))
        print()
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("init")
    i.add_argument("--capital", type=float, required=True)
    i.add_argument("--mode", choices=["paper", "live"], default="paper")
    i.add_argument("--force", action="store_true")
    for name in ("buy", "sell"):
        b = sub.add_parser(name)
        b.add_argument("symbol")
        b.add_argument("--qty", type=int, required=True)
        b.add_argument("--price", type=float, required=True)
        b.add_argument("--date")
        b.add_argument("--note")
        if name == "buy":
            b.add_argument("--stop", type=float)
            b.add_argument("--sector")
    for name in ("deposit", "withdraw"):
        c = sub.add_parser(name)
        c.add_argument("amount", type=float)
        c.add_argument("--note")
    im = sub.add_parser("import")
    im.add_argument("file")
    im.add_argument("--cash", type=float, default=0.0)
    im.add_argument("--replace", action="store_true")
    im.add_argument("--mode", choices=["paper", "live"], default="live")
    sp = sub.add_parser("split")
    sp.add_argument("symbol")
    sp.add_argument("--factor", type=float, required=True)
    sp.add_argument("--date")
    s = sub.add_parser("stop")
    s.add_argument("symbol")
    s.add_argument("price", type=float)
    sub.add_parser("positions")
    sub.add_parser("pnl")
    t = sub.add_parser("ticket")
    t.add_argument("symbol", nargs="?")
    args = ap.parse_args(argv)
    cfg, risk = tc.load_config(), load_risk()
    if args.cmd in ("buy", "sell"):
        return cmd_trade(args, cfg, risk, args.cmd.upper())
    if args.cmd in ("deposit", "withdraw"):
        return cmd_cash(args, cfg, risk, args.cmd.upper())
    return {"init": cmd_init, "import": cmd_import, "split": cmd_split, "stop": cmd_stop, "positions": cmd_positions, "pnl": cmd_pnl, "ticket": cmd_ticket}[args.cmd](args, cfg, risk)


if __name__ == "__main__":
    sys.exit(main())
