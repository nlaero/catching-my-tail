"""SITE SURVEY mode: cases → sites → scan runs; cross-site compare.

Capture stays off until a case and site are selected and scanning is started.
Each site run uses a dedicated cyt-ingest session. Stop scanning ends the run.
GPS is attached when available; otherwise an optional address is kept on the site.
"""
from __future__ import annotations

import os
import re
import sqlite3
import time
import uuid
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

DISPLAY_TZ = ZoneInfo("America/New_York")
ROOT = Path(__file__).resolve().parent
CYT_HOME = Path(os.environ.get("CYT_HOME", str(ROOT.parent)))
SURVEY_PATH = Path(os.environ.get("CYT_SURVEY", str(CYT_HOME / "survey_cases.json")))


def _now() -> float:
    return time.time()


def _new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


def _slug(text: str, *, fallback: str = "x") -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]+", "-", (text or "").strip().lower()).strip("-")
    return (cleaned[:24] or fallback)


def _empty_store() -> dict:
    return {
        "version": 1,
        "active_case_id": None,
        "active_site_id": None,
        "scanning": False,
        "active_run_id": None,
        "cases": [],
    }


def load_survey() -> dict:
    try:
        data = __import__("json").loads(SURVEY_PATH.read_text())
    except (FileNotFoundError, OSError, ValueError):
        return _empty_store()
    if not isinstance(data, dict):
        return _empty_store()
    data.setdefault("version", 1)
    data.setdefault("active_case_id", None)
    data.setdefault("active_site_id", None)
    data.setdefault("scanning", False)
    data.setdefault("active_run_id", None)
    data.setdefault("cases", [])
    if not isinstance(data["cases"], list):
        data["cases"] = []
    return data


def save_survey(data: dict) -> None:
    SURVEY_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = SURVEY_PATH.with_suffix(SURVEY_PATH.suffix + ".tmp")
    payload = __import__("json").dumps(data, indent=2, sort_keys=True) + "\n"
    tmp.write_text(payload)
    tmp.replace(SURVEY_PATH)


def _find_case(data: dict, case_id: str | None) -> dict | None:
    if not case_id:
        return None
    for case in data.get("cases") or []:
        if case.get("id") == case_id:
            return case
    return None


def _find_site(case: dict | None, site_id: str | None) -> dict | None:
    if not case or not site_id:
        return None
    for site in case.get("sites") or []:
        if site.get("id") == site_id:
            return site
    return None


def _find_run(site: dict | None, run_id: str | None) -> dict | None:
    if not site or not run_id:
        return None
    for run in site.get("runs") or []:
        if run.get("id") == run_id:
            return run
    return None


def _public_site(site: dict) -> dict:
    runs = site.get("runs") or []
    active = next((r for r in runs if r.get("active")), None)
    return {
        "id": site.get("id"),
        "name": site.get("name"),
        "address": site.get("address") or "",
        "lat": site.get("lat"),
        "lon": site.get("lon"),
        "gps_source": site.get("gps_source") or "none",
        "created_at": site.get("created_at"),
        "updated_at": site.get("updated_at"),
        "run_count": len(runs),
        "sessions": [r.get("session") for r in runs if r.get("session")],
        "active_run": (
            {
                "id": active.get("id"),
                "session": active.get("session"),
                "started_at": active.get("started_at"),
            }
            if active
            else None
        ),
    }


def _public_case(case: dict) -> dict:
    sites = [_public_site(s) for s in (case.get("sites") or [])]
    return {
        "id": case.get("id"),
        "name": case.get("name"),
        "created_at": case.get("created_at"),
        "updated_at": case.get("updated_at"),
        "site_count": len(sites),
        "sites": sites,
    }


def survey_public() -> dict:
    data = load_survey()
    case = _find_case(data, data.get("active_case_id"))
    site = _find_site(case, data.get("active_site_id"))
    run = _find_run(site, data.get("active_run_id")) if data.get("scanning") else None
    ready = bool(case and site)
    scanning = bool(data.get("scanning") and run and run.get("active"))
    return {
        "path": str(SURVEY_PATH),
        "cases": [_public_case(c) for c in data.get("cases") or []],
        "active_case_id": data.get("active_case_id"),
        "active_site_id": data.get("active_site_id"),
        "active_case": _public_case(case) if case else None,
        "active_site": _public_site(site) if site else None,
        "scanning": scanning,
        "active_run": (
            {
                "id": run.get("id"),
                "session": run.get("session"),
                "started_at": run.get("started_at"),
                "site_id": site.get("id") if site else None,
                "case_id": case.get("id") if case else None,
            }
            if scanning and run
            else None
        ),
        "ready": ready,
        "can_scan": ready and not scanning,
        "gate": (
            None
            if scanning
            else (
                "select_case_site"
                if not ready
                else "ready_to_scan"
            )
        ),
        "gate_message": (
            "Scanning this site — Stop scanning ends the run."
            if scanning
            else (
                "Create or select a Case and Site before scanning."
                if not ready
                else "Case and Site ready — Start scanning to capture devices and probe SSIDs."
            )
        ),
    }


