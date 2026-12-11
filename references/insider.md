# Trader Insider (bulk/block deals, India)

India's version of "follow the big money". It covers bulk and block deals, not promoter/insider trades.

## Commands
- `python3 swing.py insider fetch` downloads the latest bulk and block deal files from the exchange into `trader/deals.csv` (deduplicated). The exchange only publishes the latest session, so run it daily to build history.
- `swing.py insider import deals.csv --kind bulk` (or `block`) adds a CSV the user downloaded from NSE or BSE if the automatic fetch fails.
- `swing.py insider check [--tickers TCS,INFY] [--days 30]` summarises deals per stock (default: shortlist picks and open positions): rupees bought vs sold, net, top parties, and flags for heavy selling (sold > 2x bought and over Rs 1 Cr) or net accumulation. Writes `trader/insider.json`.

## What to tell the user
- Report the numbers and name the parties, but treat a flag as a reason to look closer, not as a signal by itself: a fund selling for redemption or a promoter-group transfer looks the same as bad news.
- An empty history means "nothing recorded yet", not "all clear". Say so if `deals.csv` is new or sparse.
- This does NOT include SEBI PIT insider disclosures, promoter share transactions or pledge changes. Tell the user to check the exchange's insider-trading and shareholding-pattern pages for each shortlisted stock before buying (promoter pledge is also scored in the fundamentals tool).
- Heavy selling by a large holder into a shortlisted stock is a legitimate reason to drop or downsize it; say so plainly and let the user decide.
