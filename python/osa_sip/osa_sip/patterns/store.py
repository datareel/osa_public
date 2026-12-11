# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The pattern database's master copy: append-only JSONL files under $OSA_DATA/patterns (cpp/bin/
osa_pattern_ingest reads them into the DataReel OODB at $OSAvar/osa_patterns; `osa_pattern_ingest --rebuild`
remakes the database from them). Every line has a unique 'key'; a key is written once (append_unique skips
keys already in the file), so a study can be run again over the same days without doubling anything.

  patterns/catalog.jsonl              kind 20: the pattern definitions (catalog.records())
  patterns/detections/<day>.jsonl     kind 21: detections (ours and Finviz's), the learner's features
  patterns/outcomes/<day>.jsonl       kind 22: labels, one per detection (+ a copy of its features)
  patterns/candles/<day>.jsonl        kind 23: our own session candles (overnight, pre, regular, post, day)
  patterns/candles/<day>/<SYM>_1m.csv.gz   our own 1 minute candles, 20:00 the evening before to 20:00
  patterns/baseline/<day>.jsonl.gz    labels of every Nth bar (what any entry did), for the study's lift
  patterns/edges.json                 the study's verdicts (study.py), read by signal.py
"""

from __future__ import annotations

import fcntl
import gzip
import json
import os
from pathlib import Path

from ..config import default_data_dir


def root(data_dir: Path | None = None) -> Path:
    env = os.environ.get('OSA_PATTERNS_DIR')
    if env:
        return Path(env).expanduser()
    return Path(data_dir or default_data_dir()) / 'patterns'


def day_file(kind: str, day: str, data_dir: Path | None = None) -> Path:
    return root(data_dir) / kind / f'{day}.jsonl'


def _keys(path: Path) -> set:
    keys = set()
    if path.exists():
        with open(path, encoding='utf-8') as fh:
            for line in fh:
                try:
                    keys.add(json.loads(line)['key'])
                except (ValueError, KeyError, TypeError):
                    continue
    return keys


def append_unique(path: Path, records: list[dict]) -> int:
    """Appends the records whose key is not in the file yet (under an flock, whole lines). Returns how many."""
    if not records:
        return 0
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, 'a+', encoding='utf-8') as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            fh.seek(0)
            have = set()
            tail_ok = True
            for line in fh:
                tail_ok = line.endswith('\n')
                try:
                    have.add(json.loads(line)['key'])
                except (ValueError, KeyError, TypeError):
                    continue
            out = []
            for r in records:
                if r['key'] in have:
                    continue
                have.add(r['key'])
                out.append(json.dumps(r, separators=(',', ':'), sort_keys=True))
            if out:
                fh.seek(0, os.SEEK_END)
                if not tail_ok:
                    fh.write('\n')                 # end a torn last line first
                fh.write('\n'.join(out) + '\n')
                fh.flush()
            return len(out)
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def read(path: Path) -> list[dict]:
    if not path.exists():
        return []
    opener = gzip.open if path.suffix == '.gz' else open
    out = []
    with opener(path, 'rt', encoding='utf-8') as fh:
        for line in fh:
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
    return out


def write_gz_jsonl(path: Path, records: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.tmp')
    with gzip.open(tmp, 'wt', encoding='utf-8') as fh:
        for r in records:
            fh.write(json.dumps(r, separators=(',', ':')) + '\n')
    os.replace(tmp, path)


def write_catalog(data_dir: Path | None = None) -> int:
    from . import catalog
    return append_unique(root(data_dir) / 'catalog.jsonl', catalog.records())


def days(kind: str, first: str, last: str, data_dir: Path | None = None) -> list[str]:
    folder = root(data_dir) / kind
    if not folder.is_dir():
        return []
    return sorted(p.name[:10] for p in folder.glob('????-??-??.jsonl*') if first <= p.name[:10] <= last)
