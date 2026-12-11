# India Swing Trader (one bundle) — v2.3

**What's new in v2.3**
- Dashboard (`trader/report.html`) split into tabs: Today (verdict, summary tiles, "Do this now", checks before ordering), Buy list, Holdings,
  Funds, Calendar, Run details and Read this. Counts on the tabs (actions, events, failed steps); arrow keys switch tabs; the open tab is kept in
  the address (`report.html#buy`); works on a phone; without JavaScript every section is shown in order.
- Win-chance minimum removed by default (`timemachine.min_win_chance_pct` is now `null`). The 75% rule blocked every pick, since the cautious win
  chance sits near break-even by design. Set a number in `trader/config.json` to turn it back on.

**What's new in v2.1**
- Dashboard (`trader/report.html`) rebuilt as clean tables: summary tiles, "Do this now", one trade-candidates table (win chance bar, entry, stop,
  targets 1-3, R:R, shares, position, risk, BUY/SKIP decision with reason, expandable details), holdings, funds, events and run steps.
- Buy rule: a pick is a BUY only when its cautious Time Machine win chance is at least `timemachine.min_win_chance_pct` (75% in v2.1; off by default from v2.3).
- Fundamentals fetch automatically (`swing.py fundamentals fetch`, part of the weekly run): Screener.in public company pages, sector P/E from the
  NSE MCP sectoral index valuation. A Screener.in export is now optional (adds pledge %, Piotroski, capital adequacy).

Everything from the earlier phases in one folder: scanner, fundamentals, chart patterns, news and results calendar, bulk/block deals,
risk sizing, exit policies, daily portfolio monitor, alerts, backtester, per-trade Time Machine (win chance), event-day warnings, funds manager,
paper-trading ledger, and an autopilot that runs it all and ends with a summary page. Standard-library Python, one entry point (`scripts/swing.py`), one shared module.

> Research support only, not financial advice. The rules are textbook starting points that have **not** been tested on real NSE data by me.
> Nothing here places orders. Paper-trade first.

## Install
Python 3.8+ and internet access. Claude Code: copy this folder to `~/.claude/skills/india-swing-trader` (Claude then follows `SKILL.md`).
Without Claude you can run the same commands yourself.

```bash
cp -r india-swing-trader ~/.claude/skills/        # or anywhere
mkdir ~/swing && cd ~/swing                       # data is written to ./trader/
python3 ~/.claude/skills/india-swing-trader/scripts/swing.py doctor
```

## Use it: one command
```bash
python3 .../scripts/swing.py run       # full pass if the last scan is >6 days old, otherwise the quick daily pass
```
It runs, in order and without further input: universe -> market regime -> scan -> fundamentals -> chart patterns -> shortlist -> **time machine** (win chance)
-> news -> bulk/block deals -> delivery % -> **funds** -> risk-sized plan -> holdings monitor -> alerts -> **final summary** (`trader/report.html` + `report.md`).
A failed step does not stop independent steps; dependants are marked blocked; a broken run says RUN INCOMPLETE. See `examples/sample_report.html`
(fictional data) for what the final page looks like. The samples were made with v2.1 (single page, 75% win-chance rule on); a v2.3 run shows tabs and no win-chance minimum.

Fundamentals are fetched automatically by `swing.py fundamentals fetch` (Screener.in public company pages, sector P/E from the NSE MCP index valuation) into `trader/fundamentals.csv` as part of the weekly run. Pledge %, Piotroski and bank capital adequacy are not on the free
page: add a Screener.in export to cover them (your exported rows win while fresh). If the fetch fails and no CSV exists, the run still finishes but labels
the shortlist WATCHLIST ONLY (references/fundamentals.md).

### Before trusting it
```bash
python3 .../swing.py backtest fetch && python3 .../swing.py backtest run        # read the OUT-OF-SAMPLE line
python3 .../swing.py backtest compare-exits                                     # trailing stop vs partial profit-taking
python3 .../swing.py backtest montecarlo
```

### Day to day
```bash
python3 .../swing.py broker init --capital 1000000 --mode paper   # once
python3 .../swing.py broker ticket                                # order tickets from the risk plan: place orders by hand
python3 .../swing.py broker buy TCS --qty 40 --price 4105 --stop 3922 --sector IT
python3 .../swing.py run                                          # after 4 PM IST; schedule it with cron / Task Scheduler
```

