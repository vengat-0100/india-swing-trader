# Event-day warnings

`python3 scripts/swing.py events list` shows the market-wide calendar; every pick and every holding also carries its own event list in the report, the monitor and the alerts.

## What is tracked
- **Union Budget**: expected on 1 Feb 2027 (status "expected": not officially confirmed yet; check it).
- **RBI policy decisions**: 4 Dec 2026 and 5 Feb 2027 (RBI's published FY27 schedule). Rated high for banks, NBFCs, housing finance, real estate and autos, medium for others.
- **F&O monthly expiry**: computed from the NSE rule (last Tuesday of the month; the previous session if that is a holiday, e.g. 25 Jan 2027 because 26 Jan is Republic Day).
- **Elections**: five state assembly elections (UP, Punjab, Uttarakhand, Goa, Manipur) are due early 2027 but dates are not announced. They show as "dates not announced yet". When the Election Commission announces them: `swing.py events add-market 2027-03-10 election_count "UP counting day"` (and `election_poll` for polling days).
- **Per stock**: results dates (from the news calendar), and ex-dividend, bonus, split, rights, buyback and demerger dates from NSE's corporate-actions CSV: `swing.py events import-actions FILE` (columns SYMBOL, PURPOSE, EX-DATE are recognised). Without that import, stock-level corporate actions are not known, so say so.

## How warnings are used
- Each event has a severity (high / medium / low), a date, trading sessions away, and a plain-English consequence. High-severity events within 3 trading sessions are loud: the risk plan adds a warning to the pick, the monitor adds a caution flag to the holding, and alerts raise one warning per event.
- **Bonus and split ex-dates** change prices mechanically. After the ex-date the user must run `swing.py broker split SYMBOL --factor F` (a 1:1 bonus is 2.0; a split from Rs 10 to Rs 2 is 5.0; the import computes the factor when the text allows). Until then the monitor refuses to judge that position (action CHECK) because the entry no longer matches the adjusted price history: it never gives false exit advice.
- **Ex-dividend**: the price drops by about the dividend; stops and targets are not adjusted.
- Never invent an event date. Expected and pending dates are labelled; tell the user to confirm them.
