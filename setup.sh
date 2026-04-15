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

install_launcher() {
    local launcher_dir="$HOME/.local/bin"
    local launcher_path="$launcher_dir/mailkb"
    mkdir -p "$launcher_dir"
    cat > "$launcher_path" <<EOF
#!/usr/bin/env bash
exec "$(pwd)/.venv/bin/mailkb" "\$@"
EOF
    chmod +x "$launcher_path"
    echo "Installed launcher: $launcher_path"

    case ":$PATH:" in
        *":$launcher_dir:"*) ;;
        *)
            echo ""
            echo "Add this line to ~/.zshrc so 'mailkb' works in every new terminal:"
            echo "  export PATH=\"$launcher_dir:\$PATH\""
            ;;
    esac
}

upsert_env_var() {
    local key="$1"
    local value="$2"
    local tmp_file
    tmp_file=".env.tmp"
    awk -v key="$key" -v value="$value" '
        BEGIN { found = 0 }
        $0 ~ ("^" key "=") {
            print key "=" value
            found = 1
            next
        }
        { print }
        END {
            if (!found) {
                print key "=" value
            }
        }
    ' .env > "$tmp_file"
    mv "$tmp_file" .env
}

# 3. Create .env from example if it doesn't exist
if [ ! -f .env ]; then
    cp .env.example .env
    echo ""
    echo "Created $(pwd)/.env"
else
    echo "Using existing $(pwd)/.env"
fi

if [ -f .envnano.env ] || [ -f .env.txt ]; then
    echo ""
    echo "Warning: possible wrong env filename detected (.envnano.env or .env.txt)."
    echo "Only $(pwd)/.env is loaded by mailkb."
fi

echo ""
echo "Select model provider:"
echo "  1) Claude (Anthropic)"
echo "  2) Gemini (Google)"
read -r -p "Choose provider [1/2] (default 1): " provider_choice

if [ "$provider_choice" = "2" ]; then
    provider="gemini"
    key_name="GEMINI_API_KEY"
    model_name="GEMINI_MODEL"
    default_model="gemini-2.5-flash"
    key_url="https://aistudio.google.com/apikey"
else
    provider="claude"
    key_name="ANTHROPIC_API_KEY"
    model_name="ANTHROPIC_MODEL"
    default_model="claude-haiku-4-5"
    key_url="https://console.anthropic.com/settings/keys"
fi

upsert_env_var "LLM_PROVIDER" "$provider"
upsert_env_var "$model_name" "$default_model"

existing_key="$(grep -E "^${key_name}=" .env | head -n 1 | cut -d '=' -f 2-)"

echo ""
if [ -n "$existing_key" ]; then
    read -r -s -p "${key_name} already exists. Enter new key or press Enter to keep current: " provider_key
    echo ""
else
    read -r -s -p "Enter ${key_name}: " provider_key
    echo ""
fi

if [ -n "$provider_key" ]; then
    upsert_env_var "$key_name" "$provider_key"
    echo "Saved ${key_name} in .env"
elif [ -n "$existing_key" ]; then
    echo "Keeping existing ${key_name}"
else
    echo "No ${key_name} provided. You can add it later in .env"
fi

echo "Key source: $key_url"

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
install_launcher

echo ""
echo "Setup complete."
echo ""
echo "You can now open a new terminal and run:"
echo "  mailkb"
echo ""
echo "Other commands:"
echo "  mailkb ask \"What CRM did the team choose?\""
echo "  mailkb search \"ssl certificate\""
