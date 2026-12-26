"""Drive the engine's editor viewer ("Buldozer") from Python.  Windows only.

Two unrelated links exist (see docs/formats/buldozer.md):

* :class:`TerrainLink` - what a terrain editor uses: a byte stream over two anonymous pipes
  (load a world region, create/move/destroy objects, edit heights, read the user's edits back);
* :class:`ObjectLink` - what a model editor uses: window messages plus shared memory
  (show a model, set animation controllers, time of day and weather).

Both start their own viewer process and only ever talk to that process, so any number of
links can run side by side.  A third link, the **script channel** (:class:`ScriptChannel`),
comes with either: a small script loaded into the viewer that answers request files in the
viewer's profile folder - it aims the camera (``link.set_view``), which neither built-in link
can.

    from buldozer import BuldozerConfig, ObjectLink
    with ObjectLink(BuldozerConfig.detect()) as link:
        link.show(r"dz\\structures\\residential\\houses\\house_1w01.p3d")
        image = link.screenshot()
"""
from __future__ import annotations

import os
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol, runtime_checkable

import numpy as np

__all__ = ["BuldozerConfig", "BuldozerLink", "BuldozerError", "NotRunning", "Timeout", "Lost",
           "ProtocolMismatch", "Unsupported", "TerrainLink", "ObjectLink", "Environment", "capture",
           "ScriptChannel", "ScriptError", "View", "ViewerInfo", "running_viewers", "cleanup", "profile_root",
           "World", "read_world", "make_objects", "__version__"]

__version__ = "0.0.3"


class BuldozerError(Exception):
    """Base class of everything this package raises."""


class NotRunning(BuldozerError):
    """The link has no viewer (not launched yet, or already closed)."""


class Timeout(BuldozerError):
    """The viewer did not answer in time."""


class Lost(BuldozerError):
    """The viewer process went away (closed by the user or crashed)."""


class ProtocolMismatch(BuldozerError):
    """The viewer said something this implementation does not understand."""


class Unsupported(BuldozerError):
    """The retail viewer does not honour this part of the link (see docs/formats/buldozer.md)."""


_EXE_ENV = "BULDOZER_EXE"
_WORKDIR_ENV = "BULDOZER_WORKDIR"
_EXE_NAMES = ("DayZDiag_x64.exe",)


