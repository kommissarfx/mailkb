#!/usr/bin/env bash
set -e

echo "Setting up mailkb..."
echo ""
echo "mailkb turns your inbox into an AI-assisted knowledge base. Ask questions in natural language and get cited answers."
echo "Add your LLM provider API key to get started."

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
    echo "✔ Installed launcher into: $launcher_path"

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

get_env_var() {
    local key="$1"
    grep -E "^${key}=" .env | head -n 1 | cut -d '=' -f 2-
}

choose_provider_with_arrows() {
    local options=("Claude (Anthropic)" "Gemini (Google)" "LLMAPI" "Add later (mailkb -> LLM Provider)")
    local selected=0
    local count="${#options[@]}"
    local key=""

    echo "" >&2
    echo "Select model provider (use ↑/↓ and Enter):" >&2

    while true; do
        for i in "${!options[@]}"; do
            if [ "$i" -eq "$selected" ]; then
                printf "  > %s\n" "${options[$i]}" >&2
            else
                printf "    %s\n" "${options[$i]}" >&2
            fi
        done

        IFS= read -r -s -n 1 key
        if [ "$key" = $'\x1b' ]; then
            IFS= read -r -s -n 2 key
            key=$'\x1b'"$key"
        fi

        case "$key" in
            $'\x1b[A')
                selected=$(( (selected - 1 + count) % count ))
                ;;
            $'\x1b[B')
                selected=$(( (selected + 1) % count ))
                ;;
            "")
                break
                ;;
            "1"|"2"|"3"|"4")
                selected=$((key - 1))
                break
                ;;
        esac

        printf "\033[%dA" "$count" >&2
    done

    echo "$selected"
}

is_real_key() {
    local value="$1"
    [ -n "$value" ] || return 1
    case "$value" in
        your-api-key*|your_key*|your-*-key*|changeme*|replace-me*|sk-...|"<your-api-key>"|'"<your-api-key>"')
            return 1
            ;;
    esac
    return 0
}

# 3. Create .env from example if it doesn't exist
if [ ! -f .env ]; then
    echo ""
    echo "Configuring local environment..."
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

existing_provider="$(get_env_var "LLM_PROVIDER")"
existing_anthropic_key="$(get_env_var "ANTHROPIC_API_KEY")"
existing_gemini_key="$(get_env_var "GEMINI_API_KEY")"
existing_llmapi_key="$(get_env_var "LLMAPI_API_KEY")"

has_anthropic_key="false"
has_gemini_key="false"
has_llmapi_key="false"
if is_real_key "$existing_anthropic_key"; then has_anthropic_key="true"; fi
if is_real_key "$existing_gemini_key"; then has_gemini_key="true"; fi
if is_real_key "$existing_llmapi_key"; then has_llmapi_key="true"; fi

provider=""
key_name=""
model_name=""
default_model=""
key_url=""
skip_provider_prompt="false"

if [ "$existing_provider" = "claude" ] && [ "$has_anthropic_key" = "true" ]; then
    provider="claude"
    key_name="ANTHROPIC_API_KEY"
    model_name="ANTHROPIC_MODEL"
    default_model="claude-haiku-4-5"
    key_url="https://console.anthropic.com/settings/keys"
    skip_provider_prompt="true"
elif [ "$existing_provider" = "gemini" ] && [ "$has_gemini_key" = "true" ]; then
    provider="gemini"
    key_name="GEMINI_API_KEY"
    model_name="GEMINI_MODEL"
    default_model="gemini-2.5-flash"
    key_url="https://aistudio.google.com/apikey"
    skip_provider_prompt="true"
elif [ "$existing_provider" = "llmapi" ] && [ "$has_llmapi_key" = "true" ]; then
    provider="llmapi"
    key_name="LLMAPI_API_KEY"
    model_name="LLMAPI_MODEL"
    default_model="gemini-3-flash-preview"
    key_url="https://app.llmapi.ai/api-keys"
    skip_provider_prompt="true"
elif [ -z "$existing_provider" ] && [ "$has_anthropic_key" = "true" ] && [ "$has_gemini_key" != "true" ]; then
    provider="claude"
    key_name="ANTHROPIC_API_KEY"
    model_name="ANTHROPIC_MODEL"
    default_model="claude-haiku-4-5"
    key_url="https://console.anthropic.com/settings/keys"
    skip_provider_prompt="true"
