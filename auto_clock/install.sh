#!/usr/bin/env bash
# Install (or update) the MJW clock service and the shop panel on the Pi:
#
#   sudo ./install.sh
#
# 0. refuses while another clock program is running (it would drive the same motors);
# 1. lists anything that may still start the old clock at boot. It changes none of those:
#    disable them by hand, or the old and the new program will drive the same motors;
# 2. installs the systemd service mjw-clock, starts it (restarts it after an update), and
#    starts it at every boot;
# 3. opens the new panel at desktop login and puts its icon on the desktop;
# 4. moves the old control-panel icon off the desktop (kept in ~/MJW_Clock_old_icon).
#
# MJW_INSTALL_ROOT / MJW_INSTALL_HOME / MJW_INSTALL_PGREP (tests only): write into a scratch
# tree, use a stand-in for pgrep, run no systemctl or crontab.
set -euo pipefail

ROOT="${MJW_INSTALL_ROOT:-}"
USER_NAME="${SUDO_USER:-pi}"
USER_HOME="${MJW_INSTALL_HOME:-/home/$USER_NAME}"
APP_DIR="$(cd "$(dirname "$0")" && pwd)"
PGREP="${MJW_INSTALL_PGREP:-pgrep}"
PATTERN='clock9|skiphour|sethour|setmin|UserInterface|launch_clock_ui'
PROCESSES='clock9\.py|skiphour\.py|sethour\.py|setmin\.py|UserInterface\.py|clockd\.py|measure\.py'

if [ -z "$ROOT" ] && [ "$(id -u)" -ne 0 ]; then
  echo "run with sudo: sudo ./install.sh" >&2
  exit 1
fi
case "$APP_DIR" in
  *" "*) echo "install.sh: the folder path must not contain spaces: $APP_DIR" >&2; exit 1 ;;
esac

own() {  # give a file to the desktop user (real installs only)
  if [ -z "$ROOT" ]; then chown "$USER_NAME:" "$@"; fi
}

# 0. Nothing else may drive the motors ------------------------------------------------------
if [ -z "$ROOT" ] && systemctl is-active --quiet mjw-clock; then
  systemctl stop mjw-clock
  echo "stopped the running mjw-clock service (it is started again below)"
fi
running="$("$PGREP" -af "$PROCESSES" 2>/dev/null || true)"
if [ -n "$running" ]; then
  {
    echo "install.sh: these clock programs are still running and would drive the same motors:"
    printf '%s\n' "$running" | sed 's/^/  /'
    echo "Stop them first (Ctrl+C in their terminal, or kill <pid>), then run install.sh again."
  } >&2
  exit 1
fi

# 1. Anything that may still start the old clock at boot ------------------------------------
echo "== possible old clock autostart (not changed) =="
found=0
report_file() {
  local file="$1" hits
  [ -f "$file" ] || return 0
  hits="$(grep -nE "$PATTERN" "$file" 2>/dev/null || true)"
  if [ -n "$hits" ]; then
    echo "$file:"
    printf '%s\n' "$hits" | sed 's/^/  /'
    found=1
  fi
}
report_text() {
  local label="$1" hits
  hits="$(printf '%s\n' "$2" | grep -nE "$PATTERN" || true)"
  if [ -n "$hits" ]; then
    echo "$label:"
    printf '%s\n' "$hits" | sed 's/^/  /'
    found=1
  fi
}
if [ -z "$ROOT" ]; then
  report_text "crontab of $USER_NAME" "$(crontab -l -u "$USER_NAME" 2>/dev/null || true)"
  report_text "crontab of root" "$(crontab -l 2>/dev/null || true)"
else
  echo "skipped: crontab"
fi
report_file "$ROOT/etc/rc.local"
report_file "$ROOT/etc/crontab"
for f in "$ROOT"/etc/cron.d/* "$ROOT"/etc/xdg/autostart/*; do
  report_file "$f"
done
report_file "$ROOT/etc/xdg/lxsession/LXDE-pi/autostart"
for f in "$USER_HOME"/.config/autostart/*; do
  [ "$(basename "$f")" = "mjw-clock-panel.desktop" ] && continue
  report_file "$f"
done
report_file "$USER_HOME/.config/lxsession/LXDE-pi/autostart"
report_file "$USER_HOME/.config/labwc/autostart"
report_file "$USER_HOME/.config/wayfire.ini"
report_file "$USER_HOME/.bashrc"
report_file "$USER_HOME/.profile"
if [ -z "$ROOT" ]; then
  units="$(systemctl list-unit-files --no-pager 2>/dev/null | grep -i clock | grep -v '^mjw-clock' || true)"
  if [ -n "$units" ]; then
    echo "systemd units with 'clock' in the name:"
    printf '%s\n' "$units" | sed 's/^/  /'
    found=1
  fi
else
  echo "skipped: systemd units"
fi
if [ "$found" -eq 0 ]; then
  echo "none found"
else
  echo "WARNING: disable the entries above before the next reboot, or the old and the new program"
  echo "         will drive the same motors."
fi

# 2. The service ------------------------------------------------------------------------------
UNIT_DIR="$ROOT/etc/systemd/system"
mkdir -p "$UNIT_DIR"
sed -e "s#/home/pi/MJW_Clock/auto_clock#$APP_DIR#g" -e "s#^User=pi\$#User=$USER_NAME#" \
  "$APP_DIR/mjw-clock.service" > "$UNIT_DIR/mjw-clock.service"
echo "installed $UNIT_DIR/mjw-clock.service"
if [ -z "$ROOT" ]; then
  systemctl daemon-reload
  systemctl enable mjw-clock
  systemctl restart mjw-clock
  echo "service mjw-clock enabled and started (journalctl -u mjw-clock -f to watch it)"
else
  echo "skipped: systemctl"
fi

# 3. The panel: autostart at login and a desktop icon -------------------------------------------
for target in "$USER_HOME/.config/autostart/mjw-clock-panel.desktop" "$USER_HOME/Desktop/MJW_Clock.desktop"; do
  dir="$(dirname "$target")"
  if [ ! -d "$dir" ]; then
    mkdir -p "$dir"
    own "$dir"
  fi
  sed -e "s#/home/pi/MJW_Clock/auto_clock#$APP_DIR#g" "$APP_DIR/mjw-clock-panel.desktop" > "$target"
  chmod +x "$target"
  own "$target"
  echo "installed $target"
done

# 4. The old icon ------------------------------------------------------------------------------
OLD_ICON="$USER_HOME/Desktop/MJW_Clock_Control.desktop"
if [ -f "$OLD_ICON" ]; then
  KEEP="$USER_HOME/MJW_Clock_old_icon"
  mkdir -p "$KEEP"
  own "$KEEP"
  mv "$OLD_ICON" "$KEEP/"
  echo "moved the old desktop icon to $KEEP/ (to restore: mv $KEEP/MJW_Clock_Control.desktop $USER_HOME/Desktop/)"
fi
