#!/usr/bin/env bash
set -e

echo "Setting up mailkb..."

# 1. Check Python version (3.10+ required)
PYTHON_VERSION=$(python3 -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')
REQUIRED="3.10"
if python3 -c "import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)"; then
    echo "Python $PYTHON_VERSION OK"
else
    echo "Error: Python $PYTHON_VERSION is too old. Python 3.10+ is required."
    echo "Download it from: https://www.python.org/downloads/"
    exit 1
fi

# 2. Create virtual environment
python3 -m venv .venv
source .venv/bin/activate

# 2. Install package and dependencies
pip install --quiet --upgrade pip setuptools wheel
pip install --quiet -e .

# 3. Create .env from example if it doesn't exist
if [ ! -f .env ]; then
    cp .env.example .env
    echo ""
    echo "Created $(pwd)/.env — open it and add your model provider API key."
    echo "Default .env.example is configured for Claude Haiku 4.5:"
    echo "  https://console.anthropic.com/settings/keys"
    echo "Gemini is still supported if you switch LLM_PROVIDER:"
    echo "  https://aistudio.google.com/apikey"
else
    echo "Using existing $(pwd)/.env"
fi

if [ -f .envnano.env ] || [ -f .env.txt ]; then
    echo ""
    echo "Warning: possible wrong env filename detected (.envnano.env or .env.txt)."
    echo "Only $(pwd)/.env is loaded by mailkb."
fi

# 5. Ingest the mailbox (no API key needed for this step)
MBOX="Takeout/Mail/All mail Including Spam and Trash.mbox"
if [ -f "$MBOX" ]; then
    echo ""
    echo "Ingesting mailbox..."
    mailkb ingest "$MBOX"
else
    echo "Warning: mbox file not found at $MBOX — run ingest manually after setup."
fi

echo ""
echo "Setup complete."
echo ""
echo "Each time you open a new terminal, activate the environment first:"
echo "  source .venv/bin/activate"
echo ""
echo "Then ask questions:"
echo "  mailkb ask \"What CRM did the team choose?\""
