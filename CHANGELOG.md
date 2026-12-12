# Changelog

## 1.5.0

- After a save run, the runner finishes the quest authoring xEdit cannot: it sets the Script Fragments bound flag (0 -> 1)
  and inserts the stage log entry (QSDT + CNAM) for every `qstage` with text in the spec.
- Verified end to end in game: a compiled `QF_<quest>_<id>` fragment with `Debug.Trace` fired on `startquest` +
  `setstage`, and the trace landed in `Papyrus.0.log`.
- Tests: VMAD flag fix and log-entry insertion (idempotent) added to the unit suite.

## 1.4.0

- Quests: `qstage | QUST | INDEX | TEXT` adds a stage, `qobj | QUST | INDEX | TEXT` an objective. A stage can stay
  silent: xEdit refuses to add Log Entries array elements, so the log text must be typed in the CK (the run logs a
  NOTE instead of failing).
- Fragments: `fragment | QUST | STAGE | ENTRY | FILE | SCRIPT | FUNC` and `ifragment | DIAL | FLAGS | FILE | SCRIPT |
  FUNC` write the VMAD Script Fragments section and the matching VMAD script entry. Verified by decoding the saved
  VMAD bytes against xEdit's wbVMADFragmentedQUST/INFO layout and by loading the plugin in the CK.
- `new` records remember `LAST`, so operations can address a record that has no editor ID (INFO).
- Known limits: fragment execution in game is untested; vertex-level navmesh editing (CK UI); MO2.

## 1.3.0

- DDS creation: `ack asset dds FILE --out OUT [--format BC7_UNORM] [--mips N] [--srgb]` wraps Texconv (found next to
  the xEdit exe). Verified by overriding cell textures with an encoded BC7 DDS and rendering it in the CK.
- `MODL` on a record now resolves to `Model\MODL` (xEdit refuses to edit the Model struct itself), so `set | STAT |
  MODL | <nif>` creates a valid static. Verified with a STAT + REFR in a plugin.
- `new | SIG | EDID | PARENT` creates nested records in the parent's child group (e.g. INFO under DIAL); INFO has no
  editor ID, so use its form ID.
- Known limits unchanged: vertex-level navmesh editing (CK UI), quest stage/objective arrays and Papyrus fragments
  (no high-level spec op), MO2.

## 1.2.0

- NIF editing: `ack asset nif-textures` lists every texture slot with its block and slot; `ack asset nif-retarget`
  rewrites texture paths inside `BSShaderTextureSet` blocks, updating the block size array and shifting later blocks.
  Verified by loading an edited vanilla axe NIF in the CK (it rendered in a cell).
- DDS editing: `ack asset dds-mips --keep N --out FILE` writes a DDS with the top N mip levels (BC1/2/3/4/5/6/7 and
  uncompressed), truncating the payload and the header's mip count.
- Warnings: attaching to a running CK no longer replays its whole Warnings log on every command, and a closed pipe
  (`| head`, `| grep -m`) no longer raises.
- Known limits: setting a STAT model through an xEdit spec fails; vertex-level navmesh editing remains CK UI work.

## 1.0.0

- `ack test`: JSON/TOML scenario runner with steps for xEdit builds, plugin checks, Creation Kit
  open/navmesh/compact/save/close, game launch/start/console/screenshot/quit, and SkyLink assertions.
  AI/ESL plugins after a CK navmesh save need `ck.compact` (the CK allocates IDs past 0xFFF).
- `ack package`: checked plugin + scripts/assets zipped for Vortex; assets packed into a BSA with BSArch64
  (`-sse`, optional `-z`).
- INI switcher (`ack ini`) and SkyLink MCP client (`ack.mcp`) used by the runner.
- Verified: full smoke scenario (CK navmesh, compact, launch, in-game cell/player assertions) on Skyrim SE 1.7.104.
- Known limits: exterior/worldspace cells and manual navmesh editing are untested; BSA reading and model/texture
  editing are not implemented; MO2 is untested.

## 1.1.0

- BSA reading: `ack bsa list/extract` through BSArch64, verified against the vanilla 5891-file textures archive.
- Assets: `ack asset info` (DDS header) and `ack asset textures` (NIF texture paths).
- Exterior cells: `ack ck worldspaces`, `ack ck exterior <worldspace> --x --y` via the Cell View X/Y fields + Go,
  verified on Tamriel 0,0; scenario step `ck.exterior`.
- Warnings as events: the CK Warnings window is read into `warning_log`, printed to stderr, included in scenario
  JSON, and modal warnings are answered; `ack ck navmesh-check/navmesh-remove/navmesh-draw` expose NavMesh menus.
- Known limits: vertex-level navmesh editing stays in the CK UI; MO2 untested; texture/model contents are read,
  not edited.
