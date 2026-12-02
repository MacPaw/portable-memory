"""Load a ``Conformance/fixtures`` generator script as a module.

Shared by the fixture tests so a path or loader problem fails with the path, not with an
``AttributeError`` on ``None``."""
from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

FIXTURES = Path(__file__).resolve().parents[1] / "Conformance" / "fixtures"


def load_generator(script: str) -> ModuleType:
    """Import ``Conformance/fixtures/<script>`` under its own stem and return the module."""
    path = FIXTURES / script
    spec = importlib.util.spec_from_file_location(path.stem, path)
    assert spec is not None and spec.loader is not None, f"cannot load {path}"
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
