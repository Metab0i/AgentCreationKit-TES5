"""Compile a mod's Papyrus scripts with the Creation Kit's compiler.

    python -m ack papyrus compile SOURCE --out DIR [SCRIPT ...] [--import DIR ...] [--debug]

SOURCE is the mod's source root: the folder holding the .psc files (subfolders are allowed). Without SCRIPT names
every .psc under it is compiled. Each .pex goes to DIR/, flat, as Skyrim expects (data/Scripts/MyScript.pex).

Imports, in order: SOURCE, every --import, then the vanilla sources (Data/Source/Scripts, unpacked by the Creation
Kit). A release build compiles with -optimize; --debug leaves it out. The compiler needs the vanilla
TESV_Papyrus_Flags.flg from the same folder.
"""
from __future__ import annotations

import shutil
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from . import config


@dataclass
class Compiled:
    script: str
    pex: Path | None        # None: it failed
    output: str = ''        # the compiler's messages (errors)


def compiler(cfg: config.Config) -> Path:
    return cfg.game_dir / 'Papyrus Compiler' / 'PapyrusCompiler.exe'


def vanilla_sources(cfg: config.Config) -> Path:
    """The game's own script sources (through MO2 if they were installed as a mod)."""
    g = cfg.game
    return cfg.data_path(f'{g.papyrus_sources}/{g.papyrus_flags}').parent


def script_names(source: Path) -> list[str]:
    return [p.stem for p in sorted(source.rglob('*.psc'))]


def compile_scripts(source: Path, out: Path, scripts: list[str] | None = None, imports: list[Path] | None = None,
                    debug: bool = False, cfg: config.Config | None = None) -> list[Compiled]:
    cfg = cfg or config.load()
    if not cfg.game.papyrus_sources:
        raise SystemExit(f'no Papyrus settings for {cfg.game.name} in ack/games.py')
    exe, base = compiler(cfg), vanilla_sources(cfg)
    if not exe.exists():
        raise SystemExit(f'no Papyrus compiler at {exe}: it comes with the Creation Kit')
    if not (base / cfg.game.papyrus_flags).exists():
        raise SystemExit(f'the vanilla script sources are not unpacked in {base}: the Creation Kit unpacks them '
                         f'(Scripts.zip in the same folder) the first time it starts')
    base_paths = [source.resolve()] + [Path(p).resolve() for p in imports or []]
    base_paths.append(base)
    flags = [] if debug else list(cfg.game.papyrus_release)

    def one(name: str) -> Compiled:
        psc = next((p for p in source.rglob('*.psc') if p.stem == name), None)
        paths = list(base_paths) + ([psc.parent.resolve()] if psc else [])
        with tempfile.TemporaryDirectory() as tmp:
            r = subprocess.run([str(exe), name, '-i=' + ';'.join(str(p) for p in paths), f'-o={tmp}',
                                f'-f={base / cfg.game.papyrus_flags}', '-quiet'] + flags,
                               capture_output=True, text=True, errors='replace')
            built = next(Path(tmp).rglob(name + '.pex'), None)
            if r.returncode != 0 or not built:
                return Compiled(name, None, (r.stdout + r.stderr).strip())
            dest = out / built.name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(built, dest)
            return Compiled(name, dest)

    with ThreadPoolExecutor(4) as pool:     # the compiler starts slowly; a few at once
        return list(pool.map(one, scripts or script_names(source)))
