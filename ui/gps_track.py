"""Hardware GPS track for MOBILE multi-location weighting.

Browser geolocation is intentionally excluded — it must not arm geo-gated
boosting. Fixes come from gpsd when it is listening; otherwise direct USB serial NMEA.
Serial opens prefer `/dev/serial/by-id/…` (u-blox 7 on this Pi) so a
`ttyACM*` / `ttyUSB*` rename cannot drop the hardware track.
While gpsd owns the receiver, this reader does not open the tty.

Track file: gps_track.jsonl (TPV-like records with source=hardware).
Env: CYT_GPS_TRACK overrides the track path (keeps the feature portable).
"""
from __future__ import annotations

import json
import os
import socket
import time
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

from cyt_core.gps import GPSTrack, position_from_tpv
from cyt_core.model import Observation, Position, Rules
from cyt_core.recurrence import summarize

ROOT = Path(__file__).resolve().parent
TRACK_PATH = Path(os.environ.get("CYT_GPS_TRACK", str(ROOT / "gps_track.jsonl")))
MILES_TO_M = 1609.344
DEFAULT_GEO_MILES = 10.0
MIN_GEO_MILES = 1.0
MAX_GEO_MILES = 500.0
# Driving: slightly looser than offline geotag defaults.
GEO_JOIN_MAX_AGE = 30.0
GEO_JOIN_MAX_ACCURACY = 75.0
TRACK_RETENTION_SECONDS = 6 * 3600
MAX_TRACK_LINES = 50000
SERIAL_BAUDS = (9600, 38400, 115200)
SERIAL_READ_SECONDS = 2.0
# Stable udev name for the u-blox 7; survives ttyACM renumbering.
UBLOX7_BY_ID = (
    "/dev/serial/by-id/"
    "usb-u-blox_AG_-_www.u-blox.com_u-blox_7_-_GPS_GNSS_Receiver-if00"
)


def _realpath(path: str) -> str:
    try:
        return str(Path(path).resolve())
    except OSError:
        return path


def stable_gps_device(path: str | None) -> str | None:
    """Return the by-id path for a serial GPS when udev provides one."""
    if not path:
        return path
    real = _realpath(path)
    by_id = Path("/dev/serial/by-id")
    if by_id.is_dir():
        preferred = Path(UBLOX7_BY_ID)
        if preferred.exists() and _realpath(str(preferred)) == real:
            return str(preferred)
        for candidate in sorted(by_id.iterdir()):
            try:
                if _realpath(str(candidate)) == real:
                    return str(candidate)
            except OSError:
                continue
    return path


def miles_to_meters(miles: float) -> float:
    return float(miles) * MILES_TO_M


def clamp_geo_miles(value) -> float:
    try:
        miles = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("mobile_geo_separation_miles must be a number") from exc
    if not MIN_GEO_MILES <= miles <= MAX_GEO_MILES:
        raise ValueError(
            f"mobile_geo_separation_miles must be {MIN_GEO_MILES} to {MAX_GEO_MILES}"
        )
    return miles


def _append_record(record: dict) -> None:
    TRACK_PATH.parent.mkdir(parents=True, exist_ok=True)
    with TRACK_PATH.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, separators=(",", ":"), allow_nan=False) + "\n")


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _nmea_coord(value: str, hemi: str) -> float | None:
    """Parse ddmm.mmmm + N/S/E/W into signed decimal degrees."""
    if not value or not hemi or "." not in value:
        return None
    try:
        raw = float(value)
    except ValueError:
        return None
    degrees = int(raw) // 100
    minutes = raw - degrees * 100
    dec = degrees + minutes / 60.0
    if hemi in {"S", "W"}:
        dec = -dec
    elif hemi not in {"N", "E"}:
        return None
    return dec


def _parse_nmea_fix(line: str) -> tuple[float, float] | None:
    if not line.startswith("$") or "*" not in line:
        return None
    body = line[1 : line.index("*")]
    parts = body.split(",")
    if not parts:
        return None
    talker = parts[0]
    # RMC: ... ,status,lat,N,lon,E,...
    if talker.endswith("RMC") and len(parts) >= 7:
        if parts[2] != "A":
            return None
        lat = _nmea_coord(parts[3], parts[4])
        lon = _nmea_coord(parts[5], parts[6])
        if lat is None or lon is None:
            return None
        return lat, lon
    # GGA: ... ,lat,N,lon,E,fix_quality,...
    if talker.endswith("GGA") and len(parts) >= 7:
        try:
            quality = int(parts[6] or "0")
        except ValueError:
            quality = 0
        if quality < 1:
            return None
        lat = _nmea_coord(parts[2], parts[3])
        lon = _nmea_coord(parts[4], parts[5])
        if lat is None or lon is None:
            return None
        return lat, lon
    return None


