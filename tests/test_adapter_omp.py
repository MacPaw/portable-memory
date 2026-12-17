"""Open Memory Protocol (editors' draft v0.6.1) adapter: ``.mem`` to an OMP export, OMP to
``.mem``, and the round trips in both directions, measured byte for byte. The v0.6 layout the
adapter wrote before is still read."""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest

from portable_memory import (
    BundleExporter,
    BundleImporter,
    BundleValidator,
    PortableEdge,
    Tombstone,
    TombstoneOp,
)
from portable_memory.adapters.omp import SCHEMA_BASE, UUID_NAMESPACE, OMPAdapter, omp_checksum, omp_identifier
from portable_memory.cli import main
from portable_memory.hashing import sha256_hex
from portable_memory.inmemory import InMemoryStore

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "Conformance" / "fixtures" / "sample-1.2.mem"
OMP_FIXTURE = ROOT / "Conformance" / "fixtures" / "omp" / "sample-1.2"
FIXED = datetime.fromtimestamp(1_700_000_000, tz=timezone.utc)   # 2023-11-14T22:13:20Z
STAMP = "2023-11-14T22:13:20Z"
FIXTURE_ORIGIN = "store:473614d5-701a-50bb-9c0d-91b59f5b026a"   # derived from the fixture's generator

# The example memory of the v0.6.1 editors' draft (SPEC.md 1.3), verbatim.
SPEC_EXAMPLE = {
    "identifier": "9b2e7c14-3f6a-4d1e-8a5b-2c7f9e0d4b31",
    "rev": "b7e1c0a4",
    "ancestors": ["a41c9d02"],
    "protocol_version": "0.6",
    "path": "team/preferences/status-update-day.md",
    "title": "Status updates move to Friday",
    "media_type": "text/markdown",
    "tags": ["preference", "team-process"],
    "scope": ["team:platform"],
    "created_at": "2026-09-15T09:30:00Z",
    "valid_from": "2026-09-15T00:00:00Z",
    "version": 2,
    "checksum": "sha256:9f2c1e0b6d4a8f3e2b1c7d5a9e0f4b3c8d2a6e1f7b9c3d5e8a0f2b4c6d1e3a5",
    "provenance": [
        {"id": "user:jordan", "kind": "human", "contribution": "instructed", "at": "2026-09-15T09:28:00Z"},
        {"id": "agent:notes-assistant", "kind": "agent", "contribution": "authored", "name": "example-model-1"},
        {"id": "user:sam", "kind": "human", "contribution": "approved", "at": "2026-09-15T09:30:00Z"},
        {"id": "agent:review-judge", "kind": "agent", "contribution": "verified", "name": "example-judge-1", "at": "2026-10-01T12:00:00Z"},
    ],
    "links": [
        {"rel": "supersedes", "type": "memory", "target": "9b2e7c14-3f6a-4d1e-8a5b-2c7f9e0d4b31", "rev": "a41c9d02"},
        {"rel": "supported_by", "type": "transcript", "target": "transcripts/2026-09-15-standup#turn-14"},
        {"rel": "supported_by", "type": "url", "target": "https://wiki.example.com/team/process", "dangling": True},
        {"rel": "contradicts", "type": "memory", "target": "4f1a0d22-8c3b-4e91-a210-7d6e5c4b3a29"},
    ],
    "weight": 1.7,
    "body": "Status updates are due Fridays from Sep 15. They were due Tuesdays before that.",
}
# The smallest memory a v0.6.1 receiver must take: the required fields only.
MINIMAL = {
    "identifier": "0c6a1f3e-2b4d-4c5e-8f70-1a2b3c4d5e6f",
    "rev": "1",
    "media_type": "text/markdown",
    "created_at": "2026-10-14T00:00:00Z",
    "body": "The user prefers concise answers.",
}
FOREIGN_MANIFEST = {
    "protocol_version": "0.6.1", "origin": "store:6f1c2a9e-4b7d-4e2a-9c1f-3d8e5a7b0c42",
    "exported_at": "2026-11-25T18:00:00Z", "intent": "copy",
}
FOREIGN_ORIGIN = FOREIGN_MANIFEST["origin"]


def _records(d: Path, name: str = "memories.jsonl") -> list[dict]:
    p = d / name
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l] if p.exists() else []


def _by_name(d: Path) -> dict[str, dict]:
    """Memories by Portable Memory name (``portablememory.id``), else by identifier."""
    return {m.get("portablememory.id", m["identifier"]): m for m in _records(d)}


def _inline(tmp_path: Path, memories: list[dict], tombstones: list[dict] = (), name: str = "export.json") -> Path:
    """A v0.6.1 inline export: one JSON object, tombstones first."""
    p = tmp_path / name
    p.write_text(json.dumps(dict(FOREIGN_MANIFEST, tombstones=list(tombstones), memories=memories)), encoding="utf-8")
    return p


