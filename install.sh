#!/usr/bin/env bash
# Install CYT LAN stack (cyt-core + LAN UI + systemd/kismet templates).
# Does NOT copy personal DBs, WiGLE secrets, GPS tracks, or map locations.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

usage() {
  cat <<'EOF'
Usage: ./install.sh [options]

Options:
  --prefix DIR          Install root (default: $HOME/cyt)
  --user NAME           Service user (default: current user)
  --group NAME          Service group (default: same as --user)
  --observer ID         cyt ingest --observer tag (default: cyt-pi)
  --kismet-source IFACE Monitor wifi iface for Kismet (default: wlan1)
  --kismet-log-dir DIR  Kismet *.kismet log directory (default: PREFIX/kismet_logs)
  --ui-port PORT        LAN UI port (default: 3424)
  --skip-systemd        Install files only; do not write unit files
  --skip-kismet-site    Do not write /etc/kismet/kismet_site.conf
  --skip-sudoers        Do not write /etc/sudoers.d/cyt-ui
  --enable-boot-ui      systemctl enable cyt-ui cyt-serve (kismet/ingest stay manual)
  --yes                 Non-interactive (assume defaults / allow sudo)
  -h, --help            Show this help

Environment overrides (same names as options): CYT_PREFIX, CYT_USER, CYT_GROUP,
CYT_OBSERVER, KISMET_SOURCE, KISMET_LOG_DIR, CYT_UI_PORT.
EOF
}

PREFIX="${CYT_PREFIX:-${HOME}/cyt}"
CYT_USER="${CYT_USER:-$(id -un)}"
CYT_GROUP="${CYT_GROUP:-$(id -gn)}"
CYT_OBSERVER="${CYT_OBSERVER:-cyt-pi}"
KISMET_SOURCE="${KISMET_SOURCE:-wlan1}"
KISMET_LOG_DIR="${KISMET_LOG_DIR:-}"
CYT_UI_PORT="${CYT_UI_PORT:-3424}"
SKIP_SYSTEMD=0
SKIP_KISMET_SITE=0
SKIP_SUDOERS=0
ENABLE_BOOT_UI=0
ASSUME_YES=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --prefix) PREFIX="$2"; shift 2 ;;
    --user) CYT_USER="$2"; shift 2 ;;
    --group) CYT_GROUP="$2"; shift 2 ;;
    --observer) CYT_OBSERVER="$2"; shift 2 ;;
    --kismet-source) KISMET_SOURCE="$2"; shift 2 ;;
    --kismet-log-dir) KISMET_LOG_DIR="$2"; shift 2 ;;
    --ui-port) CYT_UI_PORT="$2"; shift 2 ;;
    --skip-systemd) SKIP_SYSTEMD=1; shift ;;
    --skip-kismet-site) SKIP_KISMET_SITE=1; shift ;;
    --skip-sudoers) SKIP_SUDOERS=1; shift ;;
    --enable-boot-ui) ENABLE_BOOT_UI=1; shift ;;
    --yes|-y) ASSUME_YES=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage; exit 1 ;;
  esac
done

PREFIX="$(cd / && mkdir -p "$PREFIX" && cd "$PREFIX" && pwd)"
USER_HOME="$(getent passwd "$CYT_USER" | cut -d: -f6 || echo "/home/$CYT_USER")"
KISMET_LOG_DIR="${KISMET_LOG_DIR:-$PREFIX/kismet_logs}"

render() {
  local src="$1" dest="$2"
  sed \
    -e "s|__CYT_HOME__|${PREFIX}|g" \
    -e "s|__CYT_USER__|${CYT_USER}|g" \
    -e "s|__CYT_GROUP__|${CYT_GROUP}|g" \
    -e "s|__CYT_OBSERVER__|${CYT_OBSERVER}|g" \
    -e "s|__KISMET_SOURCE__|${KISMET_SOURCE}|g" \
    -e "s|__KISMET_LOG_DIR__|${KISMET_LOG_DIR}|g" \
    -e "s|__CYT_UI_PORT__|${CYT_UI_PORT}|g" \
    -e "s|__USER_HOME__|${USER_HOME}|g" \
    "$src" > "$dest"
}

