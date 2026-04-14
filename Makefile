.PHONY: setup ask chat search

VENV = .venv
BIN  = $(VENV)/bin
MBOX = Takeout/Mail/All mail Including Spam and Trash.mbox

setup:
	bash setup.sh

ask:
	@$(BIN)/mailkb ask "$(q)"

chat:
	@$(BIN)/mailkb chat

search:
	@$(BIN)/mailkb search "$(q)"