def create_case(name: str) -> dict:
    name = (name or "").strip()
    if not name:
        raise ValueError("case name is required")
    if len(name) > 120:
        raise ValueError("case name too long")
    data = load_survey()
    now = _now()
    case = {
        "id": _new_id("case"),
        "name": name,
        "created_at": now,
        "updated_at": now,
        "sites": [],
    }
    data["cases"].insert(0, case)
    data["active_case_id"] = case["id"]
    data["active_site_id"] = None
    # Creating a case while scanning would be confusing; stop selection only.
    save_survey(data)
    return survey_public()


def select_case(case_id: str) -> dict:
    data = load_survey()
    case = _find_case(data, case_id)
    if not case:
        raise ValueError("case not found")
    if data.get("scanning"):
        raise ValueError("stop scanning before switching case")
    data["active_case_id"] = case["id"]
    # Keep site if it belongs to this case; else clear.
    if not _find_site(case, data.get("active_site_id")):
        data["active_site_id"] = None
    save_survey(data)
    return survey_public()


def create_site(
    case_id: str,
    name: str,
    *,
    address: str | None = None,
    lat: float | None = None,
    lon: float | None = None,
    gps_source: str | None = None,
) -> dict:
    name = (name or "").strip()
    if not name:
        raise ValueError("site name is required")
    if len(name) > 120:
        raise ValueError("site name too long")
    address = (address or "").strip()
    if len(address) > 240:
        raise ValueError("address too long")
    data = load_survey()
    case = _find_case(data, case_id)
    if not case:
        raise ValueError("case not found")
    if data.get("scanning"):
        raise ValueError("stop scanning before adding a site")
    now = _now()
    source = gps_source or ("hardware" if lat is not None and lon is not None else ("address" if address else "none"))
    site = {
        "id": _new_id("site"),
        "name": name,
        "address": address,
        "lat": lat,
        "lon": lon,
        "gps_source": source,
        "created_at": now,
        "updated_at": now,
        "runs": [],
    }
    case.setdefault("sites", []).insert(0, site)
    case["updated_at"] = now
    data["active_case_id"] = case["id"]
    data["active_site_id"] = site["id"]
    save_survey(data)
    return survey_public()


def select_site(case_id: str, site_id: str) -> dict:
    data = load_survey()
    case = _find_case(data, case_id)
    site = _find_site(case, site_id)
    if not case or not site:
        raise ValueError("site not found")
    if data.get("scanning"):
        raise ValueError("stop scanning before switching site")
    data["active_case_id"] = case["id"]
    data["active_site_id"] = site["id"]
    save_survey(data)
    return survey_public()


def update_site_location(
    case_id: str,
    site_id: str,
    *,
    address: str | None = None,
    lat: float | None = None,
    lon: float | None = None,
    gps_source: str | None = None,
) -> dict:
    data = load_survey()
    case = _find_case(data, case_id)
    site = _find_site(case, site_id)
    if not case or not site:
        raise ValueError("site not found")
    if address is not None:
        address = str(address).strip()
        if len(address) > 240:
            raise ValueError("address too long")
        site["address"] = address
    if lat is not None and lon is not None:
        site["lat"] = float(lat)
        site["lon"] = float(lon)
        site["gps_source"] = gps_source or "hardware"
    elif gps_source:
        site["gps_source"] = gps_source
    site["updated_at"] = _now()
    case["updated_at"] = site["updated_at"]
    save_survey(data)
    return survey_public()


def _session_name(case: dict, site: dict) -> str:
    stamp = datetime.now(DISPLAY_TZ).strftime("%Y%m%d-%H%M%S")
    return (
        f"survey-{_slug(case.get('name') or case['id'])}-"
        f"{_slug(site.get('name') or site['id'])}-{stamp}"
    )[:80]


