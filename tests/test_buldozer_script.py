"""Script channel: messages, the channel against a stand-in script, profiles, cleanup, the mod.

Live tests against the real viewer are opt-in (``BULDOZER_LIVE=1``) and need no picture,
so they also run while the display is off; the one picture test skips when capture is blank.
"""
import math
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import numpy as np
import pytest

from buldozer import ProtocolMismatch
from buldozer import profiles as P
from buldozer import script as S

windows = pytest.mark.skipif(sys.platform != "win32", reason="Windows only")


# --------------------------------------------------------------------------------------------
# messages
# --------------------------------------------------------------------------------------------

def test_request_bytes():
    b = S.encode_request(124, "view.set", pos=(1, 2.5, -3), ori=[135.0, -20.0, 0.0], fov=0.9, skip=None)
    assert b == b"buldozer 1\nid 124\nverb view.set\npos 1 2.5 -3\nori 135.0 -20.0 0.0\nfov 0.9\nend\n"
    assert S.encode_request(1, "ping") == b"buldozer 1\nid 1\nverb ping\nend\n"
    assert S.encode_request(2, "env.date", date=[2026, 6, 1, 12, 0]).splitlines()[3] == b"date 2026 6 1 12 0"
    assert S.encode_request(3, "x", v=np.float32(0.5)).splitlines()[3] == b"v 0.5"
    for bad in (dict(verb="two words"), dict(verb="")):
        with pytest.raises(ValueError):
            S.encode_request(1, **bad)
    with pytest.raises(ValueError):
        S.encode_request(1, "ping", **{"a b": 1})
    with pytest.raises(ValueError):
        S.encode_request(1, "ping", id=3)
    with pytest.raises(ValueError):
        S.encode_request(1, "ping", note="two\nlines")
    with pytest.raises(ValueError):
        S.encode_request(1, "ping", x=float("nan"))
    assert S.request_name(7) == "buldozer_req_00000007.txt" and S.response_name(12345678) == "buldozer_res_12345678.txt"
    assert S.event_name(1) == "buldozer_evt_00000001.txt"


def test_parse_message_and_end_handling():
    full = b"buldozer 1\r\nid 5\nverb view.get\nstatus ok\npos 1.00000 2.00000 3.50000\nnote a b  c\n\nend\n"
    m = S.parse_message(full)
    assert m == {"protocol": 1, "id": 5, "verb": "view.get", "status": "ok", "pos": "1.00000 2.00000 3.50000",
                 "note": "a b  c"}
    for cut in range(len(full) - 4):                 # every prefix without the end line is incomplete
        assert S.parse_message(full[:cut]) is None
    assert S.parse_message(b"") is None and S.parse_message("buldozer 1\nid 1\nen") is None
    with pytest.raises(ProtocolMismatch):
        S.parse_message(b"hello\nend\n")
    with pytest.raises(ProtocolMismatch):
        S.parse_message(b"buldozer one\nend\n")
    with pytest.raises(ProtocolMismatch):
        S.parse_message(b"buldozer 1\nid x\nend\n")
    assert S.numbers("1 -2.5  3") == (1.0, -2.5, 3.0)


def test_look_at_and_directions():
    assert S.look_at_angles((0, 0, 0), (0, 0, 10)) == (0.0, 0.0)            # north
    yaw, pitch = S.look_at_angles((0, 0, 0), (10, 0, 0))
    assert yaw == pytest.approx(90.0) and pitch == 0.0                       # east: clockwise from north
    yaw, pitch = S.look_at_angles((5, 10, 5), (5 - 3, 7, 5 - 3))
    assert yaw == pytest.approx(-135.0) and pitch == pytest.approx(-math.degrees(math.atan2(3, math.hypot(3, 3))))
    assert S.look_at_angles((0, 10, 0), (0, 0, 0))[1] == pytest.approx(-90.0)
    with pytest.raises(ValueError):
        S.look_at_angles((1, 2, 3), (1, 2, 3))
    # the numbers the viewer reported (docs: yaw 135, pitch -20 -> (0.664, -0.342, -0.664))
    assert S.direction_of(135, -20) == pytest.approx((0.664, -0.342, -0.664), abs=1e-3)
    assert S.direction_of(0, -89) == pytest.approx((0, -0.9998, 0.0175), abs=1e-4)
    for eye, tgt in (((1, 2, 3), (40, -5, 9)), ((0, 0, 0), (-1, 1, -1))):
        d = np.subtract(tgt, eye) / np.linalg.norm(np.subtract(tgt, eye))
        assert S.direction_of(*S.look_at_angles(eye, tgt)) == pytest.approx(tuple(d))


