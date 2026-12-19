"""HOME background alerts — same-day multi-visit + multi-day/week recurrence.

Evaluator scans cyt.sqlite3 (every 30 minutes by default), persists alert rows for Live.
Ignored MACs / probe SSIDs are excluded. Display/alert store only — does not change
Kismet capture or the main observation DB schema.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

DISPLAY_TZ = ZoneInfo("America/New_York")

# Lookback and thresholds for linger-like / multi-period HOME alerts.
LOOKBACK_DAYS = 21
MIN_DISTINCT_DAYS = 2  # multi-day recurrence (raises naturally as history grows)
MIN_DISTINCT_WEEKS = 2
MIN_OBSERVATIONS = 15
# Same-day: come back multiple times in one calendar day (America/New_York).
SAME_DAY_MIN_VISITS = 2
SAME_DAY_VISIT_GAP_SECONDS = 30 * 60  # quiet ≥30m starts a new visit
SAME_DAY_MIN_OBS = 8
# Continuous linger-like fallback (dense activity over ≥1h).
LINGER_OBS = 100
LINGER_SPAN_SECONDS = 3600
ACTIVE_WITHIN_DAYS = 7
EVAL_INTERVAL_SECONDS = 1800  # 30 minutes
MAX_ALERTS = 100

_lock = threading.Lock()
_worker_started = False
_store_path: Path | None = None
_db_path: Path | None = None
_ignored_macs_fn = None
_ignored_ssids_fn = None
_manual_refresh_lock = threading.Lock()
_manual_refresh_running = False
_manual_refresh_started_at: float | None = None
_manual_refresh_finished_at: float | None = None
_manual_refresh_error: str | None = None


def default_store_path(cyt_home: Path) -> Path:
    return Path(cyt_home) / "home_alerts.json"


def _day_key(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), DISPLAY_TZ).date().isoformat()


def _week_key(ts: float) -> str:
    dt = datetime.fromtimestamp(float(ts), DISPLAY_TZ).date()
    iso = dt.isocalendar()
    return f"{iso.year}-W{iso.week:02d}"


def load_store(path: Path) -> dict:
    if not path.exists():
        return {
            "version": 1,
            "generated_at": None,
            "evaluated_at": None,
            "alerts": [],
            "meta": {},
        }
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {
            "version": 1,
            "generated_at": None,
            "evaluated_at": None,
            "alerts": [],
            "meta": {"error": "unreadable store"},
        }
    if not isinstance(data, dict):
        return {"version": 1, "generated_at": None, "evaluated_at": None, "alerts": [], "meta": {}}
    data.setdefault("alerts", [])
    data.setdefault("meta", {})
    return data


def save_store(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def _note_visit(slot: dict, day: str, ts: float) -> None:
    """Cluster observations into same-day visits (gap ≥ SAME_DAY_VISIT_GAP_SECONDS)."""
    visits = slot.setdefault("day_visits", {})
    cur = visits.get(day)
    if cur is None:
        visits[day] = {"count": 1, "last_ts": ts, "obs": 1}
        return
    if ts - float(cur["last_ts"]) >= SAME_DAY_VISIT_GAP_SECONDS:
        cur["count"] = int(cur["count"]) + 1
    cur["last_ts"] = ts
    cur["obs"] = int(cur["obs"]) + 1


def _best_same_day_visits(agg: dict) -> tuple[str | None, int, int]:
    """Return (day, visit_count, day_obs) for the strongest same-day multi-visit pattern."""
    best: tuple[str | None, int, int] = (None, 0, 0)
    for day, visit in (agg.get("day_visits") or {}).items():
        count = int(visit.get("count") or 0)
        obs = int(visit.get("obs") or 0)
        if count > best[1] or (count == best[1] and obs > best[2]):
            best = (day, count, obs)
    return best


def _row_from_agg(kind: str, key: str, agg: dict) -> dict:
    days = sorted(agg["days"])
    weeks = sorted(agg["weeks"])
    first_seen = agg["first"]
    last_seen = agg["last"]
    observations = agg["obs"]
    same_day, same_visits, same_day_obs = _best_same_day_visits(agg)
    reason_parts = []
    if same_day and same_visits >= SAME_DAY_MIN_VISITS and same_day_obs >= SAME_DAY_MIN_OBS:
        reason_parts.append(f"same-day {same_visits} visits ({same_day})")
    if len(days) >= MIN_DISTINCT_DAYS:
        reason_parts.append(f"{len(days)} days")
    if len(weeks) >= MIN_DISTINCT_WEEKS:
        reason_parts.append(f"{len(weeks)} weeks")
    if observations >= LINGER_OBS and (last_seen - first_seen) >= LINGER_SPAN_SECONDS:
        reason_parts.append(f"linger {observations} obs")
    elif observations >= MIN_OBSERVATIONS:
        reason_parts.append(f"{observations} obs")
    reason = "multi-period · " + ", ".join(reason_parts) if reason_parts else "multi-period"
    base = {
        "kind": "ssid" if kind == "ssid" else "address",
        "match_kind": "directed_ssid" if kind == "ssid" else "address",
        "protocol": "wifi_ssid" if kind == "ssid" else "wifi",
        "state": "home_recurring",
        "alert_source": "home_background",
        "observations": observations,
        "time_buckets": max(len(days), same_visits),
        "span_seconds": max(0.0, last_seen - first_seen),
        "first_seen": first_seen,
        "last_seen": last_seen,
        "window_observations": observations,
        "window_time_buckets": max(len(days), same_visits),
        "directed_ssids": sorted(agg.get("ssids") or [])[:40] if kind != "ssid" else [key],
        "all_probe_names": sorted(agg.get("ssids") or [])[:40] if kind != "ssid" else [key],
        "all_probes": [],
        "home_days": days,
        "home_weeks": weeks,
        "home_same_day": same_day,
        "home_same_day_visits": same_visits,
        "home_reason": reason,
        "label": key,
    }
    if kind == "ssid":
        base["ssid"] = key
        base["address"] = key
        base["contributor_addresses"] = sorted(agg.get("macs") or [])[:40]
    else:
        base["address"] = key
    return base


def evaluate_home_alerts(
    db_path: Path,
    *,
    ignored_macs: set[str] | None = None,
    ignored_ssids: set[str] | None = None,
    now: float | None = None,
) -> dict:
    """Scan recent weeks of observations; return persistable HOME alert payload."""
    now = time.time() if now is None else float(now)
    ignored_macs = {(m or "").upper() for m in (ignored_macs or set()) if m}
    ignored_ssids = {s for s in (ignored_ssids or set()) if s}
    start_ts = now - LOOKBACK_DAYS * 86400
    active_after = now - ACTIVE_WITHIN_DAYS * 86400

    mac_agg: dict[str, dict] = {}
    ssid_agg: dict[str, dict] = {}

    conn = sqlite3.connect(str(db_path), timeout=60)
    try:
        conn.execute("PRAGMA busy_timeout=60000")
        cur = conn.execute(
            """
            SELECT address, observed_at, body
            FROM observations
            WHERE protocol = 'wifi'
              AND observed_at BETWEEN ? AND ?
              AND (
                json_extract(body, '$.session') IS NULL
                OR json_extract(body, '$.session') = ''
                OR json_extract(body, '$.session') = 'home'
              )
            ORDER BY observed_at
            """,
            (start_ts, now),
        )
        scanned = 0
        for address, observed_at, body_raw in cur:
            scanned += 1
            ts = float(observed_at)
            addr = (address or "").upper()
            try:
                body = json.loads(body_raw) if body_raw else {}
            except json.JSONDecodeError:
                body = {}
            # Prefer HOME ingest session when tagged; still count untagged legacy rows.
            session = body.get("session")
            if session not in (None, "", "home"):
                continue

            day = _day_key(ts)
            week = _week_key(ts)

            if addr and addr not in ignored_macs:
                slot = mac_agg.get(addr)
                if slot is None:
                    slot = {
                        "first": ts,
                        "last": ts,
                        "obs": 0,
                        "days": set(),
                        "weeks": set(),
                        "ssids": set(),
                        "day_visits": {},
                    }
                    mac_agg[addr] = slot
                _note_visit(slot, day, ts)
                slot["last"] = ts
                slot["obs"] += 1
                slot["days"].add(day)
                slot["weeks"].add(week)

            if body.get("kind") == "probe" and isinstance(body.get("ssid"), str):
                ssid = body["ssid"].strip()
                if ssid and ssid not in ignored_ssids:
                    slot = ssid_agg.get(ssid)
                    if slot is None:
                        slot = {
                            "first": ts,
                            "last": ts,
                            "obs": 0,
                            "days": set(),
                            "weeks": set(),
                            "macs": set(),
                            "day_visits": {},
                        }
                        ssid_agg[ssid] = slot
                    _note_visit(slot, day, ts)
                    slot["last"] = ts
                    slot["obs"] += 1
                    slot["days"].add(day)
                    slot["weeks"].add(week)
                    if addr and addr not in ignored_macs:
                        slot["macs"].add(addr)
                        if addr in mac_agg:
                            mac_agg[addr]["ssids"].add(ssid)
    finally:
        conn.close()

    def _qualifies(agg: dict) -> bool:
        days_n = len(agg["days"])
        weeks_n = len(agg["weeks"])
        span = max(0.0, agg["last"] - agg["first"])
        multi_day = days_n >= MIN_DISTINCT_DAYS and agg["obs"] >= MIN_OBSERVATIONS
        multi_week = weeks_n >= MIN_DISTINCT_WEEKS and days_n >= MIN_DISTINCT_DAYS
        linger_like = agg["obs"] >= LINGER_OBS and span >= LINGER_SPAN_SECONDS
        same_day = False
        for visit in (agg.get("day_visits") or {}).values():
            if (
                int(visit.get("count") or 0) >= SAME_DAY_MIN_VISITS
                and int(visit.get("obs") or 0) >= SAME_DAY_MIN_OBS
            ):
                same_day = True
                break
        return bool(multi_day or multi_week or linger_like or same_day)

    alerts: list[dict] = []
    for addr, agg in mac_agg.items():
        if agg["last"] < active_after:
            continue
        if not _qualifies(agg):
            continue
        alerts.append(_row_from_agg("mac", addr, agg))

    for ssid, agg in ssid_agg.items():
        if agg["last"] < active_after:
            continue
        if not _qualifies(agg):
            continue
        alerts.append(_row_from_agg("ssid", ssid, agg))

    alerts.sort(key=lambda r: (-(r.get("last_seen") or 0), -(r.get("observations") or 0)))
    truncated = len(alerts) > MAX_ALERTS
    alerts = alerts[:MAX_ALERTS]
    return {
        "version": 1,
        "generated_at": now,
        "evaluated_at": now,
        "alerts": alerts,
        "meta": {
            "lookback_days": LOOKBACK_DAYS,
            "min_distinct_days": MIN_DISTINCT_DAYS,
            "min_distinct_weeks": MIN_DISTINCT_WEEKS,
            "min_observations": MIN_OBSERVATIONS,
            "active_within_days": ACTIVE_WITHIN_DAYS,
            "scanned_observations": scanned,
            "candidates_macs": len(mac_agg),
            "candidates_ssids": len(ssid_agg),
            "count": len(alerts),
            "truncated": truncated,
            "timezone": "America/New_York",
            "same_day_min_visits": SAME_DAY_MIN_VISITS,
            "same_day_visit_gap_seconds": SAME_DAY_VISIT_GAP_SECONDS,
            "same_day_min_obs": SAME_DAY_MIN_OBS,
            "note": (
                "HOME background alerts: same-day multi-visit (come back ≥2 times with ≥30m gaps) "
                "plus multi-day / multi-week recurrence over the store "
                "(not the live 4h poll window). Non-ignored only."
            ),
        },
    }


def refresh_home_alerts(
    db_path: Path,
    store_path: Path,
    *,
    ignored_macs: set[str] | None = None,
    ignored_ssids: set[str] | None = None,
) -> dict:
    payload = evaluate_home_alerts(
        db_path, ignored_macs=ignored_macs, ignored_ssids=ignored_ssids
    )
    save_store(store_path, payload)
    return payload


def read_home_alerts(store_path: Path) -> dict:
    return load_store(store_path)


def manual_refresh_status() -> dict:
    with _manual_refresh_lock:
        return {
            "running": _manual_refresh_running,
            "started_at": _manual_refresh_started_at,
            "finished_at": _manual_refresh_finished_at,
            "error": _manual_refresh_error,
            "interval_seconds": EVAL_INTERVAL_SECONDS,
        }


def request_manual_refresh(
    db_path: Path,
    store_path: Path,
    *,
    ignored_macs_fn=None,
    ignored_ssids_fn=None,
    on_done=None,
) -> dict:
    """Start a background HOME evaluate (non-blocking). Idempotent while running."""
    global _manual_refresh_running, _manual_refresh_started_at, _manual_refresh_finished_at, _manual_refresh_error
    with _manual_refresh_lock:
        if _manual_refresh_running:
            return {
                "ok": True,
                "status": "busy",
                "running": True,
                "started_at": _manual_refresh_started_at,
                "interval_seconds": EVAL_INTERVAL_SECONDS,
            }
        _manual_refresh_running = True
        _manual_refresh_started_at = time.time()
        _manual_refresh_finished_at = None
        _manual_refresh_error = None

    def _run():
        global _manual_refresh_running, _manual_refresh_finished_at, _manual_refresh_error
        try:
            macs = set(ignored_macs_fn() or []) if ignored_macs_fn else set()
            ssids = set(ignored_ssids_fn() or []) if ignored_ssids_fn else set()
            payload = refresh_home_alerts(
                Path(db_path), Path(store_path), ignored_macs=macs, ignored_ssids=ssids
            )
            if on_done:
                try:
                    on_done(payload)
                except Exception as exc:  # noqa: BLE001
                    print(f"home_alerts: on_done failed: {exc}", flush=True)
            print(
                f"home_alerts: manual refresh done count={len(payload.get('alerts') or [])}",
                flush=True,
            )
        except Exception as exc:  # noqa: BLE001
            _manual_refresh_error = str(exc)
            print(f"home_alerts: manual refresh failed: {exc}", flush=True)
        finally:
            with _manual_refresh_lock:
                _manual_refresh_running = False
                _manual_refresh_finished_at = time.time()

    threading.Thread(target=_run, name="cyt-home-alerts-manual", daemon=True).start()
    return {
        "ok": True,
        "status": "started",
        "running": True,
        "started_at": _manual_refresh_started_at,
        "interval_seconds": EVAL_INTERVAL_SECONDS,
    }


def _worker_loop() -> None:
    while True:
        try:
            if _db_path and _store_path:
                ignored_macs = set()
                ignored_ssids = set()
                if _ignored_macs_fn:
                    try:
                        ignored_macs = set(_ignored_macs_fn() or [])
                    except Exception:  # noqa: BLE001
                        ignored_macs = set()
                if _ignored_ssids_fn:
                    try:
                        ignored_ssids = set(_ignored_ssids_fn() or [])
                    except Exception:  # noqa: BLE001
                        ignored_ssids = set()
                refresh_home_alerts(
                    _db_path,
                    _store_path,
                    ignored_macs=ignored_macs,
                    ignored_ssids=ignored_ssids,
                )
        except Exception as exc:  # noqa: BLE001
            print(f"home_alerts worker error: {exc}", flush=True)
        time.sleep(EVAL_INTERVAL_SECONDS)


def start_home_alert_worker(
    *,
    db_path: Path,
    store_path: Path,
    ignored_macs_fn=None,
    ignored_ssids_fn=None,
    run_immediately: bool = True,
) -> None:
    """Start daemon background evaluator (idempotent). Default interval: 30 minutes."""
    global _worker_started, _store_path, _db_path, _ignored_macs_fn, _ignored_ssids_fn
    with _lock:
        if _worker_started:
            return
        _worker_started = True
        _db_path = Path(db_path)
        _store_path = Path(store_path)
        _ignored_macs_fn = ignored_macs_fn
        _ignored_ssids_fn = ignored_ssids_fn
    if run_immediately:

        def _boot():
            try:
                macs = set(ignored_macs_fn() or []) if ignored_macs_fn else set()
                ssids = set(ignored_ssids_fn() or []) if ignored_ssids_fn else set()
                refresh_home_alerts(
                    Path(db_path), Path(store_path), ignored_macs=macs, ignored_ssids=ssids
                )
                print(f"home_alerts: initial evaluate done → {store_path}", flush=True)
            except Exception as exc:  # noqa: BLE001
                print(f"home_alerts: initial evaluate failed: {exc}", flush=True)

        threading.Thread(target=_boot, name="cyt-home-alerts-boot", daemon=True).start()
    threading.Thread(target=_worker_loop, name="cyt-home-alerts", daemon=True).start()
    print(f"home_alerts: worker started (every {EVAL_INTERVAL_SECONDS}s)", flush=True)