## What is in the final page
Verdict (market, breadth, WATCHLIST/INCOMPLETE warnings) -> **your funds** (account value, invested, profit/loss, deployable cash, tax to set aside) ->
numbered "Do this now" (SELL / REVIEW / raise STOP / BUY) -> **coming market events** -> per pick: why, entry and how to trigger it, shares, position and
risk in rupees, stop, Targets 1-3, **win chance**, "when to sell" under your exit policy, **event risk**, results date, news/deal/delivery flags -> holdings with
tomorrow's action and stop -> every step the run performed -> **a plain stock list at a glance** (why buy, buy price, stop loss, Targets 1-3, win chance,
risk:reward, shares and risk, things to watch) -> caveats.

## India-specific features
Tick-size rounding, lakh/crore formatting, NSE holiday list, results-season warnings for unknown results dates, circuit-prone and ASM/GSM exclusion,
delivery %, Indian charges and short-term tax in sizing and P&L, and **event-day warnings** for the Union Budget, RBI policy dates, F&O monthly expiry
(last Tuesday), elections, and each stock's ex-dividend / bonus / split dates (with a guard that stops advice after an unadjusted bonus or split).
Details: references/india.md, references/events.md.

## Funds and win chance
`swing.py funds` tracks money put in, account value, invested %, profit/loss, tax to set aside and deployable cash, and feeds position sizing.
`swing.py timemachine run` replays each pick thousands of times on the stock's own gap-prone history and reports a cautious win chance (no further trend assumed)
and a trend-repeats figure. See references/funds.md and references/timemachine.md.
**Buy rule:** a pick becomes a BUY when every risk check passes. The win chance is shown for information; there is no minimum by default, because the
cautious figure removes the trend and so sits near break-even (typically 30-45%) by design. To require one, set `timemachine.min_win_chance_pct` in
`trader/config.json` to a level the backtest supports; below it, or when the win chance could not be computed, the risk plan marks the pick NO-GO and the
dashboard shows it as SKIP. The dashboard (`trader/report.html`) lists every
candidate in one table with its win chance bar, levels, size and decision.

## Exit policies and the daily monitor
Default exit = trailing stop (the baseline the backtest was built around). Optional profit-taking policies (`swing.py exit policies`): breakeven,
partial_third, partial_half, scale_out, thirds. The monitor tells you exactly how many shares to sell when a target is reached and raises advisory
flags (below the 50-day average, heavy-volume down day, gave back half the gain, risk-off market, news, big selling). Compare policies with
`backtest compare-exits` before switching. Details: references/exit.md, references/monitor.md.

## Data source: NSE official MCP (new)
`config.json` key `data_source`: `auto` (default) = NSE MCP for the daily top-up and Yahoo for the big first download, each backing up the other; `mcp` = NSE MCP only (slow);
`yahoo` = Yahoo only. Run `python3 scripts/swing.py mcp probe` once on your own machine: it calls every NSE tool, saves the raw replies to `trader/mcp_probe/`
and says whether the history parser understood them. Bhavcopy prices are not split/bonus adjusted, so a series with a >30% one-day move is refused and Yahoo is used instead.
After 3 failed MCP calls in a row the bot pauses MCP for 5 minutes. NSE's terms: educational/informational use, not real-time trading or commercial use.
**The reply formats were not visible when this was written, so the parser has been tested only against a fake server: run the probe first.**

### Using the NSE servers inside Claude Code (optional, separate from the bot)
The bot calls the NSE URLs itself, so this is only for letting Claude query NSE live in a chat (and to inspect real reply formats). Native HTTP, no `mcp-remote` needed:
```bash
claude mcp add --transport http nse-bhavcopy https://mcp.nseindia.in/bhavcopy/cm/mcp
claude mcp add --transport http cm-market https://mcp.nseindia.in/cmmkt/mcp
```
(Claude Desktop instead: your `mcpServers` JSON with `npx -y mcp-remote <url>` works as before.) If the shell where the bot runs cannot reach NSE
(some cloud sessions allow only package registries and GitHub), run the bot on your own machine or Termux, or set `data_source` to `yahoo`.

