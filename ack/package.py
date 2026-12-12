"""Package a mod: plugin + scripts/assets, optionally packed into a BSA, as a Vortex-installable zip.

    python -m ack package MyMod.esp --include Scripts/MyMod --assets assets --compress

`--assets DIR` is a folder whose contents are Data-relative (e.g. meshes/..., sound/...); it is packed with
BSArch64 into `MyMod.bsa` and left out of the zip as loose files. `--include PATH` copies a Data-relative file,
folder or glob into the zip (scripts, seq files, readmes). The zip root is the Data folder layout.
"""
from __future__ import annotations

import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from . import config as config_mod
from .plugin import check


@dataclass
class PackageResult:
    plugin: str
    zip_path: Path | None = None
    staging: Path | None = None
    files: list[str] = field(default_factory=list)
    archive: Path | None = None
    errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.zip_path is not None and not self.errors

    def summary(self) -> str:
        lines = [f'{self.plugin}: ' + ('packaged' if self.ok else 'FAILED')]
        if self.archive and self.archive.exists():
            lines.append(f'  BSA: {self.archive.name} ({self.archive.stat().st_size / 1024:.0f} KiB)')
        for f in self.files:
            lines.append(f'  {f}')
        if self.zip_path:
            lines.append(f'  zip: {self.zip_path} ({self.zip_path.stat().st_size / 1024:.0f} KiB)')
        for e in self.errors:
            lines.append(f'  ERROR {e}')
        return '\n'.join(lines)


def bsarch(cfg: config_mod.Config, explicit: str | Path | None = None) -> Path | None:
    for p in (Path(explicit) if explicit else None, cfg.xedit_exe.parent / 'BSArch64.exe',
              cfg.xedit_exe.parent / 'BSArch.exe', cfg.game_dir / 'BSArch64.exe'):
        if p and p.exists():
            return p
    return None


def _copy_include(src: Path, data: Path, staging: Path) -> list[str]:
    copied = []
    if src.is_dir():
        for f in src.rglob('*'):
            if f.is_file():
                dest = staging / f.relative_to(data)
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(f, dest)
                copied.append(str(dest.relative_to(staging)).replace('\\', '/'))
    else:
        dest = staging / src.relative_to(data)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)
        copied.append(str(dest.relative_to(staging)).replace('\\', '/'))
    return copied


def package(plugin: str, *, cfg: config_mod.Config | None = None, out: Path | None = None,
            includes: list[str] | None = None, assets: Path | None = None, bsa_name: str | None = None,
            compress: bool = False, keep: bool = False, bsarch_exe: Path | None = None) -> PackageResult:
    cfg = cfg or config_mod.load()
    result = PackageResult(plugin)
    source = cfg.data_path(plugin)
    if not source.exists():
        result.errors.append(f'plugin not found: {source}')
        return result
    report = check.check(source, cfg.game)
    if not report.ok:
        result.errors.append('plugin check failed: ' + report.summary().replace('\n', ' '))
        return result

    stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
    out = out or (cfg.work_dir / 'packages' / f'{stamp}-{source.stem}')
    out.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f'{source.stem}-', dir=out))
    result.staging = staging
    shutil.copy2(source, staging / source.name)
    result.files.append(source.name)

    for item in includes or []:
        matches = sorted(cfg.data_dir.glob(item)) if any(ch in item for ch in '*?') else [cfg.data_path(item)]
        if not matches:
            result.errors.append(f'include not found: {item}')
            continue
        for m in matches:
            if not m.exists():
                result.errors.append(f'include not found: {m}')
                continue
            result.files += _copy_include(m, cfg.data_dir, staging)
    if assets:
        assets = assets if assets.is_absolute() or assets.exists() else cfg.data_dir / assets
        if not assets.is_dir():
            result.errors.append(f'assets folder not found: {assets}')
        else:
            exe = bsarch_exe or bsarch(cfg)
            if not exe:
                result.errors.append('BSArch64.exe not found next to xEdit (pass --bsarch)')
            else:
                archive = staging / f'{(bsa_name or source.stem)}.bsa'
                cmd = [str(exe), 'pack', str(assets), str(archive), '-sse'] + (['-z'] if compress else [])
                r = subprocess.run(cmd, capture_output=True, text=True, errors='replace')
                if archive.exists():
                    kept = out / archive.name
                    shutil.copy2(archive, kept)
                    result.archive = kept
                    result.files.append(archive.name)
                else:
                    result.errors.append('BSArch failed: ' + (r.stdout + r.stderr).strip()[-300:])
    if result.errors:
        return result
    zip_name = out / f'{source.stem}.zip'
    with __import__('zipfile').ZipFile(zip_name, 'w', __import__('zipfile').ZIP_DEFLATED) as z:
        for f in sorted(staging.rglob('*')):
            if f.is_file():
                z.write(f, f.relative_to(staging))
    result.zip_path = zip_name
    if not keep:
        shutil.rmtree(staging, ignore_errors=True)
        result.staging = None
    return result
