"""Client Wi‑Fi (joinable iface) + LAN hostname helpers for Settings / auto-mode.

Never operates on the capture/monitor radio. Privileged actions go through
``bin/cyt-netctl`` under sudo -n.

Scans use the client radio only and keep the current association.
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
NETCTL = Path(os.environ.get("CYT_NETCTL", str(ROOT / "bin" / "cyt-netctl")))
DEFAULT_HOSTNAME = "CYT"
MODES = ("HOME", "MOBILE", "TRAVEL", "SITE_SURVEY")

_lock = threading.RLock()
_last_auto: dict | None = None
_last_join: dict | None = None
_autoconnect_primed = False
# After a manual mode click, suppress SSID auto-switch so the choice sticks.
_MANUAL_MODE_LOCK_SECONDS = 1800.0
_manual_mode_until = 0.0
_manual_mode_id: str | None = None
# Optional: persist lock across cyt-ui restarts (settings.json via callback).
_persist_lock_cb = None


def set_manual_mode_lock_persister(cb) -> None:
    """Register ``cb(payload: dict | None)`` to write/clear ``manual_mode_lock`` in settings."""
    global _persist_lock_cb
    _persist_lock_cb = cb


def restore_manual_mode_lock(payload: dict | None) -> None:
    """Load a previously persisted lock (e.g. from settings.json on startup)."""
    global _manual_mode_until, _manual_mode_id
    if not isinstance(payload, dict):
        return
    mid = (payload.get("mode") or "").strip().upper() or None
    try:
        until = float(payload.get("until") or 0)
    except (TypeError, ValueError):
        return
    if not mid or until <= time.time():
        return
    with _lock:
        _manual_mode_id = mid
        _manual_mode_until = until


def note_manual_mode_choice(mode_id: str | None, *, ttl: float = _MANUAL_MODE_LOCK_SECONDS) -> None:
    """Remember a user-initiated mode pick; auto-switch backs off until ttl expires."""
    global _manual_mode_until, _manual_mode_id
    mid = (mode_id or "").strip().upper() or None
    with _lock:
        _manual_mode_id = mid
        _manual_mode_until = time.time() + float(ttl) if mid else 0.0
        snapshot = (
            {"mode": _manual_mode_id, "until": _manual_mode_until}
            if mid and _manual_mode_until > time.time()
            else None
        )
    cb = _persist_lock_cb
    if cb:
        try:
            cb(snapshot)
        except Exception:  # noqa: BLE001 — persistence must not break mode switch
            pass


def manual_mode_lock_status() -> dict:
    with _lock:
        remaining = max(0.0, _manual_mode_until - time.time())
        return {
            "active": remaining > 0 and bool(_manual_mode_id),
            "mode": _manual_mode_id,
            "remaining_seconds": remaining,
        }


def _netctl(args: list[str], *, timeout: int = 90) -> dict:
    cmd = ["sudo", "-n", str(NETCTL), *args]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"ok": False, "error": str(exc)}
    raw = (proc.stdout or "").strip() or (proc.stderr or "").strip()
    try:
        data = json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        data = {"ok": False, "error": raw or f"exit {proc.returncode}"}
    if proc.returncode != 0:
        if isinstance(data, dict):
            data.setdefault("ok", False)
            data.setdefault("error", raw or f"exit {proc.returncode}")
            return data
        return {"ok": False, "error": raw or f"exit {proc.returncode}"}
    if isinstance(data, dict):
        data.setdefault("ok", True)
        return data
    return {"ok": True, "data": data}


def client_iface(preferred: str | None = None) -> str | None:
    args = ["client-iface"]
    if preferred:
        args.append(preferred)
    result = _netctl(args, timeout=10)
    if result.get("ok") is False and "iface" not in result:
        return preferred
    return result.get("iface") or preferred


def wifi_status(settings: dict | None = None) -> dict:
    preferred = None
    if settings:
        preferred = (settings.get("client_wifi") or {}).get("iface")
    args = ["wifi-status"]
    if preferred:
        args.append(preferred)
    return _netctl(args, timeout=15)


def wifi_scan(settings: dict | None = None, *, rescan: bool = True) -> dict:
    preferred = None
    if settings:
        preferred = (settings.get("client_wifi") or {}).get("iface")
    args = ["wifi-scan"]
    if preferred:
        args.append(preferred)
    if not rescan:
        args.append("norescan")
    return _netctl(args, timeout=60)


def wifi_saved() -> dict:
    return _netctl(["wifi-saved"], timeout=20)


def wifi_enable_autoconnect(settings: dict | None = None) -> dict:
    preferred = None
    if settings:
        preferred = (settings.get("client_wifi") or {}).get("iface")
    args = ["wifi-enable-autoconnect"]
    if preferred:
        args.append(preferred)
    return _netctl(args, timeout=45)


def wifi_connect(ssid: str, password: str | None = None, *, settings: dict | None = None) -> dict:
    preferred = None
    if settings:
        preferred = (settings.get("client_wifi") or {}).get("iface")
    iface = client_iface(preferred) or "wlan0"
    args = ["wifi-connect", iface, ssid]
    if password:
        args.append(password)
    return _netctl(args, timeout=90)


def wifi_disconnect(*, settings: dict | None = None) -> dict:
    preferred = None
    if settings:
        preferred = (settings.get("client_wifi") or {}).get("iface")
    args = ["wifi-disconnect"]
    if preferred:
        args.append(preferred)
    return _netctl(args, timeout=30)


def wifi_forget(ssid_or_uuid: str) -> dict:
    return _netctl(["wifi-forget", ssid_or_uuid], timeout=30)


def hostname_status() -> dict:
    return _netctl(["hostname-get"], timeout=10)


def hostname_apply(name: str) -> dict:
    return _netctl(["hostname-set", name], timeout=20)


def normalize_wifi_settings(raw: dict | None) -> dict:
    raw = raw or {}
    networks = []
    for item in raw.get("networks") or []:
        if not isinstance(item, dict):
            continue
        ssid = str(item.get("ssid") or "").strip()
        mode = str(item.get("mode") or "").strip().upper()
        if not ssid or mode not in MODES:
            continue
        networks.append(
            {
                "ssid": ssid,
                "mode": mode,
                "label": str(item.get("label") or "").strip(),
            }
        )
    iface = str(raw.get("iface") or "").strip() or None
    if iface and (iface.endswith("mon") or iface == "wlan1"):
        iface = None
    return {
        "iface": iface,
        "auto_switch_mode": bool(raw.get("auto_switch_mode", True)),
        "auto_connect": bool(raw.get("auto_connect", True)),
        "networks": networks,
    }


def normalize_hostname_settings(raw: dict | None) -> dict:
    raw = raw or {}
    name = str(raw.get("hostname") or DEFAULT_HOSTNAME).strip() or DEFAULT_HOSTNAME
    return {
        "enabled": bool(raw.get("enabled", True)),
        "hostname": name,
    }


def mode_for_ssid(settings: dict, ssid: str | None) -> str | None:
    if not ssid:
        return None
    wifi = normalize_wifi_settings(settings.get("client_wifi"))
    for item in wifi["networks"]:
        if item["ssid"] == ssid:
            return item["mode"]
    return None


def preferred_ssids(settings: dict) -> list[str]:
    """Mapped Settings networks first, then other NM-saved client profiles."""
    wifi = normalize_wifi_settings(settings.get("client_wifi"))
    ordered: list[str] = []
    seen: set[str] = set()
    for item in wifi["networks"]:
        ssid = item["ssid"]
        if ssid not in seen:
            seen.add(ssid)
            ordered.append(ssid)
    saved = wifi_saved()
    for conn in saved.get("connections") or []:
        ssid = (conn.get("ssid") or "").strip()
        if ssid and ssid not in seen:
            seen.add(ssid)
            ordered.append(ssid)
    return ordered


def maybe_auto_join(settings_loader) -> dict | None:
    """If a saved/mapped network is visible and we are not on one, connect.

    Soft-scans the client iface (keeps current association while scanning).
    Does not roam away from an already-known saved network.
    """
    global _last_join, _autoconnect_primed
    with _lock:
        cfg = settings_loader()
        wifi_cfg = normalize_wifi_settings(cfg.get("client_wifi"))
        if not wifi_cfg["auto_connect"]:
            _last_join = {"action": "disabled"}
            return _last_join

        if not _autoconnect_primed:
            primed = wifi_enable_autoconnect(cfg)
            _autoconnect_primed = True
            print(f"client_wifi autoconnect primed: {primed}", flush=True)

        preferred = preferred_ssids(cfg)
        if not preferred:
            _last_join = {"action": "no_saved_networks"}
            return _last_join

        status = wifi_status(cfg)
        current = status.get("ssid")
        connected = bool(status.get("connected"))
        if connected and current in preferred:
            _last_join = {
                "action": "already_on_known",
                "ssid": current,
                "iface": status.get("iface"),
                "preferred": preferred,
            }
            return _last_join

        scan = wifi_scan(cfg, rescan=True)
        if scan.get("ok") is False and scan.get("error"):
            _last_join = {"action": "scan_error", "error": scan.get("error")}
            return _last_join

        visible = {
            n["ssid"]: n
            for n in (scan.get("networks") or [])
            if n.get("ssid")
        }
        candidates: list[tuple[int, str]] = []
        for ssid in preferred:
            hit = visible.get(ssid)
            if hit:
                candidates.append((int(hit.get("signal") or 0), ssid))
        if not candidates:
            _last_join = {
                "action": "none_visible",
                "connected": connected,
                "current_ssid": current,
                "preferred": preferred,
                "scanned": len(visible),
            }
            return _last_join

        # Prefer Settings-mapped order, break ties by signal among equal priority.
        priority = {ssid: idx for idx, ssid in enumerate(preferred)}
        candidates.sort(key=lambda item: (priority.get(item[1], 999), -item[0]))
        best_signal, best_ssid = candidates[0]

        if connected and current == best_ssid:
            _last_join = {"action": "already_on_known", "ssid": current}
            return _last_join

        # Roam onto a known network when currently off-network or on an unknown AP.
        result = wifi_connect(best_ssid, None, settings=cfg)
        _last_join = {
            "action": "joined" if result.get("ok") is not False else "join_failed",
            "ssid": best_ssid,
            "signal": best_signal,
            "from_ssid": current,
            "result": result,
            "preferred": preferred,
        }
        if _last_join["action"] == "joined":
            print(f"client_wifi auto-join: → {best_ssid!r} (signal={best_signal})", flush=True)
        else:
            print(f"client_wifi auto-join failed: {best_ssid!r} {result}", flush=True)
        return _last_join


def maybe_auto_switch_mode(settings_loader, apply_mode_cb, settings_saver=None) -> dict | None:
    """If connected SSID maps to a mode and differs from current, apply it."""
    global _last_auto
    with _lock:
        cfg = settings_loader()
        wifi_cfg = normalize_wifi_settings(cfg.get("client_wifi"))
        if not wifi_cfg["auto_switch_mode"]:
            return None
        status = wifi_status(cfg)
        if not status.get("ok", True) and status.get("error"):
            return {"skipped": "wifi_status_error", "error": status.get("error")}
        ssid = status.get("ssid")
        target = mode_for_ssid(cfg, ssid)
        current = cfg.get("mode")
        result = {
            "ssid": ssid,
            "mapped_mode": target,
            "current_mode": current,
            "iface": status.get("iface"),
            "ip4": status.get("ip4"),
        }
        lock = manual_mode_lock_status()
        if lock.get("active"):
            _last_auto = {
                **result,
                "action": "blocked_manual",
                "manual_mode": lock.get("mode"),
                "manual_remaining_seconds": lock.get("remaining_seconds"),
            }
            return _last_auto
        if not target:
            _last_auto = {**result, "action": "no_mapping"}
            return _last_auto
        if current == target:
            _last_auto = {**result, "action": "already"}
            return _last_auto
        # SITE SURVEY is deliberate case/site work — never auto-leave it.
        if current == "SITE_SURVEY":
            _last_auto = {**result, "action": "blocked_survey"}
            return _last_auto
        applied = apply_mode_cb(target)
        _last_auto = {**result, "action": "switched", "applied": True, "mode": target}
        _ = settings_saver
        _ = applied
        print(f"client_wifi auto-switch: ssid={ssid!r} → {target}", flush=True)
        return _last_auto


def last_auto_switch() -> dict | None:
    return _last_auto


def last_auto_join() -> dict | None:
    return _last_join


def ensure_hostname_from_settings(settings: dict) -> dict | None:
    host_cfg = normalize_hostname_settings(settings.get("lan_hostname"))
    if not host_cfg["enabled"]:
        return {"action": "disabled", **host_cfg}
    current = hostname_status()
    if current.get("hostname") == host_cfg["hostname"]:
        return {"action": "already", **current, **host_cfg}
    applied = hostname_apply(host_cfg["hostname"])
    return {"action": "set", **applied, **host_cfg}


def start_client_wifi_poller(settings_loader, apply_mode_cb, *, interval: float = 25.0) -> threading.Thread:
    def loop():
        # Small delay so boot mode resume settles first.
        time.sleep(8)
        while True:
            try:
                maybe_auto_join(settings_loader)
                maybe_auto_switch_mode(settings_loader, apply_mode_cb)
            except Exception as exc:  # noqa: BLE001 — keep poller alive
                print(f"client_wifi poller error: {exc}", flush=True)
            time.sleep(interval)

    thread = threading.Thread(target=loop, name="cyt-client-wifi", daemon=True)
    thread.start()
    return thread
