# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Brute force nearest neighbor search over the analog corpus (exact: every history row is compared). This is the
prototype of what the DataReel 7.4 / 6.4 vector index will do with an HNSW graph; the answers here are the
reference the graph's recall is measured against later.

  Index(history)                 history = corpus.load_days(...) arrays
  Index.query(Q, k, phase=, before_day=, exclude_ticker=)  -> (idx [m, k], dist [m, k]); -1 where fewer than k
  summarize(history, idx, dist)  -> per query: neighbors, win / loss / fade rates and expectancy per pair

Distances are squared Euclidean on the weighted vectors (vector.py scales the blocks). Rows are only compared
inside the same session phase, and a query only sees days strictly before its own (walk forward: no future, no
same-day neighbors).
"""

from __future__ import annotations

import numpy as np

from ..patterns import outcome

PAIR_INDEX = {p: i for i, p in enumerate(outcome.PAIRS)}
CHUNK = 2048
MAX_CELLS = 32_000_000        # distances held at once (about 128 MB of float32)


class Index:
    def __init__(self, history: dict):
        self.h = history
        self.X = np.ascontiguousarray(history['X'], dtype=np.float32)
        self.norm = (self.X.astype(np.float64) ** 2).sum(axis=1).astype(np.float32)
        self.phase = history['phase']
        self.day = history['day']
        self.ticker = history['ticker']
        names, codes = np.unique(np.asarray(self.ticker), return_inverse=True)
        self.tcode = codes.astype(np.int32)
        self.tmap = {str(n): i for i, n in enumerate(names)}

    def __len__(self):
        return self.X.shape[0]

    def query(self, Q: np.ndarray, k: int = 50, phase=None, before_day=None, exclude_ticker=None,
              max_dist: float | None = None):
        """The k nearest history rows for each query row. phase / before_day / exclude_ticker are per query
        arrays (or a single value, or None for no filter). Returns (idx, dist), -1 / inf where none."""
        Q = np.atleast_2d(np.asarray(Q, dtype=np.float32))
        m = Q.shape[0]

        def per(v):
            if v is None:
                return None
            a = np.asarray(v)
            return np.repeat(a.reshape(1), m) if a.ndim == 0 else a

        phase, before_day, exclude_ticker = per(phase), per(before_day), per(exclude_ticker)
        ex_code = None if exclude_ticker is None else np.asarray([self.tmap.get(str(t), -1) for t in exclude_ticker])
        idx = np.full((m, k), -1, dtype=np.int64)
        dist = np.full((m, k), np.inf, dtype=np.float32)
        if len(self) == 0 or m == 0:
            return idx, dist
        qn = (Q.astype(np.float64) ** 2).sum(axis=1).astype(np.float32)
        # queries that share filters are searched together against only the rows those filters allow
        keys = list(zip(phase if phase is not None else [None] * m,
                        before_day if before_day is not None else [None] * m))
        groups = {}
        for qi, key in enumerate(keys):
            groups.setdefault(key, []).append(qi)
        for (ph, bd), qis in groups.items():
            allow = np.ones(len(self), dtype=bool)
            if ph is not None:
                allow &= self.phase == ph
            if bd is not None:
                allow &= self.day < bd
            rows = np.flatnonzero(allow)
            if not len(rows):
                continue
            Xr, nr = self.X[rows], self.norm[rows]
            qis = np.asarray(qis)
            step = max(1, min(CHUNK, MAX_CELLS // len(rows)))
            for s in range(0, len(qis), step):
                part = qis[s:s + step]
                d = qn[part, None] + nr[None, :] - 2.0 * (Q[part] @ Xr.T)
                np.maximum(d, 0, out=d)
                if ex_code is not None:
                    tk = self.tcode[rows]
                    d[tk[None, :] == ex_code[part][:, None]] = np.inf
                if max_dist is not None:
                    d[d > max_dist] = np.inf
                kk = min(k, d.shape[1])
                near = np.argpartition(d, kk - 1, axis=1)[:, :kk]
                nd = np.take_along_axis(d, near, axis=1)
                order = np.argsort(nd, axis=1)
                near = np.take_along_axis(near, order, axis=1)
                nd = np.take_along_axis(nd, order, axis=1)
                ok = np.isfinite(nd)
                idx[part, :kk] = np.where(ok, rows[near], -1)
                dist[part, :kk] = np.where(ok, nd, np.inf)
        return idx, dist


def summarize(history: dict, idx: np.ndarray, pair: str = 't5_s3') -> dict:
    """Per query arrays from its neighbors (idx from Index.query): n, win, loss, fade (the stop pair's -1 rate of
    the 3% stop: t3_s3 lost), expectancy of the pair, mean ret_15 / ret_60 / mae."""
    from .corpus import RET_COLS
    t, s = (float(x) for x in pair[1:].split('_s'))
    p = PAIR_INDEX[pair]
    fade_p = PAIR_INDEX['t3_s3']
    valid = idx >= 0
    safe = np.where(valid, idx, 0)
    lab = history['labels'][safe, p].astype(float)
    fade = (history['labels'][safe, fade_p] < 0).astype(float)
    rets = history['rets']
    ret_end = rets[safe, RET_COLS.index('ret_end_pct')].astype(float)
    ev = np.where(lab > 0, t, np.where(lab < 0, -s, np.nan_to_num(ret_end)))
    n = valid.sum(axis=1)
    with np.errstate(invalid='ignore', divide='ignore'):
        def mean(a):
            return np.where(n > 0, np.where(valid, a, 0).sum(axis=1) / n, np.nan)
        out = {
            'n': n,
            'win': mean(lab > 0), 'loss': mean(lab < 0), 'fade': mean(fade), 'ev': mean(ev),
            'ret_15': mean(np.nan_to_num(rets[safe, RET_COLS.index('ret_15')].astype(float))),
            'ret_60': mean(np.nan_to_num(rets[safe, RET_COLS.index('ret_60')].astype(float))),
            'mae': mean(np.nan_to_num(rets[safe, RET_COLS.index('mae_pct')].astype(float))),
        }
    return out


def pair_ev(labels: np.ndarray, rets: np.ndarray, pair: str = 't5_s3') -> np.ndarray:
    """The realized % of an entry under a pair (outcome.expectancy, vectorized)."""
    from .corpus import RET_COLS
    t, s = (float(x) for x in pair[1:].split('_s'))
    lab = labels[:, PAIR_INDEX[pair]]
    ret_end = np.nan_to_num(rets[:, RET_COLS.index('ret_end_pct')].astype(float))
    return np.where(lab > 0, t, np.where(lab < 0, -s, ret_end))
