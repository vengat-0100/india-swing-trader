# Trader Risk (India)

Turns a candidate (entry + stop) into a sized, checked order plan. It never places orders.

## Setup
`python3 swing.py risk init --capital 1000000` creates `trader/portfolio.json`. The user maintains it by hand after each trade:
`{"capital": total equity, "cash": ..., "positions": [{"symbol","shares","entry","stop","sector","entry_date": "YYYY-MM-DD"}]}`. Ask for the real capital and open positions before sizing; sizing against the wrong capital is worse than no sizing.

## Commands
- `swing.py risk size TCS --entry 4100 --stop 3900 --sector IT` sizes one trade.
- `swing.py risk check` sizes every pick in `trader/shortlist.json` in order, with each accepted pick counting against the heat, sector and position limits of the next. Writes `trader/risk_plan.json`.
- `swing.py risk portfolio` shows open risk (money lost if every stop hits), sector exposure and positions.

## Rules (defaults in trader/config.json under "risk")
Risk 1% of capital per trade; position at most 20% of capital; total open risk at most 6%; at most 10 positions and 2 per sector (35% of capital); order at most 2% of the stock's 20-day average volume; stop no wider than 12%. Binding limit and every reason are printed. REDUCE means the size was cut below the 1% budget, NO-GO means do not take it (wide stop, risk-off market, results within 7 days, no room in the portfolio).

## What to tell the user
- Lead with the verdict, shares, entry, stop, Target 1-3, rupee risk, and what limit decided the size.
- Gap warning: a stop does not protect against an overnight gap (results, global events); it fills at the open. State the rupee loss of the configured gap scenario.
- Charges and tax: the cost model (STT, stamp duty, exchange and SEBI charges, GST, DP charge) and short-term capital gains at 20% are assumptions as I understand them; rates change, so tell the user to confirm with their broker's charge calculator and a tax adviser. Net-at-T2 shows what is left after charges and tax if the second target is reached.
- Before ordering the user must check the NSE price band/circuit limit and ASM/GSM status; the tool cannot see them.
- Do not override a NO-GO because the setup looks attractive. If the user insists on a bigger size, say plainly that it exceeds their own rules and by how much.

Not financial advice; the user decides and carries the risk.

## Funds and events
Sizing uses the account value and deployable cash from the funds manager (cash reserve and invested cap respected) and counts a raised stop as reduced risk. High-severity events (Budget, RBI day, counting day, bonus/split ex-date) within 3 sessions add a warning to the pick, not a block; results within 7 days remain a NO-GO.
