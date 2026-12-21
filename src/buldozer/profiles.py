"""Where viewers keep their profile folders, who owns one, and cleaning up after them.

* Root: ``BuldozerConfig.profile_root``, else ``BULDOZER_PROFILES``, else
  ``%LOCALAPPDATA%\\buldozer``.  Profiles are ``<root>\\viewer_<n>``; the script channel's
  mod is kept in ``<root>\\mod``.  Never the work drive by default.
* A profile is *taken* while its ``buldozer.lock`` is locked by a live link, or while the process
  named in its ``viewer.json`` still runs (same id **and** creation time).
* :func:`cleanup` prunes (or removes) every profile that is not taken.
"""
from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import shutil
import time
from dataclasses import dataclass
from pathlib import Path

from . import BuldozerError

__all__ = ["PROFILES_ENV", "profile_root", "ProfileClaim", "is_taken", "read_viewer_json", "write_viewer_json",
           "viewer_running", "install_mod", "merge_mod_args", "mod_source", "clear_channel_files", "prune",
           "cleanup", "running_viewers", "ViewerInfo", "MOD_NAME", "PRUNE_KEEP"]

PROFILES_ENV = "BULDOZER_PROFILES"
MOD_NAME = "buldozer_channel"
VIEWER_JSON = "viewer.json"
LOCK_FILE = "buldozer.lock"
MAX_PROFILES = 64

#: (pattern, how many of the newest to keep) - what the viewer leaves behind run after run
PRUNE_KEEP = (("*.RPT", 4), ("script_*.log", 4), ("error_*.log", 4), ("crash_*.log", 4),
              ("CrashReporter*.log", 4), ("*.mdmp", 2))


def profile_root(explicit=None) -> Path:
    """The folder holding the ``viewer_<n>`` profiles (not created here)."""
    if explicit:
        return Path(explicit)
    env = os.environ.get(PROFILES_ENV)
    if env:
        return Path(env)
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "buldozer"


# ------------------------------------------------------------------------------------------
# viewer.json
# ------------------------------------------------------------------------------------------

def read_viewer_json(profile) -> dict | None:
    try:
        data = json.loads((Path(profile) / VIEWER_JSON).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def write_viewer_json(profile, info: dict) -> None:
    p = Path(profile) / VIEWER_JSON
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(info, indent=1, default=str), encoding="utf-8")
    os.replace(tmp, p)


def viewer_running(info: dict | None) -> bool:
    """True when the process a ``viewer.json`` names still runs (same id and creation time)."""
    if not info:
        return False
    try:
        pid, created = int(info.get("pid", 0)), int(info.get("created", 0))
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    try:
        from . import _win32
    except ImportError:                     # not Windows: nothing can be running
        return False
    return _win32.process_running(pid, created or None)


# ------------------------------------------------------------------------------------------
# claiming
# ------------------------------------------------------------------------------------------

def _try_lock(path: Path):
    """An open, locked ``buldozer.lock`` file object, or None when another link holds it."""
    import msvcrt
    path.mkdir(parents=True, exist_ok=True)
    fh = open(path / LOCK_FILE, "a+b")
    try:
        fh.seek(0)
        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        fh.close()
        return None
    return fh


def _unlock(fh) -> None:
    import msvcrt
    try:
        fh.seek(0)
        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
    except OSError:
        pass
    fh.close()


def is_taken(profile) -> bool:
    """True while a live link holds the profile's lock or its ``viewer.json`` names a running viewer."""
    profile = Path(profile)
    if viewer_running(read_viewer_json(profile)):
        return True
    if not (profile / LOCK_FILE).exists():
        return False
    try:
        fh = _try_lock(profile)
    except OSError:
        return True
    if fh is None:
        return True
    _unlock(fh)
    return False


