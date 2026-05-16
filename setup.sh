#!/usr/bin/env bash
set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

echo "==> Creating Python virtual environment..."
python3 -m venv .venv

echo "==> Installing dependencies into .venv..."
.venv/bin/pip install -q -r requirements.txt
echo "    Done."

echo ""
echo "==> Checking data directory..."
mkdir -p data/faculty_cache

for f in data/sent_log.json data/uni_queue.json; do
    if [ ! -f "$f" ]; then
        echo "[]" > "$f"
        echo "    Created $f"
    fi
done

if [ ! -f data/dept_url_seeds.json ]; then
    echo "{}" > data/dept_url_seeds.json
    echo "    Created data/dept_url_seeds.json"
fi

echo ""
echo "==> Verifying imports..."
.venv/bin/python -c "
import sys
sys.path.insert(0, '.')
from tools.read_profile import read_profile
from tools.list_universities import list_universities
from tools.scrape_faculty import scrape_faculty
from tools.find_email import find_email
from tools.send_email import generate_approval_id, send_email
print('All imports OK.')
"

echo ""
ABSOLUTE_MCP="$SCRIPT_DIR/mcp_server.py"
VENV_PYTHON="$SCRIPT_DIR/.venv/bin/python"

echo "==> Setup complete."
echo ""
echo "──────────────────────────────────────────────────────────"
echo " Step 1: Add this to your Claude Desktop config:"
echo " macOS path: ~/Library/Application Support/Claude/claude_desktop_config.json"
echo "──────────────────────────────────────────────────────────"
cat <<JSON
{
  "mcpServers": {
    "outreach_agent": {
      "command": "$VENV_PYTHON",
      "args": ["$ABSOLUTE_MCP"]
    }
  }
}
JSON
echo ""
echo "──────────────────────────────────────────────────────────"
echo " Step 2: Set up Gmail OAuth2 credentials"
echo " - Go to https://console.cloud.google.com/"
echo " - Create a project → Enable Gmail API"
echo " - Create OAuth2 credentials (Desktop app type)"
echo " - Download JSON → save as: $SCRIPT_DIR/data/gmail_credentials.json"
echo "──────────────────────────────────────────────────────────"
echo ""
echo " Step 3: Restart Claude Desktop."
echo ""
echo " Step 4: In a new Claude Desktop conversation, say:"
echo '   "Start the outreach agent. Here is my resume." (attach your resume PDF)'
echo ""
