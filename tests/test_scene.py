"""Weather, lighting, date and position types: on a stand-in channel, and live (``BULDOZER_LIVE=1``)."""
import math

import pytest

from buldozer import ScriptError, Unsupported
from buldozer import script as S
from buldozer.scene import DEFAULT_LIGHTING, POSTYPES, SceneControls, lighting_path


class FakeChannel:
    """Answers the requests as the in-viewer script does; the ground is ``x / 10 - 50``, the sea at
    0.75, and a pier at 30 covers x < 200."""

    old = False                    # the script of a buldozer from before position types

    def __init__(self):
        self.calls = []
        self.now = {k: "0.00000" for k in ("overcast", "fog", "rain", "snow", "wind", "fog_distance", "fog_height",
                                           "fog_bias")}

    def request(self, verb, timeout=None, **args):
        self.calls.append((verb, args))
        S.encode_request(1, verb, **args)                      # must be writable
        if verb == "env.weather":
            self.now.update({k: f"{v:.5f}" for k, v in args.items() if k in self.now})
            return {**self.now, "fog_volumetric": "false"}
        if verb == "env.lighting":
            return {"path": args["path"]}
        assert verb == "ground" and len(args) <= 101
        kind = args.pop("type")
        if self.old:
            raise ScriptError("unknown verb ground")

        def base(x):
            ground = x / 10 - 50
            top = max(ground, 30) if x < 200 else ground
            return {"atl": ground, "aslw": 0.75, "agl": max(ground, 0.75), "agls": max(top, 0.75)}[kind]
        return {"y" + k[2:]: f"{base(v[0]):.5f}" for k, v in args.items()}

    def set_date(self, *date, light=None):
        self.calls.append(("env.date", {"date": date, "light": light}))


class Viewer(SceneControls):
    def __init__(self, kind="terrain"):
        self.KIND = kind
        self.script = FakeChannel()


def test_weather():
    v = Viewer()
    now = v.set_weather(overcast=1, fog=0.25, wind=12)
    assert now["overcast"] == 1 and now["fog"] == 0.25 and now["wind"] == 12 and now["fog_volumetric"] is False
    assert v.script.calls == [("env.weather", dict(hold=1, light=DEFAULT_LIGHTING, overcast=1.0, fog=0.25, wind=12.0))]
    assert v.weather() == now and v.script.calls[-1] == ("env.weather", {})             # reading changes nothing
    for bad in (dict(overcast=1.1), dict(fog=-0.1), dict(wind=21), dict(rain=math.nan), dict(fog_bias=math.inf), {}):
        with pytest.raises(ValueError):
            v.set_weather(**bad)
    assert len(v.script.calls) == 2


def test_date_and_lighting():
    v = Viewer()
    v.set_date(2026, 6, 21, 23, 30)
    assert v.script.calls[-1] == ("env.date", {"date": (2026, 6, 21, 23, 30), "light": DEFAULT_LIGHTING})
    with pytest.raises(ValueError):
        v.set_date(2026, 2, 30, 12)
    assert lighting_path("default") == DEFAULT_LIGHTING
    assert v.set_lighting("darknight") == r"dz\data\lighting\lighting_darknight.txt"
    assert v.set_lighting(r"my\map\light.txt") == r"my\map\light.txt"
    with pytest.raises(ValueError):
        v.set_lighting(" ")
    game = Viewer("game")                                      # its world has its own lighting
    game.set_weather(rain=1)
    assert "light" not in game.script.calls[-1][1]


