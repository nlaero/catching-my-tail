"""Device/SSID sighting calendars, intraday charts, and weekday/time patterns.

Tracks both MAC addresses and probe-SSIDs. All day/hour bucketing uses America/New_York.
"""
from __future__ import annotations

import sqlite3
import threading
import time
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

DISPLAY_TZ = ZoneInfo("America/New_York")
WEEKDAY_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")

SLOT_MINUTES = 30
MIN_DISTINCT_DAYS = 5
MIN_WEEKDAY_DAYS_FOR_PATTERN = 4
MIN_SLOT_WEEKDAY_HITS = 3
MIN_SPAN_DAYS = 14
MAX_DEVICES_SCAN = 5000
MAX_SSID_SCAN = 2000
MAX_TIMELINE_POINTS = 5000
# Bound full-table scans — patterns only need recent history (HOME digests use 21d).
LOOKBACK_SECONDS = 21 * 86400  # match HOME digest lookback; enough for weekday patterns
MAX_PATTERN_MAC_FILL = 120
MAX_PATTERN_SSID_FILL = 60
# Cap timestamps per device — a few chatty APs have 100k+ rows and dominate fill time.
MAX_SLOT_SAMPLES_PER_DEVICE = 800
_REGULAR_CACHE_TTL = 60.0
_regular_cache: dict[str, tuple[float, dict]] = {}
_regular_lock = threading.Lock()