def test_view_arguments():
    va = S.view_arguments
    assert va((1, 2, 3), yaw=10, pitch=-5, fov=0.5) == ((1.0, 2.0, 3.0), 10.0, -5.0, 0.0, 0.5)
    pos, yaw, pitch, roll, fov = va((0, 0, 0), look_at=(10, 0, 0))
    assert (yaw, pitch, fov) == (pytest.approx(90.0), 0.0, None)
    with pytest.raises(ValueError):
        va((0, 0, 0), look_at=(1, 1, 1), yaw=3)
    with pytest.raises(ValueError):
        va((0, 0))
    cur = S.View((0, 0, 0), (0, 0, 1), 33.0, -7.0, 0.0, None, "script")
    assert va((1, 1, 1), current=lambda: cur)[1:3] == (33.0, -7.0)
    assert va((1, 1, 1), yaw=5, current=lambda: cur)[1:3] == (5.0, -7.0)
    from dataclasses import dataclass

    @dataclass
    class Camera:                       # the shape of pyarma's renderer camera
        position: list
        target: list
        fov: float
        ortho_height: float | None = None
    cam = Camera(position=[0, 10, 0], target=[0, 0, 10], fov=60.0)
    pos, yaw, pitch, roll, fov = va(cam)
    assert pos == (0.0, 10.0, 0.0) and yaw == 0.0 and pitch == pytest.approx(-45.0)
    assert fov == pytest.approx(math.radians(60.0))
    with pytest.raises(ValueError):
        va(cam, yaw=1)


def test_view_from_response():
    v = S.View.from_response({"pos": "1 2 3", "dir": "0 0 1", "ori": "300 -10 0", "fov": "0.90000", "owner": "script"})
    assert v.position == (1, 2, 3) and v.yaw == 300 and v.pitch == -10 and v.fov == 0.9 and v.owner == "script"
    e = S.View.from_response({"pos": "1 2 3", "dir": "0 0 1", "owner": "editor"})
    assert e.fov is None and e.owner == "editor" and e.to_dict()["position"] == [1, 2, 3]
    with pytest.raises(ProtocolMismatch):
        S.View.from_response({"dir": "0 0 1"})


# --------------------------------------------------------------------------------------------
# the channel against a stand-in for the in-viewer script
# --------------------------------------------------------------------------------------------

