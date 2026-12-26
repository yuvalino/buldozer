"""The script channel: request and response files between Python and a script in the viewer.

The viewer is started with a small mod (``channel_mod/``, Enforce Script) that checks its
profile folder once per frame for the next request file, applies it and writes a response
file.  Everything is plain text, one ``key value`` item per line, framed by ``buldozer 1`` and
``end``; see docs/formats/buldozer.md, "Script channel".

The message functions here are pure and work anywhere; waiting uses a folder-change
notification (Windows).
"""
from __future__ import annotations

import math
import numbers as _num
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import BuldozerError, Lost, NotRunning, ProtocolMismatch, Timeout

__all__ = ["PROTOCOL", "ScriptChannel", "ScriptError", "View", "encode_request", "parse_message",
           "request_name", "response_name", "event_name", "look_at_angles", "direction_of", "CHANNEL_PATTERNS"]

PROTOCOL = 1
READY = "buldozer_ready.txt"
#: every file of the channel in a profile folder (deleted at launch and close)
CHANNEL_PATTERNS = ("buldozer_ready.txt", "buldozer_req_*.txt", "buldozer_res_*.txt", "buldozer_evt_*.txt",
                    "buldozer_tmp_*.txt")


class ScriptError(BuldozerError):
    """The script answered ``status error``."""

    def __init__(self, message: str, response: dict | None = None):
        super().__init__(message)
        self.response = response or {}


def _numbered(kind: str, n: int) -> str:
    return f"buldozer_{kind}_{int(n):08d}.txt"


def request_name(n: int) -> str:
    return _numbered("req", n)


def response_name(n: int) -> str:
    return _numbered("res", n)


def event_name(m: int) -> str:
    return _numbered("evt", m)


def _value_text(v) -> str:
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, _num.Integral):
        return str(int(v))
    if isinstance(v, _num.Real):
        if not math.isfinite(float(v)):
            raise ValueError(f"not a finite number: {v}")
        return repr(float(v))
    if isinstance(v, str):
        if "\n" in v or "\r" in v:
            raise ValueError("a value may not contain a line break")
        return v
    try:
        items = list(v)
    except TypeError:
        raise ValueError(f"cannot send {v!r}") from None
    return " ".join(_value_text(x) for x in items)


def encode_request(n: int, verb: str, **args) -> bytes:
    """The bytes of request ``n``: ``buldozer 1``, ``id n``, ``verb ...``, one line per argument, ``end``.

    Values may be numbers, strings or sequences of numbers (written space-separated).  Keys and
    the verb must be single words.  ASCII only, ``\\n`` line ends.
    """
    if not verb or any(c.isspace() for c in verb):
        raise ValueError(f"bad verb {verb!r}")
    lines = [f"buldozer {PROTOCOL}", f"id {int(n)}", f"verb {verb}"]
    for k, v in args.items():
        if v is None:
            continue
        if not k or any(c.isspace() for c in k) or k in ("buldozer", "id", "verb", "end"):
            raise ValueError(f"bad argument name {k!r}")
        lines.append(f"{k} {_value_text(v)}".rstrip())
    lines.append("end")
    return ("\n".join(lines) + "\n").encode("ascii")


def parse_message(data: bytes | str) -> dict | None:
    """A response, event or ready file as a dict; None while it is incomplete (no ``end`` line).

    Keys: ``protocol`` (int), ``id`` (int), ``verb``, ``status``, ``error`` and every other
    ``key value`` line as text (a repeated key keeps the last value).  Raises
    :class:`ProtocolMismatch` when the first line is not ``buldozer <n>``.
    """
    text = data.decode("utf-8", errors="replace") if isinstance(data, (bytes, bytearray)) else data
    lines = [ln.strip() for ln in text.replace("\r", "").split("\n")]
    lines = [ln for ln in lines if ln]
    if not lines or lines[-1] != "end":
        return None
    head = lines[0].split()
    if len(head) != 2 or head[0] != "buldozer" or not head[1].isdigit():
        raise ProtocolMismatch(f"not a channel file (first line {lines[0]!r})")
    out: dict = {"protocol": int(head[1])}
    for ln in lines[1:-1]:
        key, _, value = ln.partition(" ")
        out[key] = value.strip()
    if "id" in out:
        try:
            out["id"] = int(out["id"])
        except ValueError:
            raise ProtocolMismatch(f"bad id {out['id']!r}") from None
    return out


