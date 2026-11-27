.PHONY: format format-check lint typecheck audit test test-fast ci

format:
	uv run ruff format .

format-check:
	uv run ruff format --check .

lint:
	uv run ruff check .

typecheck:
	uv run mypy

# test-fast: unit layer only (pre-commit, seconds). Integration tests need
# Docker (or PACTUS_TEST_URL) and run with `test` in ci / pre-push.
test:
	uv run pytest -q

test-fast:
	uv run pytest -q tests/unit

# audit: dependency vulnerability check. Needs network egress; a transient
# outage can turn this red for non-code reasons. Run before the test layer.
audit:
	uv audit --preview-features audit-command

ci: format-check lint typecheck audit test
