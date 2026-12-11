# Trader Exit (India)

Uses exactly the exit rules the backtester tests (set in `trader/config.json` under "backtest": `trail_atr` 3.0, `hold_days` 30), so what the user does matches what was validated:
1. Initial stop from the pattern (or swing low / ATR) - defines 1R.
2. Trailing stop = highest close since entry minus 3 x ATR (ATR measured at entry). It only moves up and is checked on closes; a gap below it fills at the open.
3. Time exit at the close of session 30.
Under the default policy there is no fixed profit target: winners run until the trail catches them (see Exit policies below).

## Commands
- `python3 swing.py exit plan TCS --entry 4100 [--stop 3900] [--shares 40]` prints the exit plan for a new trade (uses the shortlist stop if present).
- `python3 swing.py exit review` replays the rules for every position in `trader/portfolio.json` (needs `entry_date`) and writes `trader/exit_review.json` with HOLD / REVIEW (results within 7 days) / PREPARE_EXIT / EXIT / CHECK and tomorrow's stop level.

## How to present it
Give the user the single number to set tonight (next session's stop) and what action applies. The user raises the stop in their broker (a GTT order helps) after each close; this tool does not place orders. If it says EXIT because a stop was hit, tell them to verify whether the position was actually closed.
If a position has results within a week, say the stop cannot protect them from a gap and let them decide whether to reduce first.

## Limits
Session counting skips weekends and any holidays loaded with `swing.py india holidays import`; without that list the time-exit date is approximate. The rules are validated only to the extent the backtest is (see the backtest tool: survivorship bias, assumed costs). Discretionary overrides (selling into bad news) are the user's call; say so rather than pretending the rules cover them.

## Exit policies
`python3 scripts/swing.py exit policies` lists them: `trail` (default, the tested baseline), `breakeven` (stop to entry after +1R), `partial_third` / `partial_half` (sell part at Target 2, breakeven after +1R, trail the rest), `scale_out` (a quarter at each of Targets 1-3 and a runner), `thirds` (a third at each target, fully out at Target 3). Set `exit.policy` in `trader/config.json`. Profit-taking policies are not the baseline: run `swing.py backtest compare-exits` first and tell the user plainly what it shows (profit-taking usually raises the win rate and lowers the average winner; whether that helps depends on the data). The review output tells the user exactly how many shares to sell when a target is reached.