def numbers(text: str) -> tuple[float, ...]:
    return tuple(float(x) for x in str(text).split())


# ------------------------------------------------------------------------------------------
# views
# ------------------------------------------------------------------------------------------

def look_at_angles(eye, target) -> tuple[float, float]:
    """(yaw, pitch) in degrees for a camera at ``eye`` looking at ``target``: yaw clockwise from
    north (+z), pitch positive up."""
    dx, dy, dz = (float(t) - float(e) for e, t in zip(eye, target))
    horizontal = math.hypot(dx, dz)
    if horizontal == 0.0 and dy == 0.0:
        raise ValueError("look_at is the camera position")
    return math.degrees(math.atan2(dx, dz)), math.degrees(math.atan2(dy, horizontal))


def direction_of(yaw: float, pitch: float) -> tuple[float, float, float]:
    """Unit view direction for yaw/pitch in degrees (as the viewer reports it)."""
    y, p = math.radians(yaw), math.radians(pitch)
    return (math.sin(y) * math.cos(p), math.sin(p), math.cos(y) * math.cos(p))


@dataclass
class View:
    """The view as the script reports it (``view.set`` / ``view.get``)."""

    position: tuple[float, float, float]
    direction: tuple[float, float, float]
    yaw: float
    pitch: float
    roll: float
    fov: float | None                      # radians; None when the script does not know it
    owner: str                             # "script" (its own camera) or "editor"
    raw: dict = field(default_factory=dict, repr=False, compare=False)

    @classmethod
    def from_response(cls, r: dict) -> "View":
        try:
            pos = numbers(r["pos"])
            d = numbers(r["dir"])
            ori = numbers(r.get("ori", "0 0 0"))
        except (KeyError, ValueError) as e:
            raise ProtocolMismatch(f"view answer without position or direction: {r}") from e
        fov = float(r["fov"]) if r.get("fov") not in (None, "") else None
        return cls(pos, d, ori[0], ori[1], ori[2] if len(ori) > 2 else 0.0, fov, r.get("owner", "script"), dict(r))

    def to_dict(self) -> dict:
        return {"position": list(self.position), "direction": list(self.direction), "yaw": self.yaw,
                "pitch": self.pitch, "roll": self.roll, "fov": self.fov, "owner": self.owner}


# ------------------------------------------------------------------------------------------
# the channel
# ------------------------------------------------------------------------------------------

