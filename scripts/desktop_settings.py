#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Persistent desktop preferences and Windows auto-start helpers.

Only stdlib is used so the installer (system Python) and the app (venv Python)
share exactly the same settings file and registry logic.

Settings live in ``%LOCALAPPDATA%\\ImageToSMILES\\settings.json``.  Auto-start
is a per-user HKCU Run value pointing at the venv's ``pythonw.exe`` with
``--minimized`` so login starts quietly into the tray.
"""

import json
import os
import sys
import tempfile
import threading
from pathlib import Path

APP_NAME = "ImageToSMILES"
ROOT = Path(__file__).resolve().parent.parent
DESKTOP_PY = ROOT / "scripts" / "desktop.py"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE = "ImageToSMILES"

# Hotkey presets: (modifiers, virtual-key).  MOD_ALT=1, MOD_CONTROL=2, MOD_SHIFT=4,
# MOD_NOREPEAT=0x4000 is OR-ed in by the hotkey thread.
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_NOREPEAT = 0x4000
VK_S = 0x53
VK_A = 0x41

HOTKEYS = {
    "Ctrl+Alt+S": {"mods": MOD_CONTROL | MOD_ALT, "vk": VK_S, "label": "Ctrl+Alt+S"},
    "Ctrl+Shift+S": {"mods": MOD_CONTROL | MOD_SHIFT, "vk": VK_S, "label": "Ctrl+Shift+S"},
    "Alt+Shift+S": {"mods": MOD_ALT | MOD_SHIFT, "vk": VK_S, "label": "Alt+Shift+S"},
    "Ctrl+Alt+A": {"mods": MOD_CONTROL | MOD_ALT, "vk": VK_A, "label": "Ctrl+Alt+A"},
    "off": {"mods": 0, "vk": 0, "label": "关闭快捷键"},
}
HOTKEY_CHOICES = list(HOTKEYS.keys())

DEFAULTS = {
    "minimize_to_tray": True,
    "hotkey": "Alt+Shift+S",
}

_lock = threading.Lock()


def app_data_dir():
    base = os.environ.get("LOCALAPPDATA")
    if base:
        return Path(base) / APP_NAME
    return Path.home() / ".config" / APP_NAME


def settings_path():
    return app_data_dir() / "settings.json"


def load_settings():
    """Read settings; invalid/missing fields fall back to defaults."""
    data = dict(DEFAULTS)
    try:
        raw = json.loads(settings_path().read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            if isinstance(raw.get("minimize_to_tray"), bool):
                data["minimize_to_tray"] = raw["minimize_to_tray"]
            if raw.get("hotkey") in HOTKEYS:
                data["hotkey"] = raw["hotkey"]
    except (OSError, ValueError, TypeError):
        pass
    return data


def save_settings(patch=None):
    """Merge a patch into settings atomically and return the saved values."""
    with _lock:
        data = load_settings()
        if isinstance(patch, dict):
            if isinstance(patch.get("minimize_to_tray"), bool):
                data["minimize_to_tray"] = patch["minimize_to_tray"]
            if patch.get("hotkey") in HOTKEYS:
                data["hotkey"] = patch["hotkey"]
        path = settings_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix="settings-", suffix=".tmp", dir=str(path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, path)
        finally:
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except OSError:
                pass
        return data


# ---------------------------------------------------------------------------
# Windows auto-start (HKCU Run; no admin required)
# ---------------------------------------------------------------------------
def _pythonw_path():
    cand = ROOT / "venv" / "Scripts" / "pythonw.exe"
    if cand.is_file():
        return cand
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe":
        return exe
    sibling = exe.with_name("pythonw.exe")
    if sibling.is_file():
        return sibling
    return exe


def autostart_command():
    """Command written to HKCU Run: quiet venv Python + desktop.py --minimized."""
    return '"%s" "%s" --minimized' % (_pythonw_path(), DESKTOP_PY)


def _winreg():
    try:
        import winreg
        return winreg
    except ImportError:
        return None


def is_autostart_enabled():
    """True when the HKCU Run value exists and points at this app."""
    if os.name != "nt":
        return False
    winreg = _winreg()
    if winreg is None:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_READ) as key:
            value, _ = winreg.QueryValueEx(key, RUN_VALUE)
            return "desktop.py" in str(value)
    except OSError:
        return False


def set_autostart(enabled):
    """Enable/disable login start. Returns (ok, message, enabled_now)."""
    if os.name != "nt":
        return False, "开机自启只支持 Windows。", False
    winreg = _winreg()
    if winreg is None:
        return False, "当前 Python 缺少 winreg，无法写入开机自启。", False
    try:
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                winreg.SetValueEx(key, RUN_VALUE, 0, winreg.REG_SZ, autostart_command())
            else:
                try:
                    winreg.DeleteValue(key, RUN_VALUE)
                except FileNotFoundError:
                    pass
    except OSError as exc:
        return False, "写入开机自启失败：%s" % exc, is_autostart_enabled()
    now = is_autostart_enabled()
    if enabled and not now:
        return False, "开机自启写入后未能读回，请检查安全软件是否拦截了注册表。", False
    return True, ("已开启开机自启（登录后最小化到托盘）。" if now else "已关闭开机自启。"), now


if __name__ == "__main__":
    # Small manual CLI: `python desktop_settings.py status|on|off`
    action = sys.argv[1] if len(sys.argv) > 1 else "status"
    if action == "on":
        ok, msg, _ = set_autostart(True)
    elif action == "off":
        ok, msg, _ = set_autostart(False)
    else:
        ok, msg = True, "autostart=%s hotkey=%s minimize_to_tray=%s" % (
            is_autostart_enabled(), load_settings()["hotkey"], load_settings()["minimize_to_tray"])
    print(msg)
    raise SystemExit(0 if ok else 1)
