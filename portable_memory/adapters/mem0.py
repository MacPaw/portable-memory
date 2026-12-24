"""mem0 (https://github.com/mem0ai/mem0) ingest adapter and writer.

Mirrors the Swift ``Mem0Adapter`` (Sources/PortableMemory/Adapters/Mem0Adapter.swift):
maps a mem0 export — a bare JSON array, or ``{"results":[...]}`` / ``{"memories":[...]}``
/ ``{"data":[...]}`` (the platform's paginated envelope also wraps ``results``) — onto
portable episodes. The format is a superset container, so whatever mem0 models that the
portable schema doesn't is preserved in ``metadata`` (namespaced ``mem0_*``) rather than
dropped; a later ``.mem`` export stays lossless. That includes a generic sweep of any
top-level key the mapping doesn't recognize (``score``, ``immutable``, ``memory_type``,
future platform fields, …).

mem0's promoted per-memory keys (OSS ``promoted_payload_keys``) are ``user_id``,
``agent_id``, ``run_id``, ``actor_id``, ``role``, ``attributed_to``, and
``expiration_date`` — all read here; ``expiration_date`` (normalized ``YYYY-MM-DD``)
additionally maps onto the episode's own ``expiration_date``. Graph ``relations``
(returned alongside ``results`` when graph memory is enabled) are NOT mapped in v1 —
adapters return episodes only; entity/edge promotion is a possible follow-up.

:class:`Mem0Adapter` / :func:`parse_episodes` are pure (foreign bytes/JSON to
``list[PortableEpisode]`` with no store or I/O). :class:`Mem0Writer` is the outbound
counterpart that pushes bundles or stores to a :class:`Mem0ClientProtocol` instance,
and :func:`load_mem0_client` lazily imports the optional ``mem0ai`` dependency.
"""
from __future__ import annotations

import json
import os
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Callable, Protocol, runtime_checkable

from .._codec import canonical_json, format_timestamp, parse_timestamp
from ..importer import BundleImporter
from ..inmemory import InMemoryStore
from ..records import ClaimClass, PortableEpisode, PortableFact

if TYPE_CHECKING:  # pragma: no cover
    from ..store import PortableMemoryStore

__all__ = [
    "Mem0Adapter",
    "Mem0ClientProtocol",
    "Mem0PushReport",
    "Mem0Writer",
    "load_mem0_client",
    "parse_episodes",
]


class Mem0Adapter:
    """Maps a mem0 export onto portable episodes.

    Missing/extra fields are handled gracefully; the original ``id``, ``hash``, role,
    and the various actor ids are preserved into episode ``metadata``.
    """

    @staticmethod
    def parse_episodes(data: bytes | str | dict) -> list[PortableEpisode]:
        """Parse a mem0 export into portable episodes.

        Accepts the already-decoded ``dict`` (or ``list``) as well as raw ``bytes`` /
        ``str`` JSON — the Swift API takes ``Data`` only, but Python callers routinely
        hold a parsed object, so we accept both without changing the mapping.
        """
        if isinstance(data, (bytes, bytearray, str)):
            root: Any = json.loads(data)
        else:
            root = data

        # A bare array, or one of the known envelope keys wrapping the array. Anything
        # else (or a missing/mistyped envelope) yields no items rather than raising —
        # mirrors the Swift adapter's tolerant shape handling.
        if isinstance(root, list):
            items = root
        elif isinstance(root, dict):
            items = (
                _as_object_list(root.get("results"))
                or _as_object_list(root.get("memories"))
                or _as_object_list(root.get("data"))
            )
        else:
            items = []

        # Swift builds the ISO-8601 parsers once per call for large exports; the
        # foundation's ``parse_timestamp`` is cheap, so we just wrap it in a lenient
        # closure that returns ``None`` for missing/unparseable input (Swift returns nil
        # from the failed-both-formatters path, which the call sites already tolerate).
        def parse(s: Any) -> datetime | None:
            if not isinstance(s, str) or not s:
                return None
            try:
                return parse_timestamp(s)
            except ValueError:
                return None

        episodes: list[PortableEpisode] = []
        for item in items:
            if not isinstance(item, dict):
                continue  # compactMap drops non-object entries
            ep = _map_one(item, parse)
            if ep is not None:
                episodes.append(ep)
        return episodes


def _as_object_list(value: Any) -> list[dict]:
    """Return ``value`` when it's a list of dicts, else ``[]`` (mirrors the Swift
    ``as? [[String: Any]]`` casts, which fail-to-nil on a mistyped envelope)."""
    if isinstance(value, list) and all(isinstance(e, dict) for e in value):
        return value
    return []