class FakeScript:
    """Does what the Enforce script does, per "frame", in a thread: one FileExist per frame for
    the next request, answer, delete, rewrite the ready file."""

    def __init__(self, folder: Path, frame: float = 0.01, start: int = 1):
        self.folder, self.frame, self.next = folder, frame, start
        self.stop = threading.Event()
        self.paused = threading.Event()
        self.partial_first = False
        self.seen: list[dict] = []
        self.event_no = 0
        self.cam = None
        self._ready()
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def _write(self, name, lines):
        (self.folder / name).write_text("\n".join(lines) + "\n")

    def _ready(self):
        self._write("buldozer_ready.txt", ["buldozer 1", "id 0", f"next {self.next}", "end"])

    def event(self, name):
        self.event_no += 1
        self._write(S.event_name(self.event_no), ["buldozer 1", f"id {self.event_no}", f"verb event.{name}",
                                                  "status ok", "end"])

    def run(self):
        while not self.stop.is_set():
            time.sleep(self.frame)
            if self.paused.is_set():
                continue
            req = self.folder / S.request_name(self.next)
            if not req.exists():
                continue
            text = req.read_text()
            lines = [ln for ln in text.splitlines() if ln]
            body = []
            if not lines or lines[0] != "buldozer 1" or lines[-1] != "end":
                status, verb = ["status error", "error malformed"], ""
            else:
                msg = dict(ln.partition(" ")[::2] for ln in lines[1:-1])
                self.seen.append(msg)
                verb = msg.get("verb", "")
                status = ["status ok"]
                if verb == "ping":
                    body = ["frame 7", "time 1.50000", "world "]
                elif verb == "view.set":
                    self.cam = msg
                    body = [f"pos {msg['pos']}", "dir 0 0 1", f"ori {msg['ori']}", "owner script"] + \
                           ([f"fov {msg['fov']}"] if "fov" in msg else [])
                elif verb == "fail":
                    status = ["status error", "error it failed"]
                else:
                    status = ["status error", f"error unknown verb {verb}"]
            out = ["buldozer 1", f"id {self.next}", f"verb {verb}", *status, *body, "end"]
            res = self.folder / S.response_name(self.next)
            req.unlink()                                # as the script: ready file first, then the answer
            self.next += 1
            self._ready()
            if self.partial_first:
                self._write(res.name, out[:-1])       # a response without its end line ...
                time.sleep(0.2)                         # ... is not complete yet
            self._write(res.name, out)

    def close(self):
        self.stop.set()
        self.thread.join(2)


@pytest.fixture
def fake(tmp_path):
    f = FakeScript(tmp_path)
    yield f
    f.close()


@windows
def test_channel_round_trips(fake, tmp_path):
    ch = S.ScriptChannel(tmp_path, timeout=5, alive=lambda: True)
    assert ch.ready(5)["next"] == "1" and ch.is_up()
    r = ch.ping()
    assert r["status"] == "ok" and r["frame"] == "7" and r["id"] == 1
    v = ch.set_view((10, 20.5, -3), 135.0, -20.0, fov=0.9)
    assert v.position == (10, 20.5, -3) and v.yaw == 135 and v.fov == 0.9 and v.owner == "script"
    assert fake.seen[-1]["ori"] == "135.0 -20.0 0.0"
    with pytest.raises(S.ScriptError, match="it failed") as e:
        ch.request("fail")
    assert e.value.response["status"] == "error"
    with pytest.raises(S.ScriptError, match="unknown verb nope"):
        ch.request("nope")
    fake.partial_first = True
    assert ch.ping()["frame"] == "7"
    # nothing is left behind: requests deleted by the script, responses by the channel
    assert sorted(p.name for p in tmp_path.glob("buldozer_*")) == ["buldozer_ready.txt"]
    fake.event("camera_lost")
    fake.event("camera_lost")
    evs = ch.events()
    assert [e["verb"] for e in evs] == ["event.camera_lost"] * 2 and [e["id"] for e in evs] == [1, 2]
    assert ch.events() == []


@windows
def test_channel_picks_up_a_running_script(tmp_path):
    f = FakeScript(tmp_path, start=41)                      # another program already sent 40 requests
    try:
        ch = S.ScriptChannel(tmp_path, alive=lambda: True)
        assert ch.ping()["id"] == 41 and ch.ping()["id"] == 42
        other = S.ScriptChannel(tmp_path, alive=lambda: True)
        assert other.ping()["id"] == 43
        assert ch.ping()["id"] == 44                      # the ready file moves the counter forward
    finally:
        f.close()


@windows
def test_channel_timeout_lost_and_malformed(fake, tmp_path):
    ch = S.ScriptChannel(tmp_path, timeout=5, alive=lambda: True)
    ch.ready(1)
    fake.paused.set()
    t0 = time.monotonic()
    with pytest.raises(S.Timeout, match="script_"):
        ch.request("ping", timeout=0.6)
    assert 0.5 < time.monotonic() - t0 < 3
    assert not list(tmp_path.glob("buldozer_req_*"))         # the unanswered request was taken back ...
    fake.paused.clear()
    assert ch.ping()["id"] == 1                             # ... so the numbers stay in step
    dead = S.ScriptChannel(tmp_path, alive=lambda: False)
    with pytest.raises(S.Lost):
        dead.request("ping", timeout=5)
    # a request file that is not a request gets "error malformed"
    n = fake.next
    (tmp_path / S.request_name(n)).write_text("garbage\n")
    deadline = time.monotonic() + 5
    while not (tmp_path / S.response_name(n)).exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    time.sleep(0.05)
    assert S.parse_message((tmp_path / S.response_name(n)).read_bytes())["error"] == "malformed"


