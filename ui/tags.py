"""User tags for MAC / probe SSID (any mode).

Tagged identifiers produce immediate Live alerts when seen in Live Activity.
Tag set is shared across HOME / TRAVEL / MOBILE / SURVEY.
"""
from __future__ import annotations

import json
import re
import time
import uuid
from pathlib import Path

MAX_TAG_KEY_LEN = 64
MAX_TAG_LABEL_LEN = 80
MAX_TAG_NOTE_LEN = 200
_MAC_RE = re.compile(r"^[0-9A-Fa-f]{2}(:[0-9A-Fa-f]{2}){5}$")


def default_tags_path(cyt_home: Path) -> Path:
    return Path(cyt_home) / "tags.json"


def _empty() -> dict:
    return {"version": 1, "updated_at": None, "tags": []}


def load_tags(path: Path) -> dict:
    if not path.exists():
        return _empty()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return _empty()
    if not isinstance(data, dict):
        return _empty()
    data.setdefault("tags", [])
    if not isinstance(data["tags"], list):
        data["tags"] = []
    return data


def save_tags(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = dict(payload)
    payload["updated_at"] = time.time()
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def normalize_tag_kind(kind: str | None) -> str:
    value = (kind or "mac").strip().lower()
    if value in {"mac", "address", "device"}:
        return "mac"
    if value in {"ssid", "probe", "probe_ssid"}:
        return "ssid"
    raise ValueError("kind must be mac or ssid")


def normalize_tag_key(kind: str, key: str) -> str:
    kind = normalize_tag_kind(kind)
    raw = (key or "").strip()
    if not raw:
        raise ValueError("key is required")
    if len(raw) > MAX_TAG_KEY_LEN:
        raise ValueError(f"key must be ≤ {MAX_TAG_KEY_LEN} characters")
    if kind == "mac":
        mac = raw.upper()
        if not _MAC_RE.match(mac):
            raise ValueError("mac key must be six colon-separated hexadecimal bytes")
        return mac
    # SSIDs: reject control characters; allow unicode (emoji) within length cap.
    if any(ord(ch) < 32 for ch in raw):
        raise ValueError("ssid key must not contain control characters")
    return raw


def list_tags(path: Path) -> list[dict]:
    return list(load_tags(path).get("tags") or [])


def add_tag(
    path: Path,
    *,
    kind: str,
    key: str,
    label: str | None = None,
    note: str | None = None,
) -> dict:
    kind = normalize_tag_kind(kind)
    key = normalize_tag_key(kind, key)
    label_s = (label or "").strip()
    note_s = (note or "").strip()
    if len(label_s) > MAX_TAG_LABEL_LEN:
        raise ValueError(f"label must be ≤ {MAX_TAG_LABEL_LEN} characters")
    if len(note_s) > MAX_TAG_NOTE_LEN:
        raise ValueError(f"note must be ≤ {MAX_TAG_NOTE_LEN} characters")
    data = load_tags(path)
    tags = data.get("tags") or []
    for existing in tags:
        if (existing.get("kind") or "").lower() == kind and (
            (existing.get("key") or "").upper() if kind == "mac" else existing.get("key")
        ) == key:
            if label is not None:
                existing["label"] = label_s or key
            if note is not None:
                existing["note"] = note_s
            existing["updated_at"] = time.time()
            save_tags(path, data)
            return existing
    entry = {
        "id": uuid.uuid4().hex[:12],
        "kind": kind,
        "key": key,
        "label": label_s or key,
        "note": note_s,
        "created_at": time.time(),
        "updated_at": time.time(),
    }
    tags.append(entry)
    data["tags"] = tags
    save_tags(path, data)
    return entry


def remove_tag(path: Path, *, tag_id: str | None = None, kind: str | None = None, key: str | None = None) -> bool:
    data = load_tags(path)
    tags = data.get("tags") or []
    before = len(tags)
    if tag_id:
        tags = [t for t in tags if t.get("id") != tag_id]
    elif kind and key:
        kind_n = normalize_tag_kind(kind)
        key_n = normalize_tag_key(kind_n, key)
        tags = [
            t
            for t in tags
            if not (
                (t.get("kind") or "").lower() == kind_n
                and (
                    (t.get("key") or "").upper() if kind_n == "mac" else t.get("key")
                )
                == key_n
            )
        ]
    else:
        raise ValueError("tag_id or kind+key required")
    data["tags"] = tags
    save_tags(path, data)
    return len(tags) < before


def tag_index(path: Path) -> dict[str, dict]:
    """Map 'mac:AA:..' / 'ssid:Name' → tag entry."""
    out: dict[str, dict] = {}
    for tag in list_tags(path):
        kind = normalize_tag_kind(tag.get("kind"))
        key = normalize_tag_key(kind, tag.get("key") or "")
        out[f"{kind}:{key}"] = tag
    return out


def alert_rows_for_tagged_sightings(
    rows: list[dict],
    tags_path: Path,
) -> list[dict]:
    """Build immediate Live alert rows for any tagged MAC/SSID present in rows (e.g. Recent)."""
    index = tag_index(tags_path)
    if not index or not rows:
        return []
    seen: set[str] = set()
    alerts: list[dict] = []
    for row in rows:
        is_ssid = row.get("match_kind") == "directed_ssid" or row.get("protocol") == "wifi_ssid" or row.get("kind") == "ssid"
        if is_ssid:
            key = (row.get("ssid") or row.get("address") or "").strip()
            if not key:
                continue
            ref = f"ssid:{key}"
            tag = index.get(ref)
            if not tag or ref in seen:
                continue
            seen.add(ref)
            alerts.append(
                {
                    **{k: row.get(k) for k in row.keys()},
                    "kind": "ssid",
                    "match_kind": "directed_ssid",
                    "protocol": "wifi_ssid",
                    "ssid": key,
                    "address": key,
                    "label": tag.get("label") or key,
                    "state": "tagged",
                    "alert_source": "tag",
                    "tag": tag,
                    "geo_label": None,
                }
            )
        else:
            addr = (row.get("address") or "").upper()
            if not addr:
                continue
            ref = f"mac:{addr}"
            tag = index.get(ref)
            if not tag or ref in seen:
                continue
            seen.add(ref)
            alerts.append(
                {
                    **{k: row.get(k) for k in row.keys()},
                    "kind": "address",
                    "match_kind": "address",
                    "protocol": row.get("protocol") or "wifi",
                    "address": addr,
                    "label": tag.get("label") or addr,
                    "state": "tagged",
                    "alert_source": "tag",
                    "tag": tag,
                    "geo_label": None,
                }
            )
        # Also tag probe SSIDs attached to a MAC row.
        if not is_ssid:
            for name in row.get("directed_ssids") or row.get("all_probe_names") or []:
                if not isinstance(name, str) or not name.strip():
                    continue
                ref = f"ssid:{name.strip()}"
                tag = index.get(ref)
                if not tag or ref in seen:
                    continue
                seen.add(ref)
                alerts.append(
                    {
                        "kind": "ssid",
                        "match_kind": "directed_ssid",
                        "protocol": "wifi_ssid",
                        "ssid": name.strip(),
                        "address": name.strip(),
                        "label": tag.get("label") or name.strip(),
                        "state": "tagged",
                        "alert_source": "tag",
                        "tag": tag,
                        "observations": row.get("observations") or 1,
                        "time_buckets": row.get("time_buckets") or 1,
                        "span_seconds": row.get("span_seconds") or 0,
                        "first_seen": row.get("first_seen") or row.get("last_seen"),
                        "last_seen": row.get("last_seen"),
                        "contributor_addresses": [addr] if addr else [],
                        "directed_ssids": [name.strip()],
                        "all_probe_names": [name.strip()],
                        "all_probes": [],
                    }
                )
    alerts.sort(key=lambda r: (-(r.get("last_seen") or 0), r.get("label") or ""))
    return alerts
