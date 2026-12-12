"""Offline MAC OUI → vendor lookup using Kismet's local manuf database."""
from __future__ import annotations

import gzip
import re
from pathlib import Path

MANUF_CANDIDATES = (
    Path("/usr/share/kismet/kismet_manuf.txt.gz"),
    Path("/usr/share/kismet/kismet_manuf.txt"),
    Path("/usr/share/wireshark/manuf"),
)

_MAC_RE = re.compile(r"^[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5}$")
_PREFIX_RE = re.compile(r"^[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){2,}$")

_table: dict[str, str] | None = None
_source: str | None = None


def _normalize_prefix(raw: str) -> str | None:
    cleaned = raw.strip().upper().replace("-", ":")
    if not _PREFIX_RE.match(cleaned):
        return None
    return cleaned


def load_manuf(force: bool = False) -> dict[str, str]:
    global _table, _source
    if _table is not None and not force:
        return _table

    table: dict[str, str] = {}
    source = None
    for path in MANUF_CANDIDATES:
        if not path.exists():
            continue
        try:
            if path.suffix == ".gz":
                raw = gzip.open(path, "rt", encoding="utf-8", errors="replace")
            else:
                raw = path.open("rt", encoding="utf-8", errors="replace")
            with raw as handle:
                for line in handle:
                    line = line.strip()
                    if not line or line.startswith("#"):
                        continue
                    # Kismet: "AA:BB:CC\tVendor"
                    # Wireshark manuf sometimes uses spaces / extra columns
                    if "\t" in line:
                        prefix, vendor = line.split("\t", 1)
                    else:
                        parts = line.split(None, 1)
                        if len(parts) < 2:
                            continue
                        prefix, vendor = parts
                    key = _normalize_prefix(prefix)
                    if not key:
                        continue
                    vendor = vendor.strip().split("\t")[0].strip()
                    if vendor:
                        table[key] = vendor
            source = str(path)
            break
        except OSError:
            continue

    _table = table
    _source = source
    return table


def manuf_source() -> str | None:
    load_manuf()
    return _source


def is_locally_administered(mac: str) -> bool:
    try:
        return bool(int(mac.split(":")[0], 16) & 0x02)
    except (ValueError, IndexError, AttributeError):
        return False


def lookup_vendor(mac: str | None) -> str | None:
    """Return vendor string or None. Soft-fails on bad/unknown MACs."""
    if not mac or not isinstance(mac, str) or not _MAC_RE.match(mac):
        return None
    mac = mac.upper()
    table = load_manuf()
    if not table:
        return None
    # Prefer longest matching prefix (3–5 octets) if present
    parts = mac.split(":")
    for length in (5, 4, 3):
        if len(parts) < length:
            continue
        prefix = ":".join(parts[:length])
        vendor = table.get(prefix)
        if vendor:
            return vendor
    if is_locally_administered(mac):
        return "Randomized / locally administered"
    return None


def enrich_mac_fields(mac: str | None) -> dict:
    vendor = lookup_vendor(mac)
    return {
        "vendor": vendor,
        "vendor_known": vendor is not None and not str(vendor).startswith("Randomized"),
        "locally_administered": bool(mac and _MAC_RE.match(mac) and is_locally_administered(mac)),
    }
