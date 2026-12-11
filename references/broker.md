# Trader Broker (ledger and tickets, India) - NO live orders

This skill deliberately has no connection to any broker and cannot place, modify or cancel orders. It is a ledger plus order tickets. If the user asks for automated order placement, explain that it is not built, that untested automation that moves real money is a bad idea, and that they should first paper trade the rules; any future automation should use the broker's official API with a manual confirmation step for every order.

## Commands
- `python3 swing.py broker init --capital 1000000 --mode paper` creates the ledger (`--mode live` for real trades you record by hand). Use separate TRADER_DIR folders for paper and live so they never mix.
- `swing.py broker buy TCS --qty 40 --price 4105 --stop 3922 --sector IT [--date 2026-11-02]`, `swing.py broker sell TCS --qty 20 --price 4465`, `swing.py broker stop TCS 4100` (record a raised stop). Averages cost, charges the cost model, refuses overspending, overselling and unknown positions, and rewrites `trader/portfolio.json` after every entry.
- `swing.py broker positions` and `swing.py broker pnl` (closed trades: win rate, average R, net P&L after charges, estimated short-term tax; the tax is an estimate, not advice).
- `swing.py broker ticket [TCS]` prints an order ticket from `trader/risk_plan.json` (run the risk tool `check` first): quantity, trigger/limit guidance, stop-loss and GTT reminder, targets, risk in rupees, and a pre-order checklist.

## How to use it with the user
Paper trade the shortlist for at least a couple of months before real money: record every trade at the price the rules say, including stops and time exits, then compare `pnl` with the backtest. Record real fills, not intended prices, in live mode. The initial stop is stored once (it defines 1R); raised stops are recorded with `stop`.

## Partial sales and the monitor
Each open position in `portfolio.json` carries `bought_shares` (total bought in the current holding) so the monitor can tell how much of a position has already been sold. Record partial sales with `swing.py broker sell SYMBOL --qty N --price P` so a SELL_PARTIAL suggestion is not repeated.

## Money in and out, splits and bonuses
`swing.py broker deposit AMOUNT` and `withdraw AMOUNT` record cash movements (the funds manager uses them for money put in). `swing.py broker split SYMBOL --factor F` applies a bonus or split: shares x F, entry and stops / F, `bought_shares` x F; total value is unchanged. Use it after the ex-date.
