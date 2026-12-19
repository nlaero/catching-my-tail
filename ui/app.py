#!/usr/bin/env python3
"""LAN-facing CYT UI on :3424 — wraps the same SQLite store as cyt-serve."""
from __future__ import annotations

import json
import os
import re
import select
import signal
import sqlite3
import subprocess
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

from cyt_core.model import Rules, address as normalize_mac
from cyt_core.store import Store

from band_lookup import (
    attach_band_detail,
    attach_bands,
    attach_bands_from_capture_logs,
    attach_bands_from_recent_capture,
)
from history import attach_history, attach_lifetime_stats, list_sessions
from oui import enrich_mac_fields, load_manuf, manuf_source
from probe_history import HISTORY_DB, list_probe_devices, probes_for_addresses, sync_from_cyt
from retention import (
    RETENTION_DAYS,
    retention_public_status,
    run_retention_purge,
)
from regularity import (
    entity_day_chart,
    entity_regularity_detail,
    list_regular_devices,
    normalize_kind,
)
from map_locations import (
    clear_travel_location,
    get_home,
    get_travel,
    location_defaults,
    set_home,
    set_travel,
)
from gps_track import (
    DEFAULT_GEO_MILES,
    TRACK_PATH,
    annotate_geo_alerts,
    clamp_geo_miles,
    latest_fix_coords,
    miles_to_meters,
    poll_and_record_hardware,
    report_mobile_geotagged,
    track_status,
)
from survey import (
    begin_scan as survey_begin_scan,
    compare_case as survey_compare_case,
    create_case as survey_create_case,
    create_site as survey_create_site,
    end_scan as survey_end_scan,
    force_idle as survey_force_idle,
    identifiers_for_sessions as survey_identifiers_for_sessions,
    select_case as survey_select_case,
    select_site as survey_select_site,
    survey_public,
    update_site_location as survey_update_site_location,
)
from wigle import (
    credential_status as wigle_credential_status,
    save_credentials as wigle_save_credentials,
    search_progress as wigle_search_progress,
    search_ssid as wigle_search_ssid,
    test_credentials as wigle_test_credentials,
)
from hardware import capture_adapter_status, hardware_status
from client_lan import (
    DEFAULT_HOSTNAME,
    ensure_hostname_from_settings,
    hostname_apply,
    hostname_status,
    last_auto_join,
    last_auto_switch,
    manual_mode_lock_status,
    maybe_auto_join,
    maybe_auto_switch_mode,
    normalize_hostname_settings,
    normalize_wifi_settings,
    note_manual_mode_choice,
    restore_manual_mode_lock,
    set_manual_mode_lock_persister,
    start_client_wifi_poller,
    wifi_connect,
    wifi_disconnect,
    wifi_enable_autoconnect,
    wifi_forget,
    wifi_saved,
    wifi_scan,
    wifi_status as client_wifi_status,
)
from seen_range import (
    default_range_bounds,
    format_local as format_range_local,
    list_seen_in_range,
    parse_local_dt,
)
from home_alerts import (
    default_store_path as home_alerts_store_path,
    manual_refresh_status,
    read_home_alerts,
    refresh_home_alerts,
    request_manual_refresh,
    start_home_alert_worker,
)
from tags import (
    add_tag,
    alert_rows_for_tagged_sightings,
    default_tags_path,
    list_tags,
    remove_tag,
)

# Live /api/overview: short TTL + single-flight so 5s polls don't stampede SQLite.
# HOME polls every 5s — keep TTL above that so warm hits dominate.
_OVERVIEW_TTL_SECONDS = 3.0
_OVERVIEW_TTL_HOME_SECONDS = 12.0
_overview_lock = threading.Lock()
_overview_cache: dict[str, dict] = {}
_probe_sync_lock = threading.Lock()
_probe_sync_at = 0.0
_probe_sync_result: dict | None = None
_PROBE_SYNC_INTERVAL_SECONDS = 30.0
_chrome_status_lock = threading.Lock()
_chrome_status_at = 0.0
_chrome_status_cache: dict | None = None
_CHROME_STATUS_TTL_SECONDS = 5.0


def clear_overview_cache() -> None:
    with _overview_lock:
        _overview_cache.clear()


def overview_ttl_for_mode(mode: str | None) -> float:
    return _OVERVIEW_TTL_HOME_SECONDS if (mode or "").upper() == "HOME" else _OVERVIEW_TTL_SECONDS


def throttled_probe_sync() -> dict:
    """Incremental probe sync — at most once per interval on the Live hot path."""
    global _probe_sync_at, _probe_sync_result
    now = time.time()
    with _probe_sync_lock:
        if _probe_sync_result is not None and (now - _probe_sync_at) < _PROBE_SYNC_INTERVAL_SECONDS:
            return dict(_probe_sync_result)
    result = sync_from_cyt(DB_PATH)
    with _probe_sync_lock:
        _probe_sync_at = time.time()
        _probe_sync_result = dict(result)
    return result


def cached_chrome_status() -> dict:
    """Briefly cache services/gps/wifi embedded in every overview payload."""
    global _chrome_status_at, _chrome_status_cache
    now = time.time()
    with _chrome_status_lock:
        if _chrome_status_cache is not None and (now - _chrome_status_at) < _CHROME_STATUS_TTL_SECONDS:
            return dict(_chrome_status_cache)
    payload = {
        "services": service_status(),
        "gps": gps_status(),
        "wifi": capture_adapter_status(),
    }
    with _chrome_status_lock:
        _chrome_status_at = time.time()
        _chrome_status_cache = dict(payload)
    return payload

ROOT = Path(__file__).resolve().parent
# Portable defaults: prefer env; otherwise CYT_HOME (parent of ui/) or ../ next to this tree.
CYT_HOME = Path(os.environ.get("CYT_HOME", str(ROOT.parent)))
DB_PATH = Path(os.environ.get("CYT_DB", str(CYT_HOME / "cyt.sqlite3")))
KISMET_LOG_DIR = Path(os.environ.get("KISMET_LOG_DIR", str(CYT_HOME / "kismet_logs")))
INGEST_UNIT = Path(os.environ.get("CYT_INGEST_UNIT", "/etc/systemd/system/cyt-ingest.service"))
HOME_ALERTS_PATH = Path(os.environ.get("CYT_HOME_ALERTS", str(home_alerts_store_path(CYT_HOME))))
TAGS_PATH = Path(os.environ.get("CYT_TAGS", str(default_tags_path(CYT_HOME))))


def maybe_run_retention(*, force: bool = False) -> dict:
    """Purge devices/logs last seen (or mtime) older than ~6 months. Never touches ignores."""
    try:
        result = run_retention_purge(
            cyt_db=DB_PATH,
            probe_history_db=HISTORY_DB,
            gps_track=TRACK_PATH,
            kismet_log_dir=KISMET_LOG_DIR,
            force=force,
        )
        if not result.get("skipped"):
            cyt = result.get("cyt") or {}
            probe = result.get("probe_history") or {}
            print(
                "retention_purge: "
                f"cyt_devices={cyt.get('purged_devices', 0)} cyt_rows={cyt.get('deleted_observations', 0)} "
                f"probe_devices={probe.get('purged_devices', 0)} "
                f"kismet_files={len((result.get('kismet_logs') or {}).get('deleted_files') or [])}",
                flush=True,
            )
        return result
    except Exception as exc:
        print(f"retention_purge failed: {exc}", flush=True)
        return {"ok": False, "error": str(exc)}
SETTINGS_PATH = Path(os.environ.get("CYT_SETTINGS", str(ROOT / "settings.json")))
IGNORED_SSIDS_PATH = Path(os.environ.get("CYT_IGNORED_SSIDS", str(ROOT / "ignored_ssids.json")))
STATIC = ROOT / "static"
HOST = os.environ.get("CYT_UI_HOST", "0.0.0.0")


def _parse_listen_ports() -> list[int]:
    """Primary UI on 3424 (port-forward friendly); also serve 80 for http://CYT."""
    raw = os.environ.get("CYT_UI_PORTS")
    if raw is None or not str(raw).strip():
        # Default: keep 3424 and add 80 when unset.
        primary = int(os.environ.get("CYT_UI_PORT", "3424"))
        extras = []
        if primary != 80 and os.environ.get("CYT_UI_ALSO_PORT80", "1").strip() not in {"0", "false", "no"}:
            extras.append(80)
        ports = [primary, *extras]
    else:
        ports = []
        for part in str(raw).split(","):
            part = part.strip()
            if not part:
                continue
            ports.append(int(part))
    # Dedupe, preserve order; 3424 first when present for logging clarity.
    seen: set[int] = set()
    ordered: list[int] = []
    for p in ports:
        if p not in seen:
            seen.add(p)
            ordered.append(p)
    if not ordered:
        ordered = [3424]
    return ordered


PORTS = _parse_listen_ports()
PORT = PORTS[0]
OBSERVER_DEFAULT = os.environ.get("CYT_OBSERVER", "cyt-pi")
SERVICES = ("kismet-cyt", "cyt-ingest", "cyt-serve", "cyt-ui")
SORT_OPTIONS = ("last_seen", "most_seen", "first_seen", "buckets")
MODE_OPTIONS = ("MOBILE", "HOME", "TRAVEL", "SITE_SURVEY")
DISPLAY_TZ = ZoneInfo("America/New_York")
CLEAR_TRAVEL_PHRASE = "CLEAR TRAVEL"
SHARED_LEGACY_SESSIONS = {"trip-001", "home", "mobile"}

# Tuned presets: analysis is always window-scoped against cyt.sqlite3.
MODES = {
    "MOBILE": {
        "label": "Mobile",
        "tab": "MOBILE",
        "window_seconds": 1500,       # 25 min
        "bucket_seconds": 300,        # 5 min
        "min_buckets": 3,
        "min_span_seconds": 600,      # 10 min
        "ssid_recurrence": True,
        "sort": "last_seen",
        "show_baseline": False,
        "show_clear_trip": False,
        "history": True,
        "blurb": (
            "On the move: ~25 min window with 5 min buckets for classic follow detection. "
            "Time-bucket alerts always fire; with a USB/gpsd hardware GPS track, devices seen at "
            "≥2 places ≥ multi-location miles apart (default 10, editable in menu) are boosted. "
            "Browser GPS is for the map only and does not arm that boost. "
            "Rows also flag identifiers seen on earlier days/sessions."
        ),
    },
    "HOME": {
        "label": "Home",
        "tab": "HOME",
        "window_seconds": 14400,      # 4 h
        "bucket_seconds": 900,        # 15 min
        "min_buckets": 4,
        "min_span_seconds": 3600,     # 1 h
        "ssid_recurrence": True,
        "sort": "last_seen",
        "show_baseline": True,
        "show_clear_trip": False,
        "history": True,
        "blurb": (
            "At home: 4 h alert window with higher thresholds so only new lingerers alert after you baseline. "
            "Use Ignore all currently seen once your usual devices settle, then watch for newcomers. "
            "History flags devices/SSIDs seen before this window / on prior trips."
        ),
    },
    "TRAVEL": {
        "label": "Travel",
        "tab": "TRAVEL",
        # Stationary nearby / room scan — not car-follow.
        "window_seconds": 2700,       # 45 min
        "bucket_seconds": 120,        # 2 min
        "min_buckets": 3,
        "min_span_seconds": 360,      # 6 min
        "ssid_recurrence": True,
        "sort": "most_seen",
        "show_baseline": True,
        "show_clear_trip": True,
        "history": True,
        "blurb": (
            "Hotel / Airbnb nearby scan: find what is around you (persistent transmitters, "
            "possible cameras), not multi-day follow detection. 45 min window, 2 min buckets, "
            "sorted by most seen. Non-ignored devices still alert and get history flags like other modes. "
            "Baseline the room, then Clear trip data when you leave."
        ),
    },
    "SITE_SURVEY": {
        "label": "Site Survey",
        "tab": "SURVEY",
        "window_seconds": 86400,      # full day ceiling; live view is session-scoped
        "bucket_seconds": 300,
        "min_buckets": 2,
        "min_span_seconds": 120,
        "ssid_recurrence": True,
        "sort": "last_seen",
        "show_baseline": False,
        "show_clear_trip": False,
        "history": False,
        "blurb": (
            "SITE SURVEY: no capture until you create/select a Case and Site, then Start scanning. "
            "Sites live under cases. Each Start→Stop is one site run (devices + probe/requested SSIDs). "
            "GPS tags the site when a hardware fix is available; otherwise enter an optional address. "
            "Stop scanning ends the run. Compare identifying factors across sites in the case."
        ),
    },
}
# Placeholder analysis defaults until a mode is chosen (mode itself starts unset).
DEFAULT_SETTINGS = {
    "mode": None,
    "ingest_session": None,
    "travel_session": None,
    "window_seconds": 1500,
    "bucket_seconds": 300,
    "min_buckets": 3,
    "min_span_seconds": 600,
    "ssid_recurrence": True,
    "sort": "last_seen",
    # MOBILE: prefer devices seen at ≥2 places this many miles apart (hardware GPS only).
    "mobile_geo_separation_miles": DEFAULT_GEO_MILES,
    # Live Activity list display only — does NOT change alert determination.
    "recent_hours": 0,
    "recent_minutes": 1,
    # Joinable (wlan0) Wi‑Fi: SSID → mode map + auto-switch. Never touches capture iface.
    "client_wifi": {
        "iface": None,
        "auto_switch_mode": True,
        "auto_connect": True,
        "networks": [],
    },
    # LAN mDNS hostname (avahi) so UI is reachable as http://CYT.local:3424
    "lan_hostname": {
        "enabled": True,
        "hostname": DEFAULT_HOSTNAME,
    },
}