@windows
def test_channel_waits_without_spinning(fake, tmp_path):
    """Waiting blocks on folder notifications: a slow answer costs almost no CPU."""
    ch = S.ScriptChannel(tmp_path, alive=lambda: True)
    ch.ready(1)
    fake.paused.set()
    threading.Timer(1.0, fake.paused.clear).start()
    c0, t0 = time.process_time(), time.monotonic()
    ch.ping(timeout=5)
    assert time.monotonic() - t0 >= 0.9
    assert time.process_time() - c0 < 0.3


@windows
def test_channel_without_ready_file_times_out(tmp_path):
    ch = S.ScriptChannel(tmp_path, alive=lambda: True)
    assert not ch.is_up()
    with pytest.raises(S.Timeout):
        ch.ready(0.3)
    with pytest.raises(S.NotRunning):
        S.ScriptChannel(tmp_path / "missing", alive=lambda: True).ready(0.1)


# --------------------------------------------------------------------------------------------
# profiles
# --------------------------------------------------------------------------------------------

def test_profile_root(monkeypatch, tmp_path):
    monkeypatch.setenv(P.PROFILES_ENV, str(tmp_path / "env"))
    assert P.profile_root() == tmp_path / "env"
    assert P.profile_root(tmp_path / "x") == tmp_path / "x"
    monkeypatch.delenv(P.PROFILES_ENV)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "lad"))
    assert P.profile_root() == tmp_path / "lad" / "buldozer"


def _me() -> dict:
    from buldozer import _win32
    return _win32.process_info(os.getpid())


def _dead_pid() -> int:
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    return p.pid


@windows
def test_profile_claiming(tmp_path):
    a = P.ProfileClaim(tmp_path)
    b = P.ProfileClaim(tmp_path)
    try:
        assert a.path.name == "viewer_1" and b.path.name == "viewer_2"
        assert P.is_taken(a.path) and P.is_taken(b.path)
    finally:
        a.release()
    assert not P.is_taken(tmp_path / "viewer_1")
    # a viewer.json naming a running process keeps the folder taken without any lock ...
    me = _me()
    P.write_viewer_json(tmp_path / "viewer_1", {"pid": me["pid"], "created": me["created"], "exe": me["exe"]})
    assert P.is_taken(tmp_path / "viewer_1")
    c = P.ProfileClaim(tmp_path)
    assert c.path.name == "viewer_3"
    c.release()
    # ... but not one naming a dead process, nor a live id with another creation time (id reused)
    P.write_viewer_json(tmp_path / "viewer_1", {"pid": _dead_pid(), "created": 1})
    assert not P.is_taken(tmp_path / "viewer_1")
    P.write_viewer_json(tmp_path / "viewer_1", {"pid": me["pid"], "created": me["created"] + 1})
    assert not P.is_taken(tmp_path / "viewer_1")
    d = P.ProfileClaim(tmp_path)
    assert d.path.name == "viewer_1"
    d.release()
    b.release()
    with pytest.raises(P.BuldozerError, match="absolute"):
        P.ProfileClaim(tmp_path, Path("relative\\profile"))
    e = P.ProfileClaim(tmp_path, tmp_path / "mine")
    with pytest.raises(P.BuldozerError, match="used by another"):
        P.ProfileClaim(tmp_path, tmp_path / "mine")
    e.release()
    assert P.read_viewer_json(tmp_path / "nothing") is None
    assert not P.viewer_running(None) and not P.viewer_running({"pid": "x"})


