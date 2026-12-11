#!/usr/bin/env python3
"""Live confirmation with NSE's cm-market quote (1-3 minutes behind): is a setup triggering, is a stop being breached right now?

  python3 swing.py confirm                       # open positions + shortlist picks
  python3 swing.py confirm --symbols TCS,INFY

Everything else in this bot runs on daily bars after the close. This is the one intraday look, and it is advice for YOU, never an order:
  positions   STOP BREACHED / close to stop / current P&L in R
  picks       TRIGGERED / EXTENDED (do not chase) / WAITING / INVALIDATED
An intraday touch of the entry is not the tested signal (a strong CLOSE on volume is): the message says so. Needs the NSE MCP connection
(swing.py mcp probe). Without a live quote it says so; it never guesses a price. Not financial advice.
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import trader_common as tc  # noqa: E402


def evaluate(positions, picks, quotes, cfg):
    """quotes {SYMBOL: price or None} -> list of {symbol, kind, level, message}. Pure function."""
    ac = cfg["alerts"]
    out = []
    for p in positions:
        s = p["symbol"].upper()
        px = quotes.get(s)
        if px is None:
            out.append({"symbol": s, "kind": "position", "level": "info", "message": "no live quote"})
            continue
        stop = p.get("stop_now") or p.get("stop")
        entry = p.get("entry")
        risk = (entry - p["stop"]) if entry and p.get("stop") and entry > p["stop"] else None
        r_txt = (" (%+.1fR)" % ((px - entry) / risk)) if risk else ""
        if stop and px <= stop:
            out.append({"symbol": s, "kind": "position", "level": "high", "message":
                        "STOP BREACHED: live Rs %.2f is at or below your stop Rs %.2f%s. The plan says exit; the daily-bar tools only act after the close, so decide now." % (px, stop, r_txt)})
        elif stop and (px - stop) / px * 100 <= ac["stop_proximity_pct"]:
            out.append({"symbol": s, "kind": "position", "level": "medium", "message":
                        "Close to stop: Rs %.2f is %.1f%% above Rs %.2f%s." % (px, (px - stop) / px * 100, stop, r_txt)})
        else:
            out.append({"symbol": s, "kind": "position", "level": "ok", "message": "Rs %.2f, stop Rs %.2f is safe%s." % (px, stop or 0, r_txt)})
    for pk in picks:
        s = pk["symbol"].upper()
        pl = pk.get("plan") or {}
        px = quotes.get(s)
        if px is None or not pl:
            out.append({"symbol": s, "kind": "pick", "level": "info", "message": "no live quote"})
            continue
        entry, stop = pl["entry"], pl["stop"]
        state = (pk.get("pattern") or {}).get("state", "")
        if px <= stop:
            out.append({"symbol": s, "kind": "pick", "level": "medium", "message": "INVALIDATED: Rs %.2f is at or below the stop Rs %.2f. Drop this setup." % (px, stop)})
        elif px > entry * (1 + ac["extended_pct"] / 100.0):
            out.append({"symbol": s, "kind": "pick", "level": "medium", "message":
                        "EXTENDED: Rs %.2f is %.1f%% above the entry Rs %.2f. Do not chase; wait for a pullback." % (px, (px / entry - 1) * 100, entry)})
        elif px >= entry:
            note = (" The tested signal needs a strong CLOSE on volume: an intraday touch is not confirmation, so the safer reading is to wait for the close." if state == "setup" else "")
            out.append({"symbol": s, "kind": "pick", "level": "high", "message": "TRIGGERED: Rs %.2f is above the entry Rs %.2f (stop Rs %.2f).%s" % (px, entry, stop, note)})
        else:
            out.append({"symbol": s, "kind": "pick", "level": "ok", "message": "Waiting: Rs %.2f is %.1f%% below the entry Rs %.2f." % (px, (1 - px / entry) * 100, entry)})
    order = {"high": 0, "medium": 1, "ok": 2, "info": 3}
    return sorted(out, key=lambda a: (order[a["level"]], a["symbol"]))


def get_quotes(symbols, cfg, fetch=None):
    """-> ({SYMBOL: price|None}, {SYMBOL: error text})"""
    import nse_mcp
    fetch = fetch or (lambda s: nse_mcp.live_quote(s, cfg)["price"])
    q, err = {}, {}
    for s in symbols:
        try:
            q[s] = fetch(s)
        except Exception as e:  # noqa: BLE001
            q[s] = None
            err[s] = str(e)[:100]
            if "paused" in err[s] or "Tunnel" in err[s] or "urlopen" in err[s]:
                break      # the server is unreachable: do not wait on every symbol
    return q, err


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--symbols")
    args = ap.parse_args(argv)
    cfg = tc.load_config()
    pf = tc.read_json("portfolio.json") or {}
    positions = pf.get("positions", [])
    picks = (tc.read_json("shortlist.json") or {}).get("picks", [])
    if args.symbols:
        want = {x.strip().upper() for x in args.symbols.split(",")}
        positions = [p for p in positions if p["symbol"].upper() in want]
        picks = [p for p in picks if p["symbol"].upper() in want]
    syms = sorted({p["symbol"].upper() for p in positions} | {p["symbol"].upper() for p in picks})
    if not syms:
        print("Nothing to confirm: no open positions or shortlist picks.")
        return 0
    quotes, err = get_quotes(syms, cfg)
    if not any(v is not None for v in quotes.values()):
        print("No live quote available (%s). Run `swing.py mcp probe`; nothing was guessed." % (next(iter(err.values()), "unknown error")))
        return 1
    alerts = evaluate(positions, picks, quotes, cfg)
    stamp = tc.now_ist().strftime("%H:%M IST")
    print("Live check at %s (NSE quotes run 1-3 minutes behind; advice only, never an order)\n" % stamp)
    for a in alerts:
        print("  [%-6s] %-12s %s" % (a["level"].upper(), a["symbol"], a["message"]))
    tc.write_json("confirm.json", {"generated": tc.now_ist().isoformat(timespec="seconds"), "alerts": alerts})
    return 0


if __name__ == "__main__":
    sys.exit(main())
