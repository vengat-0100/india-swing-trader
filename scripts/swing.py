#!/usr/bin/env python3
"""India swing trader - one entry point for every tool.

  python3 swing.py run                  # EVERYTHING in order, then the final summary (auto picks weekly or daily)
  python3 swing.py weekly | daily       # force the full or the quick pass
  python3 swing.py all [--portfolio FILE --cash N]   # EVERYTHING in order: data, scan, picks, risk, track, validation, your portfolio, final report
  python3 swing.py doctor               # check that each data source works from this machine
  python3 swing.py feeds probe|meetings|deals|holidays   # NSE website feeds: results dates, bulk/block deals, holidays
  python3 swing.py track log|update|report   # forward paper-test of every recommendation (hit rates, calibration)
  python3 swing.py confirm [--symbols A,B]   # live NSE quote check: setup triggered? stop breached?
  python3 swing.py freshness            # is the data the last completed session?
  python3 swing.py app [--lan]                # the dashboard as a web app: logins, two profiles, typed-in holdings, live prices, rerun buttons
  python3 swing.py app user add NAME           # create a login for the app
  python3 swing.py telegram setup|test|run    # Telegram morning check-in: asks what you traded, updates the portfolio, sends the dashboard
  python3 swing.py screener probe|flags SYM   # local screener-mcp server: fundamentals, promoter pledge, red flags
  python3 swing.py mcp probe|tools|history SYM|quote SYM   # NSE official MCP data source (config data_source: auto|mcp|yahoo)

  python3 swing.py scan universe|regime|scan|shortlist        python3 swing.py fundamentals fetch|score|template|show SYMBOL
  python3 swing.py patterns scan|check SYMBOL                 python3 swing.py risk init|size|check|portfolio
  python3 swing.py exit plan|review|policies                  python3 swing.py monitor
  python3 swing.py backtest fetch|run|sweep|compare-exits|montecarlo
  python3 swing.py news headlines|scan|calendar ...           python3 swing.py insider fetch|import|check
  python3 swing.py alerts check                               python3 swing.py broker init|buy|sell|stop|positions|pnl|ticket
  python3 swing.py india season|holidays|surveillance|circuit|delivery ...
  python3 swing.py events list|upcoming|add-market|import-actions     python3 swing.py funds [sync|deposit|withdraw]
  python3 swing.py timemachine run|check SYMBOL --entry X --stop Y
  python3 swing.py report               # rebuild the summary page from the latest files

Data lives in ./trader/ (override with TRADER_DIR). Nothing here places orders. Not financial advice.
"""
import importlib
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

MODULES = {"scan": "scan", "fundamentals": "fundamentals", "patterns": "patterns", "risk": "risk", "exit": "exits", "backtest": "backtest",
           "news": "news", "insider": "insider", "alerts": "alerts", "broker": "broker", "monitor": "monitor", "report": "report",
           "india": "india", "workflow": "workflow", "doctor": "doctor", "events": "events", "funds": "funds", "timemachine": "timemachine", "mcp": "nse_mcp",
           "feeds": "nsefeeds", "screener": "screener_mcp", "telegram": "telegram_bot", "track": "track", "confirm": "confirm", "freshness": "freshness",
           "app": "webapp"}


def resolve(argv):
    """Map the command line to (module name, argv for that module)."""
    cmd, rest = argv[0], argv[1:]
    if cmd == "run":
        return "workflow", ["auto"] + rest
    if cmd in ("weekly", "daily", "all"):
        return "workflow", [cmd] + rest
    if cmd in MODULES:
        return MODULES[cmd], rest
    raise KeyError(cmd)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(__doc__)
        return 0
    try:
        mod, rest = resolve(argv)
    except KeyError:
        print("Unknown command %r.\n" % argv[0])
        print(__doc__)
        return 2
    return importlib.import_module(mod).main(rest) or 0


if __name__ == "__main__":
    sys.exit(main())