def test_position_types():
    v = Viewer()
    assert v.ground_height(1000, 5) == 50
    many = [(i, 0) for i in range(250)]
    assert v.ground_height(many) == pytest.approx([i / 10 - 50 for i in range(250)])
    assert v.ground_height([]) == []
    assert v.ground_height(100, 5, postype="agl") == 0.75 and v.ground_height(100, 5, postype="ASL") == 0

    land, sea, pier = (1000, 2, 5), (300, 2, 5), (100, 2, 5)
    want = {"agl": (52, 2.75, 2.75), "agls": (52, 2.75, 32), "atl": (52, -18, -38), "asl": (2, 2, 2),
            "aslw": (2.75, 2.75, 2.75)}
    assert set(want) == set(POSTYPES)
    for postype, heights in want.items():
        for p, y in zip((land, sea, pier), heights):
            assert v._world_heights(p, None, postype) == ((p[0], y, 5), None)
    assert v._world_heights(land, sea, "Agl") == ((1000, 52, 5), (300, 2.75, 5))             # each at its own spot
    cam = S.View((0, 9, 0), (0, 0, 1), 0, 0, 0, None, "script")
    assert v._world_heights(cam, None, "agl") == (cam, None)                                 # world heights already
    for bad in (((1, 2), None), (None, None), (None, (1, 2, 3)), ((1, 2, 3), (1, 2))):
        with pytest.raises(ValueError):
            v._world_heights(*bad, "agl")
    view = S.View((1, 2, 3), (0, 0, 1), 30.0, -5.0, 0.0, 0.8, "script")                      # back to an earlier view
    assert S.view_arguments(view) == ((1, 2, 3), 30, -5, 0, 0.8)
    assert S.view_arguments(view, yaw=90, fov=1) == ((1, 2, 3), 90, -5, 0, 1)
    assert S.view_arguments(view, look_at=(1, 2, 9))[1:3] == (0, 0)
    with pytest.raises(ValueError, match="agl, agls, atl, asl, aslw"):
        v._world_heights(land, None, "above")
    v.script.old = True
    with pytest.raises(Unsupported, match="asl"):
        v._world_heights(land, None, "agl")
    assert v._world_heights(land, None, "asl") == (land, None)


def test_model_viewer_has_no_landscape():
    v = Viewer("model")
    for call in (lambda: v.set_weather(fog=1), v.weather, v.set_lighting, lambda: v.set_date(2026, 6, 21, 12),
                 lambda: v.ground_height(1, 2), lambda: v._world_heights((1, 2, 3), None, "agls")):
        with pytest.raises(Unsupported):
            call()
    for postype in ("agl", "asl", "atl", "aslw"):              # nothing there to count from but 0
        assert v._world_heights((1, 2, 3), (4, 5, 6), postype) == ((1, 2, 3), (4, 5, 6))
    assert v.script.calls == []


def test_mcp_environment_and_camera(tmp_path):
    from buldozer.mcp import Workspace, WorkspaceError
    from buldozer.mcp import tools as T
    from buldozer.mcp.workspace import Instance

    class Cfg:
        script = True

    class Link(Viewer):
        config = Cfg()

        def is_alive(self):
            return True

        def close(self):
            pass

        def set_view(self, position, *, look_at=None, yaw=None, pitch=None, fov=None, postype="agl"):
            position, look_at = self._world_heights(position, look_at, postype)
            return S.View(tuple(position), (0, 0, 1), 0.0, 0.0, 0.0, fov, "script")

    ws = Workspace(out_dir=tmp_path)
    ws.instances["b1"] = Instance(id="b1", mode="terrain", link=Link())
    env = T.buldozer_environment(ws, time_of_day=23.5, rain=1, lighting="darknight", capture=False).data["environment"]
    assert env["rain"] == 1 and env["time_of_day"] == 23.5
    assert [c[0] for c in ws.instances["b1"].link.script.calls] == ["env.lighting", "env.date", "env.weather"]
    assert "time_of_day" not in T.buldozer_environment(ws).data["environment"]
    before = len(ws.instances["b1"].link.script.calls)
    for bad in (dict(time_of_day=24, lighting="darknight"), dict(time_of_day=23, overcast=5)):
        with pytest.raises(WorkspaceError):
            T.buldozer_environment(ws, capture=False, **bad)
    assert len(ws.instances["b1"].link.script.calls) == before          # refused before anything changed
    late = T.buldozer_environment(ws, time_of_day=23.999, capture=False).data["environment"]
    assert late["time_of_day"] == pytest.approx(23.98)
    for kw, y in (({}, 52), ({"postype": "agl"}, 52), ({"postype": "ASL"}, 2)):
        r = T.buldozer_camera(ws, [1000, 2, 5], target=[2000, 1, 5], capture=False, **kw)
        assert r.data["view"]["position"] == [1000, y, 5]
    with pytest.raises(WorkspaceError, match="postype"):
        T.buldozer_camera(ws, [1000, 2, 5], postype="up", capture=False)
    ws.instances["b1"] = Instance(id="b1", mode="object", link=Link("model"))
    with pytest.raises(WorkspaceError):
        T.buldozer_environment(ws, rain=1, capture=False)
    ws.instances.clear()