need_cmd() {
  command -v "$1" >/dev/null 2>&1 || {
    echo "Missing required command: $1" >&2
    exit 1
  }
}

echo "=== Catching My Tail install ==="
echo "  prefix:         $PREFIX"
echo "  user/group:     $CYT_USER / $CYT_GROUP"
echo "  observer:       $CYT_OBSERVER"
echo "  kismet source:  $KISMET_SOURCE"
echo "  kismet logs:    $KISMET_LOG_DIR"
echo "  UI port:        $CYT_UI_PORT"
echo

if [[ "$ASSUME_YES" -ne 1 ]]; then
  read -r -p "Continue? [y/N] " ans
  [[ "$ans" == "y" || "$ans" == "Y" ]] || exit 1
fi

need_cmd python3
need_cmd pip3 || need_cmd python3

# --- copy tree ---
mkdir -p "$PREFIX"/{ui,cyt-core,wigle_cache,kismet_logs,examples}
rsync -a --delete \
  --exclude '__pycache__' \
  --exclude '*.pyc' \
  --exclude 'wigle.env' \
  --exclude 'settings.json' \
  --exclude 'map_locations.json' \
  --exclude 'ignored_ssids.json' \
  --exclude 'probe_history.sqlite3' \
  --exclude 'gps_track.jsonl' \
  --exclude '*.sqlite3' \
  --exclude '*.sqlite3-*' \
  --exclude 'home_alerts.json' \
  --exclude 'tags.json' \
  --exclude 'survey_cases.json' \
  "$SCRIPT_DIR/ui/" "$PREFIX/ui/"
rsync -a --delete --exclude '__pycache__' --exclude '*.pyc' \
  "$SCRIPT_DIR/cyt-core/" "$PREFIX/cyt-core/"
cp -a "$SCRIPT_DIR/examples/"*.example "$PREFIX/examples/" 2>/dev/null || true
cp -a "$SCRIPT_DIR/VERSION" "$PREFIX/VERSION"
cp -a "$SCRIPT_DIR/EXCLUDE.txt" "$PREFIX/EXCLUDE.txt"
cp -a "$SCRIPT_DIR/README.md" "$PREFIX/README.md"

# Seed empty operator files only if missing (never overwrite personal data)
[[ -f "$PREFIX/ui/settings.json" ]] || cp "$SCRIPT_DIR/examples/settings.json.example" "$PREFIX/ui/settings.json"
[[ -f "$PREFIX/ui/map_locations.json" ]] || cp "$SCRIPT_DIR/examples/map_locations.json.example" "$PREFIX/ui/map_locations.json"
[[ -f "$PREFIX/ui/ignored_ssids.json" ]] || cp "$SCRIPT_DIR/examples/ignored_ssids.json.example" "$PREFIX/ui/ignored_ssids.json"
[[ -f "$PREFIX/ui/wigle.env" ]] || {
  cp "$SCRIPT_DIR/ui/wigle.env.example" "$PREFIX/ui/wigle.env"
  chmod 600 "$PREFIX/ui/wigle.env"
}

mkdir -p "$KISMET_LOG_DIR" "$PREFIX/wigle_cache"
chmod 700 "$PREFIX/wigle_cache" || true

# --- Python venv + cyt-core ---
if [[ ! -x "$PREFIX/venv/bin/python" ]]; then
  python3 -m venv "$PREFIX/venv"
fi
# shellcheck disable=SC1091
source "$PREFIX/venv/bin/activate"
pip install -U pip setuptools wheel >/dev/null
pip install -e "$PREFIX/cyt-core"

