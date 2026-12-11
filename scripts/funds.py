#!/usr/bin/env python3
"""Funds manager: how much money you have, how much is invested, how much you have made or lost, and how much you can deploy next.

  python3 swing.py funds                  # status (also refreshes prices)
  python3 swing.py funds sync             # write current equity and deployable cash to trader/portfolio.json (sizing uses it), log equity
  python3 swing.py funds deposit 100000   # money added to the account (or: withdraw 50000)

Everything comes from your ledger (swing.py broker ...) plus the latest closing prices. Return is simple (profit / money put in), not time-weighted.
Profit is shown before and after an ESTIMATE of short-term tax; confirm tax with an adviser. Not financial advice.
"""
import argparse
import csv
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import trader_common as tc  # noqa: E402
import broker  # noqa: E402
import risk  # noqa: E402
from india import inr  # noqa: E402


def latest_prices(symbols, cfg):
    """{symbol: last close}, plus the symbols whose price could not be loaded."""
    out, missing = {}, []
    for s in symbols:
        try:
            out[s] = tc.yahoo_daily(s, cache_hours=cfg["cache_hours"])[-1]["c"]
        except Exception:  # noqa: BLE001
            missing.append(s)
    return out, missing


def snapshot(pf, trades, prices, cfg):
    f = cfg["funds"]
    positions, cash, closed = broker.compute_state(pf["capital0"], trades, cfg, risk)
    deposits = sum(float(t["price"]) for t in trades if t["side"].upper() == "DEPOSIT")
    withdrawals = sum(float(t["price"]) for t in trades if t["side"].upper() == "WITHDRAW")
    contributed = pf["capital0"] + deposits - withdrawals
    invested = sum(p["shares"] * p["entry"] for p in positions)
    value = sum(p["shares"] * prices.get(p["symbol"], p["entry"]) for p in positions)
    equity = cash + value
    unreal = value - invested
    realised = sum(c["net_pre_tax"] for c in closed)
    tax = max(0.0, realised) * cfg["tax"]["stcg_pct"] / 100.0
    open_risk = risk.open_risk(positions)
    reserve = f["cash_reserve_pct"] / 100.0 * equity
    cap_room = f["max_invested_pct"] / 100.0 * equity - value
    deployable = max(0.0, min(cash - reserve, cap_room))
    heat_room = max(0.0, cfg["risk"]["max_open_risk_pct"] / 100.0 * equity - open_risk)
    sizing = equity if f["sizing_equity"] == "market" else cash + invested
    total_pnl = equity - contributed
    return {"starting_capital": round(pf["capital0"], 2), "deposits": round(deposits, 2), "withdrawals": round(withdrawals, 2),
            "money_put_in": round(contributed, 2), "cash": round(cash, 2), "invested_at_cost": round(invested, 2), "market_value": round(value, 2),
            "unrealised": round(unreal, 2), "unrealised_pct": round(100 * unreal / invested, 2) if invested else 0.0,
            "realised_net_pre_tax": round(realised, 2), "tax_set_aside_estimate": round(tax, 2), "realised_after_tax": round(realised - tax, 2),
            "closed_trades": len(closed), "equity": round(equity, 2), "total_pnl": round(total_pnl, 2),
            "total_return_pct": round(100 * total_pnl / contributed, 2) if contributed else 0.0,
            "invested_pct": round(100 * value / equity, 1) if equity else 0.0, "cash_pct": round(100 * cash / equity, 1) if equity else 0.0,
            "open_risk": round(open_risk, 2), "open_risk_pct": round(100 * open_risk / equity, 2) if equity else 0.0, "risk_room": round(heat_room, 2),
            "cash_reserve": round(reserve, 2), "deployable": round(deployable, 2), "sizing_capital": round(sizing, 2),
            "positions": [{"symbol": p["symbol"], "shares": p["shares"], "entry": p["entry"], "last": round(prices.get(p["symbol"], p["entry"]), 2),
                           "value": round(p["shares"] * prices.get(p["symbol"], p["entry"]), 2),
                           "pnl": round(p["shares"] * (prices.get(p["symbol"], p["entry"]) - p["entry"]), 2),
                           "pnl_pct": round(100 * (prices.get(p["symbol"], p["entry"]) / p["entry"] - 1), 1),
                           "weight_pct": round(100 * p["shares"] * prices.get(p["symbol"], p["entry"]) / equity, 1) if equity else 0.0} for p in positions]}


