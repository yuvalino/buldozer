"""The tools, as plain functions ``fn(ws, **arguments) -> Reply``.

Nothing here knows about MCP: ``server.py`` wraps these, and scripts or tests can call them
directly.  Image tools write the full-size PNG to ``ws.out_dir`` and return a reduced copy.
"""
from __future__ import annotations

import fnmatch
import math
import time

import numpy as np

from .results import Reply, tile
from .workspace import Workspace, WorkspaceError

__all__ = ["TOOLS", "call"]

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
# data (read with bisbox, no viewer needed)
# =============================================================================================
def find_files(ws: Workspace, folder: str, pattern: str = "*.p3d", limit: int = 50) -> Reply:
    """List files on the work drive below ``folder`` whose name matches ``pattern`` (shell wildcards)."""
    base = ws.resolve(folder)
    if not base.is_dir():
        raise WorkspaceError(f"no folder {folder} on the work drive ({ws.workdir})")
    names = []
    for p in base.rglob("*"):
        if p.is_file() and fnmatch.fnmatch(p.name.lower(), pattern.lower()):
            names.append(ws.game_path(p))
            if len(names) > limit:
                break
    return Reply({"folder": folder, "pattern": pattern, "count": min(len(names), limit), "files": names[:limit],
                  "truncated": len(names) > limit})


def model_animations(ws: Workspace, model: str) -> Reply:
    """Controllers ("animation sources") a model has, with their value ranges and the animations they drive.
    Read from a binarized model's own table, else from the nearest model.cfg."""
    from ..object import controllers_of
    path = ws.resolve(model)
    if not path.is_file():
        raise WorkspaceError(f"no model {model} on the work drive ({ws.workdir})")
    ctl = controllers_of(path)
    return Reply({"model": model, "controllers": [{"controller": k, "min": v["min"], "max": v["max"],
                                                   "animations": v["animations"]} for k, v in ctl.items()]})


def world_info(ws: Workspace, world: str) -> Reply:
    """Size, grid, height range and object counts of a terrain (.wrp file)."""
    w = ws.world(world)
    counts = np.bincount(w.objects["model"], minlength=len(w.models)) if len(w.objects) else np.zeros(0, int)
    top = np.argsort(counts)[::-1][:15]
    return Reply({"world": world, "grid": list(w.grid_size),
                  "cell_size_m": float(w.cell_size), "size_m": _round(w.size),
                  "height_min": _round(w.heights.min()), "height_max": _round(w.heights.max()),
                  "objects": int(len(w.objects)), "models": len(w.models),
                  "ground_materials": len(w.materials),
                  "most_used_models": [{"model": w.models[i], "count": int(counts[i])} for i in top if counts[i]]})


def height_at(ws: Workspace, world: str, x: float, z: float) -> Reply:
    """Terrain surface height at a point (metres; x east, z north)."""
    w = ws.world(world)
    return Reply({"x": x, "z": z, "height": _round(w.height_at(x, z), 3)})


def objects_in_area(ws: Workspace, world: str, x: float, z: float, radius: float = 100.0,
                    model_filter: str | None = None, limit: int = 50) -> Reply:
    """Objects within ``radius`` metres of a point, nearest first, with a count per model."""
    w = ws.world(world)
    pos = w.positions
    d_all = np.hypot(pos[:, 0] - x, pos[:, 2] - z)
    hits = np.flatnonzero(d_all <= radius)
    if model_filter and len(hits):
        pat = model_filter.lower()
        keep = np.array([fnmatch.fnmatch(w.models[m].lower(), pat) or pat in w.models[m].lower()
                         for m in w.objects["model"][hits]], dtype=bool)
        hits = hits[keep]
    d = d_all[hits]
    order = np.argsort(d)
    per_model: dict = {}
    for mi in w.objects["model"][hits]:
        per_model[w.models[mi]] = per_model.get(w.models[mi], 0) + 1
    rows = [{"index": int(hits[i]), "id": int(w.objects["id"][hits[i]]), "model": w.models[w.objects["model"][hits[i]]],
             "position": _round(pos[hits[i]]), "distance": _round(d[i], 1)} for i in order[:limit]]
    return Reply({"center": [x, z], "radius": radius, "count": int(len(hits)), "objects": rows,
                  "truncated": len(hits) > limit,
                  "by_model": dict(sorted(per_model.items(), key=lambda kv: -kv[1])[:25])})


