"""Cross-vendor lossless passthrough (spec §1 ``ext``, §10; RFC-0002).

For a ``.mem`` bundle to be a LOSSLESS container for any vendor's memory, two things
another system put in a bundle must survive a round-trip even though this engine doesn't
model them:
  * unknown FIELDS on any native record — captured into ``ext`` on import and re-merged
    onto the native JSON on export (format 1.2 generalizes to every kind what 1.0 did
    for episodes);
  * unknown KINDS (``items/<vendorKind>.jsonl``) — stored raw and re-emitted with each
    record's bytes preserved (JSONL framing normalized to a single trailing newline).

Both native and foreign fields are serialized through the same canonical codec, so a
record carrying ``ext`` is byte-identical to one without for its native portion.

The sidecar is keyed by **record identity**: the record ``id`` for kinds that have one,
and for id-less kinds (``factLink``, ``episodeLink``, ``preference``, ``category``) the
lowercase-hex SHA-256 of the record's canonical *native* line — stable across
implementations because the canonical form is (RFC-0002 §3.2).
"""
from __future__ import annotations

import json
from dataclasses import fields
from functools import lru_cache

from ._codec import canonical_json
from .hashing import sha256_hex
from .records import PortableEpisode


@lru_cache(maxsize=None)
def native_keys(cls: type) -> frozenset[str]:
    """The native JSON keys of a record dataclass — every field, optional ones included.
    Any key on an imported line that is NOT in this set is a foreign field -> ``ext``."""
    return frozenset(f.metadata.get("json", f.name) for f in fields(cls))


#: The native JSON keys on an episode (the 1.0/1.1 episode-only name, kept for callers).
KNOWN_EPISODE_KEYS: frozenset[str] = native_keys(PortableEpisode)


def extract_ext(cls: type, line: bytes | str) -> str | None:
    """From one raw JSONL line of a ``cls`` record, return the canonical JSON of any
    foreign (non-native) keys — the ``ext`` to persist so it round-trips. ``None`` when
    the line carries native keys only."""
    obj = json.loads(line)
    known = native_keys(cls)
    extra = {k: v for k, v in obj.items() if k not in known}
    if not extra:
        return None
    return canonical_json(extra)


def extract_episode_ext(line: bytes | str) -> str | None:
    """:func:`extract_ext` for an episode line (the 1.0/1.1 API)."""
    return extract_ext(PortableEpisode, line)


def merge_ext(native_json: bytes, ext_json: str | None) -> bytes:
    """Merge persisted ``ext`` keys back into a record's native JSON on export, without
    overriding any native key. Returns the original bytes unchanged when there is no ext
    (so ext-free exports stay byte-identical)."""
    if not ext_json:
        return native_json
    ext = json.loads(ext_json)
    if not ext:
        return native_json
    obj = json.loads(native_json)
    for k, v in ext.items():
        if k not in obj:
            obj[k] = v
    return canonical_json(obj).encode("utf-8")


def merge_episode_ext(native_json: bytes, ext_json: str | None) -> bytes:
    """:func:`merge_ext` under its 1.0/1.1 name."""
    return merge_ext(native_json, ext_json)


def ext_key(record: object, native_line: str) -> str:
    """The sidecar key that identifies ``record`` in ``PortableMemoryStore.export_ext`` /
    ``import_ext``: its ``id`` when the kind has one, otherwise the lowercase-hex SHA-256
    of ``native_line`` (the record's canonical native JSON, no trailing newline).
    Byte-identical to the Swift SDK's ``Interop.extKey``."""
    rid = getattr(record, "id", None)
    if isinstance(rid, str) and rid:
        return rid
    return sha256_hex(native_line.encode("utf-8"))