elif [ -z "$existing_provider" ] && [ "$has_gemini_key" = "true" ] && [ "$has_anthropic_key" != "true" ]; then
    provider="gemini"
    key_name="GEMINI_API_KEY"
    model_name="GEMINI_MODEL"
    default_model="gemini-2.5-flash"
    key_url="https://aistudio.google.com/apikey"
    skip_provider_prompt="true"
elif [ -z "$existing_provider" ] && [ "$has_llmapi_key" = "true" ] && [ "$has_anthropic_key" != "true" ] && [ "$has_gemini_key" != "true" ]; then
    provider="llmapi"
    key_name="LLMAPI_API_KEY"
    model_name="LLMAPI_MODEL"
    default_model="gemini-3-flash-preview"
    key_url="https://app.llmapi.ai/api-keys"
    skip_provider_prompt="true"
fi

if [ "$skip_provider_prompt" = "true" ]; then
    echo ""
    echo "Keeping existing provider from .env: $provider"
else
    provider_choice="0"
    if [ -t 0 ]; then
        provider_choice="$(choose_provider_with_arrows)"
    else
        echo ""
        echo "Select model provider:"
        echo "  1) Claude (Anthropic)"
        echo "  2) Gemini (Google)"
        echo "  3) LLMAPI"
        echo "  4) Add later (mailkb -> LLM Provider)"
        read -r -p "Choose provider [1/2/3/4] (default 1): " provider_choice_num
        if [ "$provider_choice_num" = "2" ]; then
            provider_choice="1"
        elif [ "$provider_choice_num" = "3" ]; then
            provider_choice="2"
        elif [ "$provider_choice_num" = "4" ]; then
            provider_choice="3"
        fi
    fi

    if [ "$provider_choice" = "1" ]; then
        provider="gemini"
        key_name="GEMINI_API_KEY"
        model_name="GEMINI_MODEL"
        default_model="gemini-2.5-flash"
        key_url="https://aistudio.google.com/apikey"
    elif [ "$provider_choice" = "2" ]; then
        provider="llmapi"
        key_name="LLMAPI_API_KEY"
        model_name="LLMAPI_MODEL"
        default_model="gemini-3-flash-preview"
        key_url="https://app.llmapi.ai/api-keys"
    elif [ "$provider_choice" = "3" ]; then
        echo ""
        echo "Skipping provider setup for now."
    else
        provider="claude"
        key_name="ANTHROPIC_API_KEY"
        model_name="ANTHROPIC_MODEL"
        default_model="claude-haiku-4-5"
        key_url="https://console.anthropic.com/settings/keys"
    fi
fi

if [ -n "$provider" ] && [ -n "$model_name" ]; then
    upsert_env_var "LLM_PROVIDER" "$provider"
    upsert_env_var "$model_name" "$default_model"
fi

existing_key="$(get_env_var "$key_name")"
has_existing_key="false"
if is_real_key "$existing_key"; then
    has_existing_key="true"
fi

if [ -z "$key_name" ]; then
    :
elif [ "$skip_provider_prompt" = "true" ] && [ "$has_existing_key" = "true" ]; then
    echo "Keeping existing ${key_name}"
else
    echo ""
    provider_label=""
    case "$key_name" in
        ANTHROPIC_API_KEY) provider_label="Anthropic" ;;
        GEMINI_API_KEY) provider_label="Gemini" ;;
        LLMAPI_API_KEY) provider_label="LLMAPI" ;;
        *) provider_label="$key_name" ;;
    esac
    echo "Get your key: $key_url"

    if [ "$has_existing_key" = "true" ]; then
        read -r -s -p "${key_name} already exists. Enter new ${provider_label} API key or press Enter to keep current: " provider_key
        echo ""
    else
        read -r -s -p "Enter ${provider_label} API key: " provider_key
        echo ""
    fi

    if [ -n "$provider_key" ]; then
        upsert_env_var "$key_name" "$provider_key"
        echo "Saved ${key_name} in .env"
    elif [ "$has_existing_key" = "true" ]; then
        echo "Keeping existing ${key_name}"
    else
        echo "No ${key_name} provided. You can add it later in .env or in the LLM Provider section after running mailkb"
    fi
fi

if [ -n "$key_url" ]; then
    echo "Key source: $key_url"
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
install_launcher

echo ""
echo "Setup complete! Run mailkb to get started"
