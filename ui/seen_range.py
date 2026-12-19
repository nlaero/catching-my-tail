"""Devices / SSIDs observed in a user-specified local date-time range."""
from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

DISPLAY_TZ = ZoneInfo("America/New_York")
MAX_RANGE_SECONDS = 31 * 86400  # ~1 month
DEFAULT_RANGE_SECONDS = 24 * 3600
# Seen-in-period label only (not a permanent device attribute).
PASSERBY_OBS = 2
PASSERBY_MIN_BREAK_SECONDS = 15 * 60


@dataclass
class _Agg:
    first_seen: float
    last_seen: float
    observations: int = 0
    ssids: set[str] = field(default_factory=set)
    addresses: set[str] = field(default_factory=set)
    sessions: set[str] = field(default_factory=set)

    def is_passerby(self) -> bool:
        """Exactly 2 observations in-range with ≥15 minutes between them."""
        if self.observations != PASSERBY_OBS:
            return False
        return (self.last_seen - self.first_seen) >= PASSERBY_MIN_BREAK_SECONDS


def parse_local_dt(value: str | None, *, end_of_minute: bool = False) -> float | None:
    """Parse ISO-ish local America/New_York datetime to epoch seconds."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    # datetime-local: 2026-12-11T21:30
    text = text.replace("Z", "+00:00")
    try:
        if "T" in text or " " in text:
            raw = text.replace(" ", "T")
            # Allow seconds optional
            dt = datetime.fromisoformat(raw)
        else:
            dt = datetime.fromisoformat(text + "T00:00:00")
    except ValueError as exc:
        raise ValueError(f"invalid datetime: {value}") from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=DISPLAY_TZ)
    if end_of_minute and dt.second == 0 and "." not in text:
        # Treat bare minute as inclusive end of that minute.
        dt = dt.replace(second=59, microsecond=999999)
    return dt.timestamp()


def format_local(ts: float | None) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(float(ts), DISPLAY_TZ).strftime("%Y-%m-%d %H:%M:%S %Z")


def _row_payload(kind: str, key: str, agg: _Agg, *, ignored: bool, label: str = "") -> dict:
    passerby = agg.is_passerby()
    return {
        "kind": kind,
        "key": key,
        "label": label,
        "ignored": ignored,
        "observations": agg.observations,
        "first_seen": agg.first_seen,
        "last_seen": agg.last_seen,
        "first_seen_local": format_local(agg.first_seen),
        "last_seen_local": format_local(agg.last_seen),
        "span_seconds": max(0.0, float(agg.last_seen) - float(agg.first_seen)),
        "passerby": passerby,
        "range_labels": ["passerby"] if passerby else [],
        "ssids": sorted(agg.ssids)[:40],
        "ssid_count": len(agg.ssids),
        "addresses": sorted(agg.addresses)[:40] if kind == "ssid" else [],
        "address_count": len(agg.addresses) if kind == "ssid" else 0,
        "sessions": sorted(s for s in agg.sessions if s)[:12],
        "history_href": f"/history?kind={kind}&key={key}",
    }


def list_seen_in_range(
    db_path: Path,
    *,
    start_ts: float,
    end_ts: float,
    known: list[dict] | None = None,
    ignored_ssids: list[str] | None = None,
    include_ignored: bool = False,
    kind: str = "all",
    limit: int = 500,
) -> dict:
    if end_ts < start_ts:
        raise ValueError("end must be after start")
    span = end_ts - start_ts
    if span > MAX_RANGE_SECONDS:
        raise ValueError(f"range must be ≤ {MAX_RANGE_SECONDS // 86400} days")
    if span < 0:
        raise ValueError("invalid range")

    kind = (kind or "all").lower()
    if kind not in {"all", "mac", "ssid"}:
        raise ValueError("kind must be all, mac, or ssid")

    known = known or []
    ignored_macs = {(k.get("address") or "").upper() for k in known}
    mac_labels = {(k.get("address") or "").upper(): (k.get("label") or "") for k in known}
    ignored_ssid_set = {s for s in (ignored_ssids or []) if s}

    macs: dict[str, _Agg] = {}
    ssids: dict[str, _Agg] = {}
    scanned = 0
    started = time.time()

    conn = sqlite3.connect(str(db_path), timeout=30)
    try:
        conn.execute("PRAGMA busy_timeout=30000")
        # Fast path: aggregate MACs in SQL (uses observed_at index) — no per-row JSON parse.
        if kind in {"all", "mac"}:
            cur = conn.execute(
                """
                SELECT address,
                       COUNT(*) AS observations,
                       MIN(observed_at) AS first_seen,
                       MAX(observed_at) AS last_seen
                FROM observations
                WHERE observed_at BETWEEN ? AND ?
                  AND protocol = 'wifi'
                  AND address IS NOT NULL
                  AND address != ''
                GROUP BY address
                """,
                (float(start_ts), float(end_ts)),
            )
            for address, observations, first_seen, last_seen in cur:
                addr = (address or "").upper()
                if not addr:
                    continue
                scanned += int(observations or 0)
                macs[addr] = _Agg(
                    first_seen=float(first_seen),
                    last_seen=float(last_seen),
                    observations=int(observations or 0),
                )

        # Probe SSIDs: SQL aggregate. For kind=all, skip when the window is large —
        # json_extract GROUP BY over ~1M rows dominates; MACs remain the primary list.
        want_ssids = kind == "ssid" or (kind == "all" and span <= 6 * 3600)
        if want_ssids:
            cur = conn.execute(
                """
                SELECT json_extract(body, '$.ssid') AS ssid,
                       COUNT(*) AS observations,
                       MIN(observed_at) AS first_seen,
                       MAX(observed_at) AS last_seen
                FROM observations
                WHERE observed_at BETWEEN ? AND ?
                  AND protocol = 'wifi'
                  AND json_extract(body, '$.kind') = 'probe'
                  AND length(coalesce(json_extract(body, '$.ssid'), '')) > 0
                GROUP BY ssid
                """,
                (float(start_ts), float(end_ts)),
            )
            for ssid, observations, first_seen, last_seen in cur:
                name = (ssid or "").strip()
                if not name:
                    continue
                if kind == "ssid":
                    scanned += int(observations or 0)
                ssids[name] = _Agg(
                    first_seen=float(first_seen),
                    last_seen=float(last_seen),
                    observations=int(observations or 0),
                )
    finally:
        conn.close()

    rows: list[dict] = []
    skipped_ignored = 0

    if kind in {"all", "mac"}:
        for addr, agg in macs.items():
            ignored = addr in ignored_macs
            if ignored and not include_ignored:
                skipped_ignored += 1
                continue
            rows.append(
                _row_payload(
                    "mac",
                    addr,
                    agg,
                    ignored=ignored,
                    label=mac_labels.get(addr) or "",
                )
            )

    if kind in {"all", "ssid"}:
        for ssid, agg in ssids.items():
            ignored = ssid in ignored_ssid_set
            if ignored and not include_ignored:
                skipped_ignored += 1
                continue
            rows.append(_row_payload("ssid", ssid, agg, ignored=ignored))

    rows.sort(key=lambda r: (-r["observations"], -r["last_seen"], r["key"]))
    truncated = len(rows) > limit
    rows = rows[:limit]
    passerby_count = sum(1 for r in rows if r.get("passerby"))

    # Optional: fill sessions for MAC-only queries on the truncated result set.
    if kind == "mac" and rows:
        top = [r["key"] for r in rows[: min(80, len(rows))]]
        try:
            conn = sqlite3.connect(str(db_path), timeout=10)
            try:
                conn.execute("PRAGMA busy_timeout=10000")
                for i in range(0, len(top), 40):
                    chunk = top[i : i + 40]
                    placeholders = ",".join("?" * len(chunk))
                    cur = conn.execute(
                        f"""
                        SELECT address, json_extract(body, '$.session') AS session,
                               json_extract(body, '$.ssid') AS ssid,
                               json_extract(body, '$.kind') AS kind
                        FROM observations
                        WHERE observed_at BETWEEN ? AND ?
                          AND address IN ({placeholders})
                        """,
                        [float(start_ts), float(end_ts), *chunk],
                    )
                    by_addr = {r["key"]: r for r in rows if r["key"] in chunk}
                    for address, session, ssid, obs_kind in cur:
                        payload = by_addr.get((address or "").upper())
                        if not payload:
                            continue
                        if session:
                            sess = payload.setdefault("sessions", [])
                            if session not in sess and len(sess) < 12:
                                sess.append(str(session))
                        if obs_kind == "probe" and isinstance(ssid, str) and ssid.strip():
                            names = payload.setdefault("ssids", [])
                            name = ssid.strip()
                            if name not in names and len(names) < 40:
                                names.append(name)
                                payload["ssid_count"] = len(names)
            finally:
                conn.close()
        except sqlite3.Error:
            pass

    return {
        "timezone": "America/New_York",
        "start": start_ts,
        "end": end_ts,
        "start_local": format_local(start_ts),
        "end_local": format_local(end_ts),
        "kind": kind,
        "include_ignored": include_ignored,
        "scanned_observations": scanned,
        "skipped_ignored": skipped_ignored,
        "truncated": truncated,
        "limit": limit,
        "count": len(rows),
        "mac_count": sum(1 for r in rows if r["kind"] == "mac"),
        "ssid_count": sum(1 for r in rows if r["kind"] == "ssid"),
        "passerby_count": passerby_count,
        "passerby_rule": {
            "observations": PASSERBY_OBS,
            "min_break_seconds": PASSERBY_MIN_BREAK_SECONDS,
            "note": (
                "Passerby is a Seen-in-period label for this range only "
                "(exactly 2 observations with ≥15 minutes between them). "
                "It is not a permanent device label."
            ),
        },
        "results": rows,
        "generated_at": time.time(),
        "generated_at_local": format_local(time.time()),
        "elapsed_seconds": round(time.time() - started, 3),
    }


def default_range_bounds() -> tuple[float, float]:
    end = time.time()
    start = end - DEFAULT_RANGE_SECONDS
    return start, end