def begin_scan(
    *,
    case_id: str | None = None,
    site_id: str | None = None,
    address: str | None = None,
    lat: float | None = None,
    lon: float | None = None,
) -> dict:
    """Start a site run. Caller must start collection with returned session."""
    data = load_survey()
    if data.get("scanning"):
        raise ValueError("already scanning — stop the current site run first")
    case = _find_case(data, case_id or data.get("active_case_id"))
    site = _find_site(case, site_id or data.get("active_site_id"))
    if not case or not site:
        raise ValueError("select a case and site before scanning")

    # Refresh location: prefer new GPS, else keep / set address.
    if lat is not None and lon is not None:
        site["lat"] = float(lat)
        site["lon"] = float(lon)
        site["gps_source"] = "hardware"
    if address is not None:
        address = str(address).strip()
        if len(address) > 240:
            raise ValueError("address too long")
        if address:
            site["address"] = address
            if site.get("lat") is None:
                site["gps_source"] = "address"

    now = _now()
    run = {
        "id": _new_id("run"),
        "session": _session_name(case, site),
        "started_at": now,
        "ended_at": None,
        "active": True,
        "lat": site.get("lat"),
        "lon": site.get("lon"),
        "address": site.get("address") or "",
    }
    site.setdefault("runs", []).insert(0, run)
    site["updated_at"] = now
    case["updated_at"] = now
    data["active_case_id"] = case["id"]
    data["active_site_id"] = site["id"]
    data["active_run_id"] = run["id"]
    data["scanning"] = True
    save_survey(data)
    state = survey_public()
    state["started"] = {
        "run_id": run["id"],
        "session": run["session"],
        "case_id": case["id"],
        "site_id": site["id"],
        "started_at": now,
    }
    return state


def end_scan() -> dict:
    """End the active site run. Caller must stop collection."""
    data = load_survey()
    if not data.get("scanning"):
        state = survey_public()
        state["stopped"] = False
        state["note"] = "not scanning"
        return state
    case = _find_case(data, data.get("active_case_id"))
    site = _find_site(case, data.get("active_site_id"))
    run = _find_run(site, data.get("active_run_id"))
    now = _now()
    ended = None
    if run:
        run["active"] = False
        run["ended_at"] = now
        ended = {
            "run_id": run["id"],
            "session": run.get("session"),
            "started_at": run.get("started_at"),
            "ended_at": now,
            "case_id": case.get("id") if case else None,
            "site_id": site.get("id") if site else None,
        }
    # Also clear any stray active flags.
    if site:
        for other in site.get("runs") or []:
            if other is not run and other.get("active"):
                other["active"] = False
                other.setdefault("ended_at", now)
        site["updated_at"] = now
    if case:
        case["updated_at"] = now
    data["scanning"] = False
    data["active_run_id"] = None
    save_survey(data)
    state = survey_public()
    state["stopped"] = True
    state["ended"] = ended
    return state


def force_idle() -> dict:
    """Ensure survey is not scanning (e.g. leaving SITE_SURVEY mode)."""
    data = load_survey()
    if data.get("scanning"):
        return end_scan()
    return survey_public()


def active_session() -> str | None:
    state = survey_public()
    run = state.get("active_run")
    return run.get("session") if run else None


def _connect_ro(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True, timeout=2)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    return conn


def identifiers_for_sessions(db_path: Path, sessions: list[str]) -> dict:
    """MACs + probe SSIDs observed in the given ingest sessions."""
    sessions = [s for s in sessions if s]
    empty = {
        "sessions": sessions,
        "macs": [],
        "ssids": [],
        "mac_count": 0,
        "ssid_count": 0,
        "observations": 0,
    }
    if not sessions:
        return empty
    try:
        conn = _connect_ro(db_path)
    except sqlite3.Error:
        return empty

    macs: dict[str, dict] = {}
    ssids: dict[str, dict] = {}
    observations = 0
    try:
        placeholders = ",".join("?" * len(sessions))
        rows = conn.execute(
            f"""
            SELECT address,
                   observed_at,
                   json_extract(body, '$.session') AS session,
                   json_extract(body, '$.kind') AS kind,
                   json_extract(body, '$.ssid') AS ssid,
                   protocol
            FROM observations
            WHERE json_extract(body, '$.session') IN ({placeholders})
            """,
            sessions,
        ).fetchall()
        for row in rows:
            observations += 1
            addr = (row["address"] or "").upper()
            session = row["session"] or ""
            ts = float(row["observed_at"] or 0)
            if addr:
                entry = macs.get(addr)
                if not entry:
                    entry = {
                        "kind": "mac",
                        "key": addr,
                        "address": addr,
                        "protocol": row["protocol"] or "wifi",
                        "first_seen": ts,
                        "last_seen": ts,
                        "observations": 0,
                        "ssids": set(),
                        "sessions": set(),
                    }
                    macs[addr] = entry
                entry["first_seen"] = min(entry["first_seen"], ts)
                entry["last_seen"] = max(entry["last_seen"], ts)
                entry["observations"] += 1
                entry["sessions"].add(session)

            kind = (row["kind"] or "").lower()
            ssid = (row["ssid"] or "").strip()
            if kind == "probe" and ssid:
                entry = ssids.get(ssid)
                if not entry:
                    entry = {
                        "kind": "ssid",
                        "key": ssid,
                        "ssid": ssid,
                        "first_seen": ts,
                        "last_seen": ts,
                        "observations": 0,
                        "addresses": set(),
                        "sessions": set(),
                    }
                    ssids[ssid] = entry
                entry["first_seen"] = min(entry["first_seen"], ts)
                entry["last_seen"] = max(entry["last_seen"], ts)
                entry["observations"] += 1
                entry["sessions"].add(session)
                if addr:
                    entry["addresses"].add(addr)
                    if addr in macs:
                        macs[addr]["ssids"].add(ssid)
    except sqlite3.Error:
        return empty
    finally:
        conn.close()

    mac_list = []
    for entry in macs.values():
        mac_list.append(
            {
                **{k: v for k, v in entry.items() if k not in {"ssids", "sessions"}},
                "ssids": sorted(entry["ssids"])[:40],
                "ssid_count": len(entry["ssids"]),
                "sessions": sorted(entry["sessions"]),
            }
        )
    mac_list.sort(key=lambda r: (-r["observations"], -r["last_seen"], r["key"]))

    ssid_list = []
    for entry in ssids.values():
        ssid_list.append(
            {
                **{k: v for k, v in entry.items() if k not in {"addresses", "sessions"}},
                "addresses": sorted(entry["addresses"])[:40],
                "address_count": len(entry["addresses"]),
                "sessions": sorted(entry["sessions"]),
            }
        )
    ssid_list.sort(key=lambda r: (-r["observations"], -r["last_seen"], r["key"]))

    return {
        "sessions": sessions,
        "macs": mac_list,
        "ssids": ssid_list,
        "mac_count": len(mac_list),
        "ssid_count": len(ssid_list),
        "observations": observations,
    }


