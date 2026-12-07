"""Garmin Connect Personal API client, lazily initialized and shared per process.

Auth is a long-lived personal API key (created by the user in Garmin Connect, stored
in Secret Manager as GARMIN_PERSONAL_API_KEY) that is exchanged for a 24-hour bearer
token. There is no refresh token: when the token nears expiry we just exchange the
key again. Nothing is persisted between instances — a cold start costs one token
exchange.

The Personal API only exposes an allowlisted set of GET endpoints; see
https://developer.garmin.com/gc-developer-program/personal/swagger-docs/.
"""
from __future__ import annotations

import base64
import json
import os
import threading
import time
from collections.abc import Callable
from typing import Any

import httpx

BASE_URL = "https://personal.connectapi.garmin.com"
TOKEN_PATH = "/personalapitoken-service/personal-api/personal-api-key/token"
KEY_SETTINGS_URL = "https://connect.garmin.com/app/settings/personalApiToken"
ZIP_ACCEPT = "application/zip, application/x-zip-compressed, application/octet-stream"

# Exchange the key again once the token has less than this long left to live.
_REFRESH_MARGIN_S = 60 * 60

_KEY_HELP = (
    f"Create a new key at {KEY_SETTINGS_URL} and add it as a new version of the "
    "Secret Manager secret `garmin-personal-api-key`; the server picks it up on its "
    "next cold start."
)


class GarminAPIError(Exception):
    """A Personal API request failed. ``str(exc)`` is safe to show to the caller."""

    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


class GarminKeyError(GarminAPIError):
    """The API key is missing, expired, or was deleted."""


class GarminRateLimited(GarminAPIError):
    """Garmin returned 429."""


def _jwt_expiry(token: str) -> float:
    """Read the ``exp`` claim (epoch seconds) from a JWT without verifying it."""
    try:
        payload = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        return float(claims["exp"])
    except (IndexError, KeyError, TypeError, ValueError) as exc:
        raise GarminAPIError("Garmin's token endpoint did not return a JWT with an exp claim") from exc


def _snippet(resp: httpx.Response) -> str:
    return resp.text[:200].strip()


class PersonalApiClient:
    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = BASE_URL,
        http: httpx.Client | None = None,
        clock: Callable[[], float] = time.time,
    ):
        self._key = api_key.strip()
        self._base = base_url.rstrip("/")
        self._http = http or httpx.Client(timeout=60.0)
        self._clock = clock
        self._lock = threading.Lock()
        self._token: str | None = None
        self._expires_at = 0.0

    # ── auth ────────────────────────────────────────────────────────────────

    def _bearer(self, force: bool = False) -> str:
        with self._lock:
            if (
                force
                or self._token is None
                or self._expires_at - self._clock() <= _REFRESH_MARGIN_S
            ):
                self._token, self._expires_at = self._exchange_key()
            return self._token

    def _exchange_key(self) -> tuple[str, float]:
        resp = self._http.post(
            self._base + TOKEN_PATH,
            headers={"Accept": "*/*", "Authorization": f"ApiKey {self._key}"},
        )
        if resp.status_code in (401, 403):
            raise GarminKeyError(
                f"Garmin rejected the Personal API key (HTTP {resp.status_code}); it has "
                f"probably expired or been deleted. {_KEY_HELP}",
                resp.status_code,
            )
        if resp.status_code == 429:
            raise GarminRateLimited("Garmin rate-limited the token exchange (HTTP 429); try again later.", 429)
        if not resp.is_success:
            raise GarminAPIError(
                f"Garmin's token endpoint returned HTTP {resp.status_code}: {_snippet(resp)}",
                resp.status_code,
            )
        token = resp.text.strip()
        return token, _jwt_expiry(token)

    # ── requests ────────────────────────────────────────────────────────────

    def _get(self, path: str, params: dict[str, Any] | None, accept: str) -> httpx.Response:
        url = self._base + path
        resp = None
        for attempt in range(2):
            headers = {"Accept": accept, "Authorization": f"Bearer {self._bearer(force=attempt > 0)}"}
            resp = self._http.get(url, params=params, headers=headers)
            # A token can be revoked before it expires; exchange the key once and retry.
            if resp.status_code != 401:
                break
        assert resp is not None
        if resp.status_code == 401:
            raise GarminKeyError(f"Garmin rejected a fresh bearer token for {path}. {_KEY_HELP}", 401)
        if resp.status_code == 429:
            raise GarminRateLimited(f"Garmin rate-limited {path} (HTTP 429); try again later.", 429)
        if resp.status_code == 404:
            raise GarminAPIError(f"Not found: {path} (HTTP 404)", 404)
        if not resp.is_success:
            raise GarminAPIError(f"GET {path} returned HTTP {resp.status_code}: {_snippet(resp)}", resp.status_code)
        return resp

    def get_json(self, path: str, params: dict[str, Any] | None = None) -> Any:
        """GET a Personal API path and return decoded JSON (None for an empty body)."""
        resp = self._get(path, params, "application/json")
        return resp.json() if resp.content else None

    def get_bytes(self, path: str, accept: str = ZIP_ACCEPT) -> bytes:
        return self._get(path, None, accept).content


_client_lock = threading.Lock()
_client: PersonalApiClient | None = None


def get_client() -> PersonalApiClient:
    global _client
    if _client is not None:
        return _client
    with _client_lock:
        if _client is None:
            key = os.environ.get("GARMIN_PERSONAL_API_KEY", "").strip()
            if not key:
                raise GarminKeyError(f"GARMIN_PERSONAL_API_KEY is not set. {_KEY_HELP}")
            _client = PersonalApiClient(
                key, base_url=os.environ.get("GARMIN_PERSONAL_API_BASE_URL", BASE_URL)
            )
        return _client