def _touch(p: Path, age: float, size: int = 10):
    p.write_bytes(b"x" * size)
    t = time.time() - age
    os.utime(p, (t, t))


@windows
def test_cleanup(tmp_path):
    root, work = tmp_path / "root", tmp_path / "work"
    (work / "Buldozer_pyarma_1").mkdir(parents=True)
    held = P.ProfileClaim(root)                              # viewer_1: a live link
    held_file = held.path / "a.RPT"
    _touch(held_file, 0)
    for n in (2, 3):
        p = root / f"viewer_{n}"
        p.mkdir()
        for i in range(6):
            _touch(p / f"DayZDiag_x64_{i}.RPT", 100 - i)
            _touch(p / f"script_{i}.log", 100 - i)
        for i in range(3):
            _touch(p / f"d{i}.mdmp", 100 - i, 1000)
        _touch(p / "CrashReporter.log", 5)
        for name in ("buldozer_ready.txt", "buldozer_req_00000003.txt", "buldozer_evt_00000001.txt"):
            _touch(p / name, 1)
        P.write_viewer_json(p, {"pid": _dead_pid(), "created": 5})
        (p / "Users").mkdir()
    (root / "mod").mkdir()
    try:
        rep = P.cleanup(root, workdir=work)
        assert rep["taken"] == [str(held.path)] and held_file.exists()
        assert rep["legacy"] == [str(work / "Buldozer_pyarma_1")] and (work / "Buldozer_pyarma_1").is_dir()
        assert [x["profile"] for x in rep["pruned"]] == [str(root / "viewer_2"), str(root / "viewer_3")]
        v2 = root / "viewer_2"
        assert sorted(f.name for f in v2.glob("*.RPT")) == [f"DayZDiag_x64_{i}.RPT" for i in (2, 3, 4, 5)]
        assert sorted(f.name for f in v2.glob("*.mdmp")) == ["d1.mdmp", "d2.mdmp"]
        assert not list(v2.glob("buldozer_*")) and not (v2 / "viewer.json").exists()
        assert (v2 / "CrashReporter.log").exists() and (v2 / "Users").is_dir()
        assert rep["bytes_freed"] == 2 * (2 * 2 * 10 + 1000)
        assert "viewer.json" in rep["pruned"][0]["deleted"]
        rep = P.cleanup(root, remove=True, workdir=work)
        assert rep["removed"] == [str(root / "viewer_2"), str(root / "viewer_3")]
        assert not (root / "viewer_2").exists() and held.path.is_dir() and (root / "mod").is_dir()
    finally:
        held.release()
    assert P.cleanup(tmp_path / "none", workdir=work)["pruned"] == []
    assert P.running_viewers(root) == []


def test_mod_package_data():
    src = P.mod_source()
    files = sorted(p.relative_to(src).as_posix() for p in src.rglob("*") if p.is_file())
    assert files == ["$PBOPREFIX$.txt", "config.cpp", "scripts/5_Mission/buldozer_channel.c"]
    prefix = (src / "$PBOPREFIX$.txt").read_text().strip()
    assert prefix == P.MOD_NAME
    from bisbox.depbo.rap import Rapify, RapOptions
    rap = Rapify()
    assert rap.rap_CreateMeta(str(src / "config.cpp"), int(RapOptions.ARMA | RapOptions.NO_REBUILD), lambda *a: True) == 0
    mod = rap.rap_get_class("CfgMods").rpe_get_class(prefix)
    assert mod.rpe_get_entry("type").rpe_get_value() == "mod" and mod.rpe_get_entry("dir").rpe_get_value() == prefix
    files = mod.rpe_get_class("defs").rpe_get_class("missionScriptModule").rpe_get_array("files")
    assert [c.rpe_get_value() for c in files.rpe_get_children()] == [f"{prefix}/scripts/5_Mission"]
    assert rap.rap_get_class("CfgPatches").rpe_get_class(prefix) is not None
    code = (src / "scripts" / "5_Mission" / "buldozer_channel.c").read_text()
    calls = [ln for ln in code.splitlines() if not ln.strip().startswith("//")]
    # the calls that crash the viewer: never GetCurrentCamera, GetCurrentFOV only on our own active camera
    assert not any("GetCurrentCamera(" in ln for ln in calls)
    fov = [i for i, ln in enumerate(calls) if "GetCurrentFOV(" in ln]
    assert len(fov) == 1 and "m_Cam && m_Cam.IsActive()" in "\n".join(calls[fov[0] - 14:fov[0]])
    assert "modded class MissionBase" in code and "BuldozerChannel.Tick()" in code


