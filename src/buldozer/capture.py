"""Pictures and recordings of a viewer, as numpy RGB arrays.

Every picture is a frame the viewer itself presented, copied inside the viewer by vwin before
it reaches the screen (``vwin.FRAMES``).  So capture works while the window is covered, parked
off-screen or hidden, and while the display is off; nothing is read from the screen.

A *source* is anything with vwin's ``frame(timeout, fresh, alive)`` method: the viewer's vwin
session (``link.frames``, or ``vwin.connect(pid)`` for a viewer another process started).

Pillow (GIF) and ffmpeg (MP4) are used when present.
"""
from __future__ import annotations

import ctypes
import shutil
import struct
import subprocess
import sys
import threading
import time
import warnings
import zlib
from ctypes import wintypes as wt
from pathlib import Path

import numpy as np

__all__ = ["grab", "to_rgb", "wait_stable", "wait_settled", "Settling", "NotSettled", "save_png", "contact_sheet", "label", "resize", "Recorder",
           "Recording", "CaptureError", "is_blank", "difference"]


class CaptureError(RuntimeError):
    pass


_gdi_lock = threading.Lock()


def _libs():
    """user32 and gdi32, for drawing label text (no capture happens through them)."""
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    H = wt.HANDLE
    for dll, name, res, args in [
        (user32, "DrawTextW", ctypes.c_int, [H, wt.LPCWSTR, ctypes.c_int, ctypes.POINTER(wt.RECT), wt.UINT]),
        (gdi32, "CreateCompatibleDC", H, [H]), (gdi32, "DeleteDC", wt.BOOL, [H]),
        (gdi32, "CreateDIBSection", H, [H, ctypes.c_void_p, wt.UINT, ctypes.POINTER(ctypes.c_void_p), H, wt.DWORD]),
        (gdi32, "SelectObject", H, [H, H]), (gdi32, "DeleteObject", wt.BOOL, [H]),
        (gdi32, "GdiFlush", wt.BOOL, []), (gdi32, "SetTextColor", wt.DWORD, [H, wt.DWORD]),
        (gdi32, "SetBkMode", ctypes.c_int, [H, ctypes.c_int]),
        (gdi32, "CreateFontW", H, [ctypes.c_int] * 5 + [wt.DWORD] * 8 + [wt.LPCWSTR]),
    ]:
        f = getattr(dll, name)
        f.restype, f.argtypes = res, args
    return user32, gdi32


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG), ("biPlanes", wt.WORD),
                ("biBitCount", wt.WORD), ("biCompression", wt.DWORD), ("biSizeImage", wt.DWORD),
                ("biXPelsPerMeter", wt.LONG), ("biYPelsPerMeter", wt.LONG), ("biClrUsed", wt.DWORD),
                ("biClrImportant", wt.DWORD)]


