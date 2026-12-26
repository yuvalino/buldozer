"""The tools, as plain functions ``fn(ws, **arguments) -> Reply``.

Nothing here knows about MCP: ``server.py`` wraps these, and scripts or tests can call them
directly.  Image tools write the full-size PNG to ``ws.out_dir`` and return a reduced copy.
"""
from __future__ import annotations

import math
import time

import numpy as np

from ..scene import check_postype, weather_values
from .results import Reply, tile
from .workspace import Workspace, WorkspaceError

__all__ = ["TOOLS", "call"]

POSE_WINDOW = 0.6              # seconds a pose must hold still in a sweep, where light and textures stay as they are
MIDSUMMER = (2026, 6, 21)       # the day buldozer_environment sets the clock on in terrain mode


def _size(size):
    if isinstance(size, str):
        w, _, h = size.lower().partition("x")
        return int(w), int(h)
    return int(size[0]), int(size[1])


def _round(v, n=2):
    if isinstance(v, (list, tuple)) or (isinstance(v, np.ndarray) and v.ndim):
        return [_round(x, n) for x in v]
    return round(float(v), n)


# =============================================================================================
# Buldozer
# =============================================================================================
def buldozer_controllers(ws: Workspace, model: str) -> Reply:
    """Animation controllers ("animation sources") of a model, as buldozer_set_controller takes them, with their
    value ranges and the animations they drive.  Read from the model file; needs no running Buldozer."""
    from ..object import controllers_of
    path = ws.resolve(model)
    if not path.is_file():
        raise WorkspaceError(f"no model {model} on the work drive ({ws.workdir})")
    ctl = controllers_of(path)
    return Reply({"model": model, "controllers": [{"controller": k, "min": v["min"], "max": v["max"],
                                                   "animations": v["animations"]} for k, v in ctl.items()]})


def _settled(inst, label: str = "", missed: list | None = None, **kw):
    """A settled frame.  One still changing at the end of the wait has its label put in ``missed``."""
    if inst.state.get("playing"):                   # an animation never settles; time for textures only
        return inst.link.screenshot_settled(3.0, **kw)[0]
    img, settled = inst.link.screenshot_settled(**kw)
    if not settled and missed is not None:
        missed.append(label)
    return img


def _tell(reply: Reply, missed: list) -> Reply:
    if missed:
        reply.data["not_settled"] = missed
        reply.data["note"] = "these pictures were still changing when they were taken"
    return reply


def _shot(ws: Workspace, inst, name: str, reply: Reply | None = None, settle: bool = True) -> Reply:
    """The instance's next settled frame in the reply, with its status line."""
    reply = reply or Reply()
    missed: list = []
    img = _settled(inst, name, missed) if settle else inst.link.screenshot()
    _tell(reply, missed)
    reply.data.update(inst.status())
    return reply.add_image(img, ws.out_path(f"{inst.id}_{name}"), ws.inline_max)


def buldozer_start(ws: Workspace, mode: str = "object", size="1280x720", allow_focus: bool = False) -> Reply:
    """Start a Buldozer (the real engine viewer) in the background.  mode "object" shows single models and
    plays their animations; mode "terrain" shows a piece of a world that can be edited live.  Returns its id.
    The viewer is kept inactive so it cannot move the user's mouse pointer; an inactive viewer may draw
    models untextured.  allow_focus=true lets it be active during loads (correct pictures) but the engine
    then moves the user's pointer: only use it when the user has agreed."""
    t0 = time.perf_counter()
    inst = ws.start(mode, _size(size), allow_focus=bool(allow_focus))
    inst.link.wait_ready()
    inst.state["allow_focus"] = bool(allow_focus)
    return Reply({**inst.status(), "startup_seconds": round(time.perf_counter() - t0, 1),
                  "running": list(ws.instances), "desktop": _disturbance(inst)})


def _disturbance(inst) -> dict:
    """What the viewer was seen doing to the user's desktop (focus grabs, pointer jumps), compactly."""
    try:
        d = inst.link.disturbance()
    except Exception:       # noqa: BLE001 - reporting only
        return {}
    grabs = d.get("focus_grabs") or []
    out = {"focus_grabs": len(grabs), "pointer_jumps": d.get("pointer_jumps_seen", 0),
           "pointer_clipped": d.get("pointer_clip_changes_seen", 0)}
    shim = d.get("shim")
    if shim:        # vwin: what the viewer tried and was kept from doing
        out["shim"] = {"pointer_moves_blocked": shim.get("set_pos_blocked", 0),
                       "confines_blocked": shim.get("clip_blocked", 0),
                       "focus_takes_blocked": shim.get("focus_blocked", 0),
                       "deactivations_hidden": shim.get("deactivations_swallowed", 0)}
    return out


