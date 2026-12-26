"""When a picture counts as settled: on made-up frames, and live (``BULDOZER_LIVE=1``)."""
import numpy as np
import pytest

from buldozer import capture
from buldozer.capture import Settling

STEP = 0.1


def picture(level=100.0, seed=0):
    """A scene with some structure, 320 x 640."""
    rng = np.random.default_rng(seed)
    coarse = rng.uniform(-40, 40, (20, 40))
    return np.clip(np.kron(coarse, np.ones((16, 16))) + level, 0, 255)


def settles(frame_at, seconds=15.0, **kw):
    """The time at which the rule calls it settled, or None."""
    rule = Settling(**kw)
    for i in range(int(seconds / STEP)):
        grey = np.clip(frame_at(i * STEP), 0, 255).astype(np.uint8)
        if rule.add(i * STEP, np.repeat(grey[:, :, None], 3, axis=2)):
            return i * STEP
    return None


def test_still_picture_takes_one_window():
    assert settles(lambda t: picture()) == pytest.approx(1.2, abs=0.15)
    assert settles(lambda t: picture(), window=0.4) == pytest.approx(0.4, abs=0.15)


def test_late_texture():
    """Nothing happens for a second, then the new textures arrive."""
    assert 2.0 < settles(lambda t: picture(seed=0 if t < 1.0 else 1)) < 3


def test_a_small_part_still_moving():
    def frame(t):
        p = picture()
        if t < 4:                                               # a door: 2 % of the picture
            p[100:164, int(60 * t):int(60 * t) + 64] = 250
        return p
    assert 4 < settles(frame) < 6


def test_creeping_brightness():
    """Eye adaptation: it creeps by half a level a second and then stops."""
    assert 5 < settles(lambda t: picture(120 - 0.5 * min(t, 5.6))) < 7.5
    assert 3 < settles(lambda t: picture(100 + 80 * np.exp(-t / 0.8))) < 7


def test_leaves_and_rain_do_not_count():
    rng = np.random.default_rng(5)
    speckle = rng.random((320, 640)) < 0.3
    assert settles(lambda t: picture() + speckle * rng.normal(0, 25, speckle.shape)) < 4


def test_never_and_other_sizes():
    assert settles(lambda t: picture(100 + 30 * np.sin(t * 2))) is None
    rule = Settling()
    for i in range(10):
        assert not rule.add(i * STEP, np.zeros((320, 640, 3), np.uint8))
    for i in range(10, 21):                                     # another size starts afresh
        assert not rule.add(i * STEP, np.zeros((160, 320, 3), np.uint8))
    with pytest.raises(ValueError):
        rule.add(9, np.zeros((8, 8, 3), np.uint8))


class Source:
    """Frames as vwin gives them; ``level(n)`` is the brightness of the n-th."""

    def __init__(self, level):
        self.level, self.n, self.fresh = level, 0, []

    def frame(self, timeout, fresh, alive):
        from types import SimpleNamespace
        self.n += 1
        self.fresh.append(fresh)
        px = np.full((64, 96, 4), self.level(self.n), np.uint8)
        return SimpleNamespace(width=96, height=64, stride=96 * 4, format=28, data=px.tobytes())


