# India-specific rules built in

- **Tick size and rounding**: prices round to the NSE 0.05 tick (entry up, stop and targets down).
- **Indian number format**: Rs 10,00,000 style grouping everywhere (lakh/crore).
- **Trading holidays**: `swing.py india holidays import FILE` loads the NSE holiday list so time-exit dates skip exchange holidays; without it only weekends are skipped.
- **Results seasons**: most listed companies report within 45 days of quarter end (60 for March). During Jan 10-Feb 14, Apr 10-May 30, Jul 10-Aug 14 and Oct 10-Nov 14 a pick without a known results date is flagged RESULTS DATE UNKNOWN. Add dates with `swing.py news calendar ...`.
- **Circuit-prone stocks**: stocks with 2+ circuit-like days (a 5/10/20% move closing at the day's extreme, or a no-range day) in the last 60 sessions are excluded, because a stop may not be executable. This is an inference from prices; the real price band must still be checked on NSE.
- **Surveillance lists**: `swing.py india surveillance import FILE --list ASM|GSM` loads the NSE lists; those stocks are excluded.
- **Delivery %**: `swing.py india delivery fetch` (daily) builds a history from NSE's bhavcopy; shown next to each pick as extra context (not part of the score, because it is untested).
- **Charges and tax**: STT both sides, stamp duty on buy, exchange/SEBI charges, GST, DP charge on sell; short-term capital gains at 20% under 12 months. All are assumptions in config; confirm with the broker's charge calculator and a tax adviser.
- **Market hours**: runs started during the NSE session (9:15-15:45 IST) drop today's incomplete candle and warn.
- **No shorting**: everything is long-only delivery trading.

What cannot be checked from price data and must be checked on NSE before ordering: price band, ASM/GSM status if the lists are not loaded, F&O ban (irrelevant for cash delivery but a sign of crowding), upcoming corporate actions (ex-dates, splits, bonus).

## Event calendar and funds
Budget, RBI policy, F&O expiry (last Tuesday), elections and each stock's ex-dividend/bonus/split dates are in events.md. Fixed national holidays (26 Jan, 15 Aug, 2 Oct, 25 Dec) are built in; import the NSE holiday list for the rest. Money tracking is in funds.md.
