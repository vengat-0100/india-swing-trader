# Trader Scanner (India, swing timeframe)

Narrows ~500 stocks to a handful of high-quality swing candidates. Daily bars only, run after the 3:30 PM IST close. Positions are held for a week to a month, never intraday.

## Pipeline
1. `python3 swing.py scan universe` (once, or monthly) saves the Nifty 500 list.
2. `python3 swing.py scan regime` checks the market. If it says `risk-off` (benchmark below its 200 DMA) tell the user plainly that the system recommends no new longs, and why.
3. `python3 swing.py scan scan` applies Gate 0 (liquidity: 20-day average traded value >= Rs 10 Cr, price >= Rs 50) and Gate 3 (Minervini-style trend template + relative strength in the top 30% of the universe). Writes `trader/scan.json`.
4. Run **the fundamentals tool** on the candidates, then **the patterns tool**.
5. `python3 swing.py scan shortlist` merges everything into `trader/shortlist.json`: composite score = RS 30% + fundamental quality 30% + earnings momentum 20% + chart setup 20% (with 8+ candidates each component is rank-normalised so differently scaled scores weigh equally), max 2 stocks per sector, results-blackout applied.

## Market health
`scan.json` includes breadth: the share of liquid stocks above their 200 DMA. Below 40% the shortlist is cut to 5 names; below 25% it returns nothing (as does a `risk-off` benchmark). Say this plainly: "the system sees no good time to buy right now" is a valid result.

## Speed
Price history is cached per stock and topped up incrementally (about one month of fresh bars) instead of re-downloaded; any sign of a split or bonus re-adjustment triggers a clean re-download.

Add `--skip-fundamentals` or `--skip-patterns` only if the user explicitly wants a partial list, and say that the list is then unvetted.

## Results blackout
If `trader/events.csv` exists (columns `symbol,date,event`, date as YYYY-MM-DD), stocks with an event in the next 7 days are dropped. Use the news tool (`calendar import` / `calendar add`) to keep it current, and ask the user for upcoming results dates for the candidates before trusting the shortlist.

## How to present results
For every pick always give this block, in this order (the tool prints it and stores it as `plan` in `trader/shortlist.json`):
- **Entry** price and how to use it: "buy only on a move above" for a `setup` (wait for the trigger; do not buy early), or "buy near" for a `triggered` stock (confirm at the open; skip if it gaps well above).
- **Stop loss** and how far away it is in %.
- **Target 1, 2, 3** with the % gain to each. These are 1x, 2x and 3x the initial risk above entry, rounded to the NSE 0.05 tick (entry rounds up, stop and targets round down). They are reference levels, not forecasts.
Then: symbol, sector, pattern and state, one line on why it passed fundamentals, and the main risk (gap risk over results, sector concentration, circuit limits for small caps).
Be explicit that the tested exit rule is a trailing stop (see the exit tool), not selling at fixed targets; if the user wants to book partial profits at T1-T3, that variation is not backtested yet. Stops are suggestions and gaps can jump past them. Thresholds live in `trader/config.json` (`shortlist.targets_r` sets the target multiples); never change them silently.

## Rules
- Never place orders or imply certainty. This is research support, not advice; the user decides and bears the risk.
- If more than ~30% of downloads fail, say the data source is rate-limiting and to re-run later; do not present partial results as complete.
- Mention the data date (`as_of`) so the user knows how fresh it is.

## India exclusions
The scan drops strong stocks that look circuit-prone (a stop may not execute) or sit on the loaded ASM/GSM surveillance lists, and lists them under `excluded` in `trader/scan.json` and in the scan output; mention them to the user. In a results season each pick shows its known results date or RESULTS DATE UNKNOWN. Each shortlist records `fundamentals_checked`; when it is false the list is a WATCHLIST, not a buy list. See india.md.

## Events on each pick
Each shortlist pick carries its upcoming events (see events.md) and the report lists the ones inside the holding window. The shortlist step itself does not block on market-wide events; the risk plan warns.