def buldozer_stop(ws: Workspace, buldozer: str | None = None) -> Reply:
    """Close one Buldozer, or all of them when no id is given."""
    return Reply({"stopped": ws.stop(buldozer), "running": list(ws.instances)})


def buldozer_list(ws: Workspace) -> Reply:
    """Running Buldozer instances and what each one shows."""
    ws.reap()
    return Reply({"instances": [{**i.status(), "desktop": _disturbance(i)} for i in ws.instances.values()],
                  "limit": ws.max_instances})


def buldozer_show_model(ws: Workspace, model: str, buldozer: str | None = None, capture: bool = True) -> Reply:
    """Show a model in an object-mode Buldozer and return a screenshot once it is on screen."""
    inst = ws.get(buldozer, "object")
    t0 = time.perf_counter()
    with inst.lock:
        inst.link.show(model, wait=True)
        inst.model, inst.state = model, {}
        r = Reply({"seconds": round(time.perf_counter() - t0, 2), "backend": "engine"})
        return _shot(ws, inst, "model", r) if capture else Reply({**r.data, **inst.status()})


def buldozer_set_controller(ws: Workspace, controller: str, value: float, buldozer: str | None = None,
                            capture: bool = True) -> Reply:
    """Set one animation controller of the shown model (names from buldozer_controllers)."""
    inst = ws.get(buldozer, "object")
    with inst.lock:
        lo, hi = inst.link.set_controller(controller, float(value))
        inst.state.setdefault("controllers", {})[controller] = float(value)
        r = Reply({"controller": controller, "value": value, "range": [lo, hi]})
        return _shot(ws, inst, f"ctl_{controller}", r) if capture else Reply({**r.data, **inst.status()})


def buldozer_set_rtm(ws: Workspace, rtm: str | None, phase: float | None = None, buldozer: str | None = None,
                     capture: bool = True) -> Reply:
    """Play a skeletal animation file (.rtm) on the shown model; ``phase`` 0..1 freezes it at one pose."""
    inst = ws.get(buldozer, "object")
    with inst.lock:
        inst.link.set_rtm(rtm)
        if phase is not None:
            inst.link.set_phase(float(phase))
        inst.state["rtm"] = rtm
        inst.state["playing"] = bool(rtm) and phase is None
        r = Reply({"rtm": rtm, "phase": phase})
        return _shot(ws, inst, "rtm", r) if capture else Reply({**r.data, **inst.status()})


def buldozer_environment(ws: Workspace, time_of_day: float | None = None, overcast: float | None = None,
                         fog: float | None = None, buldozer: str | None = None, capture: bool = True,
                         rain: float | None = None, snow: float | None = None, wind: float | None = None,
                         lighting: str | None = None) -> Reply:
    """Read the environment, or change it: time of day in hours, overcast and fog 0..1.  Terrain mode also takes
    rain and snow 0..1, wind in m/s and a lighting file ("default", "darknight", "underground" or a game path)."""
    inst = ws.get(buldozer)
    with inst.lock:
        link = inst.link
        if not hasattr(link, "set_environment"):
            if not _has_channel(link) or getattr(link, "KIND", "") == "model":
                raise WorkspaceError("environment control is not available for this Buldozer")
            return _scene(ws, inst, time_of_day, lighting, dict(overcast=overcast, fog=fog, rain=rain, snow=snow,
                                                                wind=wind), capture)
        if any(v is not None for v in (rain, snow, wind, lighting)):
            raise WorkspaceError("rain, snow, wind and lighting need a terrain-mode Buldozer")
        changed = any(v is not None for v in (time_of_day, overcast, fog))
        if changed:
            link.set_environment(overcast=overcast, fog=fog,
                                 time=None if time_of_day is None else int(float(time_of_day) * 3600))
        env = link.environment()
        data = {k: (_round(v, 3) if isinstance(v, (float, tuple, list)) else v) for k, v in vars(env).items()}
        if "time" in data:
            data["time_of_day"] = round(data["time"] / 3600.0, 2)
        r = Reply({"environment": data})
        return _shot(ws, inst, "env", r) if (capture and changed) else Reply({**r.data, **inst.status()})