def test_install_mod_and_mod_argument(tmp_path):
    dest = P.install_mod(tmp_path)
    assert dest == tmp_path / "mod" and (dest / "config.cpp").is_file()
    assert P.mod_digest(dest) == P.mod_digest(P.mod_source())
    script = dest / "scripts" / "5_Mission" / "buldozer_channel.c"
    os.utime(script, (1000, 1000))
    P.install_mod(tmp_path)
    assert script.stat().st_mtime == 1000                   # unchanged files are not rewritten
    script.write_text("changed")
    P.install_mod(tmp_path)
    assert script.read_bytes() == (P.mod_source() / "scripts" / "5_Mission" / "buldozer_channel.c").read_bytes()
    stale = dest / "scripts" / "5_Mission" / "old_channel.c"           # a script the package no longer has
    stale.write_text("class Old {}")
    (dest / "extra").mkdir()
    (dest / "extra" / "x.txt").write_text("x")
    P.install_mod(tmp_path)
    assert not stale.exists() and not (dest / "extra").exists()   # the viewer would compile it
    assert P.mod_digest(dest) == P.mod_digest(P.mod_source())
    m = r"C:\pr\mod"
    assert P.merge_mod_args(["-x=1"], m) == ["-x=1", "-mod=" + m]
    assert P.merge_mod_args(["-a", "-mod=P:\\@A;P:\\@B", "-b"], m) == ["-a", "-mod=P:\\@A;P:\\@B;" + m, "-b"]
    assert P.merge_mod_args(["-MOD=x", "-mod=y;"], m) == ["-mod=x;y;" + m]
    assert P.merge_mod_args(["-mod=" + m.lower() + "\\"], m) == ["-mod=" + m.lower() + "\\"]


@windows
def test_command_line_and_profile_of_a_link(tmp_path, monkeypatch):
    from buldozer import BuldozerConfig, ObjectLink, Unsupported
    monkeypatch.setenv(P.PROFILES_ENV, str(tmp_path))
    cfg = BuldozerConfig(exe=Path(sys.executable), workdir=tmp_path, extra_args=["-mod=P:\\@Mine"])
    link = ObjectLink(cfg)
    link.profile, link.mod_folder = tmp_path / "viewer_1", tmp_path / "mod"
    args = link.command_line()
    assert args.count("-mod=P:\\@Mine;" + str(tmp_path / "mod")) == 1 and sum(a.startswith("-mod") for a in args) == 1
    assert f"-profiles={tmp_path / 'viewer_1'}" in args
    with pytest.raises(P.BuldozerError):
        link.script                                             # not launched
    cfg.script = False
    with pytest.raises(Unsupported):
        link.script


# --------------------------------------------------------------------------------------------
# MCP tools on a stand-in link
# --------------------------------------------------------------------------------------------