def test_shoot_in_an_older_subclass():
    from buldozer import _LinkBase

    class Old(_LinkBase):                                   # a subclass from before position types
        def __init__(self):
            self.seen = []

        def set_view(self, position, *, look_at=None, yaw=None, pitch=None, roll=0.0, fov=None):
            self.seen.append(position)

        def screenshot(self, **kw):
            return kw

        def __del__(self):
            pass

    old = Old()
    assert old.shoot((1, 2, 3), yaw=0, pitch=0) == {"stable": True} and old.seen == [(1, 2, 3)]
    with pytest.raises(TypeError):
        old.shoot((1, 2, 3), yaw=0, pitch=0, postype="asl")


@pytest.mark.data
def test_live_scene():
    import time

    import numpy as np
    from buldozer import TerrainLink, World, make_objects
    from test_buldozer_script import _close, _config, _start
    link = _start("terrain", _config())
    try:
        assert isinstance(link, TerrainLink)
        n = 256
        heights = np.fromfunction(lambda r, c: 5.0 + c * 0.5 + r * 0.25, (n, n)).astype(np.float32)
        heights[:20] = -30.0
        objects = make_objects(2)
        objects["id"], objects["model"] = (1, 2), (0, 1)
        objects["transform"][:, 3] = (300, 100, 2000), (300, 0, 100)
        world = World(cell_size=10.0, heights=heights, objects=objects,
                      models=[r"dz\structures\residential\houses\house_1w01.p3d",
                              r"dz\structures\industrial\harbour\pier_concrete2.p3d"])
        link.load_world(world, "ChernarusPlus")
        points = [(1003.0, 1207.0), (555.5, 901.25), (1500.0, 50.0)]
        assert link.ground_height(points) == pytest.approx([float(world.height_at(*p)) for p in points], abs=0.02)
        v = link.set_view((1000, 2, 1000), look_at=(1100, 2, 1000))
        assert v.position[1] == pytest.approx(float(world.height_at(1000, 1000)) + 2, abs=0.05)
        assert v.pitch == pytest.approx(math.degrees(math.atan2(5, 100)), abs=0.1)              # along the slope
        far, pier = (1500, 3, 50), (300, 3, 100)              # open sea; a pier 24 m above its origin
        ground = float(world.height_at(1500, 50))

        def eye(p, postype):
            return link.set_view(p, yaw=0, pitch=0, postype=postype).position[1]
        assert ground == -30 and eye(far, "asl") == pytest.approx(3) and eye(far, "atl") == pytest.approx(-27, abs=0.02)
        for postype in ("agl", "agls", "aslw"):
            assert 3.4 < eye(far, postype) < 4.1               # the sea rises and falls between 0.5 and 1
        assert 3.4 < eye(pier, "agl") < 4.1 and eye(pier, "agls") == pytest.approx(27, abs=0.05)
        v = link.set_camera((1000, 2, 1000), (1100, 2, 1000))
        assert v.position[1] == pytest.approx(float(world.height_at(1000, 1000)) + 2, abs=0.05)
        before = link.view()
        link.set_heights([(100, 100, 200.0)])
        assert link.set_view((1000, 2, 1000), yaw=0, pitch=0).position[1] == pytest.approx(202, abs=0.05)
        back = link.set_view(before)
        assert back.position == pytest.approx(before.position, abs=0.01) and back.yaw == pytest.approx(before.yaw, abs=0.01)

        link.set_view((1500, 60, 1500), yaw=0, pitch=5)
        now = link.set_weather(overcast=0, fog=0, rain=0, snow=0, wind=0)
        assert now["overcast"] == 0 and now["wind"] == pytest.approx(0.1)

        def bright():
            time.sleep(4)                                     # the eye adapts
            return float(link.screenshot()[80:300].mean())
        link.set_date(2026, 6, 21, 12)
        day = bright()
        assert link.set_weather(overcast=1)["overcast"] == 1
        cloudy = bright()
        link.set_date(2026, 6, 21, 23, 30)
        night = bright()
        assert day > cloudy * 1.15 and cloudy > night * 2, (day, cloudy, night)
        with pytest.raises(ScriptError, match="no file"):
            link.set_lighting(r"no\such\file.txt")
        assert link.weather()["overcast"] == 1                # still held
        link.load_world(world, "ChernarusPlus")               # a load drops the lighting ...
        link.set_view((1500, 60, 1500), yaw=0, pitch=5)
        link.set_weather(overcast=1)                          # ... and the next change brings it back
        link.set_date(2026, 6, 21, 23, 30)
        assert bright() == pytest.approx(night, abs=max(3.0, night * 0.3))
    finally:
        _close(link)
