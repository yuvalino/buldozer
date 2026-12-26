"""State shared by the tools of one MCP server process (= one client session).

Holds the work drive, the terrains read so far and a registry of Buldozer instances.
Everything heavy is created on first use.
"""
from __future__ import annotations

import itertools
import os
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from ..scene import SceneControls

__all__ = ["Workspace", "Instance", "WorkspaceError", "AttachedViewer"]


class WorkspaceError(RuntimeError):
    """A tool was used in a way the current state does not allow (message is shown to the caller)."""


@dataclass
class Instance:
    """One running Buldozer and what it currently shows."""
    id: str
    mode: str                      # "object" | "terrain" | "attached"
    link: object                   # ObjectLink | TerrainLink | AttachedViewer
    lock: threading.RLock = field(default_factory=threading.RLock)
    started: float = field(default_factory=time.time)
    last_used: float = field(default_factory=time.time)
    model: str | None = None
    world: str | None = None
    region: tuple | None = None
    state: dict = field(default_factory=dict)

    def status(self) -> dict:
        s = {"buldozer": self.id, "mode": self.mode, "alive": bool(self.link.is_alive())}
        if self.model:
            s["model"] = self.model
        if self.world:
            s["world"] = self.world
        if self.region:
            s["region"] = list(self.region)
        s.update(self.state)
        return s


def _same_path(a, b) -> bool:
    def norm(p):
        return os.path.normcase(os.path.abspath(str(p))).rstrip("\\/")
    return norm(a) == norm(b)


class AttachedViewer(SceneControls):
    """A running viewer this server did not start, reached through its script channel only
    (the terrain pipes and the model link cannot be taken over).  Closing it only detaches."""

    def __init__(self, info):
        self.info = info
        self.KIND = info.kind
        self.pid = info.pid
        self.profile = info.profile
        self.script = info.channel()
        self._hwnd = 0
        self._frames = None

    def is_alive(self) -> bool:
        return self.info.is_alive()

    def close(self) -> None:
        """Detach; the viewer keeps running (it belongs to whoever started it)."""
        if self._frames is not None:
            self._frames.close()
            self._frames = None

    @property
    def hwnd(self) -> int:
        if not self._hwnd:
            from .. import _win32
            for h in _win32.windows_of_pid(self.pid):
                w, hgt = _win32.client_size(h)
                if w >= 320 and hgt >= 200 and _win32.window_class(h) != "#32770":
                    self._hwnd = h
                    break
        return self._hwnd

    @property
    def frames(self):
        """The viewer's vwin session, opened from this process (frames only)."""
        if self._frames is None:
            import vwin
            try:
                self._frames = vwin.connect(self.pid)
            except vwin.VwinError as e:
                raise WorkspaceError(f"cannot read the pictures of viewer {self.pid}: {e}") from None
        return self._frames

    settled = None

    def screenshot(self, *, stable: bool = False, timeout: float | None = None, **kw):
        from .. import capture
        if stable:
            return self.screenshot_settled(15.0 if timeout is None else timeout, **kw)[0]
        kw.setdefault("alive", self.is_alive)
        return capture.grab(self.frames, timeout=10.0 if timeout is None else timeout, **kw)

    def screenshot_settled(self, timeout: float = 15.0, **kw):
        from .. import capture
        kw.setdefault("alive", self.is_alive)
        image, self.settled = capture.wait_settled(self.frames, timeout, **kw)
        return image, self.settled

    def set_view(self, position, *, look_at=None, yaw=None, pitch=None, roll=0.0, fov=None,
                 postype="agl"):
        from ..script import view_arguments
        position, look_at = self._world_heights(position, look_at, postype)
        pos, yaw, pitch, roll, fov = view_arguments(position, look_at, yaw, pitch, roll, fov, current=self.view)
        return self.script.set_view(pos, yaw, pitch, roll, fov)

    def view(self):
        return self.script.view()