# =============================================================================================
# Buldozer ("engine" backend)
# =============================================================================================
def _shot(ws: Workspace, inst, name: str, reply: Reply | None = None, settle: bool = True) -> Reply:
    """Capture the instance's window into the reply, with its status line."""
    from .. import capture
    img = capture.wait_stable(inst.link.hwnd) if settle else inst.link.screenshot()
    reply = reply or Reply()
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
    """Set one animation controller of the shown model (names from model_animations)."""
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
        r = Reply({"rtm": rtm, "phase": phase})
        return _shot(ws, inst, "rtm", r) if capture else Reply({**r.data, **inst.status()})


def buldozer_environment(ws: Workspace, time_of_day: float | None = None, overcast: float | None = None,
                         fog: float | None = None, buldozer: str | None = None, capture: bool = True) -> Reply:
    """Read the environment, or change it: time of day in hours, overcast and fog 0..1."""
    inst = ws.get(buldozer)
    with inst.lock:
        link = inst.link
        if not hasattr(link, "set_environment"):
            raise WorkspaceError(f"environment control is not available in {inst.mode} mode")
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
                    pitch: float | None = None, buldozer: str | None = None, capture: bool = True) -> Reply:
    """Aim a Buldozer's camera (any mode): eye ``position`` [x, y, z] metres (model space in object mode)
    looking at ``target`` [x, y, z], or along ``yaw`` (degrees clockwise from north) and ``pitch`` (degrees,
    negative looks down).  ``fov`` is the field of view in degrees.  Without target/yaw/pitch the current
    orientation is kept.  Returns the view now in force."""
    inst = ws.get(buldozer)
    with inst.lock:
        link = inst.link
        if _has_channel(link):
            v = link.set_view(tuple(position), look_at=None if target is None else tuple(target), yaw=yaw,
                              pitch=pitch, fov=None if fov is None else math.radians(float(fov)))
            inst.state["camera"] = _round(position, 1)
            r = Reply({"view": _view_data(v)})
        else:
            if any(a is not None for a in (target, fov, yaw, pitch)):
                raise WorkspaceError("this Buldozer runs without the script channel: only the position (x, z) "
                                     "can be set")
            link.set_camera(tuple(position))
            inst.state["camera"] = _round(position, 1)
            r = Reply({"position": _round(position)})
        return _shot(ws, inst, "camera", r) if capture else Reply({**r.data, **inst.status()})


def buldozer_view(ws: Workspace, buldozer: str | None = None) -> Reply:
    """The view a Buldozer shows now: position, direction, yaw/pitch, field of view (degrees), and whether
    it is buldozer's camera ("script") or the viewer's own ("editor")."""
    inst = ws.get(buldozer)
    with inst.lock:
        if not _has_channel(inst.link):
            raise WorkspaceError("this Buldozer runs without the script channel")
        return Reply({"view": _view_data(inst.link.view()), **inst.status()})


def buldozer_attach(ws: Workspace, profile: str) -> Reply:
    """Add a Buldozer that is already running (started by another buldozer process) to this session, by its
    profile folder.  Only its script channel is usable (camera, view, screenshot); stopping it only detaches."""
    inst = ws.attach(profile)
    with inst.lock:
        ping = inst.link.script.ping()
    return Reply({**inst.status(), "profile": str(inst.link.profile), "pid": inst.link.pid,
                  "kind": ping.get("kind") or inst.link.info.kind, "frame": ping.get("frame")})


