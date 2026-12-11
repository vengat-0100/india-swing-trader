#!/data/data/com.termux/files/usr/bin/bash
# Evening run: full analysis, report copied to Downloads, one phone notification with the verdict. Scheduled by setup.sh.
APP="$(cd "$(dirname "$0")/.." && pwd)"
export TRADER_DIR="${TRADER_DIR:-$HOME/trader}"
mkdir -p "$TRADER_DIR/logs"
LOG="$TRADER_DIR/logs/run-$(date +%Y%m%d).log"

command -v termux-wake-lock >/dev/null && termux-wake-lock       # keep the CPU awake while it runs
bash "$APP/termux/start_screener.sh" >>"$LOG" 2>&1      # local screener-mcp server, if installed (else the bot reads Screener.in pages directly)
python3 "$APP/scripts/swing.py" run >>"$LOG" 2>&1
RC=$?
command -v termux-wake-unlock >/dev/null && termux-wake-unlock

# the headline of the report: first bold line of report.md
VERDICT="$(grep -m1 '^\*\*' "$TRADER_DIR/report.md" 2>/dev/null | tr -d '*')"
[ -z "$VERDICT" ] && VERDICT="Run finished with code $RC: open the log in $TRADER_DIR/logs"

if [ -d "$HOME/storage/downloads" ] && [ -f "$TRADER_DIR/report.html" ]; then
  cp "$TRADER_DIR/report.html" "$HOME/storage/downloads/swing-report.html"
fi
if command -v termux-notification >/dev/null; then
  termux-notification --id swing-evening --title "Swing report $(date +%d-%b)" --content "$VERDICT" \
    --action "termux-open $TRADER_DIR/report.html"
fi
# keep 30 days of logs
find "$TRADER_DIR/logs" -name 'run-*.log' -mtime +30 -delete 2>/dev/null
exit $RC
