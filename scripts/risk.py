#!/usr/bin/env python3
"""Pre-trade risk checks and position sizing for Indian swing trades.

  python3 swing.py risk init --capital 1000000        # create trader/portfolio.json
  python3 swing.py risk size TCS --entry 4100 --stop 3900 [--sector IT]
  python3 swing.py risk check                         # size every pick in trader/shortlist.json -> trader/risk_plan.json
  python3 swing.py risk portfolio                     # open risk, sector exposure, heat

portfolio.json is maintained by you (there is no broker link):
  {"capital": 1000000, "cash": 400000,
   "positions": [{"symbol": "TCS", "shares": 50, "entry": 4100, "stop": 3900, "sector": "IT", "entry_date": "2026-10-20"}]}
`capital` is total account equity (cash + holdings). Not financial advice.
"""
import argparse
import datetime
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import trader_common as tc  # noqa: E402
from india import inr  # noqa: E402
import events as ev  # noqa: E402


# ---------- costs and tax ----------
def side_costs(value, cfg, side):
    """Statutory and broker charges for one side of a delivery trade (Rs)."""
    c = cfg["costs"]
    brokerage = c["brokerage_per_order"]
    txn = value * c["exchange_txn_pct"] / 100.0
    sebi = value * c["sebi_pct"] / 100.0
    gst = (brokerage + txn + sebi) * c["gst_pct"] / 100.0
    stt = value * c["stt_pct"] / 100.0
    stamp = value * c["stamp_pct_buy"] / 100.0 if side == "buy" else 0.0
    dp = c["dp_charge_per_sell"] if side == "sell" else 0.0
    return brokerage + txn + sebi + gst + stt + stamp + dp


def round_trip_costs(entry, exit_price, shares, cfg):
    return side_costs(entry * shares, cfg, "buy") + side_costs(exit_price * shares, cfg, "sell")


def net_after_costs_and_tax(entry, exit_price, shares, cfg):
    """Profit after charges and short-term capital gains tax (tax only on a positive gain; losses carry forward, ignored here)."""
    gross = (exit_price - entry) * shares
    costs = round_trip_costs(entry, exit_price, shares, cfg)
    taxable = gross - costs
    tax = max(0.0, taxable) * cfg["tax"]["stcg_pct"] / 100.0
    return {"gross": round(gross, 2), "costs": round(costs, 2), "tax": round(tax, 2), "net": round(taxable - tax, 2)}


# ---------- portfolio ----------
def load_portfolio(capital_override=None, cfg=None):
    cfg = cfg or tc.load_config()
    pf = tc.read_json("portfolio.json") or {}
    capital = capital_override or pf.get("capital") or cfg["risk"]["default_capital"]
    positions = pf.get("positions", [])
    invested = sum(p["shares"] * p["entry"] for p in positions)
    cash = pf.get("cash")
    if cash is None:
        cash = max(0.0, capital - invested)
    if pf.get("deployable") is not None:          # written by the funds manager: cash minus the reserve and the invested-share cap
        cash = min(cash, pf["deployable"])
    return {"capital": float(capital), "cash": float(cash), "positions": positions}


def open_risk(positions):
    """Rs at risk if every open position is stopped out (profits already locked in by a raised stop count as zero)."""
    return sum(max(0.0, p["entry"] - p.get("stop_now", p["stop"])) * p["shares"] for p in positions)


def portfolio_summary(pf, cfg):
    cap = pf["capital"]
    risk = open_risk(pf["positions"])
    sectors = {}
    for p in pf["positions"]:
        sec = p.get("sector") or "Unknown"
        sectors[sec] = sectors.get(sec, 0.0) + p["shares"] * p["entry"]
    return {"capital": cap, "cash": pf["cash"], "positions": len(pf["positions"]),
            "open_risk_rs": round(risk), "open_risk_pct": round(100 * risk / cap, 2),
            "max_open_risk_pct": cfg["risk"]["max_open_risk_pct"],
            "sector_exposure_pct": {k: round(100 * v / cap, 1) for k, v in sorted(sectors.items(), key=lambda kv: -kv[1])}}


