.PHONY: test lint typecheck pytest cov test-container image fmt

UV ?= uv

test: lint typecheck pytest

lint:
	$(UV) run ruff check src tests
	$(UV) run ruff format --check src tests

fmt:
	$(UV) run ruff format src tests
	$(UV) run ruff check --fix src tests

typecheck:
	$(UV) run mypy --strict src/kura/policy.py src/kura/paths.py src/kura/auth.py

pytest:
	$(UV) run pytest -m "not container" --cov=kura --cov-report=term-missing:skip-covered \
		--cov-report=json:.coverage.json
	$(UV) run python tests/check_coverage.py .coverage.json

image:
	docker build -f deploy/Dockerfile -t kura:dev .

test-container: image
	KURA_TEST_IMAGE=kura:dev $(UV) run pytest -m container -p no:cacheprovider tests/container
