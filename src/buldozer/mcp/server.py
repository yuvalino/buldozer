"""MCP server that lets an AI client drive Bohemia's editor viewer (Buldozer) over stdio.

    buldozer-mcp [--workdir P:\\] [--out DIR] [--max-buldozers N] [--inline-max PIXELS]

One server process serves one client session, so every session has its own Buldozer instances.
Each tool returns a short JSON text block followed by its images (PNG, reduced to
``--inline-max`` pixels; the full-size file path is in the JSON under ``files``).
"""
from __future__ import annotations

import argparse
import functools
import inspect
import json
import typing

from . import tools as _tools
from .results import Reply, png_bytes
from .workspace import Workspace, WorkspaceError

__all__ = ["build_server", "main"]

INSTRUCTIONS = """\
buldozer drives the real engine viewer ("Buldozer") of DayZ: true materials, animations, live terrain edits.
* Start a viewer with buldozer_start (slow: tens of seconds), reuse it, stop it with buldozer_stop when done.
  mode "object" shows one model (buldozer_show_model, buldozer_controllers, buldozer_set_controller,
  buldozer_check_animation, buldozer_check_rtm);
  mode "terrain" loads a region of a world (buldozer_load_world, buldozer_edit_objects).
* buldozer_camera aims the camera in either mode: eye position plus a target point, or yaw/pitch in degrees,
  and an optional field of view in degrees; buldozer_view reports where it is.  Its heights count from the ground
  (postype "agl") unless postype says otherwise; every other height, in and out, is a world height (postype "asl").
* buldozer_screenshot / buldozer_record return pictures; buldozer_run does several steps in one call;
  buldozer_compare shows several viewers side by side.
* buldozer_attach adds a viewer another buldozer process started (camera, pictures and, in terrain mode, the environment).
Coordinates are metres: x east, y up, z north.  Paths are game paths on the work drive such as
dz\\structures\\residential\\houses\\house_1w01.p3d.
"""


def _to_content(reply: Reply, image_cls):
    data = dict(reply.data)
    if reply.files:
        data["files"] = reply.files
    out = [json.dumps(data, default=_json, separators=(",", ":"))]
    out += [image_cls(data=png_bytes(im), format="png") for im in reply.images]
    return out


def _json(o):
    try:
        import numpy as np
        if isinstance(o, np.generic):
            return o.item()
        if isinstance(o, np.ndarray):
            return o.tolist()
    except ImportError:
        pass
    return str(o)


def _wrap(fn, ws: Workspace, image_cls):
    """``fn(ws, **kw) -> Reply`` as a function an MCP server can register (``ws`` bound, typed signature)."""
    sig = inspect.signature(fn)
    hints = typing.get_type_hints(fn)
    params = [p.replace(annotation=hints.get(p.name, typing.Any)) for p in list(sig.parameters.values())[1:]]

    @functools.wraps(fn)
    def tool(**kw):
        try:
            return _to_content(fn(ws, **kw), image_cls)
        except WorkspaceError as e:
            return [json.dumps({"error": str(e)})]
        except Exception as e:      # noqa: BLE001 - report it to the model instead of killing the session
            return [json.dumps({"error": f"{type(e).__name__}: {e}"})]

    tool.__signature__ = sig.replace(parameters=params, return_annotation=list)
    tool.__annotations__ = {p.name: p.annotation for p in params} | {"return": list}
    del tool.__wrapped__                # so the server inspects the wrapper, not fn
    return tool


def build_server(ws: Workspace):
    """An MCP server with every tool of :mod:`buldozer.mcp.tools` bound to ``ws``."""
    try:                                    # mcp 2.x
        from mcp.server.mcpserver import MCPServer as Server, Image
    except ImportError:                     # mcp 1.x
        from mcp.server.fastmcp import FastMCP as Server, Image
    server = Server("buldozer", instructions=INSTRUCTIONS)
    for name, fn in _tools.TOOLS.items():
        server.tool(name=name, description=inspect.getdoc(fn), structured_output=False)(_wrap(fn, ws, Image))
    return server


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="buldozer-mcp", description=__doc__.split("\n")[0])
    ap.add_argument("--workdir", default=None, help="the work drive game paths are relative to (default: BULDOZER_WORKDIR or P:\\)")
    ap.add_argument("--out", default=None, help="where full-size images are written (default: a temp folder)")
    ap.add_argument("--max-buldozers", type=int, default=2, help="how many viewers one session may run")
    ap.add_argument("--inline-max", type=int, default=1024, help="longest side of images returned inline")
    args = ap.parse_args(argv)
    ws = Workspace(workdir=args.workdir, out_dir=args.out, max_instances=args.max_buldozers, inline_max=args.inline_max)
    try:
        build_server(ws).run("stdio")
    finally:
        ws.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