## Validation gate and survivorship (new)
`python3 scripts/swing.py backtest validate` fetches 5 years, backtests with your fixed settings and applies pass/fail gates: enough trades, out-of-sample
average R and profit factor after costs, out-of-sample edge distinguishable from luck (avg R minus 1.64 standard errors > 0), edge kept out-of-sample,
drawdown, profitable years, Monte-Carlo loss chance and drawdown, and a survivorship stress. Result: `trader/backtest_verdict.json`, shown as "Rules status"
on the summary page (VALIDATED / NOT_VALIDATED / INSUFFICIENT_DATA; goes stale after 45 days). Thresholds are judgement calls: change them under `validation`
in config.json BEFORE looking at results. Tested on synthetic data: pure noise fails, a planted trend edge passes.
Survivorship: put `trader/universe_history.csv` (symbol,added,removed) to trade a stock only while it was an index member; put price files of delisted names in
`trader/extra_history/SYMBOL.csv` (date,open,high,low,close,volume). A held stock whose data ends early is sold at its last close less 10%.
Without these files the bias remains; the stress test assumes 5% of trades were names that later collapsed (-1.5R), an assumption, not a measurement.
Corporate actions: NSE MCP prices are rescaled for bonus/split ex-dates from `get_corporate_actions`; demergers/mergers or unreadable actions make the bot refuse
that series and use Yahoo.

## One command for everything
```
python3 scripts/swing.py all                      # asks for your holdings, then runs every step in order and prints the final summary
python3 scripts/swing.py all --portfolio holdings.csv --cash 150000    # same, without questions
```
Order: portfolio intake, holidays, regime, scan, freshness, track update, fundamentals status, results dates, patterns, shortlist, time machine, news, deals,
insider check, delivery, funds, risk plan, track log, monitor, alerts, validation (only when missing or older than 45 days), live check (only while the market
is open), then the summary. If a step fails, the rest still run and the summary lists what failed.
Portfolio: with no ledger and a person at the keyboard it asks for a holdings CSV (a Zerodha/Groww export works: symbol, quantity, average price; optional
stop, buy date, sector) and your free cash; press Enter to skip and every portfolio step is skipped. Saved portfolios are reused without asking. Scheduled
runs (cron/Termux) never ask. Holdings without a buy date are tracked from the last close; imported holdings are not charged brokerage again.
`swing.py run` (auto weekly/daily) is the same without validation.

## Remaining pieces
- **Freshness** (`swing.py freshness`): compares the newest bar with the last completed NSE session (today after 18:00 IST, skipping weekends and listed
  holidays). 1-2 sessions behind = warning on the page; 3+ = the page refuses to call anything actionable.
- **NSE web feeds** (`swing.py feeds probe|meetings|deals|holidays`): results dates (board meetings) into the results blackout, bulk/block deals when the old CSV
  files are gone (insider tries nsearchives, archives, then the website JSON), and the trading-holiday list. These are the website's own JSON endpoints and
  NSE can change them: run `feeds probe` once and send `trader/feeds_probe/*.json` if a parser fails.
- **Forward paper test** (`swing.py track log|update|report`): `weekly` logs every shortlist pick, `daily` follows them on daily bars (trigger, stop, T1-T3, MAE/MFE,
  time exit; stop first if a bar touches both). The report shows hit rates, average R, and whether the stated win chance matches reality. After 8 weeks and 20
  closed trades it says ACCEPTABLE / POOR. This is the check to pass before real money, together with `backtest validate`.
- **Live confirmation** (`swing.py confirm`): NSE cm-market quote (1-3 min behind): stop breached? setup triggered or extended? Advice only. An intraday touch
  of the entry is not the tested signal (a strong close on volume is).
- **Fundamentals** (`swing.py fundamentals status`): age and coverage of the CSV (stale after 100 days; names missing from it are listed). The weekly run
  refreshes fetched rows older than 7 days; `swing.py fundamentals fetch [--tickers A,B]` does it by hand.
