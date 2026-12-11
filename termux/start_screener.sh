#!/data/data/com.termux/files/usr/bin/bash
# Optional: install and start the screener-mcp server (github.com/LogeshR15/screener-mcp) on this phone, HTTP only on 127.0.0.1.
# The bot uses it for fundamentals + promoter pledge + red flags. If it cannot run here, the bot reads Screener.in pages directly instead.
#   bash termux/start_screener.sh install    # once (pip install; can take several minutes, needs a Python build toolchain)
#   bash termux/start_screener.sh            # start it if it is not running (run_evening.sh calls this)
PORT="${SCREENER_MCP_PORT:-8000}"
DATA="${TRADER_DIR:-$HOME/trader}"
mkdir -p "$DATA/logs"
if [ "$1" = "install" ]; then
  pkg install -y python rust clang libxml2 libxslt binutils make 2>/dev/null || true
  pip install --upgrade screener-mcp && echo "Installed. Optional: put SCREENER_USERNAME / SCREENER_PASSWORD (a free screener.in login) in $HOME/.screener_env for more screens." || echo "Install failed: the bot will read Screener.in pages directly instead."
  exit 0
fi
command -v screener-mcp >/dev/null 2>&1 || { echo "screener-mcp is not installed (bash termux/start_screener.sh install). Bot falls back to direct page reads."; exit 0; }
if curl -s -o /dev/null --max-time 3 "http://127.0.0.1:$PORT/health"; then exit 0; fi
[ -f "$HOME/.screener_env" ] && . "$HOME/.screener_env"
MCP_TRANSPORT=streamable-http MCP_HOST=127.0.0.1 MCP_PORT="$PORT" PORT="$PORT" nohup screener-mcp >> "$DATA/logs/screener_mcp.log" 2>&1 &
sleep 6
echo "screener-mcp started on 127.0.0.1:$PORT"