def _scene(ws: Workspace, inst, time_of_day, lighting, weather: dict, capture: bool) -> Reply:
    """buldozer_environment where there is a landscape: through the script channel."""
    link = inst.link
    # everything is checked before anything changes
    try:
        weather = weather_values(weather)
    except ValueError as e:
        raise WorkspaceError(str(e)) from None
    if time_of_day is not None:
        if not 0 <= float(time_of_day) < 24:
            raise WorkspaceError("time_of_day must be from 0 to less than 24 hours")
        minutes = min(round(float(time_of_day) * 60), 24 * 60 - 1)
    if lighting is not None:
        link.set_lighting(lighting)
    if time_of_day is not None:
        link.set_date(*MIDSUMMER, *divmod(minutes, 60))
    now = link.set_weather(**weather) if weather else link.weather()
    r = Reply({"environment": {k: v if isinstance(v, bool) else _round(v, 3) for k, v in now.items()}})
    if time_of_day is not None:
        r.data["environment"]["time_of_day"] = round(minutes / 60.0, 2)
    changed = bool(weather) or lighting is not None or time_of_day is not None
    return _shot(ws, inst, "env", r) if (capture and changed) else Reply({**r.data, **inst.status()})


def buldozer_load_world(ws: Workspace, world: str, x: float, z: float, radius: float = 300.0,
                        config_name: str | None = None, buldozer: str | None = None, capture: bool = True) -> Reply:
    """Send a square piece of a world (centre x, z; half-size radius, metres) to a terrain-mode Buldozer."""
    inst = ws.get(buldozer, "terrain")
    w = ws.world(world)
    t0 = time.perf_counter()
    region = (x - radius, z - radius, x + radius, z + radius)
    with inst.lock:
        info = inst.link.load_world(w, config_name or _world_class(world), region=region)
        inst.world, inst.region = world, tuple(_round(v, 1) for v in region)
        inst.link.set_camera((x, float(w.height_at(x, z)), z))
        r = Reply({"seconds": round(time.perf_counter() - t0, 1), "backend": "engine"})
        if isinstance(info, dict):
            r.data.update(info)
        return _shot(ws, inst, "world", r) if capture else Reply({**r.data, **inst.status()})


def _world_class(world: str) -> str:
    name = world.replace("/", "\\").rstrip("\\").rpartition("\\")[2]
    return name.rpartition(".")[0] if name.lower().endswith(".wrp") else name


def _has_channel(link) -> bool:
    cfg = getattr(link, "config", None)
    return cfg is None or bool(getattr(cfg, "script", False))


def _view_data(v) -> dict:
    d = v.to_dict()
    return {"position": _round(d["position"], 3), "direction": _round(d["direction"], 4), "yaw": _round(d["yaw"], 2),
            "pitch": _round(d["pitch"], 2), "roll": _round(d["roll"], 2),
            "fov_deg": None if d["fov"] is None else round(math.degrees(d["fov"]), 2), "owner": d["owner"]}


def buldozer_camera(ws: Workspace, position, target=None, fov: float | None = None, yaw: float | None = None,
                    pitch: float | None = None, buldozer: str | None = None, capture: bool = True,
                    postype: str = "agl") -> Reply:
    """Aim a Buldozer's camera (any mode): eye ``position`` [x, y, z] in metres (object mode stands
    the model at about [512, 50, 512]; buldozer_view right after buldozer_show_model gives the viewer's own framing)
    looking at ``target`` [x, y, z], or along ``yaw`` (degrees clockwise from north) and ``pitch`` (degrees,
    negative looks down).  ``fov`` is the field of view in degrees.  Without target/yaw/pitch the current
    orientation is kept.  ``postype`` is what the y of position and target counts from: "agl" (default) the
    ground below each, or the sea's surface; "agls" the highest roof, bridge or pier there; "atl" the terrain, or
    the sea floor; "asl" world height 0; "aslw" the sea's surface.  Returns the view now in force in world heights:
    pass a position from it back with postype "asl"."""
    try:
        postype = check_postype(postype)
    except ValueError as e:
        raise WorkspaceError(str(e)) from None
    inst = ws.get(buldozer)
    with inst.lock:
        link = inst.link
        if _has_channel(link):
            v = link.set_view(tuple(position), look_at=None if target is None else tuple(target), yaw=yaw,
                              pitch=pitch, fov=None if fov is None else math.radians(float(fov)),
                              **({"postype": postype} if postype != "agl" else {}))
            inst.state["camera"] = _round(v.position, 1)
            r = Reply({"view": _view_data(v)})
        else:
            if any(a is not None for a in (target, fov, yaw, pitch)):
                raise WorkspaceError("this Buldozer runs without the script channel: only the position (x, z) "
                                     "can be set")
            link.set_camera(tuple(position))
            at = [position[0], position[-1]]                   # the viewer keeps its own height
            inst.state["camera"] = _round(at, 1)
            r = Reply({"position_x_z": _round(at)})
        return _shot(ws, inst, "camera", r) if capture else Reply({**r.data, **inst.status()})