- **Termux** (Android): `bash termux/setup.sh` installs packages, creates `~/trader`, and schedules `run_evening.sh` (18:30 Mon-Fri, report copied to Downloads and
  a notification with the verdict) and `run_confirm.sh` (10:30 and 14:15, notifies only on a breached stop or a triggered setup). Set Termux battery to Unrestricted.
  Untested on a real phone: check `~/trader/logs/` after the first scheduled run.

## Known limitations
- **Live feeds untested.** 215 offline tests pass (`python3 -m unittest discover -s tests`), but Yahoo Finance, NSE (universe, bulk/block, delivery) and
  Google News endpoints are unofficial and unverified from my environment. `swing.py doctor` tells you which work; each has a manual import fallback.
- **Rules unproven on NSE.** The backtester has survivorship bias (today's index members), no point-in-time fundamentals (the fundamentals gate can only be
  checked by paper trading forward), and assumed costs and slippage.
- Event dates marked expected or pending (Budget 2027, state elections) are not officially confirmed; F&O expiry is computed from the NSE rule; stock-level ex-dates need the NSE corporate-actions CSV import. Win chance is odds from a simulation, not a promise.
- Advisory monitor flags and delivery % are not backtested. Cup and double-bottom detectors will give false positives.
- Circuit detection is inferred from prices; price bands, ASM/GSM (unless loaded), ex-dates and corporate actions must be checked on NSE.
- Daily bars after the close: no intraday protection. Use broker-side stop orders. Charges and the 20% short-term tax rate are assumptions.
- Screener.in page layout and export columns change: if `fundamentals fetch` starts failing or a field goes blank, the parser in scripts/screener.py needs updating.
  Automated reading of Screener.in pages is your decision: check the site's terms of use. NSE sector P/E is standalone-earnings based and is only a rough sanity check.

## Screener-MCP (fundamentals, promoter pledge, red flags)

