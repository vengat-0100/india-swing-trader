# Autopilot (swing.py run)

One command runs every step in order and ends with the summary page. The user does not have to type the next command.

- `python3 scripts/swing.py run` picks the pass automatically: the full weekly pass if the last scan is older than 6 days (or missing), otherwise the quick daily pass.
- `swing.py weekly`: universe -> market regime -> scan -> fundamentals -> chart patterns -> shortlist -> time machine (odds per pick) -> news -> bulk/block deals -> delivery -> funds -> risk plan -> monitor -> alerts -> report.
- `swing.py daily`: regime -> deals -> delivery -> news -> funds -> monitor -> alerts -> report.
- `--dry-run` shows the steps. `--stop-on-error` halts at the first failure (default: carry on). `--strict` refuses to build the shortlist without the fundamentals check.

## What the user gets at the end
A printed summary and `trader/report.html` (open in a browser; works on a phone) plus `trader/report.md`: the verdict, your funds (account value, invested, profit/loss, deployable cash), a numbered "Do this now" list (sell / review / raise stop / buy), the coming market events, each buy with why, entry, size, stop, Targets 1-3, win chance, event risk and a plain-English "when to sell", the holdings with tomorrow's action, what the run did, and last of all a plain "stock list at a glance" (why buy, buy price, stop loss, Targets 1-3, win chance, risk:reward, shares and risk, things to watch). A failed step never stops independent steps; steps that depend on it are marked blocked, and the page then says RUN INCOMPLETE and not to act on it.

## The one manual step
`trader/fundamentals.csv` is fetched automatically by `swing.py fundamentals fetch` (Screener.in public company pages, sector P/E from the NSE MCP index valuation) (see fundamentals.md). If the fetch fails and no CSV exists the run still finishes, but the shortlist is labelled WATCHLIST ONLY and the page tells the user nothing is cleared to buy. Never present an unvetted watchlist as a buy list.

## How to run it for the user
1. First time: `swing.py doctor` (which data sources work from this machine), then `swing.py broker init --capital N --mode paper`, and ask them to run the backtest before trusting the rules (backtest.md).
2. Run `swing.py run`. If it says the NSE session is open, tell them the data is as of the previous close and to re-run after 4 PM IST.
3. Walk through the report: market verdict, the Do-this-now list, each pick (entry, stop, targets, size, flags), then holdings. Offer an analyst memo (analyst.md) for any pick they want to act on, and add missing results dates (news.md).
4. When they trade, record it with the broker tool. Schedule `swing.py run` after 4 PM IST with cron or Task Scheduler.
5. Say plainly what was skipped, stale or failed. Nothing here places orders.

## Profiles and the app
With profiles (created by `swing.py app` on first start) a run does the shared market steps once, then for every profile its own steps (track update, news, funds, risk plan, track log, monitor, alerts, live check) and its own report in `trader/profiles/<id>/`. Shared steps log to `run_log.json`, each profile's to its `personal_run_log.json`; the page shows both. The app reruns any single step from that log.

## Order of authority
Market regime / breadth (no new longs in risk-off) > risk limits (NO-GO means no) > fundamentals gate > chart setup > targets. Do not let an attractive chart override a failed upstream check.
