"""RFC-0004 (Draft) — digest-addressed tombstones: the draft's own claims, checked.

Two things in ``Spec/rfcs/0004-digest-addressed-tombstones.md`` are testable before anything is
implemented: the test vectors of §4, recomputed here with the standard library exactly as the
RFC's reference computation does, and the compatibility claim of §5 — that a format 1.2 reader
(this SDK today) decodes a tombstone whose ``targetID`` is a digest token, stores it, and
re-exports it byte for byte, signed or not. That claim is why the RFC adds no field."""
from __future__ import annotations

import hashlib
import hmac
import json
import re
from datetime import datetime, timezone
from pathlib import Path

from portable_memory import BundleExporter, BundleImporter, BundleValidator
from portable_memory._codec import from_wire
from portable_memory.inmemory import InMemoryStore
from portable_memory.signing import PortableSigningKey, sign_tombstone, tombstone_signature_valid
from portable_memory.tombstone import Tombstone, TombstoneOp

from conftest import ep

ROOT = Path(__file__).resolve().parents[1]
RFC = (ROOT / "Spec" / "rfcs" / "0004-digest-addressed-tombstones.md").read_text(encoding="utf-8")
SALT = "000102030405060708090a0b0c0d0e0f"
KEY = bytes(range(32))
TOKEN = re.compile(r"^digest:(id|text):(sha256:[0-9a-f]{32}|hmac-sha256:[A-Za-z0-9._-]{1,64}):[0-9a-f]{64}$")


def message(kind: str, value: str) -> bytes:
    return kind.encode("utf-8") + b"\n" + value.encode("utf-8")


def salted(scope: str, kind: str, value: str, salt_hex: str) -> str:
    digest = hashlib.sha256(bytes.fromhex(salt_hex) + message(kind, value)).hexdigest()
    return f"digest:{scope}:sha256:{salt_hex}:{digest}"


def keyed(scope: str, kind: str, value: str, key_id: str, key: bytes) -> str:
    digest = hmac.new(key, message(kind, value), hashlib.sha256).hexdigest()
    return f"digest:{scope}:hmac-sha256:{key_id}:{digest}"


def _vectors() -> dict[str, str]:
    preference = json.dumps({"key": "units", "value": "metric"}, sort_keys=True, separators=(",", ":"))
    identity = hashlib.sha256(preference.encode("utf-8")).hexdigest()
    return {
        "V1": salted("id", "episode", "ep_01J9X2K7", SALT),
        "V2": keyed("id", "episode", "ep_01J9X2K7", "vault-2026", KEY),
        "V3": salted("text", "fact", "Prefers tea in the morning", SALT),
        "V4": keyed("text", "episode", "Café at nine — bring the blue folder", "vault-2026", KEY),
        "V5": salted("id", "preference", identity, SALT),
    }


def test_the_rfc_quotes_the_tokens_its_reference_computation_gives() -> None:
    for name, token in _vectors().items():
        assert TOKEN.match(token), name
        assert token in RFC, f"{name}: the RFC does not quote {token}"


def test_the_rfc_states_the_grammar_this_test_uses_and_ordinary_ids_do_not_match_it() -> None:
    assert TOKEN.pattern in RFC
    for ordinary in ("ep_01J9X2K7", "tx_0123456789abcdef01234567", "user:alice@example.com",
                     "550e8400-e29b-41d4-a716-446655440000", "digest:id:sha256:00:ab"):
        assert not TOKEN.match(ordinary), ordinary


def _hop(tmp_path: Path, tombstone: Tombstone) -> tuple[bytes, bytes, InMemoryStore]:
    """Export a store holding one episode and ``tombstone``; import the bundle into a second
    store, as an intermediary would; export that. Returns both tombstone files and the store."""
    first = InMemoryStore(generator="producer/1.0")
    first.import_episode(ep("ep_keep", "kept"), None)
    first.apply_tombstone(tombstone)
    a, b = tmp_path / "a.mem", tmp_path / "b.mem"
    BundleExporter().export(first, a)
    assert BundleValidator().validate(a).ok
    hop = InMemoryStore(generator="intermediary/1.2")
    BundleImporter().import_bundle(hop, a, reembed=False)
    BundleExporter().export(hop, b)
    return (a / "audit" / "tombstones.jsonl").read_bytes(), (b / "audit" / "tombstones.jsonl").read_bytes(), hop


def _digest_tombstone() -> Tombstone:
    return Tombstone(id="tomb_d1", op=TombstoneOp.DELETE, target_kind="episode", target_id=_vectors()["V1"],
                     deleted_at=datetime(2026, 12, 17, tzinfo=timezone.utc), actor="actor_7c3f")


def test_a_1_2_reader_stores_and_forwards_a_digest_addressed_tombstone_byte_for_byte(tmp_path: Path) -> None:
    before, after, hop = _hop(tmp_path, _digest_tombstone())
    assert before == after
    assert json.loads(after)["targetID"] == _vectors()["V1"]
    assert sorted(hop.episodes) == ["ep_keep"]  # to a 1.2 reader the token is an id that matches nothing


def test_a_signed_digest_addressed_tombstone_still_verifies_after_the_hop(tmp_path: Path) -> None:
    key = PortableSigningKey(bytes(range(32)))
    before, after, _ = _hop(tmp_path, sign_tombstone(_digest_tombstone(), key))
    assert before == after
    assert tombstone_signature_valid(from_wire(Tombstone, json.loads(after)), [key.verifying_key])
