"""Weather, lighting, date and position types through the script channel (viewers with a landscape)."""
from __future__ import annotations

import math

from . import Unsupported

__all__ = ["SceneControls", "DEFAULT_LIGHTING", "POSTYPES", "WEATHER_RANGES", "lighting_path"]

#: the game's own lighting file
DEFAULT_LIGHTING = r"dz\data\lighting\lighting_default.txt"

#: what ``set_weather`` takes: name -> (lowest, highest)
WEATHER_RANGES = {
    "overcast": (0.0, 1.0), "fog": (0.0, 1.0), "rain": (0.0, 1.0), "snow": (0.0, 1.0),
    "wind": (0.0, 20.0),                                              # metres per second
    "fog_distance": (0.0, 1.0), "fog_height": (0.0, 1.0),            # volumetric fog densities
    "fog_bias": (-math.inf, math.inf),                                # and its height, metres
}

#: what the height of a position counts from, by its Arma name
POSTYPES = {
    "agl": "the terrain, or the water's surface where the sea covers it",
    "agls": "the highest surface to walk on (roof, bridge, pier, terrain), or the water's surface",
    "atl": "the terrain, at sea its floor",
    "asl": "height 0 of the world, the viewer's own coordinates",
    "aslw": "the sea's surface now, which rises and falls",
}

POINTS_PER_REQUEST = 100       # the script reads at most 128 lines of a request


def check_postype(postype: str) -> str:
    """``postype`` in lower case; ``ValueError`` for one that does not exist."""
    name = str(postype).strip().lower()
    if name not in POSTYPES:
        raise ValueError(f"postype must be one of {', '.join(POSTYPES)}, not {postype!r}")
    return name


def lighting_path(name: str) -> str:
    """``"darknight"`` -> the game's ``lighting_darknight.txt``; anything with a folder or an
    extension is taken as a game path."""
    name = str(name).strip()
    if not name:
        raise ValueError("a lighting name or path is needed")
    if any(c in name for c in "\\/."):
        return name
    return rf"dz\data\lighting\lighting_{name}.txt"


def weather_values(given: dict) -> dict:
    """The entries that are not None as floats; ``ValueError`` for one out of range."""
    values = {k: float(v) for k, v in given.items() if v is not None}
    for k, v in values.items():
        lo, hi = WEATHER_RANGES[k]
        if not math.isfinite(v) or not lo <= v <= hi:
            raise ValueError(f"{k} must be a number" + (f" from {lo:g} to {hi:g}" if math.isfinite(hi) else ""))
    return values