def buldozer_edit_objects(ws: Workspace, operations: list, buldozer: str | None = None, capture: bool = True) -> Reply:
    """Apply object edits to a terrain-mode Buldozer.  Each operation is one of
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
    frames, labels, log = [], [], []
    from .. import capture as cap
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
                frames.append(cap.wait_stable(inst.link.hwnd))
                labels.append(f"{i}: {name} " + " ".join(f"{k}={v}" for k, v in step.items())[:40])
        r = Reply({"steps": log})
        if capture == "each" and frames:
            if inst.mode == "object":
                frames = _autocrop(frames)
            r.data.update(inst.status())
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


def check_animation(ws: Workspace, model: str, controller: str | None = None, steps: int = 5,
                    buldozer: str | None = None, crop: bool = True) -> Reply:
    """Show a model in Buldozer and sweep an animation controller across its range, returning one labelled
    sheet.  Without ``controller`` every controller of the model is swept (one row each).  ``crop`` trims
    the frames to the model, since the viewer's camera cannot be moved in object mode."""
    info = model_animations(ws, model).data
    ctls = [c for c in info["controllers"] if controller is None or c["controller"].lower() == controller.lower()]
    if not ctls:
        raise WorkspaceError(f"{model} has no controller {controller!r}; it has: "
                             f"{[c['controller'] for c in info['controllers']] or 'none'}")
    inst = ws.get(buldozer, "object")
    from .. import capture as cap
    frames, labels, ranges = [], [], {}
    t0 = time.perf_counter()
    with inst.lock:
        if inst.model != model:
            inst.link.show(model, wait=True)
            inst.model, inst.state = model, {}
        for c in ctls:
            for v in np.linspace(c["min"], c["max"], max(2, int(steps))):
                lo, hi = inst.link.set_controller(c["controller"], float(v))
                frames.append(cap.wait_stable(inst.link.hwnd))
                labels.append(f"{c['controller']} = {v:.2f}")
            ranges[c["controller"]] = [lo, hi]
            inst.link.set_controller(c["controller"], float(c["min"]))      # leave it at rest
    if crop:
        frames = _autocrop(frames)
    r = Reply({**inst.status(), "controllers": [c["controller"] for c in ctls], "reported_ranges": ranges,
               "frames": len(frames), "seconds": round(time.perf_counter() - t0, 1)})
    return r.add_image(tile(frames, cols=max(2, int(steps)), labels=labels),
                       ws.out_path("check_animation"), max(ws.inline_max, 1792))


def check_rtm(ws: Workspace, model: str, rtm: str, steps: int = 6, buldozer: str | None = None) -> Reply:
    """Show a model in Buldozer with a skeletal animation file and return its poses across the animation."""
    inst = ws.get(buldozer, "object")
    from .. import capture as cap
    frames, labels = [], []
    with inst.lock:
        if inst.model != model:
            inst.link.show(model, wait=True)
            inst.model, inst.state = model, {}
        inst.link.set_rtm(rtm)
        for p in np.linspace(0.0, 1.0, max(2, int(steps))):
            inst.link.set_phase(float(p))
            frames.append(cap.wait_stable(inst.link.hwnd))
            labels.append(f"phase {p:.2f}")
        inst.state["rtm"] = rtm
    return Reply({**inst.status(), "frames": len(frames)}).add_image(
        tile(frames, cols=min(6, len(frames)), labels=labels), ws.out_path("check_rtm"), max(ws.inline_max, 1792))


def compare(ws: Workspace, instances: list | None = None, steps: list | None = None) -> Reply:
    """Run the same steps on several Buldozers at once and return their windows side by side, labelled.
    Without steps it just captures them.  Use it for before/after or object-next-to-terrain views."""
    from concurrent.futures import ThreadPoolExecutor
    from .. import capture as cap
    insts = [ws.get(i) for i in (instances or list(ws.instances))]
    if not insts:
        raise WorkspaceError("no Buldozer is running")

    def one(inst):
        if steps:
            buldozer_run(ws, steps, buldozer=inst.id, capture="none")
        with inst.lock:
            return cap.wait_stable(inst.link.hwnd)
    with ThreadPoolExecutor(max_workers=len(insts)) as ex:
        frames = list(ex.map(one, insts))
    labels = [f"{i.id}: {i.model or i.world or i.mode}" for i in insts]
    return Reply({"instances": [i.status() for i in insts]}).add_image(
        tile(frames, cols=len(frames), labels=labels, cell_max=960), ws.out_path("compare"), max(ws.inline_max, 1920))


STEP_TOOLS.update({
    "show_model": buldozer_show_model, "set_controller": buldozer_set_controller, "set_rtm": buldozer_set_rtm,
    "environment": buldozer_environment, "load_world": buldozer_load_world, "camera": buldozer_camera,
    "edit_objects": buldozer_edit_objects,
})

#: name -> function, in the order the server lists them
TOOLS = {f.__name__: f for f in (
    find_files, model_animations, world_info, height_at, objects_in_area,
    buldozer_start, buldozer_stop, buldozer_list, buldozer_show_model, buldozer_set_controller, buldozer_set_rtm,
    buldozer_environment, buldozer_load_world, buldozer_camera, buldozer_view, buldozer_attach,
    buldozer_edit_objects, buldozer_screenshot, buldozer_record, buldozer_run, check_animation, check_rtm, compare,
)}


def call(ws: Workspace, name: str, **arguments) -> Reply:
    """Run a tool by name."""
    try:
        fn = TOOLS[name]
    except KeyError:
        raise WorkspaceError(f"unknown tool {name!r}") from None
    return fn(ws, **arguments)
