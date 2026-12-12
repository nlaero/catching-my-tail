"""Devices / SSIDs observed in a user-specified local date-time range."""
from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

DISPLAY_TZ = ZoneInfo("America/New_York")
MAX_RANGE_SECONDS = 31 * 86400  # ~1 month
DEFAULT_RANGE_SECONDS = 24 * 3600


@dataclass
class _Agg:
    first_seen: float
    last_seen: float
    observations: int = 0
    ssids: set[str] = field(default_factory=set)
    addresses: set[str] = field(default_factory=set)
    sessions: set[str] = field(default_factory=set)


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

    conn = sqlite3.connect(str(db_path), timeout=30)
    try:
        conn.execute("PRAGMA busy_timeout=30000")
        cur = conn.execute(
            """
            SELECT protocol, address, observed_at, body
            FROM observations
            WHERE observed_at BETWEEN ? AND ?
            ORDER BY observed_at
            """,
            (float(start_ts), float(end_ts)),
        )
        scanned = 0
        for protocol, address, observed_at, body_raw in cur:
            scanned += 1
            if protocol != "wifi":
                continue
            addr = (address or "").upper()
            if not addr:
                continue
            try:
                body = json.loads(body_raw) if body_raw else {}
            except json.JSONDecodeError:
                body = {}
            obs_kind = body.get("kind")
            # SSID always means directed/probe (requested) names — never AP beacons alone.
            raw_ssid = body.get("ssid")
            probe_ssid = None
            if obs_kind == "probe" and isinstance(raw_ssid, str):
                probe_ssid = raw_ssid.strip() or None
            session = body.get("session")
            ts = float(observed_at)

            if kind in {"all", "mac"}:
                agg = macs.get(addr)
                if agg is None:
                    agg = _Agg(first_seen=ts, last_seen=ts)
                    macs[addr] = agg
                agg.observations += 1
                agg.first_seen = min(agg.first_seen, ts)
                agg.last_seen = max(agg.last_seen, ts)
                if probe_ssid:
                    agg.ssids.add(probe_ssid)
                if session:
                    agg.sessions.add(str(session))

            if probe_ssid and kind in {"all", "ssid"}:
                sagg = ssids.get(probe_ssid)
                if sagg is None:
                    sagg = _Agg(first_seen=ts, last_seen=ts)
                    ssids[probe_ssid] = sagg
                sagg.observations += 1
                sagg.first_seen = min(sagg.first_seen, ts)
                sagg.last_seen = max(sagg.last_seen, ts)
                sagg.addresses.add(addr)
                if session:
                    sagg.sessions.add(str(session))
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
        "results": rows,
        "generated_at": time.time(),
        "generated_at_local": format_local(time.time()),
    }


def default_range_bounds() -> tuple[float, float]:
    end = time.time()
    start = end - DEFAULT_RANGE_SECONDS
    return start, end