# --- systemd ---
if [[ "$SKIP_SYSTEMD" -eq 0 ]]; then
  UNIT_DIR="/etc/systemd/system"
  TMP_UNITS="$(mktemp -d)"
  for unit in cyt-ui cyt-serve cyt-ingest kismet-cyt; do
    render "$SCRIPT_DIR/systemd/${unit}.service.in" "$TMP_UNITS/${unit}.service"
  done
  echo "Installing systemd units (requires sudo)…"
  sudo cp "$TMP_UNITS/"*.service "$UNIT_DIR/"
  sudo systemctl daemon-reload
  rm -rf "$TMP_UNITS"
  if [[ "$ENABLE_BOOT_UI" -eq 1 ]]; then
    sudo systemctl enable cyt-ui.service cyt-serve.service
    # Capture stays off until operator picks a mode in the UI
    sudo systemctl disable kismet-cyt.service cyt-ingest.service 2>/dev/null || true
  fi
  echo "Units written. Start UI with: sudo systemctl start cyt-ui cyt-serve"
fi

# --- kismet site ---
if [[ "$SKIP_KISMET_SITE" -eq 0 ]]; then
  if [[ -d /etc/kismet ]]; then
    TMP_SITE="$(mktemp)"
    render "$SCRIPT_DIR/kismet/kismet_site.conf.in" "$TMP_SITE"
    echo "Installing /etc/kismet/kismet_site.conf (requires sudo)…"
    if [[ -f /etc/kismet/kismet_site.conf ]]; then
      sudo cp /etc/kismet/kismet_site.conf "/etc/kismet/kismet_site.conf.bak.$(date +%Y%m%d%H%M%S)"
    fi
    sudo cp "$TMP_SITE" /etc/kismet/kismet_site.conf
    rm -f "$TMP_SITE"
  else
    echo "WARN: /etc/kismet missing — install Kismet first, then re-run with site conf."
    mkdir -p "$PREFIX/examples"
    render "$SCRIPT_DIR/kismet/kismet_site.conf.in" "$PREFIX/examples/kismet_site.conf.rendered"
  fi
fi

# --- sudoers ---
if [[ "$SKIP_SUDOERS" -eq 0 ]]; then
  TMP_SUDO="$(mktemp)"
  render "$SCRIPT_DIR/sudoers/cyt-ui.sudoers.in" "$TMP_SUDO"
  echo "Installing /etc/sudoers.d/cyt-ui (requires sudo)…"
  if sudo visudo -cf "$TMP_SUDO"; then
    sudo cp "$TMP_SUDO" /etc/sudoers.d/cyt-ui
    sudo chmod 0440 /etc/sudoers.d/cyt-ui
  else
    echo "ERROR: sudoers render failed validation; not installed." >&2
    cat "$TMP_SUDO" >&2
    rm -f "$TMP_SUDO"
    exit 1
  fi
  rm -f "$TMP_SUDO"
fi

# Save install stamp (no secrets)
cat > "$PREFIX/install-stamp.env" <<EOF
CYT_HOME=$PREFIX
CYT_USER=$CYT_USER
CYT_GROUP=$CYT_GROUP
CYT_OBSERVER=$CYT_OBSERVER
KISMET_SOURCE=$KISMET_SOURCE
KISMET_LOG_DIR=$KISMET_LOG_DIR
CYT_UI_PORT=$CYT_UI_PORT
INSTALLED_AT=$(date -Iseconds)
EOF

cat <<EOF

Install complete.

Next steps:
  1. Dual-radio: keep LAN on one iface; put monitor capture on $KISMET_SOURCE only.
  2. Optional WiGLE: edit $PREFIX/ui/wigle.env (chmod 600) then restart cyt-ui.
  3. Optional GPS: plug USB GPS, let gpsd own the by-id tty; UI polls gpsd (CYT_GPS_TRACK).
  4. Start services:
       sudo systemctl start cyt-ui cyt-serve
       # then open http://<host>:$CYT_UI_PORT and pick HOME / MOBILE / TRAVEL
  5. Placeholders documented in README.md (Environment / Paths).

Personal data was NOT copied. Empty example settings/locations were seeded only if missing.
EOF
