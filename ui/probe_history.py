"""Persistent per-MAC probe-SSID history derived from cyt.sqlite3 observations.

Includes every nonempty directed probe / requested SSID ever ingested for a MAC
(``kind='probe'`` only — never AP beacon SSIDs), regardless of
the current analysis window or the CYT known/ignore list.
"""
from __future__ import annotations

import os
import sqlite3
import time
from pathlib import Path

HISTORY_DB = Path(
    os.environ.get(
        "CYT_PROBE_HISTORY",
        str(Path(__file__).resolve().parent / "probe_history.sqlite3"),
    )
)


def _connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS probe_ssid (
            address TEXT NOT NULL,
            ssid TEXT NOT NULL,
            first_seen REAL NOT NULL,
            last_seen REAL NOT NULL,
            observations INTEGER NOT NULL,
            PRIMARY KEY (address, ssid)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS probe_ssid_last ON probe_ssid(last_seen DESC)")
    conn.commit()
    return conn


def _meta_get(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def _meta_set(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, value),
    )


def sync_from_cyt(cyt_db: Path, *, history_db: Path = HISTORY_DB, full: bool = False) -> dict:
    """Incremental (or full) rebuild of probe_ssid from CYT observations."""
    cyt_db = Path(cyt_db)
    started = time.time()
    hist = _connect(history_db)
    try:
        since = 0.0 if full else float(_meta_get(hist, "last_synced_observed_at", "0") or 0)
        src = sqlite3.connect(f"file:{cyt_db.resolve()}?mode=ro", uri=True, timeout=5)
        src.row_factory = sqlite3.Row
        try:
            if full:
                with hist:
                    hist.execute("DELETE FROM probe_ssid")
                    _meta_set(hist, "last_synced_observed_at", "0")
                since = 0.0
            # After the first sync, use strict > so the watermark row is not double-counted.
            cmp = ">=" if since <= 0 else ">"
            rows = src.execute(
                f"""
                SELECT address,
                       json_extract(body, '$.ssid') AS ssid,
                       observed_at
                FROM observations
                WHERE observed_at {cmp} ?
                  AND json_extract(body, '$.kind') = 'probe'
                  AND length(coalesce(json_extract(body, '$.ssid'), '')) > 0
                ORDER BY observed_at
                """,
                (since,),
            )
            upserted = 0
            max_seen = since
            with hist:
                for row in rows:
                    address = (row["address"] or "").upper()
                    ssid = (row["ssid"] or "").strip()
                    at = float(row["observed_at"])
                    if not address or not ssid:
                        continue
                    hist.execute(
                        """
                        INSERT INTO probe_ssid(address, ssid, first_seen, last_seen, observations)
                        VALUES (?, ?, ?, ?, 1)
                        ON CONFLICT(address, ssid) DO UPDATE SET
                          first_seen = MIN(probe_ssid.first_seen, excluded.first_seen),
                          last_seen = MAX(probe_ssid.last_seen, excluded.last_seen),
                          observations = probe_ssid.observations + 1
                        """,
                        (address, ssid, at, at),
                    )
                    upserted += 1
                    if at > max_seen:
                        max_seen = at
                if upserted or full:
                    _meta_set(hist, "last_synced_observed_at", str(max_seen))
                _meta_set(hist, "last_sync_at", str(time.time()))
                _meta_set(hist, "source_db", str(cyt_db))
        finally:
            src.close()

        total = hist.execute("SELECT COUNT(*) FROM probe_ssid").fetchone()[0]
        devices = hist.execute("SELECT COUNT(DISTINCT address) FROM probe_ssid").fetchone()[0]
        return {
            "upserted_events": upserted,
            "pairs": int(total),
            "devices": int(devices),
            "since": since,
            "elapsed_seconds": round(time.time() - started, 3),
            "history_db": str(history_db),
        }
    finally:
        hist.close()


def purge_stale_devices(*, history_db: Path = HISTORY_DB, before: float) -> dict:
    """Remove probe_ssid rows for MACs whose newest last_seen is before ``before``."""
    conn = _connect(history_db)
    try:
        with conn:
            stale = conn.execute(
                """
                SELECT address FROM probe_ssid
                GROUP BY address
                HAVING MAX(last_seen) < ?
                """,
                (before,),
            ).fetchall()
            deleted = 0
            if stale:
                deleted = conn.execute(
                    """
                    DELETE FROM probe_ssid
                    WHERE address IN (
                        SELECT address FROM probe_ssid
                        GROUP BY address
                        HAVING MAX(last_seen) < ?
                    )
                    """,
                    (before,),
                ).rowcount
            _meta_set(conn, "last_retention_purge_at", str(time.time()))
        return {"deleted_pairs": int(deleted), "purged_devices": len(stale), "before": before}
    finally:
        conn.close()


def probes_for_addresses(addresses: list[str], *, history_db: Path = HISTORY_DB) -> dict[str, list[dict]]:
    macs = sorted({(a or "").upper() for a in addresses if a})
    if not macs:
        return {}
    conn = _connect(history_db)
    try:
        out: dict[str, list[dict]] = {m: [] for m in macs}
        for i in range(0, len(macs), 200):
            chunk = macs[i : i + 200]
            placeholders = ",".join("?" * len(chunk))
            rows = conn.execute(
                f"""
                SELECT address, ssid, first_seen, last_seen, observations
                FROM probe_ssid
                WHERE address IN ({placeholders})
                ORDER BY address, last_seen DESC, ssid
                """,
                chunk,
            )
            for row in rows:
                out[row["address"]].append(
                    {
                        "ssid": row["ssid"],
                        "first_seen": row["first_seen"],
                        "last_seen": row["last_seen"],
                        "observations": row["observations"],
                    }
                )
        return out
    finally:
        conn.close()


def list_probe_devices(*, history_db: Path = HISTORY_DB, known: list[dict] | None = None) -> list[dict]:
    """Every MAC that has probed at least one SSID, with all SSIDs + first/last.

    Includes known/ignored MACs; marks them with ignored=True when present in known.
    """
    known = known or []
    ignored = {(k.get("protocol"), (k.get("address") or "").upper()) for k in known}
    ignored_addrs = {(k.get("address") or "").upper() for k in known}

    conn = _connect(history_db)
    try:
        rows = conn.execute(
            """
            SELECT address,
                   MIN(first_seen) AS first_seen,
                   MAX(last_seen) AS last_seen,
                   SUM(observations) AS probe_events,
                   COUNT(*) AS ssid_count
            FROM probe_ssid
            GROUP BY address
            ORDER BY last_seen DESC, address
            """
        ).fetchall()
        devices = []
        for row in rows:
            address = row["address"]
            ssids = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT ssid, first_seen, last_seen, observations
                    FROM probe_ssid
                    WHERE address = ?
                    ORDER BY last_seen DESC, ssid
                    """,
                    (address,),
                )
            ]
            devices.append(
                {
                    "address": address,
                    "first_seen": row["first_seen"],
                    "last_seen": row["last_seen"],
                    "probe_events": int(row["probe_events"]),
                    "ssid_count": int(row["ssid_count"]),
                    "ssids": [
                        {
                            "ssid": s["ssid"],
                            "first_seen": s["first_seen"],
                            "last_seen": s["last_seen"],
                            "observations": s["observations"],
                        }
                        for s in ssids
                    ],
                    "ssid_names": [s["ssid"] for s in ssids],
                    "ignored": address in ignored_addrs,
                    "known_protocols": sorted({p for p, a in ignored if a == address and p}),
                }
            )
        return devices
    finally:
        conn.close()
