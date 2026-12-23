#!/usr/bin/env bash
set -euo pipefail

# Configure the Raspberry Pi to run main.py automatically when the
# graphical session starts (labwc/Wayland or XDG autostart/X11).
#
# Usage:
#   ./setup_autostart.sh             # enable autostart
#   ./setup_autostart.sh --remove    # remove autostart
#   pgrep -af 'main.py --fullscreen' # find the current process
#   kill -TERM <PID>                  # stop the process by PID

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_NAME="photo-video-digital-pi-show"
LEGACY_APP_NAME="image-slideshow"
LAUNCHER="$HOME/.local/bin/${APP_NAME}-autostart.sh"
DESKTOP_FILE="$HOME/.config/autostart/${APP_NAME}.desktop"
LABWC_AUTOSTART="$HOME/.config/labwc/autostart"
LABWC_MARKER="# ${APP_NAME}-autostart"
LEGACY_LAUNCHER="$HOME/.local/bin/${LEGACY_APP_NAME}-autostart.sh"
LEGACY_DESKTOP_FILE="$HOME/.config/autostart/${LEGACY_APP_NAME}.desktop"
LEGACY_LABWC_MARKER="# ${LEGACY_APP_NAME}-autostart"
LOG_DIR="$HOME/.local/state/${APP_NAME}"
LOG_FILE="$LOG_DIR/autostart.log"

remove_autostart() {
  rm -f "$LAUNCHER" "$DESKTOP_FILE" "$LEGACY_LAUNCHER" \
    "$LEGACY_DESKTOP_FILE"
  if [[ -f "$LABWC_AUTOSTART" ]]; then
    grep -vF -e "$LABWC_MARKER" -e "$LEGACY_LABWC_MARKER" \
      "$LABWC_AUTOSTART" > "${LABWC_AUTOSTART}.tmp" || true
    mv "${LABWC_AUTOSTART}.tmp" "$LABWC_AUTOSTART"
  fi
  echo "Photo Video Digital Pi Show autostart removed."
}

if [[ "${1:-}" == "--remove" || "${1:-}" == "--disable" ]]; then
  remove_autostart
  exit 0
fi

if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
  echo "Usage: $0 [--remove]"
  echo
  echo "With no options: set up the uv environment and configure the Raspberry Pi"
  echo "to run main.py fullscreen when the graphical session starts."
  echo "--remove: disable and remove autostart files."
  echo
  echo "To stop the current process:"
  echo "  pgrep -af 'main.py --fullscreen'  # find the PID"
  echo "  kill -TERM <PID>                  # stop the matching PID"
  echo "To exit from the display, press Esc or q."
  exit 0
fi

if [[ -n "${1:-}" ]]; then
  echo "Unknown option: $1" >&2
  echo "Use --help to see available options." >&2
  exit 1
fi

if [[ ! -f "$SCRIPT_DIR/config.yaml" ]]; then
  if [[ ! -f "$SCRIPT_DIR/config.example.yaml" ]]; then
    echo "Error: config.yaml and config.example.yaml are both missing." >&2
    exit 1
  fi
  cp "$SCRIPT_DIR/config.example.yaml" "$SCRIPT_DIR/config.yaml"
  echo "Created config.yaml from config.example.yaml; edit it before starting."
fi

find_uv() {
  if command -v uv >/dev/null 2>&1; then
    command -v uv
    return 0
  fi
  for candidate in "$HOME/.local/bin/uv" "$HOME/.cargo/bin/uv"; do
    if [[ -x "$candidate" ]]; then
      echo "$candidate"
      return 0
    fi
  done
  return 1
}

if ! UV_BIN="$(find_uv)"; then
  echo "Error: 'uv' was not found." >&2
  echo "Install it with:" >&2
  echo "  curl -LsSf https://astral.sh/uv/install.sh | sh" >&2
  exit 1
fi

if ! command -v mpv >/dev/null 2>&1 && ! command -v ffplay >/dev/null 2>&1; then
  echo "Warning: mpv/ffplay was not found; photos will work, but videos will be skipped."
  echo "To enable videos: sudo apt install mpv"
fi

if [[ "$(uname -m)" =~ ^arm(v6|v7)l$ ]] &&
  { ! command -v sdl2-config >/dev/null 2>&1 ||
    ! command -v pkg-config >/dev/null 2>&1 ||
    ! pkg-config --exists sdl2 freetype2; }; then
  echo "Error: development dependencies required to build pygame are missing on this Raspberry Pi." >&2
  echo "Install them and run this script again:" >&2
  echo "  sudo apt install build-essential python3-dev pkg-config libsdl2-dev libsdl2-image-dev libsdl2-mixer-dev libsdl2-ttf-dev libfreetype6-dev libportmidi-dev" >&2
  exit 1