#: Top-level mem0 keys the mapping reads explicitly. Anything else is swept into
#: ``mem0_<key>`` metadata so no field a mem0 version emits is ever dropped.
_HANDLED_KEYS = frozenset({
    "memory", "text", "data", "role", "user_id", "agent_id", "actor_id", "run_id",
    "created_at", "updated_at", "metadata", "categories", "id", "hash",
    "attributed_to", "expiration_date",
})


def _map_one(
    o: dict,
    parse: Callable[[Any], "datetime | None"],
) -> PortableEpisode | None:
    """Map one mem0 record onto a portable episode, or ``None`` when it carries no text."""
    text = _first_str(o.get("memory"), o.get("text"), o.get("data")) or ""
    if not text.strip():
        return None  # nothing to remember

    role = _opt_str(o.get("role"))
    user_id = _opt_str(o.get("user_id"))
    agent_id = _opt_str(o.get("agent_id"))
    actor_id = _opt_str(o.get("actor_id"))
    run_id = _opt_str(o.get("run_id"))

    created = parse(o.get("created_at")) or datetime.now(timezone.utc)
    updated = parse(o.get("updated_at"))
    # mem0 normalizes expiration_date to date-only "YYYY-MM-DD"; the lenient parser
    # accepts it (midnight UTC). The raw string is also preserved in metadata below.
    expiration = parse(o.get("expiration_date"))

    # Actors in mem0's own precedence: user, then agent, then explicit actor. Only
    # non-empty ids are carried.
    actors = [a for a in (user_id, agent_id, actor_id) if a]

    # Foreign metadata first (stringified), then mem0 provenance overlaid. Provenance
    # keys only land when the value is a non-empty string, matching Swift.
    meta: dict[str, str] = {}
    raw_meta = o.get("metadata")
    if isinstance(raw_meta, dict):
        for k, v in raw_meta.items():
            meta[k] = _stringify(v)
    provenance = {
        "mem0_id": o.get("id"),
        "mem0_hash": o.get("hash"),
        "mem0_role": role,
        "mem0_user_id": user_id,
        "mem0_agent_id": agent_id,
        "mem0_actor_id": actor_id,
        "mem0_run_id": run_id,
        "mem0_created_at": o.get("created_at"),
        "mem0_updated_at": o.get("updated_at"),
        "mem0_attributed_to": o.get("attributed_to"),
        "mem0_expiration_date": o.get("expiration_date"),
    }
    for k, v in provenance.items():
        if isinstance(v, str) and v:
            meta[k] = v
    # Lossless sweep: any top-level key the mapping doesn't recognize (score, immutable,
    # memory_type, future platform fields, ...) is preserved as mem0_<key>. Nulls are
    # skipped — mem0 emits e.g. "expiration_date": null. setdefault so user metadata or
    # provenance that already claimed a key is never overwritten.
    for k, v in o.items():
        if k not in _HANDLED_KEYS and v is not None:
            meta.setdefault(f"mem0_{k}", _stringify(v))

    # Mirror Swift's `as? [String]`: a non-list (e.g. a bare string — which Python
    # would happily iterate char-by-char) or a list with non-string members maps to [].
    raw_categories = o.get("categories", [])
    categories = (
        raw_categories
        if isinstance(raw_categories, list) and all(isinstance(c, str) for c in raw_categories)
        else []
    )

    raw_id = _opt_str(o.get("id"))
    episode_id = raw_id or ("ep_" + uuid.uuid4().hex[:16])

    return PortableEpisode(
        id=episode_id,
        event_time=created,
        mention_time=updated or created,
        ingestion_time=created,
        # A message with a role came from a conversation; anything else is free text.
        source_type="chat" if role is not None else "text",
        source_id=raw_id,
        actors=actors,
        summary=text[:120],
        details=text,
        sensitivity="low",
        deleted_at=None,
        metadata=meta,
        context_id=run_id or None,
        categories=categories,
        importance=0.5,
        confidence=0.7,
        lifecycle_state="HOT",
        extraction_state="done",
        last_accessed=None,
        access_count=0,
        pinned=False,
        expiration_date=expiration,
        vault_refs=[],
        # Only chat-shaped roles map to a speaker; a bare "role" like "system" does not.
        speaker=role if role in ("user", "assistant") else None,
        # RFC-0003 §4: mem0 memories are LLM-extracted, hence `inferred`.
        claim_class=ClaimClass.INFERRED,
        asserted_by="agent:mem0",
    )


def _first_str(*values: Any) -> str | None:
    """First value that is a ``str`` (mirrors Swift's ``as? String`` cast chain)."""
    for v in values:
        if isinstance(v, str):
            return v
    return None