def buldozer_view(ws: Workspace, buldozer: str | None = None) -> Reply:
    """The view a Buldozer shows now: position (world heights, postype "asl"), direction, yaw/pitch, field of view (degrees), and whether
    it is buldozer's camera ("script") or the viewer's own ("editor")."""
    inst = ws.get(buldozer)
    with inst.lock:
        if not _has_channel(inst.link):
            raise WorkspaceError("this Buldozer runs without the script channel")
        return Reply({"view": _view_data(inst.link.view()), **inst.status()})


def buldozer_attach(ws: Workspace, profile: str) -> Reply:
    """Add a Buldozer that is already running (started by another buldozer process) to this session, by its
    profile folder.  Only its script channel is usable (camera, view, screenshot, and in terrain mode the environment); stopping it only detaches."""
    inst = ws.attach(profile)
    with inst.lock:
        ping = inst.link.script.ping()
    return Reply({**inst.status(), "profile": str(inst.link.profile), "pid": inst.link.pid,
                  "kind": ping.get("kind") or inst.link.info.kind, "frame": ping.get("frame")})


def buldozer_edit_objects(ws: Workspace, operations: list, buldozer: str | None = None, capture: bool = True) -> Reply:
    """Apply object edits to a terrain-mode Buldozer.  Positions are in world heights.  Each operation is one of
    {"op":"create","id":N,"model":"path.p3d","position":[x,y,z],"yaw":deg},
    {"op":"move","id":N,"position":[x,y,z],"yaw":deg}, {"op":"destroy","id":N,"position":[x,y,z]}."""
    inst = ws.get(buldozer, "terrain")
    done = []
    with inst.lock:
        for op in operations:
            kind = op.get("op")
            if kind == "create":
                inst.link.create_object(int(op["id"]), op["model"], _transform(op["position"], op.get("yaw", 0.0)))
            elif kind == "move":
                inst.link.move_objects([(int(op["id"]), _transform(op["position"], op.get("yaw", 0.0)))])
            elif kind == "destroy":
                inst.link.destroy_object(int(op["id"]), tuple(op["position"]))
            else:
                raise WorkspaceError(f"unknown op {kind!r} (create, move, destroy)")
            done.append(kind)
        r = Reply({"applied": done})
        return _shot(ws, inst, "edit", r) if capture else Reply({**r.data, **inst.status()})


def _transform(position, yaw_deg: float = 0.0) -> np.ndarray:
    """4x3 rows [aside, up, dir, position] for an upright object turned ``yaw`` degrees clockwise from north."""
    a = math.radians(float(yaw_deg))
    c, s = math.cos(a), math.sin(a)
    return np.array([[c, 0, -s], [0, 1, 0], [s, 0, c], [float(position[0]), float(position[1]), float(position[2])]],
                    dtype=np.float32)


def buldozer_screenshot(ws: Workspace, buldozer: str | None = None) -> Reply:
    """Screenshot of a Buldozer window as it is now."""
    inst = ws.get(buldozer)
    with inst.lock:
        return _shot(ws, inst, "shot", settle=False)


def buldozer_record(ws: Workspace, seconds: float = 3.0, fps: float = 5.0, output: str = "sheet", frames: int = 8,
                    buldozer: str | None = None) -> Reply:
    """Record a Buldozer window.  output "sheet" returns evenly spaced frames tiled into one image
    (cheapest to read); "gif" also writes an animated file and returns its path."""
    inst = ws.get(buldozer)
    with inst.lock:
        rec = inst.link.record(float(seconds), fps=float(fps))
    n = len(rec.frames)
    pick = np.linspace(0, n - 1, min(frames, n)).round().astype(int) if n else []
    labels = [f"{rec.times[i] - rec.times[0]:.1f}s" for i in pick]
    r = Reply({**inst.status(), "frames_recorded": n, "seconds": seconds})
    if output == "gif":
        path = ws.out_path(f"{inst.id}_record", ".gif")
        rec.save(path)
        r.data["file"] = path
    return r.add_image(tile([rec.frames[i] for i in pick], cols=4, labels=labels),
                       ws.out_path(f"{inst.id}_record_sheet"), max(ws.inline_max, 1536))


