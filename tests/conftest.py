from __future__ import annotations

import base64
import json
from typing import Any

import pytest


def make_jwt(exp: float) -> str:
    def b64(obj: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(obj).encode()).decode().rstrip("=")
    return f"{b64({'alg': 'none'})}.{b64({'exp': exp})}.sig"


class ToolCapture:
    """Stand-in for FastMCP: `register(mcp)` stores each tool function by name."""

    def __init__(self):
        self.tools: dict[str, Any] = {}

    def tool(self):
        def deco(fn):
            self.tools[fn.__name__] = fn
            return fn
        return deco


class FakeClient:
    """Answers get_json from a callable `route(path, params)` and records every call."""

    def __init__(self, route):
        self._route = route
        self.calls: list[tuple[str, dict]] = []

    def get_json(self, path: str, params: dict | None = None):
        self.calls.append((path, dict(params or {})))
        return self._route(path, dict(params or {}))


@pytest.fixture
def capture():
    return ToolCapture()
