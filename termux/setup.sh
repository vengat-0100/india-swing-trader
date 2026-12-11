#!/data/data/com.termux/files/usr/bin/bash
# One-time setup on Android (Termux, installed from F-Droid): packages, folders, schedule.
# Run from the folder that contains the india-swing-trader directory:   bash india-swing-trader/termux/setup.sh
set -e
APP="$(cd "$(dirname "$0")/.." && pwd)"
DATA="${TRADER_DIR:-$HOME/trader}"

pkg update -y
pkg install -y python cronie termux-services termux-api   # termux-api also needs the "Termux:API" app from F-Droid for notifications

mkdir -p "$DATA/logs"
[ -f "$DATA/config.json" ] || cp "$APP/config.example.json" "$DATA/config.json"

# TRADER_DIR is where every file the bot writes lives (reports, cache, ledger). Keep paper and real money in different folders.
grep -q "TRADER_DIR" "$HOME/.bashrc" 2>/dev/null || echo "export TRADER_DIR=\"$DATA\"" >> "$HOME/.bashrc"
export TRADER_DIR="$DATA"

chmod +x "$APP"/termux/*.sh
termux-setup-storage || true     # asks once for access to shared storage so the report can be copied to Downloads

# Daily schedule (Mon-Fri). Times are the phone's clock: set the phone to India time.
CRON_TMP="$(mktemp)"
crontab -l 2>/dev/null | grep -v "india-swing-trader" > "$CRON_TMP" || true
cat >> "$CRON_TMP" <<CRON
# india-swing-trader: evening analysis after the close, two live checks during the session
30 18 * * 1-5 $APP/termux/run_evening.sh
30 10 * * 1-5 $APP/termux/run_confirm.sh
15 14 * * 1-5 $APP/termux/run_confirm.sh
CRON
crontab "$CRON_TMP"
rm -f "$CRON_TMP"
sv-enable crond 2>/dev/null || true
crond 2>/dev/null || true

echo
echo "Done. Next steps:"
echo "  1. Android Settings > Apps > Termux > Battery > Unrestricted (otherwise Android kills the schedule)."
echo "  2. python3 $APP/scripts/swing.py doctor        # which data sources work from this phone"
echo "  3. python3 $APP/scripts/swing.py mcp probe     # NSE MCP data source"
echo "  4. python3 $APP/scripts/swing.py feeds probe   # results dates, deals, holidays"
echo "  5. python3 $APP/scripts/swing.py broker init --capital 1000000 --mode paper"
echo "  6. python3 $APP/scripts/swing.py backtest validate     # once; takes a while"
echo "  7. bash $APP/termux/start_screener.sh install  # optional: screener-mcp for fundamentals, promoter pledge, red flags"
echo "     then python3 $APP/scripts/swing.py screener probe"
echo "  8. bash $APP/termux/run_evening.sh             # first full run now"
