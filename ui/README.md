# CYT UI (:3424)

See Project docs `docs/cyt-ui-3424.md` and `docs/cyt-ssid-map.md`.

**Boot:** `cyt-ui` + `cyt-serve` enabled. `kismet-cyt` + `cyt-ingest` disabled until a mode is selected (or resumed from `settings.json`).

**Modes:** HOME / MOBILE / TRAVEL. Top **Operating Information** → bottom help.

**SSID map:** http://10.0.0.85:3424/map — WiGLE multi-pin map. Defaults: ~50 mi + last 1 year (ET), mode location (GPS/home/travel). Fields stay editable. Probe names are clickable.

### WiGLE credentials

```bash
# https://wigle.net/account  (login required)
cp /home/nlaero/cyt/ui/wigle.env.example /home/nlaero/cyt/ui/wigle.env
# edit: WIGLE_API_NAME=…  WIGLE_API_TOKEN=…
chmod 600 /home/nlaero/cyt/ui/wigle.env
sudo systemctl restart cyt-ui
curl -s http://127.0.0.1:3424/api/wigle/status
```

Optional: `WIGLE_ENCODED_TOKEN` (base64 of `name:token`). Cache: `/home/nlaero/cyt/wigle_cache/`.

```bash
sudo systemctl restart cyt-ui
curl -s http://127.0.0.1:3424/api/health
```