class Workspace:
    """Per-session state: the work drive, cached worlds and the running viewers."""

    def __init__(self, workdir=None, out_dir=None, max_instances: int = 2, inline_max: int = 1024):
        self.workdir = Path(workdir or os.environ.get("BULDOZER_WORKDIR") or "P:\\")
        self.max_instances = int(max_instances)
        self.inline_max = int(inline_max)
        self.out_dir = Path(out_dir or os.environ.get("BULDOZER_MCP_OUT")
                            or Path(tempfile.gettempdir()) / "buldozer-mcp" / str(os.getpid()))
        self.instances: dict[str, Instance] = {}
        self._ids = itertools.count(1)
        self._worlds: dict = {}
        self._lock = threading.RLock()
        self._shot_n = itertools.count(1)

    # ---- files ------------------------------------------------------------------
    def resolve(self, path: str) -> Path:
        """A game path (``dz\\structures\\...``) on the work drive, or an absolute path as it is."""
        p = Path(str(path).replace("/", "\\"))
        return p if p.is_absolute() else self.workdir / str(p).lstrip("\\")

    def game_path(self, path: Path) -> str:
        try:
            return str(Path(path).relative_to(self.workdir))
        except ValueError:
            return str(path)

    def out_path(self, stem: str, ext: str = ".png") -> str:
        self.out_dir.mkdir(parents=True, exist_ok=True)
        safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in stem)[:60]
        return str(self.out_dir / f"{next(self._shot_n):04d}_{safe}{ext}")

    # ---- worlds -----------------------------------------------------------------
    def world(self, path: str):
        """The terrain in a .wrp file (cached; a world folder is searched for its .wrp)."""
        p = self.resolve(path)
        if p.is_dir():
            found = sorted(p.glob("*.wrp")) or sorted(p.glob("world/*.wrp"))
            if not found:
                raise WorkspaceError(f"no .wrp file in {path}")
            p = found[0]
        if not p.is_file():
            raise WorkspaceError(f"no terrain {path} on the work drive ({self.workdir})")
        key = os.path.normcase(os.path.abspath(p))
        with self._lock:
            w = self._worlds.get(key)
            if w is None:
                from ..world import read_world
                w = self._worlds[key] = read_world(p)
            return w

    # ---- Buldozer instances -----------------------------------------------------
    def start(self, mode: str, size=(1280, 720), **cfg) -> Instance:
        if mode not in ("object", "terrain"):
            raise WorkspaceError("mode must be 'object' or 'terrain'")
        with self._lock:
            self.reap()
            own = [k for k, i in self.instances.items() if i.mode != "attached"]
            if len(own) >= self.max_instances:
                raise WorkspaceError(f"{len(own)} Buldozer instances are running, the limit is "
                                     f"{self.max_instances}; stop one first ({', '.join(own)})")
            from .. import BuldozerConfig, ObjectLink, TerrainLink
            n = next(self._ids)
            config = BuldozerConfig.detect()
            config.size = tuple(int(v) for v in size)
            # tile the windows so a screen-copy capture never sees two overlapping viewers
            config.position = (16 + (n - 1) % 2 * (config.size[0] + 16), 32 + (n - 1) // 2 * (config.size[1] + 48))
            for k, v in cfg.items():
                setattr(config, k, v)
            link = (ObjectLink if mode == "object" else TerrainLink)(config)
            link.launch()
            inst = Instance(id=f"b{n}", mode=mode, link=link)
            self.instances[inst.id] = inst
            return inst

    def attach(self, profile: str) -> Instance:
        """Add a running viewer (found by ``running_viewers()``) through its script channel."""
        from .. import running_viewers
        with self._lock:
            self.reap()
            for i in self.instances.values():
                p = getattr(i.link, "profile", None)
                if p is not None and _same_path(p, profile):
                    return i
            found = running_viewers()
            for v in found:
                if _same_path(v.profile, profile):
                    if not v.script:
                        raise WorkspaceError(f"the viewer in {profile} has no script channel up")
                    inst = Instance(id=f"a{next(self._ids)}", mode="attached", link=AttachedViewer(v))
                    self.instances[inst.id] = inst
                    return inst
            raise WorkspaceError(f"no running viewer with profile {profile}; running: "
                                 + (", ".join(str(v.profile) for v in found) or "none"))

    def get(self, id: str | None = None, mode: str | None = None) -> Instance:
        """The instance named ``id``; without an id, the only one running (of ``mode``, if given)."""
        with self._lock:
            self.reap()
            if id:
                inst = self.instances.get(id)
                if inst is None:
                    raise WorkspaceError(f"no Buldozer '{id}' (running: {', '.join(self.instances) or 'none'})")
            else:
                pool = [i for i in self.instances.values() if mode is None or i.mode == mode]
                if not pool:
                    want = f" in {mode} mode" if mode else ""
                    raise WorkspaceError(f"no Buldozer is running{want}; call buldozer_start first")
                if len(pool) > 1:
                    raise WorkspaceError("several Buldozers are running, say which: " + ", ".join(i.id for i in pool))
                inst = pool[0]
            if mode and inst.mode != mode:
                raise WorkspaceError(f"Buldozer {inst.id} is in {inst.mode} mode; this needs {mode} mode")
            inst.last_used = time.time()
            return inst

    def reap(self) -> list[str]:
        """Forget instances whose process has gone away."""
        dead = [k for k, i in self.instances.items() if not i.link.is_alive()]
        for k in dead:
            try:
                self.instances.pop(k).link.close()
            except Exception:       # noqa: BLE001 - it is already gone
                pass
        return dead

    def stop(self, id: str | None = None) -> list[str]:
        with self._lock:
            ids = [id] if id else list(self.instances)
            out = []
            for k in ids:
                inst = self.instances.pop(k, None)
                if inst is None:
                    raise WorkspaceError(f"no Buldozer '{k}'")
                with inst.lock:
                    inst.link.close()
                out.append(k)
            return out

    def close(self):
        self.stop()
