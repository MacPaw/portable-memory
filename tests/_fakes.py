"""Shared test doubles."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any


class FakeMem0Client:
    """Behaves like mem0ai 2.x: UUID ids, scope required, filters= on get_all, top_k cap."""

    def __init__(self, *, envelope: bool = True) -> None:
        self.items: list[dict[str, Any]] = []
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
        self.calls.append(
            {
                "messages": messages,
                "user_id": user_id,
                "agent_id": agent_id,
                "run_id": run_id,
                "metadata": metadata,
                "infer": infer,
                **kw,
            }
        )
        item: dict[str, Any] = {
            "id": str(uuid.uuid4()),
            "memory": messages,
            "metadata": dict(metadata or {}),
            "user_id": user_id,
            "agent_id": agent_id,
            "run_id": run_id,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        self.items.append(item)
        return {"results": [{"id": item["id"], "memory": messages, "event": "ADD"}]}

    def get_all(
        self,
        *,
        filters: dict[str, Any] | None = None,
        top_k: int = 20,
        **kwargs: Any,
    ) -> Any:
        if kwargs.keys() & {"user_id", "agent_id", "run_id", "app_id"}:
            raise ValueError(
                "Top-level entity parameters are not supported in get_all(). Use filters=... instead."
            )
        f = dict(filters or {})
        if not any(k in f for k in ("user_id", "agent_id", "run_id")):
            raise ValueError("filters must contain at least one of: user_id, agent_id, run_id")
        meta_f = f.pop("metadata", None) or {}
        res = [
            i
            for i in self.items
            if all(i.get(k) == v for k, v in f.items())
            and all(i["metadata"].get(k) == v for k, v in meta_f.items())
        ]
        page = res[:top_k]
        return {"results": page} if self.envelope else page
