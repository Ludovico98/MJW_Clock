#!/usr/bin/env bash
# Read-only survey of the Pi for the MJW clock (HANDOFF section 4, questions 2-7).
#
#   bash probe.sh [OUT_DIR]
#
# Writes probe-<hostname>-<date>.txt to OUT_DIR (default: the current folder) and prints its
# path. It changes nothing, needs no root, and never loads the GPIO library.
set -u

OUT_DIR="${1:-.}"
APP_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO="$(cd "$APP_DIR/.." && pwd)"
mkdir -p "$OUT_DIR"
OUT="$OUT_DIR/probe-$(hostname)-$(date +%Y%m%d-%H%M%S).txt"

section() { printf '\n== %s ==\n' "$1"; }

run() {  # print and run a command; a failure is reported, never fatal
  printf '$ %s\n' "$*"
  "$@" 2>&1 || echo "(failed: $?)"
}

show() {  # print a file if it exists
  if [ -e "$1" ]; then
    printf -- '--- %s\n' "$1"
    cat "$1" 2>&1 || echo "(failed: $?)"
    echo
  else
    printf -- '--- %s: not present\n' "$1"
  fi
}

{
  echo "MJW clock probe, $(date), on $(hostname)"

  section "git"
  run git -C "$REPO" status
  run git -C "$REPO" log -3 --oneline

  section "autostart"
  run crontab -l
  echo "(run: sudo crontab -l)"
  show /etc/crontab
  for f in /etc/cron.d/*; do show "$f"; done
  show /etc/rc.local
  for f in "$HOME"/.config/autostart/*; do show "$f"; done
  show "$HOME/.config/lxsession/LXDE-pi/autostart"
  show "$HOME/.config/wayfire.ini"
  show "$HOME/.config/labwc/autostart"
  run sh -c "systemctl list-units --all --no-pager | grep -i clock"
  run sh -c "systemctl list-unit-files --no-pager | grep -i clock"

  section "time"
  run timedatectl
  run timedatectl show -p NTPSynchronized --value

  section "system"
  run python3 --version
  show /etc/os-release
  run uname -a
  show /proc/device-tree/model

  section "python packages"
  run python3 -c "import importlib.util as u
for m in ('customtkinter', 'RPi'):
    print(m, 'found' if u.find_spec(m) else 'missing')"
  run sh -c "python3 -m pip show customtkinter 2>/dev/null | head -n 3"
  run sh -c "dpkg -l 2>/dev/null | grep -Ei 'rpi-?gpio|lgpio'"

  section "network"
  run hostname -I

  section "gpio access"
  run id
  run sh -c "ls -l /dev/gpiomem*"
} > "$OUT" 2>&1

echo "$OUT"
