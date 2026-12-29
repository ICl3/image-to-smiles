#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Refuse to build a second full installation from a freshly extracted zip.

The installer entry points (the single root launcher ``图片转SMILES.bat`` ->
setup_gui.py, and ``scripts/setup.bat`` directly) call this guard before
creating a new ``venv``.  If
another installation already exists and the current folder is not the active
one, installation is stopped and the user is pointed at the existing install
or the in-place updater instead of silently downloading/building another
~3 GB copy.

The guard is also usable as a small CLI (called from setup.bat)::

    python scripts/setup_guard.py

Exit codes: 0 = proceed; 3 = blocked because another installation exists.

``setup.bat --allow-new`` (or ``IOSM_SETUP_ALLOW_NEW=1``) is the deliberate
escape hatch for advanced users who really want a second independent copy.
"""

import os
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parent


def _reconfigure_stdout():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass


def _has_venv(root):
    root = Path(root)
    return (
        (root / "venv" / "Scripts" / "python.exe").is_file()
        or (root / "venv" / "bin" / "python").is_file()
    )


def inspect(root=None, *, allow_new=False):
    """Inspect whether *root* is a fresh extraction next to an existing install.

    Returns a dict with:
      blocked  -- True when installation into *root* should be stopped
      others   -- existing installs found elsewhere (active/newest first)
      current  -- discovery record for *root* itself, if it looks like an app dir
      has_venv -- whether *root* already has an environment
      error    -- non-fatal discovery error text (empty when fine)
    """
    root = Path(root or ROOT)
    info = {
        "blocked": False,
        "others": [],
        "current": None,
        "has_venv": _has_venv(root),
        "error": "",
        "allow_new": bool(allow_new),
    }
    if allow_new:
        return info
    try:
        if str(SCRIPTS) not in sys.path:
            sys.path.insert(0, str(SCRIPTS))
        import upgrade_app

        all_installs = upgrade_app.discover_installs(include_source=True)
    except Exception as exc:  # never block installation because discovery failed
        info["error"] = "检测已有安装失败：%s" % exc
        return info

    current = next((x for x in all_installs if x.get("is_source")), None)
    others = [x for x in all_installs if not x.get("is_source")]
    active_current = bool(current and current.get("active"))
    if current is None:
        # SOURCE_ROOT is not an app dir (unusual); treat as fresh extraction.
        active_current = False
    if info["has_venv"]:
        # A complete/partial install in this folder: only stop it when another
        # install is actively referenced by a shortcut / auto-start entry.
        blocked = bool(others) and not active_current and any(o.get("active") for o in others)
    else:
        # Freshly extracted package: any existing install means "do not build
        # a second environment here" unless this folder itself is the active one.
        blocked = bool(others) and not active_current
    info.update(blocked=blocked, others=others, current=current)
    return info


def _print_block_message(info):
    import upgrade_app

    target = info["others"][0]
    src_version = upgrade_app.read_version(ROOT)
    tgt_version = target.get("version") or "未知版本"
    target_root = target.get("root") or ""
    newer_src = upgrade_app._ver_key(src_version) > upgrade_app._ver_key(tgt_version)
    active_word = "当前使用" if target.get("active") else "本机检测到"
    more = len(info["others"]) - 1
    print("")
    print("=" * 64)
    print("  [ERROR] 检测到本机已经安装图片转 SMILES，停止重复安装。")
    print("=" * 64)
    print("  已安装版本：v%s（%s）" % (tgt_version, active_word))
    print("  安装位置  ：%s" % target_root)
    print("  当前解压包：v%s%s" % (src_version, "（该文件夹已有运行环境）" if info.get("has_venv") else ""))
    if more > 0:
        print("  另有 %d 套其他安装；默认处理上面这套当前使用的版本。" % more)
    print("")
    if info.get("has_venv"):
        print("  这个文件夹虽然有一套运行环境，但它不是桌面快捷方式当前使用的那一套。")
        print("  再在这里安装/重建可能多占约 3 GB，并可能覆盖桌面快捷方式。")
    else:
        print("  当前文件夹没有运行环境（刚解压出来的安装包），如果再装一遍，")
        print("  会在本文件夹再建一套约 3 GB 的 venv + 模型，并可能覆盖桌面快捷方式。")
    print("")
    print("  请关闭本窗口，然后任选一种：")
    if newer_src:
        print("    1) 双击解压包里的“图片转SMILES.bat”，在向导里点“升级已安装版本”；")
        print("    2) 只想先用旧版：在同一向导里点“打开已安装版本”。")
    else:
        print("    1) 双击解压包里的“图片转SMILES.bat”，在向导里点“打开已安装版本”；")
        print("    2) 要覆盖修复：在同一向导里点“覆盖/修复已安装版本”。")
    print("")
    print("  确实要保留两套独立安装（例如专门做测试）时，请打开命令行运行：")
    print("      scripts\\setup.bat --allow-new")
    print("")


def main(argv=None):
    _reconfigure_stdout()
    argv = list(sys.argv[1:] if argv is None else argv)
    allow_new = "--allow-new" in argv or os.environ.get("IOSM_SETUP_ALLOW_NEW") == "1"
    info = inspect(ROOT, allow_new=allow_new)
    if info.get("error"):
        print("[WARN] %s（跳过重复安装检查）" % info["error"], file=sys.stderr)
        return 0
    if not info.get("blocked"):
        return 0
    _print_block_message(info)
    return 3


if __name__ == "__main__":
    raise SystemExit(main())
