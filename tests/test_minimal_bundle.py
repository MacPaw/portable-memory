"""``Conformance/minimal/`` — the standard-library recipe for a valid bundle — cannot drift.

``minimal_bundle.py`` imports no SDK; run as a script it writes
``Conformance/fixtures/minimal-1.2.mem``. Here the script is run with site-packages disabled
and compared to the committed fixture byte for byte, and the fixture goes through the reference
validator, importer and exporter. The Swift suite validates, imports and re-exports the same
fixture."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from portable_memory import BundleExporter, BundleImporter, BundleValidator, ConformanceLevel
from portable_memory.inmemory import InMemoryStore

ROOT = Path(__file__).resolve().parents[1]
RECIPE = ROOT / "Conformance" / "minimal"
SCRIPT = RECIPE / "minimal_bundle.py"
FIXTURE = ROOT / "Conformance" / "fixtures" / "minimal-1.2.mem"
DATA_FILES = ["audit/tombstones.jsonl", "items/episode.jsonl", "items/example.note.jsonl"]


def _files(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def test_the_script_needs_no_sdk_and_writes_the_committed_fixture(tmp_path: Path) -> None:
    out = tmp_path / "out.mem"
    # -S: no site-packages, so nothing but the standard library can be imported.
    subprocess.run([sys.executable, "-I", "-S", str(SCRIPT), str(out)], check=True)
    assert _files(out) == _files(FIXTURE)
    assert sorted(_files(FIXTURE)) == ["CHECKSUMS", *DATA_FILES, "manifest.json"]


def test_the_fixture_is_a_valid_l0_bundle() -> None:
    result = BundleValidator().validate(FIXTURE)
    assert result.ok, result.issues
    manifest = result.manifest
    assert manifest is not None and manifest.format == "1.2.0"
    assert manifest.conformance_level is ConformanceLevel.L0
    assert manifest.counts == {"episode": 1, "example.note": 1, "tombstone": 1}
    assert manifest.capabilities == ["tombstones"]


def test_checksums_list_the_data_files_only() -> None:
    listed = [line.split("  ", 1)[1] for line in (FIXTURE / "CHECKSUMS").read_text().splitlines()]
    assert listed == DATA_FILES
    manifest = json.loads((FIXTURE / "manifest.json").read_text())
    assert [f["path"] for f in manifest["files"]] == DATA_FILES


def test_the_fixture_imports_and_reexports_its_data_files_byte_for_byte(tmp_path: Path) -> None:
    store = InMemoryStore(generator="test/1.0")
    BundleImporter().import_bundle(store, FIXTURE, reembed=False)
    assert sorted(store.episodes) == ["ep_tea"]
    assert store.tombstoned_target_ids() == {"ep_old"}          # applied first: ep_old can never arrive
    assert store.export_passthrough_kinds() == ["example.note"]  # a vendor kind, kept verbatim

    out = tmp_path / "again.mem"
    BundleExporter().export(store, out)
    for path in DATA_FILES:  # the standard-library writer emitted exactly the canonical bytes
        assert (out / path).read_bytes() == (FIXTURE / path).read_bytes(), path


def test_the_readme_names_every_field_the_manifest_schema_requires() -> None:
    required = json.loads((ROOT / "Schemas" / "manifest.schema.json").read_text())["required"]
    readme = (RECIPE / "README.md").read_text(encoding="utf-8")
    assert len(required) == 12 and "Twelve fields are required" in readme
    assert [name for name in required if f"`{name}`" not in readme] == []