# ---------- sizing ----------
def size_position(symbol, entry, stop, pf, cfg, sector=None, avg_volume=None, regime=None, blackout=None, extra_warnings=None,
                  win_chance=None, min_win_chance=None):
    """Return a sizing decision: verdict GO / REDUCE / NO-GO, shares, risk in Rs and every reason behind it.

    min_win_chance (percent) turns on the win-chance gate: a missing win_chance or one below the minimum is a NO-GO."""
    r = cfg["risk"]
    cap = pf["capital"]
    reasons, warnings = [], []
    out = {"symbol": symbol, "entry": round(entry, 2), "stop": round(stop, 2), "sector": sector, "shares": 0, "verdict": "NO-GO",
           "reasons": reasons, "warnings": warnings}

    risk_ps = entry - stop
    if risk_ps <= 0:
        reasons.append("Stop must be below entry for a long trade.")
        return out
    stop_pct = 100.0 * risk_ps / entry
    out["stop_pct"] = round(stop_pct, 2)
    if regime and regime.get("status") == "risk-off":
        reasons.append("Market regime is risk-off: no new longs.")
    if blackout:
        reasons.append("Event risk: %s." % blackout)
    if min_win_chance is not None:
        out["win_chance_pct"] = win_chance
        if win_chance is None:
            reasons.append("Win chance not computed (run `swing.py timemachine run`): buy only at %.0f%% or more." % min_win_chance)
        elif win_chance < min_win_chance:
            reasons.append("Win chance %.0f%% is below the %.0f%% minimum." % (win_chance, min_win_chance))
    if stop_pct > r["max_stop_pct"]:
        reasons.append("Stop is %.1f%% away (limit %.0f%%): too wide to size sensibly." % (stop_pct, r["max_stop_pct"]))
    if len(pf["positions"]) >= r["max_positions"]:
        reasons.append("Already at the %d-position limit." % r["max_positions"])
    if sector:
        same = [p for p in pf["positions"] if (p.get("sector") or "") == sector]
        if len(same) >= r["max_per_sector_positions"]:
            reasons.append("Already %d positions in %s (limit %d)." % (len(same), sector, r["max_per_sector_positions"]))
    if reasons:
        return out

    limits = {"risk budget": cap * r["risk_per_trade_pct"] / 100.0 / risk_ps,
              "max position size": cap * r["max_position_pct"] / 100.0 / entry,
              "cash": pf["cash"] / entry}
    heat_room = cap * r["max_open_risk_pct"] / 100.0 - open_risk(pf["positions"])
    limits["portfolio heat"] = max(0.0, heat_room) / risk_ps
    if sector:
        sec_val = sum(p["shares"] * p["entry"] for p in pf["positions"] if (p.get("sector") or "") == sector)
        limits["sector cap"] = max(0.0, cap * r["max_sector_pct"] / 100.0 - sec_val) / entry
    if avg_volume:
        limits["liquidity"] = avg_volume * r["max_adv_pct"] / 100.0
    binding = min(limits, key=limits.get)
    shares = int(limits[binding])
    ideal = int(limits["risk budget"])
    out["binding_limit"] = binding
    if shares < 1:
        reasons.append("No room to size this trade (limit: %s)." % binding)
        return out

    value = shares * entry
    risk_rs = shares * risk_ps
    cost = round_trip_costs(entry, entry, shares, cfg)
    gap_loss = value * r["gap_pct"] / 100.0
    out.update({"shares": shares, "position_value": round(value), "position_pct": round(100 * value / cap, 1),
                "risk_rs": round(risk_rs), "risk_pct_of_capital": round(100 * risk_rs / cap, 2),
                "round_trip_cost_rs": round(cost), "gap_loss_rs": round(gap_loss),
                "gap_loss_pct_of_capital": round(100 * gap_loss / cap, 2),
                "levels": {}, "net_at_T2": None})
    plan = tc.trade_plan(entry, stop, "triggered", cfg)
    if plan:
        out["levels"] = {t["name"]: t["price"] for t in plan["targets"]}
        t2 = plan["targets"][1]["price"] if len(plan["targets"]) > 1 else plan["targets"][-1]["price"]
        out["net_at_T2"] = net_after_costs_and_tax(entry, t2, shares, cfg)
    if shares < ideal:
        out["verdict"] = "REDUCE"
        reasons.append("Sized down from %d to %d shares by the %s limit." % (ideal, shares, binding))
    else:
        out["verdict"] = "GO"
    if 100 * gap_loss / cap > r["gap_warn_pct_of_capital"]:
        warnings.append("A %.0f%% overnight gap would lose %.1f%% of capital, well beyond the planned %.1f%%: stops do not protect against gaps."
                        % (r["gap_pct"], 100 * gap_loss / cap, 100 * risk_rs / cap))
    if risk_rs and 100 * cost / risk_rs > r["cost_warn_pct_of_risk"]:
        warnings.append("Round-trip charges are %.0f%% of the money at risk: costs matter for this trade." % (100 * cost / risk_rs))
    if avg_volume is None:
        warnings.append("Liquidity not checked (no volume data). Confirm the order is a tiny share of daily volume and check the circuit band.")
    warnings.extend(extra_warnings or [])
    warnings.append("Check the stock's price band/circuit limit and any surveillance (ASM/GSM) status on NSE before ordering.")
    return out


