"""Unit tests for :class:`portable_memory.adapters.mem0.Mem0Writer`."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from portable_memory import (
    BundleExporter,
    ClaimClass,
    InMemoryStore,
    PortableEpisode,
    PortableFact,
    PortableMemoryStore,
)
from portable_memory.adapters.mem0 import Mem0Adapter, Mem0ClientProtocol, Mem0Writer


class FakeMem0Client:
    """In-memory fake matching the shared ``Memory`` / ``MemoryClient`` contract."""

    def __init__(self, *, envelope: bool = True) -> None:
        self.calls: list[dict[str, Any]] = []
        self.items: list[dict[str, Any]] = []
        self.envelope = envelope

    def add(self, messages: Any, **kwargs: Any) -> dict[str, Any]:
        self.calls.append({"messages": messages, **kwargs})
        meta = dict(kwargs.get("metadata") or {})
        record_id = meta.get("portable_id") or f"mem0_{len(self.items)}"
        entry: dict[str, Any] = {
            "id": record_id,
            "memory": messages if isinstance(messages, str) else str(messages),
            "created_at": meta.get("eventTime") or meta.get("validFrom"),
            "metadata": meta,
        }
        for scope in ("user_id", "agent_id", "run_id"):
            if scope in kwargs and kwargs[scope] is not None:
                entry[scope] = kwargs[scope]
        self.items.append(entry)
        return {"results": [entry]}

    def get_all(self, **kwargs: Any) -> Any:
        user_id = kwargs.get("user_id")
        agent_id = kwargs.get("agent_id")
        filtered = [
            item
            for item in self.items
            if (user_id is None or item.get("user_id") == user_id)
            and (agent_id is None or item.get("agent_id") == agent_id)
        ]
        return {"results": filtered} if self.envelope else filtered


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
        summary=details[:80],
        details=details,
        sensitivity="low",
        metadata=metadata or {"topic": "travel"},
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


def test_fake_client_satisfies_protocol() -> None:
    assert isinstance(FakeMem0Client(), Mem0ClientProtocol)


def test_write_store_episodes_metadata_and_infer_false() -> None:
    store = InMemoryStore()
    ep1 = _episode("ep_1", "Prefers dark mode in every editor")
    ep2 = _episode("ep_2", "   ")  # blank — skipped
    store.import_episode(ep1, None)
    store.import_episode(ep2, None)

    client = FakeMem0Client()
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


def test_write_store_idempotent_across_reruns() -> None:
    store = InMemoryStore()
    store.import_episode(_episode("ep_idem", "Uses Python 3.12"), None)
    client = FakeMem0Client(envelope=False)

    first = Mem0Writer.write_store(store, client)
    second = Mem0Writer.write_store(store, client)

    assert first.added_episodes == 1
    assert second.added_episodes == 0
    assert second.skipped_idempotent == 1
    assert len(client.calls) == 1


def test_write_store_facts_opt_in_only() -> None:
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
    store = _FactStore([_episode("ep_1", "Likes morning tea")], [fact])

    client_default = FakeMem0Client()
    r1 = Mem0Writer.write_store(store, client_default)
    assert r1.added_episodes == 1 and r1.added_facts == 0

    client_with_facts = FakeMem0Client()
    r2 = Mem0Writer.write_store(store, client_with_facts, user_id="u1", include_facts=True)
    assert r2.added_episodes == 1 and r2.added_facts == 1
    fact_call = client_with_facts.calls[1]
    assert fact_call["messages"] == "Alice prefers tea"
    assert fact_call["infer"] is False
    assert fact_call["metadata"]["portable_id"] == "fact_1"
    assert fact_call["metadata"]["recordKind"] == "fact"
    assert fact_call["metadata"]["validFrom"] == "2026-05-10T14:30:00Z"
    assert fact_call["metadata"]["claimClass"] == "inferred"
    assert fact_call["metadata"]["assertedBy"] == "agent:extractor"

    # Re-running with facts skips both episode and fact cleanly.
    r3 = Mem0Writer.write_store(store, client_with_facts, user_id="u1", include_facts=True)
    assert r3.added_episodes == 0 and r3.added_facts == 0 and r3.skipped_idempotent == 2


def test_round_trip_bundle_to_mem0_and_back(tmp_path: Path) -> None:
    src = InMemoryStore(generator="test/1.0")
    src.import_episode(_episode("ep_rt_1", "Builds AI developer tools", metadata={"lang": "py"}), None)
    src.import_episode(_episode("ep_rt_2", "Allergic to peanuts", source_type="note"), None)

    bundle = tmp_path / "rt.mem"
    BundleExporter().export(src, bundle)

    client = FakeMem0Client()
    report = Mem0Writer.write_bundle(bundle, client)
    assert report.added_episodes == 2

    round_tripped = Mem0Adapter.parse_episodes(client.get_all())
    by_id = {e.id: e for e in round_tripped}
    assert set(by_id) == {"ep_rt_1", "ep_rt_2"}
    assert by_id["ep_rt_1"].details == "Builds AI developer tools"
    assert by_id["ep_rt_1"].metadata["portable_id"] == "ep_rt_1"
    assert by_id["ep_rt_1"].metadata["sourceType"] == "chat"
    assert by_id["ep_rt_1"].metadata["claimClass"] == "asserted"
    assert by_id["ep_rt_1"].metadata["lang"] == "py"
    assert by_id["ep_rt_2"].details == "Allergic to peanuts"
    assert by_id["ep_rt_2"].metadata["sourceType"] == "note"

    # Second push of the same bundle adds nothing.
    again = Mem0Writer.write_bundle(bundle, client)
    assert again.added_episodes == 0 and again.skipped_idempotent == 2