class SceneControls:
    """Mixed into everything that has a ``script`` channel and a ``KIND``."""

    KIND = "viewer"
    _ground_edited = False                          # something was sent that may move the ground

    def _need_landscape(self, what: str) -> None:
        if self.KIND == "model":
            raise Unsupported(f"{what} needs a viewer with a landscape (the model viewer has set_environment)")

    def _first_light(self) -> dict:
        # Observed: until a lighting file is loaded the terrain viewer draws a fallback daylight
        # in which clouds do nothing and 23:00 is a bright dusk.  The script loads this file once,
        # unless one was loaded before.  A game with its own world has its own lighting.
        return {"light": DEFAULT_LIGHTING} if self.KIND == "terrain" else {}

    def set_weather(self, *, overcast=None, fog=None, rain=None, snow=None, wind=None, fog_distance=None,
                    fog_height=None, fog_bias=None) -> dict:
        """Change the weather at once and keep it: the game no longer changes it by itself.

        ``overcast``, ``fog``, ``rain`` and ``snow`` go from 0 to 1, ``wind`` is in metres per
        second (0 to 20; the engine never goes below 0.1).  ``fog_distance``, ``fog_height``
        (0 to 1) and ``fog_bias`` (metres) are the volumetric fog, drawn only in worlds whose
        config enables it (``weather()["fog_volumetric"]``).  What is not given stays as it is.
        The picture's brightness takes a few seconds to adapt.  Returns :meth:`weather`.
        """
        self._need_landscape("set_weather")
        given = dict(overcast=overcast, fog=fog, rain=rain, snow=snow, wind=wind, fog_distance=fog_distance,
                     fog_height=fog_height, fog_bias=fog_bias)
        values = weather_values(given)
        if not values:
            raise ValueError(f"nothing to set ({', '.join(WEATHER_RANGES)})")
        return self._weather(self.script.request("env.weather", hold=1, **self._first_light(), **values))

    def weather(self) -> dict:
        """The weather now, under the names :meth:`set_weather` takes, and ``fog_volumetric``."""
        self._need_landscape("weather")
        return self._weather(self.script.request("env.weather"))

    @staticmethod
    def _weather(r: dict) -> dict:
        out = {k: float(r[k]) for k in WEATHER_RANGES if k in r}
        out["fog_volumetric"] = r.get("fog_volumetric") in ("true", "1")
        return out

    def set_lighting(self, name: str = "default") -> str:
        """Load a lighting file: ``"default"``, ``"darknight"``, ``"underground"`` or the game path
        of another one.  Returns the path; a file the viewer cannot find raises :class:`ScriptError`."""
        self._need_landscape("set_lighting")
        return self.script.request("env.lighting", path=lighting_path(name))["path"]

    def set_date(self, year: int, month: int, day: int, hour: int, minute: int = 0) -> None:
        """Set the world's date and time (nights included)."""
        self._need_landscape("set_date")
        import datetime
        datetime.datetime(int(year), int(month), int(day), int(hour), int(minute))      # ValueError if impossible
        self.script.set_date(year, month, day, hour, minute, **self._first_light())

    def ground_height(self, x, z=None, postype: str = "atl"):
        """Height in metres of what ``postype`` counts from at ``x, z`` (see :data:`POSTYPES`), as
        the viewer has it now, edits included.  By default that is the terrain, below 0 the sea
        floor.  Given a list of ``(x, z)`` instead, returns a list."""
        self._need_landscape("ground_height")
        from .script import ScriptError
        postype = check_postype(postype)
        single = z is not None
        points = [(float(x), float(z))] if single else [(float(p[0]), float(p[1])) for p in x]
        if postype == "asl":
            out = [0.0] * len(points)
        else:
            out = []
            for i in range(0, len(points), POINTS_PER_REQUEST):
                part = points[i:i + POINTS_PER_REQUEST]
                if self._ground_edited:             # observed: the first answer after an edit is the old height
                    self._ground_edited = False
                    self.script.ping()
                try:
                    r = self.script.request("ground", type=postype, **{f"at{n}": p for n, p in enumerate(part)})
                except ScriptError as e:
                    if "unknown verb" not in str(e):
                        raise
                    raise Unsupported("this viewer was started by an older buldozer, whose script cannot tell "
                                      "ground heights; give positions with postype=\"asl\"") from None
                out += [float(r[f"y{n}"]) for n in range(len(part))]
        return out[0] if single else out

    def _world_heights(self, position, look_at, postype: str):
        """``position`` and ``look_at``, given as ``postype``, in world heights.  A camera object
        or a :class:`View` holds world heights already and is passed on as it is."""
        postype = check_postype(postype)
        if hasattr(position, "position"):
            return position, look_at
        given = [position] if look_at is None else [position, look_at]
        points = [() if p is None else tuple(float(v) for v in p) for p in given]
        if any(len(p) != 3 for p in points):
            raise ValueError("position and look_at must be (x, y, z)")
        if self.KIND == "model":                    # no terrain and no sea there: they all count from 0
            if postype == "agls":
                raise Unsupported("postype \"agls\" needs a viewer with a landscape")
        elif postype != "asl":
            base = self.ground_height([(p[0], p[2]) for p in points], postype=postype)
            points = [(p[0], p[1] + y, p[2]) for p, y in zip(points, base)]
        return points[0], (points[1] if look_at is not None else None)