def _list_serial_devices() -> list[str]:
    """Serial GPS paths, stable by-id names first, then tty fallbacks."""
    found: list[str] = []
    ublox = Path(UBLOX7_BY_ID)
    if ublox.exists():
        found.append(str(ublox))
    by_id = Path("/dev/serial/by-id")
    if by_id.is_dir():
        for p in sorted(by_id.iterdir()):
            found.append(str(p))
    for name in ("ttyACM*", "ttyUSB*"):
        found.extend(str(p) for p in sorted(Path("/dev").glob(name)))
    seen_real: set[str] = set()
    out: list[str] = []
    for item in found:
        real = _realpath(item)
        if real in seen_real:
            continue
        seen_real.add(real)
        out.append(stable_gps_device(item) or item)
    return out


def sample_serial_nmea(timeout: float = SERIAL_READ_SECONDS) -> dict | None:
    """Read a fix directly from a USB GPS emitting NMEA (no gpsd required)."""
    try:
        import termios
    except ImportError:
        return None

    for device in _list_serial_devices():
        for baud in SERIAL_BAUDS:
            fd = None
            try:
                fd = os.open(device, os.O_RDONLY | os.O_NOCTTY | os.O_NONBLOCK)
                attrs = termios.tcgetattr(fd)
                attrs[4] = attrs[5] = getattr(termios, f"B{baud}", termios.B9600)
                # raw-ish: 8N1
                attrs[2] = attrs[2] | termios.CREAD | termios.CLOCAL
                attrs[2] &= ~(termios.PARENB | termios.CSTOPB)
                attrs[2] &= ~termios.CSIZE
                attrs[2] |= termios.CS8
                termios.tcsetattr(fd, termios.TCSANOW, attrs)
                buffer = b""
                deadline = time.time() + timeout
                while time.time() < deadline:
                    try:
                        chunk = os.read(fd, 1024)
                    except BlockingIOError:
                        time.sleep(0.05)
                        continue
                    if not chunk:
                        time.sleep(0.05)
                        continue
                    buffer += chunk
                    while b"\n" in buffer:
                        raw, buffer = buffer.split(b"\n", 1)
                        line = raw.decode("ascii", errors="ignore").strip()
                        parsed = _parse_nmea_fix(line)
                        if not parsed:
                            continue
                        lat, lon = parsed
                        return {
                            "class": "TPV",
                            "device": stable_gps_device(device) or device,
                            "mode": 3,
                            "time": _iso_now(),
                            "lat": lat,
                            "lon": lon,
                            "eph": 25.0,
                            "source": "hardware",
                            "via": "serial-nmea",
                            "baud": baud,
                            "recorded_at": time.time(),
                        }
            except OSError:
                continue
            finally:
                if fd is not None:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
    return None


def sample_gpsd_fix(host: str = "127.0.0.1", port: int = 2947, timeout: float = 1.5) -> dict | None:
    """One-shot gpsd TPV poll. Returns None if gpsd is down or has no fix."""
    try:
        with socket.create_connection((host, port), timeout=timeout) as sock:
            sock.settimeout(timeout)
            sock.sendall(b'?WATCH={"enable":true,"json":true}\n')
            buffer = b""
            deadline = time.time() + timeout
            while time.time() < deadline:
                try:
                    chunk = sock.recv(4096)
                except socket.timeout:
                    break
                if not chunk:
                    break
                buffer += chunk
                while b"\n" in buffer:
                    line, buffer = buffer.split(b"\n", 1)
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        record = json.loads(line.decode("utf-8", errors="replace"))
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(record, dict) or record.get("class") != "TPV":
                        continue
                    if record.get("mode") not in (2, 3):
                        continue
                    if "lat" not in record or "lon" not in record:
                        continue
                    device = record.get("device") or "gpsd"
                    if "time" not in record:
                        record = {**record, "time": _iso_now()}
                    return {
                        "class": "TPV",
                        "device": stable_gps_device(str(device)) or str(device),
                        "mode": int(record["mode"]),
                        "time": record["time"],
                        "lat": float(record["lat"]),
                        "lon": float(record["lon"]),
                        "epx": record.get("epx"),
                        "epy": record.get("epy"),
                        "eph": record.get("eph"),
                        "source": "hardware",
                        "via": "gpsd",
                        "recorded_at": time.time(),
                    }
    except OSError:
        return None
    return None


