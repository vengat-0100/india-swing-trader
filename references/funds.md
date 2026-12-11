# Funds manager

`python3 scripts/swing.py funds` shows how much money you have, how much is invested, and what you have made or lost; `funds sync` (part of every run when a ledger exists) refreshes prices and writes the current account value and the deployable cash to `trader/portfolio.json`, so position sizing always uses today's money. `funds deposit 100000` / `funds withdraw 50000` record money added or taken out. History goes to `trader/equity_history.csv`.

## What it reports
Money put in (start + deposits - withdrawals); account value (cash + holdings at the latest close); invested % and cash %; profit or loss in rupees and percent on money put in (simple, not time-weighted); open-position gain vs closed-trade profit after charges; an ESTIMATE of short-term tax to set aside (20% of net realised gains; losses offset gains); open risk (rupees lost if every stop hits) against the 6% limit; and how much can be deployed now.

## Budget rules (config funds)
Keep 10% of the account as a cash reserve; invest at most 90%; size on account value at market (`sizing_equity: "market"`, or "cost"). Deployable = the smaller of (cash - reserve) and (invested cap - current holdings). The risk plan sizes new buys against deployable cash and the 6% risk limit, in shortlist order, so a buy list that needs more than you can deploy is cut off where the money runs out.

## How to talk about it
Lead with the account value and profit/loss, then what can be deployed. Say when a price could not be loaded (valued at entry). Tax is an estimate for planning; confirm with an adviser. Paper and live money live in separate TRADER_DIR folders.
