from __future__ import annotations

import base64
import hashlib
import logging
import os
import secrets
import time
from dataclasses import dataclass, field
from pathlib import Path
from threading import Lock
from urllib.parse import parse_qs, urlencode, urlsplit

import requests
from dotenv import dotenv_values

from .connectors.youtube import YOUTUBE_SCOPES

YOUTUBE_OAUTH_SCOPES = (*YOUTUBE_SCOPES, "openid", "email", "profile")

ORIGIN = "http://127.0.0.1:8765"
ROUTE_PREFIX = "/api/accounts/youtube/oauth"
CALLBACK_PATH = f"{ROUTE_PREFIX}/callback"
REDIRECT_URI = f"{ORIGIN}{CALLBACK_PATH}"
STATE_COOKIE = "shorts_manager_youtube_oauth"
FLOW_TTL = 600

_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
_TOKEN_URL = "https://oauth2.googleapis.com/token"
_ENV_PATH = Path(__file__).resolve().parents[1] / ".env"


@dataclass(frozen=True)
class ClientConfig:
    client_id: str
    client_secret: str = field(repr=False)
    redirect_uri: str
    privacy_status: str


def load_client_config() -> ClientConfig:
    file_values = dotenv_values(_ENV_PATH, interpolate=False)

    def value(key: str, default: str = "") -> str:
        return (os.environ.get(key) or file_values.get(key) or default).strip()

    client_id = value("YOUTUBE_CLIENT_ID")
    secret = value("YOUTUBE_CLIENT_SECRET")
    kind = value("YOUTUBE_CLIENT_TYPE", "desktop").lower()
    privacy = value("YOUTUBE_PRIVACY_STATUS", "private").lower()
    if not client_id or not secret:
        raise ValueError("Hãy điền YOUTUBE_CLIENT_ID và YOUTUBE_CLIENT_SECRET trong file .env.")
    if kind not in {"desktop", "web"}:
        raise ValueError("Trong .env, YOUTUBE_CLIENT_TYPE phải là desktop hoặc web.")
    if privacy not in {"private", "unlisted", "public"}:
        raise ValueError("Trong .env, YOUTUBE_PRIVACY_STATUS phải là private, unlisted hoặc public.")
    redirect_uri = ORIGIN if kind == "desktop" else REDIRECT_URI
    return ClientConfig(client_id, secret, redirect_uri, privacy)


@dataclass(frozen=True)
class PendingConnection:
    client: ClientConfig
    verifier: str = field(repr=False)
    expires_at: float
    login_hint: str = ""


class ExchangeError(RuntimeError):
    pass


_pending: dict[str, PendingConnection] = {}
_pending_lock = Lock()
_channel_previews: dict[str, tuple[float, dict]] = {}


def remember_channels(state: str, channels: list[dict[str, str]], identity: dict) -> None:
    now = time.monotonic()
    with _pending_lock:
        for key in [key for key, (expiry, _) in _channel_previews.items() if expiry <= now]:
            del _channel_previews[key]
        if len(_channel_previews) >= 64:
            del _channel_previews[next(iter(_channel_previews))]
        _channel_previews[state] = (
            now + FLOW_TTL,
            {"channels": channels, "identity": identity},
        )


def take_channels(state: str | None) -> dict:
    empty = {"channels": [], "identity": {}}
    if not state:
        return empty
    with _pending_lock:
        preview = _channel_previews.pop(state, None)
    if preview and preview[0] > time.monotonic():
        return preview[1]
    return empty


def detect_redirect_uri_error(client: ClientConfig) -> str:
    """Ask Google whether this client accepts the configured redirect URI.

    Google normally reports ``redirect_uri_mismatch`` only on the consent page,
    leaving the user stuck on accounts.google.com. A single unauthenticated
    request to the authorization endpoint lets the app explain the fix instead.
    Network failures are ignored: the normal browser flow will surface them.
    """
    try:
        response = requests.get(
            _AUTH_URL,
            params={
                "client_id": client.client_id,
                "redirect_uri": client.redirect_uri,
                "response_type": "code",
                "scope": "openid email",
            },
            timeout=(3, 5),
            allow_redirects=False,
            headers={"User-Agent": "ShortsManager/0.1"},
        )
    except requests.RequestException:
        return ""

    location = response.headers.get("location", "")
    if "authError=" not in location and "oauth/error" not in location:
        return ""
    raw = parse_qs(urlsplit(location).query).get("authError", [""])[0]
    try:
        decoded = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))
    except Exception:
        decoded = b""
    haystack = decoded.decode("utf-8", "ignore") + (response.text or "")
    if "redirect_uri_mismatch" in haystack:
        return "redirect_uri_mismatch"
    return ""


