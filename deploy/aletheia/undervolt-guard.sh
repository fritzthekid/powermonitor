#!/bin/sh
# powermonitor UPS guard on aletheia (issue 03), started by undervolt-guard.service.
# Install once (USER ACTION): sudo install -m 755 deploy/aletheia/undervolt-guard.sh /usr/local/bin/
# The code itself is copied by CI (make deploy) to $BASE; this script only starts it.
BASE=/home/eduard/powermonitor
export PYTHONPATH="$BASE/src"
export PYTHONDONTWRITEBYTECODE=1
exec /usr/bin/python3 -m powermonitor.guard_service \
    --config "$BASE/deploy/aletheia/guard.toml" \
    --log-dir /var/log/powermonitor --state-dir /var/lib/powermonitor "$@"