def compare_case(db_path: Path, case_id: str | None = None) -> dict:
    """Compare MACs and probe SSIDs across sites in a case."""
    data = load_survey()
    case = _find_case(data, case_id or data.get("active_case_id"))
    if not case:
        raise ValueError("case not found — create or select a case first")

    sites_out = []
    # key -> {sites: set, kind, ...}
    factor_index: dict[tuple[str, str], dict] = {}

    for site in case.get("sites") or []:
        sessions = [r.get("session") for r in (site.get("runs") or []) if r.get("session")]
        idents = identifiers_for_sessions(db_path, sessions)
        site_pub = _public_site(site)
        site_pub["identifiers"] = {
            "mac_count": idents["mac_count"],
            "ssid_count": idents["ssid_count"],
            "observations": idents["observations"],
            "sessions": idents["sessions"],
        }
        sites_out.append(site_pub)

        for mac in idents["macs"]:
            key = ("mac", mac["key"])
            slot = factor_index.setdefault(
                key,
                {
                    "kind": "mac",
                    "key": mac["key"],
                    "sites": {},
                    "site_ids": set(),
                    "observations": 0,
                },
            )
            slot["sites"][site["id"]] = {
                "site_id": site["id"],
                "site_name": site.get("name"),
                "observations": mac["observations"],
                "first_seen": mac["first_seen"],
                "last_seen": mac["last_seen"],
                "ssids": mac.get("ssids") or [],
            }
            slot["site_ids"].add(site["id"])
            slot["observations"] += mac["observations"]

        for ssid in idents["ssids"]:
            key = ("ssid", ssid["key"])
            slot = factor_index.setdefault(
                key,
                {
                    "kind": "ssid",
                    "key": ssid["key"],
                    "sites": {},
                    "site_ids": set(),
                    "observations": 0,
                },
            )
            slot["sites"][site["id"]] = {
                "site_id": site["id"],
                "site_name": site.get("name"),
                "observations": ssid["observations"],
                "first_seen": ssid["first_seen"],
                "last_seen": ssid["last_seen"],
                "addresses": ssid.get("addresses") or [],
            }
            slot["site_ids"].add(site["id"])
            slot["observations"] += ssid["observations"]

    site_count = len(sites_out)
    shared = []
    unique = []
    for slot in factor_index.values():
        n_sites = len(slot["site_ids"])
        row = {
            "kind": slot["kind"],
            "key": slot["key"],
            "site_count": n_sites,
            "observations": slot["observations"],
            "sites": sorted(slot["sites"].values(), key=lambda s: s["site_name"] or s["site_id"]),
            "shared": n_sites >= 2,
        }
        if n_sites >= 2:
            shared.append(row)
        else:
            unique.append(row)

    shared.sort(key=lambda r: (-r["site_count"], -r["observations"], r["kind"], r["key"]))
    unique.sort(key=lambda r: (-r["observations"], r["kind"], r["key"]))

    return {
        "case": _public_case(case),
        "site_count": site_count,
        "shared_count": len(shared),
        "unique_count": len(unique),
        "shared": shared[:500],
        "unique": unique[:500],
        "sites": sites_out,
        "note": (
            "Shared = same MAC or probe/requested SSID seen at ≥2 sites in this case. "
            "AP beacon SSIDs are excluded."
        ),
    }
