# powermonitor: see docs/DEVELOPMENT.md
PYTHON ?= python3
VENV   := .venv
PY     := $(VENV)/bin/python
DEPLOY := $(PY) deploy/deploytool.py
DRY    := $(if $(filter 1 yes true,$(DRY_RUN)),--dry-run,)

.PHONY: venv test lint format deploy rollback clean

venv: $(VENV)/.stamp
$(VENV)/.stamp: pyproject.toml
	$(PYTHON) -m venv $(VENV)
	$(PY) -m pip install -q -e '.[dev]'
	touch $@

test: venv
	$(PY) -m pytest -q

lint: venv
	$(PY) -m ruff check .
	$(PY) -m ruff format --check .
	$(PY) deploy/verify_units.py

format: venv
	$(PY) -m ruff format .
	$(PY) -m ruff check --fix .

deploy: venv
	@test -n "$(HOST)" || { echo "usage: make deploy HOST=aletheia|tiwaz [DRY_RUN=1]"; exit 2; }
	$(DEPLOY) deploy --host $(HOST) $(DRY)

rollback: venv
	@test -n "$(HOST)" || { echo "usage: make rollback HOST=aletheia|tiwaz [DRY_RUN=1]"; exit 2; }
	$(DEPLOY) rollback --host $(HOST) $(DRY)

clean:
	rm -rf $(VENV) build .pytest_cache .ruff_cache src/*.egg-info
