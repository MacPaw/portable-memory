"""Open Memory Protocol (OMP) adapter: a ``.mem`` bundle as an OMP export, and an OMP export
as a ``.mem`` bundle.

OMP (https://openmemoryprotocol.org, editors' draft v0.6.1 of 2026-11-25) is a protocol for
moving memory between agent systems. Its unit is one generic **memory object**: a metadata
schema plus an opaque body of any media type. Portable Memory's unit is a typed record
(episode, entity, edge, fact, ...) with a JSON Schema per kind. The two fit together without
loss:

* **``.mem`` to OMP.** Every record of every kind becomes one OMP memory whose ``body`` is the
  record's canonical bundle line under ``media_type: application/json`` and whose
  ``body_schema`` names the kind's JSON Schema. A receiver that does not know the kind still
  carries it intact, and one that does can decode it. The OMP fields are *derived* from the
  record (identity, timestamps, tags, provenance, links), so a reader that only speaks OMP
  still sees who stands behind a claim, what it rests on and what it supersedes. Tombstones
  travel as OMP tombstone records (section 3.3.4), so nothing deleted comes back.
* **OMP to ``.mem``.** A memory that carries a Portable Memory ``body_schema`` is decoded back
  into its native record, foreign body fields included (``ext``, RFC-0002). Any other memory
  (a markdown note, a claim, a document) becomes an **episode** whose ``details`` is the body,
  with the memory's provenance mapped onto RFC-0003's ``claimClass`` / ``assertedBy`` and the
  whole OMP object kept under ``ext.omp``, so a later export restores it under its original
  ``origin``, ``identifier`` and ``rev``. OMP tombstones become Portable Memory tombstones and
  apply before any record. Both export forms of v0.6.1 are read (bundle and inline), and so is
  the v0.6 layout this adapter wrote before.

Shape decisions, in the order a reviewer will ask about them:

* ``identifier`` MUST be a lowercase UUID. A record's is the name-based UUID (RFC 9562,
  version 5) of ``<kind>:<id>`` in the Portable Memory namespace (:data:`UUID_NAMESPACE`), so
  it is the same on every export and in both SDKs; ``portablememory.id`` keeps ``<kind>:<id>``.
  Id-less kinds use the RFC-0002 sidecar key (the SHA-256 of the canonical native line).
* ``rev`` is the first 16 hex digits of the memory's ``checksum``: the same content always has
  the same ``rev``, and a changed record gets a new one.
* ``checksum`` follows section 1.2 (identifier, version, created_at, updated_at and
  media_type, each followed by ``0x0A``, then the body bytes; ``sha256:<hex>``).
* ``created_at`` is when the Portable Memory system recorded the record (``ingestionTime``,
  ``createdAt``, ``updatedAt`` for entities); records with no timestamp of their own take the
  bundle's ``createdAt``. ``valid_from`` / ``valid_until`` carry the bi-temporal
  ``eventTime`` / ``tValidFrom`` / ``tValidTo``.
* ``provenance`` is one contributor built from ``assertedBy`` (``user:`` is human, ``agent:``
  and ``model:`` are agents, ``system:`` is a system). What a fact or an edge rests on is a
  ``supported_by`` link per evidence episode, with ``claimClass`` as the link's
  ``portablememory.relation`` (asserted: stated, observed, inferred, merged: derived) and as
  the tag ``claim:<class>``. ``mergedFrom`` becomes ``derived_from`` links; ``supersededBy``
  becomes a ``supersedes`` link on the superseding record. A link to a record that is not in
  the export says ``dangling: true`` (section 4.3).
* The kind travels in ``tags`` (``kind:<kind>``), never in ``media_type``.
* ``origin`` names a store, never a product (section 4.1). Pass the store's own
  ``store:<uuid>``; without one the adapter derives one from the bundle's generator and says
  so in the report, because two stores of one product would then share it.
* The export is a bundle directory: ``manifest.json`` listing its record files in ``files``
  (path, kind, count and checksum each), ``tombstones.jsonl`` first when there are any, then
  ``memories.jsonl``.

Adapters in this SDK are otherwise pure functions over bytes; this one reads and writes
directories because both formats are directories. It validates the bundle before reading it,
and checks every listed file's count and checksum before importing an OMP export.
"""
from __future__ import annotations

import base64
import json
import os
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from .._archive import open_bundle
from .._codec import canonical_json, format_timestamp, from_wire, parse_timestamp, to_line
from ..exporter import BundleExporter
from ..format import IMPORT_ORDER, BundlePath, MemKind, MemLimits, MemManifest
from ..hashing import sha256_hex, sha256_hex_str
from ..inmemory import InMemoryStore
from ..interop import ext_key, extract_ext
from ..records import (
    ClaimClass,
    PortableCategory,
    PortableChunk,
    PortableCommunity,
    PortableContext,
    PortableCore,
    PortableEdge,
    PortableEntity,
    PortableEpisode,
    PortableEpisodeLink,
    PortableFact,
    PortableFactLink,
    PortablePreference,
    PortableProcedure,
    PortableResource,
    PortableSecretRef,
)
from ..tombstone import DerivedRefs, Tombstone, TombstoneOp
from ..validator import BundleValidator

__all__ = ["OMPAdapter", "OMPExportReport", "OMPImportReport", "UUID_NAMESPACE", "omp_checksum", "omp_identifier"]

#: The OMP editors' draft this adapter writes.
PROTOCOL_VERSION = "0.6.1"
#: ``body_schema`` prefix: the ``$id`` of every ``Schemas/<kind>.schema.json``.
SCHEMA_BASE = "https://macpaw.github.io/portable-memory/schemas/"
#: Namespace of every name-based UUID this adapter derives (RFC 9562 version 5 of the
#: Portable Memory home page in the URL namespace).
UUID_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "https://macpaw.github.io/portable-memory/")
MEMORIES_FILE = "memories.jsonl"
TOMBSTONES_FILE = "tombstones.jsonl"
MANIFEST_FILE = "manifest.json"
#: The v0.6 layout's integrity file, still read on import.
CHECKSUMS_FILE = "CHECKSUMS"
#: Extension-field prefix (dot-separated, names the defining system).
EXT = "portablememory."
#: The extension field that keeps a record's ``<kind>:<id>``.
EXT_ID = EXT + "id"
#: The ``ext`` key under which a foreign OMP memory keeps its original object on an episode.
EXT_OMP = "omp"
_JSON = "application/json"
#: A kind name read from an OMP export becomes a stream name (``items/<kind>.jsonl``) on
#: export, so only a plain identifier is accepted; anything else is a foreign memory.
_KIND_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")

