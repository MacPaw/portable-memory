"""RFC-0002 — foreign-field carriage (``ext``) for every record kind (format 1.2).

Covers the generic interop helpers, the seam pair ``export_ext`` / ``import_ext``, the
sidecar key for id-less kinds, the exporter's ordering rule, and the fallback behaviour of
a store that never opted in."""
from __future__ import annotations

import importlib.util
import json
from datetime import datetime, timezone
from pathlib import Path

from portable_memory import (
    BundleExporter,
    BundleImporter,
    BundleValidator,
    MemFormat,
    PortableCategory,
    PortableEdge,
    PortableEntity,
    PortableEpisode,
    PortableFactLink,
    PortableMemoryStore,
    PortablePreference,
    Tombstone,
    ext_key,
    extract_ext,
    merge_ext,
    native_keys,
    sha256_hex,
)
from portable_memory._codec import to_line
from portable_memory.inmemory import InMemoryStore
from portable_memory.tombstone import TombstoneOp

ROOT = Path(__file__).resolve().parents[1]
FIXED = datetime.fromtimestamp(1_700_000_000, tz=timezone.utc)


def _generator():
    spec = importlib.util.spec_from_file_location("gen12", ROOT / "Conformance" / "fixtures" / "generate_sample_1_2.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _entity(eid: str, aliases: list[str]) -> PortableEntity:
    return PortableEntity(id=eid, entity_type="person", canonical_name=eid, aliases=aliases,
                          summary="", sensitivity="low", updated_at=FIXED)


# ── interop helpers ──────────────────────────────────────────────────────────────────

def test_native_keys_cover_optional_fields_too():
    assert {"id", "tValidTo", "supersededBy", "evidenceEpisodeIDs"} <= native_keys(PortableEdge)
    assert native_keys(PortablePreference) == {"key", "value"}


def test_extract_ext_is_none_for_native_only_lines_and_canonical_otherwise():
    line = to_line(_entity("ent_1", ["A"]))
    assert extract_ext(PortableEntity, line) is None
    foreign = json.loads(line) | {"x-vendor": {"score": 0.7, "tags": ["b", "a"]}, "x-rank": 3.0}
    assert extract_ext(PortableEntity, json.dumps(foreign)) == '{"x-rank":3,"x-vendor":{"score":0.7,"tags":["b","a"]}}'


def test_merge_ext_never_overrides_a_native_key():
    native = to_line(_entity("ent_1", ["A"])).encode()
    merged = json.loads(merge_ext(native, '{"id":"HIJACK","x-a":1}'))
    assert merged["id"] == "ent_1" and merged["x-a"] == 1
    assert merge_ext(native, None) == native and merge_ext(native, "{}") == native


def test_ext_key_is_the_id_or_the_sha256_of_the_canonical_native_line():
    e = _entity("ent_1", [])
    assert ext_key(e, to_line(e)) == "ent_1"
    link = PortableFactLink(src_fact_id="f1", dst_fact_id="f2", link_type="refines", created_at=FIXED)
    native = to_line(link)
    assert ext_key(link, native) == sha256_hex(native.encode("utf-8")) == ext_key(link, native)
    pref = PortablePreference(key="theme", value="dark")
    assert ext_key(pref, to_line(pref)) == sha256_hex(b'{"key":"theme","value":"dark"}')
    cat = PortableCategory(name="work", description="")
    assert len(ext_key(cat, to_line(cat))) == 64


# ── round trip through the seam ──────────────────────────────────────────────────────

def test_foreign_fields_round_trip_on_every_kind_and_bundle_is_byte_identical(tmp_path):
    gen = _generator()
    src = gen.build_store()
    out = tmp_path / "a.mem"
    m = BundleExporter().export(src, out)
    assert m.format == "1.2.0" == MemFormat.VERSION and "ext:all-kinds" in m.capabilities
    assert BundleValidator().validate(out).ok

    dst = gen.FixtureStore()
    rep = BundleImporter().import_bundle(dst, out, reembed=False)
    assert rep.applied["entity"] == 2 and rep.applied["factLink"] == 1 and rep.applied["category"] == 1
    for kind in ("context", "entity", "edge", "fact", "factLink", "episodeLink", "preference", "category"):
        assert dst.export_ext(kind) == src.export_ext(kind), kind
    assert dst.export_ext("episode") == src.export_ext("episode")

    again = tmp_path / "b.mem"
    BundleExporter().export(dst, again)
    for name in sorted(p.relative_to(out).as_posix() for p in (out / "items").iterdir()):
        assert (again / name).read_bytes() == (out / name).read_bytes(), name
    assert (again / "CHECKSUMS").read_bytes() == (out / "CHECKSUMS").read_bytes()


def test_rows_are_ordered_by_native_line_not_by_merged_line(tmp_path):
    store = InMemoryStore()
    first = _entity("ent_first", ["n"])    # native line sorts SECOND ("n" > "m")
    second = _entity("ent_second", ["m"])  # native line sorts FIRST
    store.import_entity(first)
    store.import_entity(second)
    # A foreign key that sorts before every native key would move `first` to the top if
    # the exporter ordered by merged bytes. It must not: the order is the native order.
    store.import_ext("entity", "ent_first", '{"aaa":1}')
    BundleExporter().export(store, tmp_path / "o.mem")
    lines = (tmp_path / "o.mem" / "items" / "entity.jsonl").read_text(encoding="utf-8").splitlines()
    assert json.loads(lines[0])["id"] == "ent_second" and json.loads(lines[1])["id"] == "ent_first"
    assert lines[1].startswith('{"aaa":1,"aliases":["n"]')


def test_tombstone_drops_the_sidecar_entry_too(tmp_path):
    store = InMemoryStore()
    store.import_entity(_entity("ent_1", []))
    store.import_ext("entity", "ent_1", '{"x":1}')
    store.apply_tombstone(Tombstone(id="t1", op=TombstoneOp.DELETE, target_kind="entity", target_id="ent_1",
                                    deleted_at=FIXED, actor="user", reason="test"))
    assert store.export_ext("entity") == {} and "ent_1" not in store.entities


# ── stores that did not opt in ───────────────────────────────────────────────────────

class EpisodeOnlyStore(PortableMemoryStore):
    """A 1.0-era adopter: episodes with ext, nothing generic."""

    def __init__(self) -> None:
        self.episodes: dict[str, PortableEpisode] = {}
        self.ext: dict[str, str] = {}
        self.entities: dict[str, PortableEntity] = {}

    def export_episodes(self):
        return [self.episodes[k] for k in sorted(self.episodes)]

    def export_episode_ext(self):
        return dict(self.ext)

    def export_entities(self):
        return [self.entities[k] for k in sorted(self.entities)]

    def import_episode(self, e, ext):
        self.episodes[e.id] = e
        if ext:
            self.ext[e.id] = ext

    def import_entity(self, e):
        self.entities[e.id] = e


def test_episode_only_store_keeps_working_and_drops_other_kinds_ext_silently(tmp_path):
    gen = _generator()
    out = tmp_path / "src.mem"
    BundleExporter().export(gen.build_store(), out)
    legacy = EpisodeOnlyStore()
    BundleImporter().import_bundle(legacy, out, reembed=False)   # import_ext default: no-op
    assert len(legacy.episodes) == 11 and len(legacy.entities) == 2 and legacy.ext  # episode ext still flows
    re = tmp_path / "re.mem"
    m = BundleExporter().export(legacy, re)
    assert (re / "items" / "episode.jsonl").read_bytes() == (out / "items" / "episode.jsonl").read_bytes()
    entity_lines = (re / "items" / "entity.jsonl").read_text(encoding="utf-8").splitlines()
    assert all("x-crm" not in line for line in entity_lines)   # documented: not L1-lossless for that kind
    assert "ext:all-kinds" in m.capabilities                     # the SDK's claim; the host decides what it keeps