class ProfileClaim:
    """Claims one profile folder for a link (the lock goes when the owning process dies; a
    ``viewer.json`` naming a running viewer keeps others out even then)."""

    def __init__(self, root: Path, explicit: Path | None = None):
        self._fh = None
        if explicit is not None:
            explicit = Path(explicit)
            if not explicit.is_absolute():
                raise BuldozerError(f"profile {explicit} must be an absolute path (the viewer would "
                                    "take it relative to the current folder of its drive)")
            candidates = [explicit]
        else:
            root = Path(root)
            if not root.is_absolute():
                raise BuldozerError(f"profile root {root} must be an absolute path")
            candidates = [root / f"viewer_{n}" for n in range(1, MAX_PROFILES + 1)]
        for path in candidates:
            fh = _try_lock(path)
            if fh is None:
                continue
            if viewer_running(read_viewer_json(path)):
                _unlock(fh)                     # a viewer whose owner died still runs there
                continue
            self._fh, self.path = fh, path
            return
        raise BuldozerError("no free viewer profile folder under " + str(root) if explicit is None
                            else f"profile folder {explicit} is used by another viewer")

    def release(self) -> None:
        if self._fh:
            _unlock(self._fh)
            self._fh = None


# ------------------------------------------------------------------------------------------
# the channel's mod
# ------------------------------------------------------------------------------------------

def mod_source() -> Path:
    """The mod folder shipped inside the package."""
    return Path(__file__).resolve().parent / "channel_mod"


def _files(folder: Path) -> dict[str, bytes]:
    out = {}
    for p in sorted(folder.rglob("*")):
        if p.is_file() and "__pycache__" not in p.parts:
            out[p.relative_to(folder).as_posix()] = p.read_bytes()
    return out


def install_mod(root, source=None) -> Path:
    """Make ``<root>\\mod`` an exact copy of the channel's mod (files that are missing or different
    are copied, files the package does not have are removed: the viewer compiles every script it
    finds there) and return that folder.  A path without spaces, unlike where the package may be
    installed."""
    source = Path(source) if source else mod_source()
    dest = Path(root) / "mod"
    files = _files(source)
    if not files:
        raise BuldozerError(f"the channel's mod is missing from the package ({source})")
    if dest.is_dir():
        for p in sorted(dest.rglob("*"), reverse=True):
            rel = p.relative_to(dest).as_posix()
            if p.is_file() and rel not in files:
                p.unlink(missing_ok=True)
            elif p.is_dir() and not any(k.startswith(rel + "/") for k in files):
                shutil.rmtree(p, ignore_errors=True)
    for rel, data in files.items():
        target = dest / rel
        try:
            if target.read_bytes() == data:
                continue
        except OSError:
            pass
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + f".{os.getpid()}.tmp")
        tmp.write_bytes(data)
        try:
            os.replace(tmp, target)
        except OSError:
            tmp.unlink(missing_ok=True)
            if target.read_bytes() != data:
                raise
    return dest


def mod_digest(folder) -> str:
    h = hashlib.sha1()
    for rel, data in _files(Path(folder)).items():
        h.update(rel.encode() + b"\0" + data)
    return h.hexdigest()[:12]


def merge_mod_args(args: list[str], mod_folder) -> list[str]:
    """``args`` with ``mod_folder`` added to its ``-mod=`` (one argument, ``;``-separated), or a
    new ``-mod=`` appended when there is none."""
    mod_folder = str(mod_folder)
    out, entries, at = [], [], None
    for a in args:
        if a.lower().startswith("-mod="):
            if at is None:
                at = len(out)
                out.append(None)
            entries += [e for e in a[5:].strip('"').split(";") if e]
        else:
            out.append(a)
    if not any(os.path.normcase(e.rstrip("\\/")) == os.path.normcase(mod_folder.rstrip("\\/")) for e in entries):
        entries.append(mod_folder)
    arg = "-mod=" + ";".join(entries)
    if at is None:
        out.append(arg)
    else:
        out[at] = arg
    return out


# ------------------------------------------------------------------------------------------
# cleaning up
# ------------------------------------------------------------------------------------------

def clear_channel_files(profile) -> list[str]:
    """Delete the channel's files (``buldozer_*.txt``) in a profile; returns their names."""
    from .script import CHANNEL_PATTERNS
    gone = []
    profile = Path(profile)
    try:
        names = [p for p in profile.iterdir() if p.is_file()]
    except OSError:
        return gone
    for p in names:
        if any(fnmatch.fnmatch(p.name, pat) for pat in CHANNEL_PATTERNS):
            try:
                p.unlink()
                gone.append(p.name)
            except OSError:
                pass
    return gone


