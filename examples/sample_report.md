# Swing trading report - Fri 13 Nov 2026, 00:00 IST

**2 candidate(s) cleared every check.**

Rules status: RULES NOT VALIDATED: the backtest has not been run. Run `swing.py backtest validate` before risking real money (paper-trade meanwhile).

Note: Forward paper-test: not started (picks are logged automatically by `swing.py weekly`).

Market: risk-on | breadth 58% of liquid stocks above 200 DMA

## Your funds
- No ledger yet: run `swing.py broker init --capital N --mode paper` so the system can track your money.

## Do this now
1. [SELL] ITC: Sell all 120 shares at the next open.
2. [STOP] INFY: Raise your stop to Rs 1810.00 (now 1760.00).
3. [BUY] TCS: buy 48 shares only if it trades above Rs 4103.00 (use a trigger/stop-limit buy); right after the fill place a stop at Rs 3922.00.
4. [BUY] HDFCBANK: buy 116 shares near Rs 1712.00 at the next open (skip if it gaps well above); right after the fill place a stop at Rs 1640.00.

## Coming up (next 30 days)
- 2026-11-24 (in 11 days): F&O monthly expiry (last Tuesday; previous session if a holiday)
- 2026-12-04 (in 21 days): RBI MPC policy decision (meeting 2-4 Dec)
- Dates not announced yet: Assembly elections in Uttar Pradesh / Punjab / Uttarakhand / Goa / Manipur (dates not announced)

## What to buy and when to sell

### TCS (IT) - vcp setup - REDUCE
- Why: Chart shows price swings tightening before a breakout (about to trigger).
- Entry: Rs 4103.00 - buy only on a move above this price (strong close on volume)
- Size: 48 shares | position Rs 1,96,944 | risk Rs 8,688
- Stop loss: Rs 3922.00 (-4.4%)
- Targets: T1 Rs 4284.00 (+4.4%) | T2 Rs 4465.00 (+8.8%) | T3 Rs 4646.00 (+13.2%)
- Odds: Win chance 81% cautious (no further trend assumed), 86% if its past trend repeats (trade replayed 3,000 times) | reach T1 81% / T2 61% / T3 41% | stopped out 19% | expected +0.40R | bad case -1.1R
- When to sell: Exit everything if it closes at/below the stop (Rs 3922.00); a gap below fills at the open. Otherwise trail the stop at 3.0 x ATR below the highest close (raise it after each close, never lower it). Time exit: close of session 30 (about 2026-12-29).
- Note: Sized down from 55 to 48 shares by the max position size limit.

### HDFCBANK (Banks) - base_breakout triggered - REDUCE
- Why: Chart shows breaking out of a base (triggering now).
- Entry: Rs 1712.00 - buy near this price (confirm at the open)
- Size: 116 shares | position Rs 1,98,592 | risk Rs 8,352
- Stop loss: Rs 1640.00 (-4.2%)
- Targets: T1 Rs 1784.00 (+4.2%) | T2 Rs 1856.00 (+8.4%) | T3 Rs 1928.00 (+12.6%)
- Odds: Win chance 78% cautious (no further trend assumed), 80% if its past trend repeats (trade replayed 3,000 times) | reach T1 78% / T2 58% / T3 38% | stopped out 22% | expected +0.40R | bad case -1.1R
- When to sell: Exit everything if it closes at/below the stop (Rs 1640.00); a gap below fills at the open. Otherwise trail the stop at 3.0 x ATR below the highest close (raise it after each close, never lower it). Time exit: close of session 30 (about 2026-12-29).
- Note: Sized down from 138 to 116 shares by the max position size limit.

### Not tradable today
- LT: Win chance 68% is below the 75% minimum.
- TITAN: Win chance 52% is below the 75% minimum.
- SUNPHARMA: Win chance not computed (run `swing.py timemachine run`): buy only at 75% or more.

## Your holdings (exit policy: trail)
- INFY: HOLD. Raise your stop to Rs 1810.00 (now 1760.00).
- ITC: EXIT. Sell all 120 shares at the next open.

## What this run did
- report only

## Your stock list at a glance

1. TCS (IT)
   Why buy: Chart shows price swings tightening before a breakout (about to trigger).
   Buy at: Rs 4103.00 (buy only above this price)
   Stop loss: Rs 3922.00
   Target 1: Rs 4284.00 | Target 2: Rs 4465.00 | Target 3: Rs 4646.00
   Win chance: 81% cautious, 86% if its past trend repeats | Risk : Reward = 1 : 2 (to Target 2)
   Shares: 48 | Rupees at risk: Rs 8,688 | Position: Rs 1,96,944

2. HDFCBANK (Banks)
   Why buy: Chart shows breaking out of a base (triggering now).
   Buy at: Rs 1712.00 (near this price at the next open)
   Stop loss: Rs 1640.00
   Target 1: Rs 1784.00 | Target 2: Rs 1856.00 | Target 3: Rs 1928.00
   Win chance: 78% cautious, 80% if its past trend repeats | Risk : Reward = 1 : 2 (to Target 2)
   Shares: 116 | Rupees at risk: Rs 8,352 | Position: Rs 1,98,592

## Read this
- Research support, not investment advice. You decide and carry the risk.
- Check the Rules status line above: rules count as proven only after `swing.py backtest validate` passes on real data. Targets are reference levels, the tested exit is a trailing stop.
- Data comes from unofficial feeds (Yahoo Finance, NSE, Google News): check anything that looks wrong.
- Stops do not protect against overnight gaps. Check circuit limits and ASM/GSM status on NSE before ordering.
- Win chance comes from replaying the trade thousands of times on the stock's own past moves with its past trend removed: it is odds, not a promise, and assumes you are filled at the entry price.
- Event dates marked expected or pending (Union Budget, elections) are not officially confirmed: check them. F&O expiry is computed from the NSE rule.
- Nothing here places orders.