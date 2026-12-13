.PHONY: test lint typecheck pytest cov test-container image fmt docs web test-web e2e

UV ?= uv

test: lint typecheck pytest test-web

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

# docs/COHERENCE.md est généré depuis src/kura/coherence.py (un test vérifie qu'il est à jour).
docs:
	$(UV) run python -c "from kura import coherence; open('docs/COHERENCE.md', 'w', encoding='utf-8').write(coherence.markdown())"

image:
	docker build -f deploy/Dockerfile --build-arg KURA_COMMIT="$$(git rev-parse --short HEAD)" -t kura:dev .

test-container: image
	KURA_TEST_IMAGE=kura:dev $(UV) run pytest -m container -p no:cacheprovider tests/container

# Front d'administration (E77) : web/ → src/kura/admin/web/ (embarqué dans le paquet, hors git).
PNPM ?= pnpm

web:
	cd web && $(PNPM) install --frozen-lockfile && $(PNPM) build

# Typage + lint du front ; ignoré si pnpm est absent (la CI de l'image le refait à l'étape Node).
test-web:
	@if command -v $(PNPM) >/dev/null 2>&1 && [ -d web/node_modules ]; then \
		cd web && $(PNPM) typecheck && $(PNPM) lint; \
	else echo "test-web : pnpm ou web/node_modules absent, ignoré"; fi

# Parcours Playwright contre un vrai `kura serve` (vault de fixture). Navigateur : `pnpm exec playwright
# install chromium-headless-shell`, ou KURA_E2E_CHROMIUM=<chemin> (+ LD_LIBRARY_PATH si des libs manquent).
e2e: web
	cd web && $(PNPM) exec playwright test
