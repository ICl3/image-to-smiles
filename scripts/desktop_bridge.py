#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Small in-process bridge between the Flask backend and the desktop shell.

The desktop entry (``scripts/desktop.py``) runs Flask in the same Python process
as the tray icon, global hotkey and screenshot overlay.  Keeping the shared
state here (stdlib only) avoids importing pywebview/pystray from ``app.py`` and
keeps the browser-only / cloud modes working unchanged.

Nothing in this module writes to the network or reads arbitrary paths: pending
screenshots are created by the local desktop runtime only, and are consumed by
the trusted local UI through ``/api/desktop/pending``.
"""

import base64
import os
import threading
import time
from pathlib import Path

_lock = threading.RLock()

_state = {
    "desktop_mode": False,
    "tray_ready": False,
    "tray_message": "",
    "snip_available": False,
    "hotkey": "",
    "hotkey_ok": True,
    "hotkey_message": "",
    "hotkey_choices": [],
}

_pending = []  # [{"path": str, "name": str, "created": float}]
_hotkey_controller = None
_snip_controller = None


# ---------------------------------------------------------------------------
# State shared with /api/desktop/* and the frontend
# ---------------------------------------------------------------------------
def mark_desktop_mode(enabled=True):
    with _lock:
        _state["desktop_mode"] = bool(enabled)


def is_desktop_mode():
    with _lock:
        return bool(_state["desktop_mode"])


def set_tray_ready(ready, message=""):
    with _lock:
        _state["tray_ready"] = bool(ready)
        _state["tray_message"] = str(message or "")


def set_hotkey_choices(choices):
    with _lock:
        _state["hotkey_choices"] = [str(c) for c in choices]


def set_hotkey_state(ok, message="", hotkey=None):
    with _lock:
        if hotkey is not None:
            _state["hotkey"] = str(hotkey)
        _state["hotkey_ok"] = bool(ok)
        _state["hotkey_message"] = str(message or "")


def set_snip_available(available):
    with _lock:
        _state["snip_available"] = bool(available)


def snapshot():
    """Return the current desktop state (never includes pending image data)."""
    with _lock:
        return dict(_state)


# ---------------------------------------------------------------------------
# Controllers registered by desktop.py
# ---------------------------------------------------------------------------
def register_hotkey_controller(fn):
    """fn(hotkey) -> (ok: bool, message: str); called from the Flask thread."""
    global _hotkey_controller
    with _lock:
        _hotkey_controller = fn


def apply_hotkey(hotkey):
    """Ask the desktop shell to switch the global hotkey."""
    with _lock:
        controller = _hotkey_controller
    if controller is None:
        return False, "当前不是桌面端运行，快捷键不可用。"
    try:
        result = controller(hotkey)
        if isinstance(result, tuple) and len(result) == 2:
            ok, message = bool(result[0]), str(result[1])
        else:
            ok, message = True, "快捷键已更新。"
    except Exception as exc:  # never let a hotkey failure take down Flask
        ok, message = False, "快捷键切换失败：%s" % exc
    # 失败时保留“当前实际生效”的旧键，避免状态接口把未生效的新键当当前值
    with _lock:
        current = _state["hotkey"]
    set_hotkey_state(ok, message, hotkey if ok else current)
    return ok, message


def register_snip_controller(fn):
    """fn() starts the screenshot overlay; must return immediately."""
    global _snip_controller
    with _lock:
        _snip_controller = fn


def request_snip():
    with _lock:
        controller = _snip_controller
        available = bool(_state["snip_available"])
    if controller is None or not available:
        return False, "截图识别只在桌面端可用，请从托盘或桌面快捷方式启动。"
    try:
        controller()
    except Exception as exc:
        return False, "无法启动截图：%s" % exc
    return True, ""


# ---------------------------------------------------------------------------
# Pending screenshot hand-off
# ---------------------------------------------------------------------------
def push_pending(path, name="截图识别.png"):
    """Register a freshly captured PNG. Replaces any older unconsumed shot."""
    path = Path(path)
    old = []
    with _lock:
        old = list(_pending)
        _pending[:] = [{"path": str(path), "name": str(name), "created": time.time()}]
    for item in old:
        _remove_file(item.get("path"))


def pending_count():
    with _lock:
        return len(_pending)


def take_pending():
    """Pop one pending screenshot and return a data URL payload (or None).

    The file is removed right after reading so screenshots do not accumulate in
    the temp directory.
    """
    with _lock:
        if not _pending:
            return None
        item = _pending.pop(0)
    path = item.get("path")
    try:
        data = Path(path).read_bytes()
    except OSError:
        return None
    finally:
        _remove_file(path)
    if not data:
        return None
    encoded = base64.b64encode(data).decode("ascii")
    return {
        "name": item.get("name") or "截图识别.png",
        "mime": "image/png",
        "size": len(data),
        "image": "data:image/png;base64," + encoded,
    }


def clear_pending():
    with _lock:
        old = list(_pending)
        _pending.clear()
    for item in old:
        _remove_file(item.get("path"))


def _remove_file(path):
    if not path:
        return
    try:
        os.remove(path)
    except OSError:
        pass
