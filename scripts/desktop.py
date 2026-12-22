#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Desktop entry for Image-to-SMILES.

Starts the normal Flask backend on 127.0.0.1 and opens the UI in a native
WebView window (pywebview / WebView2 on Windows).  If the native window cannot
be created, it falls back to the default browser so the app still works.

Options:
    --browser     skip the native window and use the browser
    --no-warmup   do not pre-load the DECIMER model in the background
"""

import ctypes
import logging
import os
import socket
import sys
import threading
import time
import traceback
import webbrowser
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
ROOT_DIR = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))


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
            ctypes.windll.user32.MessageBoxW(0, str(message), "图片转 SMILES", 0x10)
    except Exception:
        pass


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


def _run_native_window(url):
    import webview

    webview.create_window(
        "图片转 SMILES",
        url,
        width=1440,
        height=980,
        min_size=(1000, 700),
        resizable=True,
        confirm_close=False,
        text_select=True,
        background_color="#FAF7EF",
    )
    start_args = {"debug": False}
    icon = SCRIPTS_DIR / "static" / "app-icon.ico"
    if icon.is_file():
        start_args["icon"] = str(icon)
    webview.start(**start_args)


def main():
    _setup_logging()
    _set_windows_app_id()
    force_browser = "--browser" in sys.argv
    no_warmup = "--no-warmup" in sys.argv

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
                _run_native_window(url)
                return 0
            except Exception:
                logging.exception("native window failed; falling back to browser")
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