def cmd_init(args, cfg):
    p = tc.path("portfolio.json")
    if os.path.exists(p) and not args.force:
        print(p, "already exists (use --force to overwrite)")
        return 1
    tc.write_json("portfolio.json", {"capital": args.capital, "cash": args.capital, "positions": []})
    print("Created", p)
    return 0


def _avg_volume(symbol, cfg):
    try:
        bars = tc.yahoo_daily(symbol, cache_hours=cfg["cache_hours"])
        return tc.mean(b["v"] for b in bars[-20:])
    except Exception:  # noqa: BLE001
        return None


def print_decision(d):
    print("%s: %s | %d shares @ %s, stop %s (%.1f%% away)" % (d["symbol"], d["verdict"], d["shares"], d["entry"], d["stop"], d.get("stop_pct", 0)))
    if d["shares"]:
        print("  position Rs %s (%.1f%% of capital) | risk Rs %s (%.2f%% of capital) | binding limit: %s"
              % (inr(d["position_value"]), d["position_pct"], inr(d["risk_rs"]), d["risk_pct_of_capital"], d["binding_limit"]))
        print("  targets " + " | ".join("%s %s" % kv for kv in d["levels"].items()) +
              " | net at T2 after charges and tax: Rs %s" % inr(d["net_at_T2"]["net"]))
    for x in d["reasons"]:
        print("  -", x)
    for x in d["warnings"]:
        print("  !", x)


def cmd_size(args, cfg):
    pf = load_portfolio(args.capital, cfg)
    vol = args.avg_volume or _avg_volume(args.symbol, cfg)
    d = size_position(args.symbol.upper(), args.entry, args.stop, pf, cfg, args.sector, vol, tc.read_json("regime.json"))
    print_decision(d)
    return 0


def _blackout_map(days):
    p = tc.path("events.csv")
    out = {}
    if os.path.exists(p):
        today = tc.now_ist().date()
        for r in tc.read_csv_rows(p):
            try:
                d = datetime.date.fromisoformat(r["date"].strip())
            except (KeyError, ValueError):
                continue
            if 0 <= (d - today).days <= days:
                out[r["symbol"].strip().upper()] = "%s on %s" % (r.get("event") or "event", r["date"].strip())
    return out


def _pick_warnings(pk, cfg):
    out = []
    if pk.get("results_date_unknown"):
        out.append("Results season and no known results date: confirm it before buying.")
    for e in ev.near_high(pk.get("events") or [], cfg["events"]["near_sessions"]):
        if e["type"] != "results":                       # results inside 7 days are already a NO-GO
            out.append("Event risk: %s. %s" % (ev.line(e), e["advice"]))
    return out or None