def start_connection(
    client: ClientConfig, previous_state: str | None, login_hint: str = "",
) -> tuple[str, str]:
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).decode("ascii").rstrip("=")

    now = time.monotonic()
    with _pending_lock:
        for expired in [key for key, flow in _pending.items() if flow.expires_at <= now]:
            del _pending[expired]
        if previous_state:
            _pending.pop(previous_state, None)
            _channel_previews.pop(previous_state, None)
        if len(_pending) >= 64:
            del _pending[next(iter(_pending))]
        _pending[state] = PendingConnection(client, verifier, now + FLOW_TTL, login_hint)

    query = {
        "client_id": client.client_id,
        "redirect_uri": client.redirect_uri,
        "response_type": "code",
        "scope": " ".join(YOUTUBE_OAUTH_SCOPES),
        "access_type": "offline",
        "prompt": "consent select_account",
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    if login_hint:
        query["login_hint"] = login_hint
    return state, f"{_AUTH_URL}?{urlencode(query)}"


def consume_connection(state: str | None, cookie: str | None, redirect_uri: str) -> PendingConnection | None:
    if not state or not cookie or not secrets.compare_digest(state.encode(), cookie.encode()):
        return None
    with _pending_lock:
        flow = _pending.get(state)
        if not flow or flow.client.redirect_uri != redirect_uri:
            return None
        del _pending[state]
    return flow if flow.expires_at > time.monotonic() else None


def verify_identity(id_token: str, client_id: str) -> dict:
    """Verify the Google ID token and return the account identity.

    The identity is used only to group channels under the Google account that
    owns them. A failure here must not discard a valid YouTube refresh token.
    """
    try:
        from google.auth.transport.requests import Request as GoogleRequest
        from google.oauth2 import id_token as google_id_token

        info = google_id_token.verify_oauth2_token(id_token, GoogleRequest(), client_id)
    except Exception:
        return {}
    if not isinstance(info, dict):
        return {}
    sub = info.get("sub")
    if not isinstance(sub, str) or not sub:
        return {}
    email = info.get("email")
    name = info.get("name")
    return {
        "sub": sub,
        "email": email if isinstance(email, str) else "",
        "name": name if isinstance(name, str) else "",
    }


def exchange_code(flow: PendingConnection, code: str) -> tuple[str, str, dict]:
    try:
        response = requests.post(
            _TOKEN_URL,
            data={
                "client_id": flow.client.client_id,
                "client_secret": flow.client.client_secret,
                "code": code,
                "code_verifier": flow.verifier,
                "redirect_uri": flow.client.redirect_uri,
                "grant_type": "authorization_code",
            },
            timeout=(5, 15),
            allow_redirects=False,
        )
        tokens = response.json()
    except (requests.RequestException, ValueError):
        raise ExchangeError("exchange_failed") from None

    if response.status_code != 200 or not isinstance(tokens, dict):
        raise ExchangeError("exchange_failed")
    scope = tokens.get("scope", " ".join(YOUTUBE_SCOPES))
    if not isinstance(scope, str) or not set(YOUTUBE_SCOPES).issubset(scope.split()):
        raise ExchangeError("missing_scope")
    token = tokens.get("refresh_token")
    if not isinstance(token, str) or not token.strip():
        raise ExchangeError("missing_token")
    access_token = tokens.get("access_token")
    if not isinstance(access_token, str) or not access_token.strip():
        raise ExchangeError("exchange_failed")
    raw_id_token = tokens.get("id_token")
    identity = (
        verify_identity(raw_id_token, flow.client.client_id)
        if isinstance(raw_id_token, str) and raw_id_token.strip()
        else {}
    )
    return token, access_token, identity


class CallbackLogFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        # Uvicorn's access log includes the query string in its request target.
        args = record.args
        if isinstance(args, tuple) and len(args) == 5 and isinstance(args[2], str):
            path = args[2].partition("?")[0]
            if path in {"/", CALLBACK_PATH}:
                record.args = (*args[:2], path, *args[3:])
        return True
