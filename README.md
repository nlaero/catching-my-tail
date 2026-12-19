# Catching My Tail

**Version:** 0.2.5  
**Build:** Nate's Mod (sticky title: *Catching Your Tail -Nate's Mod*)

Installable packaging of **Chasing Your Tail** / **Catching My Tail** (`cyt` / `cyt_core`) plus the LAN UI on ports **80** and **3424**.

This tree is stripped of personal / runtime data: no observation DBs, probe history, GPS tracks, WiGLE secrets, map pins, ignore lists, home alert digests, tags, survey cases, Kismet logs, or host home paths baked as required defaults.

## What you get

| Path | Purpose |
|------|---------|
| `ui/` | LAN UI (`app.py` + static + `bin/cyt-netctl`) |
| `cyt-core/` | `chasing-your-tail-core` Python package (`cyt` CLI) |
| `systemd/*.service.in` | Unit templates (placeholders) |
| `kismet/kismet_site.conf.in` | Dual-radio Kismet site template (tri-band + optional gpsd) |
| `sudoers/cyt-ui.sudoers.in` | Passwordless mode-switch + client Wi‑Fi helper |
| `examples/*.example` | Empty starter configs (not secrets) |
| `install.sh` | Copies tree, creates venv, renders units |

## Highlights in 0.2.5 (Nate's Mod)

Carries the 0.2.4 Nate's Mod UI, plus capture-band labels and tri-band / GPS ops:

- Sticky header brand: **Catching Your Tail -Nate's Mod**
- HOME background digests (same-day multi-visit + multi-day/week) + Check alerts now; Clear Alerts
- Tags page + immediate tagged Alerts (sticky until Clear Alerts)
- Live Capture tabs: Live Activity / Alerts / Lingerers
- Live Activity: soft presence rules, ignore-list hidden, ≥3 obs in lookback
- Lingerers: hard ≥100 window observations (HOME/TRAVEL)
- Ignore list respected on Live Activity / Alerts / Lingerers
- **Capture-band labels** on device rows: `2.4 GHz`, `5 GHz`, `6 GHz`, multi-band joined with ` · `, or `band unknown` when frequency cannot be resolved. Shown on Live Activity, Alerts, Lingerers, Recent, Regularly Seen, Seen in period, Site Survey, Probe history, History, Tags, and Ignore/known. Filters and counts unchanged.
- Settings / hardware hints name MediaTek **MT7921** (`mt7921u`) USB capture radios
- USB GPS prefers `/dev/serial/by-id/…`. When **gpsd** is listening, the UI polls gpsd and does not open the tty (gpsd is the single serial owner). Browser GPS does not enter the hardware track.
- Joinable Wi‑Fi + LAN hostname / mDNS (**CYT** → `http://CYT.local/`)
- UI on **:80** and **:3424**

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
- **gpsd** (recommended for USB GPS) — leave the receiver to gpsd; enable `gpsd.socket` / `gpsd.service`. Point gpsd `DEVICES` at the by-id path when udev provides one. UI falls back to direct NMEA only if gpsd is not listening.
- **WiGLE API** (optional) — SSID map lookups; https://wigle.net/account

## Dual-radio notes

Run **LAN/wifi client** and **monitor capture** on separate radios.

1. Leave your onboard/client iface alone for SSH / LAN UI access.
2. Put a USB monitor-capable adapter on a dedicated iface (often `wlan1`). MediaTek MT7921 (`mt7921u`) is a known tri-band capture radio (2.4 / 5 / 6 GHz).
3. Point Kismet at that iface only via `kismet_site.conf`. The packaged template hops 2.4, 5, and 6 GHz. Drop `band5ghz` / `band6ghz` if the adapter cannot use those bands.
4. Never feed Kismet your only client iface if you need remote access while capturing.

`install.sh --kismet-source wlan1` sets the placeholder; change if your monitor iface differs.

### USB GPS + gpsd (ops)

1. Plug the USB GPS. Prefer the `/dev/serial/by-id/…` node over `ttyACM*` / `ttyUSB*`.
2. Configure `/etc/default/gpsd`: `DEVICES` = that by-id path, `GPSD_OPTIONS="-n"`, `USBAUTO="false"`. Enable `gpsd.socket` and `gpsd.service`.
3. In Kismet site conf, `gps=gpsd:host=localhost,port=2947,name=usb-gps` (template default). Do not also open the same tty from Kismet or the UI while gpsd holds it.
4. UI Settings → hardware GPS should show a fix once gpsd has a 3D lock.

## Quick install

```bash
tar xzf catching-my-tail-0.2.5-NatesMod.tar.gz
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

## Modes (summary)

- **HOME** — background digests for recurrence; Live Activity is presence (≥3 obs); baseline via Ignore
- **MOBILE** — shorter window; optional GPS multi-location miles
- **TRAVEL** — disposable session; Clear trip data
- **SITE_SURVEY** — case/site capture workflow

## License

See `cyt-core/LICENSE` for the core package terms.
