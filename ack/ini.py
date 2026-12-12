"""Switch the game's INIs between the player's own files and a development set.

The development set is the same pair of files with a `.moddev.ini` suffix next to the originals:
`Skyrim.ini` + `Skyrim.moddev.ini`, `SkyrimPrefs.ini` + `SkyrimPrefs.moddev.ini`.
`enable` keeps the player's file as `.user-backup` and copies the `.moddev.ini` over it; `disable` puts the
backup back. The game must be closed: it reads both INIs only at start.
"""
from __future__ import annotations

import shutil
from pathlib import Path

FILES = ('Skyrim.ini', 'SkyrimPrefs.ini')


def _pairs(folder: Path) -> list[tuple[Path, Path]]:
    return [(folder / name, (folder / name).with_suffix('.moddev.ini')) for name in FILES]


def status(folder: Path) -> list[tuple[str, bool, bool]]:
    """(file name, the dev set is active, the user backup exists) for each INI."""
    out = []
    for active, moddev in _pairs(folder):
        backup = active.with_suffix(active.suffix + '.user-backup')
        dev = moddev.exists() and active.exists() and active.read_bytes() == moddev.read_bytes()
        out.append((active.name, dev, backup.exists()))
    return out


def enable(folder: Path) -> list[str]:
    """Copy each `.moddev.ini` over its active INI, keeping the active file as `.user-backup`."""
    folder = Path(folder)
    changed = []
    for active, moddev in _pairs(folder):
        if not moddev.exists():
            raise FileNotFoundError(f'missing {moddev}')
        backup = active.with_suffix(active.suffix + '.user-backup')
        if not backup.exists():
            shutil.copy2(active, backup)
        shutil.copy2(moddev, active)
        changed.append(active.name)
    return changed


def disable(folder: Path) -> list[str]:
    """Put the `.user-backup` files back over the active INIs."""
    folder = Path(folder)
    changed = []
    for active, _ in _pairs(folder):
        backup = active.with_suffix(active.suffix + '.user-backup')
        if not backup.exists():
            raise FileNotFoundError(f'missing {backup}')
        shutil.copy2(backup, active)
        changed.append(active.name)
    return changed