STEP_TOOLS = {}     # filled below: the tools usable as steps of buldozer_run


def buldozer_run(ws: Workspace, steps: list, buldozer: str | None = None, capture: str = "last") -> Reply:
    """Run several Buldozer steps in one call.  Each step is {"tool": "<name without buldozer_ prefix>", ...args},
    e.g. {"tool":"set_controller","controller":"doors1","value":1}.  capture: "last" returns one screenshot
    after the final step, "each" returns one labelled sheet with a frame per step, "none" returns none."""
    inst = ws.get(buldozer)
    frames, labels, log, missed = [], [], [], []
    with inst.lock:
        for i, step in enumerate(steps):
            step = dict(step)
            name = step.pop("tool")
            fn = STEP_TOOLS.get(name) or STEP_TOOLS.get(name.removeprefix("buldozer_"))
            if fn is None:
                raise WorkspaceError(f"step {i}: unknown tool {name!r} ({', '.join(STEP_TOOLS)})")
            out = fn(ws, buldozer=inst.id, capture=False, **step)
            log.append({"step": i, "tool": name, **{k: v for k, v in out.data.items()
                                                    if k not in ("buldozer", "mode", "alive")}})
            if capture == "each":
                labels.append(f"{i}: {name} " + " ".join(f"{k}={v}" for k, v in step.items())[:40])
                frames.append(_settled(inst, labels[-1], missed))
        r = Reply({"steps": log})
        if capture == "each" and frames:
            if inst.mode == "object":
                frames = _autocrop(frames)
            _tell(r, missed).data.update(inst.status())
            return r.add_image(tile(frames, cols=min(4, len(frames)), labels=labels),
                               ws.out_path(f"{inst.id}_run_sheet"), max(ws.inline_max, 1536))
        if capture == "last":
            return _shot(ws, inst, "run", r)
        r.data.update(inst.status())
        return r


def _autocrop(frames, margin: float = 0.12):
    """Crop a set of same-sized frames to what stands out from the backdrop in any of them.

    The viewer draws a model against a sky that only changes from row to row, so a pixel belongs to
    the subject when it differs from its row's median colour.  Returns the frames unchanged when
    nothing (or nearly everything) stands out.
    """
    stack = np.stack([np.asarray(f, dtype=np.int16) for f in frames])
    row = np.median(stack, axis=2, keepdims=True)
    mask = (np.abs(stack - row).sum(axis=3) > 60).any(axis=0)
    h, w = mask.shape
    # a row or column counts only when a real share of it stands out, so small overlays
    # (the viewer's frame counter in a corner) do not stretch the crop
    ys = np.flatnonzero(mask.sum(axis=1) >= max(3, 0.02 * w))
    xs = np.flatnonzero(mask.sum(axis=0) >= max(3, 0.02 * h))
    if len(ys) < 8 or len(xs) < 8 or mask.mean() > 0.6:
        return list(frames)
    my, mx = int((ys[-1] - ys[0]) * margin) + 8, int((xs[-1] - xs[0]) * margin) + 8
    y0, y1 = max(0, ys[0] - my), min(h, ys[-1] + my + 1)
    x0, x1 = max(0, xs[0] - mx), min(w, xs[-1] + mx + 1)
    return [np.ascontiguousarray(f[y0:y1, x0:x1]) for f in frames]


