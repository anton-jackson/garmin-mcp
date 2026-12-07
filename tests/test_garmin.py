from __future__ import annotations

import httpx
import pytest

from garmin_mcp import garmin
from garmin_mcp.garmin import (
    KEY_SETTINGS_URL,
    TOKEN_PATH,
    GarminAPIError,
    GarminKeyError,
    GarminRateLimited,
    PersonalApiClient,
)

from .conftest import make_jwt

NOW = 1_800_000_000.0


class FakeGarmin:
    """httpx MockTransport handler emulating the token + data endpoints."""

    def __init__(self, token_ttl: float = 24 * 3600):
        self.token_ttl = token_ttl
        self.now = NOW
        self.exchanges = 0
        self.valid_tokens: set[str] = set()
        self.token_status = 200
        self.data_status: list[int] = []  # statuses to return before a 200
        self.seen_auth: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == TOKEN_PATH:
            assert request.method == "POST"
            assert request.headers["authorization"] == "ApiKey the-key"
            if self.token_status != 200:
                return httpx.Response(self.token_status, text="nope")
            self.exchanges += 1
            tok = make_jwt(self.now + self.token_ttl) + str(self.exchanges)
            self.valid_tokens.add(tok)
            return httpx.Response(200, text=tok + "\n")
        self.seen_auth.append(request.headers["authorization"])
        if self.data_status:
            return httpx.Response(self.data_status.pop(0), text="err")
        if request.headers["authorization"].removeprefix("Bearer ") not in self.valid_tokens:
            return httpx.Response(401)
        if request.url.path.endswith(".zip"):
            return httpx.Response(200, content=b"PK-bytes")
        return httpx.Response(200, json={"path": request.url.path, "params": dict(request.url.params)})


def make_client(fake: FakeGarmin) -> PersonalApiClient:
    return PersonalApiClient(
        "  the-key\n",
        http=httpx.Client(transport=httpx.MockTransport(fake)),
        clock=lambda: fake.now,
    )


def test_token_is_exchanged_once_and_reused():
    fake = FakeGarmin()
    client = make_client(fake)
    assert client.get_json("/a", {"x": "1"}) == {"path": "/a", "params": {"x": "1"}}
    client.get_json("/b")
    assert fake.exchanges == 1


def test_token_is_re_exchanged_inside_the_refresh_margin():
    fake = FakeGarmin()
    client = make_client(fake)
    client.get_json("/a")
    fake.now += 23 * 3600 - 1  # still more than an hour left
    client.get_json("/a")
    assert fake.exchanges == 1
    fake.now += 2  # now under an hour left
    client.get_json("/a")
    assert fake.exchanges == 2


def test_revoked_token_is_replaced_and_request_retried_once():
    fake = FakeGarmin()
    client = make_client(fake)
    client.get_json("/a")
    fake.valid_tokens.clear()  # Garmin revoked the cached token early
    assert client.get_json("/b")["path"] == "/b"
    assert fake.exchanges == 2


def test_repeated_401_raises_key_error():
    fake = FakeGarmin()
    fake.data_status = [401, 401]
    with pytest.raises(GarminKeyError, match="fresh bearer token"):
        make_client(fake).get_json("/a")
    assert fake.exchanges == 2


@pytest.mark.parametrize("status", [401, 403])
def test_rejected_key_explains_how_to_rotate(status):
    fake = FakeGarmin()
    fake.token_status = status
    with pytest.raises(GarminKeyError) as exc:
        make_client(fake).get_json("/a")
    assert KEY_SETTINGS_URL in str(exc.value)
    assert "garmin-personal-api-key" in str(exc.value)


def test_token_endpoint_server_error_is_reported_with_status():
    fake = FakeGarmin()
    fake.token_status = 500
    with pytest.raises(GarminAPIError, match="HTTP 500") as exc:
        make_client(fake).get_json("/a")
    assert not isinstance(exc.value, GarminKeyError)


def test_rate_limit_and_not_found_are_distinct_errors():
    fake = FakeGarmin()
    client = make_client(fake)
    fake.data_status = [429]
    with pytest.raises(GarminRateLimited):
        client.get_json("/a")
    fake.data_status = [404]
    with pytest.raises(GarminAPIError, match="404"):
        client.get_json("/a")


def test_get_bytes_returns_raw_content():
    fake = FakeGarmin()
    assert make_client(fake).get_bytes("/file.zip") == b"PK-bytes"


def test_get_client_requires_the_key(monkeypatch):
    monkeypatch.setattr(garmin, "_client", None)
    monkeypatch.delenv("GARMIN_PERSONAL_API_KEY", raising=False)
    with pytest.raises(GarminKeyError, match="GARMIN_PERSONAL_API_KEY"):
        garmin.get_client()
