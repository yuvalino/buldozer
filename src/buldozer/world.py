"""A terrain in the shape the terrain link sends: heights, ground materials and objects.

Read with :func:`read_world` (through bisbox), or build one by hand for tests and for
terrains that only exist in memory.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

__all__ = ["World", "OBJECT_DTYPE", "make_objects", "read_world"]

#: Structured dtype of ``World.objects``.
#:
#: ``transform`` is the engine's 4x3 matrix stored as rows ``[aside, up, dir, position]``
#: (world = aside*x + up*y + dir*z + position).  World axes: x = east, y = up, z = north.
OBJECT_DTYPE = np.dtype([
    ("model", "<i4"),
    ("id", "<i4"),
    ("transform", "<f4", (4, 3)),
])


def make_objects(n: int) -> np.ndarray:
    """``n`` objects with identity orientation at the origin."""
    a = np.zeros(n, dtype=OBJECT_DTYPE)
    a["transform"][:, 0, 0] = 1
    a["transform"][:, 1, 1] = 1
    a["transform"][:, 2, 2] = 1
    return a


@dataclass
class World:
    """Heightfield, ground materials and object placements.

    ``heights[row, col]``: row 0 is the southern edge (z = 0), column 0 the western edge
    (x = 0); sample ``[r, c]`` sits at ``(c * cell_size, r * cell_size)``.
    ``material_index[row, col]`` is the ground material of each land (texture) cell, an index
    into ``materials``; it may be coarser than the height grid.  ``objects["model"]`` indexes
    ``models``.
    """

    cell_size: float
    heights: np.ndarray
    models: list[str] = field(default_factory=list)
    objects: np.ndarray = field(default_factory=lambda: make_objects(0))
    materials: list[str] = field(default_factory=list)
    material_index: np.ndarray | None = None
    source: str = ""

    @property
    def grid_size(self) -> tuple[int, int]:
        """(columns, rows) of the height grid."""
        return self.heights.shape[1], self.heights.shape[0]

    @property
    def size(self) -> tuple[float, float]:
        """World extent in metres (x, z)."""
        return (self.heights.shape[1] * self.cell_size, self.heights.shape[0] * self.cell_size)

    @property
    def positions(self) -> np.ndarray:
        """(N, 3) object positions (x, y, z)."""
        return self.objects["transform"][:, 3, :]

    def height_at(self, x, z) -> np.ndarray:
        """Terrain surface height at world coordinates (vectorised).

        Each cell is two triangles split along the diagonal from (i+1, j) to (i, j+1); the
        height is the plane of the triangle under the point.  Outside the grid the nearest edge
        sample is used.
        """
        h = self.heights
        ny, nx = h.shape
        fx = np.clip(np.asarray(x, dtype=np.float64) / self.cell_size, 0.0, max(nx - 1, 1))
        fz = np.clip(np.asarray(z, dtype=np.float64) / self.cell_size, 0.0, max(ny - 1, 1))
        i0 = np.minimum(np.floor(fx).astype(np.int64), max(nx - 2, 0))
        j0 = np.minimum(np.floor(fz).astype(np.int64), max(ny - 2, 0))
        tx, tz = fx - i0, fz - j0
        i1, j1 = np.minimum(i0 + 1, nx - 1), np.minimum(j0 + 1, ny - 1)
        y00, y10, y01, y11 = h[j0, i0], h[j0, i1], h[j1, i0], h[j1, i1]
        lower = y00 + (y10 - y00) * tx + (y01 - y00) * tz
        upper = y01 + y10 - y11 + (y11 - y01) * tx + (y11 - y10) * tz
        return np.where(tx + tz <= 1.0, lower, upper)


def read_world(path) -> World:
    """Read a terrain file (binarised OPRW, DayZ's included, or an editable WRP) with bisbox.

    Raises ``OSError`` when the file cannot be read.
    """
    from bisbox.depbo.wrp import DeWrp, WrpError

    messages: list[str] = []

    def opened(source, **kw):
        # bisbox's error text goes to ``messages``, never to stdout (the MCP server talks there)
        d = DeWrp()
        d.err_callback = lambda text: messages.append(text.strip()) or True
        return d, d.wrp_Open(source, 0, d.err_callback, **kw)

    d, code = opened(str(path))
    if code == WrpError.RESIDUAL_BYTES:
        # The viewer's own export (a 1WZD) ends its object list with an empty entry (name
        # length 0) that still carries the 1WZD's extra dword; bisbox reads that entry without
        # it and stops on the 4 bytes left over.  Read it again without them.
        data = Path(path).read_bytes()
        if data[:4] == b"1WZD" and len(data) >= 12 and data[-8:-4] == b"\0\0\0\0":
            d, code = opened(data[:-4], name=str(path))
    if code:
        detail = "; ".join(m for m in messages if m)
        raise OSError(f"cannot read terrain {path} (bisbox error {code}" + (f": {detail})" if detail else ")"))
    nx, nz = d.wrp_GetMapDimensionsPtr()
    cell = float(d.wrp_GetMapResolution())
    heights = np.frombuffer(d.wrp_get_elevations(), dtype=np.float32).reshape(nz, nx).copy()

    materials = [layer.name for layer in d.wrp_get_rvmat()]
    material_index = None
    indices = d.wrp_get_rvmat_indices()
    if indices is not None and len(indices):
        tx, tz = d.wrp_GetLayerDimensionsPtr()
        material_index = np.asarray(indices, dtype=np.int32).reshape(tz, tx)

    records = d.wrp_get_object()
    objects = make_objects(len(records))
    models: list[str] = []
    seen: dict[int, None] = {}
    flat = objects["transform"].reshape(-1, 12)
    for n, o in enumerate(records):
        flat[n] = o.matrix
        objects["model"][n] = o.model_index
        objects["id"][n] = o.id
        if o.model_index not in seen:
            seen[o.model_index] = None
            while len(models) <= o.model_index:
                models.append("")
            models[o.model_index] = o.name
    return World(cell_size=cell, heights=heights, models=models, objects=objects,
                 materials=materials, material_index=material_index, source=str(Path(path)))
