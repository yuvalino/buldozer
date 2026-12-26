# Buldozer links (`buldozer`)

How the engine's editor viewer ("Buldozer") is started and driven.  Everything on this page was
observed on 2026-12-19 by running the retail `DayZDiag_x64.exe` 1.30.164484 (64-bit) from Steam
on Windows 11 with the work drive `P:\` holding unpacked vanilla data, and watching what it
does; "spec" is the first-pass description the package was written from, which describes an
older 32-bit engine generation.  Nothing here comes from reading the executable.

There are two unrelated links: the **terrain link** (records over pipes, `terrain.py`) and the
**model link** (window messages + shared memory, `object.py`).  Integers are little-endian.
A third, the **script channel** (request and response files, `script.py`), comes with either
viewer kind; it is described at the end.

## Starting the viewer

| Rule | Evidence |
|---|---|
| `-buldozer -window -nopause -noAsserts -name=Buldozer -profiles=<dir> -x=<w> -y=<h>` gives a window with a client area of exactly w x h | with `-x=1280 -y=720` the client rectangle is 1280 x 720; without them the window is a borderless 1920 x 1080 (the screen) |
| the `winW`/`winH`/`winX`/`winY` values of a `-cfg=` file are ignored (spec said they set the window) | a copy of `P:\buldozer.cfg` with 1280 x 720 still gave 1920 x 1080 |
| a model path as a bare argument is not shown (spec said it would be) | started with `dz\structures\...\house_1w01.p3d`: no model, loading screen only |
| the game's pause menu ("CONTINUE / OPTIONS / EXIT", plus logo and tips) covers the picture whenever the viewer is not the focused window; `-nopause` does not prevent it; posted Escape / mouse / activation messages do not close it | screenshots of every run without the define below |
| `-scrDef=NO_GUI_INGAME` removes that menu | the shipped mission script (`P:\scripts\5_Mission\someMission.c`) creates a menu-less mission when that script define is set; pictures are clean with it |
| model link needs `-noLand`; without it the first "show model" ends the viewer with `No world with name 'Intro'` | exit code 1 and that line in the report file |
| terrain link must not use `-noLand`; it starts on an empty sea | default picture: sea, with the editor's status text top-left |
| every instance gets its own `-profiles=` folder; the viewer writes `*.RPT`, `script_*.log`, `error_*.log`, after a crash `crash_*.log` + `*.mdmp`, and `Users\Buldozer\*` there | folder contents after runs; buldozer uses `%LOCALAPPDATA%\python-buldozer\viewer_<n>` (see "Profiles" under Script channel), locks it and keeps the newest four files of each kind |
| the report file is buffered: after a kill it ends early; after a clean quit it is complete | compared both |
| start-up: window after 0.6 s, links answer after 2.2-3.0 s, first model on screen 2.9-5 s after that (scene load), later model swaps 0.05-0.4 s | timings in `examples/buldozer/manifest.json` |
| several viewers run at once | a terrain-link viewer and a model-link viewer ran together, each with its own profile (picture 12 of the showcase) |

## Capture

| Rule | Evidence |
|---|---|
| every picture is a frame the viewer presented, copied inside the viewer by vwin (`vwin.FRAMES`) at `IDXGISwapChain::Present`, before Windows decides whether it reaches the screen | `capture.grab(link.frames)`; the window is never read |
| the viewer (1.30) makes one D3D11 swap chain: 1280 x 720, `B8G8R8A8_UNORM_SRGB` (91), one sample, `DXGI_SWAP_EFFECT_DISCARD`, one buffer, windowed; it presents with sync interval 1 | the frame hook's own log of the swap chain description |
| while the display is off Windows drops the viewer's frames (blt-model `Present` blocks about 30 ms and the window shows nothing), but the viewer keeps rendering complete frames, and they follow the script camera | the full live suite (45 tests) and terrain pictures taken with the console display state off throughout |
| window capture (`PrintWindow`, a copy of the screen or the window's DC) returns a single colour while the display is off, for a viewer on another desktop, and for an off-screen window that is not layered and not active | earlier experiments; window capture was removed for that reason |
| a copy costs 1-4 ms at 1280 x 720 and happens only when a frame is asked for; the viewer keeps its frame rate | hook timings |
| replacing the DXGI factory's `CreateSwapChain` slots (even with a function that only calls the original) stops the model viewer from reporting swapped models after the first: `show()` times out on "showing the model" | same model sequence with and without that hook: 2 of 4 against 4 of 4; vwin hooks `Present` only |
| after "model on screen" the first frames show the model untextured and white-ish; textures arrive within about a second | contact sheets; use `screenshot(stable=True)` |
| after a world load the exposure is blown out for about 3 s | frame mean 243 falling to 175 |
| `screenshot(stable=True)` compares the two halves of the last 1.2 s in blocks of 32 pixels (`capture.Settling`) and wants the whole picture's brightness flat | 47 recorded changes (terrain viewer and real game; camera, light, weather, first views): the picture returned is within 1 of 255 levels of the final one in all, after 1.3 to 11 s. In 18 further live scenes it was within 1.5 levels in 15, and 2 to 3 off with moving clouds, waves and the slow creep below. The rule up to 0.0.3, two frames in a row with under 0.2 % of pixels changed, returned a nearly white picture after 0.3 s, and never settled with leaves in view (its `tolerance` argument is gone) |
| the eye adaptation ends in a slow creep and then stops at once: mostly within 10 s, but a roof seen after a town crept 0.2 levels a second for 17 s. `Settling` accepts a creep that slow, so such a picture can be about 4 levels (of 255) too bright or dark | the same recordings; 30 s recordings |
| the creep cannot be cut short: `World.SetEyeAccom` with a pulse up or down ends at the same time, and -1 leaves the picture black | the roof scene, five ways |
| the engine does not say when it is done: `World.GetEyeAccom()` stays at 1.0 throughout | read every 0.1 s during changes of light |
| Steam's overlay toast appears bottom-right for the first seconds of a run | visible in early screenshots |

## Background mode (focus and mouse pointer)

This matters more than anything else on the page for whoever sits at the machine.

| Rule | Evidence |
|---|---|
| the viewer makes its splash dialog (0.15 s) and its main window (0.6 s) the foreground window itself; `STARTUPINFO` show states (`SW_SHOWNOACTIVATE`, `SW_SHOWMINNOACTIVE`) are ignored | foreground window sampled every 2 ms; rectangle and iconic state unchanged by the show state |
| whether Windows grants that depends on the foreground lock (granted when the user has been idle) | some runs: never foreground; others: twice at start and again later |
| it takes the foreground again by itself now and then: about 2.2 s after start, after a world load, after a model swap | `focus_grabs` lists in the manifest |
| the viewer has an "active" state that follows the keyboard focus **of its own thread** (`GetGUIThreadInfo().hwndFocus`), which a thread can hold without being the foreground window | active / pointer behaviour toggled by giving and clearing that focus through an attached input queue, with the foreground window unchanged throughout |
| **while active and showing a scene, the viewer sets the mouse pointer to the middle of its window many times a second** (40-160 per second measured); for a window parked off-screen Windows clamps that to the top-left corner of the desktop | pointer position sampled every 1-3 ms: jumps to (0, 0) at that rate; the pointer stays there for as long as the viewer stays active.  This is what the user experienced as the pointer being yanked to the corner "until alt-tabbing in and out" (which makes the viewer inactive) |
| while it shows only the loading screen it does not move the pointer | no jumps before the first model / before a load finishes |
| it does not change the pointer's clip rectangle | `GetClipCursor` identical before, during and after every run |
| inactive, it never moves the pointer, keeps rendering and keeps answering both links | minutes of samples with zero jumps |
| inactive, it is unreliable at swapping the viewed model: the data hand-over reply (+20) arrives, the "on screen" reply (+22) sometimes never does | 60 s time-outs in some runs, 0.05-0.3 s in others; once focused it answers at once |
| a world loaded while inactive, or by a viewer that is kept active afterwards, shows its objects as untextured boxes; loaded while active and made inactive right after, it shows them fully textured, also after later camera moves and edits | three pairs of otherwise identical runs |
| posted (fake) `WM_ACTIVATE` / `WM_ACTIVATEAPP` / `WM_KILLFOCUS` messages are not a reliable way to switch the state | posted "inactive" left it active in some runs; posted "active" at start left it blank or stuck in others |
| giving/clearing focus through `AttachThreadInput` must not be done from a thread that can then block: with the viewer busy the call waits, and once the viewer stopped reading its pipe for good | one hang; since then the attach runs on a helper thread with a 1.5 s limit after which the queue is detached from outside |
| a viewer on its own desktop (`STARTUPINFO.lpDesktop`) cannot take focus or touch the pointer, and answers window messages from a window on that desktop, but cannot be captured (see Capture) | `CreateDesktop` experiment; unusable for a tool whose product is pictures |
| the window can be made invisible and inert without stopping rendering: extended styles layered + transparent + no-activate + tool-window, alpha 0, moved to (-32000, -32000) | all later runs |
| disabling the window (`EnableWindow(FALSE)`) from the start leaves the viewer on its loading screen for ever | model never shown, also after re-enabling |

What `buldozer` does with `background=True` (the default): hides the windows as above,
hands the foreground back to the window the user had in front whenever the viewer takes it
(measured 0-15 ms), and clears the viewer thread's focus whenever it has one, so the viewer
stays inactive and leaves the pointer alone.  It never sets the pointer position or clip
rectangle, never injects input and never makes the viewer the foreground window.
`allow_focus=True` additionally gives the viewer its thread focus while a world loads and while
a model is swapped; the viewer then moves the pointer during those moments and nothing undoes
it.

Verified live with the final code and the default settings (focus never given, pointer logged
with `GetCursorPos` / `GetClipCursor` before and after every step, three viewers in two runs):

| Rule | Evidence |
|---|---|
| the viewer never moved the pointer and never changed its clip rectangle | `pointer_jumps_seen` 0 and `pointer_clip_changes_seen` 0 on all three; logged positions only show the user's own movement |
| the viewer still takes the foreground when it starts, and without injected input Windows refuses to hand it back for a while: the viewer was the foreground window for roughly 0.4 to 2.5 s per launch, after which the previous window had it again | `restore_failures` 119, 325 and 418 guard ticks of about 3-6 ms; `GetForegroundWindow` equal to the pre-launch window at the end of each run |
| both links answer: world load (1873 objects: 2.8 s to send, 2.5 s in the viewer), camera, object edits, model swaps (first 3-5 s, then 0.03 s), controllers, environment | run logs |
| **pictures are degraded**: the terrain viewer shows the loaded objects as untextured boxes; the model viewer showed textured models in one run (it had been the real foreground window for a moment at start) and untextured ones in the other | `examples/buldozer/13_default_mode_two_viewers.png` |

So the retail viewer only produces good pictures when it has been active around a load, and an
active viewer moves the mouse pointer; with the pointer off limits there is no setting of this
package that gives both.  `allow_focus=True` was last exercised by development versions (the
showcase pictures 01-12); with the final code it was not run, because that run was stopped.
Not tried: running the viewer in another Windows session or a virtual machine, where it could be
active without owning the user's pointer.

## Terrain link

| Rule | Evidence |
|---|---|
| `-connect=pipe\<hwnd hex>,<msg hex>`: the viewer sends the message twice, 2.2 s after start: (0, 0) answered with the wanted buffer size (262144), then (read handle, write handle) valid in the editor's process, answered with 1 | `handshake` log: `(2.23 s, 0, 0)`, `(2.23 s, 760, 740)`; a message-only window is enough |
| the viewer then writes a version record (id 29, value 5) | first record on every run |
| it works without the editor sending a version record | never sent |
| record framing and structures T/S/C/R as in the spec | load, edits and export below all work with them |
| **one `WriteFile` per record**: the viewer reads a payload with a single read and closes its end of the pipe when that comes back short | a 1 MB heights record written as 64 KiB pieces: `ERROR_NO_DATA` on the next write, every time; written in one call: fine.  The reference editor's 256000-value records (1 MB) are bigger than the 256 KiB pipe buffer, so this is by design |
| set-up record (2): `textureRange, landRange, grid`: the height grid is `landRange` samples and its cell size is `grid * textureRange / landRange` (spec: "only gridX is used") | (256, 2048, 60.0) and (2048, 2048, 7.5) both gave 7.5 m: the status text shows `Tile=(826, 1040)` at x = 6200, z = 7800, and the cursor height there (302.8) is the world's (301.76) plus about a metre |
| set-up with texture range = land range = 256 and 60 m, followed by 2048 x 2048 heights, crashes the viewer | one run, access violation |
| the config class name (`ChernarusPlus`) is accepted; an empty name is too | both load |
| bulk heights (30) fill the grid x outer, z inner, in chunks of 256000 | `heights[z=1040, x=826]` = 301.76 is what the viewer has at that tile |
| a bulk load of the 2048 x 2048 heightfield + 3705 objects: 2.8 s to send, 2.3 s more until the loading screen is gone; about 1000 objects a second | manifest timings |
| the viewer sends nothing when a load is finished | pipe silent; `load_world(wait=True)` watches for the (nearly black) loading screen to come and go |
| objects (13) use the same transform as binarized WRP files (`World.objects` unchanged) | the village renders coherent; ids and matrices come back unchanged in the exported file |
| **the ground is drawn only when the map corner has ground materials**: land cells (x = 0, z = 0 upward), about two satellite tiles' worth, must carry real material ids. With those cells at id 0 the whole ground is invisible, silently (nothing in the report file) | inland Chernarus, same load three ways: materials only near the loaded area: no ground anywhere; all 7,192 materials: ground drawn (97 s); nearby materials plus the 48 corner cells: ground drawn (4.9 s, 87 materials) |
| cells left at id 0 elsewhere are drawn as untextured white ground | hills beyond the 500 m margin in the Chernogorsk capture |
| not the cause of an invisible ground (each tried alone and together, no change): relative vs absolute (`P:\...`) material paths, a leading backslash, registering a sea material as id 0, an empty world config name, a cursor record after the load, the viewer being the real foreground window | `gexp_*` runs |
| each registered material costs about 8 ms | 7192 registrations: 62 s to send |
| a bulk water record (32) makes the viewer close the pipe | `ERROR_NO_DATA` right after; `load_world(water=True)` raises `Unsupported` |
| cursor record (6): x and z are used, the cursor sits on the ground, the view keeps its orientation | camera sheets; after lowering the ground under the cursor to -30 m and re-sending the cursor the view is under water |
| the viewer does not echo a cursor record | no record 6 back in 30 s of sending them |
| create (13) and move (15): the cursor jumps to the object and takes its orientation (the viewer was never the foreground window in these runs) | view changes with each edit; a yawed matrix tilts the view |
| destroy (14), set heights (28 / 11), save landscape (3) work | the viewer wrote a 25.5 MB WRP which `buldozer.world.read_world` reads: 2048 x 2048, edited samples at -30.0, an untouched sample equal to the source, 3705 objects; in the live test a 64 x 64 world came back with the created, moved and destroyed objects exactly as edited |
| object selection (7 / 26) and land selection (23 / 27) are accepted; no highlight is visible | before/after frames identical |
| records received from the viewer: 29 (version) always; 6 (cursor) when the user's mouse moved the viewer's cursor while it was active | `raw_log`; no other record was seen, because nothing was ever clicked or typed in the viewer - selection, move, delete, duplicate and height events from the user are implemented from the spec and untested |
| the viewer's own cursor follows the real mouse while the viewer is active | cursor records drifting from (0, -50.6, 0) with nobody touching the viewer |

## Model link

All shared blocks use **32-bit fields** where the spec guessed 64-bit ones: the retail editors
are 32-bit programs (PE machine type 0x14c for `ObjectBuilder.exe` and `terrainBuilder.exe`)
and share these blocks with the 64-bit viewer.  Handle values fit: the kernel only uses the
low 32 bits.

| Rule | Evidence |
|---|---|
| messages are `WM_APP` (0x8000) + offset, posted to the viewer's main window; replies are posted to the notify window, which may be message-only | every row below |
| +17 (seconds to advance, notify window) is answered at once, also during loading, with lParam = seconds since midnight | `(0, 28803)` 2.9 s after start; used as the "link is up" probe |
| +20 show model: block = `uint32 notify window, float lodBias, float phase, uint32 size, bytes, zero-terminated path`; replies +20 (data copied) and +22 (on screen) | works for binarized vanilla models |
| the spec's 64-bit header (8-byte window, 8-byte size at offset 16) crashes the viewer: the phase bits (-1.0 = 0xBF800000) are read as the size | reply +20, then an access violation in a block copy, identically for real and junk data |
| the mutex and the mapping are closed by the viewer; a fresh pair per call works | hundreds of calls |
| +25 controller: block = `uint32 event, int version, float value, float min, float max, name`; the value is applied (doors open), the event is signalled, **min and max are not written back** | dump of the block after the event: the 7.0 / 7.0 put there are still there; door visibly open at 1.0, half open at 0.5 |
| controller names are the animation *source* names in the binarized model's animation table, case-insensitive; an unknown name is accepted and moves nothing | `doors1`, `Doors2`, `nosuch`; bisbox's model reader reads the table, `controllers_of()` returns it |
| version 0 and 1 in the controller block behave the same | both tried |
| +5 phase: accepted, no visible effect on the buildings tried | frames identical |
| +24 with 2 / 3 / 4 and float bits: overcast, fog, eye accommodation apply | sky and exposure change (showcase picture 5) |
| +24 with 5 and signed seconds advances the time of day | +17 afterwards: 28803 then 50407 after +21600 |
| +24 with 1 (write all): block = `uint32 event, int version, float overcast, fog, wind, eye, uint32 seconds, 6 floats`; applied, event signalled; the layout **with** `wind` is the right one | time 43200 at offset 24 read back 43201 through +17; with the wind-less layout the time landed on 0 |
| +24 with 0 (read all): the event is signalled and 52 bytes are written, but they are never filled in | three reads: zeros and pointer-like left-over values, different each time; `environment()` therefore reports the time from +17 and the weather last set through the link |
| +18 light colours: always answers ambient (12, 18, 193) and sun (62, 251, 143) | same at 08:00, 14:00 and overcast |
| without a landscape the viewer crashes when the sun is down: safe from 05:30 to 18:15 | stepping 15 minutes at a time: dead after 05:30 to 05:15 and after 18:15 to 18:30 (read at address 0x80); the API refuses times outside that range |
| +23 skeletal animation and +21 material reload: sent as the spec describes, **not tested** | no `.rtm` among the vanilla files on the work drive; material reload simply not reached |
| +6 script, +16 and +19 were not sent | spec advises against them |
| the viewer frames a newly shown model by itself; the link has no camera control (the script channel has) | gallery |

## Script channel

A third link, added 2026-12-21 (`script.py`, `profiles.py`, the mod in `channel_mod/`): the
viewer is started with a small mod written in the game's script language; a script in it
checks the viewer's profile folder once per frame for request files from Python and answers
them in response files.  It exists because neither built-in link can aim the camera (the
terrain link's cursor record moves only x and z; the model link has no camera at all).

### Push channels that do not work

| Tried | Result |
|---|---|
| model link message +6 with a global atom holding a script path (absolute, forward slashes, relative to the work drive) | the viewer deletes the atom and runs nothing; a script that sets the time of day to 15:00 has no effect.  Both viewer kinds |
| objects created over the terrain link, with a script hooked into the building class's initialisation | the hook (compiled in: one more file, two more classes in the world module) saw none of 1,524 loaded world objects nor the created ones |
| a script screenshot call writing to `$profile:` | no file appears |
| the TCP connection the viewer opens to `127.0.0.1:2009` about 4.3 s after start (script debugger port) | it sends nothing first; protocol unknown, not used |

### Loading a script

| Rule | Evidence |
|---|---|
| `-mod=<folder>` loads a mod from an **unpacked folder** whose root holds `config.cpp` and `$PBOPREFIX$.txt` (one line: the prefix) | the channel answers; the script log lists the mod's define and one more file in the mission module |
| the same folder with the mod one level down in `addons\<name>\` does not load; a folder holding `addons\<name>.pbo` (packed) does | no define / no extra file; packed: same as unpacked |
| `config.cpp` needs `CfgPatches` (`requiredAddons[] = {"DZ_Data","DZ_Scripts"}`) and `CfgMods` with `type = "mod"`, `dependencies[] = {"Mission"}`, `class defs { class missionScriptModule { value = ""; files[] = {"<prefix>/scripts/5_Mission"}; }; }` | `channel_mod/config.cpp` |
| a script that fails to compile **freezes the viewer silently**: it stops reading the terrain pipe and writes nothing more; the script log (`script_*.log`) names file, line and error | `Unknown type 'House'` from a mission-module file that modded a world-module class |
| a `modded class` of a class from another script module must live in that module (`worldScriptModule` for world classes) | same |
| the defines include `BULDOZER`, `DIAG`, `NO_GUI_INGAME` (from `-scrDef`) and the mod's name | script log header |
| the vanilla scripts log `(E)` lines of their own on every start (a plugin's stack trace from `PluginItemDiagnostic.c`); they are harmless | every run, with and without the mod; `link.script_errors()` therefore only returns lines naming the channel |
| the viewer writes a crash dump (`*.mdmp`, plus `CrashReporter.log`) at **every** close, after "Termination successfully completed" in its report file | every close on 2026-12-21, both kinds, including a model viewer started without the mod; this is why dumps are pruned |

### Every frame, files

| Rule | Evidence |
|---|---|
| `modded class MissionBase { override void OnUpdate(float timeslice) { super.OnUpdate(timeslice); ... } }` runs every frame in **both** viewer kinds from start-up on, also while the terrain viewer shows only sea | a frame counter written to a file rose by about 25 per second with the display off |
| a request is applied within one frame; a `ping` round trip takes 30-40 ms (ten in a row: 30-40 ms each, both kinds; the first one in the model viewer 1.5 s, during its start-up) | sequence numbers echoed back; timings 2026-12-21 |
| `$profile:<name>` is a file in the `-profiles=` folder; `OpenFile` (read / write / append), `FGets` (one line), `FPrintln`, `CloseFile`, `FileExist`, `DeleteFile`, `CopyFile` exist; there is **no rename** | files appeared; the game's own script declarations |
| the `-profiles=` folder may be anywhere: a folder under the user's temp folder worked exactly like one on the work drive | all channel runs |
| a **relative** `-profiles=` path is taken relative to the current folder of that drive (`C:foo` became `C:\foo`) | stray folders after a path lost its backslashes; buldozer insists on absolute paths |
| a fresh profile is about 0.7 MB; a profile after a day of runs was 28 MB (dumps and logs) | folder sizes |

### The camera

| Rule | Evidence |
|---|---|
| `Camera.Cast(GetGame().CreateObject("staticcamera", pos, true))` makes a camera, `SetActive(true)` makes it the view | `GetType()` of the current camera then reports `StaticCamera` |
| `SetPosition(vector)` takes world metres with absolute height in the terrain viewer; in the model viewer the values read back are exactly those set (world metres: pictures show the model at about (512, 50, 512), the editor camera starting at (512, 50, 492) facing north, and shots aimed at (512, 48, 512) from south, east, west, above and south-east all centre the house) | `view.set` then `view.get`: (1234.5, 87.25, 2345.75) and (-3, 2, -8) read back exactly in both kinds |
| `SetOrientation(Vector(yaw, pitch, roll))` in degrees; yaw clockwise from north (+z), pitch negative looks down; a yaw over 180 reads back as yaw - 360 | yaw 135, pitch -20 gave direction (0.66446, -0.34202, -0.66446); yaw 300, pitch -89 read back as -59.99997, -89.00005 with direction (-0.01511, -0.99985, 0.00873) |
| `SetFOV(radians)`; `Camera.GetCurrentFOV()` reads it back while the script's camera is active | 0.6, 0.8 and 0.9 read back exactly; vertical or horizontal not known (needs a picture) |
| `GetGame().GetCurrentCameraPosition()` / `GetCurrentCameraDirection()` report the view in use, the editor's own included | terrain viewer at start: (0, 24.97, -43.88) looking (0, -0.479, 0.878), 28.6 degrees down; model viewer before any model: (0, 0, 0) looking (1, 0, 0); after a model is shown: (512, 50, 492) looking north |
| **never call `Camera.GetCurrentCamera()` or `Camera.GetCurrentFOV()`** unless the script's own camera is active: the model viewer crashed on the first call at start-up, the terrain viewer after the script camera had been switched off (access violation; the crash log names the script function) | two crashes |
| `SetActive(false)` does **not** give the view back to the editor camera: the view stays where the script camera was, and later cursor records do not move it | after `view.release` the current-camera position is still the script camera's (6, 3, -12) |
| in the model viewer, showing another model removes the script camera (its reference turns null); it must be created again | `event.camera_lost` after each model swap; `view.get` reports `owner editor` at (512, 50, 492) until the view is set again |
| terrain-link create / move records did not move the view in these runs (the earlier note "the cursor jumps to the object" was made without the vwin shim) | reported camera unchanged across create, move and destroy |
| `GetGame().GetWorldName()` is empty in both viewer kinds, so the script cannot tell which kind it runs in | `ping`: `world` empty; buldozer adds `kind` from `viewer.json` |
| `GetGame().GetWorld().SetDate(y, m, d, h, min)` sets the time (`env.date`), nights included, once a lighting file is loaded (see Weather and light) | terrain viewer, 23:00: mean sky colour (9, 21, 49) against (135, 186, 241) at 11:00. The model viewer crashes at night through the model link (see Model link), so `link.set_date` refuses there; the raw channel does not guard against it |

### Weather and light

Terrain viewer, Chernarus, 2026-12-26 (`link.set_weather`, `set_lighting`, `set_date`).

| Rule | Evidence |
|---|---|
| until a lighting file is loaded the viewer draws a fallback daylight: clouds do nothing and 23:00 is a bright dusk.  After `GetWorld().LoadNewLightingCfg("dz\data\lighting\lighting_default.txt")` both work | sky at 23:00 (139, 185, 241) before, (9, 21, 49) after; overcast 1 changes the sky by a few levels before, to (79, 107, 164) after |
| so the first `set_weather` or `set_date` of a terrain viewer loads that file, unless `set_lighting` loaded one before | `light` argument, `m_Lit` in the script |
| `WeatherPhenomenon.SetLimits` + `Set(value, 0, long)` takes effect at once and holds; `MissionWeather(true)` stops the vanilla scripts from choosing the weather; what a request does not name is pinned at its present value | `GetActual()` equal to the value in the same answer and 3 s later, for overcast, fog, rain, snow and wind |
| loading a world again drops the lighting (night turns into the fallback daylight), so `load_world` sends `env.fresh` and the next change loads the file again | mean picture value 15 at night, 191 after a second load |
| fog, rain and snow show; rain and snow need no heavy clouds once `SetRainThresholds` / `SetSnowfallThresholds` are (0, 1, 0) | pictures |
| wind 0 becomes 0.1 | `GetActual()` |
| the volumetric fog values are stored but not drawn when the world does not enable it: `IsDynVolFogEnabled()` is false in the terrain viewer with `ChernarusPlus` | pictures with and without identical |
| the brightness adapts for 1 to 10 s after a change of light, longest from dark to bright and in the real game | frames after each change |
| the viewer finds only what is on the work drive: a lighting file that is not there answers `no file` | Nasdara's, not unpacked |

### The ground

| Rule | Evidence |
|---|---|
| `SurfaceY(x, z)` is the height of the loaded terrain, height edits included; below 0 it is the sea floor; 0 everywhere in the model viewer | six points of Chernarus equal to `World.height_at` within 0.01 m, two of them outside the map |
| the sea's surface is not at 0: `SurfaceGetSeaLevel()` rises and falls between 0.5 and 1.0 m, everywhere alike; `GetWaterSurfaceHeightNoFakeWave` gives the same value; wind makes no difference | read repeatedly in the terrain viewer, calm and with 15 m/s of wind |
| `SurfaceRoadY3D(x, 9000, z, UNDER)` is the topmost surface to walk on, also with the camera 2 km away; without an object there it is the terrain, at sea its floor | a pier, a bridge and a house on a made-up map |
| the first `ground` answer after a height edit still has the old height, the next one the new; so buldozer sends a `ping` between them | 150 of 150 edits without the ping, 0 of 120 with it |
| `agl` is the higher of terrain and sea, `agls` the higher of topmost surface and sea, `atl` the terrain, `aslw` the sea; ponds count as land | what `set_view` does |

### Pictures

| Rule | Evidence |
|---|---|
| while the console display is off (monitor asleep) the viewer still renders; its frames are read through vwin (see Capture) | display state off during all channel runs |
| the picture follows the script camera in both viewers, and the terrain viewer draws ground and objects around a camera far from the cursor | `test_live_picture_follows_the_view`; terrain pictures from five set views, display off |

### Protocol (version 1)

All files flat in the profile folder, ASCII, `\n` line ends, one `key value` item per line:

| File | Written by | Meaning |
|---|---|---|
| `buldozer_ready.txt` | script, at start and after every request | the channel is up: `buldozer 1`, `id 0`, `next <n>` (the request number it expects), `frame`, `handled`, `end` |
| `buldozer_req_<n>.txt` | Python (as `buldozer_tmp_<n>.txt`, then renamed) | request `n` (8 digits, from 1): `buldozer 1`, `id n`, `verb <verb>`, arguments, `end` |
| `buldozer_res_<n>.txt` | script, in place | `buldozer 1`, `id n`, `verb`, `status ok|error`, `error <text>`, results, `end`.  Without `end` it is still being written |
| `buldozer_evt_<m>.txt` | script | unasked reports, laid out like a response with `verb event.<name>`; `event.camera_lost` when its camera reference turns null |

The script checks only for the one request it expects next (one `FileExist` per idle frame),
handles at most 8 per frame, answers `error malformed` to a file without `buldozer 1` first and
`end` last and `error unknown verb <name>` to an unknown verb, deletes the request after
writing the response and never stops on an error.  Python deletes responses and events after
reading them, waits on a folder-change notification (`FindFirstChangeNotification`) with a 1 s
fallback re-check, raises `Timeout` / `Lost`, and takes back an unanswered request on a
time-out so the numbers stay in step.  Numbers are written by the script as fixed-point text
with five decimals (its own float formatting drops digits on large coordinates).

| Verb | Arguments | Result |
|---|---|---|
| `ping` | | `frame`, `time` (seconds since start), `world` |
| `view.set` | `pos x y z`, `ori yaw pitch roll`, optional `fov <radians>` | `pos`, `dir`, `ori`, `fov`, `owner script`; creates the camera on first use and whenever its reference is null |
| `view.get` | | as above; when the script's camera is not active: `pos` / `dir` from the current-camera calls, `ori` worked out from `dir`, no `fov`, `owner editor` |
| `view.release` | | switches the script camera off; `note` that the view does not return to the editor camera, then the view as `view.get` |
| `env.date` | `date y m d h min`, optional `light <file>` | sets the world date and time; `light` is loaded first unless a lighting file was loaded before |
| `env.weather` | any of `overcast`, `fog`, `rain`, `snow` (0..1), `wind` (m/s), `fog_distance`, `fog_height` (0..1), `fog_bias` (m); `hold` to stop the game's own weather; `light` as above | the values in force, and `fog_volumetric` |
| `env.lighting` | `path <file>` | loads a lighting file; `error no file ...` when the viewer cannot find it |
| `env.fresh` | | forget that a lighting file was loaded; sent before a world load |
| `ground` | `type atl`, `agl`, `agls` or `aslw` (default `atl`), `at0 x z`, `at1 x z`, ... (at most 100) | `y0`, `y1`, ...: what that position type counts from |

### Profiles

| Rule | Why |
|---|---|
| profiles live under `%LOCALAPPDATA%\python-buldozer\viewer_<n>` (`BuldozerConfig.profile_root`, `BULDOZER_PROFILES`), never on the work drive by default; an explicit `profile` must be absolute | the work drive is the user's project folder |
| the mod is copied to `<root>\mod` (only missing or different files) and passed as `-mod=`, merged into a caller's `-mod=` | a path free of spaces, whatever the package's install folder |
| a profile is taken while its `buldozer.lock` is locked by a live link, or while its `viewer.json` (pid, creation time, exe, kind) names a running process with that creation time | a link whose Python process died leaves its viewer running; a new link must not share the folder |
| at launch the channel files are deleted; at close also `viewer.json`, and logs are pruned (newest four of each kind, dumps newest two) | dumps accumulate at every close |
| `buldozer.cleanup(root=None, remove=False)` prunes (or removes) every profile that is not taken | |

## What made the viewer crash (the dump files in the profile folder)

All from deliberate probes: the 64-bit "show model" header (four times); a "write all"
environment block built from the garbage of a "read all" (time 00:10, i.e. night); time advanced
into the night (three times, while finding the limits); "show model" without `-noLand` (clean
exit, error dialog dump); and the 256-cell grid set-up followed by 2048 x 2048 heights.
