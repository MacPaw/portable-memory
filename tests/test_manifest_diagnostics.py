"""A manifest that does not parse is reported in words an implementer can act on.

The cases live in ``Conformance/vectors/manifest-diagnostics.json`` — byte-identical in the
Swift repository, whose suite asserts the same issues — so both reference validators say the
same thing about the same manifest."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from portable_memory import BundleImporter, BundleValidator
from portable_memory._manifest_diagnostics import PREFIX, manifest_error, manifest_issues
from portable_memory.cli import main
from portable_memory.inmemory import InMemoryStore

ROOT = Path(__file__).resolve().parents[1]
VECTORS = json.loads((ROOT / "Conformance" / "vectors" / "manifest-diagnostics.json").read_text(encoding="utf-8"))
CASES = VECTORS["cases"]
LOOKALIKE = next(c for c in CASES if c["name"].startswith("a name where the format version belongs"))


def _bundle(tmp_path: Path, manifest: str) -> Path:
    (tmp_path / "manifest.json").write_text(manifest, encoding="utf-8")
    return tmp_path


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_validator_reports_the_issues_the_vectors_pin(tmp_path: Path, case: dict) -> None:
    result = BundleValidator().validate(_bundle(tmp_path, case["manifest"]))
    assert result.manifest is None
    assert result.issues == case["issues"]


def test_every_issue_keeps_the_message_callers_match_on() -> None:
    assert CASES, "no vectors loaded"
    for case in CASES:
        assert all(issue.startswith(PREFIX) for issue in case["issues"]), case["name"]


def test_a_manifest_with_nothing_to_name_gets_the_bare_message() -> None:
    # The pass only runs after the typed decode failed; when it finds nothing it says what the
    # validator always said rather than nothing at all.
    fixture = (ROOT / "Conformance" / "fixtures" / "sample-1.2.mem" / "manifest.json").read_bytes()
    assert manifest_issues(fixture) == [PREFIX]
    assert manifest_error(fixture) == PREFIX


def test_shipped_fixtures_are_unaffected() -> None:
    for name in ("sample.mem", "sample-1.1.mem", "sample-1.2.mem"):
        result = BundleValidator().validate(ROOT / "Conformance" / "fixtures" / name)
        assert result.ok and result.manifest is not None, (name, result.issues)


def test_import_says_what_is_wrong_instead_of_raising_a_bare_type_error(tmp_path: Path) -> None:
    bundle = _bundle(tmp_path, LOOKALIKE["manifest"])
    with pytest.raises(ValueError) as caught:
        BundleImporter().import_bundle(InMemoryStore(), bundle, reembed=False)
    message = str(caught.value)
    assert message.startswith(f"{PREFIX}: missing required field(s): generator, conformanceLevel")
    assert '`format` must be the semver of the on-disk format, for example "1.2.0" (found "portable-memory")' in message
    assert message.count(PREFIX) == 1, "one line: the prefix once, the problems after it"


def test_cli_validate_and_inspect_point_at_the_spec(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    bundle = str(_bundle(tmp_path, LOOKALIKE["manifest"]))
    for command in ("validate", "inspect"):
        assert main([command, bundle]) == 1
        err = capsys.readouterr().err
        assert "missing required field(s): generator" in err
        assert "hint: spec §3 defines the manifest" in err and "#3-the-manifest" in err


def test_cli_render_exits_cleanly_on_a_manifest_that_does_not_parse(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    assert main(["render", str(_bundle(tmp_path, LOOKALIKE["manifest"]))]) == 2
    err = capsys.readouterr().err
    assert err.startswith(f"error: {PREFIX}: missing required field(s)") and "Traceback" not in err


def test_the_hint_is_only_for_manifest_problems(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    # A parseable manifest with a tampered data file: an integrity issue, no manifest hint.
    src = ROOT / "Conformance" / "fixtures" / "sample-1.2.mem"
    import shutil
    dst = tmp_path / "tampered.mem"; shutil.copytree(src, dst)
    target = next((dst / "items").glob("*.jsonl")); target.write_bytes(target.read_bytes() + b"\n")
    assert main(["validate", str(dst)]) == 1
    err = capsys.readouterr().err
    assert "checksum mismatch" in err and "hint:" not in err