def prune(profile, keep=PRUNE_KEEP) -> dict:
    """Keep the newest few logs and dumps of each kind; returns ``{"deleted": [...], "bytes": n}``."""
    profile = Path(profile)
    deleted, freed = [], 0
    for pattern, n in keep:
        files = []
        for f in profile.glob(pattern):
            try:
                files.append((f.stat().st_mtime, f))
            except OSError:
                pass
        files.sort()
        for _, f in files[:-n] if n else files:
            try:
                size = f.stat().st_size
                f.unlink()
                deleted.append(f.name)
                freed += size
            except OSError:
                pass
    return {"deleted": deleted, "bytes": freed}


def _size(folder: Path) -> int:
    total = 0
    for p in folder.rglob("*"):
        try:
            if p.is_file():
                total += p.stat().st_size
        except OSError:
            pass
    return total


def _legacy(workdir=None) -> list[str]:
    wd = Path(workdir or os.environ.get("BULDOZER_WORKDIR", "P:\\"))
    try:
        return sorted(str(p) for p in wd.glob("Buldozer_pyarma_*") if p.is_dir())
    except OSError:
        return []


def cleanup(root=None, *, remove: bool = False, workdir=None) -> dict:
    """Tidy every profile under ``root`` that is not taken: delete leftover channel files and a
    stale ``viewer.json`` and prune logs and dumps; with ``remove=True`` delete the whole folder.

    Never touches a taken profile.  Old ``<work drive>\\Buldozer_pyarma_<n>`` folders are only
    listed (``legacy``), never touched.  Returns what was done.
    """
    root = profile_root(root)
    report = {"root": str(root), "taken": [], "pruned": [], "removed": [], "bytes_freed": 0,
              "legacy": _legacy(workdir)}
    if not root.is_dir():
        return report
    for p in sorted(root.glob("viewer_*")):
        if not p.is_dir():
            continue
        if is_taken(p):
            report["taken"].append(str(p))
            continue
        if remove:
            size = _size(p)
            shutil.rmtree(p, ignore_errors=True)
            if not p.exists():
                report["removed"].append(str(p))
                report["bytes_freed"] += size
            continue
        channel = clear_channel_files(p)
        stale = []
        if (p / VIEWER_JSON).exists():
            try:
                (p / VIEWER_JSON).unlink()
                stale.append(VIEWER_JSON)
            except OSError:
                pass
        r = prune(p)
        report["pruned"].append({"profile": str(p), "deleted": channel + stale + r["deleted"]})
        report["bytes_freed"] += r["bytes"]
    return report


# ------------------------------------------------------------------------------------------
# finding running viewers
# ------------------------------------------------------------------------------------------

@dataclass
class ViewerInfo:
    """A running viewer found through its profile's ``viewer.json``."""

    profile: Path
    pid: int
    exe: str
    started: str
    kind: str
    script: bool                    # the script channel's ready file is there
    created: int = 0                # process creation time (FILETIME), names the process with pid

    def is_alive(self) -> bool:
        return viewer_running({"pid": self.pid, "created": self.created})

    def channel(self, **kw):
        """A :class:`ScriptChannel` to this viewer."""
        from .script import ScriptChannel
        kw.setdefault("alive", self.is_alive)
        return ScriptChannel(self.profile, **kw)


def running_viewers(root=None) -> list[ViewerInfo]:
    """Viewers started by buldozer (any process) that still run, from the profiles under ``root``."""
    from .script import READY, parse_message
    root = profile_root(root)
    out = []
    if not root.is_dir():
        return out
    for p in sorted(root.glob("viewer_*")):
        info = read_viewer_json(p)
        if not viewer_running(info):
            continue
        try:
            up = parse_message((p / READY).read_bytes()) is not None
        except Exception:  # noqa: BLE001 - missing or being written
            up = False
        started = info.get("started_at") or ""
        out.append(ViewerInfo(profile=p, pid=int(info["pid"]), exe=str(info.get("exe", "")), started=str(started),
                              kind=str(info.get("kind", "")), script=up, created=int(info.get("created") or 0)))
    return out


def now_text() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")