def buldozer_check_animation(ws: Workspace, model: str, controller: str | None = None, steps: int = 5,
                    buldozer: str | None = None, crop: bool = True) -> Reply:
    """Show a model in Buldozer and sweep an animation controller across its range, returning one labelled
    sheet.  Without ``controller`` every controller of the model is swept (one row each).  ``crop`` trims
    the frames to the model, since the viewer's camera cannot be moved in object mode."""
    info = buldozer_controllers(ws, model).data
    ctls = [c for c in info["controllers"] if controller is None or c["controller"].lower() == controller.lower()]
    if not ctls:
        raise WorkspaceError(f"{model} has no controller {controller!r}; it has: "
                             f"{[c['controller'] for c in info['controllers']] or 'none'}")
    inst = ws.get(buldozer, "object")
    frames, labels, missed, ranges = [], [], [], {}
    t0 = time.perf_counter()
    with inst.lock:
        if inst.model != model:
            inst.link.show(model, wait=True)
            inst.model, inst.state = model, {}
        for c in ctls:
            for v in np.linspace(c["min"], c["max"], max(2, int(steps))):
                lo, hi = inst.link.set_controller(c["controller"], float(v))
                labels.append(f"{c['controller']} = {v:.2f}")
                frames.append(_settled(inst, labels[-1], missed, **({"window": POSE_WINDOW} if frames else {})))
            ranges[c["controller"]] = [lo, hi]
            inst.link.set_controller(c["controller"], float(c["min"]))      # leave it at rest
    if crop:
        frames = _autocrop(frames)
    r = Reply({**inst.status(), "controllers": [c["controller"] for c in ctls], "reported_ranges": ranges,
               "frames": len(frames), "seconds": round(time.perf_counter() - t0, 1)})
    return _tell(r, missed).add_image(tile(frames, cols=max(2, int(steps)), labels=labels),
                       ws.out_path("check_animation"), max(ws.inline_max, 1792))


def buldozer_check_rtm(ws: Workspace, model: str, rtm: str, steps: int = 6, buldozer: str | None = None) -> Reply:
    """Show a model in Buldozer with a skeletal animation file and return its poses across the animation."""
    inst = ws.get(buldozer, "object")
    frames, labels, missed = [], [], []
    with inst.lock:
        if inst.model != model:
            inst.link.show(model, wait=True)
            inst.model, inst.state = model, {}
        inst.link.set_rtm(rtm)
        inst.state["playing"] = False                   # held at each phase
        for p in np.linspace(0.0, 1.0, max(2, int(steps))):
            inst.link.set_phase(float(p))
            labels.append(f"phase {p:.2f}")
            frames.append(_settled(inst, labels[-1], missed, **({"window": POSE_WINDOW} if frames else {})))
        inst.state["rtm"] = rtm
    return _tell(Reply({**inst.status(), "frames": len(frames)}), missed).add_image(
        tile(frames, cols=min(6, len(frames)), labels=labels), ws.out_path("check_rtm"), max(ws.inline_max, 1792))


def buldozer_compare(ws: Workspace, instances: list | None = None, steps: list | None = None) -> Reply:
    """Run the same steps on several Buldozers at once and return their windows side by side, labelled.
    Without steps it just captures them.  Use it for before/after or object-next-to-terrain views."""
    from concurrent.futures import ThreadPoolExecutor
    insts = [ws.get(i) for i in (instances or list(ws.instances))]
    if not insts:
        raise WorkspaceError("no Buldozer is running")

    missed: list = []

    def one(inst):
        if steps:
            buldozer_run(ws, steps, buldozer=inst.id, capture="none")
        with inst.lock:
            return _settled(inst, inst.id, missed)
    with ThreadPoolExecutor(max_workers=len(insts)) as ex:
        frames = list(ex.map(one, insts))
    labels = [f"{i.id}: {i.model or i.world or i.mode}" for i in insts]
    return _tell(Reply({"instances": [i.status() for i in insts]}), missed).add_image(
        tile(frames, cols=len(frames), labels=labels, cell_max=960), ws.out_path("compare"), max(ws.inline_max, 1920))


STEP_TOOLS.update({
    "show_model": buldozer_show_model, "set_controller": buldozer_set_controller, "set_rtm": buldozer_set_rtm,
    "environment": buldozer_environment, "load_world": buldozer_load_world, "camera": buldozer_camera,
    "edit_objects": buldozer_edit_objects,
})

#: name -> function, in the order the server lists them
TOOLS = {f.__name__: f for f in (
    buldozer_start, buldozer_stop, buldozer_list, buldozer_show_model, buldozer_set_controller, buldozer_set_rtm,
    buldozer_environment, buldozer_load_world, buldozer_camera, buldozer_view, buldozer_attach,
    buldozer_edit_objects, buldozer_screenshot, buldozer_record, buldozer_run, buldozer_controllers,
    buldozer_check_animation, buldozer_check_rtm, buldozer_compare,
)}


def call(ws: Workspace, name: str, **arguments) -> Reply:
    """Run a tool by name."""
    try:
        fn = TOOLS[name]
    except KeyError:
        raise WorkspaceError(f"unknown tool {name!r}") from None
    return fn(ws, **arguments)