def _target(name: str) -> str:
    return str(uuid.uuid5(UUID_NAMESPACE, name))


# ── .mem → OMP ────────────────────────────────────────────────────────────────────────

def test_export_shape_manifest_and_integrity(tmp_path):
    rep = OMPAdapter.to_omp(FIXTURE, tmp_path / "omp")
    manifest = json.loads((tmp_path / "omp" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["protocol_version"] == "0.6.1" and manifest["intent"] == "copy" and manifest["selection"] == "snapshot"
    assert manifest["origin"] == FIXTURE_ORIGIN == rep.origin and rep.warnings and "derived" in rep.warnings[0]
    assert manifest["origin_name"] == "portable-memory-fixture/1.2"
    assert manifest["exported_at"] == "2026-12-01T22:57:08Z"           # the bundle's own createdAt
    assert manifest["media_types"] == ["application/json"] and "version_comparator" not in manifest
    assert manifest["portablememory.format"] == "1.2.0" and manifest["portablememory.body_schema_base"] == SCHEMA_BASE
    assert manifest["portablememory.counts"] == {"category": 1, "context": 3, "edge": 1, "entity": 2, "episode": 11,
                                                 "episodeLink": 1, "fact": 2, "factLink": 1, "preference": 2}
    data = (tmp_path / "omp" / "memories.jsonl").read_bytes()
    assert manifest["files"] == [{"path": "memories.jsonl", "kind": "memories", "count": 24, "checksum": "sha256:" + sha256_hex(data)}]
    assert sorted(p.name for p in (tmp_path / "omp").iterdir()) == ["manifest.json", "memories.jsonl"]
    mems = _records(tmp_path / "omp")
    assert len(mems) == 24 == rep.memories and rep.tombstones == 0
    assert len({m["identifier"] for m in mems}) == 24
    for m in mems:
        assert {"identifier", "rev", "media_type", "created_at", "body", "protocol_version", "path", "tags", "checksum"} <= set(m)
        assert uuid.UUID(m["identifier"]).version == 5 and str(uuid.UUID(m["identifier"])) == m["identifier"]
        assert m["identifier"] == omp_identifier(m["portablememory.id"])
        assert m["media_type"] == "application/json" and m["body_schema"].startswith(SCHEMA_BASE)
        assert m["checksum"] == omp_checksum(m) and m["rev"] == m["checksum"][len("sha256:"):][:16]
        assert "evidence" not in m and isinstance(json.loads(m["body"]), dict)
        assert not m["path"].startswith("/") and ".." not in m["path"]
    # An explicit origin is used as given, with no warning.
    assert OMPAdapter.to_omp(FIXTURE, tmp_path / "o2", origin="store:x").warnings == []


def test_bodies_are_the_bundle_lines_and_identity_is_a_uuid_of_the_name(tmp_path):
    OMPAdapter.to_omp(FIXTURE, tmp_path / "omp")
    by_name = _by_name(tmp_path / "omp")
    entity_lines = (FIXTURE / "items" / "entity.jsonl").read_text(encoding="utf-8").splitlines()
    alice = by_name["entity:ent_alice"]
    assert alice["identifier"] == _target("entity:ent_alice") == omp_identifier("entity:ent_alice")
    assert alice["body"] in entity_lines and '"x-crm"' in alice["body"]      # foreign fields ride inside the body
    assert alice["path"] == "items/entity/ent_alice.json" and alice["title"] == "Alice"
    assert alice["body_schema"] == SCHEMA_BASE + "entity.schema.json"
    assert alice["tags"] == ["portable-memory", "kind:entity", "type:person", "sensitivity:low", "claim:asserted"]
    assert alice["created_at"] == STAMP
    assert alice["provenance"] == [{"id": "user:alice@example.com", "kind": "human", "contribution": "authored", "at": STAMP}]
    # Id-less kinds are keyed like the RFC-0002 sidecar: the SHA-256 of the canonical native line.
    theme = next(m for m in by_name.values() if m["tags"][1] == "kind:preference" and m["title"] == "theme")
    assert theme["portablememory.id"] == "preference:" + sha256_hex(b'{"key":"theme","value":"dark"}')
    assert '"x-updated"' in theme["body"]
    # Episodes: the transfer adapter's provenance pair becomes an `imported` contributor.
    ep = next(m for m in by_name.values() if m["tags"][1] == "kind:episode")
    assert ep["provenance"] == [{"id": "agent:chatgpt", "kind": "agent", "contribution": "imported", "at": ep["created_at"]}]
    assert "source:note" in ep["tags"] and "claim:imported" in ep["tags"] and "valid_from" in ep


def test_provenance_evidence_and_links_follow_the_record(tmp_path):
    OMPAdapter.to_omp(FIXTURE, tmp_path / "omp")
    by_name = _by_name(tmp_path / "omp")
    edge = by_name["edge:edge_alice_macpaw"]
    assert edge["provenance"] == [{"id": "model:example-llm@2026-01", "kind": "agent", "contribution": "authored",
                                   "name": "example-llm@2026-01", "at": STAMP}]
    evidence = "episode:" + json.loads(edge["body"])["evidenceEpisodeIDs"][0]
    assert {"rel": "supported_by", "target": _target(evidence), "type": "memory",
            "portablememory.relation": "inferred"} in edge["links"]
    assert {"target": _target("entity:ent_alice"), "rel": "relates_to", "type": "memory"} in edge["links"]
    assert {"target": _target("entity:ent_macpaw"), "rel": "relates_to", "type": "memory"} in edge["links"]
    assert edge["valid_from"] == STAMP and "valid_until" not in edge and "edge:works_at" in edge["tags"]

    fact2 = by_name["fact:fact_2"]
    assert fact2["provenance"][0]["kind"] == "system" and "claim:merged" in fact2["tags"]
    # The merged-away facts are not in the export: their links say so (section 4.3).
    assert [l for l in fact2["links"] if l["rel"] == "derived_from"] == [
        {"target": _target("fact:fact_0a"), "rel": "derived_from", "type": "memory", "dangling": True},
        {"target": _target("fact:fact_0b"), "rel": "derived_from", "type": "memory", "dangling": True}]
    assert {"target": _target("fact:fact_1"), "rel": "portablememory.refines", "type": "memory"} in fact2["links"]
    assert {"rel": "supported_by", "target": _target("episode:" + json.loads(fact2["body"])["episodeID"]),
            "type": "memory", "portablememory.relation": "derived"} in fact2["links"]
    assert fact2["title"] == "Alice prefers short answers."

    in_ctx = next(m for m in by_name.values() if m["tags"][1] == "kind:episode" and "context:ctx_comms" in m["tags"])
    assert {"target": _target("context:ctx_comms"), "rel": "portablememory.in_context", "type": "memory"} in in_ctx["links"]
    assert by_name["context:ctx_comms"]["links"] == [
        {"target": _target("context:ctx_root"), "rel": "portablememory.child_of", "type": "memory"}]
    assert "links" not in by_name["context:ctx_root"]
    link = next(m for m in by_name.values() if m["tags"][1] == "kind:episodeLink")
    assert "link:follows" in link["tags"] and link["title"].endswith("follows " + json.loads(link["body"])["dstEpisodeID"])


def test_supersedes_and_tombstones_both_ways(tmp_path):
    store = InMemoryStore(generator="t/1")
    old = PortableEdge(id="e_old", src_entity_id="a", dst_entity_id="b", edge_type="knows", t_valid_from=FIXED,
                       ingestion_time=FIXED, confidence=0.5, evidence_episode_ids=[], t_valid_to=FIXED, superseded_by="e_new")
    new = PortableEdge(id="e_new", src_entity_id="a", dst_entity_id="b", edge_type="knows", t_valid_from=FIXED,
                       ingestion_time=FIXED, confidence=0.9, evidence_episode_ids=["ep1"])
    store.import_edge(old)
    store.import_edge(new)
    store.apply_tombstone(Tombstone(id="ts1", op=TombstoneOp.REDACT, target_kind="episode", target_id="ep_gone",
                                    deleted_at=FIXED, actor="user:alice", reason="user_request"))
    store.apply_tombstone(Tombstone(id="ts2", op=TombstoneOp.DELETE, target_kind="entity", target_id="ent_gone",
                                    deleted_at=FIXED, actor="retention-job", reason="older than policy"))
    BundleExporter().export(store, tmp_path / "s.mem")
    rep = OMPAdapter.to_omp(tmp_path / "s.mem", tmp_path / "omp", origin="store:s")
    manifest = json.loads((tmp_path / "omp" / "manifest.json").read_text(encoding="utf-8"))
    # Tombstones are separate records in their own file, listed first (section 4.1).
    assert [f["path"] for f in manifest["files"]] == ["tombstones.jsonl", "memories.jsonl"]
    assert manifest["files"][0]["count"] == 2 == rep.tombstones and rep.memories == 2
    by_target = {t["portablememory.id"]: t for t in _records(tmp_path / "omp", "tombstones.jsonl")}
    t1, t2 = by_target["episode:ep_gone"], by_target["entity:ent_gone"]
    # They carry the target's identity, when and by whom: nothing that restates content.
    assert t1 == {"identifier": _target("episode:ep_gone"), "portablememory.id": "episode:ep_gone",
                  "forgotten_at": STAMP, "reason": "user_request",
                  "provenance": [{"id": "user:alice", "kind": "human", "contribution": "forgot", "at": STAMP}],
                  "portablememory.tombstone_id": "ts1", "portablememory.op": "redact"}
    assert "reason" not in t2 and t2["portablememory.reason"] == "older than policy" and t2["provenance"][0]["kind"] == "system"
    assert all("tombstone" not in m for m in _records(tmp_path / "omp"))
    by_name = _by_name(tmp_path / "omp")
    assert {"target": _target("edge:e_old"), "rel": "supersedes", "type": "memory"} in by_name["edge:e_new"]["links"]
    assert not any(l["rel"] == "supersedes" for l in by_name["edge:e_old"]["links"])
    assert by_name["edge:e_old"]["valid_until"] == STAMP
    # Back: tombstones are applied first and keep their identity, op and reason.
    back = OMPAdapter.from_omp(tmp_path / "omp", tmp_path / "back.mem")
    assert back.tombstones == 2 and back.native == {"edge": 2} and back.foreign == 0 and back.form == "bundle"
    assert back.protocol_version == "0.6.1"
    assert (tmp_path / "back.mem" / "audit" / "tombstones.jsonl").read_bytes() == (tmp_path / "s.mem" / "audit" / "tombstones.jsonl").read_bytes()
    assert (tmp_path / "back.mem" / "items" / "edge.jsonl").read_bytes() == (tmp_path / "s.mem" / "items" / "edge.jsonl").read_bytes()


def test_round_trip_mem_to_omp_to_mem_is_byte_identical(tmp_path):
    OMPAdapter.to_omp(FIXTURE, tmp_path / "omp")
    rep = OMPAdapter.from_omp(tmp_path / "omp", tmp_path / "back.mem")
    assert rep.foreign == 0 and rep.passthrough == 0 and sum(rep.native.values()) == 24 and rep.warnings == []
    assert BundleValidator().validate(tmp_path / "back.mem").ok
    for p in sorted((FIXTURE / "items").iterdir()):
        assert (tmp_path / "back.mem" / "items" / p.name).read_bytes() == p.read_bytes(), p.name
    assert (tmp_path / "back.mem" / "CHECKSUMS").read_bytes() == (FIXTURE / "CHECKSUMS").read_bytes()


def test_export_matches_the_conformance_fixture(tmp_path):
    """The OMP export of ``sample-1.2.mem`` is itself a fixture, so another implementation
    can assert the same bytes."""
    OMPAdapter.to_omp(FIXTURE, tmp_path / "omp")
    assert sorted(p.name for p in OMP_FIXTURE.iterdir()) == ["manifest.json", "memories.jsonl"]
    for name in ("manifest.json", "memories.jsonl"):
        assert (tmp_path / "omp" / name).read_bytes() == (OMP_FIXTURE / name).read_bytes(), name


def test_passthrough_kinds_travel_as_opaque_json(tmp_path):
    store = InMemoryStore(generator="t/1")
    store.store_passthrough("vendorNote", ['{"id":"n1","text":"hello"}', '{"text":"no id"}'])
    BundleExporter().export(store, tmp_path / "p.mem")
    OMPAdapter.to_omp(tmp_path / "p.mem", tmp_path / "omp")
    mems = _records(tmp_path / "omp")
    assert mems[0]["portablememory.id"] == "vendorNote:n1" and mems[0]["identifier"] == _target("vendorNote:n1")
    assert all("passthrough" in m["tags"] and "body_schema" not in m for m in mems)
    rep = OMPAdapter.from_omp(tmp_path / "omp", tmp_path / "back.mem")
    assert rep.passthrough == 2
    assert (tmp_path / "back.mem" / "items" / "vendorNote.jsonl").read_bytes() == (tmp_path / "p.mem" / "items" / "vendorNote.jsonl").read_bytes()


# ── OMP → .mem ────────────────────────────────────────────────────────────────────────

def _episodes(bundle: Path) -> dict[str, object]:
    store = InMemoryStore()
    BundleImporter().import_bundle(store, bundle, reembed=False)
    return {e.metadata["omp_identifier"]: e for e in store.episodes.values()}


def test_foreign_memories_become_episodes_and_go_back_out_unchanged(tmp_path):
    rep = OMPAdapter.from_omp(_inline(tmp_path, [SPEC_EXAMPLE, MINIMAL]), tmp_path / "f.mem")
    assert rep.foreign == 2 and rep.native == {} and rep.tombstones == 0 and rep.origin == FOREIGN_ORIGIN
    assert rep.form == "inline" and rep.protocol_version == "0.6.1"
    assert BundleValidator().validate(tmp_path / "f.mem").ok

    store = InMemoryStore()
    BundleImporter().import_bundle(store, tmp_path / "f.mem", reembed=False)
    eps = {e.metadata["omp_identifier"]: e for e in store.episodes.values()}
    ex = eps[SPEC_EXAMPLE["identifier"]]
    assert ex.details == SPEC_EXAMPLE["body"] and ex.summary == "Status updates move to Friday"
    assert ex.event_time == datetime(2026, 9, 15, tzinfo=timezone.utc)              # valid_from
    assert ex.ingestion_time == datetime(2026, 9, 15, 9, 30, tzinfo=timezone.utc)   # created_at
    assert ex.claim_class == "asserted" and ex.asserted_by == "user:jordan"          # a human stands behind it
    assert ex.categories == ["preference", "team-process"] and ex.source_id == SPEC_EXAMPLE["identifier"]
    assert ex.metadata["omp_origin"] == FOREIGN_ORIGIN and ex.metadata["omp_path"] == SPEC_EXAMPLE["path"]
    assert ex.metadata["omp_version"] == "2" and ex.metadata["omp_rev"] == "b7e1c0a4" and ex.id.startswith("omp_")
    mini = eps[MINIMAL["identifier"]]
    assert mini.claim_class is None and mini.asserted_by is None                   # unknown authorship stays unknown
    assert mini.event_time == mini.ingestion_time == datetime(2026, 10, 14, tzinfo=timezone.utc)
    kept = json.loads(store.episode_ext[ex.id])["omp"]
    assert kept["provenance"] == SPEC_EXAMPLE["provenance"] and kept["links"] == SPEC_EXAMPLE["links"]
    assert "body" not in kept and kept["origin"] == FOREIGN_ORIGIN

    # Out again under another origin: the same memory, same identifier and rev, its origin
    # carried on the memory.
    OMPAdapter.to_omp(tmp_path / "f.mem", tmp_path / "again", origin="store:elsewhere")
    restored = _by_name(tmp_path / "again")[SPEC_EXAMPLE["identifier"]]
    assert restored.pop("origin") == FOREIGN_ORIGIN
    assert restored == SPEC_EXAMPLE
    # Under the original origin the per-memory origin is redundant and dropped.
    OMPAdapter.to_omp(tmp_path / "f.mem", tmp_path / "same", origin=FOREIGN_ORIGIN)
    assert "origin" not in _by_name(tmp_path / "same")[SPEC_EXAMPLE["identifier"]]
    assert _by_name(tmp_path / "same")[MINIMAL["identifier"]] == MINIMAL


def test_claim_class_mapping_from_omp_provenance(tmp_path):
    ids = {name: str(uuid.uuid5(uuid.NAMESPACE_URL, name)) for name in
           ("agent-authored", "imported", "inferred", "derived", "observed")}

    def mem(name, **extra):
        return dict(MINIMAL, identifier=ids[name], **extra)
    memories = [
        MINIMAL,
        mem("agent-authored", provenance=[{"id": "agent:notes", "kind": "agent", "contribution": "authored"}]),
        mem("imported", provenance=[{"id": "sync-bot", "kind": "system", "contribution": "imported"}]),
        mem("inferred", links=[{"rel": "supported_by", "target": MINIMAL["identifier"], "portablememory.relation": "inferred"}],
            provenance=[{"id": "llm-7", "kind": "agent"}]),
        mem("derived", links=[{"target": MINIMAL["identifier"], "rel": "derived_from"},
                              {"target": ids["agent-authored"], "rel": "derived_from"}],
            provenance=[{"id": "consolidator", "kind": "system", "contribution": "edited"}]),
        mem("observed", links=[{"rel": "supported_by", "target": "https://example.com", "type": "url",
                                "portablememory.relation": "observed"}],
            provenance=[{"id": "jordan", "kind": "human"}]),
    ]
    OMPAdapter.from_omp(_inline(tmp_path, memories), tmp_path / "c.mem")
    eps = _episodes(tmp_path / "c.mem")
    assert (eps[ids["agent-authored"]].claim_class, eps[ids["agent-authored"]].asserted_by) == ("imported", "agent:notes")
    assert (eps[ids["imported"]].claim_class, eps[ids["imported"]].asserted_by) == ("imported", "system:sync-bot")
    assert (eps[ids["inferred"]].claim_class, eps[ids["inferred"]].asserted_by) == ("inferred", "agent:llm-7")
    assert eps[ids["derived"]].claim_class == "merged" and eps[ids["derived"]].asserted_by == "system:consolidator"
    assert eps[ids["derived"]].merged_from == [eps[MINIMAL["identifier"]].id, eps[ids["agent-authored"]].id]
    assert (eps[ids["observed"]].claim_class, eps[ids["observed"]].asserted_by) == ("observed", "user:jordan")


def test_same_foreign_memory_imported_twice_merges(tmp_path):
    src = _inline(tmp_path, [MINIMAL])
    OMPAdapter.from_omp(src, tmp_path / "a.mem")
    OMPAdapter.from_omp(src, tmp_path / "b.mem")
    assert (tmp_path / "a.mem" / "items" / "episode.jsonl").read_bytes() == (tmp_path / "b.mem" / "items" / "episode.jsonl").read_bytes()
    store = InMemoryStore()
    BundleImporter().import_bundle(store, tmp_path / "a.mem", reembed=False)
    BundleImporter().import_bundle(store, tmp_path / "b.mem", reembed=False)
    assert len(store.episodes) == 1


def test_foreign_tombstone_blocks_its_memory_and_goes_back_out_unchanged(tmp_path):
    tomb = {"identifier": MINIMAL["identifier"], "forgotten_at": "2026-11-01T00:00:00Z", "reason": "user_request",
            "provenance": [{"id": "user:sam", "kind": "human", "contribution": "forgot", "at": "2026-11-01T00:00:00Z"}]}
    third = {"identifier": "4f1a0d22-8c3b-4e91-a210-7d6e5c4b3a29", "origin": "store:third"}
    rep = OMPAdapter.from_omp(_inline(tmp_path, [MINIMAL], [tomb, third]), tmp_path / "t.mem")
    assert rep.tombstones == 2 and rep.foreign == 0
    ts = {t["actor"]: t for t in _records(tmp_path / "t.mem", "audit/tombstones.jsonl")}
    assert ts["user:sam"]["targetKind"] == "episode" and ts["user:sam"]["targetID"].startswith("omp_")
    assert ts["user:sam"]["reason"] == "user_request" and ts["user:sam"]["deletedAt"] == "2026-11-01T00:00:00Z"
    assert ts["user:sam"]["op"] == "delete" and ts["omp"]["targetID"] != ts["user:sam"]["targetID"]
    assert not (tmp_path / "t.mem" / "items" / "episode.jsonl").exists()
    # Out again: each tombstone under the identifier and origin its own system gave it.
    OMPAdapter.to_omp(tmp_path / "t.mem", tmp_path / "out", origin=FOREIGN_ORIGIN)
    key = lambda t: t["identifier"]   # noqa: E731
    assert sorted(_records(tmp_path / "out", "tombstones.jsonl"), key=key) == sorted([tomb, third], key=key)


def test_a_tombstone_with_a_rev_covers_only_that_revision(tmp_path):
    current = dict(MINIMAL, rev="2")
    older = {"identifier": MINIMAL["identifier"], "rev": "1", "checksum": "sha256:" + "0" * 64}
    rep = OMPAdapter.from_omp(_inline(tmp_path, [current], [older]), tmp_path / "r.mem")
    assert rep.tombstones == 1 and rep.foreign == 1
    assert eps_rev(tmp_path / "r.mem") == ["2"]
    OMPAdapter.to_omp(tmp_path / "r.mem", tmp_path / "out", origin=FOREIGN_ORIGIN)
    assert _records(tmp_path / "out", "tombstones.jsonl") == [older]
    assert _by_name(tmp_path / "out")[MINIMAL["identifier"]] == current
    # The same tombstone for the revision the export holds removes it.
    rep = OMPAdapter.from_omp(_inline(tmp_path, [current], [dict(older, rev="2")], "same-rev.json"), tmp_path / "g.mem")
    assert rep.foreign == 0 and not (tmp_path / "g.mem" / "items" / "episode.jsonl").exists()


def eps_rev(bundle: Path) -> list[str]:
    return [e.metadata["omp_rev"] for e in _episodes(bundle).values()]


def test_unsafe_kind_names_from_an_export_never_become_file_paths(tmp_path):
    """``body_schema`` and the ``kind:`` tag are untrusted input that would name a stream file
    (``items/<kind>.jsonl``) on export: only a plain identifier passes, the rest is foreign."""
    as_json = dict(MINIMAL, media_type="application/json", body='{"x":1}')
    memories = [
        dict(as_json, identifier=str(uuid.uuid4()), tags=["portable-memory", "kind:../../evil"]),
        dict(as_json, identifier=str(uuid.uuid4()), body_schema=SCHEMA_BASE + "../../evil.schema.json"),
        dict(as_json, identifier=str(uuid.uuid4()), tags=["portable-memory", "kind:/etc/passwd"]),
        dict(as_json, identifier=str(uuid.uuid4()), tags=["portable-memory", "kind:ok_kind-1"]),
    ]
    rep = OMPAdapter.from_omp(_inline(tmp_path, memories), tmp_path / "e.mem")
    assert rep.foreign == 3 and rep.passthrough == 1 and rep.warnings == []
    assert not (tmp_path / "evil.jsonl").exists() and not (tmp_path / "e.mem" / "evil.jsonl").exists()
    assert sorted(p.name for p in (tmp_path / "e.mem" / "items").iterdir()) == ["episode.jsonl", "ok_kind-1.jsonl"]
    assert BundleValidator().validate(tmp_path / "e.mem").ok


def _bundle(tmp_path: Path, files: dict[str, list[dict]], **entry_overrides) -> Path:
    """A v0.6.1 bundle from another system: one record file per kind, listed in ``files``."""
    d = tmp_path / "bundle"
    d.mkdir(parents=True)
    entries = []
    for kind, records in files.items():
        data = "".join(json.dumps(r) + "\n" for r in records).encode()
        (d / f"{kind}.jsonl").write_bytes(data)
        entries.append(dict({"path": f"{kind}.jsonl", "kind": kind, "count": len(records),
                             "checksum": "sha256:" + sha256_hex(data)}, **entry_overrides.get(kind, {})))
    (d / "manifest.json").write_text(json.dumps(dict(FOREIGN_MANIFEST, files=entries)), encoding="utf-8")
    return d


def test_inline_and_bundle_forms_from_another_system(tmp_path):
    tomb = {"identifier": SPEC_EXAMPLE["identifier"]}
    d = _bundle(tmp_path, {"tombstones": [tomb], "memories": [SPEC_EXAMPLE, MINIMAL]})
    rep = OMPAdapter.from_omp(d, tmp_path / "b.mem")
    assert (rep.form, rep.tombstones, rep.foreign) == ("bundle", 1, 1)
    # The inline form, as a directory's manifest.json, reads the same.
    inline = tmp_path / "inline"
    inline.mkdir()
    _inline(inline, [SPEC_EXAMPLE, MINIMAL], [tomb], name="manifest.json")
    rep = OMPAdapter.from_omp(inline, tmp_path / "i.mem")
    assert (rep.form, rep.tombstones, rep.foreign) == ("inline", 1, 1)
    assert (tmp_path / "i.mem" / "items" / "episode.jsonl").read_bytes() == (tmp_path / "b.mem" / "items" / "episode.jsonl").read_bytes()


def test_a_bundle_whose_files_do_not_match_the_manifest_is_refused(tmp_path):
    with pytest.raises(ValueError, match="checksum mismatch"):
        OMPAdapter.from_omp(_bundle(tmp_path / "a", {"memories": [MINIMAL]}, memories={"checksum": "sha256:" + "0" * 64}), tmp_path / "x.mem")
    with pytest.raises(ValueError, match="manifest says 2"):
        OMPAdapter.from_omp(_bundle(tmp_path / "b", {"memories": [MINIMAL]}, memories={"count": 2}), tmp_path / "x.mem")
    with pytest.raises(ValueError, match="outside the export"):
        OMPAdapter.from_omp(_bundle(tmp_path / "c", {"memories": [MINIMAL]}, memories={"path": "../memories.jsonl"}), tmp_path / "x.mem")
    with pytest.raises(ValueError, match="not in the export"):
        OMPAdapter.from_omp(_bundle(tmp_path / "d", {"memories": [MINIMAL]}, memories={"path": "missing.jsonl"}), tmp_path / "x.mem")


def test_the_v0_6_layout_is_still_read(tmp_path):
    """What this adapter wrote before v0.6.1: memory objects in ``memories.jsonl`` with
    ``<kind>:<id>`` or foreign identifiers, tombstones among them, ``CHECKSUMS`` beside."""
    legacy_memory = {"identifier": "MEMORY.md", "media_type": "text/markdown", "created_at": "2026-10-14T00:00:00Z",
                     "evidence": [{"ref": "https://example.com", "relation": "observed", "dangling": True}],
                     "provenance": [{"id": "jordan", "kind": "human"}], "body": "The user prefers concise answers."}
    legacy_native_tomb = {"identifier": "entity:ent_gone", "protocol_version": "0.6", "media_type": "text/plain",
                          "created_at": STAMP, "tombstone": True, "forgotten_at": STAMP, "body": "",
                          "portablememory.tombstone_id": "ts2", "portablememory.op": "delete"}
    d = tmp_path / "legacy"
    d.mkdir()
    data = "".join(json.dumps(o) + "\n" for o in (legacy_native_tomb, legacy_memory)).encode()
    (d / "memories.jsonl").write_bytes(data)
    (d / "CHECKSUMS").write_text(sha256_hex(data) + "  memories.jsonl\n")
    (d / "manifest.json").write_text(json.dumps({"protocol_version": "0.6", "origin": "store:6f1c2a9e"}))
    rep = OMPAdapter.from_omp(d, tmp_path / "l.mem")
    assert (rep.form, rep.protocol_version, rep.tombstones, rep.foreign) == ("v0.6", "0.6", 1, 1)
    ts = _records(tmp_path / "l.mem", "audit/tombstones.jsonl")
    assert (ts[0]["id"], ts[0]["targetKind"], ts[0]["targetID"]) == ("ts2", "entity", "ent_gone")
    ep = _episodes(tmp_path / "l.mem")["MEMORY.md"]
    assert (ep.claim_class, ep.asserted_by) == ("observed", "user:jordan")
    # Out as v0.6.1: the identifier becomes a UUID, the evidence a supported_by link.
    OMPAdapter.to_omp(tmp_path / "l.mem", tmp_path / "out", origin="store:6f1c2a9e")
    out = _by_name(tmp_path / "out")["MEMORY.md"]
    assert out["identifier"] == omp_identifier("MEMORY.md") and out["rev"] == omp_checksum(out)[7:23]
    assert out["links"] == [{"rel": "supported_by", "target": "https://example.com", "dangling": True,
                             "portablememory.relation": "observed"}]
    assert "checksum" not in out and "evidence" not in out
    assert _records(tmp_path / "out", "tombstones.jsonl")[0]["portablememory.id"] == "entity:ent_gone"
    # A tampered file is refused, as before; so is a JSON array under a declared name.
    (d / "memories.jsonl").write_bytes(data.replace(b"concise", b"verbose"))
    with pytest.raises(ValueError, match="checksum mismatch"):
        OMPAdapter.from_omp(d, tmp_path / "x.mem")
    (d / "CHECKSUMS").unlink()
    (d / "export.json").write_text(json.dumps({"memories": [legacy_memory]}), encoding="utf-8")
    (d / "manifest.json").write_text(json.dumps({"portablememory.memories": "export.json"}), encoding="utf-8")
    assert OMPAdapter.from_omp(d, tmp_path / "y.mem").foreign == 1


def test_corrupt_or_invalid_input_is_refused(tmp_path):
    OMPAdapter.to_omp(FIXTURE, tmp_path / "omp")
    path = tmp_path / "omp" / "memories.jsonl"
    path.write_bytes(path.read_bytes().replace(b"Alice", b"Mallory"))
    with pytest.raises(ValueError, match="checksum mismatch"):
        OMPAdapter.from_omp(tmp_path / "omp", tmp_path / "x.mem")
    (tmp_path / "empty").mkdir()
    with pytest.raises(ValueError, match="fails validation"):
        OMPAdapter.to_omp(tmp_path / "empty", tmp_path / "y")
    with pytest.raises(ValueError, match="no memories file"):
        OMPAdapter.from_omp(tmp_path / "empty", tmp_path / "z.mem")
    (tmp_path / "list.json").write_text("[]")
    with pytest.raises(ValueError, match="not a JSON object"):
        OMPAdapter.from_omp(tmp_path / "list.json", tmp_path / "w.mem")


def test_checksum_follows_the_field_list():
    m = {"identifier": "a", "created_at": "2026-01-01T00:00:00Z", "media_type": "text/plain", "body": "hi"}
    assert omp_checksum(m) == "sha256:" + sha256_hex(b"a\n2026-01-01T00:00:00Z\ntext/plain\nhi")
    m2 = dict(m, version=2, updated_at="2026-01-02T00:00:00Z")
    assert omp_checksum(m2) == "sha256:" + sha256_hex(b"a\n2\n2026-01-01T00:00:00Z\n2026-01-02T00:00:00Z\ntext/plain\nhi")
    assert omp_checksum(dict(m, version=2.5)) == "sha256:" + sha256_hex(b"a\n2.5\n2026-01-01T00:00:00Z\ntext/plain\nhi")
    assert omp_checksum(dict(m, version=2.0)) == omp_checksum(dict(m, version=2))
    assert omp_checksum(dict(m, version="v2")) == "sha256:" + sha256_hex(b"a\nv2\n2026-01-01T00:00:00Z\ntext/plain\nhi")


def test_identifiers_are_stable_uuids():
    assert str(UUID_NAMESPACE) == str(uuid.uuid5(uuid.NAMESPACE_URL, "https://macpaw.github.io/portable-memory/"))
    assert omp_identifier("fact:fact_1") == omp_identifier("fact:fact_1") != omp_identifier("fact:fact_2")
    assert omp_identifier(MINIMAL["identifier"]) == MINIMAL["identifier"]          # already a UUID
    upper = MINIMAL["identifier"].upper()
    assert omp_identifier(upper) != upper                                            # not lowercase: not a valid identifier


# ── CLI ───────────────────────────────────────────────────────────────────────────────

def test_cli_export_and_ingest(tmp_path, capsys):
    assert main(["export", "--to", "omp", str(FIXTURE), "--out", str(tmp_path / "o")]) == 0
    captured = capsys.readouterr()
    assert "24 memories" in captured.out and f"origin {FIXTURE_ORIGIN}" in captured.out
    assert "derived from the generator" in captured.err
    assert main(["ingest", "--from", "omp", str(tmp_path / "o"), "--out", str(tmp_path / "b.mem")]) == 0
    assert "24 native records" in capsys.readouterr().out
    assert BundleValidator().validate(tmp_path / "b.mem").ok
    assert main(["export", "--to", "omp", str(FIXTURE), "--out", str(tmp_path / "o2"), "--origin", "store:eney"]) == 0
    assert json.loads((tmp_path / "o2" / "manifest.json").read_text(encoding="utf-8"))["origin"] == "store:eney"
    assert main(["ingest", "--from", "omp", str(_inline(tmp_path, [MINIMAL])), "--out", str(tmp_path / "i.mem")]) == 0
    assert "1 foreign memories" in capsys.readouterr().out
