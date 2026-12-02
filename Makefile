.PHONY: install test serve

install:
	bash scripts/cloud-agent-install.sh

test:
	.venv/bin/pytest

serve:
	bash scripts/run-api.sh
