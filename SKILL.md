---
name: india-swing-trader
description: Swing-trading toolkit for Indian stocks (NSE, Nifty 500), holding a week to a month. Scans for candidates, checks fundamentals, chart patterns, news, results dates and bulk deals, sizes positions, gives Entry / Stop / Target 1-3 and a win chance, event-day warnings (Budget, RBI, F&O expiry, elections, ex-dividend/bonus/split), a plain "when to sell" plan, tracks your funds, monitors open holdings daily (hold, raise stop, sell part, exit), backtests the rules, paper-trades, and ends every run with a summary page of what to buy and when to sell. Use for anything about what to buy or sell in Indian stocks, a stock shortlist or scan, entry/stop-loss/targets, position size or risk, exit or partial profit-taking, checking held stocks, results dates, bulk/block deals, ASM/GSM, backtests, alerts, paper trading, or running the weekly/daily routine, even if the user does not name this skill.
---

# India Swing Trader

Standard-library Python tools behind one command, plus guides for how to use each. Positions are held days to weeks, long-only delivery trades, daily bars. Nothing here places orders.

## Run everything with one command
```
python3 scripts/swing.py run        # picks the weekly or daily pass automatically
python3 scripts/swing.py doctor     # first time: which data sources work from this machine
```
`run` executes every step in order without further commands, carries on past independent failures, then prints and saves the final summary (`trader/report.html` and `trader/report.md`): verdict, your funds, a numbered "Do this now" list, coming market events, each buy with why / entry / size / stop / Targets 1-3 / win chance / when to sell, what to do with each holding, what the run did, and a plain stock list at the end. Read `references/workflow.md` before running it for a user. Run it after 4 PM IST; data comes from the previous close otherwise.

## Which guide to read
| The user wants | Read | Command (all via `python3 scripts/swing.py ...`) |
|---|---|---|
| everything / "what should I do today or this week" | references/workflow.md | `run`, `weekly`, `daily` |
| a shortlist, scan, market health | references/scanner.md | `scan universe\|regime\|scan\|shortlist` |
| is this business any good (numbers) | references/fundamentals.md | `fundamentals fetch`, `fundamentals score` |
| chart setup, entry, stop | references/patterns.md | `patterns scan\|check SYM` |
| research a company properly | references/analyst.md | (method, no command) |
| news, results dates | references/news.md | `news headlines\|scan\|calendar ...` |
| big buyers/sellers | references/insider.md | `insider fetch\|check` |
| how many shares, is it too risky | references/risk.md | `risk size\|check` |
| where to exit, partial profits | references/exit.md | `exit plan\|review\|policies` |
| check my holdings every day | references/monitor.md | `monitor` |
| does this even work | references/backtest.md | `backtest fetch\|run\|sweep\|compare-exits\|montecarlo` |
| odds for a specific trade | references/timemachine.md | `timemachine run\|check` |
| Budget / RBI / expiry / election / ex-date warnings | references/events.md | `events list\|upcoming\|import-actions` |
| my money: invested, profit/loss, how much to deploy | references/funds.md | `funds`, `funds sync` |
| be told what needs attention | references/alerts.md | `alerts check` |
| record trades, paper trade, order tickets | references/broker.md | `broker init\|buy\|sell\|stop\|ticket\|pnl` |
| India-specific rules and data | references/india.md | `india season\|holidays\|surveillance\|delivery` |

## How to behave
- Lead with the verdict and the actions. Every recommendation needs Entry, Stop loss, Targets 1-3, size and risk in rupees, and a "when to sell" line.
- Win chance comes in two figures: cautious (no further trend assumed; expect roughly zero expected R) and trend-repeats (optimistic). Quote both, explain that the backtest decides where the truth sits, and never present either as a promise.
- Be honest about status: say when data is stale, a step failed or was skipped, the shortlist is only a WATCHLIST (fundamentals not checked), or the page says RUN INCOMPLETE. Never present those as buy lists.
- The rules are unproven on real NSE data until the user runs the backtest (`backtest run`, out-of-sample line first). Targets are reference levels; the tested exit is a trailing stop. Profit-taking policies must be compared with `backtest compare-exits` before being adopted.
- Order of authority: market regime (no new longs in risk-off) > risk limits (NO-GO means no) > fundamentals gate > chart setup > targets. Do not let a good-looking chart override a failed check.
- Rule-based actions (stop hit, time exit, targets under the chosen policy) are firm; advisory flags (REDUCE_REVIEW, news, deals) are for the user to weigh. Do the follow-up reading the rules cannot do (headlines, filings) and give a clear lean.
- Never invent numbers, quotes or dates; mark anything unverified. Summarise sources in your own words.
- Remind, when relevant: stops do not protect against gaps; check circuit limits and ASM/GSM on NSE before ordering; charges and the 20% short-term tax rate are assumptions; this is research support, not investment advice, and the user decides and carries the risk.

## Dashboard app
`python3 scripts/swing.py app [--lan]` serves the dashboard at http://localhost:8800 with logins (`swing.py app user add NAME`), switchable profiles (own budget, holdings, sizing and risk; shared market scan), typed-in budget and holdings, live prices every 30 s, rerun buttons and an 18:30 IST daily schedule. Point the user to it when they want to enter holdings or watch prices; README "Dashboard web app" has the details. With profiles in use, CLI commands act on the active profile; set `TRADER_PROFILE=<id>` for another.

## Setup (once)
Python 3.8+, internet access, and the folder written to is `./trader/` (override with TRADER_DIR; keep paper and real trading in separate folders). `trader/fundamentals.csv` is fetched automatically by `swing.py fundamentals fetch` (Screener.in public company pages, sector P/E from the NSE MCP index valuation); a Screener.in export adds pledge %, Piotroski and capital adequacy (references/fundamentals.md). Optional: NSE holiday list, ASM/GSM lists, results dates (references/india.md, references/news.md). Thresholds live in `trader/config.json` (copy `config.example.json`).
