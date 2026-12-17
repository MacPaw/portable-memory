"""Why a ``manifest.json`` does not parse, in words an implementer can act on.

The typed decode (``from_wire(MemManifest, …)``) stops at the first problem and can only say
that it failed. This pass runs after such a failure and names every problem it can: required
fields that are missing, fields of the wrong JSON type, and values outside what the spec
allows (§3). It never runs for a manifest that decodes.

Every issue starts with ``manifest.json does not parse`` — the single message both reference
validators returned before they named the cause — so code that matches on that text keeps
working. The Swift SDK reports the same issues in the same words; the shared vectors
``Conformance/vectors/manifest-diagnostics.json`` pin them.
"""
from __future__ import annotations

import json
import re
from typing import Any, Callable

from ._codec import parse_timestamp

__all__ = ["PREFIX", "manifest_issues", "manifest_error"]

#: The start of every issue this module returns.
PREFIX = "manifest.json does not parse"

#: The fields every manifest carries, in the order the spec lists them (§3).
_REQUIRED = (
    "format", "generator", "conformanceLevel", "createdAt", "exportMode", "schemaVersion",
    "embeddingModel", "embeddingDim", "embeddingsIncluded", "capabilities", "counts", "files",
)
_SEMVER = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
_LEVELS = ("L0", "L1", "L2", "L3")
_MODES = ("full", "incremental")
_EXAMPLE_TIME = "2026-06-30T00:00:00Z"
_FOUND_LIMIT = 40  # code points of an offending value that are shown


def _found(value: str) -> str:
    shown = value if len(value) <= _FOUND_LIMIT else value[:_FOUND_LIMIT] + "…"
    return f'(found "{shown}")'


def _is_integer(value: Any) -> bool:
    if isinstance(value, bool):  # bool is an int subclass; JSON true/false is not a number
        return False
    return isinstance(value, int) or (isinstance(value, float) and value.is_integer())


def _is_timestamp(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    try:
        parse_timestamp(value)
    except ValueError:
        return False
    return True


# Each check returns what is wrong with a present, non-null value, or None when it is fine.

def _string(value: Any) -> str | None:
    return None if isinstance(value, str) else "must be a string"


def _integer(value: Any) -> str | None:
    return None if _is_integer(value) else "must be an integer"


def _boolean(value: Any) -> str | None:
    return None if isinstance(value, bool) else "must be a boolean"


def _strings(value: Any) -> str | None:
    ok = isinstance(value, list) and all(isinstance(x, str) for x in value)
    return None if ok else "must be an array of strings"


def _format(value: Any) -> str | None:
    if not isinstance(value, str):
        return "must be a string"
    if _SEMVER.fullmatch(value):
        return None
    return f'must be the semver of the on-disk format, for example "1.2.0" {_found(value)}'


def _level(value: Any) -> str | None:
    if not isinstance(value, str):
        return "must be a string"
    return None if value in _LEVELS else f"must be one of L0, L1, L2, L3 {_found(value)}"


def _mode(value: Any) -> str | None:
    if not isinstance(value, str):
        return "must be a string"
    return None if value in _MODES else f'must be "full" or "incremental" {_found(value)}'


def _timestamp(value: Any) -> str | None:
    if _is_timestamp(value):
        return None
    problem = f'must be an RFC 3339 timestamp, for example "{_EXAMPLE_TIME}"'
    return f"{problem} {_found(value)}" if isinstance(value, str) else problem


def _counts(value: Any) -> str | None:
    ok = isinstance(value, dict) and all(_is_integer(v) for v in value.values())
    return None if ok else "must be an object of integer counts"


def _files(value: Any) -> str | None:
    ok = isinstance(value, list) and all(
        isinstance(f, dict)
        and isinstance(f.get("path"), str)
        and isinstance(f.get("sha256"), str)
        and _is_integer(f.get("bytes"))
        for f in value
    )
    return None if ok else "must be an array of {path, sha256, bytes} entries"


def _coverage(value: Any) -> str | None:
    ok = isinstance(value, dict) and _is_timestamp(value.get("from")) and _is_timestamp(value.get("to"))
    return None if ok else "must be an object with RFC 3339 `from` and `to`"


#: Checked in this order, which is the order issues are reported in: the required fields as
#: the spec lists them, then the optional ones.
_CHECKS: tuple[tuple[str, Callable[[Any], "str | None"]], ...] = (
    ("format", _format),
    ("generator", _string),
    ("conformanceLevel", _level),
    ("createdAt", _timestamp),
    ("exportMode", _mode),
    ("schemaVersion", _integer),
    ("embeddingModel", _string),
    ("embeddingDim", _integer),
    ("embeddingsIncluded", _boolean),
    ("capabilities", _strings),
    ("counts", _counts),
    ("files", _files),
    ("since", _timestamp),
    ("specURL", _string),
    ("coverage", _coverage),
    ("scopes", _strings),
    ("bundleDigest", _string),
)


def manifest_issues(raw: bytes) -> list[str]:
    """The issues to report for manifest bytes that did not decode into a ``MemManifest``.

    One issue for the missing required fields, then one per field that is present but wrong.
    When nothing can be named, the bare :data:`PREFIX` — what the validator always said.
    """
    try:
        root = json.loads(raw)
    except ValueError:  # JSONDecodeError and UnicodeDecodeError are both ValueErrors
        return [f"{PREFIX}: not valid JSON"]
    if not isinstance(root, dict):
        return [f"{PREFIX}: the top level must be a JSON object"]

    problems: list[str] = []
    # A null counts as absent, as it does for the decoder.
    missing = [key for key in _REQUIRED if root.get(key) is None]
    if missing:
        problems.append("missing required field(s): " + ", ".join(missing))
    for key, check in _CHECKS:
        value = root.get(key)
        if value is None:
            continue
        problem = check(value)
        if problem is not None:
            problems.append(f"`{key}` {problem}")
    return [f"{PREFIX}: {problem}" for problem in problems] or [PREFIX]


def manifest_error(raw: bytes) -> str:
    """The same diagnosis as one line, for an exception message."""
    details = [issue[len(PREFIX) + 2:] for issue in manifest_issues(raw) if len(issue) > len(PREFIX)]
    return f"{PREFIX}: " + "; ".join(details) if details else PREFIX
