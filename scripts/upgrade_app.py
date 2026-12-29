#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""One-click in-place updater for Image-to-SMILES.

Typical use: the user extracts the new release zip to any temporary folder and
double-clicks the single root launcher ``图片转SMILES.bat``.  The installer
wizard detects the existing installation and offers "升级已安装版本", which
starts this updater (``setup_gui.py`` launches it; power users can also run
``python scripts/upgrade_app.py`` directly).

1. Extract the new release zip to any temporary folder.
2. Double-click ``图片转SMILES.bat`` and choose "升级已安装版本".
3. The updater finds the existing installation (desktop shortcut, auto-start
   entry or a nearby folder), lets the user confirm it, then:
   - stops nothing itself; it asks the user to exit the old app if it is running;
   - backs up the old program files + user data to
     ``%LOCALAPPDATA%\\ImageToSMILES\\backups``;
   - copies the new program files over the old install, **keeping** ``venv/``,
     ``molscribe_trial/`` (sources / venv / weights), ``data/``, ``test_images/``
     and any local-only files such as ``远程使用.bat``;
   - removes the obsolete root launchers left by v1.3.1 and older (backed up,
     so rollback restores them);
   - runs the updated ``scripts/setup.bat --no-pause`` so the existing virtual
     environment is reused and only missing dependencies are installed;
   - refreshes the desktop shortcut, then optionally starts the new version.

Command line (for testing / power users)::

    python scripts/upgrade_app.py --list
    python scripts/upgrade_app.py --target "D:\\path\\to\\old-install" --no-launch
    python scripts/upgrade_app.py --target ... --dry-run
    python scripts/upgrade_app.py --rollback <backup.zip> --target ...
