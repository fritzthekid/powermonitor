#!/bin/sh
# powermonitor Wi-Fi watchdog on aletheia (issue #6 AC1), started by wifi-watchdog.service.
# Install once (USER ACTION): sudo install -m 755 deploy/aletheia/wifi-watchdog.sh /usr/local/bin/
# The code itself is copied by CI (make deploy) to $BASE; this script only starts it.
BASE=/home/eduard/powermonitor
export PYTHONPATH="$BASE/src"
export PYTHONDONTWRITEBYTECODE=1
exec /usr/bin/python3 -m powermonitor.wifi_watchdog --device wlan0 "$@"
