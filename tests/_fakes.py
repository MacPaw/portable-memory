"""Shared test doubles mirroring mem0ai 2.x OSS and platform semantics."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

_OSS_CORE = frozenset({
    "data",
    "hash",
    "created_at",
    "updated_at",
    "user_id",
    "agent_id",
    "run_id",
    "actor_id",
    "role",
    "attributed_to",
    "expiration_date",
})

_ENTITY_KWARGS = frozenset({"user_id", "agent_id", "run_id", "app_id"})
_SCOPE_KEYS = frozenset({"user_id", "agent_id", "run_id"})
_PLATFORM_FILTER_KEYS = frozenset({"user_id", "agent_id", "run_id", "app_id", "AND", "OR", "NOT", "metadata"})


class OSSLikeMemory:
    """mem0ai 2.x OSS semantics: metadata flattened into the payload on add();
    get_all(filters=) matches payload keys flat; non-core payload keys come back nested under 'metadata'."""

    def __init__(self, *, envelope: bool = True) -> None:
        self.rows: list[tuple[str, dict[str, Any]]] = []
        self.calls: list[dict[str, Any]] = []
        self.envelope = envelope

    def add(
        self,
        messages: Any,
        *,
        user_id: str | None = None,
        agent_id: str | None = None,
        run_id: str | None = None,
        metadata: dict[str, Any] | None = None,
        infer: bool = True,
        **kw: Any,
    ) -> dict[str, Any]:
        if not (user_id or agent_id or run_id):
            raise ValueError(
                "At least one of 'user_id', 'agent_id', or 'run_id' must be provided."
            )
        self.calls.append({
            "messages": messages,
            "user_id": user_id,
            "agent_id": agent_id,
            "run_id": run_id,
            "metadata": metadata,
            "infer": infer,
            **kw,
        })
        payload = dict(metadata or {})
        payload.update({k: v for k, v in (("user_id", user_id), ("agent_id", agent_id), ("run_id", run_id)) if v})
        now = datetime.now(timezone.utc).isoformat()
        payload.update(data=messages, hash="h", created_at=now, updated_at=now)
        mid = str(uuid.uuid4())
        self.rows.append((mid, payload))
        return {"results": [{"id": mid, "memory": messages, "event": "ADD"}]}

    def get_all(
        self,
        *,
        filters: dict[str, Any] | None = None,
        top_k: int = 20,
        **kwargs: Any,
    ) -> Any:
        if kwargs.keys() & _ENTITY_KWARGS:
            raise ValueError(
                "Top-level entity parameters are not supported in get_all(). Use filters=... instead."
            )
        f = dict(filters or {})
        if not any(k in f for k in _SCOPE_KEYS):
            raise ValueError("filters must contain at least one of: user_id, agent_id, run_id")
        out: list[dict[str, Any]] = []
        for mid, p in self.rows:
            if all(not isinstance(v, dict) and p.get(k) == v for k, v in f.items()):
                item: dict[str, Any] = {
                    "id": mid,
                    "memory": p["data"],
                    "created_at": p["created_at"],
                    "updated_at": p["updated_at"],
                }
                item.update({k: p[k] for k in _SCOPE_KEYS if k in p})
                extra = {k: v for k, v in p.items() if k not in _OSS_CORE}
                if extra:
                    item["metadata"] = extra
                out.append(item)
        page = out[:top_k]
        return {"results": page} if self.envelope else page


class PlatformLikeMemoryClient:
    """mem0ai 2.x Platform semantics: AND-list filters with nested metadata, error on custom
    top-level filter keys or top_k, page/page_size pagination envelope."""

    def __init__(self) -> None:
        self.items: list[dict[str, Any]] = []
        self.calls: list[dict[str, Any]] = []

    def add(
        self,
        messages: Any,
        *,
        user_id: str | None = None,
        agent_id: str | None = None,
        run_id: str | None = None,
        metadata: dict[str, Any] | None = None,
        infer: bool = True,
        **kw: Any,
    ) -> dict[str, Any]:
        if not (user_id or agent_id or run_id):
            raise ValueError(
                "At least one of 'user_id', 'agent_id', or 'run_id' must be provided."
            )
        self.calls.append({
            "messages": messages,
            "user_id": user_id,
            "agent_id": agent_id,
            "run_id": run_id,
            "metadata": metadata,
            "infer": infer,
            **kw,
        })
        now = datetime.now(timezone.utc).isoformat()
        item: dict[str, Any] = {
            "id": str(uuid.uuid4()),
            "memory": messages,
            "metadata": dict(metadata or {}),
            "user_id": user_id,
            "agent_id": agent_id,
            "run_id": run_id,
            "created_at": now,
            "updated_at": now,
        }
        self.items.append(item)
        return {"results": [{"id": item["id"], "memory": messages, "event": "ADD"}]}

    def get_all(
        self,
        *,
        filters: dict[str, Any] | None = None,
        page: int = 1,
        page_size: int = 20,
        **kwargs: Any,
    ) -> dict[str, Any]:
        if kwargs.keys() & _ENTITY_KWARGS:
            raise ValueError(
                "Top-level entity parameters are not supported in get_all(). Use filters=... instead."
            )
        if "top_k" in kwargs:
            raise ValueError("Platform MemoryClient.get_all does not accept top_k; use page_size.")
        if kwargs:
            raise ValueError(f"Unsupported get_all parameters: {sorted(kwargs)}")
        f = dict(filters or {})
        unknown = set(f) - _PLATFORM_FILTER_KEYS
        if unknown:
            raise ValueError(f"Unsupported top-level filter keys in platform v2 filters: {sorted(unknown)}")

        matched = [item for item in self.items if _matches_platform_filter(item, f)]
        start = (page - 1) * page_size
        end = start + page_size
        results = matched[start:end]
        return {
            "count": len(matched),
            "next": f"?page={page + 1}" if end < len(matched) else None,
            "previous": f"?page={page - 1}" if page > 1 else None,
            "results": results,
        }


def _matches_platform_filter(item: dict[str, Any], f: dict[str, Any]) -> bool:
    for k, v in f.items():
        if k == "AND":
            if not isinstance(v, list) or not all(_matches_platform_filter(item, sub) for sub in v):
                return False
        elif k == "OR":
            if not isinstance(v, list) or not any(_matches_platform_filter(item, sub) for sub in v):
                return False
        elif k == "NOT":
            if not isinstance(v, list) or any(_matches_platform_filter(item, sub) for sub in v):
                return False
        elif k == "metadata":
            if not isinstance(v, dict):
                return False
            meta = item.get("metadata") or {}
            if not all(meta.get(mk) == mv for mk, mv in v.items()):
                return False
        else:
            if item.get(k) != v:
                return False
    return True
