# CYT LAN stack (portable)

**Version:** 0.2.2-portable-20261211

Portable packaging of **Chasing Your Tail** core (`cyt` / `cyt_core`) plus the LAN UI on port **3424**.

This tree is stripped of personal / runtime data: no observation DBs, probe history, GPS tracks, WiGLE secrets, map pins, ignore lists, Kismet logs, or host home paths baked as required defaults.

## What you get

| Path | Purpose |
|------|---------|
| `ui/` | LAN UI (`app.py` + static) |
| `cyt-core/` | `chasing-your-tail-core` Python package (`cyt` CLI) |
| `systemd/*.service.in` | Unit templates (placeholders) |
| `kismet/kismet_site.conf.in` | Dual-radio Kismet site template |
| `sudoers/cyt-ui.sudoers.in` | Passwordless mode-switch helper for the UI |
| `examples/*.example` | Empty starter configs (not secrets) |
| `install.sh` | Copies tree, creates venv, renders units |

## Dependencies

**OS packages (Debian/Raspberry Pi OS typical):**

```bash
sudo apt update
sudo apt install -y python3 python3-venv python3-pip rsync \
  kismet wireless-tools iw gpsd gpsd-clients
```

- **Kismet** — capture (monitor radio). Join the install user to group `kismet`.
- **Python ≥ 3.10** — UI + `cyt` CLI (stdlib HTTP; no heavy web framework).
- **gpsd** (optional) — USB GPS / serial NMEA for MOBILE multi-location miles.
- **WiGLE API** (optional) — SSID map lookups; create a free account at https://wigle.net/account

## Dual-radio notes

Run **LAN/wifi client** and **monitor capture** on separate radios.

1. Leave your onboard/client iface alone for SSH / LAN UI access.
2. Put a USB Atheros/ath9k (or other monitor-capable) adapter on a dedicated iface (often `wlan1`).
3. Point Kismet at that iface only via `kismet_site.conf`:

   ```
   source=wlan1:name=usb-mon,type=linuxwifi
   ```

4. Never feed Kismet your only client iface if you need remote access while capturing.

`install.sh --kismet-source wlan1` sets the placeholder; change if your monitor iface differs (`ip link`, `iw dev`).

## Quick install

```bash
tar xzf cyt-lan-stack-portable-YYYYMMDD.tar.gz
cd cyt-lan-stack-portable
chmod +x install.sh
./install.sh --prefix "$HOME/cyt" --observer my-pi --kismet-source wlan1 --enable-boot-ui
```

Useful flags: `--skip-systemd`, `--skip-kismet-site`, `--skip-sudoers`, `--yes`.

After install:

```bash
sudo systemctl start cyt-ui cyt-serve
# Open http://<pi-ip>:3424 → pick HOME / MOBILE / TRAVEL
# That starts kismet-cyt + cyt-ingest for the chosen session
```

## Systemd templates

Rendered from `systemd/*.service.in` into `/etc/systemd/system/`:

| Unit | Role | Boot default (recommended) |
|------|------|----------------------------|
| `cyt-ui` | LAN UI `:3424` | enable |
| `cyt-serve` | Core dashboard `127.0.0.1:8765` | enable |
| `kismet-cyt` | Kismet capture | **disabled** until a mode is chosen |
| `cyt-ingest` | Follow `*.kismet` → SQLite | **disabled** until a mode is chosen |

Mode changes rewrite `cyt-ingest` `--session` (home / mobile / travel-…) using the sudoers helper.

## WiGLE (optional)

```bash
cp examples/wigle.env.example ui/wigle.env   # if not already seeded
chmod 600 ui/wigle.env
# set WIGLE_API_NAME= and WIGLE_API_TOKEN=
sudo systemctl restart cyt-ui
```

Or paste credentials in **Settings → WiGLE**. Cache dir: `$CYT_HOME/wigle_cache` (created empty; never ship caches).

## GPS (optional)

Hardware GPS only (serial NMEA / gpsd) — not browser geolocation.

- Install/configure `gpsd` for your USB device.
- UI writes/reads `$CYT_GPS_TRACK` (default `$CYT_HOME/ui/gps_track.jsonl`).
- MOBILE multi-location miles uses the hardware track when active.

No GPS → recurrence alerts still work (time-bucket based); geo boost stays off.

## Placeholders / environment

| Placeholder / env | Meaning | Typical value |
|-------------------|---------|---------------|
| `__CYT_HOME__` / `CYT_HOME` | Install root | `$HOME/cyt` |
| `__CYT_USER__` / `__CYT_GROUP__` | Service identity | installing user |
| `__CYT_OBSERVER__` / `CYT_OBSERVER` | Ingest observer tag | `cyt-pi` |
| `__KISMET_SOURCE__` | Monitor iface | `wlan1` |
| `__KISMET_LOG_DIR__` / `KISMET_LOG_DIR` | `*.kismet` directory | `$CYT_HOME/kismet_logs` |
| `__CYT_UI_PORT__` / `CYT_UI_PORT` | LAN UI port | `3424` |
| `__USER_HOME__` | `$HOME` for Kismet process | `/home/<user>` |
| `CYT_DB` | Observations SQLite | `$CYT_HOME/cyt.sqlite3` |
| `CYT_PROBE_HISTORY` | Probe history SQLite | `$CYT_HOME/ui/probe_history.sqlite3` |
| `CYT_GPS_TRACK` | Hardware GPS JSONL | `$CYT_HOME/ui/gps_track.jsonl` |
| `CYT_MAP_LOCATIONS` | Saved map pins JSON | `$CYT_HOME/ui/map_locations.json` |
| `CYT_SETTINGS` | UI settings JSON | `$CYT_HOME/ui/settings.json` |
| `CYT_IGNORED_SSIDS` | Ignore list JSON | `$CYT_HOME/ui/ignored_ssids.json` |
| `WIGLE_ENV_FILE` | WiGLE secrets file | `$CYT_HOME/ui/wigle.env` |
| `WIGLE_CACHE_DIR` | WiGLE response cache | `$CYT_HOME/wigle_cache` |

## What is excluded (do not redistribute)

See `EXCLUDE.txt`. In short: `cyt.sqlite3*`, `probe_history.sqlite3`, `gps_track.jsonl`, `settings.json`, `map_locations.json`, `ignored_ssids.json`, `wigle.env`, `wigle_cache/`, `kismet_logs/`, `.venv`, and any absolute home paths from a donor machine.

## Legal / safety

- Radio monitoring laws vary — know your jurisdiction.
- WiGLE ToS / EULA apply when enabled.
- SSID / WiGLE hits are **not** proof of identity or residence.


## Behavior notes (0.2.1)

- Alerts + history flags work in **all** modes; ignore/known remain the exclude.
- Ingest defaults: `--retention-seconds 0 --max-events 0` (no automatic wipe).
- Settings: Recent Hours/Minutes are **display-only** (do not change alert windows).
- Dedicated **Ignore list** page at `/ignore` (per-row Remove + Remove all).
- Menu: Ignore all currently seen + Ignore devices in Alerts.

## Version

Package stamp: see `VERSION` (`0.2.2-portable-20261211`). Core package version is also in `cyt-core/pyproject.toml`.
