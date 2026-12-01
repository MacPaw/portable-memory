"""RFC-0003 — typed provenance: ``claimClass``, ``assertedBy``, ``mergedFrom`` (format 1.2).

Native optional fields on episode, fact, edge and entity; the adapter mapping of RFC-0003 §4;
schema coverage; and the round trip through the reference exporter and importer."""
from __future__ import annotations

import importlib.util
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from portable_memory import (
    BundleExporter,
    BundleImporter,
    ClaimClass,
    PortableEdge,
    PortableEntity,
    PortableEpisode,
    PortableFact,
    native_keys,
)
from portable_memory._codec import from_wire, to_line
from portable_memory.adapters import ClaudeAdapter, Mem0Adapter, OpenAIAdapter
from portable_memory.adapters.transfer import TransferTextAdapter

ROOT = Path(__file__).resolve().parents[1]
FIXED = datetime.fromtimestamp(1_700_000_000, tz=timezone.utc)
PROVENANCE_KEYS = {"claimClass", "assertedBy", "mergedFrom"}


def _entity(**kw) -> PortableEntity:
    return PortableEntity(id="ent_1", entity_type="person", canonical_name="Alice", aliases=[], summary="",
                          sensitivity="low", updated_at=FIXED, **kw)


# ── fields ───────────────────────────────────────────────────────────────────────────

def test_provenance_fields_are_native_on_the_four_kinds_and_absent_by_default():
    for cls in (PortableEpisode, PortableFact, PortableEdge, PortableEntity):
        assert PROVENANCE_KEYS <= native_keys(cls), cls.__name__
    wire = json.loads(to_line(_entity()))
    assert not (PROVENANCE_KEYS & wire.keys())          # omitted, never null (spec §1.1)
    assert ClaimClass.ALL == {"asserted", "observed", "inferred", "merged", "imported"}


def test_provenance_fields_round_trip_through_the_codec_in_canonical_order():
    e = _entity(claim_class=ClaimClass.MERGED, asserted_by="system:reconciler", merged_from=["ent_0b", "ent_0a"])
    line = to_line(e)
    assert line.startswith('{"aliases":[],"assertedBy":"system:reconciler","canonicalName":"Alice","claimClass":"merged",')
    assert '"mergedFrom":["ent_0b","ent_0a"]' in line           # order is the producer's, not sorted
    back = from_wire(PortableEntity, json.loads(line))
    assert (back.claim_class, back.asserted_by, back.merged_from) == ("merged", "system:reconciler", ["ent_0b", "ent_0a"])


def test_unknown_claim_class_values_are_preserved():
    wire = json.loads(to_line(_entity())) | {"claimClass": "verified", "assertedBy": "org:acme"}
    back = from_wire(PortableEntity, wire)
    assert back.claim_class == "verified" and json.loads(to_line(back))["claimClass"] == "verified"


@pytest.mark.parametrize("kind", ["episode", "fact", "edge", "entity"])
def test_schemas_declare_the_fields_and_validate_a_fixture_line(kind):
    jsonschema = pytest.importorskip("jsonschema")
    schema = json.loads((ROOT / "Schemas" / f"{kind}.schema.json").read_text(encoding="utf-8"))
    assert PROVENANCE_KEYS <= schema["properties"].keys()
    assert {"claimClass", "principal", "mergedFrom"} <= schema["$defs"].keys()
    validator = jsonschema.Draft202012Validator(schema)
    lines = (ROOT / "Conformance" / "fixtures" / "sample-1.2.mem" / "items" / f"{kind}.jsonl").read_text(encoding="utf-8").splitlines()
    rows = [json.loads(l) for l in lines]
    assert any(PROVENANCE_KEYS & r.keys() for r in rows), kind
    for r in rows:
        validator.validate(r)
    with pytest.raises(jsonschema.ValidationError):
        validator.validate(rows[0] | {"assertedBy": "no-type-prefix"})


# ── adapters (RFC-0003 §4) ───────────────────────────────────────────────────────────

