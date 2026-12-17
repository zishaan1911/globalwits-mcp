#!/usr/bin/env bash
# GlobalWits MCP installer for Antigravity (Linux and macOS).
#
# One-liner (clones into ~/globalwits-mcp):
#   curl -fsSL https://raw.githubusercontent.com/zishaan1911/globalwits-mcp/main/install.sh | bash
#
# Or, from a cloned copy of the repo:
#   bash install.sh
#
# It is safe to run again: it updates the code, dependencies and Antigravity config in place.
# Set GLOBALWITS_INSTALL_DIR to clone somewhere else.

set -euo pipefail

REPO_URL="https://github.com/zishaan1911/globalwits-mcp.git"
SERVER_NAME="globalwits"

step() { printf '\033[36m==> %s\033[0m\n' "$*"; }
die() { printf '\033[31mError: %s\033[0m\n' "$*" >&2; exit 1; }

# --- 1. Locate (or fetch) the project -------------------------------------------------------
SCRIPT_DIR=""
if [ -n "${BASH_SOURCE[0]:-}" ] && [ -f "${BASH_SOURCE[0]}" ]; then
    SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
fi
if [ -n "$SCRIPT_DIR" ] && [ -f "$SCRIPT_DIR/pyproject.toml" ]; then
    ROOT="$SCRIPT_DIR"
else
    ROOT="${GLOBALWITS_INSTALL_DIR:-$HOME/globalwits-mcp}"
    command -v git >/dev/null 2>&1 || die "Git is required (e.g. 'sudo apt install git'), then run this again."
    if [ -d "$ROOT/.git" ]; then
        step "Updating $ROOT"
        git -C "$ROOT" pull --ff-only
    else
        step "Cloning into $ROOT"
        git clone "$REPO_URL" "$ROOT"
    fi
fi
cd "$ROOT"

# --- 2. Find Python 3.11+ -------------------------------------------------------------------
step "Looking for Python 3.11 or newer"
PYTHON=""
for candidate in python3.14 python3.13 python3.12 python3.11 python3 python; do
    if command -v "$candidate" >/dev/null 2>&1 &&
        "$candidate" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; then
        PYTHON="$candidate"
        break
    fi
done
[ -n "$PYTHON" ] || die "Python 3.11+ not found. Install it (e.g. 'sudo apt install python3 python3-venv') and run this again."

# --- 3. Virtual environment & dependencies --------------------------------------------------
VENV_PY="$ROOT/.venv/bin/python"
if [ ! -x "$VENV_PY" ]; then
    step "Creating virtual environment (.venv)"
    "$PYTHON" -m venv .venv ||
        die "Could not create a virtual environment. On Debian/Ubuntu run 'sudo apt install python3-venv' and try again."
fi
step "Installing Python dependencies"
"$VENV_PY" -m pip install --upgrade pip --quiet
"$VENV_PY" -m pip install -e . --quiet

step "Installing Playwright Chromium"
if [ "$(uname -s)" = "Linux" ]; then
    # --with-deps installs the system libraries Chromium needs; it uses sudo.
    if ! "$VENV_PY" -m playwright install --with-deps chromium; then
        echo "Could not install Chromium's system libraries (sudo needed). Installing the browser only;"
        echo "if it fails to start later, run: sudo $VENV_PY -m playwright install-deps chromium"
        "$VENV_PY" -m playwright install chromium
    fi
else
    "$VENV_PY" -m playwright install chromium
fi

if [ ! -f .env ] && [ -f .env.example ]; then
    cp .env.example .env
fi

# --- 4. Register the MCP server with Antigravity --------------------------------------------
CONFIG_DIR="$HOME/.gemini/config"
MCP_CONFIG="$CONFIG_DIR/mcp_config.json"
mkdir -p "$CONFIG_DIR"
step "Registering '$SERVER_NAME' in $MCP_CONFIG"
[ -s "$MCP_CONFIG" ] && cp "$MCP_CONFIG" "$MCP_CONFIG.bak"
"$VENV_PY" - "$MCP_CONFIG" "$SERVER_NAME" "$VENV_PY" <<'PY'
import json, pathlib, sys

path, name, python = pathlib.Path(sys.argv[1]), sys.argv[2], sys.argv[3]
text = path.read_text(encoding="utf-8") if path.exists() else ""
config = json.loads(text) if text.strip() else {}
config.setdefault("mcpServers", {})[name] = {
    "command": python,
    "args": ["-m", "globalwits_mcp.server"],
    "env": {
        "GLOBALWITS_BASE_URL": "https://g4.globalwits.cn",
        "GLOBALWITS_HEADLESS": "false",
    },
}
path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
PY

# --- 5. Install the Antigravity skill globally ----------------------------------------------
SKILL_DST="$CONFIG_DIR/skills/globalwits-reporting"
step "Installing skill to $SKILL_DST"
mkdir -p "$SKILL_DST"
cp -R "$ROOT/.agents/skills/globalwits-reporting/." "$SKILL_DST/"

printf '\n\033[32mDone!\033[0m\n'
echo "  Project:    $ROOT"
echo "  Next steps:"
echo "    1. Restart Antigravity (or reload MCP servers) so it picks up the \"globalwits\" server."
echo "    2. Ask the agent: \"open the GlobalWits Report Studio\", then use Sign-in settings"
echo "       to save your GlobalWits login."
