# Trader Patterns (daily charts, India)

Gate 4 of the screen: decides whether a stock that is already strong and high-quality is at a good moment to buy. Every hit has a state, pivot, entry, stop, risk % and 0-100 quality.

## Run
- `python3 swing.py patterns scan` checks every candidate in `trader/scan.json` and writes `trader/patterns.json` (use `--tickers A,B` for specific stocks).
- `python3 swing.py patterns check RELIANCE` prints every pattern found on one stock.

## Patterns and states
- **base_breakout**: 40-day base no deeper than 35%; `setup` = within 3% under the pivot, `triggered` = closed above the pivot on >= 1.5x average volume, `triggered_recent` = broke out 1-2 sessions ago and is still within 5% of the pivot with its stop intact (entry is today's close, quality reduced 5 points per day), `weak_breakout` = above pivot on light volume (do not chase), `extended` = more than 5% above the pivot (too late).
- **vcp**: three successive 10-day ranges contracting, last one <= 8%, volume drying up; same states.
- **pullback**: full uptrend stack (50 > 150 > 200 DMA), price touched the 21 or 50 EMA after a sharp extension; `triggered` when it closes above the prior day's high on a green candle.
- **cup_with_handle**: rounded 12-35% deep cup over 35-100 bars whose left rim is the recent high, right rim within 10% of it, then a short shallow handle in the cup's upper half; pivot is the handle/rim high.
- **double_bottom**: two lows within 4% of each other at least 15 bars apart, the second within the last ~25 sessions, with a middle peak at least 8% above them; pivot is the middle peak.
- **high_tight_flag**: >= 20% pole in about 20 days, then a tight flag (<= 10%) that gave back less than half the pole.

Only `triggered`, `triggered_recent` or `setup` with risk <= 12% count as actionable (`best`). A stock can be strong and still have no actionable pattern: that means wait, not buy.

## How to use the output
State the pattern, the exact trigger (for a `setup`: buy only on a close above the pivot with strong volume), the suggested stop, and what invalidates the idea. Suggested stops are ATR/swing-low based; the exit skill will refine them. Gap risk (results, global moves) can jump past any stop, so remind the user to size positions so a gap loss is tolerable.

## Limits
Pattern rules here are mechanical approximations tuned on textbook shapes. All six detectors are mechanical approximations (the cup and double-bottom ones especially); expect some false positives and misses, and prefer patterns that also show volume dry-up and a strong trigger-day volume. Charts can be ambiguous; if a hit looks questionable, say so rather than defending the code.
