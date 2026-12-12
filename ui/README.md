# CYT UI

LAN UI for Catching My Tail. Listens on port **80** and **3424** when installed with the packaged unit (3424 kept for port-forward). Hostname/mDNS default **CYT** → `http://CYT.local/`.

On a mobile hotspot use `http://CYT.local` (not bare `cyt`) or the Pi DHCP IP shown in Settings → Hostname.

**Boot:** `cyt-ui` + `cyt-serve` enabled. `kismet-cyt` + `cyt-ingest` disabled until a mode is selected (or resumed from `settings.json`).

**Modes:** HOME / MOBILE / TRAVEL.

### WiGLE credentials (optional)

```bash
cp ui/wigle.env.example ui/wigle.env
# edit: WIGLE_API_NAME=…  WIGLE_API_TOKEN=…
chmod 600 ui/wigle.env
sudo systemctl restart cyt-ui
curl -s http://127.0.0.1:3424/api/wigle/status
```

Cache dir: `$CYT_HOME/wigle_cache/` (env-overridable).
