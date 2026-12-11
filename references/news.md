# Trader News and Event Calendar (India)

Two jobs: (1) screen headlines for risk before a trade, (2) keep `trader/events.csv` (symbol, date, event) accurate, because the scanner, risk, exit and alerts tools use it to avoid buying or holding blindly into results.

## Headlines
- `python3 swing.py news headlines TCS --name "Tata Consultancy Services"` shows the last 7 days of headlines (Google News RSS, titles only) with a keyword screen: risk words (SEBI, probe, resign, downgrade, auditor, pledge, default, penalty...) and positive words (buyback, bonus, dividend, order win...).
- `python3 swing.py news scan` does this for every shortlist pick and open position and writes `trader/news.json`.
- Keyword hits are a screen, not a verdict. For any flagged headline, open the story and say what it actually reports, who the source is, and whether it changes the trade. Absence of flagged headlines is not evidence that nothing is wrong. Do not quote articles at length; summarise in your own words and give the source name.

## Results calendar
- `swing.py news calendar add TCS 2026-11-05 --event results` adds one event.
- `swing.py news calendar import board_meetings.csv` imports a CSV the user downloads from the NSE or BSE board-meetings page (columns like SYMBOL, PURPOSE, BOARD MEETING DATE are recognised; rows about results/financials become "results").
- `swing.py news calendar list --days 30` shows what is coming; `swing.py news calendar prune` removes past events.
Automatic calendar download is not built (exchange endpoints are unofficial), so ask the user to import or add dates for the shortlist and open positions at least weekly. If you can search the web, look up announced board-meeting dates for each pick and offer to add them, saying where each date came from.

## Using it
A result inside 7 days means: no fresh entry; for an open position, tell the user the stop cannot protect against a gap and ask whether to reduce or exit first. Never decide for them.
