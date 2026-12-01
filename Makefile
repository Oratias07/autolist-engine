.PHONY: check test lint types imports audit
check: lint types imports test audit client-terms
lint:
	uv run ruff check src tests scripts
	uv run ruff format --check src tests scripts
types:
	uv run mypy src scripts/spike
imports:
	uv run lint-imports
test:
	uv run pytest -m "not live"
audit:
	uv run pip-audit

# The public engine never carries client data. The terms list is private (store repo); the
# same check runs in the store's deploy. Here it runs when AUTOLIST_STORE_DIR is set.
client-terms:
	@terms="$${AUTOLIST_STORE_DIR:-/nonexistent}/.github/client-terms.txt"; \
	if [ -f "$$terms" ]; then \
	  if grep -rIniF -f "$$terms" . --exclude-dir=.git --exclude-dir=.venv --exclude=uv.lock \
	     --exclude-dir=.mypy_cache --exclude-dir=.ruff_cache --exclude-dir=.pytest_cache \
	     --exclude-dir=__pycache__; then echo "client data in the public engine" >&2; exit 1; fi; \
	  echo "client-terms: clean"; \
	else echo "client-terms: no store checkout, skipped (the deploy checks it)"; fi