def _steam_libraries() -> list[Path]:
    """Steam library folders, read (never written) from the registry and libraryfolders.vdf."""
    roots: list[Path] = []
    try:
        import winreg
        for hive, key in ((winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam"),
                          (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam")):
            try:
                with winreg.OpenKey(hive, key) as k:
                    for value in ("SteamPath", "InstallPath"):
                        try:
                            roots.append(Path(winreg.QueryValueEx(k, value)[0]))
                        except OSError:
                            pass
            except OSError:
                pass
    except ImportError:
        pass
    libs: list[Path] = []
    for r in roots:
        libs.append(r)
        vdf = r / "steamapps" / "libraryfolders.vdf"
        try:
            import re
            for m in re.finditer(r'"path"\s+"([^"]+)"', vdf.read_text(encoding="utf-8", errors="replace")):
                libs.append(Path(m.group(1).replace("\\\\", "\\")))
        except OSError:
            pass
    seen, out = set(), []
    for p in libs:
        key = str(p).lower().rstrip("\\/")
        if key not in seen:
            seen.add(key)
            out.append(p)
    return out


from .scene import SceneControls  # noqa: E402 - needs the exceptions above


@dataclass
class BuldozerConfig:
    """How to start a viewer.

    ``exe``      the diagnostic game executable; ``workdir`` its working directory (the work
    drive holding the unpacked game data, normally ``P:\\``); ``cfg`` an optional ``-cfg=`` file;
    ``profile`` the ``-profiles=`` folder, an absolute path (None: every link picks its own free
    ``<profile_root>\\viewer_<n>``); ``profile_root`` where those live (None:
    ``BULDOZER_PROFILES``, else ``%LOCALAPPDATA%\\python-buldozer`` - never the work
    drive); ``size`` the client size in pixels; ``position`` the window's top-left corner on the
    desktop (None: wherever Windows puts it).

    ``script`` (default on) loads the script channel's mod into the viewer (``-mod=``, merged
    with a ``-mod=`` given in ``extra_args``): see :class:`ScriptChannel` and ``link.set_view``.

    ``background`` (default on) keeps the viewer out of the user's way: its window is parked
    off-screen, never activated by this package, and the focus it takes when it starts is
    handed straight back to the window that had it.  Capture still works there.  With
    ``background=False`` the viewer is an ordinary visible window at ``position``.

    A background viewer is kept *inactive* ("asleep"): an active viewer keeps moving the
    user's mouse pointer to the middle of its own window, and this package never touches the
    pointer to undo that.  The price (observed, see docs/formats/buldozer.md): an inactive
    viewer may not swap the viewed model and may show a freshly loaded world as untextured
    boxes.  ``allow_focus=True`` lets the links wake the viewer where that was observed to be
    needed - while a world loads, and while a model is swapped plus ``settle`` seconds - at
    the price of **the viewer moving the mouse pointer during those moments**.
    ``link.disturbance()`` reports what the viewer was seen doing to the desktop.

    vwin removes that trade-off: the viewer always runs inside its virtual window environment,
    in which it believes it is active and owns the pointer while the real pointer and focus
    are out of its reach.  vwin also copies the frames the viewer presents (``vwin.FRAMES``):
    every picture this package takes comes from there, so pictures work while the window is
    off-screen and while the display is off.  Only ``DayZDiag_x64.exe`` is ever run that way
    - never the retail game, which is protected by anti-cheat software.
    """

    exe: Path
    workdir: Path
    cfg: Path | None = None
    profile: Path | None = None
    size: tuple[int, int] = (1280, 720)
    position: tuple[int, int] | None = None
    background: bool = True
    allow_focus: bool = False
    settle: float = 2.5
    extra_args: list[str] = field(default_factory=list)
    profile_root: Path | None = None
    script: bool = True

    @classmethod
    def detect(cls) -> "BuldozerConfig":
        """Find the viewer executable and the work drive.

        ``BULDOZER_EXE`` and ``BULDOZER_WORKDIR`` override the search; otherwise the
        Steam libraries are searched for ``DayZ\\DayZDiag_x64.exe`` and ``P:\\`` is the work drive.
        Raises :class:`NotRunning` when no executable is found.
        """
        exe = None
        env = os.environ.get(_EXE_ENV)
        if env:
            exe = Path(env)
        else:
            for lib in _steam_libraries():
                for name in _EXE_NAMES:
                    cand = lib / "steamapps" / "common" / "DayZ" / name
                    if cand.is_file():
                        exe = cand
                        break
                if exe:
                    break
        if exe is None or not exe.is_file():
            raise NotRunning(f"viewer executable not found (set {_EXE_ENV})")
        workdir = Path(os.environ.get(_WORKDIR_ENV, "P:\\"))
        if not workdir.is_dir():
            raise NotRunning(f"work drive {workdir} not found (set {_WORKDIR_ENV})")
        return cls(exe=exe, workdir=workdir)


@runtime_checkable
class BuldozerLink(Protocol):
    """What both links have in common."""

    pid: int
    hwnd: int

    def launch(self) -> None: ...
    def close(self) -> None: ...
    def is_alive(self) -> bool: ...
    def wait_ready(self, timeout: float = 30.0) -> None: ...
    def screenshot(self, **kw) -> np.ndarray: ...
    def record(self, seconds: float, fps: float = 10, **kw): ...


class _LinkBase(SceneControls):
    """Process, window and capture handling shared by the two links."""

    #: arguments every viewer gets (the link kind adds its own)
    BASE_ARGS = ("-buldozer", "-window", "-nopause", "-noAsserts", "-name=Buldozer")
    KIND_ARGS: tuple[str, ...] = ()

    def __init__(self, config: BuldozerConfig | None = None):
        if sys.platform != "win32":
            raise BuldozerError("the viewer links need Windows")
        self.config = config or BuldozerConfig.detect()
        self.pid = 0
        self.hwnd = 0
        self.profile: Path | None = None
        self.launch_time = 0.0
        self._proc = None
        self._msgwin = None
        self._profile_lock = None
        self._script = None
        self._last_view = None              # (position, yaw, pitch, roll) of the last set_view
        self._last_fov = None
        self.mod_folder: Path | None = None
        self._lock = threading.RLock()
        self._guard = None
        self.ready_time = 0.0

    # -- life cycle -----------------------------------------------------------------------
    def _extra_launch_args(self) -> list[str]:
        return []

    def command_line(self) -> list[str]:
        c = self.config
        args = [*self.BASE_ARGS, *self.KIND_ARGS, f"-profiles={self.profile}", f"-x={c.size[0]}", f"-y={c.size[1]}"]
        if c.cfg:
            args.append(f"-cfg={c.cfg}")
        args = [*args, *self._extra_launch_args(), *c.extra_args]
        if self.mod_folder is not None:
            from .profiles import merge_mod_args
            args = merge_mod_args(args, self.mod_folder)
        return args

    #: what ``viewer.json`` calls this kind of viewer
    KIND = "viewer"

    def launch(self) -> None:
        """Start the viewer and return as soon as the process exists (see :meth:`wait_ready`)."""
        from . import _win32
        with self._lock:
            if self._proc is not None:
                raise BuldozerError("already launched")
            from . import profiles
            root = profiles.profile_root(self.config.profile_root)
            self._profile_lock = profiles.ProfileClaim(root, self.config.profile)
            self.profile = self._profile_lock.path
            profiles.clear_channel_files(self.profile)
            self._prune_logs()
            self._script = None
            try:
                self.mod_folder = profiles.install_mod(root) if self.config.script else None
                self._msgwin = _win32.MessageWindow()
                self._before_launch()
                self._proc = _win32.spawn(self.config.exe, self.command_line(), cwd=self.config.workdir,
                                          show=4 if self.config.background else None,
                                          before_resume=self._shim_hook())
                if self.config.background:
                    self._guard = _win32.FocusGuard(self._proc.pid, allow_focus=self.config.allow_focus)
                info = _win32.process_info(self._proc.pid) or {}
                profiles.write_viewer_json(self.profile, {
                    "pid": self._proc.pid, "created": info.get("created", 0),
                    "exe": info.get("exe") or str(self.config.exe), "kind": self.KIND,
                    "started_at": profiles.now_text(), "owner_pid": os.getpid(),
                    "script": bool(self.config.script), "mod": str(self.mod_folder or "")})
            except Exception:
                self._teardown()
                raise
            self.pid = self._proc.pid
            self.launch_time = time.monotonic()

    def _before_launch(self) -> None:
        pass

    #: the only executable that is ever run inside vwin (the retail game runs anti-cheat software)
    SHIM_EXE = "DayZDiag_x64.exe"

    def _shim_hook(self):
        """The function that loads vwin, with its frame copy, into the suspended viewer."""
        exe_name = Path(self.config.exe).name
        if exe_name.lower() != self.SHIM_EXE.lower():
            raise BuldozerError(f"only {self.SHIM_EXE} can be run as the viewer, not {exe_name}")
        import vwin
        if not vwin.dll_path().is_file():
            raise BuldozerError(f"the vwin package is installed without its DLL ({vwin.dll_path()})")
        if not hasattr(vwin, "FRAMES"):
            raise BuldozerError("the installed vwin cannot copy frames: update vwin")

        def hook(process_handle):
            try:
                return vwin.attach(process_handle, allow=[self.SHIM_EXE], flags=vwin.DEFAULT | vwin.FRAMES)
            except vwin.VwinError as e:
                raise BuldozerError(f"vwin: {e}") from e
        return hook

    @property
    def frames(self):
        """The viewer's vwin session: the source every picture is read from (``frame()``)."""
        shim = self._proc.shim if self._proc is not None else None
        if shim is None:
            raise NotRunning("the viewer has not been launched")
        return shim

    def _shim_report(self) -> dict:
        shim = self._proc.shim if self._proc is not None else None
        return {"shim": shim.stats()} if shim is not None else {}

    def _teardown(self) -> None:
        guard, self._guard = getattr(self, "_guard", None), None
        shim_report = {}
        if self._proc is not None:
            self._proc.close()
            shim_report = self._shim_report()
            self._proc = None
        if guard is not None:
            guard.stop()                  # after the viewer is gone: nothing can move the pointer again
            self._last_disturbance = {"background": True, **guard.report(), **shim_report}
        if self._msgwin is not None:
            self._msgwin.close()
            self._msgwin = None
        if self._profile_lock is not None:
            # the viewer is gone: tidy the folder before letting it go
            from . import profiles
            profiles.clear_channel_files(self.profile)
            try:
                (self.profile / profiles.VIEWER_JSON).unlink()
            except OSError:
                pass
            self._prune_logs()
            self._profile_lock.release()
            self._profile_lock = None
        self._script = None
        self.hwnd = 0

    def _ask_quit(self) -> None:
        """Politely ask the viewer to exit (overridden per link)."""

    def close(self, timeout: float = 3.0) -> None:
        """Stop the viewer (asked first, killed if it does not go) and release everything."""
        with self._lock:
            if self._proc is not None and self._proc.is_alive():
                try:
                    if self._guard is not None:
                        self._guard.sleep()
                    self._ask_quit()
                    self._proc.wait(timeout)
                except Exception:  # noqa: BLE001 - closing must not fail
                    pass
            self._teardown()

    def is_alive(self) -> bool:
        return self._proc is not None and self._proc.is_alive()

    def _check(self) -> None:
        if self._proc is None:
            raise NotRunning("the viewer has not been launched")
        if not self._proc.is_alive():
            raise Lost(f"the viewer process {self.pid} has exited (code {self._proc.exit_code()})")

    def _find_window(self, timeout: float) -> int:
        from . import _win32
        deadline = time.monotonic() + timeout
        while True:
            self._check()
            for h in _win32.windows_of_pid(self.pid):
                w, hgt = _win32.client_size(h)
                # the start-up splash is a small dialog; the viewer window is the big one
                if w >= 320 and hgt >= 200 and _win32.window_class(h) != "#32770":
                    return h
            if time.monotonic() >= deadline:
                raise Timeout(f"the viewer showed no window within {timeout:.0f} s")
            time.sleep(0.1)

    def wait_ready(self, timeout: float = 30.0, *, picture: bool = True) -> None:
        """Block until the viewer has a window, answers its link (and the script channel, when
        on) and is drawing.  With ``picture=False`` the drawing check is skipped."""
        from . import _win32, capture
        deadline = time.monotonic() + timeout
        self._check()
        if not self.hwnd:
            self.hwnd = self._find_window(timeout)
            if self._guard is not None:
                self._guard.hwnd = self.hwnd
            elif self.config.position is not None:
                _win32.move_window(self.hwnd, *self.config.position)
        self._wait_link(deadline)
        if self.config.script:
            try:
                self.script.ready(max(0.1, deadline - time.monotonic()))
            except Timeout as e:
                errors = self.script_errors()
                raise Timeout(f"{e}; script errors: {errors[:6]}" if errors else str(e)) from None
        # drawing: a frame that is not a single colour
        while picture:
            self._check()
            try:
                if not capture.is_blank(capture.grab(self.frames, max_size=320, fresh=1,
                                                     timeout=max(1.0, deadline - time.monotonic()),
                                                     alive=self.is_alive)):
                    break
            except capture.CaptureError:
                pass
            if time.monotonic() >= deadline:
                raise Timeout(f"the viewer drew nothing within {timeout:.0f} s")
            time.sleep(0.25)
        self.ready_time = time.monotonic() - self.launch_time

    def _wake(self, seconds: float | None = None, exact: bool = False) -> None:
        """Background mode: let the viewer be active for a while (see :class:`BuldozerConfig`)."""
        if self._guard is not None:
            self._guard.hwnd = self.hwnd
            self._guard.wake(self.config.settle if seconds is None else seconds, exact)

    def disturbance(self) -> dict:
        """What the viewer was seen doing to the user's desktop so far (background mode): how often
        it took the foreground (and how long until that was handed back), how often the pointer
        was seen jumping to a desktop corner or its clip rectangle changing (neither is undone),
        and for how long the viewer was awake."""
        if self._guard is None:
            return getattr(self, "_last_disturbance", {"background": False})
        return {"background": True, **self._guard.report(), **self._shim_report()}

    def _wait_link(self, deadline: float) -> None:
        pass

    # -- script channel -------------------------------------------------------------------
    @property
    def script(self):
        """The :class:`ScriptChannel` of this viewer (``BuldozerConfig.script`` must be on)."""
        if not self.config.script:
            raise Unsupported("the script channel is off (BuldozerConfig.script=False)")
        if self.profile is None or self._proc is None:
            raise NotRunning("the viewer has not been launched")
        if self._script is None:
            from .script import ScriptChannel
            self._script = ScriptChannel(self.profile, alive=self.is_alive)
        return self._script

    def set_view(self, position, *, look_at=None, yaw=None, pitch=None, roll: float = 0.0, fov=None,
                 postype: str = "agl"):
        """Put the viewer's camera at ``position`` (x, y, z metres; the model viewer
        stands its model at about (512, 50, 512)) looking at ``look_at`` or along ``yaw`` (degrees clockwise from north) and
        ``pitch`` (degrees, negative looks down); ``fov`` in radians.  ``position`` may instead
        be a camera object with ``position``, ``target`` and ``fov``, given alone.  Without
        an orientation the current one is kept.

        ``postype`` says what y counts from in ``position`` and in ``look_at``, each at its own
        spot: ``"agl"`` the ground or the sea's surface, ``"agls"`` the highest roof, bridge or pier
        there, ``"atl"`` the terrain or the sea floor, ``"asl"`` world height 0, ``"aslw"`` the sea's
        surface.  Camera objects always hold world heights.  So does the :class:`View` returned, the
        one now in force; pass it as ``position`` to go back to it."""
        from .script import view_arguments
        position, look_at = self._world_heights(position, look_at, postype)
        pos, yaw, pitch, roll, fov = view_arguments(position, look_at, yaw, pitch, roll, fov, current=self.view)
        if fov is None:
            fov = self._last_fov
        v = self.script.set_view(pos, yaw, pitch, roll, fov)
        self._last_view = (pos, yaw, pitch, roll)
        if fov is not None:
            self._last_fov = fov
        return v

    def view(self):
        """The view in force: the script's camera, or the editor's own (``View.owner``)."""
        return self.script.view()

    def release_view(self) -> dict:
        """Switch the script's camera off.  The view stays where it was (the editor camera does
        not take over again)."""
        self._last_view = None
        return self.script.release()

    def shoot(self, position, *, look_at=None, yaw=None, pitch=None, roll: float = 0.0, fov=None,
              postype: str = "agl", **capture):
        """:meth:`set_view`, then a settled screenshot (``capture`` goes to :meth:`screenshot`)."""
        self.set_view(position, look_at=look_at, yaw=yaw, pitch=pitch, roll=roll, fov=fov,
                      **({"postype": postype} if postype != "agl" else {}))
        capture.setdefault("stable", True)
        return self.screenshot(**capture)

    def _reapply_view(self, attempts: int = 4):
        """Set the last view again (the model viewer drops the script's camera with every model).
        Returns the view, or None when there is nothing to re-apply."""
        if self._last_view is None or not self.config.script:
            return None
        pos, yaw, pitch, roll = self._last_view
        v = None
        for _ in range(attempts):
            self.script.set_view(pos, yaw, pitch, roll, self._last_fov)
            self.script.ping()                         # at least a frame later ...
            v = self.script.view()
            if v.owner == "script":                    # ... the camera is still ours
                break
        return v

    # -- capture --------------------------------------------------------------------------
    #: whether the last ``screenshot(stable=True)`` had settled
    settled: bool | None = None

    def screenshot(self, *, stable: bool = False, timeout: float | None = None, **kw) -> np.ndarray:
        """The viewer's next frame as ``H x W x 3`` uint8, drawn after this call started.

        ``stable=True`` waits until it has stopped changing: textures loaded, brightness adapted.
        That takes 1.2 to about 11 seconds.  After ``timeout`` (15, or 10 without ``stable``) the
        frame comes back as it is and ``settled`` is False; a :class:`capture.NotSettled` warning
        says so too, which Python shows once per line of code."""
        from . import capture
        if stable:
            timeout = 15.0 if timeout is None else timeout
            image, settled = self.screenshot_settled(timeout, **kw)
            if not settled:
                capture.warn_not_settled(timeout)
            return image
        return self._captured(capture.grab, 10.0 if timeout is None else timeout, kw)

    def screenshot_settled(self, timeout: float = 15.0, **kw) -> tuple[np.ndarray, bool]:
        """``screenshot(stable=True)`` as ``(picture, whether it had settled)``, without the warning."""
        from . import capture
        image, self.settled = self._captured(capture.wait_settled, timeout, kw)
        return image, self.settled

    def _captured(self, take, timeout: float, kw: dict):
        from . import capture
        self._check()
        kw.setdefault("alive", self.is_alive)
        try:
            return take(self.frames, timeout=timeout, **kw)
        except capture.CaptureError as e:
            self._check()
            raise BuldozerError(f"capture failed: {e}") from None

    def record(self, seconds: float, fps: float = 10, **kw):
        """Record the viewer's frames for ``seconds``; returns a :class:`capture.Recording`."""
        rec = self.recorder(fps=fps, **kw).start()
        time.sleep(seconds)
        return rec.stop()

    def recorder(self, fps: float = 10, **kw):
        """A not yet started :class:`capture.Recorder` of this viewer (``with link.recorder() as r:``)."""
        from . import capture
        self._check()
        kw.setdefault("alive", self.is_alive)
        return capture.Recorder(self.frames, fps=fps, **kw)

    # -- logs -----------------------------------------------------------------------------
    def _prune_logs(self) -> None:
        """Every run leaves report, script-log and (after a crash) dump files in the profile
        folder; keep the newest few of each kind.  Only files in a folder this link claimed."""
        from .profiles import prune
        if self.profile is not None:
            prune(self.profile)

    def script_errors(self, mine: bool = True) -> list[str]:
        """``(E)`` lines of the newest script log in the profile; with ``mine`` only those naming
        the channel's script (a script that fails to compile freezes the viewer silently; the
        vanilla scripts log errors of their own on every start)."""
        if not self.profile:
            return []
        logs = sorted(self.profile.glob("script_*.log"), key=lambda p: p.stat().st_mtime)
        if not logs:
            return []
        lines = [ln for ln in logs[-1].read_text(encoding="utf-8", errors="replace").splitlines() if "(E)" in ln]
        return [ln for ln in lines if "buldozer_channel" in ln.lower()] if mine else lines

    def log_tail(self, lines: int = 40) -> str:
        """The end of the viewer's newest report file in its profile folder (for diagnostics)."""
        if not self.profile:
            return ""
        rpts = sorted(self.profile.glob("*.RPT"), key=lambda p: p.stat().st_mtime)
        if not rpts:
            return ""
        text = rpts[-1].read_text(encoding="utf-8", errors="replace").splitlines()
        return "\n".join(text[-lines:])

    def __enter__(self):
        if self._proc is None:
            self.launch()
            self.wait_ready(120.0)
        return self

    def __exit__(self, *exc):
        self.close()

    def __del__(self):
        try:
            self._teardown()
        except Exception:  # noqa: BLE001
            pass


from .script import ScriptChannel, ScriptError, View  # noqa: E402
from .profiles import ViewerInfo, cleanup, profile_root, running_viewers  # noqa: E402

from .world import World, make_objects, read_world  # noqa: E402

if sys.platform == "win32":
    from . import capture  # noqa: E402
    from .object import Environment, ObjectLink  # noqa: E402
    from .terrain import TerrainLink  # noqa: E402
else:  # the codec stays importable everywhere: ``from buldozer import terrain``
    capture = None  # type: ignore[assignment]

    def __getattr__(name):
        if name in ("TerrainLink", "ObjectLink", "Environment"):
            raise BuldozerError("the viewer links need Windows")
        raise AttributeError(name)
