#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Desktop entry for Image-to-SMILES.

Runs the normal Flask backend on 127.0.0.1 and opens the UI in a native
WebView window (pywebview / WebView2) with a Windows system-tray icon, a
configurable global screenshot hotkey and a borderless region selector.

Behaviour:
    * Closing the window hides it to the tray when "最小化到托盘" is on.
    * The minimize button also hides to the tray (same setting).
    * ``--minimized`` starts hidden in the tray (used by login auto-start);
      it falls back to a visible window when the tray cannot start.
    * Only one native instance runs; launching again shows the existing one.
    * ``--browser`` skips tray/hotkey/screenshot and uses the default browser.
    * If the native window cannot be created, the app falls back to browser.

Options:
    --browser     skip the native window and use the browser
    --minimized   start hidden in the tray (auto-start)
    --no-warmup   do not pre-load the DECIMER model in the background
"""

import ctypes
import logging
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import webbrowser
from ctypes import wintypes
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
ROOT_DIR = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import desktop_bridge
import desktop_settings

WINDOW_TITLE = "图片转 SMILES"
SHOW_EVENT_NAME = "Local\\ImageToSMILES_Show"
MUTEX_NAME = "Local\\ImageToSMILES_SingleInstance"
CREATE_NO_WINDOW = 0x08000000
SNIP_TIMEOUT = 180.0

_single_handles = None  # (show_event, mutex) for the first native instance


# ---------------------------------------------------------------------------
# Logging / dialogs / DPI
# ---------------------------------------------------------------------------
def _log_file():
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / ".local" / "share")
    folder = Path(base) / "ImageToSMILES"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / "desktop.log"


def _setup_logging():
    try:
        logging.basicConfig(
            filename=str(_log_file()),
            level=logging.INFO,
            format="%(asctime)s %(levelname)s %(message)s",
            encoding="utf-8",
        )
    except Exception:
        logging.basicConfig(level=logging.INFO)


def _alert(message):
    """Show a native error dialog when no console is attached (pythonw)."""
    try:
        if sys.platform == "win32":
            ctypes.windll.user32.MessageBoxW(0, str(message), WINDOW_TITLE, 0x10)
    except Exception:
        pass


def _enable_dpi_awareness():
    """Call before any window/Tk/ImageGrab so coordinates are physical pixels."""
    if sys.platform != "win32":
        return
    try:
        user32 = ctypes.windll.user32
        user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        user32.SetProcessDpiAwarenessContext.restype = ctypes.c_bool
        if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Single instance (named mutex + auto-reset "show" event)
# ---------------------------------------------------------------------------
def _acquire_single_instance():
    """Return True for the first native instance, False if another is running.

    The second instance signals ``SHOW_EVENT_NAME`` so an instance hidden in
    the tray comes back into view; an auto-reset event keeps the signal until
    the first instance is ready to consume it.
    """
    global _single_handles
    if sys.platform != "win32":
        return True
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
        k32.CreateEventW.restype = wintypes.HANDLE
        k32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
        k32.CreateMutexW.restype = wintypes.HANDLE
        k32.SetEvent.argtypes = [wintypes.HANDLE]
        k32.SetEvent.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL

        event = k32.CreateEventW(None, False, False, SHOW_EVENT_NAME)
        mutex = k32.CreateMutexW(None, False, MUTEX_NAME)
        err = ctypes.get_last_error()
        if mutex and err == 183:  # ERROR_ALREADY_EXISTS
            if event:
                k32.SetEvent(event)
                k32.CloseHandle(event)
            k32.CloseHandle(mutex)
            # 事件没建成时的兜底：直接找已有窗口
            if not event:
                _focus_existing_window()
            return False
        _single_handles = (event, mutex)
        return True
    except Exception:
        logging.exception("single instance setup failed; continuing without lock")
        return True


def _focus_existing_window():
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
        user32.FindWindowW.restype = wintypes.HWND
        user32.IsIconic.argtypes = [wintypes.HWND]
        user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        hwnd = user32.FindWindowW(None, WINDOW_TITLE)
        if not hwnd:
            return False
        user32.ShowWindow(hwnd, 9 if user32.IsIconic(hwnd) else 5)
        user32.SetForegroundWindow(hwnd)
        return True
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Global hotkey thread
# ---------------------------------------------------------------------------
class _HotkeyThread:
    """RegisterHotKey + message loop in its own thread.

    Re-binding is done by the same thread that registered the key.  If the new
    key is taken, the old key is restored and the failure is reported back so
    the settings UI can roll back instead of silently losing the hotkey.
    """

    HOTKEY_ID = 0x4A53  # arbitrary app id
    WM_APP = 0x8000
    WM_HOTKEY = 0x0312
    WM_QUIT = 0x0012

    def __init__(self, on_hotkey):
        self._on_hotkey = on_hotkey
        self._thread = None
        self._tid = 0
        self._ready = threading.Event()
        self._done = threading.Event()
        self._lock = threading.Lock()
        self._pending = ""
        self._result = (False, "快捷键尚未初始化。")
        self._current = ""
        self._user32 = None
        self._kernel32 = None

    def start(self, hotkey):
        self._pending = hotkey
        self._thread = threading.Thread(target=self._run, name="iosm-hotkey", daemon=True)
        self._thread.start()
        return self._ready.wait(3.0)

    def _setup_api(self):
        u = self._user32
        k = self._kernel32
        u.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
        u.RegisterHotKey.restype = wintypes.BOOL
        u.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
        u.UnregisterHotKey.restype = wintypes.BOOL
        u.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
        u.GetMessageW.restype = ctypes.c_int
        u.PeekMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT,
                                   wintypes.UINT, wintypes.UINT]
        u.PeekMessageW.restype = wintypes.BOOL
        u.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        u.PostThreadMessageW.restype = wintypes.BOOL
        k.GetCurrentThreadId.argtypes = []
        k.GetCurrentThreadId.restype = wintypes.DWORD

    def _run(self):
        try:
            self._user32 = ctypes.WinDLL("user32", use_last_error=True)
            self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            self._setup_api()
            self._tid = int(self._kernel32.GetCurrentThreadId())
            msg = wintypes.MSG()
            # 先 PeekMessage 强制建立线程消息队列，否则 PostThreadMessage 可能失败
            self._user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)
            self._apply(self._pending, initial=True)
            self._ready.set()
            while True:
                ret = self._user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if ret <= 0:
                    break
                if msg.message == self.WM_APP + 1:
                    with self._lock:
                        target = self._pending
                    self._apply(target, initial=False)
                elif msg.message == self.WM_HOTKEY:
                    try:
                        self._on_hotkey()
                    except Exception:
                        logging.exception("hotkey callback failed")
                elif msg.message == self.WM_QUIT:
                    break
        except Exception:
            logging.exception("hotkey thread failed")
            if not self._ready.is_set():
                self._ready.set()
        finally:
            try:
                if self._user32 is not None and self._current:
                    self._user32.UnregisterHotKey(None, self.HOTKEY_ID)
            except Exception:
                pass
            self._current = ""
            self._done.set()

    def _try_register(self, hotkey):
        spec = desktop_settings.HOTKEYS.get(hotkey)
        if not spec or not spec.get("mods"):
            return False
        mods = int(spec["mods"]) | desktop_settings.MOD_NOREPEAT
        return bool(self._user32.RegisterHotKey(None, self.HOTKEY_ID, mods, int(spec["vk"])))

    def _apply(self, hotkey, initial=False):
        old = self._current
        if old and old != "off":
            try:
                self._user32.UnregisterHotKey(None, self.HOTKEY_ID)
            except Exception:
                pass
            self._current = ""
        ok = False
        msg = ""
        effective = old
        if hotkey == "off":
            ok, msg, effective = True, "快捷键已关闭。", "off"
            self._current = "off"
        elif hotkey in desktop_settings.HOTKEYS:
            if self._try_register(hotkey):
                ok, msg, effective = True, "快捷键已更新为 %s。" % hotkey, hotkey
                self._current = hotkey
            else:
                msg = "快捷键 %s 已被其他程序占用" % hotkey
                if old and old != "off":
                    if self._try_register(old):
                        self._current = old
                        effective = old
                        msg += "，已保留 %s。" % old
                    else:
                        effective = old
                        msg += "，且原快捷键 %s 未能恢复，请重新选择。" % old
                else:
                    # 初始注册失败：仍把尝试的键显示给用户，并带上失败原因
                    effective = hotkey if initial else "off"
                    msg += "，请在设置中更换。"
        else:
            msg = "不支持的快捷键。"
            effective = old or (hotkey if initial else "")
        with self._lock:
            self._result = (ok, msg)
        desktop_bridge.set_hotkey_state(ok, msg, effective)
        self._done.set()
        return ok, msg

    def apply(self, hotkey):
        if self._user32 is None or not self._tid or not self._thread or not self._thread.is_alive():
            return False, "快捷键服务尚未就绪，请稍后重试。"
        with self._lock:
            self._pending = hotkey
            self._done.clear()
        if not self._user32.PostThreadMessageW(self._tid, self.WM_APP + 1, 0, 0):
            return False, "无法通知快捷键线程，请重试。"
        if not self._done.wait(3.0):
            return False, "切换快捷键超时，请重试。"
        with self._lock:
            return self._result

    def stop(self):
        if self._user32 is not None and self._tid:
            try:
                self._user32.PostThreadMessageW(self._tid, self.WM_QUIT, 0, 0)
            except Exception:
                pass
        if self._thread is not None:
            self._thread.join(timeout=1.5)
        self._tid = 0


# ---------------------------------------------------------------------------
# Desktop shell
# ---------------------------------------------------------------------------
def _snip_available():
    if not (SCRIPTS_DIR / "snip.py").is_file():
        return False
    try:
        import tkinter  # noqa: F401
        from PIL import ImageGrab  # noqa: F401
        return True
    except Exception:
        return False


class _DesktopShell:
    def __init__(self, url, start_minimized=False):
        self.url = url
        self._start_minimized = bool(start_minimized)
        self.window = None
        self.icon = None
        self._tray_ready = False
        self._tray_error = ""
        self._tray_ready_evt = threading.Event()
        self._hotkey = None
        self._snip_available = False
        self._snip_lock = threading.Lock()
        self._ui_ready = threading.Event()
        self._show_requested = False
        self._quitting = False
        self._hint_shown = False
        self._lock = threading.Lock()
        self._shutdown_done = False

    # -- lifecycle ---------------------------------------------------------
    def run(self):
        import webview

        icon_path = SCRIPTS_DIR / "static" / "app-icon.ico"
        self.window = webview.create_window(
            WINDOW_TITLE,
            self.url,
            width=1440,
            height=980,
            min_size=(1000, 700),
            resizable=True,
            confirm_close=False,
            text_select=True,
            background_color="#FAF7EF",
            hidden=True,
        )
        try:
            self.window.events.closing += self._on_closing
            self.window.events.minimized += self._on_minimized

            desktop_bridge.mark_desktop_mode(True)
            desktop_bridge.set_hotkey_choices(desktop_settings.HOTKEY_CHOICES)
            self._snip_available = _snip_available()
            desktop_bridge.set_snip_available(self._snip_available)
            desktop_bridge.register_hotkey_controller(self._apply_hotkey)
            desktop_bridge.register_snip_controller(self._start_snip)

            self._start_tray()
            self._start_hotkey()
            self._start_show_watcher()

            start_args = {"debug": False, "func": self._after_start, "args": ()}
            if icon_path.is_file():
                start_args["icon"] = str(icon_path)
            webview.start(**start_args)
        finally:
            self._quitting = True
            self._shutdown_desktop()

    def _after_start(self):
        self._ui_ready.set()
        try:
            minimize = bool(desktop_settings.load_settings().get("minimize_to_tray", True))
            show = (self._show_requested or (not self._start_minimized) or
                    (not self._tray_ready) or (not minimize))
            if show:
                self._show_window()
        except Exception:
            logging.exception("after-start show failed")

    # -- window events -----------------------------------------------------
    def _on_closing(self):
        """pywebview: a handler returning False cancels the close (closing.set())."""
        if self._quitting:
            return True
        if not self._tray_ready:
            return True
        try:
            if not bool(desktop_settings.load_settings().get("minimize_to_tray", True)):
                return True
        except Exception:
            return True
        try:
            self.window.hide()
        except Exception:
            logging.exception("hide on close failed")
            return True
        self._notify_minimized()
        return False

    def _on_minimized(self):
        if self._quitting or not self._tray_ready:
            return
        try:
            if not bool(desktop_settings.load_settings().get("minimize_to_tray", True)):
                return
        except Exception:
            return
        try:
            self.window.hide()
        except Exception:
            logging.exception("hide on minimize failed")
            return
        self._notify_minimized()

    def _show_window(self):
        if self._quitting or self.window is None:
            return
        if not self._ui_ready.is_set():
            self._show_requested = True
            return
        self._show_requested = False
        try:
            self.window.show()
        except Exception:
            logging.exception("show window failed")
            return
        try:
            self.window.restore()
        except Exception:
            pass

    def _open_settings(self):
        self._show_window()

        def _call():
            try:
                if self._ui_ready.is_set() and self.window is not None:
                    self.window.evaluate_js(
                        "window.iosmOpenSettings && window.iosmOpenSettings()"
                    )
            except Exception:
                logging.exception("open settings via js failed")

        threading.Timer(0.25, _call).start()

    # -- tray --------------------------------------------------------------
    def _load_tray_image(self, image_module):
        path = SCRIPTS_DIR / "static" / "app-icon.ico"
        try:
            return image_module.open(str(path)).convert("RGBA").copy()
        except Exception:
            logging.exception("could not load tray icon; using fallback")
        try:
            from PIL import ImageDraw

            img = image_module.new("RGBA", (64, 64), (31, 88, 190, 255))
            draw = ImageDraw.Draw(img)
            draw.ellipse((8, 8, 56, 56), fill=(255, 255, 255, 255))
            draw.text((24, 18), "S", fill=(31, 88, 190, 255))
            return img
        except Exception:
            return image_module.new("RGBA", (64, 64), (31, 88, 190, 255))

    def _tray_setup(self, icon):
        icon.visible = True
        self._tray_ready = True
        desktop_bridge.set_tray_ready(True, "")
        self._tray_ready_evt.set()
        logging.info("tray ready")

    def _start_tray(self):
        try:
            import pystray
            from PIL import Image
        except Exception as exc:
            self._tray_error = "托盘组件不可用：%s" % exc
            desktop_bridge.set_tray_ready(False, self._tray_error)
            logging.warning("tray unavailable: %s", exc)
            return
        try:
            image = self._load_tray_image(Image)
            self.icon = pystray.Icon("ImageToSMILES", image, WINDOW_TITLE,
                                     menu=self._build_menu(pystray))
        except Exception as exc:
            self._tray_error = "托盘创建失败：%s" % exc
            desktop_bridge.set_tray_ready(False, self._tray_error)
            logging.exception("tray creation failed")
            return

        def runner():
            try:
                self.icon.run(setup=self._tray_setup)
            except Exception as exc:
                logging.exception("tray thread failed")
                self._tray_error = "托盘启动失败：%s" % exc
                desktop_bridge.set_tray_ready(False, self._tray_error)
                self._tray_ready_evt.set()

        threading.Thread(target=runner, name="iosm-tray", daemon=True).start()
        self._tray_ready_evt.wait(4.0)
        if not self._tray_ready:
            if not self._tray_error:
                self._tray_error = "托盘启动超时，关闭窗口将直接退出。"
            desktop_bridge.set_tray_ready(False, self._tray_error)
            logging.warning("tray not ready: %s", self._tray_error)

    def _build_menu(self, pystray):
        def on_open(icon, item):
            self._show_window()

        def on_settings(icon, item):
            self._open_settings()

        def on_snip(icon, item):
            ok, msg = desktop_bridge.request_snip()
            if not ok:
                self._notify_error(msg or "截图识别启动失败。")

        def on_autostart(icon, item):
            target = not desktop_settings.is_autostart_enabled()
            ok, msg, _ = desktop_settings.set_autostart(target)
            if ok:
                self._notify(msg)
            else:
                self._alert(msg)
            try:
                icon.update_menu()
            except Exception:
                pass

        def on_quit(icon, item):
            self._quit()

        return pystray.Menu(
            pystray.MenuItem("打开主界面", on_open, default=True),
            pystray.MenuItem("设置…", on_settings),
            pystray.MenuItem(
                "截图识别",
                on_snip,
                enabled=lambda item: bool(desktop_bridge.snapshot().get("snip_available")),
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                "开机自启",
                on_autostart,
                checked=lambda item: desktop_settings.is_autostart_enabled(),
            ),
            pystray.MenuItem("退出", on_quit),
        )

    def _notify(self, message):
        if not message:
            return
        try:
            if self.icon is not None and self._tray_ready:
                self.icon.notify(str(message), WINDOW_TITLE)
                return
        except Exception:
            logging.exception("tray notify failed")
        logging.info("notify: %s", message)

    def _notify_error(self, message):
        if not message:
            return
        message = str(message)
        if self.icon is not None and self._tray_ready:
            self._notify(message)
        else:
            self._alert(message)

    def _notify_minimized(self):
        if self._hint_shown:
            return
        self._hint_shown = True
        hotkey = ""
        try:
            hotkey = str(desktop_settings.load_settings().get("hotkey") or "")
        except Exception:
            pass
        if hotkey and hotkey != "off":
            msg = "图片转 SMILES 仍在后台运行。点击托盘图标，或按 %s 截图识别。" % hotkey
        else:
            msg = "图片转 SMILES 仍在后台运行。点击托盘图标可重新打开。"
        self._notify(msg)

    # -- hotkey ------------------------------------------------------------
    def _start_hotkey(self):
        hotkey = "Alt+Shift+S"
        try:
            hotkey = str(desktop_settings.load_settings().get("hotkey") or "Alt+Shift+S")
        except Exception:
            pass
        desktop_bridge.set_hotkey_state(False, "正在注册快捷键…", hotkey)
        self._hotkey = _HotkeyThread(self._on_hotkey)
        ready = self._hotkey.start(hotkey)
        if not ready:
            logging.warning("hotkey thread did not become ready")
            snap = desktop_bridge.snapshot()
            if snap.get("hotkey_message") == "正在注册快捷键…":
                desktop_bridge.set_hotkey_state(False, "快捷键注册超时，可在设置中重试。", hotkey)

    def _on_hotkey(self):
        ok, msg = desktop_bridge.request_snip()
        if not ok:
            self._notify_error(msg or "截图识别启动失败。")

    def _apply_hotkey(self, hotkey):
        if self._hotkey is None:
            return False, "快捷键模块不可用，请重启应用。"
        return self._hotkey.apply(hotkey)

    # -- screenshot --------------------------------------------------------
    def _start_snip(self):
        if not self._snip_available:
            raise RuntimeError("截图识别只在桌面端可用；请从桌面快捷方式启动。")
        if not self._snip_lock.acquire(blocking=False):
            raise RuntimeError("截图正在进行中，请先完成或按 Esc 取消。")

        def worker():
            tmp = None
            try:
                fd, tmp = tempfile.mkstemp(prefix="iosm_snip_", suffix=".png")
                os.close(fd)
                os.remove(tmp)
                cmd = [sys.executable, str(SCRIPTS_DIR / "snip.py"), "--output", tmp]
                flags = CREATE_NO_WINDOW if sys.platform == "win32" else 0
                proc = subprocess.run(
                    cmd,
                    cwd=str(ROOT_DIR),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    timeout=SNIP_TIMEOUT,
                    creationflags=flags,
                )
                if proc.returncode == 0 and os.path.isfile(tmp) and os.path.getsize(tmp) > 0:
                    desktop_bridge.push_pending(tmp, name="截图识别.png")
                    tmp = None
                    self._show_window()
                    try:
                        self.window.evaluate_js(
                            "window.iosmOnPending && window.iosmOnPending()"
                        )
                    except Exception:
                        pass
                elif proc.returncode == 2:
                    logging.info("snip cancelled by user")
                else:
                    err = (proc.stderr or b"").decode("utf-8", errors="replace").strip()
                    lines = [ln.strip() for ln in err.splitlines() if ln.strip()]
                    detail = lines[-1] if lines else "截图进程异常退出（代码 %s）" % proc.returncode
                    if len(detail) > 240:
                        detail = detail[:240] + "…"
                    logging.warning("snip failed: rc=%s err=%s", proc.returncode, err[-1000:])
                    self._notify_error("截图识别失败：%s" % detail)
            except subprocess.TimeoutExpired:
                self._notify_error("截图超时，已取消。")
            except Exception as exc:
                logging.exception("snip worker failed")
                self._notify_error("截图识别失败：%s" % exc)
            finally:
                if tmp:
                    try:
                        os.remove(tmp)
                    except OSError:
                        pass
                self._snip_lock.release()

        threading.Thread(target=worker, name="iosm-snip", daemon=True).start()

    # -- show watcher / quit / shutdown ------------------------------------
    def _start_show_watcher(self):
        global _single_handles
        event = _single_handles[0] if _single_handles else None
        if not event or sys.platform != "win32":
            return
        try:
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
            k32.WaitForSingleObject.restype = wintypes.DWORD
        except Exception:
            return

        def watcher():
            while not self._quitting:
                try:
                    if k32.WaitForSingleObject(event, 500) == 0:  # WAIT_OBJECT_0
                        logging.info("show request from second instance")
                        self._show_window()
                except Exception:
                    logging.exception("show watcher failed")
                    return

        threading.Thread(target=watcher, name="iosm-show-watch", daemon=True).start()

    def _quit(self):
        logging.info("quit requested")
        self._quitting = True
        self._show_requested = False
        try:
            self._shutdown_desktop()
        except Exception:
            logging.exception("shutdown before quit failed")
        try:
            if self.window is not None:
                self.window.destroy()
        except Exception:
            logging.exception("window destroy failed; forcing exit")
            os._exit(0)

    def _shutdown_desktop(self):
        with self._lock:
            if self._shutdown_done:
                return
            self._shutdown_done = True
        self._quitting = True
        try:
            if self._hotkey is not None:
                self._hotkey.stop()
        except Exception:
            logging.exception("stop hotkey failed")
        try:
            if self.icon is not None:
                self.icon.stop()
        except Exception:
            logging.exception("stop tray icon failed")
        self.icon = None
        self._tray_ready = False
        try:
            desktop_bridge.clear_pending()
        except Exception:
            logging.exception("clear pending failed")
        try:
            desktop_bridge.register_hotkey_controller(None)
            desktop_bridge.register_snip_controller(None)
            desktop_bridge.set_snip_available(False)
            desktop_bridge.set_tray_ready(False, "")
            desktop_bridge.set_hotkey_state(False, "", "")
            desktop_bridge.mark_desktop_mode(False)
        except Exception:
            logging.exception("reset desktop bridge failed")
        logging.info("desktop shell stopped")


# ---------------------------------------------------------------------------
# Local server / browser fallback
# ---------------------------------------------------------------------------
def _bind_local_port():
    for port in range(5000, 5010):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.bind(("127.0.0.1", port))
            sock.listen(1)
            return sock, port
        except OSError:
            sock.close()
    return None, None


def _wait_for_server(port, timeout=20):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return True
        except OSError:
            time.sleep(0.1)
    return False


def _run_browser(url):
    print(f"[desktop] 使用浏览器打开：{url}")
    print("[desktop] 关闭本窗口或按 Ctrl+C 可停止本地服务。", flush=True)
    try:
        webbrowser.open(url)
    except Exception:
        print(f"[desktop] 未能自动打开浏览器，请手动访问：{url}", flush=True)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass


def _set_windows_app_id():
    """Give the process a stable taskbar identity instead of pythonw.exe."""
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            "ICl3.ImageToSMILES.Desktop"
        )
    except Exception:
        logging.exception("could not set AppUserModelID")


def _run_native_window(url, start_minimized):
    shell = _DesktopShell(url, start_minimized=start_minimized)
    shell.run()


def main():
    _setup_logging()
    _set_windows_app_id()
    _enable_dpi_awareness()
    force_browser = "--browser" in sys.argv
    no_warmup = "--no-warmup" in sys.argv
    start_minimized = "--minimized" in sys.argv

    if not force_browser:
        if not _acquire_single_instance():
            print("[desktop] 图片转 SMILES 已经在运行，已请求显示主界面。")
            return 0

    # Imported lazily so the first-run log above is in place and a startup
    # failure can still be reported to the user.
    try:
        import app as backend
    except Exception:
        traceback.print_exc()
        logging.exception("failed to import backend")
        _alert("启动失败：无法加载识别后端。\n\n请先运行安装程序，或查看日志：\n%s" % _log_file())
        return 1

    sock = None
    server = None
    try:
        sock, port = _bind_local_port()
        if sock is None:
            raise RuntimeError("端口 5000-5009 全部被占用，请关闭占用这些端口的程序后重试。")

        from werkzeug.serving import make_server

        server = make_server("127.0.0.1", port, backend.app, threaded=True, fd=sock.fileno())
        url = f"http://127.0.0.1:{port}/"
        threading.Thread(target=server.serve_forever, daemon=True).start()

        if not no_warmup:
            threading.Thread(target=backend._load_decimer, daemon=True).start()

        if not _wait_for_server(port):
            raise RuntimeError("本地服务启动超时，请重试。")

        logging.info("server ready at %s", url)
        print(f"[desktop] 图片转 SMILES 已启动：{url}")

        if not force_browser:
            try:
                _run_native_window(url, start_minimized)
                return 0
            except Exception:
                logging.exception("native window failed; falling back to browser")
                traceback.print_exc()
                print("[desktop] 原生窗口不可用，自动改用浏览器打开。", flush=True)

        _run_browser(url)
        return 0
    except Exception as exc:
        traceback.print_exc()
        logging.exception("desktop startup failed")
        _alert("启动失败：%s\n\n请查看日志：\n%s" % (exc, _log_file()))
        return 1
    finally:
        try:
            if hasattr(backend, "_MOS"):
                backend._MOS.shutdown()
        except Exception:
            logging.exception("failed to stop MolScribe worker")
        if server is not None:
            try:
                server.shutdown()
            except Exception:
                logging.exception("failed to stop HTTP server")
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass


if __name__ == "__main__":
    exit_code = main()
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    except Exception:
        pass
    # TensorFlow/thread pools can keep the interpreter alive after the window
    # closes; the server and MolScribe worker are already shut down above.
    os._exit(exit_code)
