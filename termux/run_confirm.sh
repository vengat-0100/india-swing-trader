#!/data/data/com.termux/files/usr/bin/bash
# Live check during the session: notifies ONLY when a stop is breached or a setup triggers. Silent otherwise.
APP="$(cd "$(dirname "$0")/.." && pwd)"
export TRADER_DIR="${TRADER_DIR:-$HOME/trader}"
mkdir -p "$TRADER_DIR/logs"
OUT="$(python3 "$APP/scripts/swing.py" confirm 2>&1)"
echo "$(date '+%F %T')  $OUT" >> "$TRADER_DIR/logs/confirm.log"
HIGH="$(printf '%s\n' "$OUT" | grep '^\s*\[HIGH' | head -3)"
if [ -n "$HIGH" ] && command -v termux-notification >/dev/null; then
  termux-notification --id swing-live --title "Swing live check" --content "$HIGH" --priority high
fi
