"""Automatic purge of devices/logs last seen more than ~6 months ago.

Does NOT touch the known/ignore list or ignored SSIDs. Explicit Clear trip /
Settings wipe remains available for full session clears.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from pathlib import Path

# ~6 calendar months (183 days). Used for device last-seen and log mtime cutoffs.
RETENTION_DAYS = 183
RETENTION_SECONDS = RETENTION_DAYS * 24 * 3600

# Avoid hammering SQLite on every overview poll.
_MIN_INTERVAL_SECONDS = 3600
_lock = threading.Lock()
_last_run_at = 0.0
_last_result: dict | None = None


def retention_cutoff(now: float | None = None) -> float:
    return (time.time() if now is None else float(now)) - RETENTION_SECONDS


def purge_cyt_store(db_path: Path, *, cutoff: float) -> dict:
    """Delete all observations for devices whose last sighting is before cutoff.

    Keeps the known/ignore table untouched.
    """
    db_path = Path(db_path)
    if not db_path.exists():
        return {"ok": False, "error": "missing_db", "deleted_observations": 0, "purged_devices": 0}

    conn = sqlite3.connect(db_path, timeout=60)
    try:
        conn.execute("BEGIN IMMEDIATE")
        stale = conn.execute(
            """
            SELECT protocol, address, MAX(observed_at) AS last_seen, COUNT(*) AS rows
            FROM observations
            GROUP BY protocol, address
            HAVING MAX(observed_at) < ?
            """,
            (cutoff,),
        ).fetchall()
        deleted = 0
        if stale:
            cur = conn.execute(
                """
                DELETE FROM observations
                WHERE (protocol, address) IN (
                    SELECT protocol, address
                    FROM observations
                    GROUP BY protocol, address
                    HAVING MAX(observed_at) < ?
                )
                """,
                (cutoff,),
            )
            deleted = cur.rowcount
        conn.commit()
        return {
            "ok": True,
            "deleted_observations": int(deleted),
            "purged_devices": len(stale),
            "cutoff": cutoff,
        }
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def purge_probe_history(history_db: Path, *, cutoff: float) -> dict:
    """Delete probe-history rows for MACs whose last_seen is before cutoff."""
    history_db = Path(history_db)
    if not history_db.exists():
        return {"ok": True, "deleted_pairs": 0, "purged_devices": 0, "skipped": "missing_db"}

    conn = sqlite3.connect(history_db, timeout=30)
    try:
        conn.execute("BEGIN IMMEDIATE")
        stale = conn.execute(
            """
            SELECT address, MAX(last_seen) AS last_seen, COUNT(*) AS pairs
            FROM probe_ssid
            GROUP BY address
            HAVING MAX(last_seen) < ?
            """,
            (cutoff,),
        ).fetchall()
        deleted = 0
        if stale:
            cur = conn.execute(
                """
                DELETE FROM probe_ssid
                WHERE address IN (
                    SELECT address
                    FROM probe_ssid
                    GROUP BY address
                    HAVING MAX(last_seen) < ?
                )
                """,
                (cutoff,),
            )
            deleted = cur.rowcount
        conn.commit()
        return {
            "ok": True,
            "deleted_pairs": int(deleted),
            "purged_devices": len(stale),
            "cutoff": cutoff,
        }
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def purge_gps_track(track_path: Path, *, cutoff: float) -> dict:
    """Drop gps_track.jsonl records older than cutoff (by unix `time` field)."""
    track_path = Path(track_path)
    if not track_path.exists():
        return {"ok": True, "kept": 0, "removed": 0, "skipped": "missing"}

    kept_lines: list[str] = []
    removed = 0
    try:
        with track_path.open("r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                raw = line.strip()
                if not raw:
                    continue
                try:
                    rec = json.loads(raw)
                    ts = rec.get("time", rec.get("recorded_at"))
                    if ts is None:
                        kept_lines.append(line if line.endswith("\n") else line + "\n")
                        continue
                    if isinstance(ts, str):
                        try:
                            from cyt_core.gps import utc_seconds

                            ts_val = float(utc_seconds(ts))
                        except (TypeError, ValueError, ImportError):
                            kept_lines.append(line if line.endswith("\n") else line + "\n")
                            continue
                    else:
                        ts_val = float(ts)
                    if ts_val >= cutoff:
                        kept_lines.append(line if line.endswith("\n") else line + "\n")
                    else:
                        removed += 1
                except (TypeError, ValueError, json.JSONDecodeError):
                    kept_lines.append(line if line.endswith("\n") else line + "\n")
    except OSError as exc:
        return {"ok": False, "error": str(exc), "kept": 0, "removed": 0}

    if removed:
        tmp = track_path.with_suffix(track_path.suffix + ".tmp")
        try:
            with tmp.open("w", encoding="utf-8") as out:
                out.writelines(kept_lines)
            tmp.replace(track_path)
        except OSError as exc:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            return {"ok": False, "error": str(exc), "kept": len(kept_lines), "removed": removed}

    return {"ok": True, "kept": len(kept_lines), "removed": removed, "cutoff": cutoff}


def purge_kismet_logs(log_dir: Path, *, cutoff: float) -> dict:
    """Remove .kismet capture files (and sqlite sidecars) with mtime before cutoff.

    Skips the newest .kismet file so an active capture is not deleted mid-write.
    """
    log_dir = Path(log_dir)
    if not log_dir.is_dir():
        return {"ok": True, "deleted_files": [], "skipped": "missing_dir"}

    files = sorted(log_dir.glob("*.kismet"), key=lambda p: p.stat().st_mtime if p.exists() else 0)
    if not files:
        return {"ok": True, "deleted_files": [], "skipped": "empty"}

    newest = files[-1]
    deleted: list[str] = []
    for path in files:
        if path == newest:
            continue
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        if mtime >= cutoff:
            continue
        for candidate in (
            path,
            Path(str(path) + "-journal"),
            Path(str(path) + "-wal"),
            Path(str(path) + "-shm"),
        ):
            try:
                if candidate.exists():
                    candidate.unlink()
                    deleted.append(str(candidate))
            except OSError:
                continue
    return {"ok": True, "deleted_files": deleted, "cutoff": cutoff, "preserved_newest": str(newest)}


def run_retention_purge(
    *,
    cyt_db: Path,
    probe_history_db: Path,
    gps_track: Path,
    kismet_log_dir: Path,
    now: float | None = None,
    force: bool = False,
) -> dict:
    """Run all retention purges. Throttled to once per hour unless force=True."""
    global _last_run_at, _last_result
    with _lock:
        at = time.time() if now is None else float(now)
        if not force and _last_result is not None and (at - _last_run_at) < _MIN_INTERVAL_SECONDS:
            return {**_last_result, "skipped": "throttled", "last_run_at": _last_run_at}

        cutoff = retention_cutoff(at)
        result = {
            "ok": True,
            "ran_at": at,
            "cutoff": cutoff,
            "retention_days": RETENTION_DAYS,
            "retention_seconds": RETENTION_SECONDS,
            "cyt": purge_cyt_store(cyt_db, cutoff=cutoff),
            "probe_history": purge_probe_history(probe_history_db, cutoff=cutoff),
            "gps_track": purge_gps_track(gps_track, cutoff=cutoff),
            "kismet_logs": purge_kismet_logs(kismet_log_dir, cutoff=cutoff),
            "ignore_lists": "preserved",
        }
        _last_run_at = at
        _last_result = result
        return result


def retention_public_status() -> dict:
    """Settings/docs-facing summary (no secret paths required)."""
    return {
        "policy": "purge_devices_last_seen_over_6_months",
        "retention_days": RETENTION_DAYS,
        "retention_seconds": RETENTION_SECONDS,
        "applies_to": [
            "cyt.sqlite3 observations (per protocol+MAC last seen)",
            "probe_history.sqlite3 (per MAC last seen)",
            "gps_track.jsonl (record time)",
            "Kismet .kismet logs (file mtime; newest file kept)",
        ],
        "never_touches": ["known/ignore MAC list", "ignored SSIDs"],
        "also": "Explicit Clear trip / Full wipe in Settings still available",
        "last_run_at": _last_run_at or None,
        "last_result": _last_result,
    }
