<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/yuvalino/buldozer/main/rsc/logo.png" />
  <img alt="buldozer" src="https://raw.githubusercontent.com/yuvalino/buldozer/main/rsc/logo.png" width="96" height="96" />
</picture>

# buldozer

**Drive Bohemia's editor viewer from Python, or let an AI drive it.**

Load terrains, show models, aim the camera, open doors, change the weather and take pictures,
through the same links Terrain Builder and Object Builder use.

[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](https://github.com/yuvalino/buldozer/blob/main/LICENSE)
[![PyPI](https://img.shields.io/pypi/v/buldozer)](https://pypi.org/project/buldozer/)

[Documentation](https://github.com/yuvalino/buldozer/blob/main/docs/buldozer.md) ·
[bisbox](https://github.com/yuvalino/bisbox) ·
[vwin](https://github.com/yuvalino/vwin)

</div>

"Buldozer" is the game started in its editor-viewer mode: the window Terrain
Builder and Object Builder open to show your terrain or model in the real
engine. buldozer starts that viewer itself and talks to it the way those
editors do, so a script can put a terrain or a model in front of the engine and
get a picture back, without either editor running.

<p align="center">
  <img alt="a village of ChernarusPlus in the terrain viewer, camera set by buldozer" src="https://raw.githubusercontent.com/yuvalino/buldozer/main/rsc/hero.png" width="720" />
</p>

## Install

Windows, Python 3.11 or newer.

```
pip install buldozer
```

You also need:

* DayZ from Steam, which includes the diagnostic executable `DayZDiag_x64.exe`
  that runs as the viewer;
* a work drive (`P:\`) with the game data unpacked, as for any DayZ modding.

The viewer is found through Steam's library folders; set `BULDOZER_EXE` and
`BULDOZER_WORKDIR` to point elsewhere.

Terrains and models are read with [bisbox](https://pypi.org/project/bisbox/), and the viewer
runs inside [vwin](https://pypi.org/project/vwin/) so it never takes your focus or mouse
pointer (see below). Both are installed with buldozer.

## Load a terrain

```python
from buldozer import BuldozerConfig, TerrainLink, read_world

world = read_world(r"P:\DZ\worlds\chernarusplus\world\ChernarusPlus.wrp")
with TerrainLink(BuldozerConfig.detect()) as link:
    link.load_world(world, "ChernarusPlus", region=(5844, 7444, 6356, 7956))
    link.set_camera((6100, 7700))
    image = link.screenshot(stable=True)
```

`load_world` sends the whole heightfield and the objects inside `region`
(metres). After that you can create, move and destroy objects, edit heights,
and have the viewer save the edited terrain to a file. Edits the user makes in
the viewer come back as events (`poll()`, `on()`, `wait_event()`).

<p align="center">
  <img alt="a region of ChernarusPlus loaded over the terrain link" src="https://raw.githubusercontent.com/yuvalino/buldozer/main/rsc/terrain_region.png" width="720" />
</p>

Heights and objects can be changed while the viewer runs: here an 18 m mound is raised in a
field and a house is put on top.

<p align="center">
  <img alt="before and after set_heights and create_object" src="https://raw.githubusercontent.com/yuvalino/buldozer/main/rsc/terrain_edit.png" width="720" />
</p>

## Show a model

```python
from buldozer import BuldozerConfig, ObjectLink, capture

with ObjectLink(BuldozerConfig.detect()) as link:
    link.show(r"dz\structures\residential\houses\house_1w01.p3d")
    link.set_controller("doors1", 1.0)              # open the front door
    link.set_environment(overcast=0.3, time="15:00")
    capture.save_png(link.screenshot(stable=True), "house.png")
```

`buldozer.object.controllers_of(model)` lists the animation sources a model
has, read from the binarised model or from its `model.cfg`.

<p align="center">
  <img alt="a door controller swept from closed to open" src="https://raw.githubusercontent.com/yuvalino/buldozer/main/rsc/controller_sweep.png" width="720" />
</p>

## Aim the camera

Neither editor link can aim the viewer's camera, so buldozer loads a small script into the
viewer (a mod passed with `-mod=`, shipped inside the package) and talks to it through files
in the viewer's profile folder. It works in both kinds of viewer:

```python
link.set_view((6100, 40, 7700), look_at=(6200, 0, 7800), fov=0.9)    # eye, target, radians
link.set_view((6100, 40, 7700), yaw=135, pitch=-20)                   # or angles in degrees
print(link.view())                                                    # where it is now
image = link.shoot((6150, 20, 7650), yaw=300, pitch=-10)              # set the view, then capture
```

Yaw is clockwise from north, pitch negative looks down. Coordinates are metres,
`(x, height, z)`. The model viewer stands its model at about (512, 50, 512) and starts its
own camera 20 m south of it, so `link.view()` right after `show()` tells you where to aim from.
The view is put back after every `show()`.

In a terrain, `postype` says what heights count from, under the names Arma uses. It applies to
the eye and to the target, each at its own spot:

| `postype` | Height 0 is |
|---|---|
| `"agl"` (default) | the ground, or the water's surface at sea |
| `"agls"` | the highest surface to walk on there: roof, bridge, pier, else as `"agl"` |
| `"atl"` | the ground, or the sea floor at sea |
| `"asl"` | height 0 of the world: the viewer's own coordinates |
| `"aslw"` | the sea's surface, which rises and falls (0.5 to 1 m in the terrain viewer) |

```python
link.shoot((6100, 1.7, 7700), look_at=(6200, 5, 7800))                 # eye height on the ground
link.shoot((6100, 1.7, 7700), yaw=90, pitch=0, postype="agls")         # ... on the pier
before = link.view()                                                   # a view is in world heights ...
link.set_view(before)                                                  # ... and can be given back
link.ground_height(6100, 7700)                                         # or a list of (x, z)
```

Up to version 0.0.3 all heights were world heights: add `postype="asl"` to calls written for it.

<p align="center">
  <img alt="four views of one village, each set with shoot()" src="https://raw.githubusercontent.com/yuvalino/buldozer/main/rsc/camera_views.png" width="720" />
</p>

## Weather, light and time

In a terrain viewer:

```python
link.set_date(2026, 6, 21, 23, 30)                             # nights too
link.set_weather(overcast=0.3, fog=0.1, rain=0, wind=3)         # at once, and it stays
link.weather()                                                 # what it is now
link.set_lighting("darknight")                                 # or a game path
```

The brightness adapts for a few seconds after a big change, as the player's eye does. Model
viewers have `set_environment()` instead.

## Pictures and recordings

`screenshot()` returns the next frame the viewer presents. vwin copies it inside the
viewer before it reaches the screen, so pictures work while the window is covered or parked
off-screen, and while the display is off. With `stable=True` (always in `shoot()`) it first waits
until the picture has stopped changing: textures loaded and the brightness adapted (but for a last
slow creep of up to about 4 levels of 255), while moving
leaves, water and rain do not count. That takes 1.2 seconds when nothing changes and up to about 11
after a big change of light. If it is still changing after 15 seconds (moving clouds, waves close by)
you get the picture as it is: `link.settled` is then False, and there is a `capture.NotSettled` warning. `record()` and `recorder()` capture a series of
frames, saved
as MP4 when ffmpeg is installed and as a GIF otherwise. `capture.contact_sheet()`
lays frames out in a grid with labels.

<p align="center">
  <img alt="the camera circling a village, one shoot() per frame" src="https://raw.githubusercontent.com/yuvalino/buldozer/main/rsc/terrain_orbit.gif" width="560" />
</p>

## For AI: the MCP server

buldozer comes with an [MCP](https://modelcontextprotocol.io) server, so an AI client can start
viewers, show models, load terrains, aim the camera and look at the pictures itself:

```
buldozer-mcp [--workdir P:\] [--out DIR] [--max-buldozers N]
```

For Claude Code:

```
claude mcp add buldozer -- buldozer-mcp
```

Tools: `buldozer_start`, `buldozer_stop`, `buldozer_list`, `buldozer_show_model`,
`buldozer_set_controller`, `buldozer_set_rtm`, `buldozer_environment`, `buldozer_load_world`,
`buldozer_camera`, `buldozer_view`, `buldozer_attach`, `buldozer_edit_objects`,
`buldozer_screenshot`, `buldozer_record`, `buldozer_run`, `buldozer_controllers`,
`buldozer_check_animation`, `buldozer_check_rtm` and `buldozer_compare`. Every picture comes
back inline, and its full-size file is written to `--out`.

## Several viewers at once

Every link starts its own viewer process with its own profile folder, so a
terrain viewer and a model viewer, or several of either, run side by side.
Profiles live under `%LOCALAPPDATA%\python-buldozer` (`BULDOZER_PROFILES` moves them), never on the
work drive; `buldozer.cleanup()` prunes their logs, and `buldozer.running_viewers()` finds
viewers another process started.

<p align="center">
  <img alt="a terrain viewer and a model viewer running at the same time" src="https://raw.githubusercontent.com/yuvalino/buldozer/main/rsc/two_viewers.png" width="720" />
</p>

## Staying out of your way

By default the viewer runs in the background: its window is moved off-screen,
and when it takes the foreground the window you were using gets it back. An
active viewer also keeps moving the mouse pointer to the middle of its window,
so it is kept inactive. buldozer itself never moves the pointer or sends input.

An inactive viewer can show freshly loaded objects without textures, so the
viewer runs inside vwin: a virtual window environment where it believes it is
active and owns the pointer, while your real pointer and focus stay out of its
reach. Only `DayZDiag_x64.exe` is ever run that way, never the retail game.
vwin is also where every picture comes from, so it is always on.
`link.disturbance()` reports what the viewer was seen doing to the desktop.

## What the viewer does and does not do

[docs/buldozer.md](https://github.com/yuvalino/buldozer/blob/main/docs/buldozer.md)
records how the retail viewer was observed to behave, with the evidence: what
each message does, what it ignores, and what makes it crash. The main limits:

* the terrain link alone can only move the camera across the map, which is why the camera
  goes through the script;
* the ground is only drawn when the map's corner cells have ground materials,
  which `load_world` takes care of;

## Tests

```
pip install -e .[dev]
pytest
```

The tests that start a real viewer are opt-in: set `BULDOZER_LIVE=1`.

## License

MIT