def _opt_str(value: Any) -> str | None:
    """A ``str`` value, or ``None`` (Swift ``o[k] as? String``)."""
    return value if isinstance(value, str) else None


def _stringify(v: Any) -> str:
    """Render a metadata value as a string, mirroring Swift's ``stringify``.

    - ``str`` passes through.
    - ``bool`` becomes ``"1"``/``"0"`` — ``JSONSerialization`` decodes JSON booleans to
      ``NSNumber``, whose ``stringValue`` is ``"1"``/``"0"``. Checked before ``int``
      because ``bool`` is an ``int`` subclass in Python.
    - other numbers use their string form (``NSNumber.stringValue``).
    - containers use canonical JSON (Swift uses ``JSONSerialization`` with sorted keys;
      the foundation's ``canonical_json`` is the byte-compatible equivalent).
    """
    if isinstance(v, str):
        return v
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        # ``canonical_json`` yields the shortest round-tripping form, matching Swift's
        # ``NSNumber.stringValue`` for the numeric cases mem0 produces.
        return canonical_json(v)
    if isinstance(v, (dict, list)):
        return canonical_json(v)
    return str(v)


#: Module-level alias so callers can ``from portable_memory.adapters.mem0 import
#: parse_episodes`` without going through the class.
parse_episodes = Mem0Adapter.parse_episodes


@runtime_checkable
class Mem0ClientProtocol(Protocol):
    """Minimal surface shared by ``mem0.Memory`` (OSS) and ``mem0.MemoryClient`` (platform)."""

    def add(self, messages: Any, **kwargs: Any) -> Any: ...

    def get_all(self, **kwargs: Any) -> Any: ...


@dataclass
class Mem0PushReport:
    """Counts returned by :class:`Mem0Writer`."""

    added_episodes: int = 0
    added_facts: int = 0
    skipped_idempotent: int = 0
    skipped_empty: int = 0


def load_mem0_client(*, platform: bool = False) -> Mem0ClientProtocol:
    """Lazily import ``mem0`` (optional ``[mem0]`` extra) and construct a client."""
    try:
        import mem0
    except ImportError as exc:  # pragma: no cover - exercised when [mem0] extra is absent
        raise ImportError(
            "Pushing to mem0 requires the 'mem0ai' package. "
            "Install it with: pip install portable-memory[mem0]"
        ) from exc
    if platform or os.environ.get("MEM0_API_KEY"):
        return mem0.MemoryClient()
    return mem0.Memory()


class _BundlePushStore(InMemoryStore):
    """InMemoryStore that also collects ``PortableFact`` rows during bundle import."""

    def __init__(self) -> None:
        super().__init__()
        self.facts: dict[str, PortableFact] = {}

    def import_fact(self, f: PortableFact) -> None:
        self.facts[f.id] = f

    def export_facts(self) -> list[PortableFact]:
        return [self.facts[k] for k in sorted(self.facts)]


def _extract_existing_ids(raw: Any) -> set[str]:
    """Collect portable/mem0 ids already present in a ``get_all()`` response."""
    if isinstance(raw, list):
        items = raw
    elif isinstance(raw, dict):
        items = (
            _as_object_list(raw.get("results"))
            or _as_object_list(raw.get("memories"))
            or _as_object_list(raw.get("data"))
        )
    else:
        items = []

    seen: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        meta = item.get("metadata")
        if isinstance(meta, dict):
            pid = _opt_str(meta.get("portable_id"))
            if pid:
                seen.add(pid)
        mid = _opt_str(item.get("id"))
        if mid:
            seen.add(mid)
    return seen


def _scope_kwargs(
    user_id: str | None,
    agent_id: str | None,
    run_id: str | None = None,
) -> dict[str, str]:
    kwargs: dict[str, str] = {}
    if user_id:
        kwargs["user_id"] = user_id
    if agent_id:
        kwargs["agent_id"] = agent_id
    if run_id:
        kwargs["run_id"] = run_id
    return kwargs