class ScriptChannel:
    """Request-response through the profile folder.  Works for any running viewer whose
    profile is known, also one this process did not start.

    ``alive`` is a callable telling whether the viewer still runs; without it the process named
    in the profile's ``viewer.json`` is checked.  A viewer that died raises :class:`Lost`.
    """

    #: fallback re-check interval while waiting, in case a change notification is missed
    FALLBACK = 1.0

    def __init__(self, profile, *, timeout: float = 10.0, alive=None):
        self.profile = Path(profile)
        self.timeout = float(timeout)
        self._alive = alive
        self._next: int | None = None
        self._lock = threading.RLock()
        self.last_ready: dict | None = None

    # -- liveness ---------------------------------------------------------------------------
    def _viewer_alive(self) -> bool:
        if self._alive is not None:
            return bool(self._alive())
        from .profiles import read_viewer_json, viewer_running
        info = read_viewer_json(self.profile)
        if info is None:
            return True                       # nothing to check against: rely on time-outs
        return viewer_running(info)

    def _check(self) -> None:
        if not self._viewer_alive():
            raise Lost(f"the viewer of {self.profile} is not running")

    # -- files ------------------------------------------------------------------------------
    def _read(self, name: str) -> dict | None:
        try:
            data = (self.profile / name).read_bytes()
        except (FileNotFoundError, PermissionError):
            return None                       # not there yet, or the script is writing it
        except OSError:
            return None
        return parse_message(data)

    def _wait_for(self, name: str, timeout: float, what: str) -> dict:
        """Block (on folder-change notifications, never spinning) until ``name`` is complete."""
        from . import _win32
        deadline = time.monotonic() + timeout
        if not self.profile.is_dir():
            raise NotRunning(f"profile folder {self.profile} does not exist")
        with _win32.FolderWatch(self.profile) as watch:
            while True:
                msg = self._read(name)
                if msg is not None:
                    return msg
                self._check()
                left = deadline - time.monotonic()
                if left <= 0:
                    raise Timeout(f"no {what} from the viewer's script within {timeout:.1f} s "
                                  f"({self.profile}); a script error freezes the viewer: see script_*.log there")
                watch.wait(min(self.FALLBACK, left))

    def ready(self, timeout: float = 30.0) -> dict:
        """Wait for ``buldozer_ready.txt`` and return it (``next`` = the request number the script expects)."""
        msg = self._wait_for(READY, timeout, "ready file")
        if msg.get("protocol") != PROTOCOL:
            raise ProtocolMismatch(f"the script speaks protocol {msg.get('protocol')}, this is {PROTOCOL}")
        self.last_ready = msg
        with self._lock:
            if self._next is None:
                self._next = int(msg.get("next", 1))
        return msg

    def is_up(self) -> bool:
        """True when the ready file is there (no waiting)."""
        try:
            msg = self._read(READY)
        except ProtocolMismatch:
            return False
        return msg is not None

    def request(self, verb: str, timeout: float | None = None, **args) -> dict:
        """Send one request and return the parsed response.

        Raises :class:`ScriptError` for ``status error``, :class:`Timeout` when nothing comes back
        in time and :class:`Lost` when the viewer died.
        """
        timeout = self.timeout if timeout is None else float(timeout)
        with self._lock:
            if self._next is None:
                self.ready(timeout)
            # the ready file names the number the script expects (the script rewrites it before
            # it answers); it can only move the counter forward, which it does when another
            # program used the channel too
            try:
                current = self._read(READY)
            except ProtocolMismatch:
                current = None
            if current is not None and str(current.get("next", "")).isdigit():
                self._next = max(self._next, int(current["next"]))
            n = self._next
            while (self.profile / request_name(n)).exists():
                n += 1                        # another program's request is waiting under that number
            data = encode_request(n, verb, **args)
            tmp = self.profile / f"buldozer_tmp_{n:08d}.txt"
            req = self.profile / request_name(n)
            res = self.profile / response_name(n)
            try:
                res.unlink()
            except OSError:
                pass
            tmp.write_bytes(data)
            os.replace(tmp, req)              # the script never sees a partial request
            self._next = n + 1
            try:
                msg = self._wait_for(response_name(n), timeout, f"answer to {verb} (request {n})")
            except BaseException:
                # leave nothing behind that the script could act on later
                try:
                    req.unlink()
                    self._next = n            # never picked up: the script still expects n
                except OSError:
                    pass
                raise
            for _ in range(20):
                try:
                    res.unlink()
                    break
                except FileNotFoundError:
                    break
                except PermissionError:
                    time.sleep(0.01)
            if msg.get("id") != n:
                raise ProtocolMismatch(f"answer {msg.get('id')} to request {n}")
            if msg.get("status") != "ok":
                raise ScriptError(f"{verb}: {msg.get('error') or msg.get('status') or 'no status'}", msg)
            return msg

    def events(self) -> list[dict]:
        """Unread events (``verb`` = ``event.<name>``), oldest first; read ones are deleted."""
        out = []
        for p in sorted(self.profile.glob("buldozer_evt_*.txt")):
            msg = self._read(p.name)
            if msg is None:
                continue                      # still being written
            out.append(msg)
            try:
                p.unlink()
            except OSError:
                pass
        return out

    # -- verbs ------------------------------------------------------------------------------
    def ping(self, timeout: float | None = None) -> dict:
        """``frame``, ``time`` (seconds since start), ``world`` and, when the profile's
        ``viewer.json`` says, ``kind`` (``terrain`` or ``model``: the script cannot tell)."""
        r = self.request("ping", timeout)
        if "kind" not in r:
            from .profiles import read_viewer_json
            kind = (read_viewer_json(self.profile) or {}).get("kind")
            if kind in ("terrain", "model"):
                r["kind"] = kind
        return r

    def set_view(self, position, yaw: float, pitch: float, roll: float = 0.0, fov: float | None = None,
                 timeout: float | None = None) -> View:
        args = {"pos": [float(v) for v in position], "ori": [float(yaw), float(pitch), float(roll)]}
        if fov is not None:
            args["fov"] = float(fov)
        return View.from_response(self.request("view.set", timeout, **args))

    def view(self, timeout: float | None = None) -> View:
        return View.from_response(self.request("view.get", timeout))

    def release(self, timeout: float | None = None) -> dict:
        return self.request("view.release", timeout)

    def set_date(self, year: int, month: int, day: int, hour: int, minute: int = 0,
                 timeout: float | None = None, light: str | None = None) -> dict:
        """``light``: a lighting file to load first unless one was loaded before (``link.set_date`` gives it)."""
        return self.request("env.date", timeout, date=[int(year), int(month), int(day), int(hour), int(minute)],
                            light=light)

    def __repr__(self) -> str:
        return f"ScriptChannel({str(self.profile)!r})"


