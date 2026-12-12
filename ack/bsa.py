"""Read Bethesda BSA archives through BSArch64 (the same tool `ack package` uses to write them).

    python -m ack bsa list "Skyrim - Textures0.bsa" --filter meshes
    python -m ack bsa extract "MyMod.bsa" out_dir
    python -m ack bsa extract "Skyrim - Textures0.bsa" out_dir --file textures/actors/dog/dog.dds

BSArch lives next to the xEdit exe (config.local.json `xedit_exe`). Listing is read-only; extraction unpacks the
whole archive and, with --file, keeps only the named entries.
"""
from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from pathlib import Path

_HEADER = re.compile(r'^(BSArch|The Source|v\. 2\.0|one at|Archive Name|Format|Version|Files|Archive Flags|'
                     r'\s|Bit \d|\*|Retain|XBox|XMem|Include|Embed|Compressed|Create |BSArch pack|BSArch unpack)')
_FILE = re.compile(r'^[A-Za-z0-9_\-./\\]+$')


class ArchiveError(RuntimeError):
    pass


def bsarch(explicit: str | Path | None = None, near: Path | None = None) -> Path:
    from . import config
    cfg = config.load()
    candidates = [Path(explicit)] if explicit else []
    candidates += [cfg.xedit_exe.parent / 'BSArch64.exe', cfg.xedit_exe.parent / 'BSArch.exe']
    if near:
        candidates += [near / 'BSArch64.exe', near / 'BSArch.exe']
    for p in candidates:
        if p.exists():
            return p
    raise ArchiveError('BSArch64.exe not found next to the xEdit exe (pass --bsarch)')


def list_files(archive: str | Path, contains: str = '', exe: Path | None = None) -> list[str]:
    exe = exe or bsarch(near=Path(archive).parent)
    r = subprocess.run([str(exe), str(archive), '-list'], capture_output=True, text=True, errors='replace')
    if r.returncode != 0:
        raise ArchiveError((r.stdout + r.stderr).strip()[-300:])
    want = contains.replace('/', '\\').lower()
    lines = r.stdout.splitlines()
    start = next((i + 1 for i, line in enumerate(lines) if 'Bit 10' in line), 0)
    names = []
    for line in lines[start:]:
        line = line.strip()
        if not line or line.startswith('*') or 'BSArch' in line:
            continue
        if want and want not in line.lower():
            continue
        names.append(line)
    return names


def extract(archive: str | Path, out: str | Path, names: list[str] | None = None, exe: Path | None = None) -> list[Path]:
    archive, out = Path(archive), Path(out)
    exe = exe or bsarch(near=archive.parent)
    target = out
    temp = None
    if names:
        temp = tempfile.TemporaryDirectory()
        target = Path(temp.name)
    out.mkdir(parents=True, exist_ok=True)
    r = subprocess.run([str(exe), 'unpack', str(archive), str(target)], capture_output=True, text=True,
                       errors='replace')
    if r.returncode != 0:
        raise ArchiveError('BSArch unpack failed: ' + (r.stdout + r.stderr).strip()[-300:])
    written = []
    if names:
        wanted = {n.replace('/', '\\').lower() for n in names}
        for f in target.rglob('*'):
            if f.is_file() and str(f.relative_to(target)).lower() in wanted:
                dest = out / f.relative_to(target)
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(f), dest)
                written.append(dest)
        temp.cleanup()
    else:
        written = [f for f in out.rglob('*') if f.is_file()]
    return written
