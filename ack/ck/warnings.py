"""Collect the Creation Kit's warnings so they can be read after the fact.

The CK reports the same problem once per cell load and per save: a missing mesh in a hundred cells prints the
same line a hundred times. This log keeps each distinct text once with a repeat count, groups texts by the
category prefix the CK puts before ':' (MODELS, TEXTURES, SCRIPTS, MASTERFILE, FORMS, NAVMESH, ...), and can dump
every distinct text as JSON. Memory is bounded: past `max_unique` the repeats of known texts are still counted,
but new texts are only tallied in `dropped` (and `truncated` turns true), so a runaway warning loop cannot grow
the daemon without limit.

Threads: the daemon's notifier ingests dialogs while command threads read summaries, so every public method
takes the log's own lock.
"""
from __future__ import annotations

import json
import threading
from pathlib import Path

MAX_UNIQUE = 500   # distinct texts kept; beyond this new texts are only counted as dropped
MAX_TEXT = 4096    # one line is cut here, to bound a single pathological message
TOP = 20           # entries in summary()['top']
CATEGORY_CHARS = 24  # a prefix longer than this is prose, not a category

OTHER = 'other'


def category(text: str) -> str:
    """The CK's category prefix (upper-cased), or 'other'.

    The CK writes 'MODELS: Could not find ...'; only a short word before the first colon counts, so a plain
    sentence with a colon in it ('Unable to load file: x.esm') stays 'other'.
    """
    head, colon, _rest = text.partition(':')
    head = head.strip()
    if colon and 0 < len(head) <= CATEGORY_CHARS and ' ' not in head and head.isalnum() and head[0].isalpha():
        return head.upper()
    return OTHER


class WarningLog:
    """Distinct warning texts with repeat counts, a category grouping and a baseline mark."""

    def __init__(self, max_unique: int = MAX_UNIQUE, top: int = TOP):
        self.max_unique = max(1, int(max_unique))
        self.top_n = max(1, int(top))
        self._lock = threading.RLock()
        self._counts: dict[str, int] = {}  # insertion-ordered: first-seen order
        self.total = 0
        self.dropped = 0
        self._since = 0
        self._groups: dict[str, int] = {}

    # ------------------------------------------------------------------ ingest
    def ingest(self, text: str) -> list[str]:
        """Add a warning (a multi-line text is split into lines) and return the texts seen for the first time."""
        return self.ingest_many([text])

    def ingest_many(self, texts) -> list[str]:
        new: list[str] = []
        for text in texts:
            for line in str(text).splitlines():
                line = line.strip()[:MAX_TEXT]
                if not line or line == '...':
                    continue
                self._add(line, new)
        return new

    def _add(self, line: str, new: list[str]) -> None:
        with self._lock:
            self.total += 1
            self._since += 1
            cat = category(line)
            self._groups[cat] = self._groups.get(cat, 0) + 1
            if line in self._counts:
                self._counts[line] += 1
            elif len(self._counts) < self.max_unique:
                self._counts[line] = 1
                new.append(line)
            else:
                self.dropped += 1

    def mark(self) -> None:
        """Restart 'since_mark' (it counts every line ingested since here, repeats included), for one operation."""
        with self._lock:
            self._since = 0

    # ------------------------------------------------------------------ output
    def summary(self) -> dict:
        with self._lock:
            counts = self._counts
            order = {text: i for i, text in enumerate(counts)}
            top = sorted(counts.items(), key=lambda kv: (-kv[1], order[kv[0]]))[:self.top_n]
            groups = sorted(self._groups.items(), key=lambda kv: (-kv[1], kv[0]))
            return {
                'total': self.total,
                'unique': len(counts),
                'since_mark': self._since,
                'groups': dict(groups),
                'top': [{'count': count, 'text': text} for text, count in top],
                'truncated': self.dropped > 0,
            }

    def dump(self) -> dict:
        """Every distinct text, with its repeat count, as JSON-ready data."""
        with self._lock:
            return {
                **self.summary(),
                'dropped': self.dropped,
                'warnings': [{'text': text, 'count': count, 'category': category(text)}
                             for text, count in self._counts.items()],
            }

    def write(self, path) -> Path:
        """Write the full list of distinct texts to `path` (JSON) for later reading."""
        path = Path(path)
        data = self.dump()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding='utf8')
        return path