DATA_HELP = (
    "Collection does not start on a fresh boot until you pick HOME, MOBILE, TRAVEL, or SITE_SURVEY. "
    "If a mode is already saved in settings.json, cyt-ui resumes that mode on start "
    "(HOME/MOBILE/TRAVEL start kismet-cyt + cyt-ingest; SITE_SURVEY only resumes if a site run "
    "was left scanning). "
    f"Observations live in {DB_PATH} and persist across days and reboots. "
    f"Automatic retention: devices (and their rows) last seen more than {RETENTION_DAYS} days "
    "(~6 months) are purged from the CYT store, probe history, GPS track file, and aged "
    "Kismet .kismet logs. The known/ignore list is never auto-cleared. "
    "You can still Clear trip data or Full wipe from Settings. "
    "Live recurrence alerts stay mode-window-scoped and are decided by time buckets + span — "
    "not by GPS location (Kismet ingest does not attach positions). "
    "Displayed obs/bucket/first-seen totals are lifetime from the store (until purge/Clear); "
    "alert membership still uses the mode window only. "
    "In HOME/MOBILE/TRAVEL, non-ignored identifiers can alert; rows also flag prior sightings "
    "(“also seen N days ago / prior session”). "
    "SITE_SURVEY captures devices + probe SSIDs per site run under a Case; compare shared "
    "identifiers across sites. "
    "Wherever the UI says SSID, it means directed probe / requested SSIDs — never AP beacons alone. "
    "Live Activity Hours/Minutes in Settings only change that list’s display lookback. "
    "Modes retarget cyt-ingest --session (home / mobile / travel-… / survey-…). "
    "TRAVEL is a disposable stay: use Clear trip data to wipe that travel session’s CYT rows and "
    "related Kismet logs without erasing home/mobile history when sessions are isolated. "
    "The known/ignore list is durable unless you remove entries."
)

SESSION_HELP = (
    "cyt-ui and cyt-serve start on boot so the LAN UI is reachable. kismet-cyt and cyt-ingest "
    "are not enabled for multi-user boot — they start when a mode is selected or resumed "
    "(SITE_SURVEY starts them only after Start scanning). "
    "Switching modes updates cyt-ingest’s --session (home, mobile, travel-…, or survey-…)."
)


