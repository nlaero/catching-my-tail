"""Persisted map search locations for CYT UI (home + travel stay).

HOME → home address (prompt once, keep until changed)
TRAVEL → trip stay address (cleared with CLEAR TRAVEL)
MOBILE → browser GPS preferred (no server-side address required)

Geocoding uses Nominatim (OpenStreetMap) with a proper User-Agent.
"""
from __future__ import annotations

import json
import math
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent
LOCATIONS_PATH = Path(os.environ.get("CYT_MAP_LOCATIONS", str(ROOT / "map_locations.json")))
DISPLAY_TZ = ZoneInfo("America/New_York")
DEFAULT_RADIUS_MILES = 50.0
DEFAULT_LOOKBACK_DAYS = 365
GEOCODE_UA = "CatchingMyTail-cyt-ui/1.0 (local; contact: cyt-operator)"


def _load() -> dict:
    try:
        data = json.loads(LOCATIONS_PATH.read_text())
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def _save(data: dict) -> None:
    tmp = LOCATIONS_PATH.with_suffix(LOCATIONS_PATH.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")
    os.chmod(tmp, 0o600)
    tmp.replace(LOCATIONS_PATH)


def miles_bbox(lat: float, lon: float, radius_miles: float = DEFAULT_RADIUS_MILES) -> dict[str, float]:
    """Approximate lat/lon box for a radius in miles (good enough for WiGLE bounds)."""
    lat = float(lat)
    lon = float(lon)
    r = float(radius_miles)
    if r <= 0 or r > 500:
        raise ValueError("radius_miles must be between 0 and 500")
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError("lat/lon out of range")
    # 1 deg lat ≈ 69.0 miles; lon shrinks by cos(lat)
    dlat = r / 69.0
    cos_lat = math.cos(math.radians(lat))
    dlon = r / (69.0 * max(0.01, abs(cos_lat)))
    return {
        "lat": lat,
        "lon": lon,
        "radius_miles": r,
        "latrange1": max(-90.0, lat - dlat),
        "latrange2": min(90.0, lat + dlat),
        "longrange1": max(-180.0, lon - dlon),
        "longrange2": min(180.0, lon + dlon),
    }


def default_date_range_et(now: datetime | None = None) -> dict[str, str]:
    """Last 1 year ending now, calendar dates in America/New_York."""
    now_et = (now or datetime.now(tz=DISPLAY_TZ)).astimezone(DISPLAY_TZ)
    end = now_et.date()
    start = (now_et - timedelta(days=DEFAULT_LOOKBACK_DAYS)).date()
    return {
        "timezone": "America/New_York",
        "from": start.isoformat(),
        "to": end.isoformat(),
        "lookback_days": DEFAULT_LOOKBACK_DAYS,
    }


def get_home() -> dict | None:
    home = _load().get("home")
    return dict(home) if isinstance(home, dict) and home.get("lat") is not None else None


def get_travel() -> dict | None:
    travel = _load().get("travel")
    return dict(travel) if isinstance(travel, dict) and travel.get("lat") is not None else None


def clear_travel_location() -> dict:
    data = _load()
    had = bool(data.get("travel"))
    data["travel"] = None
    _save(data)
    return {"cleared": had, "travel": None}


def geocode_address(address: str) -> dict[str, Any]:
    address = str(address or "").strip()
    if not address:
        raise ValueError("address is required")
    if len(address) > 300:
        raise ValueError("address too long")
    query = urllib.parse.urlencode({"q": address, "format": "json", "limit": "1"})
    url = f"https://nominatim.openstreetmap.org/search?{query}"
    req = urllib.request.Request(
        url,
        headers={"User-Agent": GEOCODE_UA, "Accept": "application/json"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            raw = json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"Geocoder HTTP {exc.code}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Geocoder network error: {exc}") from exc
    if not isinstance(raw, list) or not raw:
        raise ValueError(f"Could not geocode address: {address!r}")
    hit = raw[0]
    try:
        lat = float(hit["lat"])
        lon = float(hit["lon"])
    except (KeyError, TypeError, ValueError) as exc:
        raise RuntimeError("Geocoder returned invalid coordinates") from exc
    return {
        "address": address,
        "display_name": hit.get("display_name") or address,
        "lat": lat,
        "lon": lon,
        "geocoder": "nominatim",
        "updated_at": time.time(),
    }


def set_home(address: str) -> dict:
    place = geocode_address(address)
    data = _load()
    data["home"] = place
    _save(data)
    return place


def set_travel(address: str, *, session: str | None = None) -> dict:
    place = geocode_address(address)
    place["session"] = session
    data = _load()
    data["travel"] = place
    _save(data)
    return place


def location_defaults(*, mode: str | None, travel_session: str | None = None) -> dict[str, Any]:
    """Resolve mode-aware default center + date range (fields remain editable in UI)."""
    mid = (mode or "").upper() or None
    dates = default_date_range_et()
    home = get_home()
    travel = get_travel()
    out: dict[str, Any] = {
        "mode": mid,
        "timezone": "America/New_York",
        "default_radius_miles": DEFAULT_RADIUS_MILES,
        "default_dates": dates,
        "home": home,
        "travel": travel,
        "needs_home": False,
        "needs_travel": False,
        "center_source": None,
        "center": None,
        "bbox": None,
        "hint": "",
    }

    if mid == "HOME":
        if home:
            out["center_source"] = "home"
            out["center"] = {"lat": home["lat"], "lon": home["lon"], "label": home.get("display_name") or home.get("address")}
            out["bbox"] = miles_bbox(home["lat"], home["lon"], DEFAULT_RADIUS_MILES)
            out["hint"] = "HOME mode defaults to your saved home address (~50 mi, last 1 year ET)."
        else:
            out["needs_home"] = True
            out["hint"] = "HOME mode: save a home address once to default the ~50 mi search area."
    elif mid == "TRAVEL":
        if travel:
            out["center_source"] = "travel"
            out["center"] = {
                "lat": travel["lat"],
                "lon": travel["lon"],
                "label": travel.get("display_name") or travel.get("address"),
            }
            out["bbox"] = miles_bbox(travel["lat"], travel["lon"], DEFAULT_RADIUS_MILES)
            out["hint"] = "TRAVEL mode defaults to your saved stay location (~50 mi, last 1 year ET)."
        else:
            out["needs_travel"] = True
            out["hint"] = "TRAVEL mode: enter this stay’s address for the default ~50 mi area (cleared with Clear trip data)."
    elif mid == "MOBILE":
        out["center_source"] = "gps"
        out["hint"] = "MOBILE mode defaults to browser GPS (~50 mi, last 1 year ET). Allow location when prompted."
    else:
        out["hint"] = "Pick a mode on the main UI. Defaults: ~50 mi around location + last 1 year (America/New_York)."
        # Soft fallback: home if known
        if home:
            out["center_source"] = "home"
            out["center"] = {"lat": home["lat"], "lon": home["lon"], "label": home.get("display_name") or home.get("address")}
            out["bbox"] = miles_bbox(home["lat"], home["lon"], DEFAULT_RADIUS_MILES)

    out["travel_session"] = travel_session
    out["locations_path"] = str(LOCATIONS_PATH)
    return out
