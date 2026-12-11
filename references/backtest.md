# Trader Backtest (India)

Answers "would these technical rules have made money on NSE stocks, after costs?" Needs the patterns tool and a `trader/universe.csv` from the scanner.

## Run
1. `python3 swing.py backtest fetch` downloads ~5 years of daily bars for the universe and benchmark (cached, incremental).
2. `python3 swing.py backtest run` simulates the rules day by day and prints the report; files go to `trader/backtest_report.json` and `trader/backtest_trades.csv`. Options: `--limit 100` for a quick test, `--rs 80`, `--no-regime`, `--trail 3`, `--hold 30`, `--max-positions 10`, `--patterns vcp,pullback` (names: base_breakout/breakout, vcp, pullback, high_tight_flag/flag, cup_with_handle, double_bottom). Compare patterns with `by_pattern` and drop any that have too few trades or negative out-of-sample expectancy.
3. `python3 swing.py backtest montecarlo` (after `run`) reshuffles the backtest's trades 5,000 times to show the spread of outcomes: median and 5th-percentile return, typical and bad-case drawdown, chance of losing money or suffering a >20% drawdown. Use `--risk 0.5` to see how smaller bets change it. Trades are treated as independent, so real drawdowns can be worse; plan around the bad case.
4. `python3 swing.py backtest sweep` tries 72 combinations of RS cutoff, regime filter, trailing stop and holding limit and ranks them by in-sample results while showing out-of-sample next to them.

## How the simulation works
Signal at the close -> buy at the next session's open plus slippage (0.10%/side) -> stop at the pattern's stop (fills at the open if the stock gaps through it) -> trailing stop 3 ATR below the highest close -> time exit after 30 sessions -> round-trip costs 0.25% (brokerage, STT, charges; an assumption to adjust). Risk 1% of equity per trade, max 20% in one stock, max 10 positions, one position per stock. The last 30% of the period is reported separately as out-of-sample. Results are in R-multiples (profit divided by initial risk).

## How to read the results (tell the user honestly)
- Trust the **out-of-sample** line, not the overall one. Expectancy (avg_R) clearly above 0 after costs, profit factor above ~1.3, and at least ~100 trades out-of-sample is a minimum for taking it seriously; fewer trades means luck cannot be ruled out.
- Compare equity CAGR and max drawdown with the benchmark buy-and-hold. A strategy that earns less than the index with similar drawdown is not worth the effort.
- `signal_edge` measures the average 20-day return of the signals versus the benchmark, independent of exit rules. If it is about zero, the entries have no edge and good-looking R results are coming from the exit rules or the market's drift.
- In the sweep, favour a broad plateau of decent results over one top cell, choose settings on the in-sample column only, and never re-tune after peeking at out-of-sample.
- Look at `by_year`: one great year carrying everything is a warning.

## Hard limits to state every time
- Fundamentals are NOT tested: no point-in-time financial data is available. Only the technical half is validated; the fundamental gate can only be checked by paper trading forward.
- Survivorship bias: the universe is today's Nifty 500, so past losers that dropped out are missing and results look better than reality.
- Costs, slippage and fills are assumptions; real fills in illiquid stocks and circuit-limit days are worse.
- Past performance does not predict future returns. Not financial advice.

## Comparing exit policies
`python3 scripts/swing.py backtest compare-exits` runs the same entry signals through every exit policy (trailing only, breakeven, partial profit-taking at the targets) and prints trades, in-sample and out-of-sample average R, profit factor, win rate, CAGR and drawdown side by side. Judge on out-of-sample results, expect profit-taking to raise the win rate and cut the average winner, and remember a lower drawdown bought with a much lower average R is a trade-off, not a free improvement. The chosen policy then drives the exit and monitor tools through `exit.policy`.

## Backtester vs Time Machine
The backtester tests the whole rule set on many stocks over years (does the system work?). The Time Machine (timemachine.md) replays one specific trade from now (what could happen to this pick?). Use the backtest first; its record for each pattern also appears next to every pick.
