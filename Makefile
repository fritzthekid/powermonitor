# CI / deployment for powermonitor (pattern from fb-slideshow).
#
#   make test            unit tests on this machine (itaka), Python as on aletheia
#   make lint            ruff + systemd-analyze verify of deploy/**/*.service
#   make deploy          copy src/ bin/ deploy/aletheia/ to aletheia:~/powermonitor (rsync, no sudo)
#   make check-aletheia  on aletheia: import + validate the guard config with its Python, and compare
#                        the installed /usr/local/bin/undervolt-guard.sh and unit with the repo copies
#   make restart         restart undervolt-guard.service and wifi-watchdog.service (sudoers rules, docs/DEVELOPMENT.md)
#   make status          service status, alive file and the last lines of today's log
#   make status-now      ask the guard for a STATUS line now (SIGUSR1; needs the sudoers rule)
#   make ci              test + deploy + check-aletheia + restart (what CI runs on main)
#   make hooks           use the repo's git hooks (.githooks/pre-commit: lint + tests on staged files)
#
# Never reboots or powers off anything, never touches network or firewall config.

ALETHEIA   ?= aletheia
DEPLOY_DIR := powermonitor
PYTHON_VERSION ?= 3.13.5

UV   ?= $(shell command -v uv 2>/dev/null || echo $(HOME)/.local/bin/uv)
VENV := .venv-ci
PY   := $(VENV)/bin/python
SSH  := ssh -o BatchMode=yes -o ConnectTimeout=20 -o ConnectionAttempts=3
RSYNC := rsync -rlt --delete --exclude __pycache__ -e "$(SSH)"
REMOTE_PY := cd $(DEPLOY_DIR) && PYTHONPATH=src PYTHONDONTWRITEBYTECODE=1 python3

.PHONY: test lint deploy check-aletheia restart status status-now ci clean hooks

$(VENV)/.stamp: requirements-ci.txt
	$(UV) venv -q --clear --python $(PYTHON_VERSION) $(VENV)
	$(UV) pip install -q --python $(PY) -r requirements-ci.txt
	touch $@

test: $(VENV)/.stamp
	$(PY) -m pytest -q -p no:cacheprovider

lint: $(VENV)/.stamp
	$(PY) -m ruff check src tests deploy
	$(PY) -m ruff format --check src tests deploy
	$(PY) deploy/verify_units.py

deploy:
	$(SSH) $(ALETHEIA) 'mkdir -p $(DEPLOY_DIR)/deploy'
	$(RSYNC) src bin $(ALETHEIA):$(DEPLOY_DIR)/
	$(RSYNC) deploy/aletheia $(ALETHEIA):$(DEPLOY_DIR)/deploy/
	@echo "deployed to $(ALETHEIA):$(DEPLOY_DIR)"

check-aletheia:
	$(SSH) $(ALETHEIA) '$(REMOTE_PY) -c "import powermonitor.guard_service, powermonitor.wifi_watchdog, powermonitor.probe, powermonitor.analyze; print(\"imports ok\")"'
	$(SSH) $(ALETHEIA) '$(REMOTE_PY) -m powermonitor.guard_service --config deploy/aletheia/guard.toml --check-config'
	@$(SSH) $(ALETHEIA) 'cd $(DEPLOY_DIR)/deploy/aletheia && \
	  for p in undervolt-guard.sh:/usr/local/bin/undervolt-guard.sh undervolt-guard.service:/etc/systemd/system/undervolt-guard.service \
	           wifi-watchdog.sh:/usr/local/bin/wifi-watchdog.sh wifi-watchdog.service:/etc/systemd/system/wifi-watchdog.service; do \
	    if cmp -s "$${p%%:*}" "$${p#*:}"; then echo "installed = repo copy: $${p#*:}"; \
	    else echo "::warning::$${p#*:} differs from the repo copy (USER ACTION: install it, see docs/DEVELOPMENT.md)"; fi; \
	  done'

restart:
	@$(SSH) $(ALETHEIA) 'sudo -n systemctl restart undervolt-guard.service' && echo "undervolt-guard restarted" || \
	  echo "::warning::could not restart undervolt-guard.service (no sudoers rule yet?); restart it by hand"
	@$(SSH) $(ALETHEIA) 'sudo -n systemctl restart wifi-watchdog.service' && echo "wifi-watchdog restarted" || \
	  echo "::warning::could not restart wifi-watchdog.service (not installed or no sudoers rule yet, see docs/DEVELOPMENT.md)"

status:
	@$(SSH) $(ALETHEIA) 'systemctl status --no-pager undervolt-guard.service | head -5; \
	  cat /var/lib/powermonitor/alive 2>/dev/null; tail -5 /var/log/powermonitor/$$(date +%F).log 2>/dev/null || true'

status-now:
	@$(SSH) $(ALETHEIA) 'sudo -n systemctl kill -s USR1 undervolt-guard.service && sleep 3 && \
	  tail -1 /var/log/powermonitor/$$(date +%F).log'

ci: test deploy check-aletheia restart

hooks:
	git config core.hooksPath .githooks
	@echo "pre-commit hook active (.githooks/pre-commit); bypass once with git commit --no-verify"

clean:
	rm -rf .venv-ci