class Mem0Writer:
    """Write episodes (and optionally facts) from a ``.mem`` bundle or store into mem0.

    Always passes ``infer=False`` so records move verbatim without LLM re-extraction, and
    stamps ``portable_id`` plus provenance fields into ``metadata`` for idempotent re-runs
    and clean round-trips back through :class:`Mem0Adapter`.

    Scope policy: ``user_id`` <- explicit arg / ``--user-id`` -> ``metadata.mem0_user_id``
    -> ``actors[0]``; ``agent_id`` <- explicit arg / ``--agent-id`` -> ``metadata.mem0_agent_id``;
    ``run_id`` <- ``metadata.mem0_run_id`` -> ``context_id``.
    Set ``platform=True`` when writing to ``mem0.MemoryClient`` so idempotency probes use
    the platform's ``AND`` + nested ``metadata`` filter syntax instead of OSS flat filters.
    """

    @staticmethod
    def write_bundle(
        bundle_dir: str | os.PathLike[str],
        client: Mem0ClientProtocol,
        *,
        user_id: str | None = None,
        agent_id: str | None = None,
        include_facts: bool = False,
        platform: bool = False,
    ) -> Mem0PushReport:
        """Import a ``.mem`` bundle — a folder, or a ZIP archive of one — and push its
        records to ``client``."""
        store = _BundlePushStore()
        BundleImporter().import_bundle(store, bundle_dir, reembed=False)
        return Mem0Writer.write_store(
            store,
            client,
            user_id=user_id,
            agent_id=agent_id,
            include_facts=include_facts,
            platform=platform,
        )

    @staticmethod
    def write_store(
        store: PortableMemoryStore,
        client: Mem0ClientProtocol,
        *,
        user_id: str | None = None,
        agent_id: str | None = None,
        include_facts: bool = False,
        platform: bool = False,
    ) -> Mem0PushReport:
        """Push records from a :class:`PortableMemoryStore` into ``client``."""
        report = Mem0PushReport()
        seen_keys: set[tuple[tuple[tuple[str, str], ...], str]] = set()

        for ep in store.export_episodes():
            if not ep.details or not ep.details.strip():
                report.skipped_empty += 1
                continue

            eff_user = user_id or _opt_str(ep.metadata.get("mem0_user_id")) or (
                ep.actors[0] if ep.actors else None
            )
            eff_agent = agent_id or _opt_str(ep.metadata.get("mem0_agent_id"))
            eff_run = _opt_str(ep.metadata.get("mem0_run_id")) or ep.context_id
            scope = _scope_kwargs(eff_user, eff_agent, eff_run)
            if not scope:
                raise ValueError(
                    f"Episode {ep.id!r} has no user_id, agent_id, or run_id; "
                    "pass user_id= or agent_id= (CLI: --user-id / --agent-id)."
                )

            dedupe_key = (tuple(sorted(scope.items())), ep.id)
            if dedupe_key in seen_keys or _already_in_mem0(
                client, ep.id, scope, platform=platform
            ):
                seen_keys.add(dedupe_key)
                report.skipped_idempotent += 1
                continue

            meta = {k: v for k, v in ep.metadata.items() if not k.startswith("mem0_")}
            meta["portable_id"] = ep.id
            meta["eventTime"] = format_timestamp(ep.event_time)
            meta["sourceType"] = ep.source_type
            if ep.claim_class is not None:
                meta["claimClass"] = ep.claim_class
            if ep.asserted_by is not None:
                meta["assertedBy"] = ep.asserted_by

            client.add(ep.details, metadata=meta, infer=False, **scope)
            seen_keys.add(dedupe_key)
            report.added_episodes += 1

        if include_facts:
            for fact in store.export_facts():
                text = f"{fact.subject} {fact.predicate} {fact.obj}".strip()
                if not text:
                    report.skipped_empty += 1
                    continue

                scope = _scope_kwargs(user_id, agent_id)
                if not scope:
                    raise ValueError(
                        f"Fact {fact.id!r} has no user_id or agent_id; "
                        "pass user_id= or agent_id= (CLI: --user-id / --agent-id)."
                    )

                dedupe_key = (tuple(sorted(scope.items())), fact.id)
                if dedupe_key in seen_keys or _already_in_mem0(
                    client, fact.id, scope, platform=platform
                ):
                    seen_keys.add(dedupe_key)
                    report.skipped_idempotent += 1
                    continue

                fmeta: dict[str, str] = {
                    "portable_id": fact.id,
                    "recordKind": "fact",
                    "validFrom": format_timestamp(fact.t_valid_from),
                }
                if fact.claim_class is not None:
                    fmeta["claimClass"] = fact.claim_class
                if fact.asserted_by is not None:
                    fmeta["assertedBy"] = fact.asserted_by

                client.add(text, metadata=fmeta, infer=False, **scope)
                seen_keys.add(dedupe_key)
                report.added_facts += 1

        return report


def _already_in_mem0(
    client: Mem0ClientProtocol,
    portable_id: str,
    scope: dict[str, str],
    *,
    platform: bool = False,
) -> bool:
    if platform:
        filters: dict[str, Any] = {
            "AND": [{k: v} for k, v in scope.items()] + [{"metadata": {"portable_id": portable_id}}]
        }
        existing = _extract_existing_ids(client.get_all(filters=filters, page_size=1))
    else:
        filters = {**scope, "portable_id": portable_id}
        existing = _extract_existing_ids(client.get_all(filters=filters, top_k=1))
    return portable_id in existing
