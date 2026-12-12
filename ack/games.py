"""What differs between Bethesda games, in one place. Everything else in ack reads it from here.

This fork has one profile, "sse" (Skyrim Special Edition), and picks it from config.local.json (default "sse"). The
profile marks what has been checked against the real tools: `verified` lists the areas used on real work. Anything
not yet tried in practice is best knowledge (xEdit's own rules), so treat a first run with care.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Game:
    key: str
    name: str
    masters: tuple[str, ...]            # official masters in load order (the base game and its DLC)
    xedit_exe: str                      # xEdit's dedicated exe name; any other name needs xedit_mode
    xedit_mode: str                     # xEdit's game switch, e.g. -sse (for a generic xEdit.exe)
    exe: str = ''                       # the game's exe in its folder
    window_class: str = ''              # the game window's class (ack.game finds the game by it)
    loader: str = ''                    # the script extender's loader in the game folder, used when present
    ck_exe: str = 'CreationKit.exe'
    ck_window_class: str | None = None  # the CK main window's class; None = ack.ck not checked for this game
    my_games: str = ''                  # folder under Documents/My Games
    custom_ini: str = ''                # the user ini that overrides the game's defaults
    light_plugins: bool = True          # ESL-flagged plugins exist
    light_min_extended: tuple[float, int] | None = None  # (HEDR version, lowest object ID) of the extended range
    papyrus_sources: str = ''           # the vanilla script sources, under Data (unpacked by the CK)
    papyrus_flags: str = ''             # the compiler's flags file, in papyrus_sources
    papyrus_release: tuple[str, ...] = ()   # compiler options for a release build
    verified: tuple[str, ...] = field(default_factory=tuple)

    def light_range(self, hedr_version: float) -> tuple[int, int]:
        """Object IDs a light plugin (ESL flag) may use, for its header (HEDR) version."""
        ext = self.light_min_extended
        if ext and hedr_version >= ext[0] - 1e-6:
            return ext[1], 0xFFF
        return 0x800, 0xFFF


GAMES = {g.key: g for g in [
    Game('sse', 'Skyrim Special Edition',
         ('Skyrim.esm', 'Update.esm', 'Dawnguard.esm', 'HearthFires.esm', 'Dragonborn.esm'),
         'SSEEdit.exe', '-sse', exe='SkyrimSE.exe', window_class='Skyrim Special Edition',
         ck_window_class='Creation Kit', loader='skse64_loader.exe',
         my_games='Skyrim Special Edition', custom_ini='SkyrimCustom.ini',
         papyrus_sources='Source/Scripts', papyrus_flags='TESV_Papyrus_Flags.flg', papyrus_release=('-optimize',),
         # HEDR 1.71 (game 1.6.1130 and later) opens object IDs below 0x800, per xEdit.
         light_min_extended=(1.71, 0x001),
         verified=('xedit', 'ck', 'plugin', 'game')),
]}


def get(key: str) -> Game:
    try:
        return GAMES[key.lower()]
    except KeyError:
        raise SystemExit(f'unknown game {key!r}: one of {", ".join(GAMES)} (add a profile in ack/games.py)')
