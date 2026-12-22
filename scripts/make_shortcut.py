#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Create desktop / start-menu shortcuts for Image-to-SMILES."""

import argparse
import base64
import os
import platform
import subprocess
import sys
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


def _win_shortcut(target, args, folder, link_name, icon, description):
    ps = r"""
$ErrorActionPreference = 'Stop'
$wsh = New-Object -ComObject WScript.Shell
$folder = [Environment]::GetFolderPath($env:IOSM_FOLDER)
$lnk = Join-Path $folder $env:IOSM_LINK_NAME
$sc = $wsh.CreateShortcut($lnk)
$sc.TargetPath = $env:IOSM_TARGET
$sc.Arguments = $env:IOSM_ARGS
$sc.WorkingDirectory = $env:IOSM_WORKDIR
if ($env:IOSM_ICON) { $sc.IconLocation = $env:IOSM_ICON }
$sc.Description = $env:IOSM_DESCRIPTION
$sc.Save()
Write-Output $lnk
"""
    env = os.environ.copy()
    env.update({
        "IOSM_FOLDER": folder,
        "IOSM_LINK_NAME": link_name,
        "IOSM_TARGET": str(target),
        "IOSM_ARGS": args,
        "IOSM_WORKDIR": str(ROOT),
        "IOSM_ICON": str(icon) if icon else "",
        "IOSM_DESCRIPTION": description,
    })
    encoded = base64.b64encode(ps.encode("utf-16-le")).decode("ascii")
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
         "-EncodedCommand", encoded],
        env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=60,
    )
    if result.returncode != 0:
        raise RuntimeError((result.stderr or result.stdout).strip() or "PowerShell shortcut failed")
    return result.stdout.strip()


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
