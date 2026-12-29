#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Full-screen region selector for Image-to-SMILES (standalone Tkinter tool).

Grab the whole virtual desktop with Pillow, show a top-most borderless overlay
with everything outside the selection dimmed, let the user drag a rectangle and
save only that (bright) crop as PNG.

This tool is launched as a short-lived subprocess by ``scripts/desktop.py``:

    python scripts/snip.py --output C:\\Users\\...\\Temp\\iosm_snip_xxx.png

It never touches the network, the registry, or requires administrator rights.
``--selftest`` exercises the pure crop/coordinate helpers without opening a
window so the coordinate logic can be verified in CI / headless runs.

Automated test hook (local only): when the environment variable
``IOSM_SNIP_TEST_RECT="x1,y1,x2,y2"`` (virtual-screen pixels) is set, the
overlay is skipped and that rectangle is grabbed and written to ``--output``
directly.  It exists so the desktop shell's snip pipeline can be tested without
simulating mouse input; normal runs never set it.

Exit codes:
    0  saved the selection
    2  cancelled (Esc / right click / window closed) or selection < 6x6 px
    1  error (details are written to stderr)
"""

from __future__ import annotations

import ctypes
import os
import sys
import tempfile
import traceback
from pathlib import Path

MIN_SELECTION = 6
HINT_TEXT = "拖动鼠标框选要识别的结构式区域，按 Esc 取消"
EXIT_OK = 0
EXIT_ERROR = 1
EXIT_CANCEL = 2

# SM_XVIRTUALSCREEN / SM_YVIRTUALSCREEN / SM_CXVIRTUALSCREEN / SM_CYVIRTUALSCREEN
_SM_VIRTUAL = (76, 77, 78, 79)
_VK_ESCAPE = 0x1B

_dpi_aware_done = False


# ---------------------------------------------------------------------------
# Small platform helpers
# ---------------------------------------------------------------------------
def enable_dpi_awareness():
    """Make screen metrics, ImageGrab, Tk and mouse events agree on physical px."""
    global _dpi_aware_done
    if _dpi_aware_done or sys.platform != "win32":
        return
    _dpi_aware_done = True
    try:
        # PER_MONITOR_AWARE_V2 (-4): best under mixed-DPI multi-monitor setups.
        user32 = ctypes.windll.user32
        user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        user32.SetProcessDpiAwarenessContext.restype = ctypes.c_bool
        if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return
    except Exception:
        pass
    try:
        # PROCESS_PER_MONITOR_DPI_AWARE = 2 (Windows 8.1+)
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()  # Windows Vista+
    except Exception:
        pass


def virtual_screen_rect():
    """Return (x, y, width, height) of the whole virtual desktop in physical px.

    Origin is the top-left of the left-most / top-most monitor, so secondary
    monitors placed left of / above the primary one produce negative x / y.
    """
    if sys.platform != "win32":
        return (0, 0, 0, 0)
    try:
        user32 = ctypes.windll.user32
        x = int(user32.GetSystemMetrics(_SM_VIRTUAL[0]))
        y = int(user32.GetSystemMetrics(_SM_VIRTUAL[1]))
        w = int(user32.GetSystemMetrics(_SM_VIRTUAL[2]))
        h = int(user32.GetSystemMetrics(_SM_VIRTUAL[3]))
        if w > 0 and h > 0:
            return (x, y, w, h)
        return (0, 0, int(user32.GetSystemMetrics(0)), int(user32.GetSystemMetrics(1)))
    except Exception:
        return (0, 0, 0, 0)


def grab_desktop():
    """Capture the virtual desktop.

    Returns ``(image, origin)`` where ``image`` is a PIL RGB image covering the
    virtual screen and ``origin`` is its top-left corner in screen coordinates
    (``(SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN)``), so the pixel for screen point
    ``(sx, sy)`` is ``(sx - origin[0], sy - origin[1])``.
    """
    from PIL import ImageGrab

    vx, vy, vw, vh = virtual_screen_rect()
    origin = (vx, vy) if (vw > 0 and vh > 0) else (0, 0)
    try:
        image = ImageGrab.grab(all_screens=True)
    except Exception as exc:
        # Very old Pillow or unusual session: fall back to the primary screen.
        print("[snip] 全屏抓取失败（%s），改用主屏抓取。" % exc, file=sys.stderr)
        image = ImageGrab.grab()
        origin = (0, 0)
    if image.mode != "RGB":
        image = image.convert("RGB")
    if vw > 0 and vh > 0 and (image.width, image.height) != (vw, vh):
        # Keep the bitmap as-is; clamping in crop_region() still guarantees a
        # valid crop even if Windows and Pillow disagree about the geometry.
        print(
            "[snip] 警告：抓取尺寸 %dx%d 与虚拟桌面 %dx%d 不一致。"
            % (image.width, image.height, vw, vh),
            file=sys.stderr,
        )
    return image, origin


# ---------------------------------------------------------------------------
# Pure geometry / crop helpers (no Tk, no global state; unit-testable)
# ---------------------------------------------------------------------------
def clamp_bbox(bbox, origin=(0, 0), image_size=(0, 0), min_size=MIN_SELECTION):
    """Map a virtual-screen bbox into image coordinates and clamp it.

    ``bbox`` is ``(x0, y0, x1, y1)`` in virtual-screen pixels (any drag
    direction). ``origin`` is ``grab_desktop()``'s origin; ``image_size`` is
    ``(width, height)`` of the grabbed bitmap.

    Returns ``(left, top, right, bottom)`` (clamped to the bitmap) or ``None``
    when the result is empty or smaller than ``min_size`` in either dimension.
    """
    x0, y0, x1, y1 = (float(v) for v in bbox)
    left, right = (x0, x1) if x0 <= x1 else (x1, x0)
    top, bottom = (y0, y1) if y0 <= y1 else (y1, y0)
    ox, oy = float(origin[0]), float(origin[1])
    iw, ih = int(image_size[0]), int(image_size[1])
    left = max(0, min(iw, int(round(left - ox))))
    right = max(0, min(iw, int(round(right - ox))))
    top = max(0, min(ih, int(round(top - oy))))
    bottom = max(0, min(ih, int(round(bottom - oy))))
    if right - left < min_size or bottom - top < min_size:
        return None
    return left, top, right, bottom


def crop_region(image, bbox, origin=(0, 0), min_size=MIN_SELECTION):
    """Crop the virtual-desktop ``image`` to ``bbox`` given in screen pixels.

    Returns a new PIL image, or ``None`` when the selection is empty / smaller
    than ``min_size`` (after clamping to the bitmap).
    """
    coords = clamp_bbox(bbox, origin=origin, image_size=image.size, min_size=min_size)
    if coords is None:
        return None
    return image.crop(coords)


def save_crop(image, bbox, origin, output_path, min_size=MIN_SELECTION):
    """Crop and save as PNG. Returns the cropped PIL image or ``None``."""
    crop = crop_region(image, bbox, origin=origin, min_size=min_size)
    if crop is None:
        return None
    out = Path(output_path)
    if out.parent and not out.parent.exists():
        out.parent.mkdir(parents=True, exist_ok=True)
    crop.save(str(out), "PNG")
    return crop


# ---------------------------------------------------------------------------
# Self test (pure helpers; no window, no screen grab)
# ---------------------------------------------------------------------------
def _selftest():
    from PIL import Image

    # Quadrant-coloured 200x120 virtual desktop: red | green on top, blue | yellow below.
    img = Image.new("RGB", (200, 120), (10, 20, 30))
    img.paste((255, 0, 0), (0, 0, 100, 60))
    img.paste((0, 255, 0), (100, 0, 200, 60))
    img.paste((0, 0, 255), (0, 60, 100, 120))
    img.paste((255, 255, 0), (100, 60, 200, 120))

    # 1) plain crop, top-left origin
    crop = crop_region(img, (20, 10, 60, 40), origin=(0, 0))
    assert crop is not None and crop.size == (40, 30), crop and crop.size
    assert crop.getpixel((0, 0)) == (255, 0, 0)

    # 2) reversed drag (drag up-left) yields the same rectangle
    crop = crop_region(img, (140, 90, 110, 70), origin=(0, 0))
    assert crop is not None and crop.size == (30, 20), crop and crop.size
    assert crop.getpixel((0, 0)) == (255, 255, 0)

    # 3) negative virtual origin: monitor left of the primary (x = -1920..)
    crop = crop_region(img, (-1920 + 10, 10, -1920 + 50, 40), origin=(-1920, 0))
    assert crop is not None and crop.size == (40, 30), crop and crop.size
    assert crop.getpixel((0, 0)) == (255, 0, 0)

    # 4) monitor above the primary (negative y origin)
    crop = crop_region(img, (10, -1080 + 5, 90, -1080 + 25), origin=(0, -1080))
    assert crop is not None and crop.size == (80, 20), crop and crop.size
    assert crop.getpixel((0, 0)) == (255, 0, 0)

    # 5) clamping to the bitmap bounds (drag past the right/bottom edge)
    crop = crop_region(img, (150, 90, 300, 300), origin=(0, 0))
    assert crop is not None and crop.size == (50, 30), crop and crop.size
    crop = crop_region(img, (-40, -40, 10, 20), origin=(0, 0))
    assert crop is not None and crop.size == (10, 20), crop and crop.size

    # 6) outside the bitmap / empty / too small -> None
    assert crop_region(img, (500, 500, 520, 520), origin=(0, 0)) is None
    assert crop_region(img, (10, 10, 10, 10), origin=(0, 0)) is None
    assert crop_region(img, (10, 10, 15, 40), origin=(0, 0)) is None   # 5 px wide < 6
    assert crop_region(img, (10, 10, 40, 15), origin=(0, 0)) is None   # 5 px tall < 6
    assert crop_region(img, (10, 10, 16, 40), origin=(0, 0)) is not None  # exactly 6 px
    assert crop_region(img, (0, 0, 300, 300), origin=(-500, -500)) is None  # entirely outside
    assert clamp_bbox((0, 0, 5, 5), origin=(0, 0), image_size=(200, 120)) is None

    # 7) save PNG and read it back
    with tempfile.TemporaryDirectory(prefix="iosm_snip_test_") as td:
        out = Path(td) / "crop.png"
        saved = save_crop(img, (100, 60, 160, 100), origin=(0, 0), output_path=out)
        assert saved is not None and out.is_file()
        with Image.open(out) as back:
            assert back.format == "PNG" and back.size == (60, 40)
            assert back.getpixel((1, 1)) == (255, 255, 0)
        # too-small selection must not create a file
        out2 = Path(td) / "tiny.png"
        assert save_crop(img, (10, 10, 12, 12), origin=(0, 0), output_path=out2) is None
        assert not out2.exists()

    # 8) virtual screen helper is callable (returns four ints)
    rect = virtual_screen_rect()
    assert isinstance(rect, tuple) and len(rect) == 4 and all(isinstance(v, int) for v in rect)

    print("[selftest] snip pure functions OK: crop, reversed drag, negative origin, "
          "clamp, min-size, save PNG")
    return EXIT_OK


# ---------------------------------------------------------------------------
# Tk overlay
# ---------------------------------------------------------------------------
class _Overlay:
    """Borderless top-most overlay covering the virtual desktop."""

    def __init__(self, image, origin, output_path):
        self.image = image
        self.origin = (int(origin[0]), int(origin[1]))
        self.output_path = output_path
        self.width, self.height = image.size
        self.result = EXIT_CANCEL
        self.error = ""
        self.saved_size = (0, 0)
        self.root = None
        self.canvas = None
        self.start = None
        self.dragging = False
        self._closed = False
        self._dim = []
        self._sel = None
        self._size = None

    # -- geometry / state ---------------------------------------------------
    def _to_image(self, x_root, y_root):
        """Screen point -> image point clamped to the bitmap."""
        ix = int(round(float(x_root) - self.origin[0]))
        iy = int(round(float(y_root) - self.origin[1]))
        return max(0, min(self.width, ix)), max(0, min(self.height, iy))

    def _show_full_dim(self):
        self.canvas.coords(self._dim[0], 0, 0, self.width, self.height)
        for rect in self._dim[1:]:
            self.canvas.coords(rect, 0, 0, 0, 0)
        self.canvas.itemconfigure(self._sel, state="hidden")
        self.canvas.itemconfigure(self._size, state="hidden")

    def _set_selection(self, x0, y0, x1, y1):
        left, right = (x0, x1) if x0 <= x1 else (x1, x0)
        top, bottom = (y0, y1) if y0 <= y1 else (y1, y0)
        left = max(0, min(self.width, left))
        right = max(0, min(self.width, right))
        top = max(0, min(self.height, top))
        bottom = max(0, min(self.height, bottom))
        # Dim everything outside the selection; the selection itself stays bright.
        self.canvas.coords(self._dim[0], 0, 0, self.width, top)
        self.canvas.coords(self._dim[1], 0, bottom, self.width, self.height)
        self.canvas.coords(self._dim[2], 0, top, left, bottom)
        self.canvas.coords(self._dim[3], right, top, self.width, bottom)
        self.canvas.coords(self._sel, left, top, right, bottom)
        self.canvas.itemconfigure(self._sel, state="normal")
        w, h = abs(x1 - x0), abs(y1 - y0)
        if w > 0 or h > 0:
            self.canvas.itemconfigure(self._size, text="%d × %d 像素" % (w, h), state="normal")
        else:
            self.canvas.itemconfigure(self._size, state="hidden")

    # -- events -------------------------------------------------------------
    def _on_press(self, event):
        if self.dragging:
            return
        x, y = self._to_image(event.x_root, event.y_root)
        self.start = (x, y)
        self.dragging = True
        self._set_selection(x, y, x, y)

    def _on_motion(self, event):
        if not self.dragging or self.start is None:
            return
        x, y = self._to_image(event.x_root, event.y_root)
        self._set_selection(self.start[0], self.start[1], x, y)

    def _on_release(self, event):
        if not self.dragging or self.start is None:
            return
        self.dragging = False
        x, y = self._to_image(event.x_root, event.y_root)
        x0, y0 = self.start
        self.start = None
        self._set_selection(x0, y0, x, y)
        self._finish((x0, y0, x, y))

    def _on_escape(self, _event=None):
        self._cancel()

    def _on_right_click(self, _event=None):
        self._cancel()

    def _take_focus(self):
        root = self.root
        if root is None:
            return
        try:
            root.lift()
            root.focus_force()
        except Exception:
            pass

    def _poll_escape(self):
        """Fallback Esc detection: works even if Tk never received focus."""
        if self._closed or self.root is None:
            return
        if sys.platform == "win32":
            try:
                if ctypes.windll.user32.GetAsyncKeyState(_VK_ESCAPE) & 0x8000:
                    self._cancel()
                    return
            except Exception:
                pass
        try:
            self.root.after(60, self._poll_escape)
        except Exception:
            pass

    # -- outcome ------------------------------------------------------------
    def _finish(self, bbox):
        try:
            saved = save_crop(self.image, bbox, self.origin, self.output_path)
        except Exception as exc:
            self.error = "保存截图失败：%s" % exc
            self.result = EXIT_ERROR
            self._close()
            return
        if saved is None:
            # Too small / empty: treat as cancel so the caller shows nothing.
            self.result = EXIT_CANCEL
            self._close()
            return
        self.saved_size = saved.size
        self.result = EXIT_OK
        self._close()

    def _cancel(self):
        if self._closed:
            return
        self.result = EXIT_CANCEL
        self._close()

    def _close(self):
        self._closed = True
        root = self.root
        self.root = None
        if root is not None:
            try:
                root.destroy()
            except Exception:
                pass

    # -- main ---------------------------------------------------------------
    def run(self):
        import tkinter as tk
        from PIL import ImageTk

        root = tk.Tk()
        self.root = root
        try:
            root.withdraw()
            root.title("图片转 SMILES 截图")
            root.overrideredirect(True)
            root.attributes("-topmost", True)
            try:
                root.attributes("-alpha", 1.0)
            except tk.TclError:
                pass
            root.configure(bg="black")
            # Virtual-screen coordinates: "+-1920" places the window at x=-1920
            # even on a monitor left of the primary one.
            root.geometry("%dx%d%+d%+d" % (self.width, self.height, self.origin[0], self.origin[1]))

            canvas = tk.Canvas(
                root,
                width=self.width,
                height=self.height,
                highlightthickness=0,
                bd=0,
                bg="black",
                cursor="crosshair",
            )
            canvas.pack(fill="both", expand=True)
            self.canvas = canvas
            self.photo = ImageTk.PhotoImage(self.image)
            canvas.create_image(0, 0, anchor="nw", image=self.photo)

            # Four black stippled panels dim everything outside the selection.
            self._dim = [
                canvas.create_rectangle(0, 0, 0, 0, fill="black", outline="", stipple="gray50")
                for _ in range(4)
            ]
            self._sel = canvas.create_rectangle(0, 0, 0, 0, outline="#F2A65A", width=3, state="hidden")

            hint = canvas.create_text(
                self.width // 2,
                46,
                text=HINT_TEXT,
                fill="#FFFFFF",
                font=("Microsoft YaHei UI", 15),
                anchor="center",
            )
            bbox = canvas.bbox(hint)
            if bbox:
                bg = canvas.create_rectangle(
                    bbox[0] - 18,
                    bbox[1] - 10,
                    bbox[2] + 18,
                    bbox[3] + 10,
                    fill="#12241D",
                    outline="#F2A65A",
                    width=1,
                )
                canvas.tag_lower(bg, hint)

            self._size = canvas.create_text(
                self.width // 2,
                self.height - 36,
                text="",
                fill="#FFFFFF",
                font=("Microsoft YaHei UI", 11),
                state="hidden",
            )

            self._show_full_dim()

            canvas.bind("<ButtonPress-1>", self._on_press)
            canvas.bind("<B1-Motion>", self._on_motion)
            canvas.bind("<ButtonRelease-1>", self._on_release)
            root.bind_all("<Escape>", self._on_escape)
            root.bind_all("<ButtonPress-3>", self._on_right_click)
            # Alt+F4 / window manager close => cancel (never leave a stray file).
            root.protocol("WM_DELETE_WINDOW", self._cancel)

            root.deiconify()
            root.lift()
            root.after(60, self._take_focus)
            root.after(60, self._poll_escape)
            root.mainloop()
        except Exception:
            self._close()
            raise
        finally:
            self.root = None
        return self.result


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def _parse_args(argv):
    output = None
    selftest = False
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--selftest":
            selftest = True
        elif arg == "--output":
            if i + 1 >= len(argv):
                raise ValueError("--output 缺少路径")
            output = argv[i + 1]
            i += 1
        elif arg.startswith("--output="):
            output = arg.split("=", 1)[1]
        else:
            raise ValueError("未知参数：%s" % arg)
        i += 1
    return output, selftest


def _parse_test_rect(raw):
    """Parse ``IOSM_SNIP_TEST_RECT`` ("x1,y1,x2,y2", virtual-screen px)."""
    parts = [p.strip() for p in str(raw).split(",")]
    if len(parts) != 4:
        raise ValueError("IOSM_SNIP_TEST_RECT 需要 4 个整数：x1,y1,x2,y2")
    try:
        return tuple(int(round(float(p))) for p in parts)
    except ValueError:
        raise ValueError("IOSM_SNIP_TEST_RECT 需要 4 个整数：x1,y1,x2,y2")


def _run_test_rect(output_path, raw_rect):
    """Grab one fixed rectangle (no overlay) and save it; local test hook."""
    try:
        bbox = _parse_test_rect(raw_rect)
    except ValueError as exc:
        print("[snip] %s" % exc, file=sys.stderr)
        return EXIT_ERROR
    enable_dpi_awareness()
    try:
        image, origin = grab_desktop()
        saved = save_crop(image, bbox, origin, output_path)
    except Exception as exc:
        print("[snip] 测试截图失败：%s" % exc, file=sys.stderr)
        return EXIT_ERROR
    if saved is None:
        print("[snip] 测试区域无效或小于 %dx%d。" % (MIN_SELECTION, MIN_SELECTION), file=sys.stderr)
        return EXIT_ERROR
    print(
        "[snip] 测试选区已保存：%s (%dx%d)" % (output_path, saved.size[0], saved.size[1]),
        flush=True,
    )
    return EXIT_OK


def _run_gui(output_path):
    test_rect = os.environ.get("IOSM_SNIP_TEST_RECT", "").strip()
    if test_rect:
        return _run_test_rect(output_path, test_rect)
    enable_dpi_awareness()
    try:
        image, origin = grab_desktop()
    except Exception as exc:
        print("[snip] 抓取屏幕失败：%s" % exc, file=sys.stderr)
        return EXIT_ERROR
    overlay = _Overlay(image, origin, output_path)
    try:
        code = overlay.run()
    except Exception as exc:
        print("[snip] 截图窗口异常：%s" % exc, file=sys.stderr)
        traceback.print_exc()
        return EXIT_ERROR
    if code == EXIT_OK:
        print(
            "[snip] 已保存选区：%s (%dx%d)"
            % (output_path, overlay.saved_size[0], overlay.saved_size[1]),
            flush=True,
        )
    elif code == EXIT_CANCEL:
        print("[snip] 已取消。", flush=True)
    else:
        print("[snip] %s" % (overlay.error or "截图失败"), file=sys.stderr)
    return code


def main(argv=None):
    # Keep Chinese log lines safe when stdout/stderr is a pipe (the desktop
    # shell launches us with CREATE_NO_WINDOW and does not read the output).
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        output, selftest = _parse_args(argv)
    except ValueError as exc:
        print("[snip] %s" % exc, file=sys.stderr)
        return EXIT_ERROR
    if selftest:
        try:
            return _selftest()
        except Exception as exc:
            print("[selftest] FAILED: %s" % exc, file=sys.stderr)
            traceback.print_exc()
            return EXIT_ERROR
    if not output:
        print("[snip] 缺少 --output 参数（用法：snip.py --output <png> 或 --selftest）", file=sys.stderr)
        return EXIT_ERROR
    return _run_gui(output)


if __name__ == "__main__":
    raise SystemExit(main())