def test_wait_settled():
    src = Source(lambda n: 90)
    image, settled = capture.wait_settled(src, 5, window=0.3, interval=0.02, max_size=48)
    assert settled and image.shape == (32, 48, 3)
    assert src.fresh[0] == 2 and set(src.fresh[1:]) == {1}      # the first is drawn after the call
    restless = Source(lambda n: 40 * (n // 5 % 5))
    assert capture.wait_settled(restless, 0.8, window=0.3, interval=0.02)[1] is False
    with pytest.warns(capture.NotSettled):
        assert capture.wait_stable(restless, 0.5, window=0.3, interval=0.02).shape == (64, 96, 3)

    class Dead:
        def frame(self, **kw):
            raise RuntimeError("nothing presented")
    with pytest.raises(capture.CaptureError, match="nothing"):
        capture.wait_settled(Dead(), 0.1)


@pytest.mark.parametrize("alive", [None, lambda: False])
def test_a_viewer_that_stops_halfway_is_an_error(alive):
    class Dying(Source):
        def frame(self, **kw):
            if self.n > 5:
                raise RuntimeError("gone")
            return super().frame(**kw)
    with pytest.raises(capture.CaptureError, match="gone"):
        capture.wait_settled(Dying(lambda n: 90), 0.8, alive=alive)


def test_few_frames_and_long_windows():
    for step, window in ((0.35, 0.4), (0.35, 1.2), (0.8, 1.2), (0.1, 5.0)):
        rule = Settling(window)
        done = next((i * step for i in range(100) if rule.add(i * step, np.full((64, 96, 3), 90, np.uint8))), None)
        assert done is not None and window - 0.01 <= done < window + 4 * step, (step, window)
        assert not Settling(window).add(0, np.full((64, 96, 3), 90, np.uint8))


def test_every_line_that_asks_is_warned():
    import warnings

    from buldozer import _LinkBase

    class Link(_LinkBase):
        def __init__(self):
            self._source = Source(lambda n: 40 * (n // 5 % 5))

        frames = property(lambda self: self._source)

        def _check(self):
            pass

        def is_alive(self):
            return True

        def set_view(self, position, **kw):
            pass

        def __del__(self):
            pass

    link = Link()
    with warnings.catch_warnings(record=True) as seen:
        warnings.simplefilter("default")
        link.shoot((0, 0, 0), timeout=0.3)
        link.shoot((0, 0, 0), timeout=0.3)
        link.screenshot(stable=True, timeout=0.3)
    assert [w.category for w in seen] == [capture.NotSettled] * 3 and {w.filename for w in seen} == {__file__}
    assert link.settled is False and link.screenshot_settled(0.3)[1] is False


def test_mcp_names_the_pictures_that_did_not_settle(tmp_path):
    from buldozer.mcp import Workspace
    from buldozer.mcp import tools as T
    from buldozer.mcp.workspace import Instance

    class Link:
        waits = []

        def is_alive(self):
            return True

        def close(self):
            pass

        def set_rtm(self, rtm):
            pass

        def set_phase(self, phase):
            pass

        def screenshot_settled(self, timeout=15.0, **kw):
            self.waits.append(timeout)
            return np.full((64, 96, 3), 90, np.uint8), False
    ws = Workspace(out_dir=tmp_path)
    for k in ("b1", "b2"):
        ws.instances[k] = Instance(id=k, mode="object", link=Link(), model="m")
    assert sorted(T.buldozer_compare(ws).data["not_settled"]) == ["b1", "b2"]
    assert T.buldozer_check_rtm(ws, "m", "a.rtm", steps=2, buldozer="b1").data["not_settled"] == ["phase 0.00", "phase 1.00"]
    assert T.buldozer_set_rtm(ws, "a.rtm", phase=0.5, buldozer="b1").data["not_settled"] == ["rtm"]
    assert Link.waits[-1] == 15 and "not_settled" not in T.buldozer_set_rtm(ws, "a.rtm", buldozer="b1").data
    assert Link.waits[-1] == 3                                  # playing: no use waiting for it
    ws.instances.clear()


@pytest.mark.data
def test_live_pictures_are_final():
    """What is returned looks the same as the viewer some seconds later."""
    import time

    from buldozer import read_world
    from test_buldozer_script import _close, _config, _start
    cfg = _config()
    wrp = cfg.workdir / r"DZ\worlds\chernarusplus\world\ChernarusPlus.wrp"
    if not wrp.exists():
        pytest.skip("Chernarus is not on the work drive")
    link = _start("terrain", cfg)
    try:
        x, z = 6100, 7700
        link.load_world(read_world(wrp), "ChernarusPlus", region=(x - 300, z - 300, x + 300, z + 300))
        link.set_weather(overcast=0.2, wind=3)
        village = dict(look_at=(x, 5, z + 60), fov=0.9)
        for change in (lambda: link.set_date(2026, 6, 21, 11), lambda: link.set_date(2026, 6, 21, 23, 30),
                       lambda: link.set_date(2026, 6, 21, 15)):
            change()
            image = link.shoot((x, 25, z - 120), **village)
            assert link.settled
            time.sleep(4)
            later = link.screenshot()
            (a, _), (b, _) = Settling.reduce(image), Settling.reduce(later)
            assert np.abs(a - b).mean() < 2.5, (a.mean(), b.mean())
    finally:
        _close(link)