def test_mcp_camera_and_view_tools(tmp_path):
    from buldozer.mcp import Workspace, WorkspaceError
    from buldozer.mcp import tools as T
    from buldozer.mcp.workspace import Instance

    class Cfg:
        script = True

    class Link:
        config = Cfg()
        calls = []

        def is_alive(self):
            return True

        def set_view(self, position, **kw):
            self.calls.append((position, kw))
            return S.View(tuple(position), (0, 0, 1), kw.get("yaw") or 0.0, kw.get("pitch") or 0.0, 0.0, kw.get("fov"),
                          "script")

        def view(self):
            return S.View((1, 2, 3), (0, 0, 1), 0.0, 0.0, 0.0, 0.5, "script")

        def close(self):
            pass

    ws = Workspace(out_dir=tmp_path)
    ws.instances["b1"] = Instance(id="b1", mode="object", link=Link())
    r = T.buldozer_camera(ws, [1, 2, 3], target=[4, 5, 6], fov=60, capture=False)
    pos, kw = Link.calls[-1]
    assert pos == (1, 2, 3) and kw["look_at"] == (4, 5, 6) and kw["fov"] == pytest.approx(math.pi / 3)
    assert r.data["view"]["fov_deg"] == pytest.approx(60.0) and r.data["view"]["owner"] == "script"
    T.buldozer_camera(ws, [1, 2, 3], yaw=90, pitch=-10, capture=False)
    assert Link.calls[-1][1]["yaw"] == 90 and Link.calls[-1][1]["look_at"] is None
    v = T.buldozer_view(ws).data
    assert v["view"]["position"] == [1, 2, 3] and v["view"]["fov_deg"] == pytest.approx(28.65)
    Cfg.script = False
    with pytest.raises(WorkspaceError, match="script channel"):
        T.buldozer_view(ws)
    with pytest.raises(WorkspaceError, match="script channel"):
        T.buldozer_camera(ws, [1, 2, 3], target=[0, 0, 0], capture=False)
    with pytest.raises(WorkspaceError, match="no running viewer"):
        T.buldozer_attach(ws, str(tmp_path / "viewer_9"))
    assert "buldozer_view" in T.TOOLS and "buldozer_attach" in T.TOOLS
    ws.instances.clear()


# --------------------------------------------------------------------------------------------
# live: the real viewer (no pictures needed)
# --------------------------------------------------------------------------------------------

HOUSE = r"dz\structures\residential\houses\house_1w01.p3d"
HOUSE2 = r"dz\structures\residential\houses\house_2w01.p3d"


def _config():
    if sys.platform != "win32" or os.environ.get("BULDOZER_LIVE") != "1":
        pytest.skip("live viewer tests are opt-in: set BULDOZER_LIVE=1")
    from buldozer import BuldozerConfig, BuldozerError
    try:
        return BuldozerConfig.detect()
    except BuldozerError as e:
        pytest.skip(str(e))


def _start(kind, cfg):
    from buldozer import ObjectLink, TerrainLink
    link = (ObjectLink if kind == "model" else TerrainLink)(cfg)
    link.launch()
    try:
        link.wait_ready(120, picture=False)
    except Exception:
        errors = link.script_errors()
        link.close()
        assert not errors, errors
        raise
    return link


def _close(link):
    errors = link.script_errors()
    link.close()
    assert not errors, errors                                  # nothing from the channel's script


def _round_trip(link, pos, yaw, pitch, fov):
    v = link.set_view(pos, yaw=yaw, pitch=pitch, fov=fov)
    g = link.view()
    for got in (v, g):
        assert got.owner == "script"
        assert got.position == pytest.approx(pos, abs=0.01)
        assert (got.yaw - yaw + 180) % 360 - 180 == pytest.approx(0, abs=0.01)
        assert got.pitch == pytest.approx(pitch, abs=0.01) and got.fov == pytest.approx(fov, abs=0.01)
        assert got.direction == pytest.approx(S.direction_of(yaw, pitch), abs=0.01)
    return g


@pytest.mark.data
@pytest.mark.parametrize("kind", ["terrain", "model"])
def test_live_script_channel(kind):
    cfg = _config()
    link = _start(kind, cfg)
    try:
        ping = link.script.ping()
        assert ping["kind"] == kind and int(ping["frame"]) > 0
        before = link.view()
        assert before.owner == "editor" and before.fov is None
        _round_trip(link, (1234.5, 87.25, 2345.75), 135.0, -20.0, 0.9)
        _round_trip(link, (-3.0, 2.0, -8.0), -60.0, -89.0, 0.6)
        if kind == "terrain":
            v = link.set_camera((100.0, 50.0, 100.0), (100.0, 0.0, 150.0))
            assert v.yaw == pytest.approx(0, abs=0.01) and v.pitch == pytest.approx(-45, abs=0.01)
        rel = link.release_view()
        assert "does not return" in rel["note"] and link.view().owner == "editor"
        link.script.set_date(2026, 6, 21, 12, 0)
        assert link.script.events() == []
    finally:
        _close(link)


