"""Open Memory Protocol (v0.6) adapter — ``.mem`` → OMP interchange, OMP → ``.mem``, and the
round trips in both directions, measured byte for byte."""
from __future__ import annotations

import json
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
from portable_memory.adapters.omp import SCHEMA_BASE, OMPAdapter, omp_checksum
from portable_memory.cli import main
from portable_memory.hashing import sha256_hex
from portable_memory.inmemory import InMemoryStore

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "Conformance" / "fixtures" / "sample-1.2.mem"
OMP_FIXTURE = ROOT / "Conformance" / "fixtures" / "omp" / "sample-1.2"
FIXED = datetime.fromtimestamp(1_700_000_000, tz=timezone.utc)   # 2023-11-14T22:13:20Z
STAMP = "2023-11-14T22:13:20Z"

# The example memory of the v0.6 editors' draft (SPEC.md "Example"), verbatim.
SPEC_EXAMPLE = {
    "identifier": "9b2e7c14-3f6a-4d1e-8a5b-2c7f9e0d4b31",
    "protocol_version": "0.6",
    "path": "team/preferences/status-update-day.md",
    "title": "Status updates move to Friday",
    "media_type": "text/markdown",
    "tags": ["preference", "team-process"],
    "scope": ["team:platform"],
    "created_at": "2026-09-15T09:30:00Z",
    "valid_from": "2026-09-15T00:00:00Z",
    "version": {"value": 2, "comparator": "integer"},
    "checksum": "sha256:9f2c1e0b6d4a8f3e2b1c7d5a9e0f4b3c8d2a6e1f7b9c3d5e8a0f2b4c6d1e3a5",
    "provenance": [
        {"id": "user:jordan", "kind": "human", "contribution": "instructed", "at": "2026-09-15T09:28:00Z"},
        {"id": "agent:notes-assistant", "kind": "agent", "contribution": "authored", "name": "example-model-1"},
        {"id": "user:sam", "kind": "human", "contribution": "approved", "at": "2026-09-15T09:30:00Z"},
        {"id": "agent:review-judge", "kind": "agent", "contribution": "verified", "name": "example-judge-1", "at": "2026-10-01T12:00:00Z"},
    ],
    "evidence": [
        {"ref": "transcripts/2026-09-15-standup#turn-14", "relation": "stated"},
        {"ref": "https://wiki.example.com/team/process", "relation": "observed", "dangling": True},
    ],
    "links": [{"target": "9b2e7c14-3f6a-4d1e-8a5b-2c7f9e0d4b31", "version": 1, "rel": "supersedes"}],
    "weight": 1.7,
    "body": "Status updates are due Fridays from Sep 15. They were due Tuesdays before that.",
}
# Appendix B: the smallest conforming memory (minimal profile), as a JSON object.
MINIMAL = {
    "identifier": "MEMORY.md",
    "media_type": "text/markdown",
    "created_at": "2026-10-14T00:00:00Z",
    "body": "The user prefers concise answers.",
}
FOREIGN_MANIFEST = {
    "protocol_version": "0.6", "origin": "store:6f1c2a9e", "exported_at": "2026-11-25T18:00:00Z",
    "profiles": ["minimal"], "selection": "snapshot", "intent": "copy",
}


def _memories(d: Path) -> list[dict]:
    return [json.loads(l) for l in (d / "memories.jsonl").read_text(encoding="utf-8").splitlines() if l]


def _by_id(d: Path) -> dict[str, dict]:
    return {m["identifier"]: m for m in _memories(d)}


