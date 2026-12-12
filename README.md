# Catching My Tail

**Version:** 0.2.3

Installable packaging of **Chasing Your Tail** / **Catching My Tail** (`cyt` / `cyt_core`) plus the LAN UI on ports **80** and **3424**.

This tree is stripped of personal / runtime data: no observation DBs, probe history, GPS tracks, WiGLE secrets, map pins, ignore lists, Kismet logs, or host home paths baked as required defaults.

## What you get

| Path | Purpose |
|------|---------|
| `ui/` | LAN UI (`app.py` + static + `bin/cyt-netctl`) |
| `cyt-core/` | `chasing-your-tail-core` Python package (`cyt` CLI) |
| `systemd/*.service.in` | Unit templates (placeholders) |
| `kismet/kismet_site.conf.in` | Dual-radio Kismet site template |
| `sudoers/cyt-ui.sudoers.in` | Passwordless mode-switch + client Wi‑Fi helper |
| `examples/*.example` | Empty starter configs (not secrets) |
| `install.sh` | Copies tree, creates venv, renders units |

## Highlights in 0.2.3

- Joinable Wi‑Fi on the **client** radio (never capture/monitor): scan, Connect, SSID→mode map, auto-join/auto-switch
- LAN hostname / mDNS default **CYT** → `http://CYT.local/` (on a mobile hotspot use `CYT.local`, not bare `cyt`)
- UI on **:80** and **:3424** (3424 kept for port-forward)
- Seen in period page (MACs + probe/requested SSIDs)
- SSID means probe/requested names everywhere (not AP beacons)
- Devices Regularly Seen + focused History; 6-month last-seen purge (ignores never auto-cleared)

## Dependencies

**OS packages (Debian/Raspberry Pi OS typical):**

```bash
sudo apt update
sudo apt install -y python3 python3-venv python3-pip rsync \
  kismet wireless-tools iw network-manager avahi-daemon gpsd gpsd-clients
```

- **Kismet** — capture (monitor radio). Join the install user to group `kismet`.
- **NetworkManager + avahi-daemon** — joinable Wi‑Fi + `CYT.local` mDNS.
- **Python ≥ 3.10** — UI + `cyt` CLI.
- **gpsd** (optional) — USB GPS for MOBILE multi-location miles.
- **WiGLE API** (optional) — SSID map lookups; https://wigle.net/account

## Dual-radio notes

Run **LAN/wifi client** and **monitor capture** on separate radios.

1. Leave your onboard/client iface alone for SSH / LAN UI access.
2. Put a USB Atheros/ath9k (or other monitor-capable) adapter on a dedicated iface (often `wlan1`).
3. Point Kismet at that iface only via `kismet_site.conf`.
4. Never feed Kismet your only client iface if you need remote access while capturing.

`install.sh --kismet-source wlan1` sets the placeholder; change if your monitor iface differs.

## Quick install

```bash
tar xzf catching-my-tail-0.2.3.tar.gz
cd catching-my-tail
chmod +x install.sh
./install.sh --prefix "$HOME/cyt" --observer my-pi --kismet-source wlan1 --enable-boot-ui
```

After install:

```bash
sudo systemctl start cyt-ui cyt-serve
# Open http://CYT.local/ or http://<pi-ip>/ (also :3424) → pick HOME / MOBILE / TRAVEL
```

## Systemd templates

| Unit | Role | Boot default (recommended) |
|------|------|----------------------------|
| `cyt-ui` | LAN UI `:80` + `:3424` | enable |
| `cyt-serve` | Core dashboard `127.0.0.1:8765` | enable |
| `kismet-cyt` | Kismet capture | **disabled** until a mode is chosen |
| `cyt-ingest` | Follow `*.kismet` → SQLite | **disabled** until a mode is chosen |

## Placeholders

`__CYT_HOME__`, `__CYT_USER__`, `__CYT_GROUP__`, `__CYT_OBSERVER__`, `__KISMET_SOURCE__`, `__KISMET_LOG_DIR__`, `__CYT_UI_PORT__`, `__USER_HOME__` — rendered by `install.sh`.

## License

See `cyt-core/` for core package licensing.
