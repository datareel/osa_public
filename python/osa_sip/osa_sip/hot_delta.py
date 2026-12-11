"""The hot list's changes-only records (KIND_HOT_DELTA = 20, 12/09/2026): the Python twin of
cpp/osa_ingest/osa_hot_delta.h hot_apply.

A delta is {"top": {every field but items}, "upsert": [new or changed entries], "remove": ["key", ...],
"order": ["key", ...] only when the order moved}; entries are matched by "key". A reader keeps the last whole copy
(KIND_HOT_STATE) and applies the deltas after it in order."""
from __future__ import annotations

KIND_HOT_DELTA = 20


def hot_apply(doc, delta):
    """the document after the delta, or None when the delta doesn't fit it (doc is not changed)"""
    if not isinstance(doc, dict) or not isinstance(delta, dict):
        return None
    entries = doc.get('items', [])
    if not isinstance(entries, list):
        return None
    items, order = {}, []
    for e in entries:
        k = e.get('key') if isinstance(e, dict) else None
        if not isinstance(k, str) or k in items:
            return None
        items[k] = e
        order.append(k)
    removed = set()
    for k in delta.get('remove', []):
        if not isinstance(k, str) or k not in items:
            return None
        removed.add(k)
        del items[k]
    added = []
    for e in delta.get('upsert', []):
        k = e.get('key') if isinstance(e, dict) else None
        if not isinstance(k, str):
            return None
        if k not in items:
            added.append(k)
        items[k] = e
    if 'order' in delta:
        nxt = delta['order']
        if not isinstance(nxt, list) or len(nxt) != len(items) or any(k not in items for k in nxt):
            return None
    else:
        nxt = [k for k in order if k not in removed] + added
    top = delta.get('top')
    out = dict(top) if isinstance(top, dict) else {}
    if 'items' in out:
        return None
    if 'items' in doc or nxt:
        out['items'] = [items[k] for k in nxt]
    return out