def _omp_dir(tmp_path: Path, memories: list[dict], manifest: dict | None = FOREIGN_MANIFEST) -> Path:
    d = tmp_path / "foreign"
    d.mkdir()
    (d / "memories.jsonl").write_text("".join(json.dumps(m) + "\n" for m in memories), encoding="utf-8")
    if manifest is not None:
        (d / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return d


# ── .mem → OMP ────────────────────────────────────────────────────────────────────────

def test_export_shape_manifest_and_integrity(tmp_path):
    rep = OMPAdapter.to_omp(FIXTURE, tmp_path / "omp")
    manifest = json.loads((tmp_path / "omp" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["protocol_version"] == "0.6" and manifest["intent"] == "copy" and manifest["selection"] == "snapshot"
    assert manifest["origin"] == "portable-memory:portable-memory-fixture/1.2" == rep.origin
    assert manifest["exported_at"] == "2026-12-01T22:57:08Z"           # the bundle's own createdAt
    assert manifest["media_types"] == ["application/json"] and manifest["version_comparator"] == "integer"
    assert manifest["portablememory.format"] == "1.2.0" and manifest["portablememory.body_schema_base"] == SCHEMA_BASE
    assert manifest["portablememory.counts"] == {"category": 1, "context": 3, "edge": 1, "entity": 2, "episode": 11,
                                                 "episodeLink": 1, "fact": 2, "factLink": 1, "preference": 2}
    mems = _memories(tmp_path / "omp")
    assert len(mems) == 24 == rep.memories and rep.tombstones == 0
    assert len({m["identifier"] for m in mems}) == 24
    for m in mems:
        assert {"identifier", "media_type", "created_at", "body", "protocol_version", "path", "tags", "checksum"} <= set(m)
        assert m["media_type"] == "application/json" and m["body_schema"].startswith(SCHEMA_BASE)
        assert m["checksum"] == omp_checksum(m)
        assert isinstance(json.loads(m["body"]), dict)
        assert not m["path"].startswith("/") and ".." not in m["path"]
    sums = (tmp_path / "omp" / "CHECKSUMS").read_bytes()
    assert sums == (sha256_hex((tmp_path / "omp" / "memories.jsonl").read_bytes()) + "  memories.jsonl\n").encode()
    assert manifest["portablememory.checksums_digest"] == sha256_hex(sums) == rep.checksums_digest


def test_bodies_are_the_bundle_lines_and_identity_is_kind_colon_key(tmp_path):
    OMPAdapter.to_omp(FIXTURE, tmp_path / "omp")
    by_id = _by_id(tmp_path / "omp")
    entity_lines = (FIXTURE / "items" / "entity.jsonl").read_text(encoding="utf-8").splitlines()
    alice = by_id["entity:ent_alice"]
    assert alice["body"] in entity_lines and '"x-crm"' in alice["body"]      # foreign fields ride inside the body
    assert alice["path"] == "items/entity/ent_alice.json" and alice["title"] == "Alice"
    assert alice["body_schema"] == SCHEMA_BASE + "entity.schema.json"
    assert alice["tags"] == ["portable-memory", "kind:entity", "type:person", "sensitivity:low", "claim:asserted"]
    assert alice["created_at"] == STAMP
    assert alice["provenance"] == [{"id": "user:alice@example.com", "kind": "human", "contribution": "authored", "at": STAMP}]
    # Id-less kinds are keyed like the RFC-0002 sidecar: the SHA-256 of the canonical native line.
    theme = next(m for m in by_id.values() if m["tags"][1] == "kind:preference" and m["title"] == "theme")
    assert theme["identifier"] == "preference:" + sha256_hex(b'{"key":"theme","value":"dark"}')
    assert '"x-updated"' in theme["body"]
    # Episodes: the transfer adapter's provenance pair becomes an `imported` contributor.
    ep = next(m for m in by_id.values() if m["tags"][1] == "kind:episode")
    assert ep["provenance"] == [{"id": "agent:chatgpt", "kind": "agent", "contribution": "imported", "at": ep["created_at"]}]
    assert "source:note" in ep["tags"] and "claim:imported" in ep["tags"] and "valid_from" in ep


def test_provenance_evidence_and_links_follow_the_record(tmp_path):
    OMPAdapter.to_omp(FIXTURE, tmp_path / "omp")
    by_id = _by_id(tmp_path / "omp")
    edge = by_id["edge:edge_alice_macpaw"]
    assert edge["provenance"] == [{"id": "model:example-llm@2026-01", "kind": "agent", "contribution": "authored",
                                   "name": "example-llm@2026-01", "at": STAMP}]
    assert edge["evidence"] == [{"ref": "episode:" + json.loads(edge["body"])["evidenceEpisodeIDs"][0], "relation": "inferred"}]
    assert {"target": "entity:ent_alice", "rel": "relates_to"} in edge["links"]
    assert {"target": "entity:ent_macpaw", "rel": "relates_to"} in edge["links"]
    assert edge["valid_from"] == STAMP and "valid_until" not in edge and "edge:works_at" in edge["tags"]

    fact2 = by_id["fact:fact_2"]
    assert fact2["provenance"][0]["kind"] == "system" and "claim:merged" in fact2["tags"]
    assert [l for l in fact2["links"] if l["rel"] == "derived_from"] == [
        {"target": "fact:fact_0a", "rel": "derived_from"}, {"target": "fact:fact_0b", "rel": "derived_from"}]
    assert {"target": "fact:fact_1", "rel": "portablememory.refines"} in fact2["links"]   # the factLink, as an edge
    assert fact2["evidence"] == [{"ref": "episode:" + json.loads(fact2["body"])["episodeID"], "relation": "derived"}]
    assert fact2["title"] == "Alice prefers short answers."

    in_ctx = next(m for m in by_id.values() if m["tags"][1] == "kind:episode" and "context:ctx_comms" in m["tags"])
    assert {"target": "context:ctx_comms", "rel": "portablememory.in_context"} in in_ctx["links"]
    assert by_id["context:ctx_comms"]["links"] == [{"target": "context:ctx_root", "rel": "portablememory.child_of"}]
    assert "links" not in by_id["context:ctx_root"]
    link = next(m for m in by_id.values() if m["tags"][1] == "kind:episodeLink")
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
    OMPAdapter.to_omp(tmp_path / "s.mem", tmp_path / "omp")
    mems = _memories(tmp_path / "omp")
    # Tombstones come first (in the bundle's own order) and carry nothing that restates
    # the forgotten content.
    assert all(m["tombstone"] is True for m in mems[:2]) and "tombstone" not in mems[2]
    t1 = next(m for m in mems if m["identifier"] == "episode:ep_gone")
    t2 = next(m for m in mems if m["identifier"] == "entity:ent_gone")
    assert t1["tombstone"] is True and t1["identifier"] == "episode:ep_gone" and t1["body"] == "" and t1["media_type"] == "text/plain"
    assert t1["forgotten_at"] == STAMP and t1["reason"] == "user_request" and t1["portablememory.op"] == "redact"
    assert t1["provenance"] == [{"id": "user:alice", "kind": "human", "contribution": "forgot", "at": STAMP}]
    assert not {"title", "tags", "evidence", "links", "body_schema"} & set(t1)
    assert t1["checksum"] == omp_checksum(t1)
    assert "reason" not in t2 and t2["portablememory.reason"] == "older than policy" and t2["provenance"][0]["kind"] == "system"
    by_id = {m["identifier"]: m for m in mems}
    assert {"target": "edge:e_old", "rel": "supersedes"} in by_id["edge:e_new"]["links"]
    assert "links" in by_id["edge:e_old"] and not any(l["rel"] == "supersedes" for l in by_id["edge:e_old"]["links"])
    assert by_id["edge:e_old"]["valid_until"] == STAMP
    # Back: tombstones are applied first and keep their identity, op and reason.
    rep = OMPAdapter.from_omp(tmp_path / "omp", tmp_path / "back.mem")
    assert rep.tombstones == 2 and rep.native == {"edge": 2} and rep.foreign == 0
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
    for name in ("manifest.json", "memories.jsonl", "CHECKSUMS"):
        assert (tmp_path / "omp" / name).read_bytes() == (OMP_FIXTURE / name).read_bytes(), name


def test_passthrough_kinds_travel_as_opaque_json(tmp_path):
    store = InMemoryStore(generator="t/1")
    store.store_passthrough("vendorNote", ['{"id":"n1","text":"hello"}', '{"text":"no id"}'])
    BundleExporter().export(store, tmp_path / "p.mem")
    OMPAdapter.to_omp(tmp_path / "p.mem", tmp_path / "omp")
    mems = _memories(tmp_path / "omp")
    assert [m["identifier"] for m in mems][0] == "vendorNote:n1"
    assert all("passthrough" in m["tags"] and "body_schema" not in m for m in mems)
    rep = OMPAdapter.from_omp(tmp_path / "omp", tmp_path / "back.mem")
    assert rep.passthrough == 2
    assert (tmp_path / "back.mem" / "items" / "vendorNote.jsonl").read_bytes() == (tmp_path / "p.mem" / "items" / "vendorNote.jsonl").read_bytes()


# ── OMP → .mem ────────────────────────────────────────────────────────────────────────

def test_foreign_memories_become_episodes_and_go_back_out_unchanged(tmp_path):
    src = _omp_dir(tmp_path, [SPEC_EXAMPLE, MINIMAL])
    rep = OMPAdapter.from_omp(src, tmp_path / "f.mem")
    assert rep.foreign == 2 and rep.native == {} and rep.tombstones == 0 and rep.origin == "store:6f1c2a9e"
    assert BundleValidator().validate(tmp_path / "f.mem").ok

    store = InMemoryStore()
    BundleImporter().import_bundle(store, tmp_path / "f.mem", reembed=False)
    eps = {e.metadata["omp_identifier"]: e for e in store.episodes.values()}
    ex = eps[SPEC_EXAMPLE["identifier"]]
    assert ex.details == SPEC_EXAMPLE["body"] and ex.summary == "Status updates move to Friday"
    assert ex.event_time == datetime(2026, 9, 15, tzinfo=timezone.utc)              # valid_from
    assert ex.ingestion_time == datetime(2026, 9, 15, 9, 30, tzinfo=timezone.utc)   # created_at
    assert ex.claim_class == "asserted" and ex.asserted_by == "user:jordan"          # evidence "stated" + a human
    assert ex.categories == ["preference", "team-process"] and ex.source_id == SPEC_EXAMPLE["identifier"]
    assert ex.metadata["omp_origin"] == "store:6f1c2a9e" and ex.metadata["omp_path"] == SPEC_EXAMPLE["path"]
    assert ex.metadata["omp_version"] == '{"comparator":"integer","value":2}' and ex.id.startswith("omp_")
    mini = eps["MEMORY.md"]
    assert mini.claim_class is None and mini.asserted_by is None                   # unknown authorship stays unknown
    assert mini.event_time == mini.ingestion_time == datetime(2026, 10, 14, tzinfo=timezone.utc)
    kept = json.loads(store.episode_ext[ex.id])["omp"]
    assert kept["provenance"] == SPEC_EXAMPLE["provenance"] and kept["links"] == SPEC_EXAMPLE["links"]
    assert "body" not in kept and kept["origin"] == "store:6f1c2a9e"

    # Out again under another origin: the same memory, same identifier, origin carried per memory (I-8).
    OMPAdapter.to_omp(tmp_path / "f.mem", tmp_path / "again", origin="store:elsewhere")
    restored = _by_id(tmp_path / "again")[SPEC_EXAMPLE["identifier"]]
    assert restored.pop("origin") == "store:6f1c2a9e"
    assert restored == SPEC_EXAMPLE
    # Under the original origin the per-memory origin is redundant and dropped.
    OMPAdapter.to_omp(tmp_path / "f.mem", tmp_path / "same", origin="store:6f1c2a9e")
    assert "origin" not in _by_id(tmp_path / "same")[SPEC_EXAMPLE["identifier"]]
    assert _by_id(tmp_path / "same")["MEMORY.md"] == MINIMAL


def test_claim_class_mapping_from_omp_provenance(tmp_path):
    def mem(ident, **extra):
        return dict(MINIMAL, identifier=ident, **extra)
    memories = [
        MINIMAL,
        mem("agent-authored", provenance=[{"id": "agent:notes", "kind": "agent", "contribution": "authored"}]),
        mem("imported", provenance=[{"id": "sync-bot", "kind": "system", "contribution": "imported"}]),
        mem("inferred", evidence=[{"ref": "MEMORY.md", "relation": "inferred"}],
            provenance=[{"id": "llm-7", "kind": "agent"}]),
        mem("derived", links=[{"target": "MEMORY.md", "rel": "derived_from"}, {"target": "agent-authored", "rel": "derived_from"}],
            provenance=[{"id": "consolidator", "kind": "system", "contribution": "edited"}]),
        mem("observed", evidence=[{"ref": "https://example.com", "relation": "observed"}],
            provenance=[{"id": "jordan", "kind": "human"}]),
    ]
    OMPAdapter.from_omp(_omp_dir(tmp_path, memories), tmp_path / "c.mem")
    store = InMemoryStore()
    BundleImporter().import_bundle(store, tmp_path / "c.mem", reembed=False)
    eps = {e.metadata["omp_identifier"]: e for e in store.episodes.values()}
    assert (eps["agent-authored"].claim_class, eps["agent-authored"].asserted_by) == ("imported", "agent:notes")
    assert (eps["imported"].claim_class, eps["imported"].asserted_by) == ("imported", "system:sync-bot")
    assert (eps["inferred"].claim_class, eps["inferred"].asserted_by) == ("inferred", "agent:llm-7")
    assert eps["derived"].claim_class == "merged" and eps["derived"].asserted_by == "system:consolidator"
    assert eps["derived"].merged_from == [eps["MEMORY.md"].id, eps["agent-authored"].id]
    assert (eps["observed"].claim_class, eps["observed"].asserted_by) == ("observed", "user:jordan")


def test_same_foreign_memory_imported_twice_merges(tmp_path):
    src = _omp_dir(tmp_path, [MINIMAL])
    OMPAdapter.from_omp(src, tmp_path / "a.mem")
    OMPAdapter.from_omp(src, tmp_path / "b.mem")
    assert (tmp_path / "a.mem" / "items" / "episode.jsonl").read_bytes() == (tmp_path / "b.mem" / "items" / "episode.jsonl").read_bytes()
    store = InMemoryStore()
    BundleImporter().import_bundle(store, tmp_path / "a.mem", reembed=False)
    BundleImporter().import_bundle(store, tmp_path / "b.mem", reembed=False)
    assert len(store.episodes) == 1


def test_foreign_tombstone_blocks_its_memory(tmp_path):
    tomb = {"identifier": "MEMORY.md", "media_type": "text/plain", "created_at": "2026-10-14T00:00:00Z",
            "tombstone": True, "forgotten_at": "2026-11-01T00:00:00Z", "reason": "user_request",
            "provenance": [{"id": "user:sam", "kind": "human", "contribution": "forgot"}], "body": ""}
    rep = OMPAdapter.from_omp(_omp_dir(tmp_path, [MINIMAL, tomb]), tmp_path / "t.mem")
    assert rep.tombstones == 1 and rep.foreign == 0
    ts = json.loads((tmp_path / "t.mem" / "audit" / "tombstones.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert ts["targetKind"] == "episode" and ts["targetID"].startswith("omp_") and ts["actor"] == "user:sam"
    assert ts["reason"] == "user_request" and ts["deletedAt"] == "2026-11-01T00:00:00Z" and ts["op"] == "delete"
    assert not (tmp_path / "t.mem" / "items" / "episode.jsonl").exists()


def test_unsafe_kind_names_from_an_export_never_become_file_paths(tmp_path):
    """``body_schema`` and the ``kind:`` tag are untrusted input that would name a stream file
    (``items/<kind>.jsonl``) on export: only a plain identifier passes, the rest is foreign."""
    as_json = dict(MINIMAL, media_type="application/json", body='{"x":1}')
    memories = [
        dict(as_json, identifier="t1", tags=["portable-memory", "kind:../../evil"]),
        dict(as_json, identifier="t2", body_schema=SCHEMA_BASE + "../../evil.schema.json"),
        dict(as_json, identifier="t3", tags=["portable-memory", "kind:/etc/passwd"]),
        dict(as_json, identifier="t4", tags=["portable-memory", "kind:ok_kind-1"]),
    ]
    rep = OMPAdapter.from_omp(_omp_dir(tmp_path, memories), tmp_path / "e.mem")
    assert rep.foreign == 3 and rep.passthrough == 1 and rep.warnings == []
    assert not (tmp_path / "evil.jsonl").exists() and not (tmp_path / "e.mem" / "evil.jsonl").exists()
    assert sorted(p.name for p in (tmp_path / "e.mem" / "items").iterdir()) == ["episode.jsonl", "ok_kind-1.jsonl"]
    assert BundleValidator().validate(tmp_path / "e.mem").ok


def test_memories_json_array_and_declared_file_names(tmp_path):
    d = tmp_path / "arr"
    d.mkdir()
    (d / "export.json").write_text(json.dumps({"memories": [MINIMAL]}), encoding="utf-8")
    (d / "manifest.json").write_text(json.dumps(dict(FOREIGN_MANIFEST, **{"portablememory.memories": "export.json"})), encoding="utf-8")
    assert OMPAdapter.from_omp(d, tmp_path / "x.mem").foreign == 1
    (d / "manifest.json").unlink()
    assert OMPAdapter.from_omp(d, tmp_path / "y.mem").foreign == 1   # found by its conventional name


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


def test_checksum_follows_the_u1_field_list():
    m = {"identifier": "a", "created_at": "2026-01-01T00:00:00Z", "media_type": "text/plain", "body": "hi"}
    assert omp_checksum(m) == "sha256:" + sha256_hex(b"a\n2026-01-01T00:00:00Z\ntext/plain\nhi")
    m2 = dict(m, version=2, updated_at="2026-01-02T00:00:00Z")
    assert omp_checksum(m2) == "sha256:" + sha256_hex(b"a\n2\n2026-01-01T00:00:00Z\n2026-01-02T00:00:00Z\ntext/plain\nhi")


# ── CLI ───────────────────────────────────────────────────────────────────────────────

def test_cli_export_and_ingest(tmp_path, capsys):
    assert main(["export", "--to", "omp", str(FIXTURE), "--out", str(tmp_path / "o")]) == 0
    out = capsys.readouterr().out
    assert "24 memories" in out and "origin portable-memory:portable-memory-fixture/1.2" in out
    assert main(["ingest", "--from", "omp", str(tmp_path / "o"), "--out", str(tmp_path / "b.mem")]) == 0
    assert "24 native records" in capsys.readouterr().out
    assert BundleValidator().validate(tmp_path / "b.mem").ok
    assert main(["export", "--to", "omp", str(FIXTURE), "--out", str(tmp_path / "o2"), "--origin", "store:eney"]) == 0
    assert json.loads((tmp_path / "o2" / "manifest.json").read_text(encoding="utf-8"))["origin"] == "store:eney"
