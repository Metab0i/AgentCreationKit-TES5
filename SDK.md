# AgentCreationKit SDK (proposal)

Make a fresh agent session go from a clean PC to a working Skyrim modding loop with one command, without
rediscovering paths, profile setup, INI switches, or test sequences.

The repo stays the library and CLI; the SDK is a thin, checked-in environment manifest plus bootstrap and
scenario commands that orchestrate the tools that already exist (Vortex, xEdit, Creation Kit, Papyrus, SkyLink).

## One command

```
uvx --from git+https://github.com/Metab0i/AgentCreationKit-TES5 ack setup
```

`ack setup` is idempotent and machine-readable (`--json`). It:

1. finds the game, xEdit, CK, Papyrus compiler, SKSE, Address Library, .NET, SkyLink;
2. writes `config.local.json` and `sdk/env.json` (paths, versions, profile id, MCP endpoints);
3. creates or reuses the Vortex profile `Mod Dev (AI)` and never touches the play profile;
4. installs the SDK mods into that profile: SkyLink AI, the SDK test mod, the dev INI set;
5. writes `.moddev.ini` files and calls `ack ini on`;
6. writes `sdk/mcp.json` and mounts the MCP servers (Vortex, SkyLink, CK daemon);
7. runs `ack doctor` plus a smoke test: xEdit read, CK launch/close, game start into the test cell with a
   Papyrus trace assertion;
8. prints what is ready and what needs the user (Nexus login, missing tools).

`ack env` prints the same facts for agents; `ack doctor --json` returns structured failures with fixes.

## Pieces

| Piece | What it is |
|---|---|
| `ack` CLI | The existing tool: CK daemon, xEdit runs, plugin read/write/check, Papyrus, xEdit scripts, game helpers |
| `sdk/env.json` | Machine contract: game/key, paths, Vortex profile, MCP servers, versions, verified matrix |
| `sdk/mcp.json` | MCP servers to mount: Vortex, SkyLink, CK daemon; client-agnostic |
| Dev INIs | `Skyrim.moddev.ini` / `SkyrimPrefs.moddev.ini` + `ack ini on/off/status` (already implemented) |
| SDK mods | SkyLink AI, the SDK test cell, any dev-only test plugins, packaged as Vortex mods on the dev profile |
| `ack new` | Project scaffold: `mod.toml`, `spec/`, `src/`, `assets/`, `tests/`, `dist/` |
| `ack test` | Scenario runner with assertions, JSON results, artifacts on failure |
| Skills | `skill://skyrim-creation-kit` for workflow; `sdk/SKILL.md` for environment specifics |

## Project scaffold (`ack new`)

```
MyMod/
  mod.toml            # name, plugin, ESL, masters, sources, test plan
  spec/               # build.pas / apply_edits specs (declarative records)
  src/                # Papyrus sources
  assets/             # NIF/DDS, packed later
  tests/              # scenarios: build xedit, ck navmesh, game assertions
  dist/               # zipped Vortex mod
```

`ack build` runs the xEdit build, `ack check` runs `plugin check`, `ack package` writes a Vortex-installable zip,
`ack test` runs the scenario.

## Scenario runner (`ack test`)

Declarative, not shell:

```toml
[[step]]
type = "xedit.build"
spec = "spec/room.spec"
save = true

[[step]]
type = "ck.navmesh"
plugin = "MyMod.esp"
cell = "MyTestRoom"

[[step]]
type = "game.start"
cell = "MyTestRoom"

[[step]]
type = "assert"
tool = "skylink.get_cell_info"
equals = { name = "MyTestRoom" }

[[step]]
type = "assert"
tool = "skylink.get_player_info"
approx = { posZ = 0 }
```

Each step produces structured output and a screenshot where useful; failure keeps the artifacts and names the
step. This replaces one-off shell sequences and lets agents verify instead of guess.

## Distribution options

- **A (recommended): CLI + skill.** `uv tool install git+...`, `ack setup`, install the skill into the agent's
  skill directory. Updates are `uv tool upgrade`.
- **B: AgentEnv bundle.** Export `sdk/env.json`, `sdk/mcp.json`, `.moddev.ini` sets and scenario files as one
  bundle a fresh session imports; no install step. Best for ephemeral agents.
- **C: portable zip + `bootstrap.ps1`.** For users without uv; runs the same checks and writes the same files.

Ship A and B. The bundle is a snapshot of the contract, not a second implementation.

## Phases

1. **Now:** dev INIs (`ack ini`), SkyLink MCP integration, docs, tests. Package the SDK test mod as a Vortex mod.
2. **Setup:** `ack setup` idempotent, `sdk/env.json`, `sdk/mcp.json`, `ack doctor --json`.
3. **Projects:** `ack new`, `mod.toml`, `ack build/check/package`.
4. **Tests:** `ack test` scenario runner with SkyLink assertions.
5. **Bundles:** AgentEnv export/import; versioned capability matrix; release.

## Non-goals

- No Nexus credentials in the repo; downloads stay user-authorized.
- No replacement of Vortex, xEdit, the CK, or SkyLink; the SDK orchestrates them.
- No automatic saves or play-profile changes.