def view_arguments(position, look_at=None, yaw=None, pitch=None, roll=0.0, fov=None, current=None):
    """Normalise ``set_view`` arguments to ``(position, yaw, pitch, roll, fov)``.

    ``position`` may also be a camera object with ``position``, ``target`` and a vertical
    ``fov`` in degrees, given alone, or a :class:`View`, whose angles and field of view hold
    where none are given.  ``current`` is a callable returning the current
    :class:`View`, used when neither ``look_at`` nor ``yaw``/``pitch`` is given.
    """
    if hasattr(position, "position") and hasattr(position, "target"):          # a camera object
        if look_at is not None or yaw is not None or pitch is not None:
            raise ValueError("a Camera is given alone")
        cam = position
        position, look_at = cam.position, cam.target
        if fov is None and getattr(cam, "fov", None) is not None and getattr(cam, "ortho_height", None) is None:
            fov = math.radians(float(cam.fov))
    elif isinstance(position, View):
        view = position
        position, roll = view.position, roll or view.roll
        if look_at is None:
            yaw, pitch = (view.yaw if yaw is None else yaw), (view.pitch if pitch is None else pitch)
        if fov is None:
            fov = view.fov
    pos = tuple(float(v) for v in position)
    if len(pos) != 3:
        raise ValueError("position must be (x, y, z)")
    if look_at is not None:
        if yaw is not None or pitch is not None:
            raise ValueError("give look_at or yaw/pitch, not both")
        yaw, pitch = look_at_angles(pos, look_at)
    elif yaw is None or pitch is None:
        if current is not None:
            v = current()
            yaw = v.yaw if yaw is None else yaw
            pitch = v.pitch if pitch is None else pitch
        else:
            yaw = 0.0 if yaw is None else yaw
            pitch = 0.0 if pitch is None else pitch
    return pos, float(yaw), float(pitch), float(roll), (None if fov is None else float(fov))