def gpsd_listening(host: str = "127.0.0.1", port: int = 2947, timeout: float = 0.4) -> bool:
    """True when gpsd (or its socket) accepts a local TCP connection."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def poll_and_record_hardware() -> dict | None:
    """Sample hardware GPS from gpsd, or USB serial NMEA only if gpsd is down."""
    record = sample_gpsd_fix()
    if record:
        _append_record(record)
        return record
    # gpsd owns the serial port; do not open the tty and fight it.
    if gpsd_listening():
        return None
    record = sample_serial_nmea()
    if not record:
        return None
    _append_record(record)
    return record


def load_track(*, since: float | None = None, device: str | None = None) -> GPSTrack | None:
    """Load hardware track from JSONL. Returns None if empty / missing."""
    if not TRACK_PATH.is_file():
        return None
    times: list[float] = []
    positions: list[Position | None] = []
    stats = {"lines": 0, "selected_tpv": 0, "complete_fix_epochs": 0, "source": "hardware_file"}
    chosen_device = stable_gps_device(device) if device else None
    try:
        with TRACK_PATH.open(encoding="utf-8") as handle:
            for raw in handle:
                stats["lines"] += 1
                if stats["lines"] > MAX_TRACK_LINES:
                    break
                line = raw.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(record, dict) or record.get("class") != "TPV":
                    continue
                if record.get("source") and record.get("source") != "hardware":
                    continue  # never treat browser as hardware
                dev = stable_gps_device(record.get("device"))
                if not isinstance(dev, str) or not dev:
                    continue
                if chosen_device is None:
                    chosen_device = dev
                if dev != chosen_device:
                    continue
                stats["selected_tpv"] += 1
                try:
                    from cyt_core.gps import utc_seconds

                    timestamp = utc_seconds(record["time"]) if "time" in record else float(record.get("recorded_at") or 0)
                except (KeyError, TypeError, ValueError):
                    continue
                if since is not None and timestamp < since:
                    continue
                if times and timestamp < times[-1]:
                    continue
                if not times or timestamp != times[-1]:
                    times.append(timestamp)
                    positions.append(None)
                if record.get("mode") not in (2, 3):
                    positions[-1] = None
                    continue
                # Build a TPV-shaped dict for position_from_tpv
                tpv = {
                    "mode": record["mode"],
                    "lat": record["lat"],
                    "lon": record["lon"],
                }
                if "eph" in record and record["eph"] is not None:
                    tpv["eph"] = record["eph"]
                else:
                    if record.get("epx") is not None:
                        tpv["epx"] = record["epx"]
                    if record.get("epy") is not None:
                        tpv["epy"] = record["epy"]
                    # Fallback accuracy if gpsd omitted error ellipse
                    if "epx" not in tpv or "epy" not in tpv:
                        tpv["eph"] = 25.0
                positions[-1] = position_from_tpv(tpv, timestamp)
    except OSError:
        return None

    stats["complete_fix_epochs"] = sum(p is not None for p in positions)
    stats["epochs"] = len(times)
    stats["device"] = chosen_device
    if not times or stats["complete_fix_epochs"] == 0:
        return None
    return GPSTrack(times, positions, stats)


def track_status() -> dict:
    track = load_track(since=time.time() - TRACK_RETENTION_SECONDS)
    if track is None:
        return {
            "active": False,
            "fixes": 0,
            "device": None,
            "path": str(TRACK_PATH),
            "note": "No hardware GPS fixes recorded yet (browser GPS does not count)",
        }
    return {
        "active": True,
        "fixes": track.stats.get("complete_fix_epochs", 0),
        "epochs": track.stats.get("epochs", 0),
        "device": track.stats.get("device"),
        "path": str(TRACK_PATH),
        "note": "Hardware GPS track active — MOBILE multi-location weighting can apply",
    }


def latest_fix_coords(*, max_age: float = 120.0) -> dict | None:
    """Best-effort latest hardware fix for SITE SURVEY site tagging.

    Returns ``{lat, lon, recorded_at, age_seconds, device}`` or None.
    """
    poll_and_record_hardware()
    if not TRACK_PATH.is_file():
        return None
    newest: dict | None = None
    newest_ts = 0.0
    try:
        with TRACK_PATH.open(encoding="utf-8") as handle:
            for raw in handle:
                line = raw.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(record, dict) or record.get("class") != "TPV":
                    continue
                if record.get("source") and record.get("source") != "hardware":
                    continue
                if record.get("mode") not in (2, 3):
                    continue
                try:
                    lat = float(record["lat"])
                    lon = float(record["lon"])
                except (KeyError, TypeError, ValueError):
                    continue
                try:
                    from cyt_core.gps import utc_seconds

                    ts = utc_seconds(record["time"]) if "time" in record else float(record.get("recorded_at") or 0)
                except (KeyError, TypeError, ValueError):
                    ts = float(record.get("recorded_at") or 0)
                if ts >= newest_ts:
                    newest_ts = ts
                    newest = {
                        "lat": lat,
                        "lon": lon,
                        "recorded_at": ts,
                        "device": stable_gps_device(record.get("device")) or record.get("device"),
                        "source": "hardware",
                    }
    except OSError:
        return None
    if not newest:
        return None
    age = time.time() - float(newest["recorded_at"] or 0)
    if age > max_age:
        return None
    newest["age_seconds"] = age
    return newest


def geotag_window(observations, track: GPSTrack | None) -> tuple[list, dict]:
    if track is None:
        return list(observations), {"attached": 0, "active": False}
    out = []
    stats = {"observations": 0, "attached": 0, "preserved": 0, "unlocated": 0, "active": True}
    for event in observations:
        stats["observations"] += 1
        if event.position is not None:
            stats["preserved"] += 1
            out.append(event)
            continue
        fix = track.before(
            event.observed_at, max_age=GEO_JOIN_MAX_AGE, max_accuracy=GEO_JOIN_MAX_ACCURACY
        )
        if fix is None:
            stats["unlocated"] += 1
            out.append(event)
        else:
            stats["attached"] += 1
            out.append(replace(event, position=fix))
    return out, stats


def load_window_observations(store, *, at: float, window_seconds: float) -> list[Observation]:
    rows = store.db.execute(
        """SELECT body FROM observations WHERE observed_at BETWEEN ? AND ?
           ORDER BY observed_at, identity LIMIT 1000001""",
        (at - window_seconds, at),
    )
    events = []
    for index, row in enumerate(rows):
        if index >= 1000000:
            raise ValueError("report exceeds one million observations; reduce the window or prune the store")
        events.append(Observation.from_dict(json.loads(row[0])))
    return events


def mobile_geo_rules(base: Rules, miles: float) -> Rules:
    """MOBILE geo weighting: 2+ anchors separated by ≥ N miles."""
    separation_m = miles_to_meters(miles)
    return Rules(
        window_seconds=base.window_seconds,
        bucket_seconds=base.bucket_seconds,
        min_buckets=base.min_buckets,
        min_span_seconds=base.min_span_seconds,
        min_locations=2,
        separation_m=separation_m,
        max_fix_age_seconds=max(base.max_fix_age_seconds, GEO_JOIN_MAX_AGE),
        max_accuracy_m=max(base.max_accuracy_m, GEO_JOIN_MAX_ACCURACY),
        ssid_recurrence=base.ssid_recurrence,
    )


def report_mobile_geotagged(store, *, at: float, rules: Rules, ignored=(), miles: float) -> tuple[dict, dict]:
    """Analyze with hardware geotag + MOBILE geo Rules when track has fixes."""
    known = [(r[0], r[1]) for r in store.db.execute("SELECT protocol, address FROM known")]
    ignored_pairs = list(ignored) + known
    events = load_window_observations(store, at=at, window_seconds=rules.window_seconds)
    track = load_track(since=at - rules.window_seconds - GEO_JOIN_MAX_AGE)
    geo_active = track is not None and track.stats.get("complete_fix_epochs", 0) > 0
    join_stats = {"active": False, "attached": 0}
    if geo_active:
        events, join_stats = geotag_window(events, track)
        analysis_rules = mobile_geo_rules(rules, miles)
    else:
        analysis_rules = rules
    result = summarize(events, at=at, rules=analysis_rules, ignored=ignored_pairs)
    result["storage"] = store.status(at=at)
    meta = {
        "geo_weighting_active": geo_active and join_stats.get("attached", 0) >= 0 and geo_active,
        "geo_weighting_armed": True,  # MOBILE + setting present; active only with hardware
        "geo_separation_miles": miles,
        "geo_separation_m": miles_to_meters(miles),
        "min_locations": 2 if geo_active else None,
        "join": join_stats,
        "track": track_status() if geo_active else track_status(),
        "browser_does_not_arm": True,
    }
    # Active only when we have hardware track (even if some obs unlocated)
    meta["geo_weighting_active"] = bool(geo_active)
    return result, meta


def annotate_geo_alerts(results: list, *, geo_meta: dict | None, mobile: bool) -> list:
    """Flag multi-location rows for UI boost; does not drop time-only alerts."""
    active = bool(mobile and geo_meta and geo_meta.get("geo_weighting_active"))
    miles = (geo_meta or {}).get("geo_separation_miles")
    out = []
    for row in results:
        item = dict(row)
        locs = int(item.get("distinct_observer_locations") or 0)
        multi = item.get("state") == "recurring_across_locations" or locs >= 2
        item["geo_multi_location"] = bool(active and multi)
        item["geo_boost"] = 2 if item["geo_multi_location"] else (1 if active and locs >= 1 else 0)
        if item["geo_multi_location"] and miles is not None:
            item["geo_label"] = f"multi-location ≥ {miles:g} mi"
        else:
            item["geo_label"] = None
        out.append(item)
    return out


