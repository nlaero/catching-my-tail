"""Wi-Fi band labels from Kismet capture frequency.

Observations store source_id + packet rowid, not frequency. Band comes from
the capture packet: 2.4 GHz, 5 GHz, or 6 GHz. Unknown stays unknown.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
from pathlib import Path

from cyt_core.kismet import SELECT, digest

BAND_24 = "2.4 GHz"
BAND_5 = "5 GHz"
BAND_6 = "6 GHz"
BAND_UNKNOWN = "band unknown"
BAND_ORDER = (BAND_24, BAND_5, BAND_6)
MAX_REFS_PER_IDENT = 400

_capture_cache: dict[str, tuple[float, str | None]] = {}
_source_map_cache: tuple[float, dict[str, Path]] | None = None
_band_cache: dict[tuple[str, str, float | None, float | None], tuple[float, dict]] = {}
_BAND_CACHE_TTL = 30.0


def frequency_to_mhz(value) -> float | None:
    try:
        freq = float(value)
    except (TypeError, ValueError):
        return None
    if freq <= 0:
        return None
    # Kismet packet frequency is kHz (2412000 = channel 1). Also accept MHz/Hz.
    if freq >= 1_000_000_000:
        return freq / 1_000_000.0
    if freq >= 100_000:
        return freq / 1000.0
    return freq


def band_from_frequency(value) -> str | None:
    mhz = frequency_to_mhz(value)
    if mhz is None:
        return None
    if 2400.0 <= mhz <= 2500.0:
        return BAND_24
    if 4900.0 <= mhz < 5925.0:
        return BAND_5
    if 5925.0 <= mhz <= 7125.0:
        return BAND_6
    return None


def format_bands(bands) -> str:
    known = [name for name in BAND_ORDER if name in set(bands or [])]
    if not known:
        return BAND_UNKNOWN
    return " · ".join(known)


def _connect_ro(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=15000")
    return conn


def _capture_id(path: Path) -> str | None:
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return None
    key = str(path)
    hit = _capture_cache.get(key)
    if hit and hit[0] == mtime:
        return hit[1]
    capture_id = None
    try:
        conn = _connect_ro(path)
        try:
            first = conn.execute(f"SELECT {SELECT} FROM packets ORDER BY rowid LIMIT 1").fetchone()
        finally:
            conn.close()
        if first is not None:
            capture_id = "kismet-v11:" + digest(first)
    except (OSError, sqlite3.Error, ValueError):
        capture_id = None
    _capture_cache[key] = (mtime, capture_id)
    return capture_id


def _source_paths(db_path: Path) -> dict[str, Path]:
    """Map observation source_id to the Kismet file that produced it."""
    global _source_map_cache
    now = time.time()
    if _source_map_cache and now - _source_map_cache[0] < 30.0:
        return _source_map_cache[1]
    mapping: dict[str, Path] = {}
    # Prefer paths recorded in cyt.sqlite3 sources — avoid globbing multi-GB archives
    # that are no longer referenced.
    paths: list[Path] = []
    try:
        conn = _connect_ro(db_path)
        try:
            rows = conn.execute("SELECT DISTINCT path FROM sources").fetchall()
        finally:
            conn.close()
        paths.extend(Path(row[0]) for row in rows if row[0])
    except sqlite3.Error:
        pass
    # Also include recent modest captures (live window) so new logs map before ingest
    # has written a sources row.
    for path in _recent_kismet_files(now - 6 * 3600):
        paths.append(path)
    seen: set[str] = set()
    for path in paths:
        resolved = str(path)
        if resolved in seen or not path.is_file():
            continue
        seen.add(resolved)
        capture_id = _capture_id(path)
        if capture_id and capture_id not in mapping:
            mapping[capture_id] = path
    _source_map_cache = (now, mapping)
    return mapping


def _row_ident(row: dict) -> tuple[str, str] | None:
    kind = str(row.get("kind") or "")
    if kind == "ssid" or row.get("match_kind") == "directed_ssid" or row.get("protocol") == "wifi_ssid":
        key = row.get("ssid") or row.get("key") or row.get("address") or row.get("label")
        if key:
            return "ssid", str(key)
        return None
    key = row.get("address") or row.get("key")
    if key:
        return "mac", str(key).upper()
    return None


def _refs_for_idents(
    db_path: Path,
    idents: list[tuple[str, str]],
    *,
    since: float | None,
    until: float | None,
) -> dict[tuple[str, str], list[tuple[str, str]]]:
    out: dict[tuple[str, str], list[tuple[str, str]]] = {ident: [] for ident in idents}
    if not idents:
        return out
    macs = sorted({key for kind, key in idents if kind == "mac"})
    ssids = sorted({key for kind, key in idents if kind == "ssid"})
    clauses = []
    params: list = []
    if since is not None:
        clauses.append("observed_at >= ?")
        params.append(float(since))
    if until is not None:
        clauses.append("observed_at <= ?")
        params.append(float(until))
    where_time = (" AND " + " AND ".join(clauses)) if clauses else ""
    conn = _connect_ro(db_path)
    try:
        for i in range(0, len(macs), 120):
            chunk = macs[i : i + 120]
            placeholders = ",".join("?" * len(chunk))
            cur = conn.execute(
                f"""
                SELECT address, source_id, event_id FROM (
                    SELECT address,
                           json_extract(body, '$.source_id') AS source_id,
                           json_extract(body, '$.event_id') AS event_id,
                           ROW_NUMBER() OVER (PARTITION BY address ORDER BY observed_at DESC) AS rn
                    FROM observations
                    WHERE address IN ({placeholders})
                    {where_time}
                )
                WHERE rn <= ?
                """,
                [*chunk, *params, MAX_REFS_PER_IDENT],
            )
            for address, source_id, event_id in cur:
                ident = ("mac", str(address or "").upper())
                if ident in out and source_id and event_id:
                    out[ident].append((str(source_id), str(event_id)))
        if ssids:
            wanted = set(ssids)
            # One time-bounded pass: per-SSID json_extract scans are too slow.
            scan_since = since if since is not None else 0.0
            scan_until = until if until is not None else 4102444800.0
            cur = conn.execute(
                """
                SELECT json_extract(body, '$.ssid') AS ssid,
                       json_extract(body, '$.source_id') AS source_id,
                       json_extract(body, '$.event_id') AS event_id
                FROM observations
                WHERE observed_at >= ? AND observed_at <= ?
                ORDER BY observed_at DESC
                """,
                (float(scan_since), float(scan_until)),
            )
            counts: dict[str, int] = {}
            for ssid, source_id, event_id in cur:
                name = str(ssid or "")
                if name not in wanted or not source_id or not event_id:
                    continue
                if counts.get(name, 0) >= MAX_REFS_PER_IDENT:
                    continue
                counts[name] = counts.get(name, 0) + 1
                out[("ssid", name)].append((str(source_id), str(event_id)))
                if len(counts) == len(wanted) and all(v >= MAX_REFS_PER_IDENT for v in counts.values()):
                    break
    finally:
        conn.close()
    return out


def _frequencies_for_refs(
    refs_by_ident: dict[tuple[str, str], list[tuple[str, str]]],
    source_paths: dict[str, Path],
) -> dict[tuple[str, str], set[str]]:
    needed: dict[str, set[int]] = {}
    for refs in refs_by_ident.values():
        for source_id, event_id in refs:
            try:
                rowid = int(event_id)
            except ValueError:
                continue
            needed.setdefault(source_id, set()).add(rowid)
    freq_by_ref: dict[tuple[str, int], float] = {}
    for source_id, rowids in needed.items():
        path = source_paths.get(source_id)
        if path is None or not path.is_file():
            continue
        try:
            conn = _connect_ro(path)
        except sqlite3.Error:
            continue
        try:
            ids = sorted(rowids)
            for i in range(0, len(ids), 400):
                chunk = ids[i : i + 400]
                placeholders = ",".join("?" * len(chunk))
                try:
                    cur = conn.execute(
                        f"SELECT rowid, frequency FROM packets WHERE rowid IN ({placeholders})",
                        chunk,
                    )
                except sqlite3.Error:
                    continue
                for rowid, frequency in cur:
                    if frequency is None:
                        continue
                    freq_by_ref[(source_id, int(rowid))] = frequency
        finally:
            conn.close()
    bands: dict[tuple[str, str], set[str]] = {}
    for ident, refs in refs_by_ident.items():
        found: set[str] = set()
        missing = False
        if not refs:
            missing = True
        for source_id, event_id in refs:
            try:
                rowid = int(event_id)
            except ValueError:
                missing = True
                continue
            band = band_from_frequency(freq_by_ref.get((source_id, rowid)))
            if band:
                found.add(band)
            else:
                missing = True
        bands[ident] = found
        if missing and not found:
            bands[ident] = set()
    return bands


def bands_for_row(row: dict, band_map: dict[tuple[str, str], set[str]]) -> dict:
    ident = _row_ident(row)
    found = band_map.get(ident, set()) if ident else set()
    bands = [name for name in BAND_ORDER if name in found]
    return {
        "bands": bands,
        "band_label": format_bands(bands),
        "band_unknown": not bands,
    }


def attach_bands(
    rows: list[dict] | None,
    db_path: Path,
    *,
    since: float | None = None,
    until: float | None = None,
) -> list[dict]:
    """Add bands / band_label to device rows. Does not drop or reorder rows."""
    items = list(rows or [])
    idents = []
    seen = set()
    for row in items:
        ident = _row_ident(row)
        if ident and ident not in seen:
            seen.add(ident)
            idents.append(ident)
    if not idents:
        for row in items:
            row.update({"bands": [], "band_label": BAND_UNKNOWN, "band_unknown": True})
        return items
    # Prefer each row's own sighting span when the caller did not bound the query.
    if since is None and until is None:
        since = time.time() - 21 * 86400
    if since is None or until is None:
        starts = [float(r["first_seen"]) for r in items if r.get("first_seen") is not None]
        ends = [float(r["last_seen"]) for r in items if r.get("last_seen") is not None]
        if since is None and starts:
            since = min(starts) - 1.0
        if until is None and ends:
            until = max(ends) + 1.0
    now = time.time()
    band_map: dict[tuple[str, str], set[str]] = {}
    missing = []
    for ident in idents:
        cache_key = (ident[0], ident[1], None if since is None else round(float(since), 0), None if until is None else round(float(until), 0))
        hit = _band_cache.get(cache_key)
        if hit and now - hit[0] < _BAND_CACHE_TTL:
            band_map[ident] = set(hit[1])
        else:
            missing.append(ident)
    if missing:
        try:
            refs = _refs_for_idents(db_path, missing, since=since, until=until)
            fresh = _frequencies_for_refs(refs, _source_paths(db_path))
        except (OSError, sqlite3.Error, ValueError):
            fresh = {}
        for ident in missing:
            found = set(fresh.get(ident) or [])
            band_map[ident] = found
            cache_key = (ident[0], ident[1], None if since is None else round(float(since), 0), None if until is None else round(float(until), 0))
            _band_cache[cache_key] = (now, found)
    for row in items:
        row.update(bands_for_row(row, band_map))
    return items


def attach_band_detail(detail: dict, db_path: Path) -> dict:
    attach_bands([detail], db_path)
    return detail


# Skip multi-GB archived captures for live scans; rowid fallback still uses them.
_RECENT_SCAN_MAX_BYTES = 512 * 1024 * 1024
_FALLBACK_MISSING_LIMIT = 80


def _kismet_log_roots() -> list[Path]:
    """Capture log directories: env, CYT_HOME, and parent of CYT_HOME."""
    roots: list[Path] = []
    env = os.environ.get("KISMET_LOG_DIR")
    if env:
        roots.append(Path(env))
    cyt_home = Path(os.environ.get("CYT_HOME", str(Path(__file__).resolve().parent.parent)))
    roots.append(cyt_home / "kismet_logs")
    roots.append(cyt_home.parent / "kismet_logs")
    out: list[Path] = []
    seen: set[str] = set()
    for root in roots:
        key = str(root)
        if key in seen:
            continue
        seen.add(key)
        out.append(root)
    return out


def _recent_kismet_files(since: float) -> list[Path]:
    roots = _kismet_log_roots()
    files: list[Path] = []
    for root in roots:
        if root.is_dir():
            files.extend(root.glob("*.kismet"))
    out = []
    for path in files:
        try:
            st = path.stat()
            if st.st_mtime < since - 60:
                continue
            if st.st_size > _RECENT_SCAN_MAX_BYTES:
                continue
            out.append(path)
        except OSError:
            continue
    return sorted(out, key=lambda p: p.stat().st_mtime)


def attach_bands_from_capture_logs(
    rows: list[dict] | None,
    db_path: Path,
    *,
    since: float,
) -> list[dict]:
    """Band attach for historical lists via observation→packet rowid refs.

    Live Activity uses attach_bands_from_recent_capture instead (current capture
    scan). Full-history pages must not rely on a capped recent-scan fallback.
    """
    return attach_bands(rows, db_path, since=since)


def attach_bands_from_recent_capture(
    rows: list[dict] | None,
    db_path: Path,
    *,
    since: float,
) -> list[dict]:
    """Fast band attach for Live lists: scan recent Kismet packets only."""
    items = list(rows or [])
    mac_bands: dict[str, set[str]] = {}
    recent_files = _recent_kismet_files(since)
    since_sec = int(since)
    for path in recent_files:
        rows_ok = False
        for _attempt in range(4):
            conn = None
            try:
                conn = _connect_ro(path)
                # Always time-bound — never full-scan a growing capture file.
                cur = conn.execute(
                    "SELECT sourcemac, frequency FROM packets WHERE ts_sec >= ? AND frequency > 0",
                    (since_sec,),
                )
                for mac, frequency in cur:
                    band = band_from_frequency(frequency)
                    if not band or not mac:
                        continue
                    mac_bands.setdefault(str(mac).upper(), set()).add(band)
                rows_ok = True
                break
            except sqlite3.Error:
                time.sleep(0.15)
            finally:
                if conn is not None:
                    conn.close()
        if not rows_ok:
            continue

    ssid_bands: dict[str, set[str]] = {}
    wanted_ssids = []
    for row in items:
        ident = _row_ident(row)
        if ident and ident[0] == "ssid":
            wanted_ssids.append(ident[1])
    if wanted_ssids:
        try:
            conn = _connect_ro(db_path)
            try:
                cur = conn.execute(
                    """
                    SELECT address, json_extract(body, '$.ssid')
                    FROM observations
                    WHERE observed_at >= ?
                    """,
                    (float(since),),
                )
                for address, ssid in cur:
                    name = str(ssid or "")
                    if not name:
                        continue
                    ssid_bands.setdefault(name, set()).update(mac_bands.get(str(address or "").upper(), set()))
            finally:
                conn.close()
        except sqlite3.Error:
            pass

    band_map: dict[tuple[str, str], set[str]] = {}
    for row in items:
        ident = _row_ident(row)
        if not ident:
            row.update({"bands": [], "band_label": BAND_UNKNOWN, "band_unknown": True})
            continue
        if ident[0] == "mac":
            found = set(mac_bands.get(ident[1], set()))
        else:
            found = set(ssid_bands.get(ident[1], set()))
        band_map[ident] = found
        row.update(bands_for_row(row, band_map))
    # Current capture may not include older alert/history rows. Fall back to
    # the observation packet rowid rather than scanning whole logs.
    missing = [row for row in items if row.get("band_unknown")]
    if missing:
        attach_bands(missing[:_FALLBACK_MISSING_LIMIT], db_path)
    return items
