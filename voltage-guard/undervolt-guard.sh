#!/bin/bash
# Fährt hydra sauber herunter, wenn in einem Zeitfenster zu oft Unterspannung gemeldet wird.
INTERVAL=${INTERVAL:-2}    # Sekunden zwischen den Messungen
WINDOW=${WINDOW:-30}       # Anzahl Messungen im Fenster
LIMIT=${LIMIT:-10}         # so viele Treffer im Fenster lösen das Herunterfahren aus
GRACE=${GRACE:-60}         # Schonfrist nach dem Start
DRY_RUN=${DRY_RUN:-0}      # 1 = nur loggen, nicht herunterfahren

samples=()
sleep "$GRACE"
while :; do
  v=$(vcgencmd get_throttled 2>/dev/null | cut -d= -f2)
  if [[ $v =~ ^0x[0-9a-fA-F]+$ ]] && (( v & 0x1 )); then s=1; else s=0; fi
  samples+=("$s")
  (( ${#samples[@]} > WINDOW )) && samples=("${samples[@]:1}")
  sum=0; for x in "${samples[@]}"; do (( sum += x )); done
  if (( sum >= LIMIT )); then
    logger -t undervolt-guard "Unterspannung: $sum von ${#samples[@]} Messungen (get_throttled=$v)"
    if [[ $DRY_RUN != 1 ]]; then sync; systemctl poweroff; exit 0; fi
    samples=()
  fi
  sleep "$INTERVAL"
done