def print_status(s, missing=()):
    print("FUNDS")
    print("  Money put in      Rs %s  (start %s, added %s, taken out %s)" % (inr(s["money_put_in"]), inr(s["starting_capital"]), inr(s["deposits"]), inr(s["withdrawals"])))
    print("  Account value     Rs %s  = cash %s + holdings %s" % (inr(s["equity"]), inr(s["cash"]), inr(s["market_value"])))
    print("  Invested          %.1f%% of the account (Rs %s at cost); cash %.1f%%" % (s["invested_pct"], inr(s["invested_at_cost"]), s["cash_pct"]))
    print("  Profit/loss       Rs %s  (%+.1f%% on money put in)" % (inr(s["total_pnl"]), s["total_return_pct"]))
    print("     open positions Rs %s (%+.1f%%)   closed trades Rs %s after charges (%d trades)" % (inr(s["unrealised"]), s["unrealised_pct"], inr(s["realised_net_pre_tax"]), s["closed_trades"]))
    print("     tax to set aside (estimate) Rs %s -> closed-trade profit after tax Rs %s" % (inr(s["tax_set_aside_estimate"]), inr(s["realised_after_tax"])))
    print("  Open risk         Rs %s = %.2f%% of the account (limit room Rs %s)" % (inr(s["open_risk"]), s["open_risk_pct"], inr(s["risk_room"])))
    print("  Can deploy now    Rs %s  (after keeping Rs %s as a cash reserve)" % (inr(s["deployable"]), inr(s["cash_reserve"])))
    for p in s["positions"]:
        print("     %-12s %5d @ %-9s now %-9s %+6.1f%%  Rs %s  (%.1f%% of account)" % (p["symbol"], p["shares"], p["entry"], p["last"], p["pnl_pct"], inr(p["pnl"]), p["weight_pct"]))
    if missing:
        print("  (no price for %s: valued at your entry price)" % ", ".join(missing))


def log_equity(s):
    p = tc.path("equity_history.csv")
    rows = {}
    if os.path.exists(p):
        rows = {r["date"]: r for r in tc.read_csv_rows(p)}
    today = tc.now_ist().date().isoformat()
    rows[today] = {"date": today, "equity": s["equity"], "cash": s["cash"], "invested": s["market_value"], "total_pnl": s["total_pnl"]}
    with open(p, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["date", "equity", "cash", "invested", "total_pnl"])
        w.writeheader()
        w.writerows(sorted(rows.values(), key=lambda r: r["date"]))


def run(cfg, write=False, quiet=False):
    pf = tc.read_json("portfolio.json")
    if not pf or "capital0" not in pf:
        sys.exit("No ledger yet. Start one with: swing.py broker init --capital 1000000 --mode paper")
    trades = broker.load_trades()
    positions, _, _ = broker.compute_state(pf["capital0"], trades, cfg, risk)
    prices, missing = latest_prices([p["symbol"] for p in positions], cfg)
    s = snapshot(pf, trades, prices, cfg)
    s["prices_missing"] = missing
    tc.write_json("funds.json", dict(s, generated=tc.now_ist().isoformat(timespec="seconds")))
    if write:
        pf.update({"capital": s["sizing_capital"], "deployable": s["deployable"], "cash": s["cash"], "positions": positions})
        tc.write_json("portfolio.json", pf)
        log_equity(s)
    if not quiet:
        print_status(s, missing)
        if write:
            print("\nPortfolio file updated: sizing now uses account value Rs %s and Rs %s deployable." % (inr(s["sizing_capital"]), inr(s["deployable"])))
    return s


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("action", nargs="?", default="status", choices=["status", "sync", "deposit", "withdraw"])
    ap.add_argument("amount", nargs="?", type=float)
    args = ap.parse_args(argv)
    cfg = tc.load_config()
    if args.action in ("deposit", "withdraw"):
        if not args.amount:
            sys.exit("Usage: swing.py funds %s AMOUNT" % args.action)
        return broker.main([args.action, str(args.amount)])
    run(cfg, write=args.action == "sync")
    return 0


if __name__ == "__main__":
    sys.exit(main())
