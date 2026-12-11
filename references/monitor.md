# Daily portfolio monitor (the "agent that watches your holdings")

`python3 scripts/swing.py monitor` (also part of `swing.py run`) analyses every position in `trader/portfolio.json` and writes `trader/monitor.json`. For each holding it says what to do before the next session.

## Two layers - keep them separate when you explain things
1. RULES (tested engine, `exits.py`): stop hit, time exit, profit-target sales under the chosen exit policy, and the new stop level to set. Actions: EXIT, SELL_PARTIAL, HOLD (with the stop to raise), PREPARE_EXIT, REVIEW (results coming).
2. ADVISORY (not backtested): caution flags - closed below the 50-day average, three lower closes, a heavy-volume down day closing weak, gave back half the peak gain, market regime risk-off, risk headlines (news tool), heavy selling in large deals (insider tool), results coming. Two or more flags turn a HOLD into REDUCE_REVIEW: a suggestion to trim about a third. The user decides.

## Exit policies (config exit.policy)
`trail` (default; the baseline the backtest was built around), `breakeven`, `partial_third`, `partial_half`, `scale_out`, `thirds`. See `swing.py exit policies`. Compare them on history with `swing.py backtest compare-exits` before changing the default. SELL_PARTIAL only appears under a policy that has profit targets; it uses `bought_shares` from the ledger so a partial already sold is not suggested again.

## What to do with the output
- Lead with actions that need doing tomorrow (sell, reduce, raise stop), then holdings that are fine.
- For REDUCE_REVIEW or any flagged news/deal item, do the follow-up work the rules cannot: open the headline, read the latest announcement or concall summary (analyst.md), and say whether the concern is real, temporary or noise. Give a clear lean, then leave the decision to the user.
- Never override a rule-based EXIT because the story sounds good; if the user wants to, say they are going against their own rule.
- Say what the monitor cannot see: intraday moves, news that broke after the close, and anything not in the data.

Not financial advice; nothing here places orders.

## Events and corporate actions
Each holding carries its upcoming events (Budget, RBI, expiry, elections, results, ex-dividend, bonus, split). A high-severity one within 3 sessions becomes one caution flag. For a bonus or split the todo adds the exact `swing.py broker split SYMBOL --factor F` command. If a position's entry price no longer matches the adjusted price history (a split or bonus happened and the ledger was not adjusted), the monitor returns CHECK instead of advice: fix the ledger first.