The bot can read fundamentals from the open-source [screener-mcp](https://github.com/LogeshR15/screener-mcp) server running on your own machine. It adds
the promoter **pledge %** (the page scraper could not get it) and a rule-based **red-flag list** per stock. If the server is not running, `fundamentals fetch`
silently falls back to reading Screener.in pages directly, then to your own Screener CSV export (which always wins while it is fresh).

1. Install and start it (HTTP, local only): `pip install screener-mcp`, then
   `MCP_TRANSPORT=streamable-http MCP_HOST=127.0.0.1 PORT=8000 screener-mcp`
   (Termux: `bash termux/start_screener.sh install` once; `run_evening.sh` starts it for you each evening.)
2. Check it: `python3 scripts/swing.py screener probe TCS` saves the raw replies to `trader/screener_probe/` and lists any blank fields. **Send me that folder if anything shows blank**: the reply shapes were read from the server's source code and tested with a fake server here, not against live Screener data.
3. Use it: `python3 scripts/swing.py fundamentals fetch` (also runs inside the weekly pass). Rows get `source=screener_mcp`; red flags go to `trader/screener_flags.json`; `python3 scripts/swing.py screener flags SYMBOL` prints them.
4. Claude Code: add the server to `.mcp.json` as `{"mcpServers":{"screener":{"command":"uvx","args":["screener-mcp"]}}}` to ask it questions directly in chat. The bot itself talks to the HTTP server from step 1.

Config: `screener_mcp.enabled` (true/false) and `screener_mcp.url` (default `http://127.0.0.1:8000/mcp`). Screener.in terms apply: personal, low-volume use. "Not flagged" for a pledge is stored as unchecked, not as zero.

## Dashboard web app: logins, profiles, typed-in holdings, live prices

```
python3 scripts/swing.py app user add NAME     # create a login (password asked twice); also: user list | user remove NAME | user passwd NAME
python3 scripts/swing.py app                   # this computer only:          http://localhost:8800
python3 scripts/swing.py app --lan             # also phones on your Wi-Fi:   http://<this PC's address>:8800 (printed at start)
```
- **Login**: every page needs a user ID and password. Passwords are stored only as salted PBKDF2 hashes (`trader/app_users.json`); 5 wrong tries lock that device out for a minute; sessions last 7 days or until Log out.
  It is plain HTTP: on `--lan` use a network you trust and never forward the port to the internet (for outside access use a private tunnel such as Tailscale).
- **Profiles**: switch, rename or add them in the header. Each profile has its own budget, holdings, trades, position sizing, risk, news and dashboard
  (`trader/profiles/<id>/`); the market scan, fundamentals and prices are shared. On first start the existing ledger became Profile 1 (backup in
  `trader/backup-before-profiles-*`). The command line uses the active profile; `TRADER_PROFILE=p2 python3 scripts/swing.py ...` picks another.
- **Inputs**: Funds tab sets the budget (starting capital, add or withdraw money); Holdings tab adds a holding (symbol, qty, buy price, date, stop),
  and each holding has Sell and Stop buttons. Every change goes through the same ledger rules as `swing.py broker`.
- **Live prices**: holdings and the buy list refresh every 30 seconds from NSE's live quote (1-3 minutes behind); without one the last close is
  shown in grey. P&L per holding and for the whole portfolio, in green or red.
- **Runs**: Run details has Run now / quick daily / full weekly and a Rerun button per step, with the live output. The full routine also starts by
  itself at 18:30 IST on trading days while the app is running (`"app": {"run_time": "18:30"}` in `trader/config.json`); the header shows the last
  run and a countdown to the next.
- The static `trader/profiles/<id>/report.html` is still written after every run (for Telegram/Termux); it is read-only.

## Telegram morning assistant (text only)

Each trading morning the bot messages you, asks what changed, updates your portfolio, and sends the dashboard. It also does the evening analysis and a live check by itself.

| When (IST) | What happens |
|---|---|
| 08:45 Mon-Fri (not NSE holidays) | "Good morning": asks (1) what you bought or sold, (2) money added or withdrawn. It reads your answer back, saves only after you reply **yes**, then sends the dashboard (`swing.py daily`) and `report.html`. |
| 09:30 | Live check of your shortlist and stops, sent as a short message (the first 15 minutes after the open are noisy, so it waits). |
| 18:30 | Full evening analysis (`swing.py weekly`: scan, picks, risk) so tomorrow's dashboard has fresh picks. |
| Sat 10:00 (Sun 10:00 reminder) | Asks for your whole portfolio and cash and **replaces** the saved one (old one backed up). |

**Set up once**
1. In Telegram, message @BotFather, send `/newbot`, copy the token. Keep it private.
2. Put it in the environment: Windows `setx TELEGRAM_BOT_TOKEN "123:abc"` (then open a new window), Mac/Linux/Termux `export TELEGRAM_BOT_TOKEN=123:abc` (add to your shell profile). Or save it in `trader/telegram_token.txt`.
3. `python3 scripts/swing.py telegram setup`, then send `/start` to your bot. Only that chat is ever answered.
4. `python3 scripts/swing.py telegram test`, then `python3 scripts/swing.py telegram run` and leave it running.

**What you type** (one per line): `bought TCS 10 @ 4100`, `bought TCS 10 @ 4100 sl 3950`, `sold INFY 5 @ 1500`, `added 50000` (also `50k`, `1.5 lakh`), `withdraw 20000`, `stop TCS 3950`, `none`.
Weekend: `TCS 10 4100` (symbol, quantity, average price, optional stop) one per line plus `cash 50000`, or attach your broker's holdings CSV. Commands: `/morning` `/weekly` `/report` `/status` `/cancel` `/help`.

**Keep the computer awake.** The assistant only works while the program runs, and a sleeping laptop does not run it.
- Windows: Settings > System > Power > Screen and sleep > "When plugged in, put my device to sleep" = Never. Closing the lid: Control Panel > Power Options > "Choose what closing the lid does" > Do nothing (plugged in).
- Mac: System Settings > Battery/Energy > prevent automatic sleeping when the display is off (or run `caffeinate -i python3 scripts/swing.py telegram run`).
- Start it at login: Windows Task Scheduler "At log on" running `python scripts\swing.py telegram run`; Mac/Linux a login item or `tmux`.
- If it was asleep at 08:45 it still asks when it wakes, until 11:30. A missed evening run happens until 23:30.
The time of the data: the morning dashboard uses yesterday's close (the market is shut at 08:45). The 09:30 live check is what shows today's trading.
