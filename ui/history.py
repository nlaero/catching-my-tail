"""Cross-window / cross-day history lookup against cyt.sqlite3 (read-only queries)."""
from __future__ import annotations

import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

# Display zone for day-bucketing (Nathan / America/New_York).
DISPLAY_TZ = ZoneInfo("America/New_York")


def _day_key(ts: float) -> str:
    return datetime.fromtimestamp(ts, DISPLAY_TZ).date().isoformat()


def _days_between(earlier: float, later: float) -> int:
    a = datetime.fromtimestamp(earlier, DISPLAY_TZ).date()
    b = datetime.fromtimestamp(later, DISPLAY_TZ).date()
    return max(0, (b - a).days)


def connect_ro(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True, timeout=2)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    return conn


def list_sessions(db_path: Path) -> list[dict]:
    """Distinct CYT sessions seen in the store (from observation bodies + sources)."""
    try:
        conn = connect_ro(db_path)
    except sqlite3.Error:
        return []
    try:
        rows = conn.execute(
            """
            SELECT json_extract(body, '$.session') AS session,
                   MIN(observed_at) AS first_seen,
                   MAX(observed_at) AS last_seen,
                   COUNT(*) AS observations
            FROM observations
            WHERE json_extract(body, '$.session') IS NOT NULL
            GROUP BY session
            ORDER BY last_seen DESC
            """
        ).fetchall()
        return [dict(r) for r in rows if r["session"]]
    except sqlite3.Error:
        return []
    finally:
        conn.close()


def lookup_mac_history(db_path: Path, macs: list[str], *, before: float, now: float | None = None) -> dict[str, dict]:
    """Prior sightings of MACs strictly before `before` (usually window start)."""
    now = time.time() if now is None else now
    macs = sorted({m.upper() for m in macs if m})
    if not macs:
        return {}
    try:
        conn = connect_ro(db_path)
    except sqlite3.Error:
        return {}
    out: dict[str, dict] = {}
    try:
        # Chunk IN lists to keep SQL bounded.
        for i in range(0, len(macs), 200):
            chunk = macs[i : i + 200]
            placeholders = ",".join("?" * len(chunk))
            sql = f"""
                SELECT address,
                       MIN(observed_at) AS first_seen,
                       MAX(observed_at) AS last_seen,
                       COUNT(*) AS observations,
                       GROUP_CONCAT(DISTINCT json_extract(body, '$.session')) AS sessions
                FROM observations
                WHERE observed_at < ?
                  AND address IN ({placeholders})
                GROUP BY address
            """
            for row in conn.execute(sql, [before, *chunk]):
                out[row["address"].upper()] = _summarize(row, now)
    except sqlite3.Error:
        return out
    finally:
        conn.close()
    return out


def lookup_ssid_history(db_path: Path, ssids: list[str], *, before: float, now: float | None = None) -> dict[str, dict]:
    """Prior directed/probe SSID sightings strictly before `before`."""
    now = time.time() if now is None else now
    ssids = sorted({s for s in ssids if s and s.strip()})
    if not ssids:
        return {}
    try:
        conn = connect_ro(db_path)
    except sqlite3.Error:
        return {}
    out: dict[str, dict] = {}
    try:
        for i in range(0, len(ssids), 100):
            chunk = ssids[i : i + 100]
            placeholders = ",".join("?" * len(chunk))
            sql = f"""
                SELECT json_extract(body, '$.ssid') AS ssid,
                       MIN(observed_at) AS first_seen,
                       MAX(observed_at) AS last_seen,
                       COUNT(*) AS observations,
                       GROUP_CONCAT(DISTINCT json_extract(body, '$.session')) AS sessions
                FROM observations
                WHERE observed_at < ?
                  AND json_extract(body, '$.ssid') IN ({placeholders})
                  AND length(json_extract(body, '$.ssid')) > 0
                GROUP BY ssid
            """
            for row in conn.execute(sql, [before, *chunk]):
                if row["ssid"]:
                    out[row["ssid"]] = _summarize(row, now)
    except sqlite3.Error:
        return out
    finally:
        conn.close()
    return out


def _summarize(row: sqlite3.Row, now: float) -> dict:
    first = float(row["first_seen"])
    last = float(row["last_seen"])
    sessions = [s for s in (row["sessions"] or "").split(",") if s]
    days_ago = _days_between(last, now)
    prior_days = sorted({_day_key(first), _day_key(last)})
    if days_ago <= 0:
        label = "also seen earlier today (before this window)"
    elif days_ago == 1:
        label = "also seen 1 day ago"
    else:
        label = f"also seen {days_ago} days ago"
    if len(sessions) > 1 or (sessions and sessions != ["trip-001"]):
        # Always mention session when multiple, or when not the default label alone with multi-day.
        label = f"{label} · prior session {', '.join(sessions[:3])}"
    elif sessions:
        label = f"{label} · session {sessions[0]}"
    return {
        "first_seen": first,
        "last_seen": last,
        "observations": int(row["observations"]),
        "sessions": sessions,
        "days_ago": days_ago,
        "prior_days": prior_days,
        "label": label,
        "prior_trip": len(sessions) > 1 or days_ago > 0,
    }


def attach_history(rows: list[dict], db_path: Path, *, window_start: float, now: float | None = None) -> list[dict]:
    """Mutate/enrich result rows with a `history` object when prior sightings exist."""
    now = time.time() if now is None else now
    macs: list[str] = []
    ssids: list[str] = []
    for row in rows:
        is_ssid = row.get("match_kind") == "directed_ssid" or row.get("protocol") == "wifi_ssid"
        if is_ssid:
            name = row.get("ssid") or row.get("address")
            if name:
                ssids.append(name)
            for addr in row.get("contributor_addresses") or []:
                macs.append(addr)
        else:
            if row.get("address"):
                macs.append(row["address"])

    mac_hist = lookup_mac_history(db_path, macs, before=window_start, now=now)
    ssid_hist = lookup_ssid_history(db_path, ssids, before=window_start, now=now)

    for row in rows:
        is_ssid = row.get("match_kind") == "directed_ssid" or row.get("protocol") == "wifi_ssid"
        if is_ssid:
            name = row.get("ssid") or row.get("address")
            hist = ssid_hist.get(name) if name else None
            # Also note if any contributor MAC has prior history
            contrib_hits = []
            for addr in row.get("contributor_addresses") or []:
                h = mac_hist.get(addr.upper())
                if h:
                    contrib_hits.append({"address": addr.upper(), **h})
            if hist or contrib_hits:
                row["history"] = hist or {
                    "label": f"contributor MAC seen before · {contrib_hits[0]['label']}",
                    "days_ago": contrib_hits[0]["days_ago"],
                    "sessions": contrib_hits[0]["sessions"],
                    "first_seen": contrib_hits[0]["first_seen"],
                    "last_seen": contrib_hits[0]["last_seen"],
                    "observations": contrib_hits[0]["observations"],
                    "prior_trip": contrib_hits[0]["prior_trip"],
                    "via_contributor": True,
                }
                if contrib_hits:
                    row["history"]["contributor_hits"] = contrib_hits[:5]
            else:
                row["history"] = None
        else:
            row["history"] = mac_hist.get((row.get("address") or "").upper())
    return rows
