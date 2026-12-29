#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Create desktop / start-menu shortcuts for Image-to-SMILES.

Windows shortcuts (.lnk) are written directly through the Shell Link COM
interfaces (ctypes) instead of spawning PowerShell with an encoded command.
That keeps the installer quiet for antivirus products and avoids any base64 /
``-EncodedCommand`` / ``ExecutionPolicy Bypass`` pattern in the shipped code.
"""

import argparse
import os
import platform
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = Path(__file__).resolve().parent
ICON_ICO = SCRIPTS / "static" / "app-icon.ico"
ICON_PNG = SCRIPTS / "static" / "app-icon.png"


def _venv_python(windowed=False):
    if os.name == "nt":
        name = "pythonw.exe" if windowed else "python.exe"
        return ROOT / "venv" / "Scripts" / name
    return ROOT / "venv" / "bin" / "python"


# ---------------------------------------------------------------------------
# Windows .lnk writer (no PowerShell, no external dependencies)
# ---------------------------------------------------------------------------
if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    _ole32 = ctypes.windll.ole32
    _shell32 = ctypes.windll.shell32
    _HRESULT = ctypes.c_long

    class _GUID(ctypes.Structure):
        _fields_ = [("data", ctypes.c_ubyte * 16)]

    def _guid(text):
        g = _GUID()
        ctypes.memmove(ctypes.byref(g), uuid.UUID(text).bytes_le, 16)
        return g

    _CLSID_SHELL_LINK = _guid("00021401-0000-0000-C000-000000000046")
    _IID_ISHELL_LINK_W = _guid("000214F9-0000-0000-C000-000000000046")
    _IID_IPERSIST_FILE = _guid("0000010b-0000-0000-C000-000000000046")

    def _vtable(ptr, index, *argtypes):
        table = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        return ctypes.WINFUNCTYPE(_HRESULT, ctypes.c_void_p, *argtypes)(table[index])

    def _release(ptr):
        try:
            _vtable(ptr, 2, ctypes.c_void_p)(ptr)
        except Exception:
            pass

    def _known_folder(csidl):
        """Resolve a real Windows known folder (handles OneDrive-redirected Desktop)."""
        buf = ctypes.create_unicode_buffer(260)
        # SHGetFolderPathW(NULL, csidl, NULL, SHGFP_TYPE_CURRENT=0, path)
        _shell32.SHGetFolderPathW.argtypes = [
            wintypes.HWND, ctypes.c_int, wintypes.HANDLE, wintypes.DWORD,
            wintypes.LPWSTR,
        ]
        _shell32.SHGetFolderPathW.restype = _HRESULT
        hr = _shell32.SHGetFolderPathW(None, csidl, None, 0, buf)
        if hr == 0 and buf.value:
            return Path(buf.value)
        return None

    def _win_shortcut_path(folder, link_name):
        if not link_name.lower().endswith(".lnk"):
            link_name += ".lnk"
        if folder == "Desktop":
            base = _known_folder(0x10) or (Path.home() / "Desktop")  # CSIDL_DESKTOPDIRECTORY
        elif folder == "Programs":
            base = _known_folder(0x02) or (Path.home() / "AppData" / "Roaming" / "Microsoft" / "Windows" / "Start Menu" / "Programs")  # CSIDL_PROGRAMS
        else:
            base = Path(folder)
        base.mkdir(parents=True, exist_ok=True)
        return base / link_name

    def _win_shortcut(target, args, folder, link_name, icon, description):
        link = _win_shortcut_path(folder, link_name)
        init_hr = _ole32.CoInitializeEx(None, 0x2)  # COINIT_APARTMENTTHREADED
        link_ptr = ctypes.c_void_p()
        persist_ptr = ctypes.c_void_p()
        try:
            hr = _ole32.CoCreateInstance(
                ctypes.byref(_CLSID_SHELL_LINK), None, 1,  # CLSCTX_INPROC_SERVER
                ctypes.byref(_IID_ISHELL_LINK_W), ctypes.byref(link_ptr),
            )
            if hr < 0 or not link_ptr.value:
                raise RuntimeError("CoCreateInstance(ShellLink) failed: 0x%08X" % (hr & 0xFFFFFFFF))
            # IShellLinkW vtable: SetDescription=7, SetWorkingDirectory=9,
            # SetArguments=11, SetIconLocation=17, SetPath=20.
            _vtable(link_ptr, 20, wintypes.LPCWSTR, ctypes.c_int)(link_ptr, str(target), 0)
            _vtable(link_ptr, 11, wintypes.LPCWSTR)(link_ptr, args or "")
            _vtable(link_ptr, 9, wintypes.LPCWSTR)(link_ptr, str(ROOT))
            _vtable(link_ptr, 7, wintypes.LPCWSTR)(link_ptr, description or "")
            if icon:
                _vtable(link_ptr, 17, wintypes.LPCWSTR, ctypes.c_int)(link_ptr, str(icon), 0)
            hr = _vtable(link_ptr, 0, ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p))(
                link_ptr, ctypes.byref(_IID_IPERSIST_FILE), ctypes.byref(persist_ptr)
            )
            if hr < 0 or not persist_ptr.value:
                raise RuntimeError("QueryInterface(IPersistFile) failed: 0x%08X" % (hr & 0xFFFFFFFF))
            hr = _vtable(persist_ptr, 6, wintypes.LPCWSTR, wintypes.BOOL)(persist_ptr, str(link), 1)
            if hr < 0:
                raise RuntimeError("IPersistFile.Save failed: 0x%08X" % (hr & 0xFFFFFFFF))
        finally:
            if persist_ptr.value:
                _release(persist_ptr)
            if link_ptr.value:
                _release(link_ptr)
            try:
                if init_hr in (0, 1):
                    _ole32.CoUninitialize()
            except Exception:
                pass
        return str(link)


    def read_windows_shortcut(path):
        """Read target / arguments / working dir out of an existing .lnk.

        Used by the one-click updater to find where the app is installed.
        Returns a dict or None; never raises for a missing/invalid shortcut.
        """
        link = Path(path)
        if not link.is_file():
            return None
        init_hr = _ole32.CoInitializeEx(None, 0x2)
        link_ptr = ctypes.c_void_p()
        persist_ptr = ctypes.c_void_p()
        try:
            hr = _ole32.CoCreateInstance(
                ctypes.byref(_CLSID_SHELL_LINK), None, 1,
                ctypes.byref(_IID_ISHELL_LINK_W), ctypes.byref(link_ptr),
            )
            if hr < 0 or not link_ptr.value:
                return None
            hr = _vtable(link_ptr, 0, ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p))(
                link_ptr, ctypes.byref(_IID_IPERSIST_FILE), ctypes.byref(persist_ptr)
            )
            if hr < 0 or not persist_ptr.value:
                return None
            # IPersistFile::Load = vtable slot 5.
            hr = _vtable(persist_ptr, 5, wintypes.LPCWSTR, wintypes.DWORD)(
                persist_ptr, str(link), 0
            )
            if hr < 0:
                return None

            def _get(index, buf):
                try:
                    fn = _vtable(link_ptr, index, wintypes.LPWSTR, ctypes.c_int)
                    fn(link_ptr, buf, len(buf))
                except Exception:
                    pass
                return buf.value

            target_buf = ctypes.create_unicode_buffer(1024)
            args_buf = ctypes.create_unicode_buffer(4096)
            workdir_buf = ctypes.create_unicode_buffer(1024)
            # IShellLinkW: GetPath=3, GetWorkingDirectory=8, GetArguments=10.
            try:
                get_path = _vtable(
                    link_ptr, 3, wintypes.LPWSTR, ctypes.c_int,
                    ctypes.c_void_p, wintypes.DWORD,
                )
                get_path(link_ptr, target_buf, len(target_buf), None, 0)
            except Exception:
                pass
            _get(8, workdir_buf)
            _get(10, args_buf)
            return {
                "link": str(link),
                "target": target_buf.value,
                "args": args_buf.value,
                "workdir": workdir_buf.value,
            }
        finally:
            if persist_ptr.value:
                _release(persist_ptr)
            if link_ptr.value:
                _release(link_ptr)
            try:
                if init_hr in (0, 1):
                    _ole32.CoUninitialize()
            except Exception:
                pass


def read_shortcut(path):
    """Cross-platform facade: returns dict on Windows, None elsewhere."""
    if os.name != "nt":
        return None
    try:
        return read_windows_shortcut(path)
    except Exception:
        return None


def _make_windows(name, desktop_only, start_menu):
    target = _venv_python(windowed=True)
    if not target.exists():
        target = _venv_python(windowed=False)
    if not target.exists():
        raise FileNotFoundError("找不到 Python 虚拟环境，请先运行安装程序。")
    args = '"%s"' % (SCRIPTS / "desktop.py")
    icon = ICON_ICO if ICON_ICO.exists() else None
    description = "图片转 SMILES - 结构式识别、画板校对与导出"
    folders = []
    if not desktop_only:
        folders.append(("Desktop", name if name.endswith(".lnk") else name + ".lnk"))
    if start_menu:
        folders.append(("Programs", name if name.endswith(".lnk") else name + ".lnk"))
    made = []
    for folder, link_name in folders:
        path = _win_shortcut(
            target=target,
            args=args,
            folder=folder,
            link_name=link_name,
            icon=icon,
            description=description,
        )
        if path:
            made.append(path)
    return made


def _make_linux(name, desktop_only, start_menu):
    exe = _venv_python()
    cmd = (str(exe) if exe.exists() else "python3")
    entries = []
    if not desktop_only:
        entries.append(Path.home() / "Desktop")
    if start_menu:
        entries.append(Path.home() / ".local" / "share" / "applications")
    made = []
    for folder in entries:
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / (name if name.endswith(".desktop") else name + ".desktop")
        text = (
            "[Desktop Entry]\n"
            "Type=Application\n"
            "Name=图片转 SMILES\n"
            "Comment=结构式截图识别与导出\n"
            f"Exec=\"{cmd}\" \"{SCRIPTS / 'desktop.py'}\"\n"
            f"Path={ROOT}\n"
            f"Icon={ICON_PNG if ICON_PNG.exists() else 'image-to-smiles'}\n"
            "Terminal=false\n"
            "Categories=Education;Science;Chemistry;\n"
        )
        path.write_text(text, encoding="utf-8")
        try:
            path.chmod(0o755)
        except OSError:
            pass
        made.append(str(path))
    return made


def main():
    p = argparse.ArgumentParser(description="创建图片转 SMILES 快捷方式")
    p.add_argument("--no-desktop", action="store_true", help="不创建桌面快捷方式")
    p.add_argument("--start-menu", action="store_true", help="同时创建开始菜单快捷方式")
    p.add_argument("--name", default="", help="快捷方式名称")
    args = p.parse_args()
    name = args.name
    if not name:
        name = "图片转 SMILES.lnk" if os.name == "nt" else "image-to-smiles.desktop"
    try:
        if os.name == "nt":
            made = _make_windows(name, args.no_desktop, args.start_menu)
        elif platform.system() == "Linux":
            made = _make_linux(name, args.no_desktop, args.start_menu)
        else:
            raise RuntimeError("当前系统暂不支持自动创建快捷方式，请手动创建。")
    except Exception as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    for path in made:
        print(f"OK: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