_RECORD_TYPES: dict[str, type] = {
    MemKind.EPISODE.value: PortableEpisode,
    MemKind.ENTITY.value: PortableEntity,
    MemKind.EDGE.value: PortableEdge,
    MemKind.FACT.value: PortableFact,
    MemKind.FACT_LINK.value: PortableFactLink,
    MemKind.EPISODE_LINK.value: PortableEpisodeLink,
    MemKind.RESOURCE.value: PortableResource,
    MemKind.CHUNK.value: PortableChunk,
    MemKind.CORE.value: PortableCore,
    MemKind.PROCEDURE.value: PortableProcedure,
    MemKind.CONTEXT.value: PortableContext,
    MemKind.COMMUNITY.value: PortableCommunity,
    MemKind.CATEGORY.value: PortableCategory,
    MemKind.PREFERENCE.value: PortablePreference,
    MemKind.SECRET_REF.value: PortableSecretRef,
}

#: RFC-0003 ``claimClass`` → OMP evidence ``relation`` (U-2).
_RELATION = {
    ClaimClass.ASSERTED: "stated",
    ClaimClass.OBSERVED: "observed",
    ClaimClass.INFERRED: "inferred",
    ClaimClass.MERGED: "derived",
}
#: OMP evidence ``relation`` → RFC-0003 ``claimClass``.
_CLAIM = {v: k for k, v in _RELATION.items()}
#: RFC-0003 principal type → OMP contributor ``kind``.
_CONTRIBUTOR_KIND = {"user": "human", "agent": "agent", "model": "agent", "system": "system"}
#: OMP contributor ``kind`` → RFC-0003 principal type.
_PRINCIPAL_TYPE = {"human": "user", "agent": "agent", "system": "system"}
#: Tombstone ``reason`` vocabulary (section 3.3.4; closed, no free text).
_TOMBSTONE_REASONS = frozenset({"user_request", "legal", "retention_expiry", "error"})


@dataclass
class OMPExportReport:
    """What :meth:`OMPAdapter.to_omp` wrote."""
    out_dir: str
    origin: str
    memories: int = 0
    tombstones: int = 0
    counts: dict[str, int] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


@dataclass
class OMPImportReport:
    """What :meth:`OMPAdapter.from_omp` read and wrote."""
    out_dir: str
    origin: str | None = None
    #: ``bundle`` or ``inline`` (v0.6.1), or ``v0.6`` for the layout this adapter wrote before.
    form: str = "bundle"
    protocol_version: str | None = None
    native: dict[str, int] = field(default_factory=dict)   # kind → records decoded back
    foreign: int = 0                                        # memories mapped onto episodes
    passthrough: int = 0
    tombstones: int = 0
    warnings: list[str] = field(default_factory=list)


# ── ``.mem`` → OMP ───────────────────────────────────────────────────────────────────────

