#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Graphical installer / first-run wizard for Image-to-SMILES (Windows).

Runs on the system Python (Tkinter only).  The actual installation is still
done by setup.bat (which reuses existing environments and downloads only what
is missing), while this window provides a GUI, progress feedback and a
shortcut creator.
"""

import os
import queue
import re
import subprocess
import sys
import threading
import traceback
from pathlib import Path
import tkinter as tk
import tkinter.font as tkfont
from tkinter import messagebox

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = Path(__file__).resolve().parent
try:
    APP_VERSION = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
except OSError:
    APP_VERSION = ""
VENV_PY = ROOT / "venv" / "Scripts" / "python.exe"
VENV_PYW = ROOT / "venv" / "Scripts" / "pythonw.exe"
ICON_ICO = SCRIPTS / "static" / "app-icon.ico"
ICON_PNG = SCRIPTS / "static" / "app-icon.png"

IS_WIN = os.name == "nt"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if IS_WIN else 0

# Palette matches the web UI.
BG = "#F6F1E6"
CARD = "#FFFDF8"
INK = "#1F352C"
INK_2 = "#2E4A3C"
MUTED = "#68736A"
LINE = "#D8D0BF"
ACCENT = "#C14E2E"
LOG_BG = "#14211B"
LOG_FG = "#E8E2D5"
OK_FG = "#8CC7A1"
WARN_FG = "#E6B45C"
ERR_FG = "#F08A73"


def _choose_font(families, preferred, named_fallback):
    for name in preferred:
        if name in families:
            return name
    return tkfont.nametofont(named_fallback).actual("family")


def _run_hidden(args, timeout=180):
    return subprocess.run(
        args,
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        creationflags=NO_WINDOW,
    )


def _version_key(text):
    nums = re.findall(r"\d+", str(text or ""))
    vals = [int(x) for x in nums[:3]]
    while len(vals) < 3:
        vals.append(0)
    return tuple(vals)


def _inspect_existing():
    """Return setup_guard.inspect(ROOT); never raises (install must still work)."""
    try:
        if str(SCRIPTS) not in sys.path:
            sys.path.insert(0, str(SCRIPTS))
        import setup_guard

        return setup_guard.inspect(ROOT)
    except Exception as exc:
        return {"blocked": False, "others": [], "current": None,
                "has_venv": False, "error": str(exc)}


class Installer(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("图片转 SMILES · 安装与启动")
        self.configure(bg=BG)
        self.geometry("920x680")
        self.minsize(860, 620)

        fams = set(tkfont.families())
        self.ui_font = _choose_font(
            fams,
            ["Microsoft YaHei UI", "Microsoft YaHei", "PingFang SC", "Noto Sans CJK SC",
             "WenQuanYi Micro Hei", "Segoe UI"],
            "TkDefaultFont",
        )
        self.display_font = _choose_font(
            fams,
            ["Source Han Serif SC", "Noto Serif CJK SC", "Songti SC", "SimSun",
             "Microsoft YaHei UI", "Georgia"],
            "TkDefaultFont",
        )
        self.mono_font = _choose_font(
            fams,
            ["Cascadia Mono", "Consolas", "Menlo", "DejaVu Sans Mono"],
            "TkFixedFont",
        )
        self._auto_done = False
        self._guard_target = None

        self.q = queue.Queue()
        self.installing = False
        self.env_ready = False
        self.webview_ok = False
        self.molscribe_ok = False
        self.proc = None
        self._icon_photo = None
        self._install_log = []

        self._build_ui()
        self._center_window()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(100, self._begin_check)

    # --------------------------------------------------------------- layout
    def _build_ui(self):
        try:
            if ICON_PNG.exists():
                self._icon_photo = tk.PhotoImage(file=str(ICON_PNG)).subsample(8)
            if ICON_ICO.exists():
                self.iconbitmap(str(ICON_ICO))
        except Exception:
            pass

        # ---- header band
        header = tk.Frame(self, bg=INK)
        header.pack(fill="x")
        header_inner = tk.Frame(header, bg=INK)
        header_inner.pack(fill="x", padx=30, pady=18)

        if self._icon_photo is not None:
            tk.Label(header_inner, image=self._icon_photo, bg=INK).pack(side="left", padx=(0, 16))
        head_text = tk.Frame(header_inner, bg=INK)
        head_text.pack(side="left", fill="y")
        tk.Label(head_text, text="图片转 SMILES", bg=INK, fg="#FFFDF8",
                 font=(self.display_font, 23, "bold")).pack(anchor="w")
        tk.Label(head_text, text="安装 / 启动 / 修复  ·  DECIMER + MolScribe + Ketcher",
                 bg=INK, fg="#C9D6CC", font=(self.ui_font, 9)).pack(anchor="w", pady=(3, 0))
        right_meta = tk.Frame(header_inner, bg=INK)
        right_meta.pack(side="right", anchor="e", pady=(12, 0))
        head_right = "本地识别 · 不联网也可用"
        if APP_VERSION:
            head_right = f"v{APP_VERSION}  ·  " + head_right
        tk.Label(right_meta, text=head_right, bg=INK, fg="#A9BDB0",
                 font=(self.mono_font, 9)).pack(anchor="e")
        tk.Label(right_meta, text="专业桌面版", bg=INK, fg="#6F8B7C",
                 font=(self.mono_font, 8)).pack(anchor="e", pady=(4, 0))

        # ---- status
        body = tk.Frame(self, bg=BG)
        body.pack(fill="both", expand=True, padx=30, pady=(18, 12))

        # step rail
        self.step_bar = tk.Frame(body, bg=BG)
        self.step_bar.pack(fill="x", pady=(0, 16))
        self._step_widgets = []
        step_names = ("01  检查环境", "02  安装 / 修复", "03  启动应用")
        for i, name in enumerate(step_names):
            if i:
                tk.Label(self.step_bar, text="→", bg=BG, fg="#A9B1A7",
                         font=(self.mono_font, 9)).pack(side="left", padx=12)
            num, title = name.split("  ", 1)
            wrap = tk.Frame(self.step_bar, bg=BG)
            wrap.pack(side="left")
            n = tk.Label(wrap, text=num, bg=BG, fg="#A9B1A7",
                         font=(self.mono_font, 9, "bold"))
            t = tk.Label(wrap, text=title, bg=BG, fg=MUTED,
                         font=(self.ui_font, 9))
            n.pack(side="left")
            t.pack(side="left", padx=(6, 0))
            self._step_widgets.append((n, t))

        self.status_title = tk.Label(body, text="正在检查本机环境…", bg=BG, fg=INK,
                                     font=(self.ui_font, 17, "bold"), anchor="w")
        self.status_title.pack(fill="x")
        self.status_detail = tk.Label(
            body, text="请稍候，正在检测是否已有可用的运行环境。",
            bg=BG, fg=MUTED, font=(self.ui_font, 10), anchor="w", justify="left",
            wraplength=840,
        )
        self.status_detail.pack(fill="x", pady=(6, 14))

        # ---- card / log area
        self.card_holder = tk.Frame(body, bg=BG)
        self.card_holder.pack(fill="both", expand=True)

        # info card
        self.info_wrap = tk.Frame(
            self.card_holder, bg=CARD, highlightbackground=LINE, highlightthickness=1
        )
        self.info_inner = tk.Frame(self.info_wrap, bg=CARD)
        self.info_inner.pack(fill="both", expand=True, padx=22, pady=18)
        self.info_title = tk.Label(self.info_inner, text="", bg=CARD, fg=INK,
                                   font=(self.ui_font, 12, "bold"), anchor="w")
        self.info_title.pack(fill="x")
        self.info_rows_frame = tk.Frame(self.info_inner, bg=CARD)
        self.info_rows_frame.pack(fill="x", pady=(10, 0))
        self.info_hint = tk.Label(self.info_inner, text="", bg=CARD, fg=MUTED,
                                  font=(self.ui_font, 9), anchor="w", justify="left",
                                  wraplength=790)
        self.info_hint.pack(fill="x", pady=(12, 0))
        self.info_wrap.pack(fill="both", expand=True)

        # log panel (only shown while installing / after a failure)
        self.log_wrap = tk.Frame(self.card_holder, bg=LOG_BG)
        log_head = tk.Frame(self.log_wrap, bg=LOG_BG)
        log_head.pack(fill="x", padx=16, pady=(12, 6))
        tk.Label(log_head, text="安装日志", bg=LOG_BG, fg="#A9BDB0",
                 font=(self.ui_font, 9, "bold")).pack(side="left")
        tk.Label(log_head, text="真实组件安装（已存在且可用的部分会自动跳过）", bg=LOG_BG,
                 fg="#6F8B7C", font=(self.ui_font, 8)).pack(side="right")

        log_body = tk.Frame(self.log_wrap, bg=LOG_BG)
        log_body.pack(fill="both", expand=True, padx=16, pady=(0, 14))
        self.log_text = tk.Text(
            log_body, wrap="word", height=14, bg=LOG_BG, fg=LOG_FG,
            insertbackground=LOG_FG, font=(self.mono_font, 9), relief="flat",
            bd=0, highlightthickness=0, state="disabled",
        )
        self.log_text.pack(side="left", fill="both", expand=True)
        log_scroll = tk.Scrollbar(log_body, command=self.log_text.yview, bg=LOG_BG,
                                  troughcolor=LOG_BG, activebackground=INK_2,
                                  highlightthickness=0, bd=0)
        log_scroll.pack(side="right", fill="y", padx=(8, 0))
        self.log_text.configure(yscrollcommand=log_scroll.set)
        self.log_text.tag_configure("ok", foreground=OK_FG)
        self.log_text.tag_configure("warn", foreground=WARN_FG)
        self.log_text.tag_configure("error", foreground=ERR_FG)
        self.log_text.tag_configure("muted", foreground="#91A396")

        self.progress_holder = tk.Frame(body, bg=BG)
        try:
            from tkinter import ttk
            style = ttk.Style(self)
            style.theme_use("clam")
            style.configure("Brand.Horizontal.TProgressbar", troughcolor=LINE,
                            background=INK_2, lightcolor=INK_2, darkcolor=INK_2,
                            bordercolor=BG, thickness=7)
            self.progress = ttk.Progressbar(self.progress_holder, mode="indeterminate",
                                            style="Brand.Horizontal.TProgressbar")
        except Exception:
            self.progress = None
        self.progress_holder.pack_forget()

        # ---- footer
        footer = tk.Frame(self, bg=BG)
        footer.pack(fill="x", padx=30, pady=(0, 18))
        self.shortcut_var = tk.BooleanVar(value=True)
        self.shortcut_check = tk.Checkbutton(
            footer, text="安装完成后在桌面创建快捷方式", variable=self.shortcut_var,
            bg=BG, fg=INK, activebackground=BG, activeforeground=INK,
            selectcolor=CARD, font=(self.ui_font, 9), bd=0, highlightthickness=0,
        )
        self.shortcut_check.pack(side="left")

        self.btn_box = tk.Frame(footer, bg=BG)
        self.btn_box.pack(side="right")
        self.repair_btn = tk.Button(
            self.btn_box, text="重新运行安装/修复", command=self._repair,
            bg=BG, fg=MUTED, activebackground=BG, activeforeground=ACCENT,
            relief="flat", bd=0, font=(self.ui_font, 9, "underline"), cursor="hand2",
        )
        self.secondary_btn = tk.Button(
            self.btn_box, text="创建桌面快捷方式", command=self._shortcut_clicked,
            bg=CARD, fg=INK, activebackground="#EFE8DA", activeforeground=INK,
            relief="solid", bd=1, padx=16, pady=8,
            font=(self.ui_font, 10), cursor="hand2",
        )
        self.primary_btn = tk.Button(
            self.btn_box, text="请稍候…", command=None, state="disabled",
            bg=INK, fg="#FFFDF8", activebackground=INK_2, activeforeground="#FFFDF8",
            disabledforeground="#C9D6CC", relief="flat", bd=0, padx=22, pady=9,
            font=(self.ui_font, 10, "bold"), cursor="hand2",
        )
        self.primary_btn.pack(side="right", padx=(0, 0))
        self.secondary_btn.pack(side="right", padx=(0, 10))
        self.repair_btn.pack(side="right", padx=(0, 12))
        self.close_btn = tk.Button(
            self.btn_box, text="退出", command=self._on_close,
            bg=BG, fg=MUTED, activebackground=BG, activeforeground=INK,
            relief="flat", bd=0, font=(self.ui_font, 9), cursor="hand2",
        )
        self.close_btn.pack(side="right", padx=(0, 12))

        self._show_checking()

    def _center_window(self):
        self.update_idletasks()
        w, h = 920, 680
        x = max(0, (self.winfo_screenwidth() - w) // 2)
        y = max(0, (self.winfo_screenheight() - h) // 2)
        self.geometry(f"{w}x{h}+{x}+{y}")

    def _set_step(self, active):
        for i, (n, t) in enumerate(self._step_widgets):
            if i == active:
                n.configure(fg=ACCENT)
                t.configure(fg=INK, font=(self.ui_font, 9, "bold"))
            elif i < active:
                n.configure(fg=INK_2)
                t.configure(fg=INK_2, font=(self.ui_font, 9))
            else:
                n.configure(fg="#A9B1A7")
                t.configure(fg=MUTED, font=(self.ui_font, 9))

    def _show_checking(self):
        self._set_step(0)
        self._hide_info_and_log()
        self.info_wrap.pack(fill="both", expand=True)
        self._set_info("正在准备安装向导…", [
            "正在检测本机已有的 Python、识别引擎与模型文件。",
            "已安装且可用的组件会被复用，不会重复下载。",
        ], "检测完成后会选择最合适的启动方式。")
        self.primary_btn.configure(text="请稍候…", state="disabled", command=None)
        self.secondary_btn.pack_forget()
        self.repair_btn.pack_forget()
        self.shortcut_check.pack_forget()

    # --------------------------------------------------------------- helpers
    def _hide_info_and_log(self):
        try:
            self.info_wrap.pack_forget()
        except Exception:
            pass
        try:
            self.log_wrap.pack_forget()
        except Exception:
            pass

    def _set_info(self, title, rows, hint=""):
        self.info_title.configure(text=title)
        for child in self.info_rows_frame.winfo_children():
            child.destroy()
        for row in rows:
            row_frame = tk.Frame(self.info_rows_frame, bg=CARD)
            row_frame.pack(fill="x", pady=3)
            tk.Label(row_frame, text="·", bg=CARD, fg=ACCENT, width=2,
                     font=(self.ui_font, 11, "bold")).pack(side="left", anchor="n")
            tk.Label(row_frame, text=row, bg=CARD, fg=INK, font=(self.ui_font, 10),
                     anchor="w", justify="left", wraplength=770).pack(
                side="left", fill="x", expand=True)
        self.info_hint.configure(text=hint)

    def _append_log(self, line):
        line = line.rstrip("\r\n")
        if not line:
            return
        self._install_log.append(line)
        if len(self._install_log) > 3000:
            self._install_log = self._install_log[-2500:]
            self.log_text.configure(state="normal")
            self.log_text.delete("1.0", "end")
            for keep in self._install_log:
                self._log_insert(keep)
        else:
            self.log_text.configure(state="normal")
            self._log_insert(line)
        self.log_text.configure(state="disabled")
        self.log_text.see("end")

    def _log_insert(self, line):
        tag = ()
        if "[ERROR]" in line or "ERROR:" in line:
            tag = ("error",)
        elif "[WARN]" in line or "WARNING" in line:
            tag = ("warn",)
        elif "[OK]" in line or "Setup finished" in line:
            tag = ("ok",)
        elif line.startswith("-- "):
            tag = ("muted",)
        self.log_text.insert("end", line + "\n", tag)

    def _show_log(self):
        self.info_wrap.pack_forget()
        self.log_wrap.pack(fill="both", expand=True)
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")

    # --------------------------------------------------------------- queue polling
    def _begin_check(self):
        self.q = queue.Queue()
        threading.Thread(target=self._check_worker, daemon=True).start()
        self.after(80, self._poll)

    def _check_worker(self):
        result = {"venv": VENV_PY.exists(), "quick": None, "output": "",
                  "webview": False, "guard": _inspect_existing()}
        if result["venv"]:
            try:
                cp = _run_hidden([str(VENV_PY), str(SCRIPTS / "check_env.py"), "--quick"])
                result["quick"] = cp.returncode
                result["output"] = (cp.stdout or "") + (cp.stderr or "")
            except Exception as e:
                result["quick"] = -1
                result["output"] = str(e)
            try:
                cp2 = _run_hidden([str(VENV_PY), "-c", "import webview"], timeout=60)
                result["webview"] = cp2.returncode == 0
            except Exception:
                result["webview"] = False
        self.q.put(("check", result))

    def _poll(self):
        try:
            while True:
                kind, data = self.q.get_nowait()
                if kind == "check":
                    self._on_check(data)
                elif kind == "line":
                    self._on_install_line(data)
                elif kind == "done":
                    self._on_install_done(data)
                elif kind == "install_error":
                    self._on_install_error(data)
        except queue.Empty:
            pass
        self.after(80, self._poll)

    # --------------------------------------------------------------- state changes
    def _on_check(self, result):
        guard = result.get("guard") or {}
        if guard.get("blocked"):
            self._show_existing_state(guard.get("others") or [], guard.get("current"))
            return
        self.env_ready = bool(result["venv"] and result["quick"] == 0)
        self.webview_ok = bool(result.get("webview"))
        out = result.get("output") or ""
        self.molscribe_ok = ("MolScribe imports OK" in out) or ("MolScribe smoke OK" in out)
        if self.env_ready:
            self._show_ready_state(
                discovered=True,
                note="" if self.webview_ok else
                "未检测到桌面窗口组件：启动时会自动改用浏览器；运行“重新安装/修复”可补齐原生窗口。",
            )
        elif result["venv"]:
            self._set_step(1)
            self._hide_info_and_log()
            self.info_wrap.pack(fill="both", expand=True)
            self._set_info("检测到已有环境，但自检未通过", [
                "安装程序会复用其中可用的部分，只补齐缺失的依赖、引擎或模型。",
                "请点击“运行安装/修复”，完成后会再次验证。",
            ], "未通过自检时，直接运行应用可能会缺少识别组件。")
            self.status_title.configure(text="需要补齐安装")
            self.status_detail.configure(text="已有的可复用组件会保留，无需从头重装。")
            self.primary_btn.configure(text="运行安装/修复", state="normal",
                                       command=self._start_install)
            self.secondary_btn.pack_forget()
            self.repair_btn.pack_forget()
            self.shortcut_check.pack(side="left")
            self.shortcut_check.configure(state="normal")
            self.progress_holder.pack_forget()
        else:
            self._show_intro_state()

    def _show_intro_state(self):
        self._guard_target = None
        self._set_step(1)
        self._hide_info_and_log()
        self.info_wrap.pack(fill="both", expand=True)
        self._set_info("第一次使用？只需三步", [
            "创建一个独立的运行环境，不会改动系统里的 Python。",
            "安装 DECIMER 与 MolScribe 两个识别引擎，并下载模型。",
            "自检通过后，可以在桌面生成应用快捷方式（以后主要从快捷方式打开）。",
        ], "整个安装可以断点续传；已有且可用的组件会自动复用，不会重复下载。首次安装需要网络连接，耗时通常 10–30 分钟。"
           "装好后要更新、修复或再次打开向导，双击根目录的“图片转SMILES.bat”即可。")
        self.status_title.configure(text="准备安装图片转 SMILES")
        self.status_detail.configure(text="点击右侧按钮开始安装；安装期间可以查看日志。")
        self.primary_btn.configure(text="开始安装", state="normal", command=self._start_install)
        self.secondary_btn.pack_forget()
        self.repair_btn.pack_forget()
        self.shortcut_check.pack(side="left")
        self.shortcut_check.configure(state="normal")
        self.progress_holder.pack_forget()

    def _show_ready_state(self, discovered=False, note=""):
        self._set_step(2)
        self._hide_info_and_log()
        self.info_wrap.pack(fill="both", expand=True)
        engines = "DECIMER + MolScribe" if self.molscribe_ok else "DECIMER（MolScribe 未就绪）"
        web = "已安装（原生窗口）" if self.webview_ok else "未安装（启动时回退浏览器）"
        hint = note or "无需重新安装。可以直接启动，或在下方创建桌面快捷方式。"
        if not self.molscribe_ok:
            hint = ("MolScribe 第二引擎未通过导入检查，当前只能单模型识别；"
                    "可点“重新运行安装/修复”补齐。") + ((" " + hint) if hint else "")
        self._set_info("环境已就绪", [
            "已检测到可用的 Python 环境，将直接复用。",
            f"识别引擎：{engines}。",
            f"桌面窗口：{web}。",
            "以后更新：下载新版 zip → 解压 → 双击“图片转SMILES.bat”，在向导里点“升级已安装版本”。",
        ], hint)
        self.status_title.configure(text="图片转 SMILES 已就绪")
        self.status_detail.configure(text="识别、画板校对与导出功能已准备完成。")
        self.primary_btn.configure(text="启动应用", state="normal", command=self._launch)
        self.secondary_btn.configure(text="创建桌面快捷方式", state="normal",
                                     command=self._shortcut_clicked)
        self.secondary_btn.pack(side="right", padx=(0, 10))
        self.repair_btn.pack(side="right", padx=(0, 12))
        self.shortcut_check.pack_forget()
        self.progress_holder.pack_forget()
        self.env_ready = True
        if not self._auto_done:
            self._auto_done = True
            auto = os.environ.get("IOSM_GUI_AUTO", "").lower()
            if auto == "install":
                self.after(400, self._start_install)
            elif auto == "launch":
                self.after(400, self._launch)

    # --------------------------------------------------- existing install guard
    def _show_existing_state(self, others, current=None):
        if not others:
            self._show_intro_state()
            return
        target = others[0]
        self._guard_target = target
        src_v = APP_VERSION or "0.0.0"
        tgt_v = target.get("version") or "未知版本"
        tgt_root = Path(target.get("root") or "")
        can_open = bool(target.get("has_venv")) and (tgt_root / "scripts" / "desktop.py").is_file()
        newer_src = _version_key(src_v) > _version_key(tgt_v)
        older_src = _version_key(src_v) < _version_key(tgt_v)
        active_word = "当前使用" if target.get("active") else "本机检测到"

        self._set_step(0)
        self._hide_info_and_log()
        self.info_wrap.pack(fill="both", expand=True)
        rows = [
            f"已安装版本：v{tgt_v}（{active_word}）",
            f"安装位置：{tgt_root}",
            f"当前解压包：v{src_v}；这里只用于打开或原地升级，不会在本文件夹再建一套运行环境。",
            "打开或升级会复用现有的 venv、模型和识别数据，不重复占用约 3 GB 空间。",
        ]
        if len(others) > 1:
            rows.append(f"另外还检测到 {len(others) - 1} 套安装；默认处理当前使用/最新的这一套。")
        self._set_info(
            "检测到本机已安装，无需重复安装", rows,
            "以后更新：下载新版 zip → 解压 → 双击“图片转SMILES.bat”，在这里点升级。"
            "如果确实要装第二套独立副本，请在命令行运行 scripts\\setup.bat --allow-new。",
        )
        self.status_title.configure(text="已有安装，不用再装一遍")
        if newer_src:
            detail_text = f"当前解压包是 v{src_v}；已安装 v{tgt_v}。可打开已安装版本，或原地升级到 v{src_v}。"
        elif older_src:
            detail_text = f"当前解压包是 v{src_v}，比已安装的 v{tgt_v} 旧。建议直接打开已安装版本；覆盖会降级。"
        else:
            detail_text = f"当前解压包是 v{src_v}；已安装 v{tgt_v}。无需重复安装，直接打开即可；需要修复时用覆盖/修复。"
        self.status_detail.configure(text=detail_text)
        self.shortcut_check.pack_forget()
        self.repair_btn.pack_forget()
        self.progress_holder.pack_forget()

        if newer_src:
            primary_text = f"升级已安装版本到 v{src_v}"
            primary_cmd = lambda: self._start_upgrade(target)
            secondary_text = "打开已安装版本" if can_open else None
            secondary_cmd = (lambda: self._launch_installed(target)) if can_open else None
        elif can_open:
            primary_text = "打开已安装版本"
            primary_cmd = lambda: self._launch_installed(target)
            if older_src:
                secondary_text = "用当前包覆盖（较旧）"
            else:
                secondary_text = "覆盖/修复已安装版本"
            secondary_cmd = lambda: self._confirm_and_upgrade(target)
        else:
            primary_text = "覆盖/修复已安装版本"
            primary_cmd = lambda: self._confirm_and_upgrade(target)
            secondary_text = None
            secondary_cmd = None

        self.primary_btn.configure(text=primary_text, state="normal", command=primary_cmd)
        if secondary_text:
            self.secondary_btn.configure(text=secondary_text, state="normal",
                                         command=secondary_cmd)
            self.secondary_btn.pack(side="right", padx=(0, 10))
        else:
            self.secondary_btn.pack_forget()

    def _confirm_and_upgrade(self, target):
        if not target:
            return
        src_v = APP_VERSION or "0.0.0"
        tgt_v = target.get("version") or "未知版本"
        if _version_key(src_v) < _version_key(tgt_v):
            ok = messagebox.askyesno(
                "当前安装包较旧",
                f"本机已安装 v{tgt_v}，当前解压包是 v{src_v}。\n"
                f"用较旧的包覆盖会降级；确定仍要覆盖吗？",
                parent=self,
            )
            if not ok:
                return
        self._start_upgrade(target)

    def _start_upgrade(self, target=None):
        target = target or self._guard_target
        if not target:
            return
        exe = Path(sys.executable)
        pyw = exe.with_name("pythonw.exe")
        if pyw.is_file():
            exe = pyw
        flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if IS_WIN else 0
        try:
            subprocess.Popen(
                [str(exe), str(SCRIPTS / "upgrade_app.py")],
                cwd=str(ROOT), creationflags=flags, close_fds=True,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        except Exception as exc:
            messagebox.showerror(
                "无法打开更新工具",
                f"{exc}\n请稍后重试，或重新双击“图片转SMILES.bat”进入升级。",
                parent=self,
            )
            return
        self.status_title.configure(text="已打开更新工具")
        self.status_detail.configure(
            text="请在更新窗口里确认要升级的旧版，然后点击“一键更新”。"
        )
        self.after(500, self._finish_launch)

    def _launch_installed(self, target):
        if not target:
            return
        tgt_root = Path(target.get("root") or "")
        pyw = tgt_root / "venv" / "Scripts" / "pythonw.exe"
        py = tgt_root / "venv" / "Scripts" / "python.exe"
        exe = pyw if pyw.is_file() else py
        desktop = tgt_root / "scripts" / "desktop.py"
        if not exe.is_file() or not desktop.is_file():
            messagebox.showinfo(
                "无法直接打开",
                f"这套安装（v{target.get('version') or '未知版本'}）缺少桌面启动器或运行环境。\n"
                f"请改用“升级/覆盖修复已安装版本”，或直接打开它的文件夹。",
                parent=self,
            )
            return
        flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if IS_WIN else 0
        try:
            subprocess.Popen(
                [str(exe), str(desktop)],
                cwd=str(tgt_root), creationflags=flags, close_fds=True,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        except Exception as exc:
            messagebox.showerror("启动失败", str(exc), parent=self)
            return
        self.status_title.configure(text="正在打开已安装版本…")
        self.status_detail.configure(text=f"安装位置：{tgt_root}")
        self.after(500, self._finish_launch)

    # --------------------------------------------------------------- install
    def _start_install(self):
        if self.installing:
            return
        if not IS_WIN:
            messagebox.showinfo("提示", "图形安装器目前仅支持 Windows。其他系统请使用命令行安装。")
            return
        self.installing = True
        self.env_ready = False
        self._set_step(1)
        self._install_log = []
        self.status_title.configure(text="正在安装…")
        self.status_detail.configure(text="请保持网络连接；下方日志会实时显示进度。")
        self.primary_btn.configure(text="安装中…", state="disabled")
        self.secondary_btn.pack_forget()
        self.repair_btn.pack_forget()
        self.shortcut_check.configure(state="disabled")
        self._show_log()
        if self.progress is not None:
            self.progress_holder.pack(fill="x", pady=(8, 0))
            self.progress.start(12)

        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUTF8"] = "1"
        env["PYTHONUNBUFFERED"] = "1"
        cmd = ["cmd.exe", "/d", "/c", str(ROOT / "scripts" / "setup.bat"), "--no-pause"]
        try:
            self.proc = subprocess.Popen(
                cmd, cwd=str(ROOT), env=env, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                errors="replace", bufsize=1, creationflags=NO_WINDOW,
            )
        except Exception as e:
            self._on_install_error(traceback.format_exc())
            return
        threading.Thread(target=self._install_reader, args=(self.proc,), daemon=True).start()

    def _install_reader(self, proc):
        try:
            for line in proc.stdout:
                self.q.put(("line", line))
            code = proc.wait()
            self.q.put(("done", code))
        except Exception:
            self.q.put(("install_error", traceback.format_exc()))

    def _on_install_line(self, line):
        self._append_log(line)
        low = line.lower()
        step = None
        if "creating virtual environment" in low:
            step = "正在创建运行环境…"
        elif "venv already exists" in low:
            step = "复用已有运行环境…"
        elif "upgrading pip" in low:
            step = "正在更新安装工具…"
        elif "installing dependencies" in low:
            step = "正在安装依赖（TensorFlow 较大，请耐心等待）…"
        elif "downloading recognition model weights" in low:
            step = "正在下载 DECIMER 识别模型（支持断点续传）…"
        elif "setting up the molscribe" in low:
            step = "正在安装第二条识别引擎 MolScribe…"
        elif "downloading the molscribe model weight" in low:
            step = "正在下载 MolScribe 模型（约 1.08 GB，支持断点续传）…"
        elif "verifying installation" in low:
            step = "正在验证安装（首次约 1–2 分钟）…"
        elif "setup finished" in low:
            step = "安装完成，正在收尾…"
        if step:
            self.status_detail.configure(text=step)

    def _on_install_error(self, trace):
        self.installing = False
        self._set_step(1)
        if self.progress is not None:
            self.progress.stop()
        self.progress_holder.pack_forget()
        self.status_title.configure(text="安装未完成")
        self.status_detail.configure(text="启动安装流程时发生错误，请查看日志。")
        self._append_log(trace)
        self.primary_btn.configure(text="重试安装", state="normal", command=self._start_install)
        self.shortcut_check.configure(state="normal")

    def _on_install_done(self, code):
        self.installing = False
        if self.progress is not None:
            self.progress.stop()
        self.progress_holder.pack_forget()
        if code == 0:
            if self.shortcut_var.get() and self.shortcut_check.winfo_ismapped():
                ok, msg = self._create_shortcut()
                self._append_log(("[OK] " if ok else "[WARN] ") + msg)
            self.env_ready = True
            self._refresh_after_install()
        elif code == 3:
            self._set_step(0)
            self.status_title.configure(text="安装被阻止：本机已有安装")
            self.status_detail.configure(
                text="检测到本机已有图片转 SMILES 安装，已停止重复安装。请重新检查后选择打开或升级已安装版本。"
            )
            self.primary_btn.configure(text="重新检查", state="normal",
                                       command=self._begin_check)
            self.secondary_btn.pack_forget()
            self.repair_btn.pack_forget()
            self.shortcut_check.configure(state="normal")
        else:
            self._set_step(1)
            self.status_title.configure(text="安装未完成")
            self.status_detail.configure(text="请查看下方日志，处理后重试。常见原因是网络中断或 Python 版本不兼容。")
            self.primary_btn.configure(text="重试安装", state="normal", command=self._start_install)
            self.secondary_btn.pack_forget()
            self.repair_btn.pack_forget()
            self.shortcut_check.configure(state="normal")

    def _refresh_after_install(self):
        # Re-run the quick check after setup so the ready card reflects real state.
        self.status_title.configure(text="正在验证安装结果…")
        self.status_detail.configure(text="请稍候…")

        def worker():
            result = {"venv": VENV_PY.exists(), "quick": None, "output": "",
                      "webview": False}
            if result["venv"]:
                try:
                    cp = _run_hidden([str(VENV_PY), str(SCRIPTS / "check_env.py"), "--quick"])
                    result["quick"] = cp.returncode
                    result["output"] = (cp.stdout or "") + (cp.stderr or "")
                except Exception as e:
                    result["quick"] = -1
                    result["output"] = str(e)
                try:
                    cp2 = _run_hidden([str(VENV_PY), "-c", "import webview"], timeout=60)
                    result["webview"] = cp2.returncode == 0
                except Exception:
                    result["webview"] = False
            self.q.put(("check", result))

        threading.Thread(target=worker, daemon=True).start()

    def _repair(self):
        if self.installing:
            return
        if messagebox.askyesno(
            "重新运行安装/修复",
            "将复用已有且可用的组件，只补齐缺失的依赖、引擎或模型。\n继续吗？",
        ):
            self._start_install()

    # --------------------------------------------------------------- shortcut / launch
    def _create_shortcut(self):
        try:
            cp = _run_hidden([sys.executable, str(SCRIPTS / "make_shortcut.py")], timeout=90)
            if cp.returncode == 0:
                lines = [x.strip() for x in (cp.stdout or "").splitlines() if x.strip()]
                msg = "桌面快捷方式已创建：" + (lines[-1] if lines else "图片转 SMILES")
                return True, msg
            return False, "创建快捷方式失败：" + ((cp.stderr or cp.stdout or "").strip()[:300])
        except Exception as e:
            return False, "创建快捷方式失败：%s" % e

    def _shortcut_clicked(self):
        ok, msg = self._create_shortcut()
        if ok:
            messagebox.showinfo("完成", msg)
        else:
            messagebox.showerror("失败", msg)

    def _launch(self):
        pyw = VENV_PYW if VENV_PYW.exists() else VENV_PY
        if not pyw.exists():
            messagebox.showerror("无法启动", "找不到运行环境，请先运行安装/修复。")
            return
        flags = 0
        if IS_WIN:
            flags = subprocess.CREATE_NEW_PROCESS_GROUP
        try:
            subprocess.Popen(
                [str(pyw), str(SCRIPTS / "desktop.py")],
                cwd=str(ROOT), creationflags=flags, close_fds=True,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        except Exception as e:
            messagebox.showerror("启动失败", str(e))
            return
        self.status_title.configure(text="应用已启动")
        self.status_detail.configure(text="窗口可能需要几秒钟打开；如果原生窗口不可用会自动改用浏览器。")
        self.after(700, self._finish_launch)

    def _finish_launch(self):
        try:
            self.destroy()
        except Exception:
            pass

    # --------------------------------------------------------------- closing
    def _on_close(self):
        if self.installing:
            messagebox.showinfo("安装进行中", "安装尚未结束，请等待完成或失败后再关闭窗口。")
            return
        self.destroy()


def main():
    try:
        app = Installer()
    except Exception:
        traceback.print_exc()
        return 1
    app.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
