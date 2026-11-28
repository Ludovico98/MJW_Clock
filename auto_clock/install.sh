#!/usr/bin/env bash
# Install the MJW clock service and the shop panel on the Pi:
#
#   sudo ./install.sh
#
# 1. installs and starts the systemd service mjw-clock (it starts at every boot);
# 2. opens the new panel at desktop login and puts its icon on the desktop;
# 3. moves the old control-panel icon off the desktop (kept in ~/MJW_Clock_old_icon);
# 4. lists anything that may still start the old clock9.py. It changes none of those:
#    disable them by hand, or the old and the new program will drive the same motors.
#
# MJW_INSTALL_ROOT / MJW_INSTALL_HOME (tests only): write into a scratch tree, run nothing.
set -euo pipefail

ROOT="${MJW_INSTALL_ROOT:-}"
USER_NAME="${SUDO_USER:-pi}"
USER_HOME="${MJW_INSTALL_HOME:-/home/$USER_NAME}"
APP_DIR="$(cd "$(dirname "$0")" && pwd)"
PATTERN='clock9|UserInterface|launch_clock_ui'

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

# 1. The service ---------------------------------------------------------------------------
UNIT_DIR="$ROOT/etc/systemd/system"
mkdir -p "$UNIT_DIR"
sed -e "s#/home/pi/MJW_Clock/auto_clock#$APP_DIR#g" -e "s#^User=pi\$#User=$USER_NAME#" \
  "$APP_DIR/mjw-clock.service" > "$UNIT_DIR/mjw-clock.service"
echo "installed $UNIT_DIR/mjw-clock.service"
if [ -z "$ROOT" ]; then
  systemctl daemon-reload
  systemctl enable --now mjw-clock
  echo "service mjw-clock enabled and started (journalctl -u mjw-clock -f to watch it)"
else
  echo "skipped: systemctl"
fi

# 2. The panel: autostart at login and a desktop icon -----------------------------------------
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

# 3. The old icon ------------------------------------------------------------------------------
OLD_ICON="$USER_HOME/Desktop/MJW_Clock_Control.desktop"
if [ -f "$OLD_ICON" ]; then
  KEEP="$USER_HOME/MJW_Clock_old_icon"
  mkdir -p "$KEEP"
  own "$KEEP"
  mv "$OLD_ICON" "$KEEP/"
  echo "moved the old desktop icon to $KEEP/ (to restore: mv $KEEP/MJW_Clock_Control.desktop $USER_HOME/Desktop/)"
fi

# 4. Anything that may still start the old clock -------------------------------------------------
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
for f in "$USER_HOME"/.config/autostart/*; do
  [ "$(basename "$f")" = "mjw-clock-panel.desktop" ] && continue
  report_file "$f"
done
report_file "$USER_HOME/.config/lxsession/LXDE-pi/autostart"
report_file "$USER_HOME/.config/labwc/autostart"
report_file "$USER_HOME/.config/wayfire.ini"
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
fi