def plan_picks(picks, pf, cfg, regime, blackout, volumes=None, win_chances=None):
    """Size shortlist picks in order; each accepted pick counts toward heat, sector and position limits for the next.

    win_chances ({symbol: cautious win %}) turns on the timemachine.min_win_chance_pct gate; None leaves it off."""
    min_win = cfg["timemachine"]["min_win_chance_pct"] if win_chances is not None else None
    virtual = {"capital": pf["capital"], "cash": pf["cash"], "positions": list(pf["positions"])}
    plan = []
    for pk in picks:
        pat = pk.get("pattern") or {}
        pl = pk.get("plan") or {}
        entry, stop = pl.get("entry") or pat.get("entry"), pl.get("stop") or pat.get("stop")
        if not entry or not stop:
            continue
        d = size_position(pk["symbol"], entry, stop, virtual, cfg, pk.get("sector"),
                          (volumes or {}).get(pk["symbol"]), regime, blackout.get(pk["symbol"].upper()),
                          _pick_warnings(pk, cfg), (win_chances or {}).get(pk["symbol"]), min_win)
        d["pattern"] = pat.get("pattern")
        d["state"] = pat.get("state")
        plan.append(d)
        if d["shares"]:
            virtual["positions"].append({"symbol": pk["symbol"], "shares": d["shares"], "entry": d["entry"], "stop": d["stop"], "sector": pk.get("sector")})
            virtual["cash"] -= d["shares"] * d["entry"]
    return plan


def cmd_check(args, cfg):
    sl = tc.read_json("shortlist.json")
    if not sl:
        sys.exit("No trader/shortlist.json yet. Run the scanner shortlist first.")
    if not sl.get("picks"):
        print("The shortlist is empty (market regime, filters or data): nothing to size today.")
        return 0
    pf = load_portfolio(args.capital, cfg)
    vols = {pk["symbol"]: _avg_volume(pk["symbol"], cfg) for pk in sl["picks"]}
    tm = (tc.read_json("timemachine.json") or {}).get("results", {})
    wins = {s: ((r or {}).get("simulation") or {}).get("win_chance_pct") for s, r in tm.items()}
    plan = plan_picks(sl["picks"], pf, cfg, tc.read_json("regime.json"), _blackout_map(7), vols, wins)
    tc.write_json("risk_plan.json", {"generated": tc.now_ist().isoformat(timespec="seconds"), "portfolio": portfolio_summary(pf, cfg), "plan": plan})
    for d in plan:
        print_decision(d)
        print()
    taken = [d for d in plan if d["shares"]]
    total_risk = sum(d["risk_rs"] for d in taken)
    print("Total new risk if all taken: Rs %s (%.2f%% of capital); new capital deployed Rs %s"
          % (inr(total_risk), 100 * total_risk / pf["capital"], inr(sum(d["position_value"] for d in taken))))
    print("Wrote", tc.path("risk_plan.json"))
    return 0


def cmd_portfolio(args, cfg):
    s = portfolio_summary(load_portfolio(args.capital, cfg), cfg)
    for k, v in s.items():
        print("%-22s %s" % (k, v))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("init")
    i.add_argument("--capital", type=float, required=True)
    i.add_argument("--force", action="store_true")
    z = sub.add_parser("size")
    z.add_argument("symbol")
    z.add_argument("--entry", type=float, required=True)
    z.add_argument("--stop", type=float, required=True)
    z.add_argument("--sector")
    z.add_argument("--avg-volume", type=float)
    z.add_argument("--capital", type=float)
    c = sub.add_parser("check")
    c.add_argument("--capital", type=float)
    p = sub.add_parser("portfolio")
    p.add_argument("--capital", type=float)
    args = ap.parse_args(argv)
    return {"init": cmd_init, "size": cmd_size, "check": cmd_check, "portfolio": cmd_portfolio}[args.cmd](args, tc.load_config())


if __name__ == "__main__":
    sys.exit(main())