fi

echo "Syncing dependencies in: $SCRIPT_DIR"
if "$UV_BIN" python find ">=3.11,<3.14" >/dev/null 2>&1; then
  (cd "$SCRIPT_DIR" && "$UV_BIN" sync --python ">=3.11,<3.14")
else
  (cd "$SCRIPT_DIR" && "$UV_BIN" sync)
fi

mkdir -p "$(dirname "$LAUNCHER")" "$LOG_DIR"

# Use printf %q to safely handle spaces and special characters in paths.
SCRIPT_DIR_Q="$(printf '%q' "$SCRIPT_DIR")"
UV_BIN_Q="$(printf '%q' "$UV_BIN")"
LOG_FILE_Q="$(printf '%q' "$LOG_FILE")"

cat > "$LAUNCHER" <<EOF
#!/usr/bin/env bash
set -euo pipefail

export PATH="\$HOME/.local/bin:\$HOME/.cargo/bin:\$PATH"
export PYTHONUNBUFFERED=1

# Wait for the network after boot (up to 60s) before fetching the album.
if command -v getent >/dev/null 2>&1; then
  for _ in \$(seq 1 30); do
    if getent hosts photos.app.goo.gl >/dev/null 2>&1; then
      break
    fi
    sleep 2
  done
fi

mkdir -p "\$(dirname $LOG_FILE_Q)"
exec >>$LOG_FILE_Q 2>&1
echo "=== Starting Photo Video Digital Pi Show at \$(date -Is) ==="

cd $SCRIPT_DIR_Q
while true; do
  if $UV_BIN_Q run --no-sync python main.py --fullscreen; then
    echo "Photo Video Digital Pi Show exited normally."
    exit 0
  else
    status=\$?
    echo "Photo Video Digital Pi Show exited with status \$status; retrying in 10 seconds."
    sleep 10
  fi
done
EOF
chmod +x "$LAUNCHER"

# Remove entries from other session managers to avoid duplicate instances.
remove_desktop() {
  rm -f "$DESKTOP_FILE" "$LEGACY_DESKTOP_FILE"
}
remove_labwc() {
  if [[ -f "$LABWC_AUTOSTART" ]]; then
    grep -vF -e "$LABWC_MARKER" -e "$LEGACY_LABWC_MARKER" \
      "$LABWC_AUTOSTART" > "${LABWC_AUTOSTART}.tmp" || true
    mv "${LABWC_AUTOSTART}.tmp" "$LABWC_AUTOSTART"
  fi
}

if command -v labwc >/dev/null 2>&1 || [[ -d "$HOME/.config/labwc" ]] || [[ "${XDG_CURRENT_DESKTOP:-}" == *labwc* ]]; then
  remove_desktop
  mkdir -p "$(dirname "$LABWC_AUTOSTART")"
  touch "$LABWC_AUTOSTART"
  grep -vF -e "$LABWC_MARKER" -e "$LEGACY_LABWC_MARKER" \
    "$LABWC_AUTOSTART" > "${LABWC_AUTOSTART}.tmp" || true
  printf '%s & %s\n' "$(printf '%q' "$LAUNCHER")" "$LABWC_MARKER" >> "${LABWC_AUTOSTART}.tmp"
  mv "${LABWC_AUTOSTART}.tmp" "$LABWC_AUTOSTART"
  echo "Autostart configured in labwc: $LABWC_AUTOSTART"
else
  remove_labwc
  mkdir -p "$(dirname "$DESKTOP_FILE")"
  cat > "$DESKTOP_FILE" <<EOF
[Desktop Entry]
Type=Application
Name=Photo Video Digital Pi Show
Comment=Fullscreen Google Photos slideshow
Exec=$LAUNCHER
Terminal=false
StartupNotify=false
X-GNOME-Autostart-enabled=true
EOF
  echo "Autostart configured via XDG: $DESKTOP_FILE"
fi

echo
echo "Done! main.py will open fullscreen the next time the Raspberry Pi starts."
echo "Launcher: $LAUNCHER"
echo "Log:      $LOG_FILE"
echo "Disable autostart: $SCRIPT_DIR/setup_autostart.sh --remove"
echo "Stop the current process: press Esc/q, or find it with:"
echo "  pgrep -af 'main.py --fullscreen'"
echo "Then stop the matching PID with: kill -TERM <PID>"
