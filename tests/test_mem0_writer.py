"""Unit tests for :class:`portable_memory.adapters.mem0.Mem0Writer`."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from _fakes import OSSLikeMemory, PlatformLikeMemoryClient
from portable_memory import (
    BundleExporter,
    ClaimClass,
    InMemoryStore,
    PortableEpisode,
    PortableFact,
    PortableMemoryStore,
)
from portable_memory.adapters.mem0 import Mem0Adapter, Mem0ClientProtocol, Mem0Writer


class _FactStore(PortableMemoryStore):
    def __init__(self, episodes: list[PortableEpisode], facts: list[PortableFact]) -> None:
        self._episodes = episodes
        self._facts = facts

    def export_episodes(self) -> list[PortableEpisode]:
        return list(self._episodes)

    def export_facts(self) -> list[PortableFact]:
        return list(self._facts)


def _episode(
    ep_id: str,
    details: str,
    *,
    source_type: str = "chat",
    actors: list[str] | None = None,
    context_id: str | None = None,
    metadata: dict[str, str] | None = None,
    claim_class: str | None = ClaimClass.ASSERTED,
    asserted_by: str | None = "user:night",
) -> PortableEpisode:
    t = datetime(2026, 5, 10, 14, 30, 0, tzinfo=timezone.utc)
    return PortableEpisode(
        id=ep_id,
        event_time=t,
        mention_time=t,
        ingestion_time=t,
        source_type=source_type,
        source_id=ep_id,
        actors=actors if actors is not None else ["user_alice"],
        context_id=context_id,
        summary=details[:80],
        details=details,
        sensitivity="low",
        metadata=metadata if metadata is not None else {"topic": "travel"},
        categories=[],
        importance=0.5,
        confidence=0.8,
        lifecycle_state="HOT",
        extraction_state="done",
        access_count=0,
        pinned=False,
        vault_refs=[],
        claim_class=claim_class,
        asserted_by=asserted_by,
    )


def _row_count(client: OSSLikeMemory | PlatformLikeMemoryClient) -> int:
    return len(client.rows) if isinstance(client, OSSLikeMemory) else len(client.items)


def test_fake_clients_satisfy_protocol() -> None:
    assert isinstance(OSSLikeMemory(), Mem0ClientProtocol)
    assert isinstance(PlatformLikeMemoryClient(), Mem0ClientProtocol)


def test_write_store_episodes_metadata_and_infer_false() -> None:
    store = InMemoryStore()
    store.import_episode(_episode("ep_1", "Prefers dark mode in every editor"), None)
    store.import_episode(_episode("ep_2", "   "), None)

    client = OSSLikeMemory()
    report = Mem0Writer.write_store(store, client)

    assert report.added_episodes == 1
    assert report.added_facts == 0
    assert report.skipped_empty == 1
    assert report.skipped_idempotent == 0

    call = client.calls[0]
    assert call["messages"] == "Prefers dark mode in every editor"
    assert call["infer"] is False
    assert call["user_id"] == "user_alice"
    meta = call["metadata"]
    assert meta["portable_id"] == "ep_1"
    assert meta["eventTime"] == "2026-05-10T14:30:00Z"
    assert meta["sourceType"] == "chat"
    assert meta["claimClass"] == "asserted"
    assert meta["assertedBy"] == "user:night"
    assert meta["topic"] == "travel"


def test_write_store_strips_prior_mem0_metadata_keys() -> None:
    store = InMemoryStore()
    ep = _episode(
        "ep_repush",
        "Lives in Kyoto",
        actors=[],
        metadata={
            "mem0_id": "old-mem0-uuid",
            "mem0_hash": "oldhash",
            "mem0_created_at": "2024-01-01T00:00:00Z",
            "mem0_user_id": "alice_from_old",
            "custom": "kept",
        },
    )
    store.import_episode(ep, None)

    client = OSSLikeMemory()
    report = Mem0Writer.write_store(store, client)

    assert report.added_episodes == 1
    call = client.calls[0]
    assert call["user_id"] == "alice_from_old"
    assert not any(k.startswith("mem0_") for k in call["metadata"])
    assert call["metadata"]["portable_id"] == "ep_repush"
    assert call["metadata"]["custom"] == "kept"


def test_write_store_requires_scope() -> None:
    store = InMemoryStore()
    store.import_episode(_episode("ep_no_scope", "Orphan memory", actors=[], context_id=None), None)
    with pytest.raises(ValueError, match="user_id, agent_id, or run_id"):
        Mem0Writer.write_store(store, OSSLikeMemory())


@pytest.mark.parametrize(
    ("client_factory", "platform"),
    [(OSSLikeMemory, False), (PlatformLikeMemoryClient, True)],
)
def test_write_store_idempotent_beyond_top_k_and_per_episode_scope(
    client_factory: type[OSSLikeMemory] | type[PlatformLikeMemoryClient],
    platform: bool,
) -> None:
    store = InMemoryStore()
    for i in range(25):
        actor = f"user_{i % 3}"
        store.import_episode(_episode(f"ep_{i:02d}", f"Memory #{i}", actors=[actor]), None)

    client = client_factory()
    first = Mem0Writer.write_store(store, client, platform=platform)
    second = Mem0Writer.write_store(store, client, platform=platform)

    assert first.added_episodes == 25
    assert second.added_episodes == 0
    assert second.skipped_idempotent == 25
    assert _row_count(client) == 25


@pytest.mark.parametrize(
    ("client_factory", "platform"),
    [(OSSLikeMemory, False), (PlatformLikeMemoryClient, True)],
)
def test_write_bundle_with_facts_opt_in(
    tmp_path: Path,
    client_factory: type[OSSLikeMemory] | type[PlatformLikeMemoryClient],
    platform: bool,
) -> None:
    t = datetime(2026, 5, 10, 14, 30, 0, tzinfo=timezone.utc)
    fact = PortableFact(
        id="fact_1",
        episode_id="ep_1",
        subject="Alice",
        predicate="prefers",
        obj="tea",
        text="Alice prefers tea",
        t_valid_from=t,
        confidence=0.9,
        importance=0.6,
        created_at=t,
        claim_class=ClaimClass.INFERRED,
        asserted_by="agent:extractor",
    )
    src = _FactStore([_episode("ep_1", "Likes morning tea")], [fact])
    bundle = tmp_path / "facts.mem"
    BundleExporter().export(src, bundle)

    client_default = client_factory()
    r1 = Mem0Writer.write_bundle(bundle, client_default, user_id="u1", platform=platform)
    assert r1.added_episodes == 1 and r1.added_facts == 0

    client_with_facts = client_factory()
    r2 = Mem0Writer.write_bundle(
        bundle, client_with_facts, user_id="u1", include_facts=True, platform=platform
    )
    assert r2.added_episodes == 1 and r2.added_facts == 1
    fact_call = client_with_facts.calls[1]
    assert fact_call["messages"] == "Alice prefers tea"
    assert fact_call["infer"] is False
    assert fact_call["metadata"]["portable_id"] == "fact_1"
    assert fact_call["metadata"]["recordKind"] == "fact"
    assert fact_call["metadata"]["validFrom"] == "2026-05-10T14:30:00Z"
    assert fact_call["metadata"]["claimClass"] == "inferred"
    assert fact_call["metadata"]["assertedBy"] == "agent:extractor"

    r3 = Mem0Writer.write_bundle(
        bundle, client_with_facts, user_id="u1", include_facts=True, platform=platform
    )
    assert r3.added_episodes == 0 and r3.added_facts == 0 and r3.skipped_idempotent == 2


@pytest.mark.parametrize(
    ("client_factory", "platform"),
    [(OSSLikeMemory, False), (PlatformLikeMemoryClient, True)],
)
def test_round_trip_bundle_to_mem0_and_back(
    tmp_path: Path,
    client_factory: type[OSSLikeMemory] | type[PlatformLikeMemoryClient],
    platform: bool,
) -> None:
    src = InMemoryStore(generator="test/1.0")
    src.import_episode(_episode("ep_rt_1", "Builds AI developer tools", metadata={"lang": "py"}), None)
    src.import_episode(_episode("ep_rt_2", "Allergic to peanuts", source_type="note"), None)

    bundle = tmp_path / "rt.mem"
    BundleExporter().export(src, bundle)

    client = client_factory()
    report = Mem0Writer.write_bundle(bundle, client, platform=platform)
    assert report.added_episodes == 2

    round_tripped = Mem0Adapter.parse_episodes(client.get_all(filters={"user_id": "user_alice"}))
    by_portable_id = {e.metadata["portable_id"]: e for e in round_tripped}
    assert set(by_portable_id) == {"ep_rt_1", "ep_rt_2"}
    assert by_portable_id["ep_rt_1"].details == "Builds AI developer tools"
    assert by_portable_id["ep_rt_1"].metadata["eventTime"] == "2026-05-10T14:30:00Z"
    assert by_portable_id["ep_rt_1"].metadata["sourceType"] == "chat"
    assert by_portable_id["ep_rt_1"].metadata["claimClass"] == "asserted"
    assert by_portable_id["ep_rt_1"].metadata["assertedBy"] == "user:night"
    assert by_portable_id["ep_rt_1"].metadata["lang"] == "py"
    assert by_portable_id["ep_rt_2"].details == "Allergic to peanuts"
    assert by_portable_id["ep_rt_2"].metadata["sourceType"] == "note"

    again = Mem0Writer.write_bundle(bundle, client, platform=platform)
    assert again.added_episodes == 0 and again.skipped_idempotent == 2