def test_transfer_text_is_imported_and_asserted_by_the_exporting_assistant():
    e = TransferTextAdapter.parse_episodes("[2026-01-01] - Likes tea.", source="gemini", now=FIXED)[0]
    assert (e.claim_class, e.asserted_by) == ("imported", "agent:gemini")
    anonymous = TransferTextAdapter.parse_episodes("[2026-01-01] - Likes tea.", now=FIXED)[0]
    assert (anonymous.claim_class, anonymous.asserted_by) == ("imported", None)
    assert "assertedBy" not in json.loads(to_line(anonymous))


def test_chatgpt_turns_are_observed_and_saved_memories_asserted():
    conv = {"conversation_id": "c", "mapping": {
        "u": {"message": {"id": "m_u", "author": {"role": "user"}, "content": {"parts": ["q"]}, "create_time": 1.0}},
        "a": {"message": {"id": "m_a", "author": {"role": "assistant"}, "content": {"parts": ["a"]},
                          "metadata": {"model_slug": "gpt-4o"}, "create_time": 2.0}},
        "t": {"message": {"id": "m_t", "author": {"role": "tool"}, "content": {"parts": ["r"]}, "create_time": 3.0}},
    }}
    by_id = {e.id: e for e in OpenAIAdapter.parse_episodes(json.dumps(conv))}
    assert {e.claim_class for e in by_id.values()} == {"observed"}
    assert by_id["m_u"].asserted_by == "user:owner" and by_id["m_a"].asserted_by == "agent:chatgpt"
    assert by_id["m_a"].metadata["openai_model"] == "gpt-4o"          # the model stays in metadata; assertedBy is singular
    if "m_t" in by_id:
        assert by_id["m_t"].asserted_by == "system:chatgpt"
    saved = OpenAIAdapter.parse_episodes(["I prefer metric units."])[0]
    assert (saved.claim_class, saved.asserted_by) == ("asserted", "agent:chatgpt")


def test_claude_memory_files_are_asserted_by_the_agent_and_mem0_memories_inferred():
    claude = ClaudeAdapter.parse_episodes([{"path": "memory/MEMORY.md", "content": "# Notes\nPrefers tea."}])[0]
    assert (claude.claim_class, claude.asserted_by) == ("asserted", "agent:claude")
    mem0 = Mem0Adapter.parse_episodes(json.dumps({"results": [{"id": "m1", "memory": "Lives in Kyiv.",
                                                                "created_at": "2024-07-01T12:00:00Z"}]}))[0]
    assert (mem0.claim_class, mem0.asserted_by) == ("inferred", "agent:mem0")


def test_adapters_carry_the_source_evidence_time_not_the_import_time():
    e = TransferTextAdapter.parse_episodes("[2024-03-05] - Moved to Lviv.", source="chatgpt", now=FIXED)[0]
    assert e.event_time == datetime(2024, 3, 5, tzinfo=timezone.utc) and e.ingestion_time == FIXED
    mem0 = Mem0Adapter.parse_episodes(json.dumps({"results": [{"id": "m1", "memory": "x", "created_at": "2024-07-01T12:00:00Z"}]}))[0]
    assert mem0.event_time == datetime(2024, 7, 1, 12, tzinfo=timezone.utc)


# ── round trip ───────────────────────────────────────────────────────────────────────

def test_provenance_survives_export_import_on_every_kind(tmp_path):
    spec = importlib.util.spec_from_file_location("gen12", ROOT / "Conformance" / "fixtures" / "generate_sample_1_2.py")
    gen = importlib.util.module_from_spec(spec); spec.loader.exec_module(gen)
    src = gen.build_store()
    out = tmp_path / "p.mem"
    BundleExporter().export(src, out)
    dst = gen.FixtureStore()
    BundleImporter().import_bundle(dst, out, reembed=False)
    for store in (src, dst):
        assert store.entities["ent_alice"].asserted_by == "user:alice@example.com"
        assert store.edges["edge_alice_macpaw"].claim_class == "inferred"
        assert store.facts["fact_2"].merged_from == ["fact_0a", "fact_0b"]
        assert all(e.claim_class == "imported" for e in store.episodes.values())
    assert (tmp_path / "p.mem" / "items" / "fact.jsonl").read_bytes() == (ROOT / "Conformance" / "fixtures" / "sample-1.2.mem" / "items" / "fact.jsonl").read_bytes()