def load_json(path: Path, default):
    try:
        return json.loads(path.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def save_json(path: Path, data) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")
    tmp.replace(path)


def clamp_recent_hm(hours, minutes) -> tuple[int, int]:
    """Display-only Live Activity lookback; independent of alert window_seconds."""
    h = int(hours)
    m = int(minutes)
    if h < 0 or m < 0:
        raise ValueError("recent hours/minutes must be >= 0")
    if m > 59:
        raise ValueError("recent minutes must be 0–59")
    total = h * 3600 + m * 60
    if total < 60:
        raise ValueError("Live Activity lookback must be at least 1 minute")
    if total > 7 * 86400:
        raise ValueError("Live Activity lookback must be at most 7 days")
    return h, m


def recent_display_seconds(cfg: dict | None = None) -> float:
    cfg = cfg or settings()
    h, m = clamp_recent_hm(cfg.get("recent_hours", 0), cfg.get("recent_minutes", 1))
    return float(h * 3600 + m * 60)


# Live Activity hold window: hide brief drive-bys until this many obs in the lookback.
# Does not affect DB ingest, HOME digests, mode alerts, or Regularly Seen.
LIVE_ACTIVITY_MIN_OBS = 3


def presence_rules(window_seconds: float, *, ssid_recurrence: bool = True) -> Rules:
    """Soft Rules for Live Activity presence — not mode alert recurrence thresholds.

    Short buckets so a 1-minute lookback can still form ≥2 bins; tiny min_span so
    any on-air device appears. Alerts / HOME digests keep their own rules.
    """
    window = max(60.0, float(window_seconds))
    bucket = min(30.0, max(10.0, window / 4.0))
    return Rules(
        window_seconds=window,
        bucket_seconds=bucket,
        min_buckets=2,
        min_span_seconds=1.0,
        ssid_recurrence=bool(ssid_recurrence),
    )


def build_presence_lists(
    *,
    at: float,
    recent_secs: float,
    ssid_recurrence: bool,
    ssid_block: set[str],
    sort: str,
    limit: int = 120,
    min_observations: int = LIVE_ACTIVITY_MIN_OBS,
) -> tuple[list[dict], list[dict], dict, list[dict]]:
    """Live Activity rows (MACs + probe SSIDs) with soft presence Rules.

    Known/ignore-list MACs stay excluded (same as alert ``store.report``). Soft
    Rules only — not mode alert thresholds — so non-ignored on-air devices still
    appear in a short lookback. Ignored probe SSIDs are dropped via ``ssid_block``.

    Display lists omit rows with fewer than ``min_observations`` in the hold window
    (drive-by cut). Full presence rows (still ignore-filtered) are returned for Tags.
    """
    rules = presence_rules(recent_secs, ssid_recurrence=ssid_recurrence)
    with open_store() as store:
        # include_known=False (default): Ignore list must hide from Live Activity /
        # Lingerers / tag sightings derived from these rows.
        presence = store.report(at=at, rules=rules, include_known=False)
    rows = [
        enrich_row(r)
        for r in filter_results(presence.get("results") or [], ssid_block)
    ]
    attach_probe_history(rows)
    for row in rows:
        row["window_observations"] = row.get("observations")
        row["window_time_buckets"] = row.get("time_buckets")
        row["history"] = None
        row["known"] = False
        row["ignored"] = False
    # Tags can still match 1–2 obs sightings; Live Activity / Lingerers need ≥min.
    tag_rows = list(rows)
    floor = max(1, int(min_observations))
    display_rows = [
        r for r in rows if int(r.get("observations") or r.get("window_observations") or 0) >= floor
    ]
    recent_rows = sort_rows(display_rows, sort)[:limit]
    probes = probe_rows(recent_rows, limit, sort)
    attach_probe_history(probes)
    for row in probes:
        row["window_observations"] = row.get("observations")
        row["window_time_buckets"] = row.get("time_buckets")
        row["known"] = False
        row["ignored"] = False
    return recent_rows, probes, presence, tag_rows


def settings() -> dict:
    data = {**DEFAULT_SETTINGS, **load_json(SETTINGS_PATH, {})}
    data["window_seconds"] = float(data["window_seconds"])
    data["bucket_seconds"] = float(data["bucket_seconds"])
    data["min_buckets"] = int(data["min_buckets"])
    data["min_span_seconds"] = float(data["min_span_seconds"])
    data["ssid_recurrence"] = bool(data["ssid_recurrence"])
    try:
        data["mobile_geo_separation_miles"] = clamp_geo_miles(
            data.get("mobile_geo_separation_miles", DEFAULT_GEO_MILES)
        )
    except ValueError:
        data["mobile_geo_separation_miles"] = DEFAULT_GEO_MILES
    try:
        h, m = clamp_recent_hm(data.get("recent_hours", 0), data.get("recent_minutes", 1))
    except ValueError:
        h, m = 0, 1
    data["recent_hours"] = h
    data["recent_minutes"] = m
    data["recent_window_seconds"] = float(h * 3600 + m * 60)
    sort = str(data.get("sort") or "last_seen")
    data["sort"] = sort if sort in SORT_OPTIONS else "last_seen"
    raw_mode = data.get("mode")
    if raw_mode is None or str(raw_mode).strip() == "" or str(raw_mode).upper() in {"NONE", "NULL"}:
        data["mode"] = None
    else:
        mode = str(raw_mode).upper()
        data["mode"] = mode if mode in MODE_OPTIONS else None
    ingest = data.get("ingest_session")
    data["ingest_session"] = str(ingest) if ingest else None
    travel = data.get("travel_session")
    data["travel_session"] = str(travel) if travel else None
    data["mode_selected"] = data["mode"] is not None
    data["client_wifi"] = normalize_wifi_settings(data.get("client_wifi"))
    data["lan_hostname"] = normalize_hostname_settings(data.get("lan_hostname"))
    return data


def mode_public(mode_id: str | None = None) -> dict | None:
    cfg = settings()
    mid = mode_id if mode_id is not None else cfg.get("mode")
    if mid is None or str(mid).strip() == "":
        return None
    mid = str(mid).upper()
    if mid not in MODES:
        return None
    preset = MODES[mid]
    survey = survey_public() if mid == "SITE_SURVEY" else None
    return {
        "id": mid,
        "label": preset["label"],
        "tab": preset.get("tab") or mid,
        "blurb": preset["blurb"],
        "show_baseline": preset["show_baseline"],
        "show_clear_trip": preset.get("show_clear_trip", False),
        "history": preset.get("history", True),
        "travel_session": cfg.get("travel_session"),
        "ingest_session": cfg.get("ingest_session"),
        "clear_confirm_phrase": CLEAR_TRAVEL_PHRASE if mid == "TRAVEL" else None,
        "mobile_geo_separation_miles": cfg.get("mobile_geo_separation_miles", DEFAULT_GEO_MILES),
        "survey": survey,
        "preset": {
            "window_seconds": preset["window_seconds"],
            "bucket_seconds": preset["bucket_seconds"],
            "min_buckets": preset["min_buckets"],
            "min_span_seconds": preset["min_span_seconds"],
            "ssid_recurrence": preset["ssid_recurrence"],
            "sort": preset["sort"],
        },
    }


def _systemctl(action: str, unit: str) -> dict:
    info = {"action": action, "unit": unit, "ok": False, "error": None}
    for binary in ("/bin/systemctl", "/usr/bin/systemctl"):
        proc = subprocess.run(
            ["sudo", "-n", binary, action, unit],
            capture_output=True,
            text=True,
            timeout=40,
        )
        if proc.returncode == 0:
            info["ok"] = True
            return info
        info["error"] = (proc.stderr or proc.stdout or f"{binary} failed").strip()
    return info


def stop_collection() -> dict:
    """Stop ingest + Kismet so nothing is captured until a mode is chosen."""
    return {
        "cyt-ingest": _systemctl("stop", "cyt-ingest"),
        "kismet-cyt": _systemctl("stop", "kismet-cyt"),
    }


def start_collection(session: str | None = None) -> dict:
    """Start Kismet then ingest (optionally retargeting session first)."""
    out = {"session": session, "ingest_retarget": None, "kismet-cyt": None, "cyt-ingest": None}
    if session:
        out["ingest_retarget"] = set_ingest_session(session)
    out["kismet-cyt"] = _systemctl("start", "kismet-cyt")
    # set_ingest_session already restarts ingest when it rewrites the unit; always ensure started.
    out["cyt-ingest"] = _systemctl("start", "cyt-ingest")
    return out


def boot_collection_policy() -> dict:
    """Resume saved mode, or keep capture off until the user picks one."""
    cfg = settings()
    mode = cfg.get("mode")
    if mode == "SITE_SURVEY":
        survey = survey_public()
        if survey.get("scanning") and survey.get("active_run"):
            session = survey["active_run"]["session"]
            cfg["ingest_session"] = session
            save_json(SETTINGS_PATH, cfg)
            print(f"Resuming SITE_SURVEY scan (session={session})", flush=True)
            started = start_collection(session)
            return {
                "action": "resume_survey_scan",
                "mode": mode,
                "session": session,
                "survey": survey,
                "services": started,
            }
        print("SITE_SURVEY selected — capture left stopped until Start scanning", flush=True)
        stopped = stop_collection()
        return {"action": "wait_for_survey_scan", "mode": mode, "survey": survey, "services": stopped}
    if mode in MODE_OPTIONS:
        session = cfg.get("ingest_session")
        if not session:
            session = {
                "HOME": "home",
                "MOBILE": "mobile",
                "TRAVEL": cfg.get("travel_session") or _new_travel_session_id(),
            }[mode]
            cfg["ingest_session"] = session
            save_json(SETTINGS_PATH, cfg)
        print(f"Resuming mode {mode} (session={session})", flush=True)
        started = start_collection(session)
        return {"action": "resume", "mode": mode, "session": session, "services": started}
    print("No mode selected — capture left stopped until HOME/MOBILE/TRAVEL/SITE_SURVEY is chosen", flush=True)
    stopped = stop_collection()
    return {"action": "wait_for_mode", "mode": None, "services": stopped}


def _new_travel_session_id() -> str:
    return datetime.now(DISPLAY_TZ).strftime("travel-%Y%m%d-%H%M")


def current_ingest_session_from_unit() -> str | None:
    try:
        text = INGEST_UNIT.read_text()
    except OSError:
        return None
    match = re.search(r"--session\s+(\S+)", text)
    return match.group(1) if match else None


def set_ingest_session(session: str) -> dict:
    """Rewrite cyt-ingest --session via sudoers-allowed cp, then restart."""
    session = re.sub(r"[^A-Za-z0-9._-]", "", session)
    info = {"session": session, "updated": False, "restarted": False, "error": None, "unit_session": None}
    try:
        current = current_ingest_session_from_unit()
        if current == session:
            info["updated"] = True
            info["unit_session"] = current
            return info
        text = INGEST_UNIT.read_text()
        new_text, count = re.subn(r"--session\s+\S+", f"--session {session}", text, count=1)
        if count != 1:
            info["error"] = "cyt-ingest.service missing --session"
            return info
        tmp = ROOT / ".cyt-ingest.service.tmp"
        tmp.write_text(new_text)
        proc = subprocess.run(
            ["sudo", "-n", "/bin/cp", str(tmp), str(INGEST_UNIT)],
            capture_output=True,
            text=True,
            timeout=15,
        )
        if proc.returncode != 0:
            info["error"] = (proc.stderr or proc.stdout or "sudo cp failed").strip()
            return info
        info["updated"] = True
        subprocess.run(["sudo", "-n", "/bin/systemctl", "daemon-reload"], capture_output=True, timeout=20)
        restart = subprocess.run(
            ["sudo", "-n", "/bin/systemctl", "restart", "cyt-ingest"],
            capture_output=True,
            text=True,
            timeout=40,
        )
        if restart.returncode != 0:
            # try /usr/bin/systemctl path from sudoers
            restart = subprocess.run(
                ["sudo", "-n", "/usr/bin/systemctl", "restart", "cyt-ingest"],
                capture_output=True,
                text=True,
                timeout=40,
            )
        info["restarted"] = restart.returncode == 0
        if restart.returncode != 0:
            info["error"] = (restart.stderr or restart.stdout or "restart failed").strip()
        info["unit_session"] = current_ingest_session_from_unit()
    except Exception as exc:  # noqa: BLE001
        info["error"] = str(exc)
    return info


def apply_mode(mode_id: str, *, manual: bool = False) -> dict:
    mid = str(mode_id).upper()
    if mid not in MODES:
        raise ValueError(f"mode must be one of {', '.join(MODE_OPTIONS)}")
    preset = MODES[mid]
    current = settings()
    previous = current.get("mode")

    # Leaving SITE_SURVEY while a run is active ends that run and stops capture.
    if previous == "SITE_SURVEY" and mid != "SITE_SURVEY":
        survey_force_idle()
        stop_collection()

    current["mode"] = mid
    for key in ("window_seconds", "bucket_seconds", "min_buckets", "min_span_seconds", "ssid_recurrence", "sort"):
        current[key] = preset[key]

    if mid == "SITE_SURVEY":
        survey = survey_public()
        if survey.get("scanning") and survey.get("active_run"):
            current["ingest_session"] = survey["active_run"]["session"]
            save_json(SETTINGS_PATH, current)
            clear_overview_cache()
            if manual:
                note_manual_mode_choice(mid)
            collection = start_collection(current["ingest_session"])
            current["ingest_retarget"] = collection.get("ingest_retarget")
            current["collection"] = collection
            current["survey"] = survey
        else:
            # Mode selected, but no scan until Case+Site + Start scanning.
            current["ingest_session"] = current.get("ingest_session") or "survey-idle"
            save_json(SETTINGS_PATH, current)
            clear_overview_cache()
            if manual:
                note_manual_mode_choice(mid)
            collection = stop_collection()
            current["collection"] = collection
            current["survey"] = survey_public()
        current["mode_selected"] = True
        return current

    if mid == "TRAVEL":
        if not current.get("travel_session"):
            current["travel_session"] = _new_travel_session_id()
        current["ingest_session"] = current["travel_session"]
    elif mid == "HOME":
        current["ingest_session"] = "home"
    else:
        current["ingest_session"] = "mobile"

    Rules(
        window_seconds=current["window_seconds"],
        bucket_seconds=current["bucket_seconds"],
        min_buckets=current["min_buckets"],
        min_span_seconds=current["min_span_seconds"],
        ssid_recurrence=current["ssid_recurrence"],
    )
    # Persist + bust Live cache before collection restart so UI sees the new mode immediately.
    save_json(SETTINGS_PATH, current)
    clear_overview_cache()
    if manual:
        note_manual_mode_choice(mid)
    collection = start_collection(current["ingest_session"])
    current["ingest_retarget"] = collection.get("ingest_retarget")
    current["collection"] = collection
    current["mode_selected"] = True
    return current


def _gps_for_survey() -> dict:
    fix = latest_fix_coords(max_age=180.0)
    if fix:
        return {"available": True, "lat": fix["lat"], "lon": fix["lon"], "age_seconds": fix.get("age_seconds"), "source": "hardware"}
    return {"available": False, "lat": None, "lon": None, "source": None, "note": "No recent hardware GPS fix — enter an optional address"}


def start_survey_scan(payload: dict | None = None) -> dict:
    payload = payload or {}
    cfg = settings()
    if cfg.get("mode") != "SITE_SURVEY":
        raise ValueError("switch to SITE_SURVEY mode before scanning")
    address = payload.get("address")
    address = None if address is None else str(address)
    fix = latest_fix_coords(max_age=180.0)
    lat = fix["lat"] if fix else None
    lon = fix["lon"] if fix else None
    # Allow explicit coords override (rare); otherwise hardware or none.
    if payload.get("lat") is not None and payload.get("lon") is not None:
        lat = float(payload["lat"])
        lon = float(payload["lon"])
    state = survey_begin_scan(
        case_id=payload.get("case_id"),
        site_id=payload.get("site_id"),
        address=address,
        lat=lat,
        lon=lon,
    )
    session = state["started"]["session"]
    cfg = settings()
    cfg["mode"] = "SITE_SURVEY"
    cfg["ingest_session"] = session
    for key in ("window_seconds", "bucket_seconds", "min_buckets", "min_span_seconds", "ssid_recurrence", "sort"):
        cfg[key] = MODES["SITE_SURVEY"][key]
    save_json(SETTINGS_PATH, cfg)
    collection = start_collection(session)
    state["collection"] = collection
    state["gps"] = _gps_for_survey()
    state["settings"] = cfg
    return state


def stop_survey_scan() -> dict:
    state = survey_end_scan()
    collection = stop_collection()
    state["collection"] = collection
    cfg = settings()
    if cfg.get("mode") == "SITE_SURVEY":
        cfg["ingest_session"] = "survey-idle"
        save_json(SETTINGS_PATH, cfg)
    state["settings_mode"] = cfg.get("mode")
    return state


def session_observation_count(session: str) -> int:
    conn = sqlite3.connect(DB_PATH, timeout=5)
    try:
        row = conn.execute(
            "SELECT COUNT(*) FROM observations WHERE json_extract(body, '$.session') = ?",
            (session,),
        ).fetchone()
        return int(row[0] if row else 0)
    finally:
        conn.close()


def session_source_paths(session: str) -> list[str]:
    conn = sqlite3.connect(DB_PATH, timeout=5)
    try:
        rows = conn.execute(
            "SELECT DISTINCT path FROM sources WHERE session = ?",
            (session,),
        ).fetchall()
        return [r[0] for r in rows if r[0]]
    finally:
        conn.close()


def travel_clear_preview() -> dict:
    cfg = settings()
    travel = cfg.get("travel_session")
    sessions = list_sessions(DB_PATH)
    by_name = {s["session"]: s for s in sessions}
    travel_count = session_observation_count(travel) if travel else 0
    paths = session_source_paths(travel) if travel else []
    # If travel session missing/empty but legacy shared data exists, full wipe is the only option.
    isolated = bool(travel) and travel_count > 0 and travel not in SHARED_LEGACY_SESSIONS
    shared_risk = (not travel) or travel in SHARED_LEGACY_SESSIONS or travel_count == 0
    total = sum(int(s.get("observations") or 0) for s in sessions)
    kismet_files = sorted({p for p in paths if p})
    # Also list live log dir files when doing full wipe
    all_logs = sorted(str(p) for p in KISMET_LOG_DIR.glob("*.kismet")) if KISMET_LOG_DIR.exists() else []
    return {
        "travel_session": travel,
        "travel_observations": travel_count,
        "travel_kismet_paths": kismet_files,
        "isolated": isolated,
        "shared_risk": shared_risk,
        "confirm_phrase": CLEAR_TRAVEL_PHRASE,
        "scopes": {
            "session": {
                "available": bool(travel) and travel_count > 0,
                "description": (
                    f"Delete CYT observations + source rows for session {travel}, "
                    f"and remove {len(kismet_files)} related Kismet log file(s). "
                    "Leaves home/mobile session data intact."
                ),
            },
            "all": {
                "available": True,
                "description": (
                    f"FULL WIPE: delete ALL observations in cyt.sqlite3 ({total} rows), "
                    f"all source checkpoints, and all {len(all_logs)} Kismet .kismet logs "
                    f"under {KISMET_LOG_DIR}. Known/ignore list is kept. Use only if travel "
                    "data was not session-isolated."
                ),
            },
        },
        "sessions": sessions,
        "warning": (
            "This permanently deletes capture data. Type the confirm phrase exactly. "
            "cyt-ingest is restarted afterward; kismet-cyt keeps running (new logs rotate)."
        ),
    }


def clear_travel_data(*, scope: str, confirm: str) -> dict:
    if str(confirm).strip() != CLEAR_TRAVEL_PHRASE:
        raise ValueError(f'confirm must be exactly "{CLEAR_TRAVEL_PHRASE}"')
    if scope not in {"session", "all"}:
        raise ValueError("scope must be session or all")
    preview = travel_clear_preview()
    cfg = settings()
    travel = cfg.get("travel_session")

    # Stop ingest while deleting so WAL writers do not race.
    subprocess.run(["sudo", "-n", "/bin/systemctl", "stop", "cyt-ingest"], capture_output=True, timeout=30)
    subprocess.run(["sudo", "-n", "/usr/bin/systemctl", "stop", "cyt-ingest"], capture_output=True, timeout=30)

    deleted_obs = 0
    deleted_sources = 0
    deleted_files: list[str] = []
    conn = sqlite3.connect(DB_PATH, timeout=30)
    try:
        conn.execute("BEGIN IMMEDIATE")
        if scope == "session":
            if not travel:
                raise ValueError("no travel_session set; switch to TRAVEL first or use scope=all")
            if preview["travel_observations"] <= 0:
                raise ValueError(
                    f"session {travel} has no observations; use scope=all if data is under another session"
                )
            cur = conn.execute(
                "DELETE FROM observations WHERE json_extract(body, '$.session') = ?",
                (travel,),
            )
            deleted_obs = cur.rowcount
            paths = [r[0] for r in conn.execute("SELECT path FROM sources WHERE session = ?", (travel,))]
            cur = conn.execute("DELETE FROM sources WHERE session = ?", (travel,))
            deleted_sources = cur.rowcount
        else:
            cur = conn.execute("DELETE FROM observations")
            deleted_obs = cur.rowcount
            cur = conn.execute("DELETE FROM sources")
            deleted_sources = cur.rowcount
            paths = list(KISMET_LOG_DIR.glob("*.kismet")) if KISMET_LOG_DIR.exists() else []
            paths = [str(p) for p in paths]
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    for path in paths:
        p = Path(path)
        for candidate in (p, Path(str(p) + "-journal"), Path(str(p) + "-wal"), Path(str(p) + "-shm")):
            try:
                if candidate.exists():
                    candidate.unlink()
                    deleted_files.append(str(candidate))
            except OSError:
                continue

    # Reset travel session id so the next stay is fresh.
    cfg = settings()
    if scope == "session" or scope == "all":
        cfg["travel_session"] = _new_travel_session_id() if cfg.get("mode") == "TRAVEL" else None
        if cfg.get("mode") == "TRAVEL" and cfg.get("travel_session"):
            cfg["ingest_session"] = cfg["travel_session"]
        save_json(SETTINGS_PATH, cfg)

    ingest = set_ingest_session(cfg.get("ingest_session") or "mobile")
    # Ensure ingest is running even if set_ingest_session could not restart
    subprocess.run(["sudo", "-n", "/bin/systemctl", "start", "cyt-ingest"], capture_output=True, timeout=30)
    subprocess.run(["sudo", "-n", "/usr/bin/systemctl", "start", "cyt-ingest"], capture_output=True, timeout=30)

    # Trip stay location for /map is disposable with the travel clear path.
    travel_loc = clear_travel_location()

    return {
        "scope": scope,
        "deleted_observations": deleted_obs,
        "deleted_sources": deleted_sources,
        "deleted_files": deleted_files,
        "new_travel_session": cfg.get("travel_session"),
        "ingest": ingest,
        "preview": travel_clear_preview(),
        "map_travel_location": travel_loc,
    }


def _ignore_from_report_rows(
    rows: list,
    *,
    include_ssids: bool,
    label: str,
) -> dict:
    """Add MACs / directed SSIDs from report rows to ignore lists."""
    macs: set[tuple[str, str]] = set()
    ssids: set[str] = set()
    for row in rows:
        is_ssid = row.get("match_kind") == "directed_ssid" or row.get("protocol") == "wifi_ssid"
        if is_ssid:
            if include_ssids:
                name = (row.get("ssid") or row.get("address") or "").strip()
                if name:
                    ssids.add(name)
            for addr in row.get("contributor_addresses") or []:
                try:
                    macs.add(("wifi", normalize_mac(addr)))
                except ValueError:
                    continue
        else:
            proto = row.get("protocol") if row.get("protocol") in ("wifi", "ble") else "wifi"
            try:
                macs.add((proto, normalize_mac(row.get("address"))))
            except ValueError:
                continue

    added_macs = []
    with open_store() as store:
        for protocol, mac in sorted(macs):
            store.known("add", protocol, mac, label=label)
            added_macs.append({"protocol": protocol, "address": mac})

    added_ssids = []
    if include_ssids and ssids:
        current = ignored_ssids()
        for name in sorted(ssids):
            if name not in current:
                current.append(name)
                added_ssids.append(name)
        save_json(IGNORED_SSIDS_PATH, sorted(set(current)))

    return {
        "added_macs": len(added_macs),
        "added_ssids": len(added_ssids),
        "macs": added_macs,
        "ssids": added_ssids,
        "known": open_store_known_list(),
        "ignored_ssids": ignored_ssids(),
    }


def _current_window_report() -> dict:
    cfg = settings()
    rules = Rules(
        window_seconds=cfg["window_seconds"],
        bucket_seconds=cfg["bucket_seconds"],
        min_buckets=cfg["min_buckets"],
        min_span_seconds=cfg["min_span_seconds"],
        ssid_recurrence=cfg["ssid_recurrence"],
    )
    with open_store() as store:
        return store.report(at=time.time(), rules=rules)


def ignore_all_seen(*, include_ssids: bool = True) -> dict:
    """Baseline: add every MAC (and optional directed SSID) in the current window to ignore lists."""
    cfg = settings()
    mode = (cfg.get("mode") or "none").lower()
    report = _current_window_report()
    return _ignore_from_report_rows(
        report.get("results") or [],
        include_ssids=include_ssids,
        label=f"baseline:{mode}",
    )


def ignore_current_alerts(*, include_ssids: bool = True) -> dict:
    """Ignore only identifiers currently in Alerts (state ≠ observed) in the mode window."""
    cfg = settings()
    mode = (cfg.get("mode") or "none").lower()
    if (cfg.get("mode") or "") == "HOME":
        rows = list(read_home_alerts(HOME_ALERTS_PATH).get("alerts") or [])
        # Include any tagged hits currently visible in Recent so Ignore stays useful.
        try:
            recent_secs = float(cfg.get("recent_window_seconds") or recent_display_seconds(cfg))
            recent_rows, probes, _presence, tag_rows = build_presence_lists(
                at=time.time(),
                recent_secs=recent_secs,
                ssid_recurrence=bool(cfg["ssid_recurrence"]),
                ssid_block=set(ignored_ssids()),
                sort=str(cfg.get("sort") or "last_seen"),
            )
            rows = merge_alert_rows(
                alert_rows_for_tagged_sightings(tag_rows or (recent_rows + probes), TAGS_PATH),
                rows,
                limit=200,
            )
        except (ValueError, sqlite3.Error, OSError):
            pass
    else:
        report = _current_window_report()
        rows = [r for r in (report.get("results") or []) if r.get("state") != "observed"]
    return _ignore_from_report_rows(
        rows,
        include_ssids=include_ssids,
        label=f"alerts:{mode}",
    )


def open_store_known_list() -> list:
    with open_store() as store:
        return store.known("list")


def ignored_ssids() -> list[str]:
    raw = load_json(IGNORED_SSIDS_PATH, [])
    if not isinstance(raw, list):
        return []
    return sorted({str(s) for s in raw if str(s).strip()})


def ignored_mac_set() -> set[str]:
    with open_store() as store:
        known = store.known("list")
    return {(k.get("address") or "").upper() for k in known if k.get("address")}


def _alert_ident_key(row: dict) -> str:
    is_ssid = row.get("match_kind") == "directed_ssid" or row.get("protocol") == "wifi_ssid" or row.get("kind") == "ssid"
    if is_ssid:
        return f"ssid:{(row.get('ssid') or row.get('address') or '').strip()}"
    return f"mac:{(row.get('address') or '').upper()}"


def merge_alert_rows(*groups: list[dict], limit: int = 100) -> list[dict]:
    """Dedupe alerts by identity; tagged hits win over background HOME rows."""
    by_key: dict[str, dict] = {}
    order = {"tagged": 0, "home_recurring": 1}
    for group in groups:
        for row in group or []:
            key = _alert_ident_key(row)
            if not key.endswith(":"):
                prev = by_key.get(key)
                if prev is None:
                    by_key[key] = row
                    continue
                prev_rank = order.get(str(prev.get("state") or ""), 9)
                new_rank = order.get(str(row.get("state") or ""), 9)
                if new_rank <= prev_rank:
                    by_key[key] = row
    rows = list(by_key.values())
    rows.sort(key=lambda r: (-(r.get("last_seen") or 0), r.get("label") or r.get("address") or ""))
    return rows[:limit]


def drop_ignored_alert_rows(rows: list[dict], *, ignored_macs: set[str], ssid_block: set[str]) -> list[dict]:
    kept = []
    for row in rows:
        is_ssid = row.get("match_kind") == "directed_ssid" or row.get("protocol") == "wifi_ssid" or row.get("kind") == "ssid"
        if is_ssid:
            name = (row.get("ssid") or row.get("address") or "").strip()
            if name in ssid_block:
                continue
        else:
            addr = (row.get("address") or "").upper()
            if addr in ignored_macs:
                continue
        kept.append(row)
    return kept


def service_status() -> dict:
    out = {}
    for name in SERVICES:
        try:
            proc = subprocess.run(
                ["systemctl", "is-active", name],
                capture_output=True,
                text=True,
                timeout=3,
            )
            out[name] = proc.stdout.strip() or proc.stderr.strip() or "unknown"
        except Exception as exc:  # noqa: BLE001
            out[name] = f"error:{exc}"
    return out


def _unit_active(name: str) -> str:
    try:
        proc = subprocess.run(
            ["systemctl", "is-active", name],
            capture_output=True,
            text=True,
            timeout=3,
        )
        return (proc.stdout or proc.stderr or "unknown").strip()
    except Exception as exc:  # noqa: BLE001
        return f"error:{exc}"


def _gpsd_installed() -> bool:
    if Path("/usr/sbin/gpsd").is_file() or Path("/usr/bin/gpsd").is_file():
        return True
    try:
        proc = subprocess.run(
            ["dpkg-query", "-W", "-f=${Status}", "gpsd"],
            capture_output=True,
            text=True,
            timeout=3,
        )
        return "install ok installed" in (proc.stdout or "")
    except Exception:  # noqa: BLE001
        return False


def _serial_gps_candidates() -> list[str]:
    found: list[str] = []
    by_id = Path("/dev/serial/by-id")
    if by_id.is_dir():
        found.extend(str(p) for p in sorted(by_id.iterdir()) if p.is_symlink() or p.exists())
    for pattern in ("/dev/ttyUSB*", "/dev/ttyACM*"):
        found.extend(str(p) for p in sorted(Path("/dev").glob(Path(pattern).name)))
    # Prefer by-id; drop tty nodes already represented by a by-id symlink.
    seen_real: set[str] = set()
    seen: set[str] = set()
    out: list[str] = []
    for item in found:
        if item in seen:
            continue
        try:
            real = str(Path(item).resolve())
        except OSError:
            real = item
        if real in seen_real:
            continue
        seen.add(item)
        seen_real.add(real)
        out.append(item)
    return out


def _kismet_gps_config() -> dict:
    """Parse active (uncommented) gps= lines from Kismet site + main conf."""
    paths = [
        Path("/etc/kismet/kismet_site.conf"),
        Path("/etc/kismet/kismet.conf"),
    ]
    site_d = Path("/etc/kismet/kismet_site.d")
    if site_d.is_dir():
        paths.extend(sorted(site_d.glob("*")))
    active: list[str] = []
    for path in paths:
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for line in text.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            if stripped.lower().startswith("gps="):
                active.append(f"{path.name}:{stripped}")
    return {
        "configured": bool(active),
        "lines": active[:8],
        "site_conf": str(Path("/etc/kismet/kismet_site.conf")),
    }


def gps_status() -> dict:
    """Software GPS readiness — no driver installs; reflects what is present."""
    devices = _serial_gps_candidates()
    gpsd_installed = _gpsd_installed()
    gpsd_state = _unit_active("gpsd")
    gpsd_socket = _unit_active("gpsd.socket")
    kismet = _kismet_gps_config()
    cfg = settings()
    mode = cfg.get("mode")

    if devices and kismet["configured"]:
        hardware_state = "no_fix"  # device path exists; live fix not polled yet
        hardware_detail = "USB serial present; Kismet gps= configured — awaiting fix"
    elif devices and gpsd_installed and gpsd_state == "active":
        hardware_state = "no_fix"
        hardware_detail = "USB serial present; gpsd active — awaiting fix"
    elif devices:
        hardware_state = "device_present"
        hardware_detail = "USB serial present — cyt-ui will read NMEA directly (gpsd optional)"
    elif kismet["configured"]:
        hardware_state = "configured_no_device"
        hardware_detail = "Kismet gps= set but no USB serial GPS device"
    elif gpsd_installed:
        hardware_state = "gpsd_idle"
        hardware_detail = "gpsd installed; no USB GPS device plugged in"
    else:
        hardware_state = "unavailable"
        hardware_detail = "No USB GPS dongle detected (plug in a NMEA USB receiver to arm MOBILE geo)"

    # Always try: gpsd and/or direct USB serial NMEA (no-op if neither has a fix).
    poll_and_record_hardware()
    track = track_status()
    if track.get("active"):
        hardware_state = "fix"
        hardware_detail = f"Hardware track active ({track.get('fixes', 0)} fixes)"

    miles = float(cfg.get("mobile_geo_separation_miles", DEFAULT_GEO_MILES))
    return {
        "summary": (
            "hardware"
            if track.get("active")
            else hardware_state if hardware_state in {"no_fix", "fix"} else (
                "unavailable" if hardware_state in {"unavailable", "gpsd_idle", "configured_no_device"} else hardware_state
            )
        ),
        "hardware": {
            "state": "fix" if track.get("active") else hardware_state,
            "detail": hardware_detail,
            "devices": devices,
            "gpsd_installed": gpsd_installed,
            "gpsd": gpsd_state,
            "gpsd_socket": gpsd_socket,
            "kismet": kismet,
        },
        "browser": {
            "supported_for_map": True,
            "used_when": "MOBILE map defaults use navigator.geolocation in the browser",
            "mode_prefers_browser": mode == "MOBILE",
        },
        "ingest": {
            "positions": "not supplied by Kismet packet adapter; MOBILE joins hardware track at analysis time",
            "note": "Browser GPS never arms multi-location alert boosting",
        },
        "alerts_use_gps": bool(mode == "MOBILE" and track.get("active")),
        "alerts_note": (
            "Time-bucket alerts always work. In MOBILE, when a hardware GPS track is active, "
            "devices seen at ≥2 places separated by mobile_geo_separation_miles are boosted "
            "(recurring_across_locations). Browser GPS alone does not arm that boost."
        ),
        "mode": mode,
        "track": track,
        "mobile_geo": {
            "separation_miles": miles,
            "separation_m": miles_to_meters(miles),
            "armed_in_mobile": mode == "MOBILE",
            "active": bool(track.get("active")) and mode == "MOBILE",
            "browser_does_not_arm": True,
        },
    }


def open_store() -> Store:
    return Store(str(DB_PATH))


def build_rules(query: dict, base: dict | None = None) -> Rules:
    cfg = settings() if base is None else base
    window = float(query.get("window", [cfg["window_seconds"]])[0])
    bucket = float(query.get("bucket_seconds", [cfg["bucket_seconds"]])[0])
    min_buckets = int(query.get("min_buckets", [cfg["min_buckets"]])[0])
    min_span = float(query.get("min_span_seconds", [cfg["min_span_seconds"]])[0])
    ssid_flag = cfg["ssid_recurrence"]
    if "ssid_recurrence" in query:
        raw = str(query["ssid_recurrence"][0]).strip().lower()
        if raw not in {"0", "1", "true", "false", "yes", "no"}:
            raise ValueError("ssid_recurrence must be 0/1 or true/false")
        ssid_flag = raw in {"1", "true", "yes"}
    if not 60 <= window <= 86400:
        raise ValueError("window must be 60 to 86400 seconds")
    return Rules(
        window_seconds=window,
        bucket_seconds=bucket,
        min_buckets=min_buckets,
        min_span_seconds=min_span,
        ssid_recurrence=ssid_flag,
    )


def filter_results(results: list, ssid_block: set[str]) -> list:
    if not ssid_block:
        return results
    kept = []
    for row in results:
        if row.get("match_kind") == "directed_ssid" or row.get("protocol") == "wifi_ssid":
            name = row.get("ssid") or row.get("address") or ""
            if name in ssid_block:
                continue
        kept.append(row)
    return kept


def enrich_row(row: dict) -> dict:
    """Add first/last seen aliases + offline OUI vendor fields."""
    out = dict(row)
    first = out.get("first_observed_at")
    last = out.get("last_observed_at")
    if first is None and last is not None:
        first = last
    if last is None and first is not None:
        last = first
    out["first_seen"] = first
    out["last_seen"] = last
    out["first_observed_at"] = first
    out["last_observed_at"] = last

    is_ssid = out.get("match_kind") == "directed_ssid" or out.get("protocol") == "wifi_ssid"
    if is_ssid:
        contrib = list(out.get("contributor_addresses") or [])
        vendors = []
        for mac in contrib:
            info = enrich_mac_fields(mac)
            vendors.append({"address": mac, **info})
        out["contributor_vendors"] = vendors
        # Row-level vendor: first known contributor, else None
        known = next((v["vendor"] for v in vendors if v.get("vendor")), None)
        out["vendor"] = known
        out["vendor_known"] = any(v.get("vendor_known") for v in vendors)
        out["locally_administered"] = False
        out["all_probes"] = []
        out["all_probe_names"] = []
    else:
        info = enrich_mac_fields(out.get("address"))
        out.update(info)
        out["contributor_vendors"] = []
        out["all_probes"] = []
        out["all_probe_names"] = []
    return out


def attach_probe_history(rows: list[dict]) -> None:
    """Fill all_probes / all_probe_names on MAC rows (and contributor MACs on SSID rows)."""
    macs: list[str] = []
    for row in rows:
        is_ssid = row.get("match_kind") == "directed_ssid" or row.get("protocol") == "wifi_ssid"
        if is_ssid:
            macs.extend(row.get("contributor_addresses") or [])
        elif row.get("address"):
            macs.append(row["address"])
    by_mac = probes_for_addresses(macs)
    for row in rows:
        is_ssid = row.get("match_kind") == "directed_ssid" or row.get("protocol") == "wifi_ssid"
        if is_ssid:
            # Show union of contributor probe histories for context
            names: list[str] = []
            probes: list[dict] = []
            seen = set()
            for addr in row.get("contributor_addresses") or []:
                for item in by_mac.get(addr.upper(), []):
                    key = (addr.upper(), item["ssid"])
                    if key in seen:
                        continue
                    seen.add(key)
                    probes.append({"address": addr.upper(), **item})
                    if item["ssid"] not in names:
                        names.append(item["ssid"])
            row["all_probes"] = probes
            row["all_probe_names"] = names
        else:
            hist = by_mac.get((row.get("address") or "").upper(), [])
            row["all_probes"] = hist
            row["all_probe_names"] = [p["ssid"] for p in hist]


def sort_rows(rows: list, sort: str, *, geo_boost: bool = False) -> list:
    if sort not in SORT_OPTIONS:
        sort = "last_seen"
    if sort == "most_seen":
        key = lambda r: (r.get("observations") or 0, r.get("last_seen") or 0)
        ranked = sorted(rows, key=key, reverse=True)
    elif sort == "first_seen":
        # Earliest lifetime first-seen first (display totals are store-wide).
        key = lambda r: r.get("first_seen") or 0
        ranked = sorted(rows, key=key, reverse=False)
    elif sort == "buckets":
        key = lambda r: (r.get("time_buckets") or 0, r.get("observations") or 0, r.get("last_seen") or 0)
        ranked = sorted(rows, key=key, reverse=True)
    else:  # last_seen
        key = lambda r: r.get("last_seen") or r.get("last_observed_at") or 0
        ranked = sorted(rows, key=key, reverse=True)
    if geo_boost:
        # Stable re-sort: multi-location rows rise above time-only alerts.
        ranked = sorted(ranked, key=lambda r: int(r.get("geo_boost") or 0), reverse=True)
    return ranked


def summarize_recent(results: list, limit: int = 40, sort: str = "last_seen") -> list:
    """Compact device/SSID rows for the summary section."""
    sorted_rows = sort_rows(results, sort)[:limit]
    summary = []
    for row in sorted_rows:
        is_ssid = row.get("match_kind") == "directed_ssid" or row.get("protocol") == "wifi_ssid"
        summary.append(
            {
                "kind": "ssid" if is_ssid else "address",
                "label": row.get("ssid") or row.get("address"),
                "ssid": row.get("ssid") or (row.get("address") if is_ssid else None),
                "protocol": row.get("protocol"),
                "state": row.get("state"),
                "observations": row.get("observations"),
                "time_buckets": row.get("time_buckets"),
                "span_seconds": row.get("span_seconds"),
                "first_seen": row.get("first_seen"),
                "last_seen": row.get("last_seen"),
                "first_observed_at": row.get("first_observed_at"),
                "last_observed_at": row.get("last_observed_at"),
                "lifetime": row.get("lifetime"),
                "window_observations": row.get("window_observations"),
                "window_time_buckets": row.get("window_time_buckets"),
                "window_first_seen": row.get("window_first_seen"),
                "window_last_seen": row.get("window_last_seen"),
                "window_span_seconds": row.get("window_span_seconds"),
                "directed_ssids": row.get("directed_ssids") or [],
                "all_probes": row.get("all_probes") or [],
                "all_probe_names": row.get("all_probe_names") or [],
                "contributor_addresses": row.get("contributor_addresses") or [],
                "contributor_vendors": row.get("contributor_vendors") or [],
                "address": row.get("address"),
                "match_kind": row.get("match_kind"),
                "vendor": row.get("vendor"),
                "vendor_known": row.get("vendor_known"),
                "locally_administered": row.get("locally_administered"),
                "history": row.get("history"),
                "known": bool(row.get("known")),
                "ignored": bool(row.get("ignored") or row.get("known")),
            }
        )
    return summary


def probe_rows(results: list, limit: int = 80, sort: str = "last_seen") -> list:
    """Address rows with named probes + directed_ssid rows (any state)."""
    rows = []
    for row in results:
        is_ssid = row.get("match_kind") == "directed_ssid" or row.get("protocol") == "wifi_ssid"
        has_probes = bool(row.get("directed_ssids"))
        if not is_ssid and not has_probes:
            continue
        rows.append(row)
    rows = sort_rows(rows, sort)
    return rows[:limit]


class Handler(BaseHTTPRequestHandler):
    server_version = "cyt-ui/1.0"

    def log_message(self, fmt, *args):
        pass

    def _read_json(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        if length > 65536:
            raise ValueError("request body too large")
        return json.loads(self.rfile.read(length))

    def _send(self, status: int, body: bytes, content_type: str):
        self.send_response(status)
        self.send_header("Content-Type", content_type + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, payload):
        self._send(status, json.dumps(payload, allow_nan=False).encode(), "application/json")

    def do_GET(self):
        url = urlsplit(self.path)
        try:
            if url.path == "/":
                body = (STATIC / "index.html").read_bytes()
                return self._send(200, body, "text/html")
            if url.path == "/survey":
                body = (STATIC / "survey.html").read_bytes()
                return self._send(200, body, "text/html")
            if url.path == "/probe-history":
                body = (STATIC / "probe-history.html").read_bytes()
                return self._send(200, body, "text/html")
            if url.path in {"/map", "/ssid-map"}:
                body = (STATIC / "map.html").read_bytes()
                return self._send(200, body, "text/html")
            if url.path in {"/help", "/operating"}:
                body = (STATIC / "help.html").read_bytes()
                return self._send(200, body, "text/html")
            if url.path == "/settings":
                body = (STATIC / "settings.html").read_bytes()
                return self._send(200, body, "text/html")
            if url.path == "/ignore":
                body = (STATIC / "ignore.html").read_bytes()
                return self._send(200, body, "text/html")
            if url.path == "/tags":
                body = (STATIC / "tags.html").read_bytes()
                return self._send(200, body, "text/html")
            if url.path == "/regular":
                body = (STATIC / "regular.html").read_bytes()
                return self._send(200, body, "text/html")
            if url.path == "/history":
                body = (STATIC / "history.html").read_bytes()
                return self._send(200, body, "text/html")
            if url.path in {"/seen", "/seen-range"}:
                body = (STATIC / "seen.html").read_bytes()
                return self._send(200, body, "text/html")
            if url.path == "/probe-history.js":
                return self._send(200, (STATIC / "probe-history.js").read_bytes(), "text/javascript")
            if url.path == "/regular.js":
                return self._send(200, (STATIC / "regular.js").read_bytes(), "text/javascript")
            if url.path == "/history.js":
                return self._send(200, (STATIC / "history.js").read_bytes(), "text/javascript")
            if url.path == "/seen.js":
                return self._send(200, (STATIC / "seen.js").read_bytes(), "text/javascript")
            if url.path == "/survey.js":
                return self._send(200, (STATIC / "survey.js").read_bytes(), "text/javascript")
            if url.path == "/tags.js":
                return self._send(200, (STATIC / "tags.js").read_bytes(), "text/javascript")
            if url.path == "/calendar-ui.js":
                return self._send(200, (STATIC / "calendar-ui.js").read_bytes(), "text/javascript")
            if url.path == "/map.js":
                return self._send(200, (STATIC / "map.js").read_bytes(), "text/javascript")
            if url.path == "/help.js":
                return self._send(200, (STATIC / "help.js").read_bytes(), "text/javascript")
            if url.path == "/settings.js":
                return self._send(200, (STATIC / "settings.js").read_bytes(), "text/javascript")
            if url.path == "/ignore.js":
                return self._send(200, (STATIC / "ignore.js").read_bytes(), "text/javascript")
            if url.path == "/chrome.js":
                return self._send(200, (STATIC / "chrome.js").read_bytes(), "text/javascript")
            if url.path == "/nav-status.js":
                return self._send(200, (STATIC / "nav-status.js").read_bytes(), "text/javascript")
            if url.path == "/gps-status.js":
                return self._send(200, (STATIC / "gps-status.js").read_bytes(), "text/javascript")
            if url.path == "/wifi-status.js":
                return self._send(200, (STATIC / "wifi-status.js").read_bytes(), "text/javascript")
            if url.path == "/app.js":
                return self._send(200, (STATIC / "app.js").read_bytes(), "text/javascript")
            if url.path == "/band.js":
                return self._send(200, (STATIC / "band.js").read_bytes(), "text/javascript")
            if url.path == "/style.css":
                return self._send(200, (STATIC / "style.css").read_bytes(), "text/css")
            if url.path == "/api/health":
                cfg = settings()
                return self._json(
                    200,
                    {
                        "ok": True,
                        "db": str(DB_PATH),
                        "port": PORT,
                        "ports": list(PORTS),
                        "mode": cfg.get("mode"),
                        "mode_selected": bool(cfg.get("mode_selected")),
                        "manuf_source": manuf_source(),
                        "manuf_prefixes": len(load_manuf()),
                        "services": service_status(),
                        "gps": gps_status(),
                        "wifi": capture_adapter_status(),
                    },
                )
            if url.path == "/api/gps":
                return self._json(200, gps_status())
            if url.path == "/api/settings":
                return self._json(200, settings())
            if url.path == "/api/modes":
                cfg = settings()
                query = parse_qs(url.query)
                # Sessions list is a full-table scan — only when explicitly requested
                # (help page). Menu/mode chrome must stay fast on every page.
                want_sessions = str((query.get("include_sessions") or ["0"])[0]).lower() in {
                    "1",
                    "true",
                    "yes",
                }
                payload = {
                    "modes": [mode_public(m) for m in MODE_OPTIONS],
                    "selected": mode_public(),
                    "mode_selected": bool(cfg.get("mode_selected")),
                    "needs_mode": not bool(cfg.get("mode_selected")),
                    "data_help": DATA_HELP,
                    "session_help": SESSION_HELP,
                    "sessions": list_sessions(DB_PATH) if want_sessions else [],
                    "cross_trip": "history_flag",
                }
                return self._json(200, payload)
            if url.path == "/api/services":
                return self._json(200, service_status())
            if url.path == "/api/known":
                with open_store() as store:
                    known = store.known("list")
                for entry in known:
                    entry.update(enrich_mac_fields(entry.get("address")))
                    entry["kind"] = "mac"
                attach_bands_from_capture_logs(known, DB_PATH, since=time.time() - 21 * 86400)
                ssid_rows = [{"kind": "ssid", "key": name, "ssid": name} for name in ignored_ssids()]
                attach_bands_from_capture_logs(ssid_rows, DB_PATH, since=time.time() - 21 * 86400)
                return self._json(
                    200,
                    {
                        "known": known,
                        "ignored_ssids": [row["key"] for row in ssid_rows],
                        "ignored_ssid_rows": ssid_rows,
                    },
                )
            if url.path == "/api/tags":
                tags = list_tags(TAGS_PATH)
                for tag in tags:
                    if tag.get("kind") == "mac" and tag.get("key"):
                        tag.update({**enrich_mac_fields(tag.get("key")), "key": tag.get("key")})
                attach_bands_from_capture_logs(tags, DB_PATH, since=time.time() - 21 * 86400)
                return self._json(200, {"tags": tags, "count": len(tags), "path": str(TAGS_PATH)})
            if url.path == "/api/home-alerts":
                payload = read_home_alerts(HOME_ALERTS_PATH)
                payload = dict(payload)
                payload["refresh"] = manual_refresh_status()
                attach_bands_from_capture_logs(payload.get("alerts") or [], DB_PATH, since=time.time() - 21 * 86400)
                return self._json(200, payload)
            if url.path == "/api/overview":
                maybe_run_retention()
                query = parse_qs(url.query)
                cfg = settings()
                rules = build_rules(query, cfg)
                sort = (query.get("sort") or [cfg["sort"]])[0]
                if sort not in SORT_OPTIONS:
                    sort = "last_seen"
                # Single-flight + short TTL: Live polls every 5s; without this, concurrent
                # overview builds stampede SQLite and Mode/lists stay blank for minutes.
                # Include mode so a mode switch never serves another mode's cached payload.
                mode_cache = f"{cfg.get('mode') or 'none'}:{int(bool(cfg.get('mode_selected')))}"
                cache_key = f"overview:{mode_cache}:{sort}"
                overview_ttl = overview_ttl_for_mode(cfg.get("mode"))
                with _overview_lock:
                    ent = _overview_cache.get(cache_key) or {}
                    age = time.time() - float(ent.get("at") or 0)
                    if ent.get("payload") is not None and age < overview_ttl:
                        return self._json(200, ent["payload"])
                    if ent.get("building") and ent.get("payload") is not None:
                        return self._json(200, ent["payload"])
                    if ent.get("building") and ent.get("payload") is None:
                        wait_for_first = True
                    else:
                        wait_for_first = False
                        _overview_cache[cache_key] = {
                            "at": float(ent.get("at") or 0),
                            "payload": ent.get("payload"),
                            "building": True,
                        }
                if wait_for_first:
                    deadline = time.time() + 2.0
                    while time.time() < deadline:
                        time.sleep(0.05)
                        with _overview_lock:
                            ent = _overview_cache.get(cache_key) or {}
                            if ent.get("payload") is not None:
                                return self._json(200, ent["payload"])
                    # First paint shell so Mode buttons render while the build finishes.
                    shell = {
                        "generated_at": time.time(),
                        "sort": sort,
                        "sort_options": list(SORT_OPTIONS),
                        "alerts": [],
                        "probes": [],
                        "recent": [],
                        "alert_count": 0,
                        "probe_count": 0,
                        "history_hits": 0,
                        "observed_identifiers": 0,
                        "storage": {},
                        "services": service_status(),
                        "gps": gps_status(),
                        "wifi": capture_adapter_status(),
                        "settings": {**cfg, "sort": sort},
                        "mode": mode_public(cfg.get("mode")),
                        "mode_selected": bool(cfg.get("mode")),
                        "needs_mode": not bool(cfg.get("mode")),
                        "survey": survey_public() if cfg.get("mode") == "SITE_SURVEY" else None,
                        "survey_gate": False,
                        "modes": [mode_public(m) for m in MODE_OPTIONS],
                        "data_help": DATA_HELP,
                        "session_help": SESSION_HELP,
                        "sessions": [],
                        "overview_cache": "shell",
                    }
                    return self._json(200, shell)
                ssid_block = set(ignored_ssids())
                now = time.time()
                probe_sync = throttled_probe_sync()
                selected = mode_public(cfg.get("mode"))
                mode_selected = selected is not None
                is_survey = mode_selected and selected.get("id") == "SITE_SURVEY"
                survey = survey_public() if is_survey else None
                survey_scanning = bool(is_survey and survey and survey.get("scanning"))
                is_mobile = mode_selected and selected.get("id") == "MOBILE"
                geo_miles = float(cfg.get("mobile_geo_separation_miles", DEFAULT_GEO_MILES))
                geo_meta = None
                # Poll gpsd when present so MOBILE / survey can accumulate a hardware track.
                if is_mobile or is_survey:
                    poll_and_record_hardware()

                # SITE_SURVEY live lists are session-scoped; classic recurrence is for other modes.
                if is_survey:
                    report = {
                        "rules": {
                            "window_seconds": float(rules.window_seconds),
                            "bucket_seconds": float(rules.bucket_seconds),
                            "min_buckets": int(rules.min_buckets),
                            "min_span_seconds": float(rules.min_span_seconds),
                            "ssid_recurrence": bool(rules.ssid_recurrence),
                        },
                        "storage": {},
                        "excluded": {},
                        "interpretation": None,
                    }
                    with open_store() as store:
                        # Still touch store for storage stats / health.
                        try:
                            report["storage"] = store.report(at=now, rules=rules).get("storage") or {}
                        except Exception:  # noqa: BLE001
                            report["storage"] = {}
                    alerts = []
                    probes = []
                    recent_rows = []
                    observed = []
                    results = []
                    history_hits = 0
                    if survey_scanning and survey.get("active_run"):
                        session = survey["active_run"]["session"]
                        idents = survey_identifiers_for_sessions(DB_PATH, [session])
                        for mac in idents.get("macs") or []:
                            row = {
                                "kind": "address",
                                "match_kind": "address",
                                "protocol": mac.get("protocol") or "wifi",
                                "address": mac["key"],
                                "label": mac["key"],
                                "state": "observed",
                                "observations": mac["observations"],
                                "time_buckets": 1,
                                "span_seconds": max(0, mac["last_seen"] - mac["first_seen"]),
                                "first_seen": mac["first_seen"],
                                "last_seen": mac["last_seen"],
                                "directed_ssids": mac.get("ssids") or [],
                                "all_probe_names": mac.get("ssids") or [],
                                "all_probes": [],
                            }
                            row.update(enrich_mac_fields(mac["key"]))
                            recent_rows.append(row)
                            results.append(row)
                        for ssid in idents.get("ssids") or []:
                            if ssid["key"] in ssid_block:
                                continue
                            row = {
                                "kind": "ssid",
                                "match_kind": "directed_ssid",
                                "protocol": "wifi_ssid",
                                "address": ssid["key"],
                                "ssid": ssid["key"],
                                "label": ssid["key"],
                                "state": "observed",
                                "observations": ssid["observations"],
                                "time_buckets": 1,
                                "span_seconds": max(0, ssid["last_seen"] - ssid["first_seen"]),
                                "first_seen": ssid["first_seen"],
                                "last_seen": ssid["last_seen"],
                                "contributor_addresses": ssid.get("addresses") or [],
                                "directed_ssids": [ssid["key"]],
                                "all_probe_names": [ssid["key"]],
                                "all_probes": [],
                            }
                            probes.append(row)
                            results.append(row)
                        recent_rows = sort_rows(recent_rows, sort)[:80]
                        probes = sort_rows(probes, sort)[:80]
                        survey = {**survey, "capture": idents}
                else:
                    recent_secs = float(cfg.get("recent_window_seconds") or recent_display_seconds(cfg))
                    mode_id = selected.get("id") if selected else None
                    # HOME: skip heavy 4h store.report — alerts come from background store;
                    # Recent/Probes use the cheap Recent lookback report only.
                    if mode_selected and mode_id == "HOME":
                        # Presence report for Live Activity (≥3 obs); alerts from digests.
                        t_home = time.perf_counter()
                        recent_rows, probes, presence, tag_rows = build_presence_lists(
                            at=now,
                            recent_secs=recent_secs,
                            ssid_recurrence=bool(cfg["ssid_recurrence"]),
                            ssid_block=ssid_block,
                            sort=sort,
                        )
                        report = {
                            "rules": {
                                "window_seconds": float(rules.window_seconds),
                                "bucket_seconds": float(rules.bucket_seconds),
                                "min_buckets": int(rules.min_buckets),
                                "min_span_seconds": float(rules.min_span_seconds),
                                "ssid_recurrence": bool(rules.ssid_recurrence),
                            },
                            "storage": presence.get("storage") or {},
                            "excluded": presence.get("excluded") or {},
                            "interpretation": {
                                "home_alerts": "background",
                                "live_activity": "presence",
                                "note": (
                                    "HOME alerts are same-day multi-visit and multi-day/week patterns "
                                    "from a background evaluator (not a live 4h poll). "
                                    "Live Activity is a soft-rules presence list (≥3 obs in lookback; "
                                    "known/ignored stay hidden)."
                                ),
                            },
                        }
                        home_payload = read_home_alerts(HOME_ALERTS_PATH)
                        home_alerts = list(home_payload.get("alerts") or [])
                        for row in home_alerts:
                            if row.get("kind") != "ssid" and row.get("address"):
                                row.update(enrich_mac_fields(row.get("address")))
                        ignored_macs = ignored_mac_set()
                        home_alerts = drop_ignored_alert_rows(
                            home_alerts, ignored_macs=ignored_macs, ssid_block=ssid_block
                        )
                        tag_alerts = alert_rows_for_tagged_sightings(
                            tag_rows or (recent_rows + probes), TAGS_PATH
                        )
                        for row in tag_alerts:
                            if row.get("kind") != "ssid" and row.get("address"):
                                row.update(enrich_mac_fields(row.get("address")))
                        alerts = merge_alert_rows(tag_alerts, home_alerts, limit=100)
                        results = list(recent_rows)
                        observed = list(recent_rows)
                        history_hits = 0
                        geo_meta = None
                        report["home_alerts_meta"] = {
                            **(home_payload.get("meta") or {}),
                            "evaluated_at": home_payload.get("evaluated_at"),
                            "generated_at": home_payload.get("generated_at"),
                            "overview_build_ms": round((time.perf_counter() - t_home) * 1000, 1),
                        }
                    else:
                        with open_store() as store:
                            if is_mobile:
                                report, geo_meta = report_mobile_geotagged(
                                    store, at=now, rules=rules, miles=geo_miles
                                )
                            else:
                                report = store.report(at=now, rules=rules)
                        results = [enrich_row(r) for r in filter_results(report.get("results") or [], ssid_block)]
                        results = annotate_geo_alerts(results, geo_meta=geo_meta, mobile=bool(is_mobile))
                        attach_probe_history(results)
                        # Preserve period counts for Lingerers without lifetime/history DB scans
                        # on the Live hot path (those were multi-second and stacked under polls).
                        for row in results:
                            row["window_observations"] = row.get("observations")
                            row["window_time_buckets"] = row.get("time_buckets")
                            row["history"] = None
                        window_start = now - float(rules.window_seconds)
                        if mode_selected:
                            # History flags: keep, but only for alert rows (much smaller set).
                            alert_candidates = [r for r in results if r.get("state") != "observed"]
                            attach_history(alert_candidates, DB_PATH, window_start=window_start, now=now)
                        use_geo_boost = bool(is_mobile and geo_meta and geo_meta.get("geo_weighting_active"))
                        live_alerts = sort_rows(
                            [r for r in results if r.get("state") != "observed"],
                            sort,
                            geo_boost=use_geo_boost,
                        )[:100]
                        observed = [r for r in results if r.get("state") == "observed"]
                        history_hits = sum(1 for r in results if r.get("history"))

                        # Live Activity: soft presence Rules, ignore-filtered, ≥3 obs in lookback.
                        tag_rows: list[dict] = []
                        if mode_selected:
                            recent_rows, probes, presence, tag_rows = build_presence_lists(
                                at=now,
                                recent_secs=recent_secs,
                                ssid_recurrence=bool(cfg["ssid_recurrence"]),
                                ssid_block=ssid_block,
                                sort=sort,
                            )
                            # Keep storage/status from the alert report; presence is display-only.
                            if not report.get("storage") and presence.get("storage"):
                                report["storage"] = presence.get("storage")
                        else:
                            recent_rows = results
                            probes = []
                            tag_rows = list(results)
                        # Tagged hits: immediate alerts in ANY mode (includes 1–2 obs sightings).
                        tag_alerts = alert_rows_for_tagged_sightings(
                            tag_rows or (recent_rows + probes), TAGS_PATH
                        )
                        for row in tag_alerts:
                            if row.get("kind") != "ssid" and row.get("address"):
                                row.update(enrich_mac_fields(row.get("address")))
                        alerts = merge_alert_rows(tag_alerts, live_alerts, limit=100)

                if is_survey:
                    recent_secs = float(cfg.get("recent_window_seconds") or recent_display_seconds(cfg))
                    observed = recent_rows
                    history_hits = 0

                live_active = mode_selected and (not is_survey or survey_scanning)

                # Prefer sessions derived from storage sources (already in report).
                # Avoid full-table json_extract GROUP BY on every Live build.
                sessions = []
                seen_sess: set[str] = set()
                for src in (report.get("storage") or {}).get("sources") or []:
                    sess = src.get("session")
                    if not sess or sess in seen_sess:
                        continue
                    seen_sess.add(sess)
                    sessions.append(
                        {
                            "session": sess,
                            "first_seen": None,
                            "last_seen": src.get("last_packet_at") or src.get("checked_at"),
                            "observations": src.get("inserted") or src.get("rows_read"),
                        }
                    )
                sessions.sort(key=lambda s: float(s.get("last_seen") or 0), reverse=True)
                if not sessions:
                    sessions = list_sessions(DB_PATH)
                chrome = cached_chrome_status()
                overview_payload = {
                    "generated_at": now,
                    "rules": report.get("rules"),
                    "storage": report.get("storage"),
                    "excluded": report.get("excluded"),
                    "observed_identifiers": len(results),
                    "alert_count": len(alerts),
                    "probe_count": len(probes),
                    "history_hits": history_hits,
                    "sort": sort,
                    "sort_options": list(SORT_OPTIONS),
                    "alerts": alerts if live_active and not is_survey else [],
                    "probes": probes if live_active else [],
                    "recent": (
                        summarize_recent(recent_rows, 120, sort)
                        if live_active
                        else []
                    ),
                    "recent_window_seconds": recent_secs,
                    "recent_hours": cfg.get("recent_hours"),
                    "recent_minutes": cfg.get("recent_minutes"),
                    "live_activity_min_observations": LIVE_ACTIVITY_MIN_OBS,
                    "observed_sample": summarize_recent(observed, 30, sort) if live_active else [],
                    "services": chrome.get("services"),
                    "gps": chrome.get("gps"),
                    "wifi": chrome.get("wifi"),
                    "mobile_geo": geo_meta,
                    "settings": {**cfg, "sort": sort},
                    "mode": selected,
                    "mode_selected": mode_selected,
                    "needs_mode": not mode_selected,
                    "survey": survey,
                    "survey_gate": bool(is_survey and not survey_scanning),
                    "modes": [mode_public(m) for m in MODE_OPTIONS],
                    "data_help": DATA_HELP,
                    "session_help": SESSION_HELP,
                    "sessions": sessions,
                    "cross_trip": (
                        "survey_compare"
                        if is_survey
                        else ("history_flag" if mode_selected else "waiting_for_mode")
                    ),
                    "clear_preview": travel_clear_preview() if mode_selected and selected.get("show_clear_trip") else None,
                    "ignored_ssids": sorted(ssid_block),
                    "manuf_source": manuf_source(),
                    "probe_sync": probe_sync,
                    "interpretation": report.get("interpretation"),
                    "home_alerts_meta": report.get("home_alerts_meta"),
                    "tags_count": len(list_tags(TAGS_PATH)),
                    "overview_cache": "built",
                }
                live_since = time.time() - max(3600.0, float(overview_payload.get("recent_window_seconds") or 60))
                attach_bands_from_recent_capture(overview_payload.get("recent") or [], DB_PATH, since=live_since)
                attach_bands_from_recent_capture(overview_payload.get("probes") or [], DB_PATH, since=live_since)
                # Alerts are historical HOME digests — use observation packet refs, not the live capture window.
                attach_bands(
                    overview_payload.get("alerts") or [],
                    DB_PATH,
                    since=time.time() - 21 * 86400,
                )
                attach_bands_from_recent_capture(overview_payload.get("observed_sample") or [], DB_PATH, since=live_since)
                with _overview_lock:
                    _overview_cache[cache_key] = {
                        "at": time.time(),
                        "payload": overview_payload,
                        "building": False,
                    }
                return self._json(200, overview_payload)
            if url.path == "/api/regular":
                query = parse_qs(url.query)
                include_ignored = (query.get("include_ignored") or ["0"])[0].lower() in {
                    "1", "true", "yes", "on",
                }
                with open_store() as store:
                    known = store.known("list")
                payload = None
                last_lock = None
                for _attempt in range(5):
                    try:
                        payload = list_regular_devices(
                            DB_PATH,
                            known=known,
                            ignored_ssids=ignored_ssids(),
                            include_emerging=True,
                            include_ignored=include_ignored,
                        )
                        break
                    except sqlite3.OperationalError as exc:
                        last_lock = exc
                        if "locked" not in str(exc).lower():
                            raise
                        time.sleep(0.4)
                if payload is None:
                    raise last_lock or RuntimeError("regular list unavailable")
                for row in payload.get("regular", []) + payload.get("emerging", []):
                    if row.get("kind") == "mac" and row.get("address"):
                        row.update(enrich_mac_fields(row.get("address")))
                attach_bands_from_capture_logs(
                    (payload.get("regular") or []) + (payload.get("emerging") or []),
                    DB_PATH,
                    since=time.time() - 21 * 86400,
                )
                return self._json(200, payload)
            if url.path == "/api/regular/device":
                query = parse_qs(url.query)
                kind = normalize_kind((query.get("kind") or ["mac"])[0])
                key = (query.get("key") or query.get("address") or query.get("ssid") or [""])[0]
                if not key:
                    raise ValueError("key (or address/ssid) is required")
                with open_store() as store:
                    known = store.known("list")
                detail = entity_regularity_detail(
                    DB_PATH,
                    kind=kind,
                    key=key,
                    known=known,
                    ignored_ssids=ignored_ssids(),
                )
                if detail.get("kind") == "mac" and detail.get("address"):
                    detail.update(enrich_mac_fields(detail.get("address")))
                attach_bands_from_capture_logs([detail], DB_PATH, since=time.time() - 21 * 86400)
                return self._json(200, detail)
            if url.path == "/api/regular/day":
                query = parse_qs(url.query)
                kind = normalize_kind((query.get("kind") or ["mac"])[0])
                key = (query.get("key") or query.get("address") or query.get("ssid") or [""])[0]
                day = (query.get("day") or [""])[0]
                if not key or not day:
                    raise ValueError("key (or address/ssid) and day are required")
                return self._json(200, entity_day_chart(DB_PATH, kind=kind, key=key, day=day))
            if url.path == "/api/probe-history":
                sync = sync_from_cyt(DB_PATH)
                with open_store() as store:
                    known = store.known("list")
                devices = list_probe_devices(known=known)
                for device in devices:
                    device.update(enrich_mac_fields(device.get("address")))
                    device["kind"] = "mac"
                attach_bands_from_capture_logs(devices, DB_PATH, since=time.time() - 21 * 86400)
                return self._json(
                    200,
                    {
                        "generated_at": time.time(),
                        "sync": sync,
                        "device_count": len(devices),
                        "devices": devices,
                        "includes_ignored": True,
                        "note": (
                            "Every MAC that has ever probed a nonempty SSID in cyt.sqlite3, "
                            "with all SSIDs and first/last seen. Known/ignored MACs are included and flagged."
                        ),
                    },
                )
            if url.path == "/api/wigle/status":
                return self._json(200, wigle_credential_status())
            if url.path == "/api/wigle/test":
                return self._json(200, wigle_test_credentials())
            if url.path == "/api/hardware":
                hw = hardware_status()
                hw["gps"] = gps_status()
                hw["services"] = service_status()
                return self._json(200, hw)
            if url.path == "/api/settings/bundle":
                maybe_run_retention()
                cfg = settings()
                with open_store() as store:
                    storage = store.status()
                    known = store.known("list")
                return self._json(
                    200,
                    {
                        "settings": cfg,
                        "modes": [mode_public(m) for m in MODE_OPTIONS],
                        "mode": mode_public(),
                        "home": get_home(),
                        "travel": get_travel(),
                        "location_defaults": location_defaults(
                            mode=cfg.get("mode"), travel_session=cfg.get("travel_session")
                        ),
                        "hardware": hardware_status(),
                        "gps": gps_status(),
                        "wigle": wigle_credential_status(),
                        "services": service_status(),
                        "known": known,
                        "ignored_ssids": ignored_ssids(),
                        "manuf_source": manuf_source(),
                        "manuf_prefixes": len(load_manuf()),
                        "storage": storage,
                        "retention": retention_public_status(),
                        "display_timezone": "America/New_York",
                        "client_lan": {
                            "wifi": client_wifi_status(cfg),
                            "saved": wifi_saved(),
                            "hostname": hostname_status(),
                            "auto_switch": last_auto_switch(),
                            "auto_join": last_auto_join(),
                            "modes": list(MODE_OPTIONS),
                        },
                        "clear_preview": travel_clear_preview() if cfg.get("mode") == "TRAVEL" else None,
                        "paths": {
                            "settings": str(SETTINGS_PATH),
                            "wigle_env": str(Path(os.environ.get("WIGLE_ENV_FILE", str(ROOT / "wigle.env")))),
                            "map_locations": str(Path(os.environ.get("CYT_MAP_LOCATIONS", str(ROOT / "map_locations.json")))),
                            "gps_track": str(Path(os.environ.get("CYT_GPS_TRACK", str(ROOT / "gps_track.jsonl")))),
                            "probe_history": str(HISTORY_DB),
                            "kismet_logs": str(KISMET_LOG_DIR),
                            "db": str(DB_PATH),
                        },
                    },
                )
            if url.path == "/api/client-wifi":
                cfg = settings()
                return self._json(
                    200,
                    {
                        "status": client_wifi_status(cfg),
                        "saved": wifi_saved(),
                        "settings": cfg.get("client_wifi"),
                        "auto_switch": last_auto_switch(),
                        "auto_join": last_auto_join(),
                        "modes": list(MODE_OPTIONS),
                        "scan_keeps_association": True,
                    },
                )
            if url.path == "/api/client-wifi/scan":
                cfg = settings()
                # Soft scan on wlan0 — does not drop the current association.
                return self._json(200, wifi_scan(cfg, rescan=True))
            if url.path == "/api/hostname":
                cfg = settings()
                return self._json(
                    200,
                    {
                        "status": hostname_status(),
                        "settings": cfg.get("lan_hostname"),
                        "ui_hint": (
                            "Prefer http://CYT.local/ or http://<Pi-IP>/ on a phone hotspot. "
                            "Bare http://cyt is not mDNS and often resolves elsewhere."
                        ),
                    },
                )
            if url.path == "/api/seen":
                query = parse_qs(url.query)
                start_raw = (query.get("start") or [None])[0]
                end_raw = (query.get("end") or [None])[0]
                kind = (query.get("kind") or ["all"])[0]
                include_raw = str((query.get("include_ignored") or ["0"])[0]).strip().lower()
                include_ignored = include_raw in {"1", "true", "yes"}
                start_ts = parse_local_dt(start_raw)
                end_ts = parse_local_dt(end_raw, end_of_minute=True)
                if start_ts is None or end_ts is None:
                    d_start, d_end = default_range_bounds()
                    if start_ts is None:
                        start_ts = d_start
                    if end_ts is None:
                        end_ts = d_end
                with open_store() as store:
                    known = store.known("list")
                payload = list_seen_in_range(
                    DB_PATH,
                    start_ts=start_ts,
                    end_ts=end_ts,
                    known=known,
                    ignored_ssids=ignored_ssids(),
                    include_ignored=include_ignored,
                    kind=kind,
                )
                for row in payload.get("results") or []:
                    if row.get("kind") == "mac":
                        row.update(enrich_mac_fields(row.get("key")))
                attach_bands_from_capture_logs(
                    payload.get("results") or [],
                    DB_PATH,
                    since=float(start_ts),
                )
                return self._json(200, payload)
            if url.path == "/api/wigle/progress":
                return self._json(200, wigle_search_progress())
            if url.path == "/api/map/defaults":
                cfg = settings()
                return self._json(
                    200,
                    location_defaults(mode=cfg.get("mode"), travel_session=cfg.get("travel_session")),
                )
            if url.path == "/api/map/home":
                home = get_home()
                return self._json(200, {"home": home})
            if url.path == "/api/map/travel":
                return self._json(200, {"travel": get_travel()})
            if url.path == "/api/wigle/search":
                query = parse_qs(url.query)
                ssid = (query.get("ssid") or [""])[0]
                date_from = (query.get("from") or query.get("date_from") or [None])[0]
                date_to = (query.get("to") or query.get("date_to") or [None])[0]
                force_raw = str((query.get("force") or ["0"])[0]).strip().lower()
                force = force_raw in {"1", "true", "yes"}

                def _opt_float(key: str):
                    raw = (query.get(key) or [None])[0]
                    if raw is None or str(raw).strip() == "":
                        return None
                    return float(raw)

                lat = _opt_float("lat")
                lon = _opt_float("lon")
                radius = _opt_float("radius_miles") or _opt_float("radius")
                try:
                    result = wigle_search_ssid(
                        ssid,
                        date_from=date_from or None,
                        date_to=date_to or None,
                        force=force,
                        lat=lat,
                        lon=lon,
                        radius_miles=radius,
                        latrange1=_opt_float("latrange1"),
                        latrange2=_opt_float("latrange2"),
                        longrange1=_opt_float("longrange1"),
                        longrange2=_opt_float("longrange2"),
                    )
                except TimeoutError as exc:
                    return self._json(
                        504,
                        {
                            "ok": False,
                            "error": str(exc),
                            "error_kind": "timeout",
                            "message": f"Search timed out: {exc}",
                        },
                    )
                except (PermissionError, RuntimeError, OSError, ValueError) as exc:
                    text = str(exc)
                    kind = "error"
                    low = text.lower()
                    if "timed out" in low or "timeout" in low:
                        kind = "timeout"
                    elif "rate limit" in low or "429" in low:
                        kind = "rate_limit"
                    elif "401" in low or "auth" in low:
                        kind = "auth"
                    return self._json(
                        400,
                        {
                            "ok": False,
                            "error": text,
                            "error_kind": kind,
                            "message": text,
                        },
                    )
                # missing_credentials stays HTTP 200 so the map UI can render the setup message
                return self._json(200, result)
            if url.path == "/api/survey":
                return self._json(
                    200,
                    {
                        **survey_public(),
                        "mode": settings().get("mode"),
                        "gps": _gps_for_survey(),
                    },
                )
            if url.path == "/api/survey/compare":
                query = parse_qs(url.query)
                case_id = (query.get("case_id") or [None])[0]
                payload = survey_compare_case(DB_PATH, case_id)
                attach_bands_from_capture_logs(
                    (payload.get("shared") or []) + (payload.get("unique") or []),
                    DB_PATH,
                    since=time.time() - 21 * 86400,
                )
                return self._json(200, payload)
            if url.path == "/api/travel/clear-preview":
                return self._json(200, travel_clear_preview())
            self._json(404, {"error": "not found"})
        except (BrokenPipeError, ConnectionResetError):
            with _overview_lock:
                for key, ent in list(_overview_cache.items()):
                    if ent.get("building"):
                        _overview_cache[key] = {**ent, "building": False}
            return
        except (ValueError, sqlite3.Error, OSError, json.JSONDecodeError, PermissionError, RuntimeError) as exc:
            with _overview_lock:
                for key, ent in list(_overview_cache.items()):
                    if ent.get("building"):
                        _overview_cache[key] = {**ent, "building": False}
            try:
                self._json(400, {"error": str(exc), "error_kind": "error", "ok": False, "message": str(exc)})
            except (BrokenPipeError, ConnectionResetError):
                return

    def do_POST(self):
        url = urlsplit(self.path)
        try:
            payload = self._read_json()
            if url.path == "/api/settings":
                # Mode switch applies full preset (takes precedence).
                if "mode" in payload and payload.get("mode") is not None:
                    current = apply_mode(payload["mode"], manual=True)
                    return self._json(
                        200,
                        {
                            **current,
                            "mode_info": mode_public(current["mode"]),
                            "manual_lock": manual_mode_lock_status(),
                        },
                    )

                current = settings()
                for key in ("window_seconds", "bucket_seconds", "min_span_seconds"):
                    if key in payload:
                        current[key] = float(payload[key])
                if "min_buckets" in payload:
                    current["min_buckets"] = int(payload["min_buckets"])
                if "ssid_recurrence" in payload:
                    current["ssid_recurrence"] = bool(payload["ssid_recurrence"])
                if "mobile_geo_separation_miles" in payload:
                    current["mobile_geo_separation_miles"] = clamp_geo_miles(
                        payload["mobile_geo_separation_miles"]
                    )
                if "recent_hours" in payload or "recent_minutes" in payload:
                    h, m = clamp_recent_hm(
                        payload.get("recent_hours", current.get("recent_hours", 0)),
                        payload.get("recent_minutes", current.get("recent_minutes", 1)),
                    )
                    current["recent_hours"] = h
                    current["recent_minutes"] = m
                    current["recent_window_seconds"] = float(h * 3600 + m * 60)
                if "sort" in payload:
                    sort = str(payload["sort"])
                    if sort not in SORT_OPTIONS:
                        raise ValueError(f"sort must be one of {', '.join(SORT_OPTIONS)}")
                    current["sort"] = sort
                hostname_changed = False
                if "client_wifi" in payload:
                    current["client_wifi"] = normalize_wifi_settings(payload.get("client_wifi"))
                if "lan_hostname" in payload:
                    new_host = normalize_hostname_settings(payload.get("lan_hostname"))
                    old_host = current.get("lan_hostname") or {}
                    hostname_changed = (
                        new_host.get("enabled") != old_host.get("enabled")
                        or new_host.get("hostname") != old_host.get("hostname")
                    )
                    current["lan_hostname"] = new_host
                # Validate via Rules construction
                Rules(
                    window_seconds=current["window_seconds"],
                    bucket_seconds=current["bucket_seconds"],
                    min_buckets=current["min_buckets"],
                    min_span_seconds=current["min_span_seconds"],
                    ssid_recurrence=current["ssid_recurrence"],
                )
                if not 60 <= current["window_seconds"] <= 86400:
                    raise ValueError("window_seconds must be 60 to 86400")
                # Drop derived field from disk (recomputed on load).
                to_save = {k: v for k, v in current.items() if k != "recent_window_seconds"}
                save_json(SETTINGS_PATH, to_save)
                clear_overview_cache()
                result = settings()
                if hostname_changed:
                    result["hostname_apply"] = ensure_hostname_from_settings(result)
                return self._json(200, result)

            if url.path == "/api/client-wifi/connect":
                cfg = settings()
                ssid = str(payload.get("ssid") or "").strip()
                if not ssid:
                    raise ValueError("ssid is required")
                password = payload.get("password")
                password_arg = None if password is None or str(password) == "" else str(password)
                result = wifi_connect(ssid, password_arg, settings=cfg)
                wifi_enable_autoconnect(cfg)
                # Immediate mode switch if mapped.
                maybe_auto_switch_mode(settings, apply_mode)
                return self._json(
                    200,
                    {
                        **result,
                        "auto_switch": last_auto_switch(),
                        "auto_join": last_auto_join(),
                        "status": client_wifi_status(cfg),
                    },
                )

            if url.path == "/api/client-wifi/disconnect":
                cfg = settings()
                result = wifi_disconnect(settings=cfg)
                return self._json(200, result)

            if url.path == "/api/client-wifi/forget":
                target = str(payload.get("ssid") or payload.get("uuid") or "").strip()
                if not target:
                    raise ValueError("ssid or uuid is required")
                result = wifi_forget(target)
                # Also drop from mode map if present
                cfg = settings()
                wifi_cfg = normalize_wifi_settings(cfg.get("client_wifi"))
                wifi_cfg["networks"] = [n for n in wifi_cfg["networks"] if n["ssid"] != target]
                cfg["client_wifi"] = wifi_cfg
                to_save = {k: v for k, v in cfg.items() if k != "recent_window_seconds"}
                save_json(SETTINGS_PATH, to_save)
                return self._json(200, {**result, "settings": settings().get("client_wifi")})

            if url.path == "/api/hostname":
                cfg = settings()
                host_cfg = normalize_hostname_settings(
                    {
                        **(cfg.get("lan_hostname") or {}),
                        **{k: payload[k] for k in ("enabled", "hostname") if k in payload},
                    }
                )
                cfg["lan_hostname"] = host_cfg
                to_save = {k: v for k, v in cfg.items() if k != "recent_window_seconds"}
                save_json(SETTINGS_PATH, to_save)
                applied = ensure_hostname_from_settings(settings())
                return self._json(200, {"ok": True, "settings": settings().get("lan_hostname"), "applied": applied, "status": hostname_status()})

            if url.path == "/api/wigle/credentials":
                name = str(payload.get("api_name") or "").strip()
                token = payload.get("api_token")
                # Empty string means "keep existing token"; None also keep.
                token_arg = None if token is None or str(token).strip() == "" else str(token)
                result = wigle_save_credentials(api_name=name, api_token=token_arg)
                return self._json(200, result)

            if url.path == "/api/mode":
                current = apply_mode(payload.get("mode"), manual=True)
                return self._json(
                    200,
                    {
                        **current,
                        "mode_info": mode_public(current["mode"]),
                        "manual_lock": manual_mode_lock_status(),
                    },
                )

            if url.path == "/api/survey/case":
                action = str(payload.get("action") or "create").lower()
                if action == "create":
                    return self._json(200, survey_create_case(str(payload.get("name") or "")))
                if action == "select":
                    return self._json(200, survey_select_case(str(payload.get("case_id") or "")))
                raise ValueError("action must be create or select")

            if url.path == "/api/survey/site":
                action = str(payload.get("action") or "create").lower()
                case_id = str(payload.get("case_id") or "")
                if action == "create":
                    fix = latest_fix_coords(max_age=180.0)
                    lat = float(payload["lat"]) if payload.get("lat") is not None else (fix["lat"] if fix else None)
                    lon = float(payload["lon"]) if payload.get("lon") is not None else (fix["lon"] if fix else None)
                    return self._json(
                        200,
                        survey_create_site(
                            case_id,
                            str(payload.get("name") or ""),
                            address=payload.get("address"),
                            lat=lat,
                            lon=lon,
                            gps_source="hardware" if fix and lat is not None else None,
                        ),
                    )
                if action == "select":
                    return self._json(
                        200,
                        survey_select_site(case_id, str(payload.get("site_id") or "")),
                    )
                if action == "update_location":
                    fix = latest_fix_coords(max_age=180.0)
                    lat = float(payload["lat"]) if payload.get("lat") is not None else None
                    lon = float(payload["lon"]) if payload.get("lon") is not None else None
                    if lat is None and lon is None and fix:
                        lat, lon = fix["lat"], fix["lon"]
                    return self._json(
                        200,
                        survey_update_site_location(
                            case_id,
                            str(payload.get("site_id") or ""),
                            address=payload.get("address"),
                            lat=lat,
                            lon=lon,
                            gps_source="hardware" if lat is not None and lon is not None else None,
                        ),
                    )
                raise ValueError("action must be create, select, or update_location")

            if url.path == "/api/survey/scan/start":
                return self._json(200, start_survey_scan(payload))

            if url.path == "/api/survey/scan/stop":
                return self._json(200, stop_survey_scan())

            if url.path == "/api/baseline":
                include_ssids = bool(payload.get("include_ssids", True))
                result = ignore_all_seen(include_ssids=include_ssids)
                return self._json(200, result)

            if url.path == "/api/ignore-alerts":
                include_ssids = bool(payload.get("include_ssids", True))
                result = ignore_current_alerts(include_ssids=include_ssids)
                return self._json(200, result)

            if url.path == "/api/tags":
                action = str(payload.get("action") or "add").strip().lower()
                if action in {"add", "create", "upsert"}:
                    entry = add_tag(
                        TAGS_PATH,
                        kind=str(payload.get("kind") or "mac"),
                        key=str(payload.get("key") or payload.get("address") or payload.get("ssid") or ""),
                        label=payload.get("label"),
                        note=payload.get("note"),
                    )
                    clear_overview_cache()
                    return self._json(200, {"ok": True, "tag": entry, "tags": list_tags(TAGS_PATH)})
                if action in {"remove", "delete"}:
                    removed = remove_tag(
                        TAGS_PATH,
                        tag_id=payload.get("id") or payload.get("tag_id"),
                        kind=payload.get("kind"),
                        key=payload.get("key") or payload.get("address") or payload.get("ssid"),
                    )
                    clear_overview_cache()
                    return self._json(200, {"ok": removed, "tags": list_tags(TAGS_PATH)})
                raise ValueError("action must be add or remove")

            if url.path == "/api/home-alerts/refresh":
                # Non-blocking: evaluator runs in a background thread so Live polls stay fast.
                sync = bool(payload.get("sync"))
                if sync:
                    result = refresh_home_alerts(
                        DB_PATH,
                        HOME_ALERTS_PATH,
                        ignored_macs=ignored_mac_set(),
                        ignored_ssids=set(ignored_ssids()),
                    )
                    clear_overview_cache()
                    return self._json(200, {**result, "status": "done", "refresh": manual_refresh_status()})
                started = request_manual_refresh(
                    DB_PATH,
                    HOME_ALERTS_PATH,
                    ignored_macs_fn=lambda: list(ignored_mac_set()),
                    ignored_ssids_fn=ignored_ssids,
                    on_done=lambda _payload: clear_overview_cache(),
                )
                return self._json(200, started)

            if url.path == "/api/travel/clear":
                result = clear_travel_data(
                    scope=str(payload.get("scope") or "session"),
                    confirm=str(payload.get("confirm") or ""),
                )
                return self._json(200, result)

            if url.path == "/api/map/home":
                address = str(payload.get("address") or "").strip()
                if not address:
                    raise ValueError("address is required")
                home = set_home(address)
                cfg = settings()
                return self._json(
                    200,
                    {
                        "home": home,
                        "defaults": location_defaults(
                            mode=cfg.get("mode"), travel_session=cfg.get("travel_session")
                        ),
                    },
                )

            if url.path == "/api/map/travel":
                cfg = settings()
                if payload.get("clear"):
                    cleared = clear_travel_location()
                    return self._json(
                        200,
                        {
                            **cleared,
                            "defaults": location_defaults(
                                mode=cfg.get("mode"), travel_session=cfg.get("travel_session")
                            ),
                        },
                    )
                address = str(payload.get("address") or "").strip()
                if not address:
                    raise ValueError("address is required")
                travel = set_travel(address, session=cfg.get("travel_session"))
                return self._json(
                    200,
                    {
                        "travel": travel,
                        "defaults": location_defaults(
                            mode=cfg.get("mode"), travel_session=cfg.get("travel_session")
                        ),
                    },
                )

            if url.path == "/api/known":
                action = payload.get("action")
                if action not in {"add", "remove", "list"}:
                    raise ValueError("action must be add, remove, or list")
                if action == "list":
                    with open_store() as store:
                        return self._json(200, {"known": store.known("list"), "ignored_ssids": ignored_ssids()})
                protocol = payload.get("protocol") or "wifi"
                mac = normalize_mac(payload.get("address"))
                label = str(payload.get("label") or "")
                with open_store() as store:
                    known = store.known(action, protocol, mac, label)
                return self._json(200, {"known": known, "ignored_ssids": ignored_ssids()})

            if url.path == "/api/ignored-ssids":
                action = payload.get("action")
                ssid = str(payload.get("ssid") or "").strip()
                current = ignored_ssids()
                if action == "add":
                    if not ssid:
                        raise ValueError("ssid is required")
                    if ssid not in current:
                        current.append(ssid)
                    save_json(IGNORED_SSIDS_PATH, sorted(current))
                elif action == "remove":
                    if not ssid:
                        raise ValueError("ssid is required")
                    current = [s for s in current if s != ssid]
                    save_json(IGNORED_SSIDS_PATH, current)
                elif action == "list":
                    pass
                else:
                    raise ValueError("action must be add, remove, or list")
                return self._json(200, {"ignored_ssids": ignored_ssids()})

            if url.path == "/api/ignore/clear":
                removed_macs = 0
                with open_store() as store:
                    for entry in list(store.known("list")):
                        store.known("remove", entry.get("protocol") or "wifi", entry.get("address"))
                        removed_macs += 1
                removed_ssids = len(ignored_ssids())
                save_json(IGNORED_SSIDS_PATH, [])
                return self._json(
                    200,
                    {
                        "ok": True,
                        "removed_macs": removed_macs,
                        "removed_ssids": removed_ssids,
                        "known": [],
                        "ignored_ssids": [],
                    },
                )

            self._json(404, {"error": "not found"})
        except (ValueError, sqlite3.Error, OSError, json.JSONDecodeError, TypeError, KeyError) as exc:
            self._json(400, {"error": str(exc)})


def _persist_manual_mode_lock(payload: dict | None) -> None:
    cfg = settings()
    if payload:
        cfg["manual_mode_lock"] = {
            "mode": payload.get("mode"),
            "until": float(payload.get("until") or 0),
        }
    else:
        cfg.pop("manual_mode_lock", None)
    to_save = {k: v for k, v in cfg.items() if k != "recent_window_seconds"}
    save_json(SETTINGS_PATH, to_save)


def main():
    SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    if not SETTINGS_PATH.exists():
        save_json(SETTINGS_PATH, DEFAULT_SETTINGS)
    if not IGNORED_SSIDS_PATH.exists():
        save_json(IGNORED_SSIDS_PATH, [])

    set_manual_mode_lock_persister(_persist_manual_mode_lock)
    try:
        restore_manual_mode_lock(settings().get("manual_mode_lock"))
    except Exception as exc:  # noqa: BLE001
        print(f"manual_mode_lock restore failed: {exc}", flush=True)

    maybe_run_retention(force=True)

    try:
        start_home_alert_worker(
            db_path=DB_PATH,
            store_path=HOME_ALERTS_PATH,
            ignored_macs_fn=lambda: list(ignored_mac_set()),
            ignored_ssids_fn=ignored_ssids,
            run_immediately=True,
        )
    except Exception as exc:  # noqa: BLE001
        print(f"home_alerts worker failed to start: {exc}", flush=True)

    boot = boot_collection_policy()
    print(f"boot_collection_policy: {boot.get('action')} mode={boot.get('mode')}", flush=True)

    try:
        host_boot = ensure_hostname_from_settings(settings())
        print(f"lan_hostname: {host_boot}", flush=True)
    except Exception as exc:  # noqa: BLE001
        print(f"lan_hostname boot failed: {exc}", flush=True)

    start_client_wifi_poller(settings, apply_mode)

    stopped = False

    def stop(*_):
        nonlocal stopped
        stopped = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    servers: list[ThreadingHTTPServer] = []
    for port in PORTS:
        try:
            server = ThreadingHTTPServer((HOST, port), Handler)
            server.timeout = 0.5
            servers.append(server)
            print(f"CYT UI listening: http://{HOST}:{port}/ (db={DB_PATH})", flush=True)
        except OSError as exc:
            print(f"CYT UI bind failed on {HOST}:{port}: {exc}", flush=True)
            if port == 80:
                print(
                    "hint: port 80 needs CAP_NET_BIND_SERVICE (cyt-ui.service AmbientCapabilities) "
                    "or set CYT_UI_ALSO_PORT80=0",
                    flush=True,
                )
    if not servers:
        raise SystemExit("CYT UI: no listen ports available")
    print(
        "CYT UI URLs: http://CYT/ · http://CYT.local/ · "
        + " · ".join(f"http://CYT:{p}/" for p in PORTS)
        + " (3424 kept for port-forward)",
        flush=True,
    )
    try:
        while not stopped:
            readable, _, _ = select.select(servers, [], [], 0.5)
            for server in readable:
                server.handle_request()
    finally:
        for server in servers:
            server.server_close()


if __name__ == "__main__":
    main()
