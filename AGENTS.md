# Instructions for AI agents

You are helping a modder build or fix Skyrim Special Edition mods. AgentCreationKit (ack) drives the game's
tools: the Creation Kit, plugin files, and (where marked verified) xEdit, Papyrus and the running game (SkyLink MCP). Run everything from this
repo's root as `python -m ack ...`. README.md has setup, the command tables and the verified/untested matrix; this
file is the short manual.

The person you work for owns their PC, game install and mod. Nothing you do may lose their work.

## First run

1. `python -m ack doctor`; fix every FAIL it names. No `config.local.json` yet: copy `config.example.json` and
   set `game_dir`, `xedit_exe`, `work_dir`; ask for paths you cannot find.
2. `python -m unittest discover -s tests -t .` (tests that need game files skip without `ACK_GAME_DATA`).

## Rules

1. **The CK never saves except through `save` or `compact`**, which check the written plugin. End every session
   with `close` (or `ack ck run`, which always ends closed without saving). Never `--force` a CK a person opened:
   it may hold their unsaved work.
2. **Drive the CK through the daemon, not by looking.** `python -m ack.ck.daemon` once, then
   `python -m ack.ck.ctl ...`. It answers the CK's warnings, keeps `work_dir/ck_state.json` current (active file,
   cell, selection, camera, dialogs with buttons) and returns when the work is done. Do not poll windows, add
   sleeps, or take screenshots to find out what the CK is doing.
3. **Unknown dialogs are never clicked.** They appear as `ATTENTION` with title, texts and buttons, and stay open.
   Read them, take `ctl shot --main`, and answer with `ctl answer <hwnd> <button>` only when you know the effect.
4. **xEdit runs are read-only unless `--save`**, and `--save` is only for the user's own mod. Never save an
   official master (Skyrim.esm, the DLC) or another author's mod. Back the plugin up or commit it first.
5. **A refusal (exit code 2) is a safety stop**, not an obstacle. Report it; do not work around it.
6. **Read every check result.** `save`, `compact` and `plugin check` exit 1 on a problem (a master the save added,
   a navmesh missing from NAVI, an ESL FormID out of range). Fix it before going on.
7. **Leave the game install alone** apart from the mod being worked on: not the vanilla sources, archives or
   another mod's files. In particular, do not accept the CK's "Script Source Extraction" prompt; the daemon
   declines it because it is a shell copy into Vortex-managed `Data/Source/Scripts`.
8. **Uploading and publishing are the user's.** Prepare files; they upload them.

## Skyrim Special Edition facts

- Cell loads take one to two minutes; the render window title shows progress and the cell name.
- The CK status bar shows the camera as `x, y, z (cell)` in part 2, without a `cam:` prefix, and only after
  a camera move; `camera`/`look` handle that. `look` aiming accuracy is untested: verify with `shot`.
- Loading prints `Warning` dialogs (missing scripts from deployed mods, bad characters, textures). The daemon
  answers them; they are informational.
- The CK loads the official masters even when File > Data ticks only `Skyrim.esm`.
- A Reference dialog opens only through the Cell View row's context menu; it is read by name and the dialog is
  checked against the row's FormID before typing.
- Vortex deploys into the real `Data` folder (tested). MO2 is untested here.

## Untested here

Vertex-level navmesh editing stays in the CK UI (menu operations and exterior cell loading work); MO2. Quest stages,
log entries and fragments are authored by the spec and verified in game (fragment trace in Papyrus.0.log). BSA read/write, Texconv DDS encoding, NIF
texture retargeting, DDS mip stripping, `MODL` on new records and nested `new | SIG | EDID | PARENT` work. In game,
use SkyLink AI's MCP server (README: In-game testing); `ack game` is the fallback. Treat a first run as an experiment:
read every output.

## When something fails

- The daemon: read `runs/ck_events.jsonl`, `runs/ck_state.json`, then `ctl shot --main`.
- A plugin check: the message names the record, master or FormID.
- Do not retry the same failing command in a loop. Report what you found and ask when it is unclear.