@pytest.mark.data
def test_live_model_swap_keeps_the_view():
    cfg = _config()
    if not (cfg.workdir / HOUSE).exists() or not (cfg.workdir / HOUSE2).exists():
        pytest.skip("vanilla models not on the work drive")
    link = _start("model", cfg)
    try:
        link.show(HOUSE, timeout=90)
        _round_trip(link, (6.0, 3.0, -12.0), -25.0, -8.0, 0.8)
        link.show(HOUSE2, timeout=90)
        _round_trip_view = link.view()
        assert _round_trip_view.owner == "script"
        assert _round_trip_view.position == pytest.approx((6.0, 3.0, -12.0), abs=0.01)
        assert _round_trip_view.fov == pytest.approx(0.8, abs=0.01)
        assert [e["verb"] for e in link.script.events()] == ["event.camera_lost"]
    finally:
        _close(link)


@pytest.mark.data
def test_live_two_viewers_and_cleanup():
    from buldozer import running_viewers, cleanup
    cfg = _config()
    a = _start("terrain", cfg)
    try:
        b = _start("model", cfg)
        try:
            assert a.profile != b.profile
            a.set_view((10.0, 20.0, 30.0), yaw=10.0, pitch=-5.0)
            b.set_view((1.0, 2.0, 3.0), yaw=-170.0, pitch=15.0)
            assert a.view().position == pytest.approx((10, 20, 30), abs=0.01)
            assert b.view().position == pytest.approx((1, 2, 3), abs=0.01)
            assert a.script.ping()["kind"] == "terrain" and b.script.ping()["kind"] == "model"
            found = {str(v.profile): v for v in running_viewers()}
            assert str(a.profile) in found and str(b.profile) in found
            assert found[str(a.profile)].pid == a.pid and found[str(b.profile)].script
            # a second channel to the same viewer, as another process would make it
            other = found[str(b.profile)].channel()
            assert other.view().position == pytest.approx((1, 2, 3), abs=0.01)
            rep = cleanup()
            assert str(a.profile) in rep["taken"] and str(b.profile) in rep["taken"]
            assert a.is_alive() and b.is_alive()
        finally:
            _close(b)
        rep = cleanup()
        assert str(b.profile) in [p["profile"] for p in rep["pruned"]] and str(a.profile) in rep["taken"]
        assert not list(b.profile.glob("buldozer_*.txt")) and not (b.profile / "viewer.json").exists()
        assert len(list(b.profile.glob("*.RPT"))) <= 4 and len(list(b.profile.glob("*.mdmp"))) <= 2
    finally:
        _close(a)


@pytest.mark.data
def test_live_dead_viewer_raises_lost():
    from buldozer import Lost
    cfg = _config()
    link = _start("model", cfg)
    try:
        ch = link.script
        link._proc.kill()
        with pytest.raises(Lost):
            ch.ping(timeout=10)
    finally:
        link.close()


@pytest.mark.data
def test_live_picture_follows_the_view():
    from buldozer import capture
    cfg = _config()
    if not (cfg.workdir / HOUSE).exists():
        pytest.skip("vanilla model not on the work drive")
    link = _start("model", cfg)
    try:
        try:
            capture.grab(link.hwnd, max_size=160)
        except capture.CaptureError:
            pytest.skip("the viewer presents nothing (display off?)")
        link.show(HOUSE, timeout=90)
        editor = link.view()                                    # the viewer's own framing of the model
        a = link.screenshot(stable=True)
        p = editor.position
        b = link.shoot(p, yaw=editor.yaw + 180.0, pitch=editor.pitch, fov=0.9)   # turned round
        c = link.shoot(p, yaw=editor.yaw, pitch=editor.pitch, fov=0.9)
        assert capture.difference(a, b) > 0.05 and capture.difference(b, c) > 0.05
    finally:
        _close(link)