def _connect(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def _local(ts: float) -> datetime:
    return datetime.fromtimestamp(float(ts), DISPLAY_TZ)


def _slot_index(dt: datetime) -> int:
    return dt.hour * (60 // SLOT_MINUTES) + dt.minute // SLOT_MINUTES


def _slot_label(slot: int) -> str:
    minutes = slot * SLOT_MINUTES
    hour, minute = divmod(minutes, 60)
    period = "AM" if hour < 12 else "PM"
    h12 = hour % 12 or 12
    return f"{h12}:{minute:02d} {period}"


def _format_window(slots: list[int]) -> str:
    if not slots:
        return ""
    start = _slot_label(slots[0])
    end_slot = slots[-1]
    end_minutes = (end_slot + 1) * SLOT_MINUTES
    if end_minutes >= 24 * 60:
        end = "12:00 AM"
    else:
        eh, em = divmod(end_minutes, 60)
        period = "AM" if eh < 12 else "PM"
        h12 = eh % 12 or 12
        end = f"{h12}:{em:02d} {period}"
    if len(slots) == 1:
        return f"~{start}"
    return f"~{start}–{end}"


def _merge_slots(slots: list[int]) -> list[list[int]]:
    if not slots:
        return []
    ordered = sorted(slots)
    groups = [[ordered[0]]]
    for slot in ordered[1:]:
        if slot == groups[-1][-1] + 1:
            groups[-1].append(slot)
        else:
            groups.append([slot])
    return groups


def normalize_kind(kind: str | None) -> str:
    value = (kind or "mac").strip().lower()
    if value in {"mac", "address", "device"}:
        return "mac"
    if value in {"ssid", "probe", "probe_ssid"}:
        return "ssid"
    raise ValueError("kind must be mac or ssid")


def normalize_key(kind: str, key: str) -> str:
    kind = normalize_kind(kind)
    raw = (key or "").strip()
    if not raw:
        raise ValueError("key is required")
    return raw.upper() if kind == "mac" else raw


@dataclass
class _Agg:
    protocol: str
    first_seen: float
    last_seen: float
    observations: int
    day_counts: dict[str, int]
    weekday_slot_dates: dict[int, set[str]]
    weekend_slot_dates: dict[int, set[str]]
    weekday_days: set[str]
    weekend_days: set[str]


def _new_agg(protocol: str, first: float, last: float, observations: int) -> _Agg:
    return _Agg(
        protocol=protocol or "wifi",
        first_seen=float(first),
        last_seen=float(last),
        observations=int(observations),
        day_counts={},
        weekday_slot_dates=defaultdict(set),
        weekend_slot_dates=defaultdict(set),
        weekday_days=set(),
        weekend_days=set(),
    )


def _note_ts(agg: _Agg, ts: float) -> None:
    dt = _local(ts)
    day = dt.date().isoformat()
    slot = _slot_index(dt)
    agg.day_counts[day] = agg.day_counts.get(day, 0) + 1
    if dt.weekday() < 5:
        agg.weekday_days.add(day)
        agg.weekday_slot_dates[slot].add(day)
    else:
        agg.weekend_days.add(day)
        agg.weekend_slot_dates[slot].add(day)


def _lookback_start(now: float | None = None) -> float:
    return float(now if now is not None else time.time()) - LOOKBACK_SECONDS


def _seed_mac_aggs(db_path: Path, *, since: float) -> dict[str, _Agg]:
    conn = _connect(db_path)
    aggs: dict[str, _Agg] = {}
    try:
        rows = conn.execute(
            """
            SELECT address, protocol,
                   COUNT(*) AS observations,
                   MIN(observed_at) AS first_seen,
                   MAX(observed_at) AS last_seen
            FROM observations
            WHERE observed_at >= ?
            GROUP BY address
            ORDER BY MAX(observed_at) DESC
            LIMIT ?
            """,
            (float(since), MAX_DEVICES_SCAN),
        )
        for address, protocol, observations, first_seen, last_seen in rows:
            key = (address or "").upper()
            if key:
                aggs[key] = _new_agg(protocol or "wifi", first_seen, last_seen, observations)
    finally:
        conn.close()
    return aggs


def _seed_ssid_aggs(db_path: Path, *, since: float) -> dict[str, _Agg]:
    conn = _connect(db_path)
    aggs: dict[str, _Agg] = {}
    try:
        rows = conn.execute(
            """
            SELECT json_extract(body, '$.ssid') AS ssid,
                   COUNT(*) AS observations,
                   MIN(observed_at) AS first_seen,
                   MAX(observed_at) AS last_seen
            FROM observations
            WHERE observed_at >= ?
              AND json_extract(body, '$.kind') = 'probe'
              AND length(coalesce(json_extract(body, '$.ssid'), '')) > 0
            GROUP BY ssid
            ORDER BY MAX(observed_at) DESC
            LIMIT ?
            """,
            (float(since), MAX_SSID_SCAN),
        )
        for ssid, observations, first_seen, last_seen in rows:
            key = (ssid or "").strip()
            if key:
                aggs[key] = _new_agg("probe_ssid", first_seen, last_seen, observations)
    finally:
        conn.close()
    return aggs


def _fill_mac_slots(db_path: Path, aggs: dict[str, _Agg], keys: list[str], *, since: float) -> None:
    if not keys:
        return
    conn = _connect(db_path)
    try:
        # Per-device capped reads — IN() without LIMIT pulls 100k+ rows for loud APs.
        for address in keys:
            agg = aggs.get(address)
            if not agg:
                continue
            rows = conn.execute(
                """SELECT observed_at FROM observations
                   WHERE observed_at >= ? AND address = ?
                   ORDER BY observed_at
                   LIMIT ?""",
                (float(since), address, MAX_SLOT_SAMPLES_PER_DEVICE),
            )
            for (observed_at,) in rows:
                _note_ts(agg, float(observed_at))
    finally:
        conn.close()


def _fill_ssid_slots(db_path: Path, aggs: dict[str, _Agg], keys: list[str], *, since: float) -> None:
    if not keys:
        return
    keyset = set(keys)
    samples = {k: 0 for k in keys}
    conn = _connect(db_path)
    try:
        # One window scan — per-SSID json_extract lookups re-scan the whole table.
        rows = conn.execute(
            """
            SELECT json_extract(body, '$.ssid') AS ssid, observed_at
            FROM observations
            WHERE observed_at >= ?
              AND json_extract(body, '$.kind') = 'probe'
              AND length(coalesce(json_extract(body, '$.ssid'), '')) > 0
            ORDER BY observed_at
            """,
            (float(since),),
        )
        for ssid, observed_at in rows:
            name = (ssid or "").strip()
            if name not in keyset:
                continue
            if samples[name] >= MAX_SLOT_SAMPLES_PER_DEVICE:
                continue
            agg = aggs.get(name)
            if not agg:
                continue
            samples[name] += 1
            _note_ts(agg, float(observed_at))
    finally:
        conn.close()


def _detect_patterns(agg: _Agg) -> list[dict]:
    patterns: list[dict] = []
    span_days = max(0, (_local(agg.last_seen).date() - _local(agg.first_seen).date()).days)
    if len(agg.day_counts) < MIN_DISTINCT_DAYS and span_days < MIN_SPAN_DAYS:
        return patterns

    def collect(slot_dates: dict[int, set[str]], kind: str, min_hits: int) -> None:
        strong = [slot for slot, days in slot_dates.items() if len(days) >= min_hits]
        for group in _merge_slots(strong):
            hit_days: set[str] = set()
            for slot in group:
                hit_days |= slot_dates[slot]
            if len(hit_days) < min_hits:
                continue
            center = group[len(group) // 2]
            patterns.append(
                {
                    "kind": kind,
                    "label": f"{'Weekdays' if kind == 'weekday' else 'Weekends'} {_format_window(group)}",
                    "slots": group,
                    "slot_center": center,
                    "time_label": _format_window(group),
                    "distinct_days": len(hit_days),
                    "example_days": sorted(hit_days)[-5:],
                }
            )

    if len(agg.weekday_days) >= MIN_WEEKDAY_DAYS_FOR_PATTERN:
        collect(agg.weekday_slot_dates, "weekday", MIN_SLOT_WEEKDAY_HITS)
    if len(agg.weekend_days) >= 3:
        collect(agg.weekend_slot_dates, "weekend", 2)
    patterns.sort(key=lambda p: (-p["distinct_days"], p["slot_center"]))
    return patterns[:6]


def _typically_seen_summary(patterns: list[dict]) -> str | None:
    if not patterns:
        return None
    weekday = [p for p in patterns if p["kind"] == "weekday"]
    weekend = [p for p in patterns if p["kind"] == "weekend"]
    parts: list[str] = []
    if weekday:
        times = " & ".join(p["time_label"] for p in sorted(weekday, key=lambda p: p["slot_center"])[:3])
        parts.append(f"M–F {times}")
    if weekend:
        times = " & ".join(p["time_label"] for p in sorted(weekend, key=lambda p: p["slot_center"])[:2])
        parts.append(f"Sat–Sun {times}")
    return " · ".join(parts) if parts else None


def _months_for_days(days: list[dict]) -> list[dict]:
    if not days:
        return []
    start = date.fromisoformat(days[0]["date"]).replace(day=1)
    end = date.fromisoformat(days[-1]["date"]).replace(day=1)
    months: list[dict] = []
    cur = start
    while cur <= end:
        months.append({"year": cur.year, "month": cur.month, "label": cur.strftime("%B %Y")})
        cur = date(cur.year + 1, 1, 1) if cur.month == 12 else date(cur.year, cur.month + 1, 1)
    return months


def _bucket_rows(rows) -> tuple[list[dict], list[dict], int, bool]:
    times: list[dict] = []
    buckets = [0] * (24 * (60 // SLOT_MINUTES))
    total = 0
    truncated = False
    for (observed_at,) in rows:
        ts = float(observed_at)
        dt = _local(ts)
        buckets[_slot_index(dt)] += 1
        total += 1
        if len(times) < MAX_TIMELINE_POINTS:
            times.append(
                {
                    "observed_at": ts,
                    "local_time": dt.strftime("%H:%M:%S"),
                    "hour": dt.hour,
                    "minute": dt.minute,
                }
            )
        else:
            truncated = True
    chart = [
        {
            "slot": i,
            "label": _slot_label(i),
            "hour": (i * SLOT_MINUTES) // 60,
            "minute": (i * SLOT_MINUTES) % 60,
            "count": buckets[i],
        }
        for i in range(len(buckets))
    ]
    return chart, times, total, truncated


def _row_from_agg(
    *,
    kind: str,
    key: str,
    agg: _Agg,
    ignored: bool,
    label: str = "",
) -> dict:
    patterns = _detect_patterns(agg) if agg.day_counts else []
    summary = _typically_seen_summary(patterns)
    days_seen = len(agg.day_counts) if agg.day_counts else (
        1 + (_local(agg.last_seen).date() - _local(agg.first_seen).date()).days
    )
    return {
        "kind": kind,
        "key": key,
        "address": key if kind == "mac" else "",
        "ssid": key if kind == "ssid" else "",
        "protocol": agg.protocol,
        "label": label or "",
        "ignored": ignored,
        "first_seen": agg.first_seen,
        "last_seen": agg.last_seen,
        "observations": agg.observations,
        "days_seen": days_seen,
        "weekday_days": len(agg.weekday_days),
        "weekend_days": len(agg.weekend_days),
        "patterns": patterns,
        "typically_seen": summary,
        "timezone": "America/New_York",
    }


def _partition(rows: list[dict], *, include_emerging: bool) -> tuple[list[dict], list[dict]]:
    regular: list[dict] = []
    emerging: list[dict] = []
    for row in rows:
        if row.get("typically_seen") and row.get("patterns"):
            regular.append(row)
        elif include_emerging and row["days_seen"] >= 2:
            emerging.append(row)
        elif include_emerging and row["days_seen"] == 1 and row["observations"] >= 10:
            emerging.append(row)
    regular.sort(key=lambda r: (-len(r["patterns"]), -r["days_seen"], -r["last_seen"]))
    emerging.sort(key=lambda r: (-r["days_seen"], -r["observations"], -r["last_seen"]))
    return regular, emerging[:100]


def list_regular_devices(
    db_path: Path,
    *,
    known: list[dict] | None = None,
    ignored_ssids: list[str] | None = None,
    include_emerging: bool = True,
    include_ignored: bool = False,
) -> dict:
    """MAC + probe-SSID regularity lists. Ignored entries hidden unless include_ignored."""
    known = known or []
    ignored_macs = {(k.get("address") or "").upper() for k in known}
    mac_labels = {(k.get("address") or "").upper(): (k.get("label") or "") for k in known}
    ignored_ssid_set = {s for s in (ignored_ssids or []) if s}
    cache_key = (
        f"{Path(db_path).resolve()}|{include_emerging}|{include_ignored}|"
        f"{len(ignored_macs)}|{len(ignored_ssid_set)}"
    )
    now = time.time()
    with _regular_lock:
        hit = _regular_cache.get(cache_key)
        if hit and now - hit[0] < _REGULAR_CACHE_TTL:
            cached = dict(hit[1])
            cached["cache"] = "hit"
            return cached

    started = time.time()
    since = _lookback_start(now)
    mac_aggs = _seed_mac_aggs(db_path, since=since)
    ssid_aggs = _seed_ssid_aggs(db_path, since=since)

    pattern_macs = [
        addr
        for addr, agg in mac_aggs.items()
        if (_local(agg.last_seen).date() - _local(agg.first_seen).date()).days >= 1
    ]
    pattern_ssids = [
        ssid
        for ssid, agg in ssid_aggs.items()
        if (_local(agg.last_seen).date() - _local(agg.first_seen).date()).days >= 1
    ]
    # Cap slot fills — full history per device is the expensive path on large stores.
    pattern_macs = sorted(pattern_macs, key=lambda a: -mac_aggs[a].observations)[:MAX_PATTERN_MAC_FILL]
    pattern_ssids = sorted(pattern_ssids, key=lambda s: -ssid_aggs[s].observations)[:MAX_PATTERN_SSID_FILL]
    _fill_mac_slots(db_path, mac_aggs, pattern_macs, since=since)
    _fill_ssid_slots(db_path, ssid_aggs, pattern_ssids, since=since)

    mac_rows = []
    skipped_ignored_macs = 0
    for address, agg in mac_aggs.items():
        ignored = address in ignored_macs
        if ignored and not include_ignored:
            skipped_ignored_macs += 1
            continue
        mac_rows.append(
            _row_from_agg(
                kind="mac",
                key=address,
                agg=agg,
                ignored=ignored,
                label=mac_labels.get(address) or "",
            )
        )

    ssid_rows = []
    skipped_ignored_ssids = 0
    for ssid, agg in ssid_aggs.items():
        ignored = ssid in ignored_ssid_set
        if ignored and not include_ignored:
            skipped_ignored_ssids += 1
            continue
        ssid_rows.append(_row_from_agg(kind="ssid", key=ssid, agg=agg, ignored=ignored))

    mac_regular, mac_emerging = _partition(mac_rows, include_emerging=include_emerging)
    ssid_regular, ssid_emerging = _partition(ssid_rows, include_emerging=include_emerging)

    # Combined lists (MACs + SSIDs) for the page, still tagged with kind.
    regular = sorted(
        mac_regular + ssid_regular,
        key=lambda r: (-len(r["patterns"]), -r["days_seen"], -r["last_seen"]),
    )
    emerging = sorted(
        mac_emerging + ssid_emerging,
        key=lambda r: (-r["days_seen"], -r["observations"], -r["last_seen"]),
    )[:100]

    payload = {
        "timezone": "America/New_York",
        "include_ignored": include_ignored,
        "regular": regular,
        "emerging": emerging,
        "regular_macs": mac_regular,
        "emerging_macs": mac_emerging,
        "regular_ssids": ssid_regular,
        "emerging_ssids": ssid_emerging,
        "scanned_devices": len(mac_aggs),
        "scanned_ssids": len(ssid_aggs),
        "hidden_ignored_macs": skipped_ignored_macs,
        "hidden_ignored_ssids": skipped_ignored_ssids,
        "lookback_days": LOOKBACK_SECONDS // 86400,
        "thresholds": {
            "min_distinct_days": MIN_DISTINCT_DAYS,
            "min_weekday_days": MIN_WEEKDAY_DAYS_FOR_PATTERN,
            "min_slot_weekday_hits": MIN_SLOT_WEEKDAY_HITS,
            "slot_minutes": SLOT_MINUTES,
            "min_span_days": MIN_SPAN_DAYS,
        },
        "elapsed_seconds": round(time.time() - started, 3),
        "cache": "miss",
    }
    with _regular_lock:
        _regular_cache[cache_key] = (time.time(), payload)
    return payload


def entity_calendar(db_path: Path, *, kind: str, key: str) -> dict:
    kind = normalize_kind(kind)
    key = normalize_key(kind, key)
    conn = _connect(db_path)
    try:
        if kind == "mac":
            rows = conn.execute(
                "SELECT observed_at, protocol FROM observations WHERE address = ? ORDER BY observed_at",
                (key,),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT observed_at, 'probe_ssid'
                FROM observations
                WHERE json_extract(body, '$.kind') = 'probe'
                  AND json_extract(body, '$.ssid') = ?
                ORDER BY observed_at
                """,
                (key,),
            ).fetchall()
    finally:
        conn.close()

    day_counts: dict[str, int] = {}
    protocol = "wifi" if kind == "mac" else "probe_ssid"
    first_seen = None
    last_seen = None
    for observed_at, proto in rows:
        ts = float(observed_at)
        day = _local(ts).date().isoformat()
        day_counts[day] = day_counts.get(day, 0) + 1
        first_seen = ts if first_seen is None else min(first_seen, ts)
        last_seen = ts if last_seen is None else max(last_seen, ts)
        if proto:
            protocol = proto

    days = [
        {"date": day, "observations": count, "weekday": WEEKDAY_NAMES[date.fromisoformat(day).weekday()]}
        for day, count in sorted(day_counts.items())
    ]
    return {
        "kind": kind,
        "key": key,
        "address": key if kind == "mac" else "",
        "ssid": key if kind == "ssid" else "",
        "protocol": protocol,
        "timezone": "America/New_York",
        "first_seen": first_seen,
        "last_seen": last_seen,
        "observations": sum(day_counts.values()),
        "days_seen": len(day_counts),
        "days": days,
        "months": _months_for_days(days),
    }


def entity_day_chart(db_path: Path, *, kind: str, key: str, day: str) -> dict:
    kind = normalize_kind(kind)
    key = normalize_key(kind, key)
    try:
        day_date = date.fromisoformat(day)
    except ValueError as exc:
        raise ValueError("day must be YYYY-MM-DD") from exc

    start_local = datetime(day_date.year, day_date.month, day_date.day, tzinfo=DISPLAY_TZ)
    end_local = start_local + timedelta(days=1)
    start_ts = start_local.timestamp()
    end_ts = end_local.timestamp()

    conn = _connect(db_path)
    try:
        if kind == "mac":
            rows = conn.execute(
                """
                SELECT observed_at FROM observations
                WHERE address = ? AND observed_at >= ? AND observed_at < ?
                ORDER BY observed_at
                """,
                (key, start_ts, end_ts),
            )
        else:
            rows = conn.execute(
                """
                SELECT observed_at FROM observations
                WHERE json_extract(body, '$.kind') = 'probe'
                  AND json_extract(body, '$.ssid') = ?
                  AND observed_at >= ? AND observed_at < ?
                ORDER BY observed_at
                """,
                (key, start_ts, end_ts),
            )
        chart, times, total, truncated = _bucket_rows(rows)
    finally:
        conn.close()

    return {
        "kind": kind,
        "key": key,
        "address": key if kind == "mac" else "",
        "ssid": key if kind == "ssid" else "",
        "day": day,
        "weekday": WEEKDAY_NAMES[day_date.weekday()],
        "timezone": "America/New_York",
        "observations": total,
        "slot_minutes": SLOT_MINUTES,
        "buckets": chart,
        "times": times[:500],
        "truncated": truncated,
    }


def entity_regularity_detail(
    db_path: Path,
    *,
    kind: str,
    key: str,
    known: list[dict] | None = None,
    ignored_ssids: list[str] | None = None,
) -> dict:
    kind = normalize_kind(kind)
    key = normalize_key(kind, key)
    known = known or []
    ignored_macs = {(k.get("address") or "").upper() for k in known}
    mac_labels = {(k.get("address") or "").upper(): (k.get("label") or "") for k in known}
    ignored_ssid_set = {s for s in (ignored_ssids or []) if s}

    cal = entity_calendar(db_path, kind=kind, key=key)
    conn = _connect(db_path)
    try:
        if kind == "mac":
            rows = conn.execute(
                "SELECT protocol, observed_at FROM observations WHERE address = ? ORDER BY observed_at",
                (key,),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT 'probe_ssid', observed_at FROM observations
                WHERE json_extract(body, '$.kind') = 'probe'
                  AND json_extract(body, '$.ssid') = ?
                ORDER BY observed_at
                """,
                (key,),
            ).fetchall()
    finally:
        conn.close()

    ignored = (key in ignored_macs) if kind == "mac" else (key in ignored_ssid_set)
    label = mac_labels.get(key, "") if kind == "mac" else ""

    if not rows:
        return {
            "kind": kind,
            "key": key,
            "address": key if kind == "mac" else "",
            "ssid": key if kind == "ssid" else "",
            "found": False,
            "timezone": "America/New_York",
            "ignored": ignored,
            "label": label,
            "calendar": cal,
            "patterns": [],
            "typically_seen": None,
        }

    agg = _new_agg(rows[0][0] or ("wifi" if kind == "mac" else "probe_ssid"), rows[0][1], rows[0][1], 0)
    for protocol, observed_at in rows:
        ts = float(observed_at)
        agg.observations += 1
        agg.last_seen = max(agg.last_seen, ts)
        agg.first_seen = min(agg.first_seen, ts)
        if protocol:
            agg.protocol = protocol
        _note_ts(agg, ts)

    patterns = _detect_patterns(agg)
    return {
        "kind": kind,
        "key": key,
        "address": key if kind == "mac" else "",
        "ssid": key if kind == "ssid" else "",
        "found": True,
        "protocol": agg.protocol,
        "ignored": ignored,
        "label": label,
        "timezone": "America/New_York",
        "first_seen": agg.first_seen,
        "last_seen": agg.last_seen,
        "observations": agg.observations,
        "days_seen": len(agg.day_counts),
        "patterns": patterns,
        "typically_seen": _typically_seen_summary(patterns),
        "calendar": cal,
    }


# Back-compat aliases used by older call sites / tests.
def device_calendar(db_path: Path, address: str) -> dict:
    return entity_calendar(db_path, kind="mac", key=address)


def device_day_chart(db_path: Path, address: str, day: str) -> dict:
    return entity_day_chart(db_path, kind="mac", key=address, day=day)


def device_regularity_detail(db_path: Path, address: str, *, known: list[dict] | None = None) -> dict:
    return entity_regularity_detail(db_path, kind="mac", key=address, known=known)