class _Surface:
    """A top-down 32-bit DIB section selected into a memory DC (for drawing text)."""

    def __init__(self, user32, gdi32, w: int, h: int):
        self.gdi32, self.w, self.h = gdi32, w, h
        self.dc = gdi32.CreateCompatibleDC(None)
        bi = _BITMAPINFOHEADER(ctypes.sizeof(_BITMAPINFOHEADER), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
        self.bits = ctypes.c_void_p()
        self.bmp = gdi32.CreateDIBSection(self.dc, ctypes.byref(bi), 0, ctypes.byref(self.bits), None, 0)
        if not self.bmp or not self.bits:
            gdi32.DeleteDC(self.dc)
            raise CaptureError("cannot create a bitmap")
        self.old = gdi32.SelectObject(self.dc, self.bmp)

    def rgb(self) -> np.ndarray:
        self.gdi32.GdiFlush()
        raw = np.ctypeslib.as_array(ctypes.cast(self.bits, ctypes.POINTER(ctypes.c_ubyte)), (self.h, self.w, 4))
        return np.ascontiguousarray(raw[:, :, 2::-1])

    def close(self) -> None:
        self.gdi32.SelectObject(self.dc, self.old)
        self.gdi32.DeleteObject(self.bmp)
        self.gdi32.DeleteDC(self.dc)


#: DXGI formats a frame can come in: 8-bit RGBA and BGRA (UNORM, sRGB, typeless)
_RGBA = {27, 28, 29}
_BGRA = {87, 88, 90, 91, 92, 93}


def to_rgb(frame) -> np.ndarray:
    """A vwin ``Frame`` as ``H x W x 3`` uint8 RGB (the bytes are already display colours)."""
    w, h, stride, fmt = frame.width, frame.height, frame.stride, frame.format
    if fmt not in _RGBA | _BGRA:
        raise CaptureError(f"the viewer draws in DXGI format {fmt}, which is not supported")
    px = np.frombuffer(frame.data, dtype=np.uint8, count=h * stride).reshape(h, stride)[:, :w * 4].reshape(h, w, 4)
    return np.ascontiguousarray(px[:, :, :3] if fmt in _RGBA else px[:, :, 2::-1])


def grab(source, *, max_size: int | None = None, timeout: float = 10.0, fresh: int = 2, alive=None) -> np.ndarray:
    """The next frame the viewer presents, as ``H x W x 3`` uint8 RGB.

    With ``fresh=2`` (default) the frame was drawn entirely after this call started, so a
    change made just before (a camera move, an edit) is in it.  Raises :class:`CaptureError`.
    """
    try:
        frame = source.frame(timeout=timeout, fresh=fresh, alive=alive)
    except CaptureError:
        raise
    except Exception as e:  # noqa: BLE001 - vwin.VwinError, a closed session
        raise CaptureError(str(e)) from None
    return resize(to_rgb(frame), max_size)


def is_blank(image: np.ndarray) -> bool:
    """True when the picture is one single colour (a failed capture)."""
    if image.size == 0:
        return True
    return bool((image == image[0, 0]).all())


def difference(a: np.ndarray, b: np.ndarray, threshold: int = 8) -> float:
    """Fraction of pixels whose colour differs by more than ``threshold`` in some channel."""
    if a.shape != b.shape:
        return 1.0
    d = np.abs(a.astype(np.int16) - b.astype(np.int16)).max(axis=2)
    return float((d > threshold).mean())


def resize(image: np.ndarray, max_size: int | None) -> np.ndarray:
    """Shrink so that the long side is at most ``max_size`` (box filter, then nearest)."""
    h, w = image.shape[:2]
    if not max_size or max(h, w) <= max_size:
        return image
    scale = max_size / max(h, w)
    nw, nh = max(1, round(w * scale)), max(1, round(h * scale))
    k = max(1, min(w // nw, h // nh))
    if k > 1:
        hh, ww = h // k * k, w // k * k
        image = image[:hh, :ww].reshape(hh // k, k, ww // k, k, 3).mean(axis=(1, 3)).astype(np.uint8)
        h, w = image.shape[:2]
    ys = np.minimum((np.arange(nh) + 0.5) * h / nh, h - 1).astype(np.intp)
    xs = np.minimum((np.arange(nw) + 0.5) * w / nw, w - 1).astype(np.intp)
    return np.ascontiguousarray(image[ys][:, xs])


class NotSettled(UserWarning):
    """The picture was still changing when the time to wait for it was over."""


class Settling:
    """Decides from a run of frames whether the picture has stopped changing.

    Single pixels are no use: leaves, rain and water never hold still, and brightness that creeps
    towards its end changes less from frame to frame than they do.  So frames are reduced to blocks
    of 32 pixels, and the mean of the older half of the last ``WINDOW`` seconds is compared with
    that of the newer half, which averages the flicker out.  Settled means that

    * brightness and contrast of the blocks agree, on average and in all but a few blocks (a small
      part still moving or loading), and
    * the brightness of the whole picture is flat, or nearly so over the longer ``LONG`` seconds:
      the eye adaptation creeps by as little as half a level a second and then stops.

    The limits are in levels of 0 to 255 and come from recordings (docs/buldozer.md).
    """

    WINDOW, LONG = 1.2, 3.0
    BRIGHTNESS, CONTRAST = 0.5, 0.7                 # mean difference over all blocks
    LOCAL, LOCAL_SHARE = 6.0, 0.005                 # a block has changed; share of blocks that may
    FLAT, NEARLY_FLAT = 0.05, 0.4                   # drift of the whole picture

    def __init__(self, window: float = WINDOW):
        self.window = float(window)
        self._seen: list[tuple] = []                # (time, block brightness, block contrast, brightness)

    @staticmethod
    def reduce(image: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Brightness and contrast of the picture in 16-pixel cells."""
        h, w = image.shape[0] // 16 * 16, image.shape[1] // 16 * 16
        if not h or not w:
            raise ValueError("the picture is too small")
        grey = image[:h, :w].astype(np.uint16).sum(axis=2).astype(np.float32) / 3
        cells = grey.reshape(h // 16, 16, w // 16, 16)
        return cells.mean((1, 3)), cells.std((1, 3))

    @staticmethod
    def _blocks(cells: np.ndarray) -> np.ndarray:
        h, w = cells.shape[0] // 2 * 2, cells.shape[1] // 2 * 2
        return cells[:h, :w].reshape(h // 2, 2, w // 2, 2).mean((1, 3)) if h and w else cells

    def add(self, when: float, image: np.ndarray) -> bool:
        """Take in the frame seen at ``when`` (seconds); True when the picture has settled."""
        return self.add_cells(when, *self.reduce(image))

    def add_cells(self, when: float, brightness: np.ndarray, contrast: np.ndarray) -> bool:
        if self._seen and self._seen[-1][1].shape != self._blocks(brightness).shape:
            self._seen.clear()                      # the window was resized
        self._seen.append((when, self._blocks(brightness), self._blocks(contrast), float(brightness.mean())))
        while len(self._seen) > 4 and when - self._seen[0][0] > max(self.window, self.LONG) + 1:
            self._seen.pop(0)
        halves = self._halves(self.window)
        if halves is None:
            return False
        older, newer = halves
        d = np.abs(np.mean([f[1] for f in older], axis=0) - np.mean([f[1] for f in newer], axis=0))
        k = np.abs(np.mean([f[2] for f in older], axis=0) - np.mean([f[2] for f in newer], axis=0))
        if d.mean() >= self.BRIGHTNESS or k.mean() >= self.CONTRAST or (d > self.LOCAL).mean() > self.LOCAL_SHARE:
            return False
        return self._drift(halves) < self.FLAT or self._drift(self._halves(self.LONG)) < self.NEARLY_FLAT

    def _halves(self, seconds: float):
        now = self._seen[-1][0]
        if now - self._seen[0][0] < seconds:
            return None
        older = [f for f in self._seen if now - seconds <= f[0] < now - seconds / 2]
        newer = [f for f in self._seen if f[0] >= now - seconds / 2]
        if len(older) > 1 and len(newer) > 1:
            return older, newer
        # a slow viewer (or a big picture): the last four frames, which then span more than that
        last = self._seen[-4:]
        return (last[:2], last[2:]) if len(last) == 4 else None

    @staticmethod
    def _drift(halves) -> float:
        if halves is None:
            return float("inf")
        older, newer = (sum(f[3] for f in half) / len(half) for half in halves)
        return abs(older - newer)


def wait_settled(source, timeout: float = 15.0, *, interval: float = 0.06, window: float = Settling.WINDOW,
                 **kw) -> tuple[np.ndarray, bool]:
    """Grab until the picture has stopped changing (see :class:`Settling`).

    Returns the last frame and whether it had settled; after ``timeout`` seconds the frame comes
    back as it is, with False.  Takes ``window`` seconds at least, so ``timeout`` must be longer;
    less than the usual 1.2 only suits scenes whose light and textures are known to be still.
    Raises :class:`CaptureError` when the viewer stops giving frames.
    """
    deadline = time.monotonic() + timeout
    max_size, fresh, alive = kw.pop("max_size", None), kw.pop("fresh", 2), kw.get("alive")
    rule = Settling(window)
    cur = None
    while True:
        began = time.monotonic()
        err: Exception | None = None
        try:
            cur = grab(source, timeout=max(1.0, deadline - began), fresh=fresh, **kw)
            fresh = 1                               # the first frame came after the change, so do the rest
        except CaptureError as e:
            err = e
            if alive is not None and not alive():
                raise
        else:
            if rule.add(time.monotonic(), cur):
                return resize(cur, max_size), True
        if time.monotonic() >= deadline:
            if err is not None:                     # never an old frame for a viewer that has stopped
                raise err
            return resize(cur, max_size), False
        time.sleep(max(0.005, interval - (time.monotonic() - began)))


def warn_not_settled(timeout: float) -> None:
    """Warn with :class:`NotSettled`, at the line outside this package that asked for the picture."""
    here = str(Path(__file__).parent)
    frame, level = sys._getframe(1), 2
    while frame is not None and frame.f_code.co_filename.startswith(here):
        frame, level = frame.f_back, level + 1
    warnings.warn(f"the picture was not seen to settle within {timeout:g} s", NotSettled, stacklevel=level)


def wait_stable(source, timeout: float = 15.0, **kw) -> np.ndarray:
    """:func:`wait_settled`, but only the frame; warns with :class:`NotSettled` when time ran out."""
    image, settled = wait_settled(source, timeout, **kw)
    if not settled:
        warn_not_settled(timeout)
    return image


# ------------------------------------------------------------------------------------------
# files
# ------------------------------------------------------------------------------------------

def png_bytes(image: np.ndarray) -> bytes:
    img = np.ascontiguousarray(image, dtype=np.uint8)
    if img.ndim != 3 or img.shape[2] != 3:
        raise ValueError("expected an H x W x 3 image")
    h, w = img.shape[:2]
    raw = np.empty((h, w * 3 + 1), dtype=np.uint8)
    raw[:, 0] = 0
    raw[:, 1:] = img.reshape(h, w * 3)

    def chunk(tag: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", zlib.crc32(tag + body))

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw.tobytes(), 6)) + chunk(b"IEND", b""))


def save_png(image: np.ndarray, path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(png_bytes(image))
    return path


def _text_mask(text: str, height: int) -> np.ndarray | None:
    """Coverage mask (0..255) of one line of text, drawn with GDI; None when GDI is unavailable."""
    try:
        user32, gdi32 = _libs()
    except Exception:  # noqa: BLE001 - not on Windows
        return None
    w = max(8, int(len(text) * height * 0.75) + 8)
    with _gdi_lock:
        surf = _Surface(user32, gdi32, w, height + 4)
        try:
            font = gdi32.CreateFontW(-height, 0, 0, 0, 600, 0, 0, 0, 0, 0, 0, 4, 0, "Segoe UI")
            old = gdi32.SelectObject(surf.dc, font)
            gdi32.SetTextColor(surf.dc, 0x00FFFFFF)
            gdi32.SetBkMode(surf.dc, 1)
            rect = wt.RECT(2, 0, w, height + 4)
            user32.DrawTextW(surf.dc, text, -1, ctypes.byref(rect), 0x0020 | 0x0800)   # single line, no prefix
            mask = surf.rgb()[:, :, 0].copy()
            gdi32.SelectObject(surf.dc, old)
            gdi32.DeleteObject(font)
        finally:
            surf.close()
    cols = np.flatnonzero(mask.max(axis=0))
    return mask[:, :cols[-1] + 3] if cols.size else None


def label(image: np.ndarray, text: str, *, size: int = 16, corner: str = "tl") -> np.ndarray:
    """A copy of the picture with ``text`` on a dark strip in a corner (``tl``, ``bl``)."""
    out = image.copy()
    mask = _text_mask(text, size)
    if mask is None:
        return out
    mh, mw = min(mask.shape[0], out.shape[0]), min(mask.shape[1], out.shape[1])
    y0 = 0 if corner[0] == "t" else out.shape[0] - mh
    region = out[y0:y0 + mh, :mw].astype(np.float32) * 0.35
    a = (mask[:mh, :mw].astype(np.float32) / 255.0)[:, :, None]
    out[y0:y0 + mh, :mw] = (region * (1 - a) + 255.0 * a).astype(np.uint8)
    return out


def contact_sheet(frames, cols: int = 4, labels=None, *, cell: int | None = None, pad: int = 4) -> np.ndarray:
    """Tile pictures into one, ``cols`` per row, optionally labelled; ``cell`` caps the tile's long side."""
    frames = [resize(f, cell) for f in frames]
    if not frames:
        raise ValueError("no frames")
    if labels is not None:
        frames = [label(f, str(t)) if t else f for f, t in zip(frames, labels)]
    h = max(f.shape[0] for f in frames)
    w = max(f.shape[1] for f in frames)
    cols = max(1, min(cols, len(frames)))
    rows = -(-len(frames) // cols)
    sheet = np.full((rows * h + (rows + 1) * pad, cols * w + (cols + 1) * pad, 3), 24, dtype=np.uint8)
    for i, f in enumerate(frames):
        y = pad + (i // cols) * (h + pad)
        x = pad + (i % cols) * (w + pad)
        sheet[y:y + f.shape[0], x:x + f.shape[1]] = f
    return sheet


# ------------------------------------------------------------------------------------------
# recording
# ------------------------------------------------------------------------------------------

class Recording:
    """Frames with their capture times (seconds from the start)."""

    def __init__(self, frames: list[np.ndarray], times: list[float], fps: float = 10.0):
        self.frames, self.times, self.fps = frames, times, fps

    def __len__(self) -> int:
        return len(self.frames)

    @property
    def duration(self) -> float:
        return self.times[-1] if self.times else 0.0

    def sheet(self, n: int = 8, cols: int = 4, *, cell: int | None = None) -> np.ndarray:
        """Contact sheet of ``n`` frames spread evenly over the recording, labelled with their time."""
        if not self.frames:
            raise ValueError("empty recording")
        idx = sorted({round(i) for i in np.linspace(0, len(self.frames) - 1, min(n, len(self.frames)))})
        return contact_sheet([self.frames[i] for i in idx], cols, [f"t={self.times[i]:.1f}s" for i in idx], cell=cell)

    def save(self, path) -> Path:
        """Write the recording; the format follows what is installed.

        ``.mp4`` needs ffmpeg on PATH; without it, and for ``.gif``, a GIF is written with Pillow;
        without Pillow a folder of numbered PNG files is written.  Returns what was written.
        """
        path = Path(path)
        if not self.frames:
            raise ValueError("empty recording")
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.suffix.lower() == ".mp4":
            ff = shutil.which("ffmpeg")
            if ff:
                h, w = self.frames[0].shape[:2]
                w2, h2 = w // 2 * 2, h // 2 * 2
                p = subprocess.Popen([ff, "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s",
                                      f"{w2}x{h2}", "-r", f"{self.fps:g}", "-i", "-", "-pix_fmt", "yuv420p",
                                      str(path)], stdin=subprocess.PIPE)
                for f in self.frames:
                    p.stdin.write(np.ascontiguousarray(f[:h2, :w2]).tobytes())
                p.stdin.close()
                if p.wait() == 0:
                    return path
            path = path.with_suffix(".gif")
        if path.suffix.lower() == ".gif":
            try:
                from PIL import Image
            except ImportError:
                path = path.with_suffix("")
            else:
                gaps = np.diff(self.times) if len(self.times) > 1 else np.array([1.0 / self.fps])
                durations = [max(20, int(round(g * 1000))) for g in gaps] + [max(20, int(1000 / self.fps))]
                imgs = [Image.fromarray(f).quantize(colors=128, method=Image.Quantize.FASTOCTREE, dither=0)
                        for f in self.frames]
                imgs[0].save(path, save_all=True, append_images=imgs[1:], duration=durations[:len(imgs)], loop=0,
                             optimize=False)
                return path
        path.mkdir(parents=True, exist_ok=True)
        for i, f in enumerate(self.frames):
            save_png(f, path / f"frame_{i:04d}.png")
        return path


class Recorder:
    """Grabs a viewer's frames at a fixed rate on a background thread."""

    def __init__(self, source, fps: float = 10, max_size: int | None = 640, **grab_kw):
        self.source, self.fps, self.max_size, self._kw = source, float(fps), max_size, grab_kw
        self.frames: list[np.ndarray] = []
        self.times: list[float] = []
        self.dropped = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> "Recorder":
        if self._thread:
            raise RuntimeError("already recording")
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="buldozer-recorder", daemon=True)
        self._thread.start()
        return self

    def _run(self) -> None:
        t0 = time.monotonic()
        n = 0
        while not self._stop.is_set():
            try:
                img = grab(self.source, max_size=self.max_size, fresh=1, **self._kw)
            except CaptureError:
                self.dropped += 1
            else:
                self.frames.append(img)
                self.times.append(time.monotonic() - t0)
            n += 1
            delay = t0 + n / self.fps - time.monotonic()
            if delay > 0:
                self._stop.wait(delay)
            else:
                n = int((time.monotonic() - t0) * self.fps)     # running late: skip slots

    def stop(self) -> Recording:
        self._stop.set()
        if self._thread:
            self._thread.join(5.0)
            self._thread = None
        return Recording(self.frames, self.times, self.fps)

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()