class OMPAdapter:
    """Two-way mapping between ``.mem`` bundles and OMP v0.6.1 exports."""

    @staticmethod
    def to_omp(
        bundle_dir: str | os.PathLike,
        out_dir: str | os.PathLike,
        *,
        origin: str | None = None,
        exported_at: datetime | None = None,
    ) -> OMPExportReport:
        """Write the bundle at ``bundle_dir`` — a bundle folder, or a ZIP archive of one — as
        an OMP export (bundle form) under ``out_dir``.

        ``origin`` names the exporting store, OMP's half of a memory's global key: pass the
        store's own ``store:<uuid>``. Without one, it is derived from the bundle's generator
        (:func:`derived_origin`) and the report carries a warning. ``exported_at`` defaults to
        the bundle's own ``createdAt``, so the same bundle always gives the same export.
        """
        with open_bundle(bundle_dir) as folder:
            return OMPAdapter._to_omp(folder, out_dir, origin=origin, exported_at=exported_at)

    @staticmethod
    def _to_omp(
        bundle_dir: str,
        out_dir: str | os.PathLike,
        *,
        origin: str | None,
        exported_at: datetime | None,
    ) -> OMPExportReport:
        root = os.fspath(bundle_dir)
        result = BundleValidator().validate(root)
        if not result.ok or result.manifest is None:
            raise ValueError("bundle fails validation: " + "; ".join(result.issues))
        manifest = result.manifest
        warnings: list[str] = []
        if not origin:
            origin = derived_origin(manifest.generator)
            warnings.append(f'origin was derived from the generator name "{manifest.generator}"; '
                            "pass the store's own origin so two stores of one product do not collide")
        stamp = format_timestamp(exported_at or manifest.created_at)

        memories, tombstones, counts = OMPAdapter._memory_objects(root, manifest=manifest, origin=origin)
        out = os.fspath(out_dir)
        os.makedirs(out, exist_ok=True)
        files: list[dict[str, Any]] = []
        # Tombstones first, so a receiver that applies files in order never restores a memory.
        if tombstones:
            files.append(_write_records(out, TOMBSTONES_FILE, "tombstones", tombstones))
        files.append(_write_records(out, MEMORIES_FILE, "memories", memories))

        omp_manifest: dict[str, Any] = {
            "protocol_version": PROTOCOL_VERSION,
            "origin": origin,
            "origin_name": manifest.generator,
            "exported_at": stamp,
            "profiles": ["minimal"],
            "selection": "snapshot" if manifest.export_mode.value == "full" else "selection",
            "intent": "copy",
            "media_types": sorted({m["media_type"] for m in memories}),
            "files": files,
            EXT + "format": manifest.format,
            EXT + "generator": manifest.generator,
            EXT + "conformance_level": manifest.conformance_level.value,
            EXT + "counts": dict(sorted(counts.items())),
            EXT + "body_schema_base": SCHEMA_BASE,
        }
        if manifest.spec_url:
            omp_manifest[EXT + "spec_url"] = manifest.spec_url
        if manifest.bundle_digest:
            omp_manifest[EXT + "bundle_digest"] = manifest.bundle_digest
        if manifest.since is not None:
            omp_manifest[EXT + "since"] = format_timestamp(manifest.since)
        _write(out, MANIFEST_FILE, (json.dumps(omp_manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8"))
        return OMPExportReport(
            out_dir=out,
            origin=origin,
            memories=len(memories),
            tombstones=len(tombstones),
            counts=counts,
            warnings=warnings,
        )

    @staticmethod
    def memory_objects(
        bundle_dir: str | os.PathLike,
        *,
        manifest: MemManifest | None = None,
        origin: str | None = None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, int]]:
        """The OMP memory objects of a bundle (kinds in import order, each in bundle line
        order), its tombstone records (in bundle order) and a count per kind. Pure apart from
        reading the bundle's files; the bundle — a folder, or a ZIP archive of one — is assumed
        valid (see :meth:`to_omp`)."""
        with open_bundle(bundle_dir) as folder:
            return OMPAdapter._memory_objects(folder, manifest=manifest, origin=origin)

    @staticmethod
    def _memory_objects(
        bundle_dir: str,
        *,
        manifest: MemManifest | None,
        origin: str | None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, int]]:
        root = os.fspath(bundle_dir)
        if manifest is None:
            with open(os.path.join(root, "manifest.json"), "rb") as fh:
                manifest = from_wire(MemManifest, json.loads(fh.read()))
        origin = origin or derived_origin(manifest.generator)
        fallback = format_timestamp(manifest.created_at)
        counts: dict[str, int] = {}
        memories: list[dict[str, Any]] = []

        bundle_tombstones = [from_wire(Tombstone, json.loads(line)) for line in _lines(os.path.join(root, "audit", "tombstones.jsonl"))]
        tombstones = [_foreign_tombstone(t, origin) or _tombstone_record(t) for t in bundle_tombstones]
        if bundle_tombstones:
            counts["tombstone"] = len(bundle_tombstones)

        # Decode every native kind once; the cross-record indexes need the whole set.
        records: list[tuple[str, Any, str, str]] = []   # kind, record, bundle line, key
        for kind in IMPORT_ORDER:
            cls = _RECORD_TYPES[kind.value]
            for line in _lines(os.path.join(root, "items", f"{kind.value}.jsonl")):
                rec = from_wire(cls, json.loads(line))
                records.append((kind.value, rec, line, ext_key(rec, to_line(rec))))
        index = _Index(records)

        for kind, rec, line, key in records:
            restored = _restored_foreign(kind, line, origin)
            memories.append(restored if restored is not None else _memory_object(kind, rec, line, key, fallback, index))
            counts[kind] = counts.get(kind, 0) + 1

        # Foreign kinds (passthrough streams) travel as opaque JSON memories.
        known = {f"{k.value}.jsonl" for k in MemKind}
        items_dir = os.path.join(root, "items")
        for name in sorted(_listdir(items_dir)):
            if not name.endswith(".jsonl") or name in known:
                continue
            kind = name[: -len(".jsonl")]
            for line in _lines(os.path.join(items_dir, name)):
                memories.append(_passthrough_object(kind, line, fallback))
                counts[kind] = counts.get(kind, 0) + 1
        return _finish(memories), tombstones, counts

    # ── OMP → ``.mem`` ───────────────────────────────────────────────────────────────────

    @staticmethod
    def from_omp(
        omp_path: str | os.PathLike,
        out_bundle: str | os.PathLike,
        *,
        generator: str | None = None,
    ) -> OMPImportReport:
        """Read the OMP export at ``omp_path`` and write it as the ``.mem`` bundle
        ``out_bundle``. ``omp_path`` is a bundle directory, an inline export (one JSON file),
        or a directory in the v0.6 layout. Memories with a Portable Memory ``body_schema``
        come back as their native records; everything else becomes an episode; tombstones
        apply first, and a memory they cover is not imported."""
        export = _read_export(os.fspath(omp_path))
        manifest = export.manifest
        origin = manifest.get("origin") if isinstance(manifest.get("origin"), str) else None
        version = manifest.get("protocol_version")
        store = _FullStore(generator)
        report = OMPImportReport(out_dir=os.fspath(out_bundle), origin=origin, form=export.form,
                                 protocol_version=version if isinstance(version, str) else None)

        # 1. Tombstones first (section 3.3.4).
        covered: set[tuple[str | None, str, str | None]] = set()
        for record in export.tombstones:
            if not isinstance(record.get("identifier"), str) or not record["identifier"]:
                report.warnings.append("tombstone without a string identifier skipped")
                continue
            store.apply_tombstone(_tombstone_from_record(record, origin))
            rev = record.get("rev") if isinstance(record.get("rev"), str) and record["rev"] else None
            covered.add((_origin_of(record, origin), record["identifier"], rev))
            report.tombstones += 1
        gone = store.tombstoned_target_ids()

        # 2. Records: native when the body says so, otherwise an episode.
        for obj in export.memories:
            if not isinstance(obj.get("identifier"), str) or not isinstance(obj.get("body"), str):
                report.warnings.append("memory without a string identifier or body skipped")
                continue
            kind = _native_kind(obj)
            if kind is not None and kind in _RECORD_TYPES:
                rec = _decode_native(kind, obj["body"])
                if rec is not None:
                    if getattr(rec, "id", None) in gone:
                        continue
                    _write_native(store, kind, rec, obj["body"])
                    report.native[kind] = report.native.get(kind, 0) + 1
                    continue
                report.warnings.append(f"{obj['identifier']}: body does not decode as {kind}; kept as an episode")
            elif kind is not None:
                # ``_native_kind`` already limits the name to a plain identifier; the path
                # check is the second lock on the door before the name becomes a file.
                if not BundlePath.is_safe(f"items/{kind}.jsonl"):
                    report.warnings.append(f"{obj['identifier']}: unsafe kind name {kind!r} skipped")
                    continue
                store.store_passthrough(kind, store.passthrough.get(kind, []) + [obj["body"]])
                report.passthrough += 1
                continue
            key = (_origin_of(obj, origin), obj["identifier"])
            rev = obj.get("rev") if isinstance(obj.get("rev"), str) and obj["rev"] else None
            if (*key, None) in covered or (rev is not None and (*key, rev) in covered):
                continue
            episode, ext = _episode_from_object(obj, origin, manifest)
            if episode.id in gone:
                continue
            store.import_episode(episode, ext)
            report.foreign += 1

        BundleExporter().export(store, out_bundle)
        return report


def derived_origin(generator: str) -> str:
    """``store:<uuid>`` derived from a bundle's generator, for a caller that names no store.
    Two stores of the same product get the same value, which section 4.1 forbids, so a
    caller with a real store id should pass that instead."""
    return f"store:{uuid.uuid5(UUID_NAMESPACE, 'origin:' + generator)}"


def omp_identifier(name: str) -> str:
    """The OMP ``identifier`` for a Portable Memory name such as ``fact:fact_1``: the name
    itself when it already is a lowercase UUID, else its version 5 UUID in
    :data:`UUID_NAMESPACE`. The same name always gives the same identifier."""
    return name if _is_lowercase_uuid(name) else str(uuid.uuid5(UUID_NAMESPACE, name))


def _is_lowercase_uuid(text: str) -> bool:
    try:
        return str(uuid.UUID(text)) == text
    except ValueError:
        return False


# ── Memory objects ───────────────────────────────────────────────────────────────────────

class _Index:
    """Cross-record facts an OMP reader wants as typed edges: which record supersedes
    which, and the fact / episode links, keyed so the memory that carries the edge finds
    them in one lookup."""

    def __init__(self, records: list[tuple[str, Any, str, str]]) -> None:
        self.supersedes: dict[tuple[str, str], list[str]] = {}
        self.fact_links: dict[str, list[dict[str, str]]] = {}
        self.episode_links: dict[str, list[dict[str, str]]] = {}
        for kind, rec, _line, _key in records:
            newer = getattr(rec, "superseded_by", None)
            if newer:
                self.supersedes.setdefault((kind, newer), []).append(rec.id)
            if kind == MemKind.FACT_LINK.value:
                if rec.link_type == "evidence_of":
                    # src is evidence of dst → dst derives from src.
                    self.fact_links.setdefault(rec.dst_fact_id, []).append(
                        {"target": _ident("fact", rec.src_fact_id), "rel": "derived_from"})
                else:
                    self.fact_links.setdefault(rec.src_fact_id, []).append(
                        {"target": _ident("fact", rec.dst_fact_id), "rel": EXT + rec.link_type})
            elif kind == MemKind.EPISODE_LINK.value:
                self.episode_links.setdefault(rec.src_episode_id, []).append(
                    {"target": _ident("episode", rec.dst_episode_id), "rel": "relates_to"})


def _memory_object(kind: str, rec: Any, line: str, key: str, fallback: str, index: _Index) -> dict[str, Any]:
    """One Portable Memory record as an OMP memory object, its identifier and link targets
    still ``<kind>:<key>`` until :func:`_finish` turns them into UUIDs."""
    m: dict[str, Any] = {
        "identifier": _ident(kind, key),
        "protocol_version": PROTOCOL_VERSION,
        "path": f"items/{kind}/{key}.json",
        "media_type": _JSON,
        "body_schema": f"{SCHEMA_BASE}{kind}.schema.json",
        "tags": ["portable-memory", f"kind:{kind}"],
    }
    title = _title(kind, rec)
    if title:
        m["title"] = title

    created, valid_from, valid_until, updated = _timestamps(kind, rec)
    m["created_at"] = format_timestamp(created) if created else fallback
    if valid_from:
        m["valid_from"] = format_timestamp(valid_from)
    if valid_until:
        m["valid_until"] = format_timestamp(valid_until)
    if updated and updated != created:
        m["updated_at"] = format_timestamp(updated)

    m["tags"].extend(_extra_tags(kind, rec))
    claim = getattr(rec, "claim_class", None)
    if claim:
        m["tags"].append(f"claim:{claim}")

    provenance = _provenance(rec, m["created_at"])
    if provenance:
        m["provenance"] = provenance
    links = (_links(kind, rec, key, index) or []) + (_evidence(kind, rec) or [])
    if links:
        m["links"] = links

    m["body"] = line
    return m


def _ident(kind: str, key: str) -> str:
    return f"{kind}:{key}"


def _title(kind: str, rec: Any) -> str | None:
    t: str | None
    if kind == "episode":
        t = rec.summary or rec.details.split("\n", 1)[0]
    elif kind == "entity":
        t = rec.canonical_name
    elif kind == "edge":
        t = f"{rec.src_entity_id} {rec.edge_type} {rec.dst_entity_id}"
    elif kind == "fact":
        t = rec.text or f"{rec.subject} {rec.predicate} {rec.obj}"
    elif kind == "factLink":
        t = f"{rec.src_fact_id} {rec.link_type} {rec.dst_fact_id}"
    elif kind == "episodeLink":
        t = f"{rec.src_episode_id} {rec.link_type} {rec.dst_episode_id}"
    elif kind == "resource":
        t = rec.title
    elif kind == "chunk":
        t = f"{rec.resource_id} #{rec.position}"
    elif kind == "core":
        t = rec.id
    elif kind == "procedure":
        t = rec.name
    elif kind in ("context", "community"):
        t = rec.label
    elif kind == "category":
        t = rec.name
    elif kind == "preference":
        t = rec.key
    elif kind == "secretRef":
        t = rec.label
    else:
        t = None
    t = (t or "").strip().replace("\n", " ")
    return t[:120] or None


def _timestamps(kind: str, rec: Any) -> tuple[datetime | None, datetime | None, datetime | None, datetime | None]:
    """(created_at, valid_from, valid_until, updated_at) for a record, as the OMP fields
    mean them: when the system recorded it, when the claim became true, when it stops."""
    if kind == "episode":
        return rec.ingestion_time, rec.event_time, rec.expiration_date, None
    if kind == "entity":
        return rec.updated_at, None, None, None
    if kind in ("edge", "fact"):
        created = rec.ingestion_time if kind == "edge" else rec.created_at
        return created, rec.t_valid_from, rec.t_valid_to, None
    if kind in ("factLink", "context", "secretRef"):
        return rec.created_at, None, None, None
    if kind == "resource":
        return rec.created, None, None, rec.modified
    return None, None, None, None


def _extra_tags(kind: str, rec: Any) -> list[str]:
    tags: list[str] = []
    if kind == "episode":
        tags.append(f"source:{rec.source_type}")
        tags.extend(c for c in rec.categories if c)
        tags.append(f"sensitivity:{rec.sensitivity}")
        if rec.context_id:
            tags.append(f"context:{rec.context_id}")
    elif kind == "entity":
        tags.append(f"type:{rec.entity_type}")
        tags.append(f"sensitivity:{rec.sensitivity}")
    elif kind == "edge":
        tags.append(f"edge:{rec.edge_type}")
    elif kind in ("factLink", "episodeLink"):
        tags.append(f"link:{rec.link_type}")
    elif kind in ("chunk", "secretRef"):
        tags.append(f"sensitivity:{rec.sensitivity}")
    return tags


def _provenance(rec: Any, at: str) -> list[dict[str, str]] | None:
    """RFC-0003 ``assertedBy`` / ``claimClass`` → one OMP contributor (v0.6 §3.1.1)."""
    asserted_by = getattr(rec, "asserted_by", None)
    if not asserted_by:
        return None
    ptype, _, rest = asserted_by.partition(":")
    entry: dict[str, str] = {
        "id": asserted_by,
        "kind": _CONTRIBUTOR_KIND.get(ptype, "system"),
        "contribution": "imported" if getattr(rec, "claim_class", None) == ClaimClass.IMPORTED else "authored",
    }
    if ptype == "model" and rest:
        entry["name"] = rest
    entry["at"] = at
    return [entry]


def _evidence(kind: str, rec: Any) -> list[dict[str, str]] | None:
    """What a fact or an edge rests on: a ``supported_by`` link per evidence episode, with
    the ``claimClass`` relation as ``portablememory.relation``."""
    refs: list[str] = []
    if kind == "fact":
        refs = [rec.episode_id]
    elif kind == "edge":
        refs = list(rec.evidence_episode_ids)
    if not refs:
        return None
    relation = _RELATION.get(getattr(rec, "claim_class", None) or "", "derived")
    return [{"rel": "supported_by", "target": _ident("episode", r), EXT + "relation": relation} for r in refs]


def _links(kind: str, rec: Any, key: str, index: _Index) -> list[dict[str, Any]] | None:
    links: list[dict[str, Any]] = []
    for older in index.supersedes.get((kind, key), []):
        links.append({"target": _ident(kind, older), "rel": "supersedes"})
    for merged in getattr(rec, "merged_from", None) or []:
        links.append({"target": _ident(kind, merged), "rel": "derived_from"})
    if kind == "episode":
        if rec.context_id:
            links.append({"target": _ident("context", rec.context_id), "rel": EXT + "in_context"})
        links.extend(index.episode_links.get(rec.id, []))
    elif kind == "edge":
        links.append({"target": _ident("entity", rec.src_entity_id), "rel": "relates_to"})
        links.append({"target": _ident("entity", rec.dst_entity_id), "rel": "relates_to"})
    elif kind == "fact":
        links.extend(index.fact_links.get(rec.id, []))
    elif kind == "chunk":
        links.append({"target": _ident("resource", rec.resource_id), "rel": "derived_from"})
    elif kind == "context" and rec.parent_id:
        links.append({"target": _ident("context", rec.parent_id), "rel": EXT + "child_of"})
    elif kind == "community":
        links.extend({"target": _ident("entity", e), "rel": "relates_to"} for e in rec.member_entity_ids)
    return links or None


def _passthrough_object(kind: str, line: str, fallback: str) -> dict[str, Any]:
    """A record of a kind this SDK does not model: opaque JSON, identity from its ``id``
    when it has one, else from its bytes."""
    try:
        obj = json.loads(line)
    except ValueError:
        obj = None
    rid = obj.get("id") if isinstance(obj, dict) and isinstance(obj.get("id"), str) and obj.get("id") else None
    key = rid or sha256_hex_str(line)
    m: dict[str, Any] = {
        "identifier": _ident(kind, key),
        "protocol_version": PROTOCOL_VERSION,
        "path": f"items/{kind}/{key}.json",
        "media_type": _JSON,
        "tags": ["portable-memory", f"kind:{kind}", "passthrough"],
        "created_at": fallback,
        "body": line,
    }
    return m


def _restored_foreign(kind: str, line: str, origin: str) -> dict[str, Any] | None:
    """An episode that came in through :meth:`OMPAdapter.from_omp` carries its original
    OMP object under ``ext.omp``; it goes back out as that object (same ``origin``,
    ``identifier`` and ``rev``), with the body it has now."""
    if kind != "episode":
        return None
    obj = json.loads(line)
    kept = obj.get(EXT_OMP)
    if not isinstance(kept, dict) or not isinstance(kept.get("identifier"), str):
        return None
    m = dict(kept)
    m["body"] = obj.get("details", "")
    if m.get("origin") == origin:
        del m["origin"]
    m[_FOREIGN] = True
    return m


#: Marks a restored foreign memory for :func:`_finish`; never written.
_FOREIGN = "\0foreign"


def _finish(memories: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Give every memory its v0.6.1 identity: a UUID ``identifier`` (the Portable Memory name
    kept in ``portablememory.id``), link targets that name the same UUIDs, a ``checksum``
    and a ``rev``.

    A restored foreign memory keeps its own ``identifier``, ``checksum`` and ``rev`` when its
    identifier already is a UUID; one imported from a v0.6 export gets a UUID now (and a
    ``rev`` if it has none), its ``evidence`` becomes ``supported_by`` links, and only
    targets inside the export are rewritten. A native memory's link to a record outside
    the export says ``dangling``."""
    exported = {m["identifier"] for m in memories}
    out: list[dict[str, Any]] = []
    for m in memories:
        foreign = bool(m.pop(_FOREIGN, False))
        old = m["identifier"]
        m["identifier"] = omp_identifier(old)
        if m["identifier"] != old:
            m[EXT_ID] = old

        links = list(m["links"]) if isinstance(m.get("links"), list) else []
        for entry in m.pop("evidence", None) or []:
            if not isinstance(entry, dict) or not isinstance(entry.get("ref"), str):
                continue
            link = {"rel": "supported_by", "target": entry["ref"]}
            for key, value in entry.items():
                if key != "ref":
                    link[key if key == "dangling" else EXT + key] = value
            links.append(link)
        for link in links:
            target = link.get("target") if isinstance(link, dict) else None
            if not isinstance(target, str):
                continue
            mapped = omp_identifier(target)
            if target in exported:
                if mapped != target:
                    link["target"], link["type"] = mapped, "memory"
            elif not foreign and ":" in target and target.partition(":")[0] in _RECORD_TYPES:
                link["target"], link["type"], link["dangling"] = mapped, "memory", True
        if links:
            m["links"] = links

        # A foreign memory's checksum is its exporter's claim: kept as it came, recomputed
        # only when the identifier it covers changed, never added.
        if not foreign or (m["identifier"] != old and "checksum" in m):
            m["checksum"] = omp_checksum(m)
        if not isinstance(m.get("rev"), str) or not m["rev"]:
            checksum = m["checksum"] if isinstance(m.get("checksum"), str) else omp_checksum(m)
            m["rev"] = checksum.rpartition(":")[2][:16]
        out.append(m)
    return out


def _tombstone_record(t: Tombstone) -> dict[str, Any]:
    """A Portable Memory tombstone as an OMP tombstone record (section 3.3.4): the target's
    identity, when it was forgotten and by whom. Nothing that restates content."""
    name = _ident(t.target_kind, t.target_id)
    when = format_timestamp(t.deleted_at)
    r: dict[str, Any] = {
        "identifier": omp_identifier(name),
        EXT_ID: name,
        "forgotten_at": when,
        "provenance": [_forgetter(t.actor, when)],
        EXT + "tombstone_id": t.id,
        EXT + "op": t.op.value,
    }
    _put_reason(r, t.reason)
    derived = {k: v for k, v in _wire(t.derived).items() if v}
    if derived:
        r[EXT + "derived"] = derived
    return r


def _foreign_tombstone(t: Tombstone, export_origin: str) -> dict[str, Any] | None:
    """Another system's tombstone, restored under the identifier, origin and revision that
    system gave it (see :func:`_pack_tombstone`). ``None`` for a native tombstone."""
    packed = _unpack_tombstone(t.id)
    if packed is None:
        return None
    r = {k: packed[k] for k in _PACKED if k in packed}
    if r.get("origin") == export_origin:
        del r["origin"]
    _put_reason(r, t.reason)
    return r


def _forgetter(actor: str, when: str) -> dict[str, str]:
    actor_type = actor.partition(":")[0] if ":" in actor else ("user" if actor in ("user", "owner") else "system")
    return {"id": actor, "kind": _CONTRIBUTOR_KIND.get(actor_type, "system"), "contribution": "forgot", "at": when}


def _put_reason(record: dict[str, Any], reason: str | None) -> None:
    if reason in _TOMBSTONE_REASONS:
        record["reason"] = reason
    elif reason:
        record[EXT + "reason"] = reason


#: What a foreign tombstone keeps through a ``.mem`` bundle, exactly as it came.
_PACKED = ("identifier", "origin", "rev", "checksum", "forgotten_at", "provenance")
_PACK_MARKER = "omp1."


def _pack_tombstone(record: dict[str, Any], origin: str | None) -> str:
    """A Portable Memory tombstone names its target by a local id and has no field for
    foreign data, so the identifier another system knows the memory by would be lost, and a
    tombstone naming something nobody else has seen stops nothing there. The fields that
    must survive travel in the tombstone's own ``id``: ``omp1.`` and the base64url (no
    padding) of their canonical JSON."""
    payload = {k: record[k] for k in _PACKED if k in record and k != "origin"}
    if origin:
        payload["origin"] = origin
    data = base64.urlsafe_b64encode(canonical_json(payload).encode("utf-8")).rstrip(b"=")
    return _PACK_MARKER + data.decode("ascii")


def _unpack_tombstone(tid: str) -> dict[str, Any] | None:
    if not tid.startswith(_PACK_MARKER):
        return None
    text = tid[len(_PACK_MARKER):]
    try:
        payload = json.loads(base64.urlsafe_b64decode(text + "=" * (-len(text) % 4)))
    except ValueError:
        return None
    if not isinstance(payload, dict) or not isinstance(payload.get("identifier"), str):
        return None
    return payload


def omp_checksum(memory: dict[str, Any]) -> str:
    """The section 1.2 integrity hash: the UTF-8 bytes of ``identifier``, ``version`` (when
    present: a string as it is, a number in its shortest round-trip form), ``created_at``,
    ``updated_at`` (when present) and ``media_type``, each followed by ``0x0A``, then the
    body bytes; ``sha256:<hex>``."""
    parts = [memory["identifier"]]
    if "version" in memory:
        version = memory["version"]
        parts.append(version if isinstance(version, str) else canonical_json(version))
    parts.append(memory["created_at"])
    if "updated_at" in memory:
        parts.append(memory["updated_at"])
    parts.append(memory["media_type"])
    data = b"".join(p.encode("utf-8") + b"\n" for p in parts) + str(memory.get("body", "")).encode("utf-8")
    return "sha256:" + sha256_hex(data)


# ── OMP → records ────────────────────────────────────────────────────────────────────────

def _native_kind(obj: dict[str, Any]) -> str | None:
    """The Portable Memory kind a memory declares — by ``body_schema`` first, by the
    ``kind:<kind>`` tag otherwise — or ``None`` for a foreign memory. The name is untrusted
    input that later names a file, so it must be a plain identifier (``_KIND_RE``)."""
    kind: str | None = None
    schema = obj.get("body_schema")
    if isinstance(schema, str) and schema.startswith(SCHEMA_BASE) and schema.endswith(".schema.json"):
        kind = schema[len(SCHEMA_BASE): -len(".schema.json")]
    else:
        tags = obj.get("tags")
        if isinstance(tags, list) and "portable-memory" in tags and obj.get("media_type") == _JSON:
            kind = next((tag[len("kind:"):] for tag in tags if isinstance(tag, str) and tag.startswith("kind:")), None)
    if kind is not None and _KIND_RE.fullmatch(kind):
        return kind
    return None


def _decode_native(kind: str, body: str) -> Any | None:
    try:
        data = json.loads(body)
        if not isinstance(data, dict):
            return None
        return from_wire(_RECORD_TYPES[kind], data)
    except (TypeError, ValueError):
        return None


def _write_native(store: "_FullStore", kind: str, rec: Any, body: str) -> None:
    """Hand a decoded record to the store the way :class:`BundleImporter` does: the
    record, then the foreign remainder of its body as ``ext`` (RFC-0002)."""
    cls = _RECORD_TYPES[kind]
    ext = extract_ext(cls, body)
    if kind == MemKind.EPISODE.value:
        store.import_episode(rec, ext)
        return
    store.writer(kind)(rec)
    if ext is not None:
        store.import_ext(kind, ext_key(rec, to_line(rec)), ext)


def _local_id(origin: str | None, identifier: str) -> str:
    """The episode id for a foreign memory: deterministic in its global key, so the same
    memory imported twice merges (I-8 asks the receiver to keep the mapping; ``metadata``
    keeps it)."""
    return "omp_" + sha256_hex_str(f"{origin or ''}\n{identifier}")[:24]


def _episode_from_object(obj: dict[str, Any], origin: str | None, manifest: dict[str, Any]) -> tuple[PortableEpisode, str]:
    """A foreign OMP memory as a Portable Memory episode plus the ``ext`` that keeps the
    whole object (minus the body, which is ``details``) for a faithful re-export."""
    identifier: str = obj["identifier"]
    body: str = obj["body"]
    mem_origin = obj.get("origin") if isinstance(obj.get("origin"), str) else origin
    created = _ts(obj.get("created_at")) or _ts(manifest.get("exported_at")) or datetime.fromtimestamp(0, tz=timezone.utc)
    valid_from = _ts(obj.get("valid_from"))
    valid_until = _ts(obj.get("valid_until"))
    updated = _ts(obj.get("updated_at"))
    title = obj.get("title") if isinstance(obj.get("title"), str) else None
    tags = [t for t in obj.get("tags", []) if isinstance(t, str)] if isinstance(obj.get("tags"), list) else []

    claim, asserted_by, merged_from = _claim_of(obj, mem_origin)
    meta: dict[str, str] = {"omp_identifier": identifier}
    for key, value in (
        ("omp_origin", mem_origin),
        ("omp_path", obj.get("path")),
        ("omp_media_type", obj.get("media_type")),
        ("omp_protocol_version", obj.get("protocol_version")),
        ("omp_rev", obj.get("rev")),
        ("omp_checksum", obj.get("checksum")),
        ("omp_exported_at", manifest.get("exported_at")),
    ):
        if isinstance(value, str) and value:
            meta[key] = value
    version = obj.get("version")
    if version is not None:
        meta["omp_version"] = version if isinstance(version, str) else canonical_json(version)

    first_line = body.split("\n", 1)[0]
    episode = PortableEpisode(
        id=_local_id(mem_origin, identifier),
        event_time=valid_from or created,
        mention_time=updated or created,
        ingestion_time=created,
        source_type="note",
        source_id=identifier,
        actors=[],
        summary=(title or first_line)[:120],
        details=body,
        sensitivity="low",
        metadata=meta,
        categories=tags,
        importance=0.5,
        confidence=0.7,
        lifecycle_state="HOT",
        extraction_state="done",
        access_count=0,
        pinned=False,
        vault_refs=[],
        expiration_date=valid_until,
        claim_class=claim,
        asserted_by=asserted_by,
        merged_from=merged_from,
    )
    kept = {k: v for k, v in obj.items() if k != "body"}
    if mem_origin and "origin" not in kept:
        kept["origin"] = mem_origin
    return episode, canonical_json({EXT_OMP: kept})


def _claim_of(obj: dict[str, Any], origin: str | None) -> tuple[str | None, str | None, list[str] | None]:
    """RFC-0003 provenance from an OMP memory: the relation of its ``supported_by`` links
    (``portablememory.relation``, or a v0.6 evidence ``relation``) picks the class,
    the contributor list names who stands behind it; without either, the authorship is
    unknown (section 3.1) and the fields stay unset."""
    contributors = [p for p in obj.get("provenance", []) if isinstance(p, dict)] if isinstance(obj.get("provenance"), list) else []
    evidence = [e for e in obj.get("evidence", []) if isinstance(e, dict)] if isinstance(obj.get("evidence"), list) else []
    links = [l for l in obj.get("links", []) if isinstance(l, dict)] if isinstance(obj.get("links"), list) else []
    relations = [e.get("relation") for e in evidence]
    relations += [l.get(EXT + "relation", l.get("relation")) for l in links if l.get("rel") == "supported_by"]

    claim = next((_CLAIM[r] for r in relations if r in _CLAIM), None)
    if claim is None and any(l.get("rel") == "derived_from" for l in links):
        claim = ClaimClass.MERGED
    humans = [p for p in contributors if p.get("kind") == "human"]
    if claim is None:
        if any(p.get("contribution") == "imported" for p in contributors):
            claim = ClaimClass.IMPORTED
        elif humans:
            claim = ClaimClass.ASSERTED
        elif contributors:
            claim = ClaimClass.IMPORTED   # an agent or system wrote it and nothing says from what

    principal = None
    standing = humans[0] if claim == ClaimClass.ASSERTED and humans else (contributors[0] if contributors else None)
    if standing is not None and isinstance(standing.get("id"), str) and standing["id"]:
        pid = standing["id"]
        ptype = pid.partition(":")[0]
        if ":" not in pid or ptype not in _CONTRIBUTOR_KIND:
            pid = f"{_PRINCIPAL_TYPE.get(str(standing.get('kind')), 'system')}:{pid}"
        principal = pid

    merged = [
        _local_id(l.get("origin") if isinstance(l.get("origin"), str) else origin, l["target"])
        for l in links
        if l.get("rel") == "derived_from" and isinstance(l.get("target"), str)
    ] if claim == ClaimClass.MERGED else []
    return claim, principal, (merged or None)


def _origin_of(obj: dict[str, Any], default: str | None) -> str | None:
    """The origin a memory or tombstone names for itself, else the export's."""
    own = obj.get("origin")
    return own if isinstance(own, str) and own else default


def _native_name(record: dict[str, Any]) -> tuple[str, str] | None:
    """``(kind, id)`` when a tombstone covers a Portable Memory record: by
    ``portablememory.id``, or by a v0.6 ``<kind>:<id>`` identifier."""
    name = record.get(EXT_ID)
    if not isinstance(name, str):
        name = record.get("identifier")
        if not isinstance(name, str) or _is_lowercase_uuid(name):
            return None
    kind, sep, rest = name.partition(":")
    return (kind, rest) if sep and rest and kind in _RECORD_TYPES else None


def _tombstone_from_record(record: dict[str, Any], origin: str | None) -> Tombstone:
    """An OMP tombstone (a v0.6.1 record, or a v0.6 object flagged ``tombstone: true``) as
    a Portable Memory tombstone. One for a foreign memory targets the episode that memory
    becomes; one that names a ``rev`` targets that revision only, so it never deletes
    another revision of the same memory."""
    identifier: str = record["identifier"]
    when = _ts(record.get("forgotten_at")) or _ts(record.get("created_at")) or datetime.fromtimestamp(0, tz=timezone.utc)
    contributors = [p for p in record.get("provenance", []) if isinstance(p, dict)] if isinstance(record.get("provenance"), list) else []
    actor = next((p["id"] for p in contributors if isinstance(p.get("id"), str) and p["id"]), "omp")
    op_raw = record.get(EXT + "op")
    try:
        op = TombstoneOp(op_raw) if isinstance(op_raw, str) else TombstoneOp.DELETE
    except ValueError:
        op = TombstoneOp.DELETE
    reason = record.get("reason") if isinstance(record.get("reason"), str) else None
    if reason is None and isinstance(record.get(EXT + "reason"), str):
        reason = record[EXT + "reason"]
    derived = DerivedRefs()
    kept = record.get(EXT + "derived")
    if isinstance(kept, dict):
        try:
            derived = from_wire(DerivedRefs, kept)
        except (TypeError, ValueError):
            pass

    native = _native_name(record)
    if native is not None:
        target_kind, target_id = native
        tid = record.get(EXT + "tombstone_id")
        if not isinstance(tid, str) or not tid:
            tid = "omp_ts_" + sha256_hex_str(f"{origin or ''}\n{identifier}\n{format_timestamp(when)}")[:16]
    else:
        own_origin = _origin_of(record, origin)
        rev = record.get("rev") if isinstance(record.get("rev"), str) and record["rev"] else None
        target_kind = MemKind.EPISODE.value
        target_id = _local_id(own_origin, identifier if rev is None else f"{identifier}\n{rev}")
        tid = _pack_tombstone(record, own_origin)
    return Tombstone(id=tid, op=op, target_kind=target_kind, target_id=target_id,
                     deleted_at=when, actor=actor, derived=derived, reason=reason)


# ── A store for every kind ───────────────────────────────────────────────────────────────

class _FullStore(InMemoryStore):
    """:class:`InMemoryStore` plus every kind the format has, so an OMP export that carries
    facts, preferences or procedures comes back as a complete bundle."""

    def __init__(self, generator: str | None = None) -> None:
        super().__init__(generator=generator)
        self.facts: dict[str, PortableFact] = {}
        self.fact_links: list[PortableFactLink] = []
        self.episode_links: list[PortableEpisodeLink] = []
        self.resources: dict[str, PortableResource] = {}
        self.chunks: dict[str, PortableChunk] = {}
        self.core_blocks: dict[str, PortableCore] = {}
        self.procedures: dict[str, PortableProcedure] = {}
        self.contexts: dict[str, PortableContext] = {}
        self.communities: dict[str, PortableCommunity] = {}
        self.categories: dict[str, PortableCategory] = {}
        self.preferences: dict[str, PortablePreference] = {}
        self.secret_refs: dict[str, PortableSecretRef] = {}

    def writer(self, kind: str):
        return {
            "entity": self.import_entity, "edge": self.import_edge, "fact": self.import_fact,
            "factLink": self.import_fact_link, "episodeLink": self.import_episode_link,
            "resource": self.import_resource, "chunk": self.import_chunk, "core": self.import_core_block,
            "procedure": self.import_procedure, "context": self.import_context, "community": self.import_community,
            "category": self.import_category, "preference": self.import_preference, "secretRef": self.import_secret_ref,
        }[kind]

    # readers
    def export_facts(self): return [self.facts[k] for k in sorted(self.facts)]
    def export_fact_links(self): return list(self.fact_links)
    def export_episode_links(self): return list(self.episode_links)
    def export_resources(self): return [self.resources[k] for k in sorted(self.resources)]
    def export_chunks(self): return [self.chunks[k] for k in sorted(self.chunks)]
    def export_core_blocks(self): return [self.core_blocks[k] for k in sorted(self.core_blocks)]
    def export_procedures(self): return [self.procedures[k] for k in sorted(self.procedures)]
    def export_contexts(self): return [self.contexts[k] for k in sorted(self.contexts)]
    def export_communities(self): return [self.communities[k] for k in sorted(self.communities)]
    def export_categories(self): return [self.categories[k] for k in sorted(self.categories)]
    def export_preferences(self): return [self.preferences[k] for k in sorted(self.preferences)]
    def export_secret_refs(self): return [self.secret_refs[k] for k in sorted(self.secret_refs)]

    # writers
    def import_fact(self, f): self.facts[f.id] = f
    def import_fact_link(self, l):
        if l not in self.fact_links: self.fact_links.append(l)
    def import_episode_link(self, l):
        if l not in self.episode_links: self.episode_links.append(l)
    def import_resource(self, r): self.resources[r.id] = r
    def import_chunk(self, c): self.chunks[c.id] = c
    def import_core_block(self, c): self.core_blocks[c.id] = c
    def import_procedure(self, p): self.procedures[p.id] = p
    def import_context(self, c): self.contexts[c.id] = c
    def import_community(self, c): self.communities[c.id] = c
    def import_category(self, c): self.categories[c.name] = c
    def import_preference(self, p): self.preferences[p.key] = p
    def import_secret_ref(self, r): self.secret_refs[r.id] = r

    def apply_tombstone(self, t: Tombstone) -> None:
        super().apply_tombstone(t)
        for bucket in (self.facts, self.resources, self.chunks, self.core_blocks, self.procedures,
                       self.contexts, self.communities, self.secret_refs):
            bucket.pop(t.target_id, None)


# ── Small helpers ────────────────────────────────────────────────────────────────────────


def _ts(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return parse_timestamp(value)
    except ValueError:
        return None


def _wire(obj: Any) -> dict[str, Any]:
    return json.loads(to_line(obj))


def _lines(path: str) -> list[str]:
    """Non-blank lines of a JSONL file, or ``[]`` when it does not exist."""
    data = _read_bytes(path)
    if data is None:
        return []
    return [s for s in (raw.strip() for raw in data.decode("utf-8").split("\n")) if s]


def _read_bytes(path: str) -> bytes | None:
    size = MemLimits.file_size(path)
    if size is None:
        return None
    if size > MemLimits.max_file_bytes:
        raise ValueError(f"{path} exceeds the {MemLimits.max_file_bytes}-byte limit")
    with open(path, "rb") as fh:
        return fh.read()


def _read_json(path: str) -> Any | None:
    data = _read_bytes(path)
    return None if data is None else json.loads(data)


def _listdir(path: str) -> list[str]:
    try:
        return os.listdir(path)
    except OSError:
        return []


@dataclass
class _Export:
    manifest: dict[str, Any]
    memories: list[dict[str, Any]]
    tombstones: list[dict[str, Any]]
    form: str


def _read_export(path: str) -> _Export:
    """An OMP export in any form this adapter reads: a v0.6.1 bundle (the manifest lists
    its record files in ``files``), a v0.6.1 inline export (one JSON object holding
    ``tombstones`` and ``memories``, as a file or as a directory's ``manifest.json``), or the
    v0.6 layout (memory objects in one file, tombstones among them)."""
    if os.path.isfile(path):
        manifest = _object(_read_json(path), os.path.basename(path))
        return _Export(manifest, _objects(manifest.get("memories", []), "memories"),
                       _objects(manifest.get("tombstones", []), "tombstones"), "inline")
    manifest_path = os.path.join(path, MANIFEST_FILE)
    manifest = _object(_read_json(manifest_path), MANIFEST_FILE) if os.path.isfile(manifest_path) else {}
    if "files" in manifest:
        return _read_bundle(path, manifest)
    if "memories" in manifest or "tombstones" in manifest:
        return _Export(manifest, _objects(manifest.get("memories", []), "memories"),
                       _objects(manifest.get("tombstones", []), "tombstones"), "inline")
    objects = _read_memories(path, manifest)
    return _Export(manifest, [o for o in objects if o.get("tombstone") is not True],
                   [o for o in objects if o.get("tombstone") is True], "v0.6")


def _read_bundle(root: str, manifest: dict[str, Any]) -> _Export:
    """The records of a v0.6.1 bundle, every listed file's count and checksum checked."""
    export = _Export(manifest, [], [], "bundle")
    entries = manifest["files"]
    if not isinstance(entries, list):
        raise ValueError(f"{MANIFEST_FILE}: files is not a list")
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
            raise ValueError(f"{MANIFEST_FILE}: a files entry has no path")
        kind, name = entry.get("kind"), entry["path"]
        if kind not in ("memories", "tombstones"):
            continue   # ``references`` hold bodies, read through each memory's ``body_uri``
        full = BundlePath.safe_path(name, root)
        if full is None:
            raise ValueError(f"the manifest names a file outside the export: {name}")
        data = _read_bytes(full)
        if data is None:
            raise ValueError(f"the manifest lists {name}, which is not in the export")
        checksum = entry.get("checksum")
        if isinstance(checksum, str) and checksum.startswith("sha256:") and checksum != "sha256:" + sha256_hex(data):
            raise ValueError(f"checksum mismatch for {name}: the OMP export is corrupt")
        records = _objects([json.loads(s) for s in (raw.strip() for raw in data.decode("utf-8").split("\n")) if s], name)
        count = entry.get("count")
        if isinstance(count, int) and not isinstance(count, bool) and count != len(records):
            raise ValueError(f"{name} holds {len(records)} records, the manifest says {count}")
        (export.memories if kind == "memories" else export.tombstones).extend(records)
    return export


def _object(value: Any, name: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{name} is not a JSON object")
    return value


def _objects(values: Any, name: str) -> list[dict[str, Any]]:
    if not isinstance(values, list) or not all(isinstance(o, dict) for o in values):
        raise ValueError(f"{name}: expected JSON objects")
    return values


def _write_records(root: str, name: str, kind: str, records: list[dict[str, Any]]) -> dict[str, Any]:
    """Write records as JSON Lines (canonical JSON) and return their ``files`` entry."""
    data = "".join(canonical_json(r) + "\n" for r in records).encode("utf-8")
    _write(root, name, data)
    return {"path": name, "kind": kind, "count": len(records), "checksum": "sha256:" + sha256_hex(data)}


def _read_memories(root: str, manifest: dict[str, Any]) -> list[dict[str, Any]]:
    """The memory objects of a v0.6 export: the file the manifest names, else the first of
    the conventional names. JSON Lines or a JSON array (bare, or under ``memories``).
    ``CHECKSUMS``, when present, must match."""
    declared = manifest.get(EXT + "memories")
    candidates = [declared] if isinstance(declared, str) else []
    candidates += [MEMORIES_FILE, "memories.json", "export.jsonl", "export.json"]
    name = next((c for c in candidates if BundlePath.is_safe(c) and os.path.isfile(os.path.join(root, c))), None)
    if name is None:
        raise ValueError(f"no memories file found under {root} (tried {', '.join(candidates)})")
    data = _read_bytes(os.path.join(root, name)) or b""
    _verify_checksums(root, name, data)
    if name.endswith(".jsonl"):
        objs = [json.loads(s) for s in (raw.strip() for raw in data.decode("utf-8").split("\n")) if s]
    else:
        loaded = json.loads(data)
        objs = loaded.get("memories", []) if isinstance(loaded, dict) else loaded
    if not isinstance(objs, list) or not all(isinstance(o, dict) for o in objs):
        raise ValueError(f"{name}: expected memory objects")
    return objs


def _verify_checksums(root: str, name: str, data: bytes) -> None:
    sums = _read_bytes(os.path.join(root, CHECKSUMS_FILE))
    if sums is None:
        return
    for line in sums.decode("utf-8", errors="replace").split("\n"):
        parts = line.strip().split(None, 1)
        if len(parts) == 2 and parts[1].strip() == name and parts[0] != sha256_hex(data):
            raise ValueError(f"checksum mismatch for {name} — the OMP export is corrupt")


def _write(root: str, name: str, data: bytes) -> None:
    with open(os.path.join(root, name), "wb") as fh:
        fh.write(data)
