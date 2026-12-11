# Trader Fundamentals (India)

Gate 1 of the screen: keeps only businesses with real quality before any chart pattern is considered. Scores 0-100, verdict PASS / WATCH / FAIL / INCOMPLETE, plus hard red flags that fail a stock regardless of score.

## Getting the data
The input is `trader/fundamentals.csv`. Two ways to fill it, which can be mixed:

**Automatic (default).** `python3 swing.py fundamentals fetch` (the weekly run does this for the scan candidates, shortlist and holdings) reads each
company's public Screener.in page (consolidated, else standalone) and writes one row per stock with `source=screener_page` and the date read:
ROCE, ROE, P/E, 3y sales and profit growth, latest-quarter sales and profit YoY, cash from operations and net profit, debt/equity, interest cover,
ROA, promoter holding and its 1-year change, and Gross NPA for lenders (from the standalone page). Sector P/E is the official P/E of the matching
NSE sectoral index (NSE MCP `get_index_valuation`, e.g. NIFTY IT for Information Technology); sectors with no NSE index use the median P/E of their
peers in the CSV. Not available this way: promoter pledge, Piotroski score, capital adequacy; those rules show as not checked, lowering coverage.
Fetched rows are re-read after 7 days; a failed page keeps the previous row. Check Screener.in's terms of use before scheduling it.

**Screener.in export (optional, adds pledge/Piotroski).** Rows from an export win over fetched rows until they are older than `max_age_days`
(the first fetch stamps them `source=manual` with the file's date). How to build the export:
1. On Screener.in, build a screen/watchlist containing the scanner candidates (or the whole Nifty 500) with these columns: NSE Code, Name, Industry, ROCE, Return on equity, Return on assets, Debt to equity, Interest Coverage Ratio, Sales growth 3Years, Profit growth 3Years, YOY Quarterly sales growth, YOY Quarterly profit growth, Cash from operations last year, Profit after tax last year, Piotroski score, Promoter holding, Change in promoter holding, Pledged percentage, Price to Earning, Industry PE. Export it and save as CSV at `trader/fundamentals.csv`. (Screener column names change; the script prints any column it could not map, so check that output on the first run.)
2. Banks/NBFCs additionally need Gross NPA and Capital Adequacy, which Screener may not export; add them by hand from the latest results. Missing fields lower `coverage`; below 60% the verdict is INCOMPLETE rather than a guess.
3. Alternative: `python3 swing.py fundamentals template` writes a blank CSV to fill from company filings.

## Run
`python3 swing.py fundamentals score --csv trader/fundamentals.csv [--tickers TCS,INFY]` writes `trader/fundamentals.json`.
`python3 swing.py fundamentals show TCS` prints each rule with pass/fail.

## Rules (defaults, editable in trader/config.json)
General companies: ROCE >= 15%, debt/equity <= 1, interest cover >= 3x, 3y sales growth >= 12%, 3y profit growth >= 15%, latest quarter sales and profit both up YoY, CFO/PAT >= 0.7, Piotroski >= 6, pledge <= 15%, promoter holding not falling, P/E within 1.5x of sector.
Financials: ROA, ROE, Gross NPA, capital adequacy, growth, pledge and promoter checks (no debt ratios).
Hard fails: pledge > 25%, promoter holding down > 5 points, CFO/PAT < 0.4, interest cover < 1.5x, latest quarter profit down > 20% YoY.

## Sector-relative scoring
A stock that misses an absolute bar on ROCE/ROE or growth still passes that rule if it is at least 1.25x its sector median and at least 60% of the bar. Medians are computed from the CSV itself and only for sectors with 5+ stocks in it, so export the whole Nifty 500 (not just 20 candidates) to benefit from this. Capital-heavy sectors (power, infrastructure, metals) are judged fairer this way, but it is still a heuristic.

## Beyond the numbers
For each stock that passes and reaches the shortlist, spend a few minutes on what ratios miss: read the latest quarterly result and concall summary, check for auditor changes or qualifications, related-party dealings, large one-offs inflating profit, order-book or customer concentration, and sector headwinds. Report anything concerning even if the score is high. Do not invent figures; say when something could not be verified.

## Rules
Ratios are backward-looking and a high score does not predict returns. Valuation is a sanity check only here. Never present this as advice.
