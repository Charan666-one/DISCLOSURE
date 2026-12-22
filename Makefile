.PHONY: run install test test-backend test-frontend lint backup backups prune-backups

PYTHON ?= $(if $(wildcard .venv/bin/python),.venv/bin/python,python3)

run:            ## Start the app locally (creates .venv and .env on first run)
	./run.sh

install:        ## Install runtime + development dependencies
	$(PYTHON) -m pip install -r requirements-dev.txt

test: lint test-backend test-frontend  ## Run every check

test-backend:
	$(PYTHON) -m pytest -q

test-frontend:
	for file in frontend/v2/*.js frontend/v2/*.mjs; do node --check "$$file" || exit 1; done
	node --test tests/test_v2_frontend.mjs

lint:
	$(PYTHON) -m pyflakes backend tests

backup:         ## Create a verified backup now
	$(PYTHON) -m backend.backup create

backups:        ## List local backups
	$(PYTHON) -m backend.backup list

prune-backups:  ## Delete backups beyond the retention count
	$(PYTHON) -m backend.backup prune
