# Time Machine (per-trade odds before you risk money)

`python3 scripts/swing.py timemachine run` (part of the weekly run) replays every shortlisted trade thousands of times and writes `trader/timemachine.json`. For each pick it gives: the win chance, the chance of reaching Target 1 / 2 / 3, the chance of being stopped out, the expected and bad-case result in R (your initial risk), and how this chart pattern worked in the past. `swing.py timemachine check SYMBOL --entry X --stop Y` does one stock.

## How it works
1. The stock's own last ~500 days are cut into days (overnight gap, high, low, close). Overnight gaps matter most in India: results days and news gaps are what jump a stop.
2. Blocks of 5 days are reshuffled into 3,000 possible futures of one holding period.
3. Each future is run through the same exit engine as the backtester and the exit planner (stop, trailing stop, time exit, your exit policy), with costs and slippage charged.
4. Two runs: the **cautious** one removes the stock's past drift so a strong recent rally is not assumed to continue (the headline win chance); the other lets the past trend repeat (the optimistic reference).
5. History: how this same pattern on this stock actually ended in its own past (quoted only with 3 or more examples), and the backtest record of the pattern when you have run the backtester (20 or more trades).

## How to read it (say this to the user)
- With no trend assumed, a trade has roughly zero expected result after costs; that is arithmetic, not pessimism. A swing strategy only has an edge if strong stocks tend to keep going. The cautious number is the floor, the trend-repeats number is the ceiling, and the truth sits between them; the backtest is what tells you where.
- Expect win chances in the 30s to 50s with a trailing stop: many small losses and a few large wins is the normal shape. Judge a trade by expected R and the bad case, not by win chance alone.
- It assumes you are filled at the entry price (a buy-above setup may never trigger), does not model circuit locks, and the past is not the future. Odds, not promises.

Difference from the backtester: the backtester tests the whole rule set on many stocks over years; the Time Machine asks what could happen to this one trade from here.
