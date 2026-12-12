"""WiGLE public DB client for SSID location mapping (CYT UI).

Auth: HTTP Basic with API Name + API Token from https://wigle.net/account
(login required). Env vars — prefer these (never invent values):

  WIGLE_API_NAME
  WIGLE_API_TOKEN

Optional legacy (base64 of "name:token", same as Authorization Basic payload):

  WIGLE_ENCODED_TOKEN

Optional file (KEY=value lines), loaded if present:

  $CYT_HOME/ui/wigle.env (or WIGLE_ENV_FILE)

Respect WiGLE ToS / daily throttling (429). Results are cached under
$WIGLE_CACHE_DIR (default: $CYT_HOME/wigle_cache). An SSID match is not proof of residence or identity.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

_UI_ROOT = Path(__file__).resolve().parent
_CYT_HOME = Path(os.environ.get("CYT_HOME", str(_UI_ROOT.parent)))
CACHE_DIR = Path(os.environ.get("WIGLE_CACHE_DIR", str(_CYT_HOME / "wigle_cache")))
ENV_FILE = Path(os.environ.get("WIGLE_ENV_FILE", str(_UI_ROOT / "wigle.env")))
API_SEARCH = "https://api.wigle.net/api/v2/network/search"
USER_AGENT = "CatchingMyTail-cyt-ui/1.0 (personal; non-commercial)"
RESULTS_PER_PAGE = 100
MAX_PAGES = 40  # hard cap — avoid runaway quota use
MIN_REQUEST_GAP_SEC = 1.25
DEFAULT_CACHE_TTL_SEC = 6 * 60 * 60  # 6 hours
DISPLAY_TZ = ZoneInfo("America/New_York")

_last_request_at = 0.0
_progress_lock = threading.Lock()
_progress: dict[str, Any] = {
    "active": False,
    "ssid": None,
    "phase": "idle",
    "message": "Idle",
    "page": 0,
    "pages_est": None,
    "total_results": None,
    "rows_so_far": 0,
    "started_at": None,
    "updated_at": None,
}


def _set_progress(**fields: Any) -> None:
    with _progress_lock:
        _progress.update(fields)
        _progress["updated_at"] = time.time()


def search_progress() -> dict[str, Any]:
    with _progress_lock:
        return dict(_progress)


def _parse_env_file(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        text = path.read_text()
    except OSError:
        return out
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip("'").strip('"')
        if key:
            out[key] = value
    return out


def load_credentials() -> dict[str, Any]:
    """Resolve WiGLE Basic auth credentials without printing secrets."""
    file_vals = _parse_env_file(ENV_FILE) if ENV_FILE.exists() else {}

    def pick(name: str) -> str | None:
        for source in (os.environ.get(name), file_vals.get(name)):
            if source and str(source).strip():
                return str(source).strip()
        return None

    name = pick("WIGLE_API_NAME")
    token = pick("WIGLE_API_TOKEN")
    encoded = pick("WIGLE_ENCODED_TOKEN")

    if name and token:
        raw = f"{name}:{token}".encode()
        return {
            "ok": True,
            "source": "name_token",
            "basic_b64": base64.b64encode(raw).decode("ascii"),
            "api_name_set": True,
            "api_token_set": True,
            "encoded_set": False,
        }

    if encoded:
        # Accept raw base64 or accidental "Basic xxx"
        enc = encoded
        if enc.lower().startswith("basic "):
            enc = enc.split(None, 1)[1].strip()
        try:
            base64.b64decode(enc, validate=True)
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": False,
                "error": "invalid_encoded_token",
                "message": f"WIGLE_ENCODED_TOKEN is not valid base64: {exc}",
                "env_vars": ["WIGLE_API_NAME", "WIGLE_API_TOKEN", "WIGLE_ENCODED_TOKEN"],
                "env_file": str(ENV_FILE),
            }
        return {
            "ok": True,
            "source": "encoded_token",
            "basic_b64": enc,
            "api_name_set": False,
            "api_token_set": False,
            "encoded_set": True,
        }

    return {
        "ok": False,
        "error": "missing_credentials",
        "message": (
            "WiGLE API credentials not configured. Create a free account at wigle.net, "
            "open https://wigle.net/account, copy API Name + API Token, then set env vars "
            "WIGLE_API_NAME and WIGLE_API_TOKEN (or write them to "
            f"{ENV_FILE}) and restart cyt-ui. Login is required for API access."
        ),
        "env_vars": ["WIGLE_API_NAME", "WIGLE_API_TOKEN"],
        "optional_env_vars": ["WIGLE_ENCODED_TOKEN"],
        "env_file": str(ENV_FILE),
        "account_url": "https://wigle.net/account",
        "tos_url": "https://wigle.net/eula.html",
        "api_docs": "https://api.wigle.net/",
    }


def _mask_secret(value: str | None, *, keep: int = 2) -> str | None:
    if not value:
        return None
    text = str(value)
    if len(text) <= keep * 2:
        return "•" * len(text)
    return f"{text[:keep]}{'•' * max(4, len(text) - keep * 2)}{text[-keep:]}"


def credential_status() -> dict[str, Any]:
    creds = load_credentials()
    file_vals = _parse_env_file(ENV_FILE) if ENV_FILE.exists() else {}
    api_name = (
        os.environ.get("WIGLE_API_NAME")
        or file_vals.get("WIGLE_API_NAME")
        or ""
    ).strip() or None
    token_set = bool(
        (os.environ.get("WIGLE_API_TOKEN") or file_vals.get("WIGLE_API_TOKEN") or "").strip()
        or (os.environ.get("WIGLE_ENCODED_TOKEN") or file_vals.get("WIGLE_ENCODED_TOKEN") or "").strip()
    )
    return {
        "configured": bool(creds.get("ok")),
        "source": creds.get("source"),
        "error": creds.get("error"),
        "message": creds.get("message"),
        "api_name": api_name,
        "api_name_masked": _mask_secret(api_name, keep=3) if api_name else None,
        "api_token_set": token_set,
        "api_token_masked": "••••••••" if token_set else None,
        "env_vars": creds.get("env_vars") or ["WIGLE_API_NAME", "WIGLE_API_TOKEN"],
        "optional_env_vars": creds.get("optional_env_vars") or ["WIGLE_ENCODED_TOKEN"],
        "env_file": str(ENV_FILE),
        "env_file_exists": ENV_FILE.exists(),
        "cache_dir": str(CACHE_DIR),
        "account_url": "https://wigle.net/account",
        "tos_url": "https://wigle.net/eula.html",
        "api_docs": "https://api.wigle.net/",
        "note": (
            "WiGLE requires a logged-in account for API Name/Token. "
            "Daily query throttling applies (HTTP 429). Non-commercial personal use only "
            "unless you have a commercial license. An SSID location is not proof of identity."
        ),
    }


def save_credentials(*, api_name: str, api_token: str | None = None) -> dict[str, Any]:
    """Write WIGLE_API_NAME / WIGLE_API_TOKEN to wigle.env (mode 0600). Never log secrets."""
    name = str(api_name or "").strip()
    if not name:
        raise ValueError("API name is required")
    file_vals = _parse_env_file(ENV_FILE) if ENV_FILE.exists() else {}
    token = str(api_token).strip() if api_token is not None else ""
    if not token:
        # Keep existing token if caller only updates name
        token = (file_vals.get("WIGLE_API_TOKEN") or os.environ.get("WIGLE_API_TOKEN") or "").strip()
    if not token:
        raise ValueError("API token is required (leave blank only when a token is already saved)")

    lines = [
        "# WiGLE API credentials for CYT SSID map — written by cyt-ui Settings",
        "# https://wigle.net/account",
        f"WIGLE_API_NAME={name}",
        f"WIGLE_API_TOKEN={token}",
        "",
    ]
    ENV_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = ENV_FILE.with_suffix(ENV_FILE.suffix + ".tmp")
    tmp.write_text("\n".join(lines), encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(ENV_FILE)
    try:
        os.chmod(ENV_FILE, 0o600)
    except OSError:
        pass
    # Refresh process env so subsequent calls in this process see new values
    os.environ["WIGLE_API_NAME"] = name
    os.environ["WIGLE_API_TOKEN"] = token
    os.environ.pop("WIGLE_ENCODED_TOKEN", None)
    return credential_status()


def test_credentials() -> dict[str, Any]:
    """Lightweight authenticated call; never returns the token."""
    creds = load_credentials()
    if not creds.get("ok"):
        return {
            "ok": False,
            "error": creds.get("error") or "missing_credentials",
            "message": creds.get("message") or "WiGLE credentials not configured",
            "status": credential_status(),
        }
    url = "https://api.wigle.net/api/v2/profile/user"
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
            "Authorization": f"Basic {creds['basic_b64']}",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            data = json.loads(body) if body else {}
            user = None
            if isinstance(data, dict):
                user = (
                    (data.get("user") or data.get("userid") or data.get("username"))
                    if data.get("success") is not False
                    else None
                )
                if user is None and data.get("success"):
                    user = data.get("user") or "authenticated"
            return {
                "ok": True,
                "message": "WiGLE authentication succeeded",
                "user": user,
                "http_status": getattr(resp, "status", 200),
                "status": credential_status(),
            }
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:240]
        return {
            "ok": False,
            "error": "http_error",
            "message": f"WiGLE HTTP {exc.code}: {detail or exc.reason}",
            "http_status": exc.code,
            "status": credential_status(),
        }
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
        return {
            "ok": False,
            "error": "network_error",
            "message": str(exc),
            "status": credential_status(),
        }


def _cache_key(
    ssid: str,
    date_from: str | None,
    date_to: str | None,
    bbox: dict | None = None,
) -> str:
    box = None
    if bbox:
        box = {
            "latrange1": round(float(bbox["latrange1"]), 5),
            "latrange2": round(float(bbox["latrange2"]), 5),
            "longrange1": round(float(bbox["longrange1"]), 5),
            "longrange2": round(float(bbox["longrange2"]), 5),
        }
    blob = json.dumps(
        {"ssid": ssid, "from": date_from or "", "to": date_to or "", "bbox": box},
        sort_keys=True,
        separators=(",", ":"),
    )
    digest = hashlib.sha256(blob.encode()).hexdigest()[:24]
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", ssid)[:48] or "ssid"
    return f"{safe}-{digest}.json"


def _read_cache(path: Path, ttl_sec: float) -> dict | None:
    try:
        data = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return None
    fetched = float(data.get("fetched_at") or 0)
    if fetched and (time.time() - fetched) > ttl_sec:
        return None
    return data


def _write_cache(path: Path, payload: dict) -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")
    os.chmod(tmp, 0o600)
    tmp.replace(path)
    try:
        os.chmod(CACHE_DIR, 0o700)
    except OSError:
        pass


def _parse_day(value: str | None, *, end: bool = False) -> datetime | None:
    """Parse a calendar day as America/New_York local, return UTC-aware datetime."""
    if not value:
        return None
    text = str(value).strip()
    if not text:
        return None
    # Accept YYYY-MM-DD or YYYYMMDD
    if re.fullmatch(r"\d{8}", text):
        text = f"{text[:4]}-{text[4:6]}-{text[6:8]}"
    try:
        naive = datetime.strptime(text, "%Y-%m-%d")
    except ValueError as exc:
        raise ValueError(f"date must be YYYY-MM-DD (got {value!r})") from exc
    if end:
        local = naive.replace(hour=23, minute=59, second=59, tzinfo=DISPLAY_TZ)
    else:
        local = naive.replace(hour=0, minute=0, second=0, tzinfo=DISPLAY_TZ)
    return local.astimezone(timezone.utc)


def _parse_wigle_time(value: Any) -> datetime | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    # WiGLE often returns "2020-01-01T00:00:00.000Z" or with space / millis
    text = text.replace("Z", "+00:00")
    if " " in text and "T" not in text:
        text = text.replace(" ", "T", 1)
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        for fmt in ("%Y-%m-%dT%H:%M:%S.%f%z", "%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%d"):
            try:
                dt = datetime.strptime(text, fmt)
                break
            except ValueError:
                dt = None
        if dt is None:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _in_date_range(row: dict, start: datetime | None, end: datetime | None) -> bool:
    if start is None and end is None:
        return True
    # Prefer overlap of [firsttime, lasttime] with [start, end]
    first = _parse_wigle_time(row.get("firsttime"))
    last = _parse_wigle_time(row.get("lasttime")) or first
    first = first or last
    if first is None and last is None:
        return False
    span_start = first or last
    span_end = last or first
    assert span_start is not None and span_end is not None
    if start and span_end < start:
        return False
    if end and span_start > end:
        return False
    return True


def _throttle() -> None:
    global _last_request_at
    now = time.time()
    wait = MIN_REQUEST_GAP_SEC - (now - _last_request_at)
    if wait > 0:
        time.sleep(wait)
    _last_request_at = time.time()


def _api_get(creds: dict, params: dict) -> dict:
    query = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None and v != ""})
    url = f"{API_SEARCH}?{query}"
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Basic {creds['basic_b64']}",
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        },
        method="GET",
    )
    _throttle()
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            body = resp.read()
            status = resp.status
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        if exc.code == 401:
            raise PermissionError(
                "WiGLE authentication failed (401). Check WIGLE_API_NAME / WIGLE_API_TOKEN "
                "from https://wigle.net/account (login required)."
            ) from exc
        if exc.code == 403:
            raise PermissionError(
                "WiGLE returned 403 (forbidden / commercial restriction). See https://wigle.net/eula.html"
            ) from exc
        if exc.code == 429:
            raise RuntimeError(
                "WiGLE rate limit hit (429). Wait and retry later; daily quota is based on "
                "account history/participation. Cached results still work when available."
            ) from exc
        raise RuntimeError(f"WiGLE HTTP {exc.code}: {raw[:400]}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"WiGLE network error: {exc}") from exc

    if status != 200:
        raise RuntimeError(f"WiGLE unexpected status {status}")
    try:
        data = json.loads(body.decode("utf-8"))
    except json.JSONDecodeError as exc:
        raise RuntimeError("WiGLE returned non-JSON body") from exc
    if not isinstance(data, dict):
        raise RuntimeError("WiGLE returned unexpected JSON")
    if data.get("success") is False:
        raise RuntimeError(data.get("message") or data.get("error") or "WiGLE search failed")
    return data


def _normalize_pin(row: dict) -> dict | None:
    try:
        lat = float(row.get("trilat"))
        lon = float(row.get("trilong"))
    except (TypeError, ValueError):
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    if lat == 0.0 and lon == 0.0:
        return None
    return {
        "netid": row.get("netid"),
        "ssid": row.get("ssid"),
        "lat": lat,
        "lon": lon,
        "encryption": row.get("encryption"),
        "channel": row.get("channel"),
        "firsttime": row.get("firsttime"),
        "lasttime": row.get("lasttime"),
        "city": row.get("city"),
        "region": row.get("region"),
        "country": row.get("country"),
        "road": row.get("road"),
        "housenumber": row.get("housenumber"),
        "postal": row.get("postal"),
        "qos": row.get("qos"),
        "type": row.get("type"),
    }


def search_ssid(
    ssid: str,
    *,
    date_from: str | None = None,
    date_to: str | None = None,
    force: bool = False,
    cache_ttl_sec: float = DEFAULT_CACHE_TTL_SEC,
    lat: float | None = None,
    lon: float | None = None,
    radius_miles: float | None = None,
    latrange1: float | None = None,
    latrange2: float | None = None,
    longrange1: float | None = None,
    longrange2: float | None = None,
) -> dict[str, Any]:
    """Search WiGLE for an exact SSID and return map pins (cached).

    Optional geographic bounds shrink the query (preferred default ~50 mi box).
    Date strings are calendar days in America/New_York.
    """
    from map_locations import miles_bbox  # local import avoids cycle at module load

    ssid = str(ssid or "").strip()
    if not ssid:
        raise ValueError("ssid is required")
    if len(ssid) > 32:
        raise ValueError("ssid too long (max 32)")

    start = _parse_day(date_from, end=False)
    end = _parse_day(date_to, end=True)
    if start and end and start > end:
        raise ValueError("date_from must be on or before date_to")

    # Normalize displayed dates back to ET calendar days
    date_from_norm = start.astimezone(DISPLAY_TZ).date().isoformat() if start else None
    date_to_norm = end.astimezone(DISPLAY_TZ).date().isoformat() if end else None

    bbox = None
    if lat is not None and lon is not None:
        bbox = miles_bbox(float(lat), float(lon), float(radius_miles or 50.0))
    elif None not in (latrange1, latrange2, longrange1, longrange2):
        bbox = {
            "latrange1": float(latrange1),
            "latrange2": float(latrange2),
            "longrange1": float(longrange1),
            "longrange2": float(longrange2),
            "radius_miles": radius_miles,
            "lat": None,
            "lon": None,
        }

    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_path = CACHE_DIR / _cache_key(ssid, date_from_norm, date_to_norm, bbox)
    if not force:
        cached = _read_cache(cache_path, cache_ttl_sec)
        if cached is not None:
            cached = dict(cached)
            cached["cached"] = True
            cached["cache_path"] = str(cache_path)
            _set_progress(
                active=False,
                ssid=ssid,
                phase="cache_hit",
                message=f"Loaded cached results for “{ssid}”",
                page=cached.get("pages_fetched") or 0,
                pages_est=cached.get("pages_fetched") or 0,
                total_results=cached.get("total_results"),
                rows_so_far=cached.get("result_count") or 0,
                started_at=None,
            )
            return cached

    creds = load_credentials()
    if not creds.get("ok"):
        return {
            "ok": False,
            "ssid": ssid,
            "date_from": date_from_norm,
            "date_to": date_to_norm,
            "pins": [],
            "total_results": 0,
            "result_count": 0,
            "pages_fetched": 0,
            "cached": False,
            "credentials": credential_status(),
            "error": creds.get("error"),
            "error_kind": "missing_credentials",
            "message": creds.get("message"),
        }

    started = time.time()
    _set_progress(
        active=True,
        ssid=ssid,
        phase="starting",
        message=f"Starting WiGLE search for “{ssid}”…",
        page=0,
        pages_est=None,
        total_results=None,
        rows_so_far=0,
        started_at=started,
    )

    raw_rows: list[dict] = []
    pages = 0
    search_after = None
    total_results = None
    truncated = False

    try:
        while pages < MAX_PAGES:
            params = {
                "ssid": ssid,
                "onlymine": "false",
                "freenet": "false",
                "paynet": "false",
                "resultsPerPage": str(RESULTS_PER_PAGE),
            }
            if bbox:
                params["latrange1"] = f"{bbox['latrange1']:.6f}"
                params["latrange2"] = f"{bbox['latrange2']:.6f}"
                params["longrange1"] = f"{bbox['longrange1']:.6f}"
                params["longrange2"] = f"{bbox['longrange2']:.6f}"
                params["variance"] = "0.01"
            # Server-side "updated since" lower bound (WiGLE lastupdt) when we have a start day.
            if start:
                params["lastupdt"] = start.strftime("%Y%m%d%H%M%S")
            if search_after:
                params["searchAfter"] = search_after

            pages_est = None
            if total_results is not None and total_results > 0:
                pages_est = min(MAX_PAGES, max(1, (total_results + RESULTS_PER_PAGE - 1) // RESULTS_PER_PAGE))
            _set_progress(
                active=True,
                ssid=ssid,
                phase="fetching",
                message=(
                    f"Fetching WiGLE page {pages + 1}"
                    + (f" of ~{pages_est}" if pages_est else "")
                    + f" for “{ssid}”…"
                ),
                page=pages,
                pages_est=pages_est,
                total_results=total_results,
                rows_so_far=len(raw_rows),
                started_at=started,
            )

            page = _api_get(creds, params)
            pages += 1
            if total_results is None:
                try:
                    total_results = int(page.get("totalResults") or 0)
                except (TypeError, ValueError):
                    total_results = 0
            batch = page.get("results") or []
            if not isinstance(batch, list):
                batch = []
            raw_rows.extend(r for r in batch if isinstance(r, dict))
            pages_est = min(MAX_PAGES, max(1, (total_results + RESULTS_PER_PAGE - 1) // RESULTS_PER_PAGE)) if total_results else pages
            _set_progress(
                active=True,
                ssid=ssid,
                phase="fetching",
                message=(
                    f"Fetched page {pages}"
                    + (f" of ~{pages_est}" if pages_est else "")
                    + f" · {len(raw_rows)} row(s) so far"
                ),
                page=pages,
                pages_est=pages_est,
                total_results=total_results,
                rows_so_far=len(raw_rows),
                started_at=started,
            )
            search_after = page.get("searchAfter")
            if not search_after or not batch:
                break
            if len(batch) < RESULTS_PER_PAGE:
                break
        else:
            truncated = True

        _set_progress(
            active=True,
            ssid=ssid,
            phase="filtering",
            message=f"Filtering {len(raw_rows)} row(s) and building map pins…",
            page=pages,
            pages_est=pages,
            total_results=total_results,
            rows_so_far=len(raw_rows),
            started_at=started,
        )

        filtered = [r for r in raw_rows if _in_date_range(r, start, end)]
        pins = []
        seen = set()
        for row in filtered:
            pin = _normalize_pin(row)
            if not pin:
                continue
            key = (pin.get("netid"), pin["lat"], pin["lon"])
            if key in seen:
                continue
            seen.add(key)
            pins.append(pin)

        payload = {
            "ok": True,
            "ssid": ssid,
            "date_from": date_from_norm,
            "date_to": date_to_norm,
            "timezone": "America/New_York",
            "bbox": bbox,
            "fetched_at": time.time(),
            "cached": False,
            "cache_path": str(cache_path),
            "pages_fetched": pages,
            "raw_result_count": len(raw_rows),
            "total_results": total_results if total_results is not None else len(raw_rows),
            "result_count": len(pins),
            "truncated": truncated,
            "pins": pins,
            "disclaimer": (
                "Locations come from WiGLE's crowd-sourced public database. "
                "An SSID match is not unique and does not prove residence, ownership, or travel origin. "
                "Use is subject to the WiGLE EULA; personal non-commercial use only unless licensed."
            ),
            "rate_limit_note": (
                f"Requests paced ≥{MIN_REQUEST_GAP_SEC}s apart; max {MAX_PAGES} pages "
                f"({MAX_PAGES * RESULTS_PER_PAGE} rows) per query. Cache TTL {int(cache_ttl_sec)}s."
            ),
        }
        _write_cache(cache_path, payload)
        _set_progress(
            active=False,
            ssid=ssid,
            phase="done",
            message=(
                f"No results found for “{ssid}”"
                if not pins
                else f"Done — {len(pins)} pin(s) for “{ssid}”"
            ),
            page=pages,
            pages_est=pages,
            total_results=payload["total_results"],
            rows_so_far=len(pins),
            started_at=started,
        )
        return payload
    except Exception:
        pages_est_err = None
        if total_results:
            pages_est_err = min(MAX_PAGES, max(1, (total_results + RESULTS_PER_PAGE - 1) // RESULTS_PER_PAGE))
        _set_progress(
            active=False,
            ssid=ssid,
            phase="error",
            message="Search failed",
            page=pages,
            pages_est=pages_est_err,
            total_results=total_results,
            rows_so_far=len(raw_rows),
            started_at=started,
        )
        raise

