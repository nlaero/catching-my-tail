"""Radios / USB hardware detection for CYT Settings (portable, read-only)."""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None


def _driver_for(iface: str) -> str | None:
    link = Path(f"/sys/class/net/{iface}/device/driver")
    if link.exists():
        try:
            return Path(os.readlink(link)).name
        except OSError:
            pass
    # monitor ifaces may share the phy
    return None


def _iface_operstate(iface: str) -> str:
    return _read_text(Path(f"/sys/class/net/{iface}/operstate")) or "unknown"


def _iface_address(iface: str) -> str | None:
    return _read_text(Path(f"/sys/class/net/{iface}/address"))


def _iw_info(iface: str) -> dict:
    out: dict = {"interface": iface}
    try:
        proc = subprocess.run(
            ["iw", "dev", iface, "info"],
            capture_output=True,
            text=True,
            timeout=3,
        )
        text = proc.stdout or ""
    except (OSError, subprocess.TimeoutExpired):
        return out
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("type "):
            out["type"] = line.split(None, 1)[1]
        elif line.startswith("channel "):
            out["channel"] = line[len("channel ") :]
        elif line.startswith("addr "):
            out["addr"] = line.split(None, 1)[1]
    return out


def list_wifi_adapters() -> list[dict]:
    net = Path("/sys/class/net")
    if not net.is_dir():
        return []
    adapters = []
    for iface_path in sorted(net.iterdir()):
        name = iface_path.name
        if not (name.startswith("wlan") or name.endswith("mon")):
            continue
        driver = _driver_for(name) or _driver_for(name.replace("mon", "")) or "unknown"
        role = "monitor" if name.endswith("mon") or "mon" in name else "managed"
        # Prefer phy driver from sibling managed iface for *mon
        if name.endswith("mon"):
            base = name[:-3] if name.endswith("mon") else name
            driver = _driver_for(base) or driver
        info = {
            "iface": name,
            "driver": driver,
            "operstate": _iface_operstate(name),
            "mac": _iface_address(name),
            "role": role,
            "iw": _iw_info(name),
            "capture_candidate": bool(
                re.search(r"ath9k|rt28|rtl8|mt76|mt7921|iwlwifi", driver, re.I)
            )
            or name in {"wlan1", "wlan1mon"},
        }
        adapters.append(info)
    return adapters


def capture_adapter_status() -> dict:
    adapters = list_wifi_adapters()
    preferred = None
    for name in ("wlan1mon", "wlan1"):
        for a in adapters:
            if a["iface"] == name:
                preferred = a
                break
        if preferred:
            break
    if preferred is None:
        for a in adapters:
            if a.get("capture_candidate") and a["iface"].startswith("wlan") and not a["iface"].endswith("mon"):
                preferred = a
                break
    ok = bool(
        preferred
        and (
            preferred["iface"] in {"wlan1", "wlan1mon"}
            or "mt7921" in (preferred.get("driver") or "")
            or "ath9k" in (preferred.get("driver") or "")
        )
    )
    hints = []
    driver = (preferred or {}).get("driver") or ""
    if not adapters:
        hints.append("No wlan* interfaces found. Plug in a USB Wi‑Fi adapter that supports monitor mode.")
    elif not preferred:
        hints.append("No dedicated capture adapter detected. CYT expects USB wlan1 (MT7921 / mt7921u) for Kismet.")
    else:
        if "mt7921" in driver:
            hints.append(f"{preferred['iface']} looks like a MediaTek MT7921 USB capture radio ({driver}).")
        elif "ath9k" in driver:
            hints.append(f"{preferred['iface']} looks like an Atheros USB capture stick ({driver}).")
        if preferred["iface"] == "wlan1" and not any(a["iface"] == "wlan1mon" for a in adapters):
            hints.append("wlan1 is present but not in monitor mode yet — Kismet usually creates wlan1mon when started.")
        if any(a["iface"] == "wlan1mon" for a in adapters):
            hints.append("Monitor interface wlan1mon is up — capture path looks ready.")
    return {
        "ok": ok,
        "preferred": preferred,
        "adapters": adapters,
        "expected": {"iface": "wlan1", "driver_hint": "mt7921u", "monitor": "wlan1mon"},
        "hints": hints,
        "kismet_site": "/etc/kismet/kismet_site.conf",
    }


def serial_gps_devices() -> list[str]:
    found: list[str] = []
    by_id = Path("/dev/serial/by-id")
    if by_id.is_dir():
        found.extend(str(p) for p in sorted(by_id.iterdir()))
    for pattern in ("ttyUSB*", "ttyACM*"):
        found.extend(str(p) for p in sorted(Path("/dev").glob(pattern)))
    # Prefer by-id; drop tty nodes already represented by a by-id symlink.
    seen_real: set[str] = set()
    seen: set[str] = set()
    out: list[str] = []
    for item in found:
        if item in seen:
            continue
        try:
            real = str(Path(item).resolve())
        except OSError:
            real = item
        if real in seen_real:
            continue
        seen.add(item)
        seen_real.add(real)
        out.append(item)
    return out


def hardware_status() -> dict:
    return {
        "wifi": capture_adapter_status(),
        "gps_serial_devices": serial_gps_devices(),
        "timezone": "America/New_York",
        "host": os.uname().nodename if hasattr(os, "uname") else None,
    }
