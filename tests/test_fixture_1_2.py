"""The format-1.2 cross-SDK fixture ``Conformance/fixtures/sample-1.2.mem`` (RFC-0002).

Written by the Python SDK (``Conformance/fixtures/generate_sample_1_2.py``); the Swift suite
validates the very same bytes, imports them — keeping every kind's foreign fields — and
re-exports byte-identical streams. ``sample-1.1.mem`` and ``sample.mem`` stay at their
formats as backward-compatibility fixtures."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

from portable_memory import BundleExporter, BundleImporter, BundleValidator, MemFormat, ext_key, sha256_hex
from portable_memory._codec import to_line

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "Conformance" / "fixtures" / "sample-1.2.mem"
EXPECTED_COUNTS = {"category": 1, "context": 3, "edge": 1, "entity": 2, "episode": 11, "episodeLink": 1,
                   "fact": 2, "factLink": 1, "preference": 2}
ITEM_FILES = [f"items/{k}.jsonl" for k in sorted(EXPECTED_COUNTS)]
EXPECTED_EXT = {
    "episode": {"x-vendor": {"score": 0.7, "tags": ["b", "a"]}},
    "context": {"visibility": "team"},
    "entity": {"x-crm": {"id": 4711, "tier": "gold"}},
    "edge": {"x-weight": 0.25},
    "fact": {"x-rank": 3, "x-source": "crm"},
    "factLink": {"x-note": "derived"},
    "episodeLink": {"x-origin": "manual"},
    "preference": {"x-updated": "2026-01-01"},
    "category": {"x-color": "#ff0"},
}


def _generator():
    spec = importlib.util.spec_from_file_location("gen12", ROOT / "Conformance" / "fixtures" / "generate_sample_1_2.py")
    gen = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gen)
    return gen


def test_fixture_validates_and_declares_format_1_2():
    res = BundleValidator().validate(FIXTURE)
    assert res.ok, res.issues
    m = res.manifest
    assert m.format == "1.2.0" == MemFormat.VERSION and m.spec_url == MemFormat.SPEC_URL
    assert "ext:all-kinds" in m.capabilities and "ext" in m.capabilities
    assert m.counts == EXPECTED_COUNTS
    assert m.bundle_digest == sha256_hex((FIXTURE / "CHECKSUMS").read_bytes())


def test_fixture_file_hashes_match_manifest():
    manifest = json.loads((FIXTURE / "manifest.json").read_bytes())
    assert {f["path"] for f in manifest["files"]} == set(ITEM_FILES)
    for entry in manifest["files"]:
        data = (FIXTURE / entry["path"]).read_bytes()
        assert sha256_hex(data) == entry["sha256"] and len(data) == entry["bytes"], entry["path"]


def test_every_kind_carries_its_foreign_fields_on_the_wire():
    for kind, ext in EXPECTED_EXT.items():
        rows = [json.loads(l) for l in (FIXTURE / "items" / f"{kind}.jsonl").read_text(encoding="utf-8").splitlines()]
        carrying = [r for r in rows if all(r.get(k) == v for k, v in ext.items())]
        assert len(carrying) == 1, kind


def test_fixture_imports_with_ext_on_every_kind_and_reexports_byte_identically(tmp_path):
    gen = _generator()
    store = gen.FixtureStore()
    rep = BundleImporter().import_bundle(store, FIXTURE, reembed=False)
    assert rep.applied == EXPECTED_COUNTS
    for kind, ext in EXPECTED_EXT.items():
        sidecar = store.export_ext(kind)
        assert len(sidecar) == 1 and json.loads(next(iter(sidecar.values()))) == ext, kind
    # Id-less kinds are keyed by the SHA-256 of their canonical native line.
    link = store.fact_links[0]
    assert next(iter(store.export_ext("factLink"))) == sha256_hex(to_line(link).encode()) == ext_key(link, to_line(link))
    assert next(iter(store.export_ext("preference"))) == sha256_hex(b'{"key":"theme","value":"dark"}')
    assert set(store.export_ext("entity")) == {"ent_alice"}
    # RFC-0003 provenance rides as native fields on every kind that has it.
    assert all(e.claim_class == "imported" and e.asserted_by == "agent:chatgpt" for e in store.episodes.values())
    assert (store.entities["ent_alice"].claim_class, store.entities["ent_alice"].asserted_by) == ("asserted", "user:alice@example.com")
    assert store.entities["ent_macpaw"].claim_class is None
    assert store.edges["edge_alice_macpaw"].asserted_by == "model:example-llm@2026-01"
    assert (store.facts["fact_2"].claim_class, store.facts["fact_2"].merged_from) == ("merged", ["fact_0a", "fact_0b"])

    m = BundleExporter().export(store, tmp_path / "re.mem")
    for name in ITEM_FILES + ["CHECKSUMS"]:
        assert (tmp_path / "re.mem" / name).read_bytes() == (FIXTURE / name).read_bytes(), name
    assert m.bundle_digest == json.loads((FIXTURE / "manifest.json").read_bytes())["bundleDigest"]


def test_fixture_matches_its_generator(tmp_path):
    """Guards against fixture drift: rebuilding the generator's store reproduces the bytes."""
    gen = _generator()
    m = BundleExporter().export(gen.build_store(), tmp_path / "g.mem")
    for name in ITEM_FILES + ["CHECKSUMS"]:
        assert (tmp_path / "g.mem" / name).read_bytes() == (FIXTURE / name).read_bytes(), name
    assert m.bundle_digest == json.loads((FIXTURE / "manifest.json").read_bytes())["bundleDigest"]
