# Trader Alerts (India)

`python3 swing.py alerts check` looks at open positions (trader/portfolio.json) and shortlist setups (trader/shortlist.json) using the latest daily bars and prints only NEW alerts (each alert key is remembered in `trader/alerts_state.json`, so you are not told the same thing every day). `--all` shows everything again; `--notify-cmd "your command"` pipes the text to a command of the user's choice (their own script for email/Telegram/etc.; none is built in).

## Alert levels
- **SELL**: a stop was hit or the holding limit was reached: exit.
- **WARN**: close to stop, time exit within 2 sessions, results within a week for a holding (or 3 days for a new idea), setup invalidated, no data for a stock, market turned risk-off.
- **INFO**: raise the stop to a new level, a target (T1-T3) was reached, a setup closed above its trigger, a setup already ran too far, the regime improved.

## Important limits (say them when relevant)
- It works on daily closes after the market shuts: it tells the user what to do before the next session. It cannot watch prices intraday, so broker-side GTT/stop orders are still needed for protection.
- "Raise the stop" is advice to change the order in the broker app; nothing is placed automatically.
- Keep portfolio.json current (the broker tool does this), otherwise alerts describe the wrong positions.
- To run daily, schedule `python3 swing.py workflow daily` with cron (Linux/Mac) or Task Scheduler (Windows) after 4 PM IST.
