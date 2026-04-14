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
    echo "Created .env — open it and add your GEMINI_API_KEY:"
    echo "  https://aistudio.google.com/apikey"
else
    echo ".env already exists, skipping."
fi

echo ""
echo "Setup complete. Activate the environment with:"
echo "  source .venv/bin/activate"
echo ""
echo "Then ingest the mailbox and start asking questions:"
echo "  mailkb ingest \"Takeout/Mail/All mail Including Spam and Trash.mbox\""
echo "  mailkb ask \"What CRM did the team choose?\""