"""

import argparse
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback
import zipfile
from datetime import datetime
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
SOURCE_ROOT = SCRIPTS.parent
IS_WIN = os.name == "nt"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if IS_WIN else 0

APP_NAME = "ImageToSMILES"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE = "ImageToSMILES"
TITLE = "图片转 SMILES"
SHORTCUT_NAME = "图片转 SMILES.lnk"


def _read_new_version():
    try:
        raw = (SOURCE_ROOT / "VERSION").read_text(encoding="utf-8").strip()
        if re.fullmatch(r"\d+(?:\.\d+){1,3}", raw):
            return raw
    except OSError:
        pass
    return "0.0.0"


NEW_VERSION = _read_new_version()

# Root entries copied from the release folder into an existing installation.
# Everything else (venv, data, trial folders, zips, secrets) is left untouched.
COPY_TOP_DIRS = ("scripts", "docs", "licenses", "deploy", "test_images", "molscribe_trial")
SKIP_ANY_DIR = {"venv", ".venv", ".git", "node_modules", "__pycache__", "ocsr_trial"}
ROOT_EXCLUDE_FILES = {
    "远程使用.bat", "tunnel.vbs", "SHA256SUMS.txt", "UPGRADE_INFO.txt",
    ".env", "Thumbs.db", ".DS_Store",
}
ROOT_EXCLUDE_SUFFIX = (".zip", ".log", ".tmp", ".pyc", ".token", ".lnk", ".pth", ".pt", ".ckpt")
# Root launchers published by v1.3.1 and older.  v1.3.2 ships one single
# user-facing launcher (图片转SMILES.bat); the old root bats are removed while
# updating so an upgraded install does not keep a confusing pile of them.
OBSOLETE_ROOT_FILES = (
    "安装图片转SMILES.bat",
    "启动图片转SMILES.bat",
    "升级图片转SMILES.bat",
    "start_app.bat",
    "setup.bat",
)
BACKUP_SKIP_DIRS = {"venv", ".venv", ".git", "node_modules", "__pycache__", "ocsr_trial",
                    "molscribe_trial", "backup"}
TEST_SKIP_DIRS = {"real", "real_v2", "real_v3", "vision_calib", "__pycache__"}


class UpgradeError(Exception):
    """A user-facing update failure with enough context for recovery."""

    def __init__(self, message, *, backup_zip=None, rolled_back=False, stage=""):
        super().__init__(message)
        self.message = message
        self.backup_zip = str(backup_zip) if backup_zip else None
        self.rolled_back = bool(rolled_back)
        self.stage = stage or ""


# ---------------------------------------------------------------------------
# Small paths / logging helpers
# ---------------------------------------------------------------------------
def app_data_dir():
    base = os.environ.get("LOCALAPPDATA")
    if base:
        return Path(base) / APP_NAME
    return Path.home() / ".config" / APP_NAME


def backups_dir():
    return app_data_dir() / "backups"


def logs_dir():
    return app_data_dir() / "logs"


def _stamp():
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def make_log_path():
    folder = logs_dir()
    folder.mkdir(parents=True, exist_ok=True)
    return folder / ("upgrade-%s.log" % _stamp())


def _norm(path):
    return os.path.normcase(os.path.abspath(str(path)))


def _ver_key(version):
    nums = re.findall(r"\d+", str(version or ""))
    vals = [int(x) for x in nums[:3]]
    while len(vals) < 3:
        vals.append(0)
    return tuple(vals)


def _ver_slug(version):
    text = re.sub(r"[^0-9A-Za-z._-]+", "_", str(version or "unknown")).strip("_")
    return text or "unknown"


def _is_install(path):
    """True when *path* looks like an Image-to-SMILES install directory."""
    try:
        root = Path(path)
        # Require the app's own engine files; several unrelated Flask projects
        # also have scripts/app.py + setup.bat/start_app.bat.
        if not (root / "scripts" / "app.py").is_file():
            return False
        markers = (
            root / "scripts" / "decimer_loader.py",
            root / "scripts" / "chem_validate.py",
        )
        return any(m.is_file() for m in markers)
    except (OSError, ValueError):
        return False


def read_version(root):
    """Read VERSION, falling back to the README for old v1.1-style installs."""
    root = Path(root)
    try:
        raw = (root / "VERSION").read_text(encoding="utf-8").strip()
        if re.fullmatch(r"\d+(?:\.\d+){1,3}", raw):
            return raw
    except OSError:
        pass
    try:
        text = (root / "README.md").read_text(encoding="utf-8", errors="ignore")[:6000]
        m = re.search(r"(?:当前版本|版本)\s*[：:]\s*v?(\d+\.\d+\.\d+)", text)
        if m:
            return m.group(1)
    except OSError:
        pass
    return "未知版本"


# ---------------------------------------------------------------------------
# Finding existing installations
# ---------------------------------------------------------------------------
def _shortcut_search_dirs():
    """Desktop / Start Menu folders where an old shortcut may live."""
    found = []
    if IS_WIN:
        try:
            import make_shortcut
            # CSIDL_DESKTOPDIRECTORY, CSIDL_COMMON_DESKTOPDIRECTORY,
            # CSIDL_PROGRAMS, CSIDL_COMMON_PROGRAMS
            for csidl in (0x10, 0x19, 0x02, 0x17):
                d = make_shortcut._known_folder(csidl)
                if d and d not in found:
                    found.append(Path(d))
        except Exception:
            pass
        pub = os.environ.get("PUBLIC")
        if pub:
            p = Path(pub) / "Desktop"
            if p not in found:
                found.append(p)
    p = Path.home() / "Desktop"
    if p not in found:
        found.append(p)
    return [d for d in found if d.is_dir()]


def _candidate_roots(target, args, workdir=None):
    """Infer install root from shortcut / registry fields (yield paths)."""
    target = str(target or "").strip().strip('"')
    args = str(args or "")
    if args:
        for m in re.finditer(r'"([^"\r\n]*?[\\/]scripts[\\/]desktop\.py)"', args, re.I):
            yield Path(m.group(1)).parent.parent
        for m in re.finditer(r'([A-Za-z]:[^"\r\n]*?[\\/]scripts[\\/]desktop\.py)', args, re.I):
            yield Path(m.group(1)).parent.parent
        # This fork of desktop.py always lives in <root>/scripts/desktop.py.
        if "desktop.py" in args.lower() and workdir:
            yield Path(workdir)
    if target:
        p = Path(target)
        if p.name.lower() in ("pythonw.exe", "python.exe") and p.parent.name.lower() == "scripts" \
                and p.parent.parent.name.lower() == "venv":
            yield p.parents[2]
        if p.suffix.lower() == ".bat":
            yield p.parent
        if p.name.lower() == "desktop.py":
            yield p.parent.parent
    if workdir:
        yield Path(workdir)


def _infer_root(target, args, workdir=None):
    for cand in _candidate_roots(target, args, workdir):
        try:
            c = Path(os.path.abspath(str(cand)))
        except (OSError, ValueError):
            continue
        if _is_install(c):
            return c
    return None


def _find_shortcut_roots():
    """Return {norm_root: {'root': Path, 'via': set}} for app shortcuts."""
    found = {}
    try:
        import make_shortcut
    except Exception:
        return found
    for base in _shortcut_search_dirs():
        try:
            candidates = list(base.glob("*.lnk"))
            if base.name.lower() not in ("desktop",):
                candidates += [p for p in base.rglob("*.lnk")
                               if any(k in p.name.lower() for k in ("smiles", "图片转", "image-to"))]
        except OSError:
            continue
        for lnk in candidates:
            if not any(k in lnk.name.lower() for k in ("smiles", "图片转", "image-to", "化学")):
                # Reading every unrelated desktop shortcut is wasted work; only
                # shortcuts whose name hints at this app are inspected.
                continue
            info = make_shortcut.read_shortcut(lnk)
            if not info:
                continue
            root = _infer_root(info.get("target"), info.get("args"), info.get("workdir"))
            if root:
                key = _norm(root)
                rec = found.setdefault(key, {"root": root, "via": set()})
                label = "桌面快捷方式" if "desktop" in str(lnk.parent).lower() else "开始菜单快捷方式"
                rec["via"].add(label)
    return found


def _find_autostart_roots():
    found = {}
    if not IS_WIN:
        return found
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_READ) as key:
            value, _ = winreg.QueryValueEx(key, RUN_VALUE)
    except OSError:
        return found
    value = str(value or "")
    target = ""
    args = ""
    m = re.match(r'^\s*"([^"]+)"\s*(.*)$', value)
    if m:
        target, args = m.group(1), m.group(2)
    else:
        parts = value.split(None, 1)
        target = parts[0] if parts else ""
        args = parts[1] if len(parts) > 1 else ""
    root = _infer_root(target, args)
    if root:
        found[_norm(root)] = {"root": root, "via": {"开机自启"}}
    return found


SCAN_SKIP = {"venv", ".venv", ".git", "node_modules", "__pycache__", "AppData",
             "$RECYCLE.BIN", "System Volume Information", "Windows", "Program Files",
             "Program Files (x86)", "ocsr_trial", "molscribe_trial", "backup",
             "scripts", "data", "docs", "deploy", "licenses", "test_images", "static"}


def _scan_for_installs(base, max_depth):
    """Breadth-first search under *base*; do not descend into an install."""
    try:
        base = Path(base)
        if not base.is_dir():
            return
    except OSError:
        return
    pending = [(base, 0)]
    while pending:
        folder, depth = pending.pop(0)
        if depth > 0:
            try:
                if _is_install(folder):
                    yield folder
                    continue
            except OSError:
                continue
        if depth >= max_depth:
            continue
        try:
            entries = list(os.scandir(folder))
        except OSError:
            continue
        for entry in entries:
            if not entry.is_dir(follow_symlinks=False):
                continue
            name = entry.name
            if name in SCAN_SKIP or name.startswith("$") or name.startswith("."):
                continue
            pending.append((Path(entry.path), depth + 1))


def _scan_roots():
    home = Path.home()
    roots = []
    if IS_WIN:
        for name, depth in (("Desktop", 3), ("Downloads", 2), ("Documents", 2)):
            roots.append((home / name, depth))
        local = os.environ.get("LOCALAPPDATA")
        if local:
            roots.append((Path(local) / "Programs", 2))
    roots.append((home, 1))
    try:
        roots.append((SOURCE_ROOT.parent, 1))
    except OSError:
        pass
    return roots


def discover_installs(include_source=False):
    """Return a sorted list of dicts describing installs on this computer.

    ``active`` means a desktop shortcut or the auto-start entry points at it.
    The user's current install is listed first, then newer versions.
    """
    records = {}

    def add(root, via, active=False):
        try:
            root = Path(os.path.abspath(str(root)))
        except (OSError, ValueError):
            return
        if not include_source and _norm(root) == _norm(SOURCE_ROOT):
            return
        # Ignore anything nested inside the freshly extracted installer folder.
        try:
            if SOURCE_ROOT in root.parents:
                return
        except OSError:
            pass
        if not _is_install(root):
            return
        key = _norm(root)
        rec = records.get(key)
        if rec is None:
            rec = {"root": str(root), "via": set(), "active": False}
            records[key] = rec
        if via:
            rec["via"].add(via)
        rec["active"] = rec["active"] or bool(active)

    for rec in _find_shortcut_roots().values():
        add(rec["root"], "、".join(sorted(rec["via"])), active=True)
    for rec in _find_autostart_roots().values():
        add(rec["root"], "开机自启", active=True)
    for base, depth in _scan_roots():
        for root in _scan_for_installs(base, depth):
            add(root, "本机目录扫描", active=False)

    out = []
    for rec in records.values():
        root = Path(rec["root"])
        out.append({
            "root": str(root),
            "version": read_version(root),
            "active": bool(rec["active"]),
            "via": sorted(rec["via"]),
            "has_venv": (root / "venv" / "Scripts" / "python.exe").is_file(),
            "is_source": _norm(root) == _norm(SOURCE_ROOT),
        })

    def _sort_key(item):
        return (0 if item["active"] else 1, tuple(-x for x in _ver_key(item["version"])),
                os.path.normcase(item["root"]))

    out.sort(key=_sort_key)
    return out


# ---------------------------------------------------------------------------
# Is the old app currently running?
# ---------------------------------------------------------------------------
if IS_WIN:
    import ctypes
    from ctypes import wintypes

    class _PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_void_p),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    def _process_image_path(pid):
        try:
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            k32.OpenProcess.restype = wintypes.HANDLE
            k32.QueryFullProcessImageNameW.argtypes = [
                wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                ctypes.POINTER(wintypes.DWORD),
            ]
            k32.QueryFullProcessImageNameW.restype = wintypes.BOOL
            k32.CloseHandle.argtypes = [wintypes.HANDLE]
            k32.CloseHandle.restype = wintypes.BOOL
            handle = k32.OpenProcess(0x1000, False, int(pid))  # QUERY_LIMITED_INFORMATION
            if not handle:
                return ""
            try:
                buf = ctypes.create_unicode_buffer(1024)
                size = wintypes.DWORD(len(buf))
                if k32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                    return buf.value
                return ""
            finally:
                k32.CloseHandle(handle)
        except Exception:
            return ""

    def _all_process_paths():
        out = []
        try:
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
            k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
            k32.Process32FirstW.argtypes = [
                wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W),
            ]
            k32.Process32FirstW.restype = wintypes.BOOL
            k32.Process32NextW.argtypes = [
                wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W),
            ]
            k32.Process32NextW.restype = wintypes.BOOL
            k32.CloseHandle.argtypes = [wintypes.HANDLE]
            k32.CloseHandle.restype = wintypes.BOOL
            snap = k32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
            if not snap or snap == ctypes.c_void_p(-1).value:
                return out
            try:
                entry = _PROCESSENTRY32W()
                entry.dwSize = ctypes.sizeof(entry)
                ok = k32.Process32FirstW(snap, ctypes.byref(entry))
                while ok:
                    pid = int(entry.th32ProcessID)
                    if pid != os.getpid():
                        exe = _process_image_path(pid)
                        if exe:
                            out.append((pid, exe))
                    ok = k32.Process32NextW(snap, ctypes.byref(entry))
            finally:
                k32.CloseHandle(snap)
        except Exception:
            pass
        return out
else:
    def _all_process_paths():
        return []


def running_processes_for(root):
    """Return [(pid, exe)] for processes whose executable is under *root*."""
    root_norm = _norm(root)
    prefix = root_norm.rstrip("\\/") + os.sep
    found = []
    for pid, exe in _all_process_paths():
        exe_norm = os.path.normcase(os.path.abspath(exe))
        if exe_norm == root_norm or exe_norm.startswith(prefix):
            found.append((pid, exe))
    return found


# ---------------------------------------------------------------------------
# Backup / restore
# ---------------------------------------------------------------------------
def _backup_files(target):
    """Yield (absolute file, relative path) for a backup of the old install."""
    target = Path(target)
    stack = [target]
    skip_roots = {"venv", ".venv", "molscribe_trial", "ocsr_trial", ".git", "backup"}
    while stack:
        folder = stack.pop()
        try:
            entries = list(os.scandir(folder))
        except OSError:
            continue
        for entry in entries:
            name = entry.name
            p = Path(entry.path)
            rel = p.relative_to(target)
            if entry.is_dir(follow_symlinks=False):
                if name in skip_roots or name in SKIP_ANY_DIR or name in ("real", "real_v2", "real_v3", "vision_calib"):
                    continue
                if rel.parts[:2] == ("scripts", "backup") or rel.parts[:2] == ("scripts", "__pycache__"):
                    continue
                stack.append(p)
            elif entry.is_file(follow_symlinks=False):
                if name in ("远程使用.bat", "tunnel.vbs", "SHA256SUMS.txt", "UPGRADE_INFO.txt"):
                    continue
                if name == ".env" or name.endswith((".log", ".tmp", ".pyc", ".zip", ".pth", ".pt", ".ckpt", ".token")):
                    continue
                if rel.parts[:3] == ("test_images", "bench") and name.lower().endswith(".png"):
                    continue
                yield p, rel


def _safe_zip_name(rel):
    return rel.as_posix()


def create_backup(target, old_version, new_version, log=None):
    """Zip old program files + user data; never touches venv/model weights."""
    log = log or (lambda s: None)
    target = Path(target)
    folder = backups_dir()
    folder.mkdir(parents=True, exist_ok=True)
    name = "backup-v%s-to-v%s-%s.zip" % (
        _ver_slug(old_version), _ver_slug(new_version), _stamp())
    zip_path = folder / name
    tmp = zip_path.with_name(zip_path.name + ".tmp")
    files = list(_backup_files(target))
    log("正在备份旧版程序与数据（%d 个文件）…" % len(files))
    try:
        # Record exactly which files the update is about to add.  A rollback
        # removes new files that were absent from the old install, so the old
        # version's VERSION/README and scripts are not left half-new.
        new_files = []
        try:
            new_files = [rel.as_posix() for _src, rel in copy_source_plan(SOURCE_ROOT)]
        except Exception:
            new_files = []
        with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            info = (
                "Image-to-SMILES upgrade backup\n"
                "time: %s\n"
                "target: %s\n"
                "old_version: %s\n"
                "new_version: %s\n"
                "note: restore by extracting this zip into the old install folder;\n"
                "      venv/ and model weights are not part of this backup.\n"
                "new_files: %d\n"
                % (datetime.now().isoformat(timespec="seconds"), target, old_version, new_version,
                   len(new_files))
            )
            if new_files:
                info += "NEW_FILES_BEGIN\n" + "\n".join(new_files) + "\nNEW_FILES_END\n"
            zf.writestr("UPGRADE_INFO.txt", info.encode("utf-8"))
            settings_file = app_data_dir() / "settings.json"
            if settings_file.is_file():
                try:
                    zf.write(settings_file, "_appdata/settings.json")
                except OSError:
                    pass
            for i, (path, rel) in enumerate(files, 1):
                zf.write(path, _safe_zip_name(rel))
                if i % 100 == 0:
                    log("  已备份 %d / %d …" % (i, len(files)))
        os.replace(tmp, zip_path)
    except Exception:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        raise
    size_mb = zip_path.stat().st_size / (1024 * 1024)
    log("备份完成：%s（%.1f MB）" % (zip_path, size_mb))
    return zip_path


def restore_backup(zip_path, target, log=None):
    """Restore old program files + data and remove files only the update added.

    Backups made by v1.3.1+ record the files the update was about to add
    (``NEW_FILES_*`` in ``UPGRADE_INFO.txt``).  Rolling back removes those
    files when the old install did not have them, so an old v1.1/v1.2 install
    is not left with a v1.3 ``VERSION`` file or new scripts.  Backups made by
    older builds have no such list; their extra files are left in place.
    """
    log = log or (lambda s: None)
    target = Path(target).resolve()
    zip_path = Path(zip_path)
    base = target.resolve()
    count = 0
    removed = 0
    new_files = []
    protected = {"venv", ".venv", "data", "molscribe_trial", "ocsr_trial", ".git", "node_modules"}
    with zipfile.ZipFile(zip_path, "r") as zf:
        archive = set(zf.namelist())
        try:
            info = zf.read("UPGRADE_INFO.txt").decode("utf-8", "replace")
            if "NEW_FILES_BEGIN" in info and "NEW_FILES_END" in info:
                part = info.split("NEW_FILES_BEGIN", 1)[1].split("NEW_FILES_END", 1)[0]
                new_files = [line.strip() for line in part.splitlines() if line.strip()]
        except KeyError:
            pass
        for item in zf.infolist():
            name = item.filename
            if item.is_dir():
                continue
            if name in ("UPGRADE_INFO.txt",) or name.startswith("_appdata/"):
                continue
            dest = (target / name).resolve()
            if base != dest and base not in dest.parents:
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(item, "r") as src, open(dest, "wb") as out:
                shutil.copyfileobj(src, out)
            count += 1
    for rel in new_files:
        rel = rel.replace("\\", "/").lstrip("/")
        if not rel or rel.split("/")[0] in protected or rel in archive:
            continue
        dest = (target / rel).resolve()
        if base != dest and base not in dest.parents:
            continue
        try:
            if dest.is_file():
                dest.unlink()
                removed += 1
                parent = dest.parent
                while parent != base and base in parent.parents:
                    try:
                        parent.rmdir()
                    except OSError:
                        break
                    parent = parent.parent
        except OSError:
            pass
    log("已从备份恢复 %d 个旧版文件：%s" % (count, zip_path))
    if removed:
        log("已清理 %d 个仅新版新增的文件（回滚到旧版程序结构）。" % removed)
    return count


# ---------------------------------------------------------------------------
# Copy the new release over the old install
# ---------------------------------------------------------------------------
def _walk_copy_tree(folder, rel_prefix, skip_dirs=(), skip_files=(), test_mode=False):
    folder = Path(folder)
    if not folder.is_dir():
        return
    stack = [(folder, Path(rel_prefix))]
    while stack:
        current, rel = stack.pop()
        try:
            entries = list(os.scandir(current))
        except OSError:
            continue
        for entry in entries:
            name = entry.name
            p = Path(entry.path)
            r = rel / name
            if entry.is_dir(follow_symlinks=False):
                if name in SKIP_ANY_DIR or name in skip_dirs:
                    continue
                if test_mode and name in TEST_SKIP_DIRS:
                    continue
                stack.append((p, r))
            elif entry.is_file(follow_symlinks=False):
                if name in skip_files or name.endswith((".pyc", ".pyo", ".pth", ".pt", ".ckpt", ".zip", ".whl", ".log", ".tmp")):
                    continue
                if test_mode and r.parts[:2] == ("test_images", "bench") and name.lower().endswith(".png"):
                    continue
                yield p, r


def copy_source_plan(source_root):
    """Return [(source_file, relative_dest)] that an update should copy.

    Deliberately an allow-list: venv, data, trial folders, backups, zips,
    remote/secret scripts and test harnesses are never copied.
    """
    source = Path(source_root)
    if not (source / "scripts" / "app.py").is_file() or not (source / "VERSION").is_file():
        raise UpgradeError("当前文件夹不是完整的新版安装包（缺少 scripts/app.py 或 VERSION）。", stage="copy")
    plan = []
    for item in sorted(source.iterdir(), key=lambda p: p.name.lower()):
        name = item.name
        if item.is_file():
            if name in ROOT_EXCLUDE_FILES or name.startswith("image-to-smiles-v"):
                continue
            if name.lower().endswith(ROOT_EXCLUDE_SUFFIX):
                continue
            plan.append((item, Path(name)))
        elif item.is_dir():
            if name == "scripts":
                plan.extend(_walk_copy_tree(
                    item, Path("scripts"),
                    skip_dirs=("backup", "node_modules"),
                    skip_files=("_probe_res.py",),
                ))
                # Local harnesses are not shipped; skip _test_*.py files.
                plan = [(src, rel) for (src, rel) in plan
                        if not (rel.parts[:2] == ("scripts",) and rel.name.startswith("_test_"))]
            elif name in ("docs", "licenses", "deploy"):
                # deploy/remote holds local-only SSH helpers (远程使用.bat, tunnel.vbs);
                # never ship them, even when the local source tree is used as input.
                plan.extend(_walk_copy_tree(
                    item, Path(name),
                    skip_dirs=("remote",) if name == "deploy" else (),
                ))
            elif name == "test_images":
                plan.extend(_walk_copy_tree(item, Path("test_images"), test_mode=True))
            elif name == "molscribe_trial":
                for sub in ("MolScribe-main", "shims"):
                    plan.extend(_walk_copy_tree(item / sub, Path("molscribe_trial") / sub))
                readme = item / "README.md"
                if readme.is_file():
                    plan.append((readme, Path("molscribe_trial") / "README.md"))
    # Drop duplicates while keeping order.
    seen = set()
    out = []
    for src, rel in plan:
        key = os.path.normcase(str(rel))
        if key not in seen:
            seen.add(key)
            out.append((src, rel))
    return out


def copy_source(source_root, target, log=None):
    log = log or (lambda s: None)
    target = Path(target)
    plan = copy_source_plan(source_root)
    total_mb = sum(src.stat().st_size for src, _ in plan) / (1024 * 1024)
    log("正在覆盖程序文件：%d 个文件，约 %.1f MB（保留 venv、模型、data、快捷方式）…" % (len(plan), total_mb))
    for i, (src, rel) in enumerate(plan, 1):
        dest = target / rel
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest)
        except Exception as exc:
            raise UpgradeError("复制 %s 失败：%s" % (rel, exc), stage="copy")
        if i % 150 == 0:
            log("  已覆盖 %d / %d …" % (i, len(plan)))
    removed = []
    for name in OBSOLETE_ROOT_FILES:
        old = target / name
        if old.is_file():
            try:
                old.unlink()
                removed.append(name)
            except OSError as exc:
                log("  提示：旧入口 %s 未能删除（%s）；可稍后手动删除。" % (name, exc))
    if removed:
        log("已清理旧版根目录入口：%s（备份中保留，可回滚）。" % "、".join(removed))
    version = read_version(target)
    if version != NEW_VERSION:
        raise UpgradeError(
            "覆盖后版本仍为 %s（应为 %s），可能部分文件未写入。" % (version, NEW_VERSION),
            stage="copy")
    log("程序文件覆盖完成（新版 %s）。" % NEW_VERSION)


# ---------------------------------------------------------------------------
# Reuse the existing venv: run the old install's setup.bat
# ---------------------------------------------------------------------------
def run_setup(target, log=None):
    log = log or (lambda s: None)
    target = Path(target)
    setup = target / "scripts" / "setup.bat"
    if not setup.is_file():
        # Old layouts kept setup.bat in the root; prefer the v1.3.2 location.
        setup = target / "setup.bat"
    if not setup.is_file():
        raise UpgradeError("目录中缺少 scripts\\setup.bat，无法复用安装流程。", stage="setup")
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    env["PYTHONUNBUFFERED"] = "1"
    # The in-place updater is the sanctioned way to update an existing install;
    # let setup.bat proceed even if another active install is detected (the
    # user explicitly picked this target in the updater GUI/CLI).
    env["IOSM_SETUP_ALLOW_NEW"] = "1"
    # Signal to setup_gui (not used here) that this is an automated run.
    cmd = ["cmd.exe", "/d", "/c", str(setup), "--no-pause"]
    log("正在复用旧版虚拟环境并补齐新依赖 / 校验安装（scripts\\setup.bat --no-pause）…")
    try:
        proc = subprocess.Popen(
            cmd, cwd=str(target), env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", bufsize=1,
            creationflags=NO_WINDOW,
        )
    except Exception as exc:
        raise UpgradeError("无法启动 scripts\\setup.bat：%s" % exc, stage="setup")
    try:
        assert proc.stdout is not None
        for line in proc.stdout:
            text = line.rstrip("\r\n")
            if text:
                log(text)
        rc = proc.wait()
    except Exception as exc:
        try:
            proc.kill()
        except Exception:
            pass
        raise UpgradeError("读取安装日志失败：%s" % exc, stage="setup")
    return rc


def update_shortcut(target, log=None):
    log = log or (lambda s: None)
    target = Path(target)
    script = target / "scripts" / "make_shortcut.py"
    if not script.is_file():
        return False, "新版缺少 scripts/make_shortcut.py，未更新快捷方式。"
    venv_py = target / "venv" / "Scripts" / "python.exe"
    if venv_py.is_file():
        exe = venv_py
    else:
        exe = Path(sys.executable)
        if exe.name.lower() == "pythonw.exe":
            alt = exe.with_name("python.exe")
            if alt.is_file():
                exe = alt
    try:
        cp = subprocess.run(
            [str(exe), str(script)], cwd=str(target),
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=120, creationflags=NO_WINDOW,
        )
    except Exception as exc:
        return False, "创建快捷方式失败：%s" % exc
    out = ((cp.stdout or "") + (cp.stderr or "")).strip()
    if cp.returncode == 0:
        log("桌面快捷方式已更新：%s" % (out.splitlines()[-1] if out else SHORTCUT_NAME))
        return True, out or "桌面快捷方式已更新"
    msg = "更新快捷方式失败：%s" % (out[:300] or "返回码 %d" % cp.returncode)
    log(msg)
    return False, msg


def launch_app(target):
    """Start the updated app detached (pythonw + scripts/desktop.py)."""
    target = Path(target)
    pyw = target / "venv" / "Scripts" / "pythonw.exe"
    py = target / "venv" / "Scripts" / "python.exe"
    exe = pyw if pyw.is_file() else py
    if not exe.is_file():
        raise RuntimeError("找不到 venv\\Scripts\\pythonw.exe，无法启动。")
    script = target / "scripts" / "desktop.py"
    if not script.is_file():
        raise RuntimeError("找不到 scripts\\desktop.py。")
    flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if IS_WIN else 0
    return subprocess.Popen(
        [str(exe), str(script)], cwd=str(target),
        creationflags=flags, close_fds=True,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )


def update_install(target, *, log=None, update_shortcut_flag=True):
    """Run the full in-place update; returns a result dict.

    Raises UpgradeError on failure (with backup path and rollback status).
    The caller decides whether to launch the app afterwards.
    """
    log = log or (lambda s: None)
    target = Path(target).resolve()
    source = SOURCE_ROOT.resolve()
    if not _is_install(target):
        raise UpgradeError("所选文件夹不是图片转 SMILES 的安装目录：%s" % target, stage="check")
    if _norm(target) == _norm(source):
        raise UpgradeError(
            "当前文件夹就是要更新的安装目录。请下载新版并解压到另一个临时文件夹，"
            "再双击解压包里的“图片转SMILES.bat”，在向导里点“升级已安装版本”。", stage="check")
    old_version = read_version(target)
    running = running_processes_for(target)
    if running:
        pids = "、".join(str(p) for p, _ in running[:3])
        raise UpgradeError(
            "旧版仍在运行（PID %s）。请先退出旧版（托盘右键 → 退出；旧版则关闭命令行窗口），再重新更新。" % pids,
            stage="check")
    log("更新目标：%s" % target)
    log("版本：%s → %s" % (old_version, NEW_VERSION))
    backup_zip = None
    try:
        backup_zip = create_backup(target, old_version, NEW_VERSION, log=log)
    except Exception as exc:
        raise UpgradeError("备份旧版失败，尚未改动任何文件：%s" % exc, stage="backup")
    try:
        copy_source(source, target, log=log)
    except UpgradeError as exc:
        log("覆盖程序文件失败，正在用备份恢复旧版…")
        rolled = False
        try:
            restore_backup(backup_zip, target, log=log)
            rolled = True
        except Exception as exc2:
            log("恢复备份失败：%s" % exc2)
        raise UpgradeError(
            "覆盖程序文件失败：%s%s" % (
                exc.message,
                "（已自动恢复旧版程序文件）" if rolled else "（自动恢复失败，请手动解压备份）"),
            backup_zip=backup_zip, rolled_back=rolled, stage="copy")
    try:
        rc = run_setup(target, log=log)
    except UpgradeError as exc:
        raise UpgradeError(
            exc.message + " 旧版程序文件已备份，可用“恢复备份”回滚。",
            backup_zip=backup_zip, stage="setup")
    if rc != 0:
        raise UpgradeError(
            "依赖安装/环境校验失败（scripts\\setup.bat 返回码 %d）。旧版程序文件已备份，可用“恢复备份”回滚。" % rc,
            backup_zip=backup_zip, stage="setup")
    warnings = []
    shortcut_ok = True
    shortcut_msg = ""
    if update_shortcut_flag:
        shortcut_ok, shortcut_msg = update_shortcut(target, log=log)
        if not shortcut_ok:
            warnings.append(shortcut_msg)
    else:
        warnings.append("按参数要求未更新桌面快捷方式。")
    final_version = read_version(target)
    log("更新完成：v%s → v%s" % (old_version, final_version))
    return {
        "target": str(target),
        "old_version": old_version,
        "new_version": final_version,
        "backup_zip": str(backup_zip),
        "shortcut_ok": shortcut_ok,
        "shortcut_message": shortcut_msg,
        "warnings": warnings,
        "source": str(source),
    }


# ---------------------------------------------------------------------------
# GUI
# ---------------------------------------------------------------------------
# Palette shared with the installer / web UI.
GUI_BG = "#F6F1E6"
GUI_CARD = "#FFFDF8"
GUI_INK = "#1F352C"
GUI_INK_2 = "#2E4A3C"
GUI_MUTED = "#68736A"
GUI_LINE = "#D8D0BF"
GUI_ACCENT = "#C14E2E"
GUI_LOG_BG = "#14211B"
GUI_LOG_FG = "#E8E2D5"
GUI_OK = "#2F7D4F"
GUI_WARN = "#A86A1A"
GUI_ERR = "#B23A22"


def _choose_font(families, preferred, fallback):
    import tkinter.font as tkfont
    for name in preferred:
        if name in families:
            return name
    return tkfont.nametofont(fallback).actual("family")


class UpgradeWindow:
    """Tkinter one-click update window (created lazily by :func:`run_gui`)."""

    def __init__(self):
        import tkinter as tk
        self.tk = tk
        self.root = tk.Tk()
        self.root.title("图片转 SMILES · 一键更新")
        self.root.configure(bg=GUI_BG)
        self.root.geometry("860x680")
        self.root.minsize(800, 620)
        try:
            icon = SCRIPTS / "static" / "app-icon.ico"
            png = SCRIPTS / "static" / "app-icon.png"
            if png.is_file():
                self._icon_photo = tk.PhotoImage(file=str(png)).subsample(8)
                self.root.iconphoto(True, self._icon_photo)
            if icon.is_file():
                self.root.iconbitmap(str(icon))
        except Exception:
            self._icon_photo = None
        import tkinter.font as tkfont
        fams = set(tkfont.families())
        self.ui_font = _choose_font(
            fams, ["Microsoft YaHei UI", "Microsoft YaHei", "PingFang SC", "Noto Sans CJK SC",
                   "WenQuanYi Micro Hei", "Segoe UI"], "TkDefaultFont")
        self.display_font = _choose_font(
            fams, ["Source Han Serif SC", "Noto Serif CJK SC", "Songti SC", "SimSun",
                   "Microsoft YaHei UI", "Georgia"], "TkDefaultFont")
        self.mono_font = _choose_font(
            fams, ["Cascadia Mono", "Consolas", "Menlo", "DejaVu Sans Mono"], "TkFixedFont")

        self.installs = []
        self.target = None
        self._busy = False
        self._worker = None
        self._log_path = None
        self._log_file = None
        self._result = None
        self._last_error = None
        self._queue = queue.Queue()
        self._scanning = False
        self.launch_var = tk.BooleanVar(value=True)
        self.target_var = tk.StringVar(value="")
        self._poll_id = None

        self._build_shell()
        self._show_scanning()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(80, self._poll_queue)
        self.root.after(120, self._begin_scan)
        self._center()

    def _center(self):
        self.root.update_idletasks()
        w, h = 860, 680
        x = max(0, (self.root.winfo_screenwidth() - w) // 2)
        y = max(0, (self.root.winfo_screenheight() - h) // 2)
        self.root.geometry("%dx%d+%d+%d" % (w, h, x, y))

    # ---------------------------------------------------------------- shell
    def _build_shell(self):
        tk = self.tk
        header = tk.Frame(self.root, bg=GUI_INK)
        header.pack(fill="x")
        left = tk.Frame(header, bg=GUI_INK)
        left.pack(side="left", padx=30, pady=18)
        tk.Label(left, text="图片转 SMILES", bg=GUI_INK, fg="#FFFDF8",
                 font=(self.display_font, 20, "bold")).pack(anchor="w")
        tk.Label(left, text="一键更新 · 保留旧版识别环境与你的数据，只替换程序文件",
                 bg=GUI_INK, fg="#C9D6CC", font=(self.ui_font, 10)).pack(anchor="w", pady=(4, 0))
        right = tk.Frame(header, bg=GUI_INK)
        right.pack(side="right", padx=30, pady=18)
        tk.Label(right, text="新版", bg=GUI_INK, fg="#A9BDB0",
                 font=(self.ui_font, 9)).pack(anchor="e")
        tk.Label(right, text="v" + NEW_VERSION, bg=GUI_INK, fg="#FFD9A0",
                 font=(self.ui_font, 17, "bold")).pack(anchor="e")

        self.body = tk.Frame(self.root, bg=GUI_BG)
        self.body.pack(fill="both", expand=True, padx=30, pady=22)
        self.footer = tk.Frame(self.root, bg=GUI_BG)
        self.footer.pack(fill="x", padx=30, pady=(0, 18))

    def _clear(self):
        tk = self.tk
        for frame in (self.body, self.footer):
            for child in list(frame.winfo_children()):
                child.destroy()
        self._log_text = None
        self._progress = None
        self._primary = None
        self._secondary = None

    def _make_log(self, parent):
        tk = self.tk
        wrap = tk.Frame(parent, bg=GUI_LOG_BG)
        wrap.pack(fill="both", expand=True, pady=(10, 0))
        self._log_text = tk.Text(
            wrap, wrap="word", height=16, bg=GUI_LOG_BG, fg=GUI_LOG_FG,
            insertbackground=GUI_LOG_FG, font=(self.mono_font, 9), relief="flat",
            bd=0, highlightthickness=0, state="disabled",
        )
        self._log_text.pack(side="left", fill="both", expand=True, padx=(14, 0), pady=12)
        sb = tk.Scrollbar(wrap, command=self._log_text.yview, bg=GUI_LOG_BG,
                          troughcolor=GUI_LOG_BG, activebackground=GUI_INK_2,
                          highlightthickness=0, bd=0)
        sb.pack(side="right", fill="y", padx=(6, 8), pady=12)
        self._log_text.configure(yscrollcommand=sb.set)
        self._log_text.tag_configure("ok", foreground="#8CC7A1")
        self._log_text.tag_configure("warn", foreground="#E6B45C")
        self._log_text.tag_configure("error", foreground="#F08A73")

    def _append_log(self, line):
        if self._log_text is None:
            return
        line = str(line).rstrip("\r\n")
        if not line:
            return
        tag = ()
        low = line.lower()
        if "[error]" in low or "失败" in line or "traceback" in low:
            tag = ("error",)
        elif "[warn]" in low or "警告" in line:
            tag = ("warn",)
        elif "完成" in line or "ok" in low or "成功" in line:
            tag = ("ok",)
        try:
            self._log_text.configure(state="normal")
            self._log_text.insert("end", line + "\n", tag)
            self._log_text.see("end")
            self._log_text.configure(state="disabled")
        except Exception:
            pass

    # --------------------------------------------------------------- states
    def _show_scanning(self):
        tk = self.tk
        self._clear()
        card = tk.Frame(self.body, bg=GUI_CARD, highlightbackground=GUI_LINE,
                        highlightthickness=1)
        card.pack(fill="both", expand=True)
        inner = tk.Frame(card, bg=GUI_CARD)
        inner.pack(fill="both", expand=True, padx=30, pady=28)
        tk.Label(inner, text="正在查找本机已安装的旧版本…", bg=GUI_CARD, fg=GUI_INK,
                 font=(self.display_font, 16, "bold")).pack(anchor="w")
        tk.Label(inner, text="检查桌面快捷方式、开机自启和常见文件夹；只查找，不会改动任何文件。",
                 bg=GUI_CARD, fg=GUI_MUTED, font=(self.ui_font, 10),
                 wraplength=720, justify="left").pack(anchor="w", pady=(8, 0))
        self._scan_spinner = tk.Label(inner, text="⏳  正在检查…", bg=GUI_CARD,
                                      fg=GUI_ACCENT, font=(self.ui_font, 11))
        self._scan_spinner.pack(anchor="w", pady=(24, 0))

    def _begin_scan(self):
        if self._scanning:
            return
        self._scanning = True

        def work():
            try:
                self._queue.put(("scan", discover_installs()))
            except Exception:
                self._queue.put(("scan", []))

        threading.Thread(target=work, daemon=True).start()

    def _rescan_keep_target(self):
        self.show_scanning_if_fresh = True

    def _show_choose(self, installs, preferred=None):
        tk = self.tk
        self.installs = installs
        self._clear()
        card = tk.Frame(self.body, bg=GUI_CARD, highlightbackground=GUI_LINE,
                        highlightthickness=1)
        card.pack(fill="both", expand=True)
        inner = tk.Frame(card, bg=GUI_CARD)
        inner.pack(fill="both", expand=True, padx=28, pady=24)

        if not installs:
            tk.Label(inner, text="没有自动找到旧版安装", bg=GUI_CARD, fg=GUI_INK,
                     font=(self.display_font, 17, "bold")).pack(anchor="w")
            tk.Label(
                inner,
                text="第一次安装？请关闭本窗口，双击解压包根目录的“图片转SMILES.bat”。\n"
                     "如果旧版装在很特别的位置，可以点下面的按钮手动选择旧版程序文件夹（里面应有 scripts、venv）。",
                bg=GUI_CARD, fg=GUI_MUTED, font=(self.ui_font, 10),
                justify="left", wraplength=740).pack(anchor="w", pady=(10, 0))
            self.target = None
            self._show_footer(
                primary_text="选择旧版程序文件夹…", primary_cmd=self._pick_folder,
                secondary_text="关闭", secondary_cmd=self._on_close, primary_disabled=False)
            return

        tk.Label(inner, text="检测到本机已安装的旧版本", bg=GUI_CARD, fg=GUI_INK,
                 font=(self.display_font, 17, "bold")).pack(anchor="w")
        tk.Label(
            inner,
            text="选择要更新的那一份（推荐更新“当前使用”的那份）。更新是原地覆盖：\n"
                 "保留虚拟环境、模型权重、识别数据和快捷方式，不会新建第二个 2GB 环境。",
            bg=GUI_CARD, fg=GUI_MUTED, font=(self.ui_font, 10),
            justify="left", wraplength=740).pack(anchor="w", pady=(6, 12))

        wanted = preferred or self.target_var.get() or (installs[0]["root"] if installs else "")
        roots = {i["root"] for i in installs}
        if wanted not in roots:
            wanted = installs[0]["root"]
        self.target_var.set(wanted)

        list_wrap = tk.Frame(inner, bg=GUI_CARD)
        list_wrap.pack(fill="x")
        for item in installs:
            root = item["root"]
            old = item["version"]
            badge = "当前使用" if item["active"] else "未在使用"
            badge_bg = GUI_INK_2 if item["active"] else "#B9B0A0"
            row = tk.Frame(list_wrap, bg="#FBF7EE", highlightbackground=GUI_LINE,
                           highlightthickness=1)
            row.pack(fill="x", pady=5)
            rb = tk.Radiobutton(
                row, variable=self.target_var, value=root, bg="#FBF7EE",
                activebackground="#FBF7EE", selectcolor=GUI_CARD,
                command=self._on_target_changed, highlightthickness=0, bd=0,
            )
            rb.pack(side="left", padx=(10, 0), pady=10)
            text_wrap = tk.Frame(row, bg="#FBF7EE")
            text_wrap.pack(side="left", fill="x", expand=True, padx=(4, 10), pady=8)
            head = tk.Frame(text_wrap, bg="#FBF7EE")
            head.pack(fill="x")
            tk.Label(head, text="v" + old, bg="#FBF7EE", fg=GUI_INK,
                     font=(self.ui_font, 11, "bold")).pack(side="left")
            tk.Label(head, text="  " + badge, bg=badge_bg, fg="#FFFDF8",
                     font=(self.ui_font, 8, "bold"), padx=7, pady=2).pack(side="left", padx=(6, 0))
            if item["active"] and item.get("via"):
                tk.Label(head, text="  " + " / ".join(item["via"]), bg="#FBF7EE",
                         fg=GUI_MUTED, font=(self.ui_font, 8)).pack(side="left", padx=(6, 0))
            elif item.get("via"):
                tk.Label(head, text="  via " + " / ".join(item["via"]), bg="#FBF7EE",
                         fg=GUI_MUTED, font=(self.ui_font, 8)).pack(side="left", padx=(6, 0))
            tk.Label(text_wrap, text=root, bg="#FBF7EE", fg=GUI_INK_2,
                     font=(self.ui_font, 9), anchor="w", justify="left",
                     wraplength=680).pack(fill="x", pady=(4, 0))

        keep = tk.Frame(inner, bg="#F3EDDF")
        keep.pack(fill="x", pady=(14, 0))
        tk.Label(keep, text="保留不变", bg="#F3EDDF", fg=GUI_INK_2,
                 font=(self.ui_font, 9, "bold")).pack(side="left", padx=(12, 8), pady=8)
        tk.Label(keep, text="venv/ 与模型权重  ·  data/ 识别记录  ·  molscribe_trial/  ·  开机自启设置",
                 bg="#F3EDDF", fg=GUI_MUTED, font=(self.ui_font, 9)).pack(side="left", pady=8)

        self._show_footer(
            primary_text="一键更新到 v" + NEW_VERSION, primary_cmd=self._start_update,
            secondary_text="选择其他文件夹…", secondary_cmd=self._pick_folder,
            primary_disabled=False)
        self._on_target_changed()

    def _on_target_changed(self):
        root = self.target_var.get()
        self.target = root or None
        if self._primary is None:
            return
        try:
            if not root:
                return
            old = read_version(root)
            if _ver_key(old) >= _ver_key(NEW_VERSION) and old == NEW_VERSION:
                self._primary.configure(text="覆盖修复（已是 v%s）" % NEW_VERSION)
                self._hint_label.configure(
                    text="这份安装已经是 v%s；仍可覆盖程序文件并重新校验环境。" % NEW_VERSION)
            else:
                self._primary.configure(text="一键更新到 v" + NEW_VERSION)
                self._hint_label.configure(
                    text="更新过程约 1–5 分钟：备份 → 覆盖程序 → 复用环境补依赖 → 更新快捷方式。")
        except Exception:
            pass

    def _show_footer(self, primary_text, primary_cmd, secondary_text=None,
                     secondary_cmd=None, primary_disabled=False, hint=None):
        tk = self.tk
        self._clear_footer()
        self._hint_label = tk.Label(
            self.footer, text=hint or "", bg=GUI_BG, fg=GUI_MUTED,
            font=(self.ui_font, 9), anchor="w", justify="left", wraplength=500)
        self._hint_label.pack(side="left", fill="x", expand=True)
        btns = tk.Frame(self.footer, bg=GUI_BG)
        btns.pack(side="right")
        if secondary_text:
            self._secondary = tk.Button(
                btns, text=secondary_text, command=secondary_cmd,
                bg=GUI_CARD, fg=GUI_INK, activebackground="#EFE8DA", activeforeground=GUI_INK,
                relief="solid", bd=1, padx=16, pady=9, font=(self.ui_font, 10), cursor="hand2")
            self._secondary.pack(side="left", padx=(0, 10))
        self._primary = tk.Button(
            btns, text=primary_text, command=primary_cmd,
            bg=GUI_INK if not primary_disabled else "#A9B1A7", fg="#FFFDF8",
            activebackground=GUI_INK_2, activeforeground="#FFFDF8",
            disabledforeground="#E8E2D5", relief="flat", bd=0, padx=24, pady=10,
            font=(self.ui_font, 10, "bold"), cursor="hand2" if not primary_disabled else "",
            state="disabled" if primary_disabled else "normal")
        self._primary.pack(side="left")

    def _clear_footer(self):
        for child in list(self.footer.winfo_children()):
            child.destroy()
        self._primary = None
        self._secondary = None
        self._hint_label = None

    # ------------------------------------------------------------ choosing
    def _pick_folder(self):
        from tkinter import filedialog, messagebox
        initial = self.target or str(Path.home())
        chosen = filedialog.askdirectory(
            parent=self.root, title="选择旧版“图片转 SMILES”程序文件夹（含 scripts、venv 的那一层）",
            initialdir=initial, mustexist=True)
        if not chosen:
            return
        path = Path(os.path.abspath(chosen))
        if _norm(path) == _norm(SOURCE_ROOT):
            messagebox.showwarning(
                "这是安装包文件夹",
                "当前文件夹是新版安装包，不是旧版程序目录。\n请选择旧版所在文件夹（里面应有 scripts 和 venv）。",
                parent=self.root)
            return
        if not _is_install(path):
            messagebox.showwarning(
                "不是安装目录",
                "这个文件夹里没有找到 scripts\\app.py 和 venv。\n"
                "请选择旧版程序的根目录（例如 …\\图片转smails码 或 …\\image-to-smiles-main）。",
                parent=self.root)
            return
        version = read_version(path)
        new_item = {
            "root": str(path), "version": version, "active": False,
            "via": ["手动选择"], "has_venv": (path / "venv" / "Scripts" / "python.exe").is_file(),
            "is_source": False,
        }
        installs = [i for i in self.installs if _norm(i["root"]) != _norm(path)]
        installs.append(new_item)
        self.target_var.set(str(path))
        self._show_choose(installs, preferred=str(path))

    # ------------------------------------------------------------ running
    def _ensure_not_running(self):
        from tkinter import messagebox
        while True:
            running = running_processes_for(self.target)
            if not running:
                return True
            pids = "、".join(str(p) for p, _ in running[:3])
            msg = (
                "检测到旧版还在运行（进程 PID %s）。\n\n"
                "请先退出旧版，再继续更新：\n"
                "• 新版：右键任务栏右下角的托盘图标 → “退出”（关闭窗口只是隐藏，不算退出）\n"
                "• 旧版：关闭它的黑色命令行窗口和浏览器页面\n\n"
                "退出后点“重试”。" % pids)
            if not messagebox.askretrycancel("请先退出旧版", msg, parent=self.root):
                return False

    def _start_update(self):
        from tkinter import messagebox
        if self._busy:
            return
        target = self.target or self.target_var.get()
        if not target:
            messagebox.showinfo("请选择旧版", "请先选择要更新的旧版程序文件夹。", parent=self.root)
            return
        if _norm(target) == _norm(SOURCE_ROOT):
            messagebox.showwarning(
                "请在安装包中运行",
                "当前窗口就是从新版安装包启动的；要更新的是旧版目录。\n"
                "如果只是想修复当前安装，请把新版解压到其他文件夹后再运行升级工具。",
                parent=self.root)
            return
        if not _is_install(target):
            messagebox.showerror("目录无效", "所选文件夹不是有效的旧版安装目录。", parent=self.root)
            return
        if not self._ensure_not_running():
            return
        self.target = target
        self._busy = True
        self._result = None
        self._last_error = None
        self._show_progress()
        log_path = make_log_path()
        self._log_path = log_path
        try:
            self._log_file = open(log_path, "w", encoding="utf-8", buffering=1)
        except OSError:
            self._log_file = None

        def log(line):
            text = str(line).rstrip("\r\n")
            if not text:
                return
            self._queue.put(("log", text))
            try:
                if self._log_file:
                    self._log_file.write(text + "\n")
            except OSError:
                pass

        def work():
            try:
                result = update_install(target, log=log)
                self._queue.put(("done", result))
            except UpgradeError as exc:
                self._queue.put(("error", exc))
            except Exception as exc:
                tb = traceback.format_exc()
                self._queue.put(("error", UpgradeError(
                    "更新出现未预期错误：%s\n%s" % (exc, tb), stage="unexpected")))

        log("=== 图片转 SMILES 一键更新 %s ===" % datetime.now().isoformat(timespec="seconds"))
        log("安装包：%s" % SOURCE_ROOT)
        log("目标：%s" % target)
        self._worker = threading.Thread(target=work, daemon=True)
        self._worker.start()

    def _show_progress(self):
        tk = self.tk
        self._clear()
        card = tk.Frame(self.body, bg=GUI_CARD, highlightbackground=GUI_LINE,
                        highlightthickness=1)
        card.pack(fill="both", expand=True)
        inner = tk.Frame(card, bg=GUI_CARD)
        inner.pack(fill="both", expand=True, padx=28, pady=22)
        tk.Label(inner, text="正在更新…", bg=GUI_CARD, fg=GUI_INK,
                 font=(self.display_font, 17, "bold")).pack(anchor="w")
        self._progress_status = tk.Label(
            inner, text="备份旧版 → 覆盖程序文件 → 复用虚拟环境补依赖 → 更新快捷方式",
            bg=GUI_CARD, fg=GUI_MUTED, font=(self.ui_font, 10),
            justify="left", wraplength=740)
        self._progress_status.pack(anchor="w", pady=(6, 0))
        try:
            from tkinter import ttk
            style = ttk.Style(self.root)
            style.theme_use("clam")
            style.configure("Upd.Horizontal.TProgressbar", troughcolor=GUI_LINE,
                            background=GUI_INK_2, lightcolor=GUI_INK_2,
                            darkcolor=GUI_INK_2, bordercolor=GUI_BG, thickness=7)
            self._progress = ttk.Progressbar(inner, mode="indeterminate",
                                             style="Upd.Horizontal.TProgressbar")
            self._progress.pack(fill="x", pady=(12, 4))
            self._progress.start(12)
        except Exception:
            self._progress = None
        self._make_log(inner)
        self._clear_footer()
        tk.Label(self.footer, text="请勿关闭窗口或断电；首次更新可能需要几分钟，日志会实时显示。",
                 bg=GUI_BG, fg=GUI_MUTED, font=(self.ui_font, 9)).pack(side="left")

    def _show_done(self, result):
        tk = self.tk
        self._clear()
        old = result.get("old_version", "?")
        new = result.get("new_version", NEW_VERSION)
        target = result.get("target", "")
        backup = result.get("backup_zip", "")
        warnings = result.get("warnings") or []
        card = tk.Frame(self.body, bg=GUI_CARD, highlightbackground=GUI_LINE,
                        highlightthickness=1)
        card.pack(fill="both", expand=True)
        inner = tk.Frame(card, bg=GUI_CARD)
        inner.pack(fill="both", expand=True, padx=30, pady=24)
        tk.Label(inner, text="✓ 更新完成", bg=GUI_CARD, fg=GUI_OK,
                 font=(self.display_font, 19, "bold")).pack(anchor="w")
        tk.Label(inner, text="v%s  →  v%s" % (old, new), bg=GUI_CARD, fg=GUI_INK,
                 font=(self.ui_font, 13, "bold")).pack(anchor="w", pady=(8, 0))
        info = tk.Frame(inner, bg=GUI_CARD)
        info.pack(fill="x", pady=(14, 0))
        self._info_row(info, "安装位置", target)
        self._info_row(info, "旧版备份", backup)
        if self._log_path:
            self._info_row(info, "更新日志", str(self._log_path))
        if warnings:
            for w in warnings:
                tk.Label(inner, text="⚠ " + w, bg=GUI_CARD, fg=GUI_WARN,
                         font=(self.ui_font, 9), justify="left", wraplength=760).pack(
                    anchor="w", pady=(8, 0))
        note = tk.Frame(inner, bg="#F3EDDF")
        note.pack(fill="x", pady=(16, 0))
        tk.Label(
            note,
            text="提示：你刚才解压的这个“新版安装包”文件夹只是安装包，现在可以放心删除。\n"
                 "以后更新也一样：下载新版 → 解压 → 双击“图片转SMILES.bat” → 在向导里点升级，不用手动复制文件。",
            bg="#F3EDDF", fg=GUI_INK_2, font=(self.ui_font, 9),
            justify="left", wraplength=740).pack(anchor="w", padx=14, pady=10)

        self._clear_footer()
        right = tk.Frame(self.footer, bg=GUI_BG)
        right.pack(side="right")
        tk.Button(right, text="关闭", command=self._on_close, bg=GUI_CARD, fg=GUI_INK,
                  activebackground="#EFE8DA", relief="solid", bd=1, padx=16, pady=9,
                  font=(self.ui_font, 10), cursor="hand2").pack(side="left", padx=(0, 10))
        tk.Button(right, text="再启动一次新版", command=self._launch_clicked,
                  bg=GUI_CARD, fg=GUI_INK, activebackground="#EFE8DA", relief="solid", bd=1,
                  padx=16, pady=9, font=(self.ui_font, 10), cursor="hand2").pack(side="left", padx=(0, 10))
        tk.Button(right, text="打开安装文件夹", command=self._open_target,
                  bg=GUI_CARD, fg=GUI_INK, activebackground="#EFE8DA", relief="solid", bd=1,
                  padx=16, pady=9, font=(self.ui_font, 10), cursor="hand2").pack(side="left", padx=(0, 10))
        self._primary = tk.Button(right, text="启动新版", command=self._launch_clicked,
                                  bg=GUI_INK, fg="#FFFDF8", activebackground=GUI_INK_2,
                                  relief="flat", bd=0, padx=22, pady=10,
                                  font=(self.ui_font, 10, "bold"), cursor="hand2")
        self._primary.pack(side="left")
        left = tk.Frame(self.footer, bg=GUI_BG)
        left.pack(side="left")
        self._launch_check = tk.Checkbutton(
            left, text="更新完成后自动启动新版", variable=self.launch_var,
            bg=GUI_BG, fg=GUI_INK, activebackground=GUI_BG, activeforeground=GUI_INK,
            selectcolor=GUI_CARD, font=(self.ui_font, 9), bd=0, highlightthickness=0)
        self._launch_check.pack(side="left")

        if self.launch_var.get():
            self.root.after(350, self._auto_launch_once)
        self._auto_launched = False

    def _auto_launch_once(self):
        if self._auto_launched or not self.launch_var.get():
            return
        self._auto_launched = True
        self._launch_clicked(silent=True)

    def _info_row(self, parent, label, value):
        tk = self.tk
        row = tk.Frame(parent, bg=GUI_CARD)
        row.pack(fill="x", pady=3)
        tk.Label(row, text=label, bg=GUI_CARD, fg=GUI_MUTED, width=10, anchor="nw",
                 font=(self.ui_font, 9), justify="left").pack(side="left")
        tk.Label(row, text=value, bg=GUI_CARD, fg=GUI_INK_2, font=(self.ui_font, 9),
                 anchor="w", justify="left", wraplength=650).pack(side="left", fill="x", expand=True)

    def _launch_clicked(self, silent=False):
        from tkinter import messagebox
        if not self._result:
            return
        target = self._result.get("target", "")
        try:
            launch_app(target)
            if not silent:
                messagebox.showinfo("已启动", "新版已启动；窗口可能需要几秒钟出现。", parent=self.root)
        except Exception as exc:
            if not silent:
                messagebox.showerror("启动失败", "自动启动失败：%s\n请双击桌面快捷方式，或 scripts\\启动图片转SMILES.bat。" % exc,
                                     parent=self.root)

    def _open_target(self):
        target = ""
        if self._result:
            target = self._result.get("target", "")
        elif self.target:
            target = self.target
        if target and Path(target).is_dir() and IS_WIN:
            try:
                os.startfile(str(target))
            except Exception:
                pass

    def _show_error(self, exc):
        tk = self.tk
        from tkinter import messagebox
        self._clear()
        card = tk.Frame(self.body, bg=GUI_CARD, highlightbackground=GUI_LINE,
                        highlightthickness=1)
        card.pack(fill="both", expand=True)
        inner = tk.Frame(card, bg=GUI_CARD)
        inner.pack(fill="both", expand=True, padx=28, pady=22)
        tk.Label(inner, text="更新未完成", bg=GUI_CARD, fg=GUI_ERR,
                 font=(self.display_font, 18, "bold")).pack(anchor="w")
        tk.Label(inner, text=exc.message, bg=GUI_CARD, fg=GUI_INK, font=(self.ui_font, 10),
                 justify="left", wraplength=760).pack(anchor="w", pady=(10, 0))
        if exc.backup_zip:
            tk.Label(inner, text="旧版备份：" + exc.backup_zip, bg=GUI_CARD, fg=GUI_MUTED,
                     font=(self.ui_font, 9), justify="left", wraplength=760).pack(anchor="w", pady=(10, 0))
        if self._log_path:
            tk.Label(inner, text="更新日志：" + str(self._log_path), bg=GUI_CARD, fg=GUI_MUTED,
                     font=(self.ui_font, 9), justify="left", wraplength=760).pack(anchor="w", pady=(4, 0))
        if exc.rolled_back:
            tk.Label(inner, text="程序文件已自动恢复到更新前状态；请退出旧版后重试。",
                     bg=GUI_CARD, fg=GUI_WARN, font=(self.ui_font, 9),
                     justify="left", wraplength=760).pack(anchor="w", pady=(10, 0))
        self._last_error = exc
        self._clear_footer()
        right = tk.Frame(self.footer, bg=GUI_BG)
        right.pack(side="right")
        tk.Button(right, text="关闭", command=self._on_close, bg=GUI_CARD, fg=GUI_INK,
                  activebackground="#EFE8DA", relief="solid", bd=1, padx=16, pady=9,
                  font=(self.ui_font, 10), cursor="hand2").pack(side="left", padx=(0, 10))
        if exc.backup_zip and not exc.rolled_back:
            tk.Button(right, text="恢复备份", command=self._rollback_clicked,
                      bg=GUI_CARD, fg=GUI_ERR, activebackground="#EFE8DA", relief="solid", bd=1,
                      padx=16, pady=9, font=(self.ui_font, 10), cursor="hand2").pack(side="left", padx=(0, 10))
        tk.Button(right, text="重新检测并重试", command=self._retry_scan,
                  bg=GUI_INK, fg="#FFFDF8", activebackground=GUI_INK_2,
                  relief="flat", bd=0, padx=22, pady=10,
                  font=(self.ui_font, 10, "bold"), cursor="hand2").pack(side="left")
        tk.Label(self.footer, text="失败不会丢失数据；旧版程序与 data/ 已有备份，可随时恢复。",
                 bg=GUI_BG, fg=GUI_MUTED, font=(self.ui_font, 9)).pack(side="left")

    def _retry_scan(self):
        self._busy = False
        self.target = None
        self._show_scanning()
        self._begin_scan()

    def _rollback_clicked(self):
        from tkinter import messagebox
        if self._busy or not self._last_error or not self._last_error.backup_zip:
            return
        if not messagebox.askyesno(
                "恢复备份",
                "将把旧版程序文件恢复到更新前状态（保留 venv 和模型）。\n\n备份：%s\n\n继续吗？"
                % self._last_error.backup_zip, parent=self.root):
            return
        self._busy = True
        self._clear()
        tk = self.tk
        card = tk.Frame(self.body, bg=GUI_CARD, highlightbackground=GUI_LINE,
                        highlightthickness=1)
        card.pack(fill="both", expand=True)
        inner = tk.Frame(card, bg=GUI_CARD)
        inner.pack(fill="both", expand=True, padx=28, pady=22)
        tk.Label(inner, text="正在恢复旧版程序文件…", bg=GUI_CARD, fg=GUI_INK,
                 font=(self.display_font, 16, "bold")).pack(anchor="w")
        self._make_log(inner)
        self._clear_footer()
        backup = self._last_error.backup_zip
        target = self.target

        def work():
            try:
                restore_backup(backup, target, log=lambda s: self._queue.put(("log", s)))
                self._queue.put(("rollback_done", backup))
            except Exception as exc:
                self._queue.put(("rollback_error", str(exc)))

        threading.Thread(target=work, daemon=True).start()

    # ---------------------------------------------------------- queue / close
    def _poll_queue(self):
        try:
            while True:
                kind, data = self._queue.get_nowait()
                if kind == "scan":
                    self._scanning = False
                    self._show_choose(data)
                elif kind == "log":
                    self._append_log(data)
                elif kind == "done":
                    self._busy = False
                    self._result = data
                    if self._log_file:
                        try:
                            self._log_file.close()
                        except OSError:
                            pass
                        self._log_file = None
                    self._show_done(data)
                elif kind == "error":
                    self._busy = False
                    self._show_error(data)
                elif kind == "rollback_done":
                    self._busy = False
                    self._last_error = None
                    from tkinter import messagebox
                    messagebox.showinfo(
                        "已恢复",
                        "旧版程序文件已恢复。\n\n可以关闭本窗口，启动旧版；或重新运行升级工具重试。",
                        parent=self.root)
                    self._retry_scan()
                elif kind == "rollback_error":
                    self._busy = False
                    from tkinter import messagebox
                    messagebox.showerror(
                        "恢复失败",
                        "恢复备份失败：%s\n请手动把备份 zip 解压到旧版目录。" % data,
                        parent=self.root)
                    self._retry_scan()
        except queue.Empty:
            pass
        self.root.after(80, self._poll_queue)

    def _on_close(self):
        from tkinter import messagebox
        if self._busy:
            messagebox.showinfo("更新进行中", "更新尚未结束，请等待完成或失败后再关闭窗口。", parent=self.root)
            return
        try:
            if self._log_file:
                self._log_file.close()
        except OSError:
            pass
        self.root.destroy()

    def run(self):
        self.root.mainloop()
        return 0


def run_gui():
    win = UpgradeWindow()
    return win.run()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def _print_log(line):
    print(line, flush=True)


def _cli_update(target, *, no_launch=False, no_shortcut=False, dry_run=False):
    target = Path(os.path.abspath(target))
    print("目标：%s" % target)
    print("版本：%s → %s" % (read_version(target), NEW_VERSION))
    if not _is_install(target):
        print("错误：不是有效的安装目录。")
        return 1
    if dry_run:
        running = running_processes_for(target)
        backup_mb = sum(p.stat().st_size for p, _ in _backup_files(target)) / (1024 * 1024)
        plan = copy_source_plan(SOURCE_ROOT)
        print("运行中：%s" % (", ".join("%d" % pid for pid, _ in running) or "无"))
        print("将备份约 %.1f MB（%d 个文件）" % (backup_mb, len(list(_backup_files(target)))))
        print("将覆盖 %d 个文件" % len(plan))
        return 0
    log_path = make_log_path()
    print("日志：%s" % log_path, flush=True)

    def log(line):
        print(line, flush=True)
        try:
            with open(log_path, "a", encoding="utf-8") as f:
                f.write(str(line) + "\n")
        except OSError:
            pass

    try:
        result = update_install(target, log=log, update_shortcut_flag=not no_shortcut)
    except UpgradeError as exc:
        print("\n更新失败：%s" % exc.message, flush=True)
        if exc.backup_zip:
            print("备份：%s" % exc.backup_zip, flush=True)
            if not exc.rolled_back:
                print("可执行回滚：python scripts/upgrade_app.py --rollback \"%s\" --target \"%s\""
                      % (exc.backup_zip, target), flush=True)
        return 1
    if not no_launch:
        try:
            launch_app(target)
            print("已启动新版。", flush=True)
        except Exception as exc:
            print("提示：自动启动失败（%s）；可双击桌面快捷方式。" % exc, flush=True)
    print("更新完成：v%s → v%s" % (result["old_version"], result["new_version"]))
    print("备份：%s" % result["backup_zip"])
    return 0


def _cli_rollback(zip_path, target):
    target = Path(os.path.abspath(target))
    if not _is_install(target):
        print("错误：不是有效的安装目录：%s" % target)
        return 1
    try:
        n = restore_backup(zip_path, target, log=print)
    except Exception as exc:
        print("恢复失败：%s" % exc)
        return 1
    print("已恢复 %d 个文件。" % n)
    return 0


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass
    p = argparse.ArgumentParser(description="图片转 SMILES 一键更新工具")
    p.add_argument("--list", action="store_true", help="列出检测到的安装（JSON）后退出")
    p.add_argument("--target", help="要更新的旧版安装目录（给出即走命令行模式）")
    p.add_argument("--no-launch", action="store_true", help="更新完成后不自动启动")
    p.add_argument("--no-shortcut", action="store_true", help="不更新桌面快捷方式")
    p.add_argument("--dry-run", action="store_true", help="只显示将执行的操作，不写文件")
    p.add_argument("--rollback", metavar="BACKUP_ZIP", help="用备份 zip 恢复目标目录")
    p.add_argument("--gui", action="store_true", help="打开图形界面（默认无 --target 时）")
    args = p.parse_args(argv)
    if args.rollback:
        if not args.target:
            p.error("--rollback 需要同时给出 --target")
        return _cli_rollback(args.rollback, args.target)
    if args.list:
        installs = discover_installs()
        for item in installs:
            item["running"] = [pid for pid, _ in running_processes_for(item["root"])]
        print(json.dumps(installs, ensure_ascii=False, indent=2))
        return 0
    if args.target and not args.gui:
        return _cli_update(args.target, no_launch=args.no_launch,
                           no_shortcut=args.no_shortcut, dry_run=args.dry_run)
    try:
        return run_gui()
    except Exception:
        traceback.print_exc()
        try:
            from tkinter import messagebox
            messagebox.showerror("更新工具出错", traceback.format_exc()[-1500:])
        except Exception:
            pass
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
