# AgentCreationKit — Skyrim Special Edition

Drive the Skyrim Special Edition Creation Kit from an AI coding agent: load plugins, open cells, place and edit
references, read the camera, save checked plugins — and let the agent read the CK's real state (windows, dialogs,
cell, selection, camera, plugin on disk) instead of guessing from screenshots and timers.

This is a fork of [IronAdamant/AgentCreationKit](https://github.com/IronAdamant/AgentCreationKit) (MIT), reworked
and verified against TES5: Skyrim SE 1.7.104 and Creation Kit 1.7.99. Fallout 4 support and the upstream FO4-only
tools (BA2/Archive2, Xbox, release checks, NIF models) have been removed: `sse` is the only game profile.

## Comparing models

With the daemon running and CK closed, use `python -m ack asset search tower`, then
`python -m ack preview lineup NorTowerRuins01 ImpExtTower02 --yaw 180 --out runs/towers`.
This builds `ACKPreview.esp` in Data, opens QASmoke and saves individual PNGs and a manifest.
Use `--replace` only for a disposable preview. Check the pictures: bounds and image checks
cannot establish whether a shell has walkable collision or an interior.

## What is verified

| Area | State |
|---|---|
| Creation Kit automation | launch, File > Data with exact ticks, interior cell open (including an xEdit-created one), Cell View references, selection, Reference dialog read/edit, place from the Object Window, navmesh Recast (fills the empty SSE dialog with Default Settings) + Finalize, checked save, screenshots, camera readout, warning auto-answer, context menus read by name |
| Plugins | `new` (empty ESP/ESL with real master sizes), read, `info`, `dump`, `check` (masters, navmesh index, ESL light IDs, overrides); CK- and xEdit-written plugins parse back with exact reference transforms |
| Papyrus | compile with the CK compiler (SSE names, flat Scripts output), attach a script to a REFR (VMAD), runtime proof in game (`Debug.Trace` in `Papyrus.0.log`, global function call) |
| In-game loop | SkyLink AI MCP over its SKSE plugin: start a new game straight into a cell, read cell/player/menu state, teleport/setpos, screenshots, quit without saving; windowed + `bAlwaysActive` |
| Scenario runner | `ack test` runs JSON/TOML steps: `xedit.build`, `plugin.check`, `ck.open/exterior/navmesh/navmesh-check/compact/save/close`, `game.launch/start/console/screenshot/quit`, and SkyLink assertions (`equals`, `approx`, `exists`) |
| Quests and dialogue | `new` creates QUST/DIAL/INFO (INFO in the DIAL's child group); `qstage` adds a stage and its log entry, `qobj` an objective with text; `fragment` / `ifragment` write the VMAD Script Fragments section (FileName, script entry, stage/entry, function) for QUST and INFO. After the save the runner sets the bound-fragment flag and inserts the stage log entry. Verified end to end: compiled `QF_` fragment, `startquest` + `setstage` in game, `Debug.Trace` in Papyrus.0.log; INFO fragments verified structurally and by CK load |
| Warnings | the CK's Warnings window is read as events: new lines go to stderr and the scenario JSON (`warnings`); modal warnings are answered and logged; the daemon emits them too |
| Exterior cells | `ack ck worldspaces` and `ack ck exterior <worldspace> --x --y` load a worldspace cell through the Cell View X/Y + Go; verified on Tamriel 0,0 (BleakwindBasinExterior01). NavMesh menu operations are exposed (`navmesh-check`, `navmesh-remove`, `navmesh-draw`) |
| Packaging and assets | `ack package` zips a checked plugin + scripts/assets and packs assets into a BSA (BSArch64, `-sse`, optional `-z`); `ack bsa list/extract` reads any BSA (vanilla 5891-file archive verified); `ack asset info/textures` reads DDS headers and NIF texture paths; `nif-retarget` rewrites NIF texture slots (verified: an edited axe NIF rendered in the CK), `dds-mips` writes a DDS with fewer mip levels, `dds` encodes PNG/TGA/DDS through Texconv (BC7 verified in the CK) |
| xEdit on SSE | read-only and `build --save` runs (10 s per run on a warm cache), SSE `Module Selection` answered, generated plugin loads in the CK |
| Live daemon | window events, `ck_state.json`, `ck_events.jsonl`, `ATTENTION` for unknown dialogs, blocking commands, launch/close lifecycle |

Known limits: vertex-level navmesh editing stays in the CK UI; MO2 is untested; quest stage/objective arrays and
Papyrus fragments (VMAD on QUST/INFO) have no high-level spec op yet - build them in the CK or with a dedicated xEdit
script. `new | SIG | EDID | PARENT` creates nested records (e.g. INFO under DIAL); INFO records have no editor ID, so
address them by form ID.
Vertex-level manual navmesh editing stays in the CK UI (menu operations are exposed); MO2 is untested.

## In-game testing (SkyLink AI)
Install https://www.nexusmods.com/skyrimspecialedition/mods/175682 with Vortex (it ships the SKSE plugin and MCP server), on a separate testing profile. Mount the server once per session:
```
o2ctl mcp mount skylink -- dotnet "<game_dir>\Data\SKSE\Plugins\SkyLinkAI_Launcher\SkyLinkLauncher.dll"
```
Launch via Vortex (`mcp__vortex_launch_game`) or `skse64_loader.exe`, then call WaitForSkyrim. For calls to run while the client has focus: `bAlwaysActive=1` in `Skyrim.ini`, windowed display (`bFull Screen=0`, `bBorderless=0`, 1600x900) in `SkyrimPrefs.ini`, and `[Papyrus] bEnableLogging=1` + `bEnableTrace=1` for `Debug.Trace` proof. `start_new_game --cell X` can return a "Skyrim isn't responding" timeout while it has actually succeeded: confirm with GetCellInfo instead of retrying. `ack game` stays the fallback when SkyLink is not installed.

## Dev INIs
The game reads its INIs from `Documents/My Games/<game>`. Keep the player's files as they are and put a
`Skyrim.moddev.ini` / `SkyrimPrefs.moddev.ini` set next to them:
```
python -m ack ini on       # keep the player's files as *.user-backup, switch to the dev set
python -m ack ini status   # dev or user, and whether a backup exists
python -m ack ini off      # put the player's files back
```
The game must be closed. A whole-environment bundle (Vortex profile, SkyLink, dev INIs, project and test
scaffolding) is proposed in `SDK.md`.

## Requirements


- Windows, 64-bit Python 3.10+ (3.12 verified). 64-bit matters: the bridge writes structures into the 64-bit CK
  process.
- Skyrim Special Edition and its Creation Kit, in the same game folder.
- xEdit 4.1.5f for `ack.xedit` runs (`xTESEdit64.exe`; `ack.xedit` uses the profile's `-sse` switch). `ack plugin`
  is pure Python and needs no xEdit; `ack doctor` still checks the configured xedit path for xEdit runs.
- Vortex or MO2 only if you already use them. Vortex deploys into the real `Data` folder, which is what this fork
  was tested with; MO2 is untested here.

## Setup

```
git clone https://github.com/Metab0i/AgentCreationKit-TES5.git
cd AgentCreationKit-TES5
copy config.example.json config.local.json
python -m ack doctor
```

`config.local.json` (git-ignored):

```json
{
  "game": "sse",
  "game_dir": "D:/Steam/steamapps/common/Skyrim Special Edition",
  "xedit_exe": "D:/Dev/Tools/SSEEdit/xTESEdit64.exe",
  "work_dir": "D:/Dev/AgentCreationKit/runs"
}
```

Run `python -m ack doctor` until it prints `ready`; it names the fix for every FAIL. The work folder holds the
state file, event log, session record and screenshots.

## The live daemon

One long-lived process watches the CK's windows (`SetWinEventHook`), answers the CK's own warning dialogs the
moment they appear, keeps state current, and runs commands sent to a local TCP port. Nothing polls; a command
returns when the state it asked for is reached.

```
python -m ack.ck.daemon            # READY {port,pid,state}, then EVENT / ATTENTION lines
python -m ack.ck.ctl status        # current state, instantly
python -m ack.ck.ctl wait idle 120 # block until no dialog is up
python -m ack.ck.ctl load Skyrim.esm "MyMod.esp" --active "MyMod.esp"
python -m ack.ck.ctl cell WhiterunBanneredMare
python -m ack.ck.ctl '{"cmd": "place", "base": "CommonChair01", "editor_id": "Chair01"}'
python -m ack.ck.ctl '{"cmd": "ref", "ref": "Chair01", "position": [150, 250, 60], "scale": 1.25}'
python -m ack.ck.ctl save
python -m ack.ck.ctl '{"cmd": "close"}'
```

`runs/ck_state.json` is enough to look at the CK without asking: `pid, title, active_file, plugin {name,mtime,size},
render, cell, selection, camera, status, dialogs[], windows[], idle, updated`. `runs/ck_events.jsonl` keeps every
change; `ATTENTION` marks an unknown dialog, which is never clicked. Commands: `status windows wait answer launch
load cell arrange menu refs select ref place delete save shot camera look zoom pan orbit navmesh close shutdown`.

## One-shot Creation Kit commands

```
python -m ack ck launch                                   # start it; ack records the session
python -m ack ck load "MyMod.esp" --active "MyMod.esp"   # File > Data: exactly these plugins
python -m ack ck cell MyInteriorCell
python -m ack ck refs
python -m ack ck ref MyChestRef --rot _ _ 180             # '_' keeps an axis
python -m ack ck select MyChestRef
python -m ack ck camera look 135 20 900
python -m ack ck shot out.png
python -m ack ck save                                     # File > Save, then check the plugin
python -m ack ck close                                    # close WITHOUT saving
python -m ack ck run steps.txt                            # several commands, always ends closed
```

## Plugins

```
python -m ack plugin new "MyMod.esp" --esl    # empty plugin; masters default to Skyrim.esm
python -m ack plugin info "MyMod.esp"
python -m ack plugin check "MyMod.esp" --masters Skyrim.esm
python -m ack plugin check "MyMod.esp" --overrides --itm
python -m ack plugin dump "MyMod.esp" MyRef01
```

`check` reports what a CK save breaks: masters added by the save, navmeshes missing from the navmesh index (NAVI),
ESL object IDs outside the plugin's light range (0x001–0xFFF for HEDR 1.71+, 0x800–0xFFF for older headers),
and (with `--overrides`) every base-game record the plugin changes.

## Safety

- The CK writes only through `save` or `compact`, and both check the written plugin first.
- End a session with `close`: it answers *No* to a save prompt and closes without saving. It refuses a CK it did
  not launch unless `--force`.
- Unknown dialogs are never clicked. They are printed as `ATTENTION` with their text and buttons; inspect with
  `ctl shot --main`, then `ctl answer <hwnd> <button>` when you know what it does.
- Only edit your own plugins. Never save an official master or another author's mod.
- `xedit run --save` refuses to start while the game or a CK that could save over the plugin is open.

## Known limits (this CK)

- Cell loads take one to two minutes; the render window title shows progress.
- The CK's status bar writes the camera as `x, y, z (cell)` into part 2 only after a camera move; `camera` wakes
  it with a 4 px pan. `look` runs against that readout, but its final aiming accuracy is untested.
- Loading shows `Warning` dialogs (missing scripts from deployed mods, invalid book characters, texture queues).
  They are informational; the daemon answers them with *Yes to all*.
- The CK auto-loads the official masters even when File > Data ticks only `Skyrim.esm`.
- First run offers "Script Source Extraction"; the daemon answers *No*. Accepting it is a shell copy into the
  Vortex-managed `Data/Source/Scripts`; if you need the vanilla sources, unpack `Data/Scripts.zip` once by hand.
- A Reference dialog opens only through the Cell View row's context menu; the menu is read by name
  (`MN_GETHMENU`) and the opened dialog is checked against the row's FormID before anything is typed.

## Tests

```
python -m unittest discover -s tests -t .
```

No game files are needed: the round-trip sample (`Skyrim.esm`) is skipped when the game is not installed
(`ACK_GAME_DATA` overrides its folder).

## License and provenance

MIT, like upstream. The commit history carries IronAdamant's work; `upstream` is
`https://github.com/IronAdamant/AgentCreationKit`. Changes in this fork: the verified
`"game": "sse"` profile, warning/dialog handling, camera parsing, context-menu reading by name, and the event-driven
daemon (`ack/ck/daemon.py`, `ack/ck/ctl.py`).
