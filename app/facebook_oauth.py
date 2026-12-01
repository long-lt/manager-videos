from __future__ import annotations

import logging
import os
import secrets
import ssl
import subprocess
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock
from urllib.parse import urlencode, urlsplit

import requests
from dotenv import dotenv_values

from .config import APP_DIR, DEFAULT_META_VERSION, PORT

FACEBOOK_SCOPES = (
    "pages_show_list",
    "pages_read_engagement",
    "pages_manage_posts",
)

ORIGIN = f"http://127.0.0.1:{PORT}"
ROUTE_PREFIX = "/api/accounts/facebook/oauth"
CALLBACK_PATH = f"{ROUTE_PREFIX}/callback"
HTTPS_CALLBACK_PORT = int(os.environ.get("SHORTS_MANAGER_FB_HTTPS_PORT", str(PORT + 1)))
HTTPS_REDIRECT_URI = f"https://localhost:{HTTPS_CALLBACK_PORT}{CALLBACK_PATH}"
REDIRECT_URI = HTTPS_REDIRECT_URI
STATE_COOKIE = "shorts_manager_facebook_oauth"
FLOW_TTL = 600

_ENV_PATH = Path(__file__).resolve().parents[1] / ".env"
_CERT_DIR = APP_DIR / "certs"
_CERT_FILE = _CERT_DIR / "localhost.crt"
_KEY_FILE = _CERT_DIR / "localhost.key"

_bridge_server: ThreadingHTTPServer | None = None
_bridge_thread: threading.Thread | None = None
_bridge_lock = Lock()
log = logging.getLogger("shorts_manager.facebook_oauth")


def active_redirect_uri() -> str:
    file_values = dotenv_values(_ENV_PATH, interpolate=False)
    override = (os.environ.get("FACEBOOK_REDIRECT_URI") or file_values.get("FACEBOOK_REDIRECT_URI") or "").strip()
    return override or REDIRECT_URI


def ensure_local_https_cert() -> tuple[Path, Path]:
    """Ensure a local self-signed TLS certificate exists for localhost."""
    _CERT_DIR.mkdir(parents=True, exist_ok=True)
    if _CERT_FILE.is_file() and _KEY_FILE.is_file():
        return _CERT_FILE, _KEY_FILE

    subprocess.run(
        [
            "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
            "-keyout", str(_KEY_FILE),
            "-out", str(_CERT_FILE),
            "-days", "825",
            "-subj", "/CN=localhost",
            "-addext", "subjectAltName=DNS:localhost,IP:127.0.0.1",
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    try:
        os.chmod(_KEY_FILE, 0o600)
    except OSError:
        pass
    return _CERT_FILE, _KEY_FILE


class _CallbackBridgeHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        parsed = urlsplit(self.path)
        if parsed.path != CALLBACK_PATH:
            self.send_response(404)
            self.end_headers()
            return
        target = f"{ORIGIN}{CALLBACK_PATH}"
        if parsed.query:
            target = f"{target}?{parsed.query}"
        self.send_response(303)
        self.send_header("Location", target)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()

    def log_message(self, format: str, *args) -> None:
        # Suppress default access log so OAuth codes in query strings are never logged.
        return


def start_https_callback_bridge() -> bool:
    """Start local HTTPS bridge on https://localhost:8766 to satisfy Meta's HTTPS requirement."""
    global _bridge_server, _bridge_thread
    with _bridge_lock:
        if _bridge_server is not None:
            return True
        try:
            cert_file, key_file = ensure_local_https_cert()
            server = ThreadingHTTPServer(("127.0.0.1", HTTPS_CALLBACK_PORT), _CallbackBridgeHandler)
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(certfile=str(cert_file), keyfile=str(key_file))
            server.socket = ctx.wrap_socket(server.socket, server_side=True)
        except Exception as exc:
            log.warning("Could not start local HTTPS callback bridge for Facebook OAuth: %s", exc)
            return False

        thread = threading.Thread(
            target=server.serve_forever,
            name="shorts-fb-https-bridge",
            daemon=True,
        )
        thread.start()
        _bridge_server = server
        _bridge_thread = thread
        log.info("Facebook HTTPS OAuth bridge listening on https://localhost:%s%s", HTTPS_CALLBACK_PORT, CALLBACK_PATH)
        return True


def stop_https_callback_bridge() -> None:
    global _bridge_server, _bridge_thread
    with _bridge_lock:
        server = _bridge_server
        thread = _bridge_thread
        _bridge_server = None
        _bridge_thread = None
    if server is not None:
        try:
            server.shutdown()
            server.server_close()
        except Exception:
            pass
    if thread is not None and thread.is_alive():
        thread.join(timeout=3)


@dataclass(frozen=True)
class ClientConfig:
    app_id: str
    app_secret: str = field(repr=False)
    api_version: str = DEFAULT_META_VERSION
    redirect_uri: str = REDIRECT_URI
    config_id: str = ""


def normalize_api_version(raw: str | None) -> str:
    version = (raw or "").strip() or DEFAULT_META_VERSION
    if not version.startswith("v"):
        version = "v" + version
    return version


def load_client_config() -> ClientConfig:
    file_values = dotenv_values(_ENV_PATH, interpolate=False)

    def value(key: str, default: str = "") -> str:
        return (os.environ.get(key) or file_values.get(key) or default).strip()

    app_id = value("FACEBOOK_APP_ID")
    app_secret = value("FACEBOOK_APP_SECRET")
    api_version = normalize_api_version(value("FACEBOOK_API_VERSION", DEFAULT_META_VERSION))
    config_id = value("FACEBOOK_CONFIG_ID")
    if not app_id or not app_secret:
        raise ValueError("Hãy điền FACEBOOK_APP_ID và FACEBOOK_APP_SECRET trong file .env.")
    return ClientConfig(
        app_id=app_id,
        app_secret=app_secret,
        api_version=api_version,
        redirect_uri=active_redirect_uri(),
        config_id=config_id,
    )


@dataclass(frozen=True)
class PendingConnection:
    client: ClientConfig
    expires_at: float


@dataclass(frozen=True)
class PendingPageSelection:
    client: ClientConfig
    pages: tuple[dict, ...]
    user_name: str
    expires_at: float


class ExchangeError(RuntimeError):
    pass


_pending: dict[str, PendingConnection] = {}
_page_selections: dict[str, PendingPageSelection] = {}
_lock = Lock()


def start_connection(client: ClientConfig, previous_state: str | None) -> tuple[str, str]:
    state = secrets.token_urlsafe(32)
    now = time.monotonic()
    with _lock:
        for expired in [k for k, v in _pending.items() if v.expires_at <= now]:
            del _pending[expired]
        if previous_state:
            _pending.pop(previous_state, None)
            _page_selections.pop(previous_state, None)
        if len(_pending) >= 64:
            del _pending[next(iter(_pending))]
        _pending[state] = PendingConnection(client=client, expires_at=now + FLOW_TTL)

    query = {
        "client_id": client.app_id,
        "redirect_uri": client.redirect_uri,
        "state": state,
        "response_type": "code",
        "auth_type": "rerequest",
    }
    if client.config_id:
        query["config_id"] = client.config_id
        query["override_default_response_type"] = "true"
    else:
        query["scope"] = ",".join(FACEBOOK_SCOPES)
    url = f"https://www.facebook.com/{client.api_version}/dialog/oauth?{urlencode(query)}"
    return state, url


def consume_connection(state: str | None, cookie: str | None) -> PendingConnection | None:
    if not state or not cookie or not secrets.compare_digest(state.encode(), cookie.encode()):
        return None
    with _lock:
        flow = _pending.pop(state, None)
    if not flow or flow.expires_at <= time.monotonic():
        return None
    return flow


def remember_pages(state: str, client: ClientConfig, pages: list[dict], user_name: str = "") -> None:
    now = time.monotonic()
    with _lock:
        for expired in [k for k, v in _page_selections.items() if v.expires_at <= now]:
            del _page_selections[expired]
        if len(_page_selections) >= 64:
            del _page_selections[next(iter(_page_selections))]
        _page_selections[state] = PendingPageSelection(
            client=client,
            pages=tuple(pages),
            user_name=user_name,
            expires_at=now + FLOW_TTL,
        )


def peek_pages(state: str | None) -> PendingPageSelection | None:
    if not state:
        return None
    with _lock:
        selection = _page_selections.get(state)
    if not selection or selection.expires_at <= time.monotonic():
        return None
    return selection


def take_pages(state: str | None) -> PendingPageSelection | None:
    if not state:
        return None
    with _lock:
        selection = _page_selections.pop(state, None)
    if not selection or selection.expires_at <= time.monotonic():
        return None
    return selection


def exchange_code(flow: PendingConnection, code: str) -> str:
    """Exchange OAuth code for a user access token, then upgrade to a long-lived token."""
    base = f"https://graph.facebook.com/{flow.client.api_version}"
    try:
        short_resp = requests.get(
            f"{base}/oauth/access_token",
            params={
                "client_id": flow.client.app_id,
                "client_secret": flow.client.app_secret,
                "redirect_uri": flow.client.redirect_uri,
                "code": code,
            },
            timeout=(5, 15),
            allow_redirects=False,
        )
        short_data = short_resp.json()
    except (requests.RequestException, ValueError):
        raise ExchangeError("exchange_failed") from None

    if short_resp.status_code != 200 or not isinstance(short_data, dict):
        raise ExchangeError("exchange_failed")
    short_token = short_data.get("access_token")
    if not isinstance(short_token, str) or not short_token.strip():
        raise ExchangeError("exchange_failed")

    # Upgrade to long-lived user token so derived Page tokens do not expire after ~1 hour.
    try:
        long_resp = requests.get(
            f"{base}/oauth/access_token",
            params={
                "grant_type": "fb_exchange_token",
                "client_id": flow.client.app_id,
                "client_secret": flow.client.app_secret,
                "fb_exchange_token": short_token,
            },
            timeout=(5, 15),
            allow_redirects=False,
        )
        long_data = long_resp.json()
        if long_resp.status_code == 200 and isinstance(long_data, dict):
            long_token = long_data.get("access_token")
            if isinstance(long_token, str) and long_token.strip():
                return long_token.strip()
    except (requests.RequestException, ValueError):
        pass
    return short_token.strip()


def fetch_user_name(user_access_token: str, api_version: str) -> str:
    try:
        resp = requests.get(
            f"https://graph.facebook.com/{api_version}/me",
            params={"fields": "id,name", "access_token": user_access_token},
            timeout=(5, 10),
            allow_redirects=False,
        )
        data = resp.json()
        if resp.status_code == 200 and isinstance(data, dict) and isinstance(data.get("name"), str):
            return data["name"].strip()
    except (requests.RequestException, ValueError):
        pass
    return ""


def list_facebook_pages(user_access_token: str, api_version: str) -> list[dict]:
    """Fetch all Facebook Pages managed by the authenticated user."""
    url: str | None = f"https://graph.facebook.com/{api_version}/me/accounts"
    params: dict | None = {
        "fields": "id,name,access_token,tasks",
        "limit": 100,
        "access_token": user_access_token,
    }
    pages: dict[str, dict] = {}
    seen_urls: set[str] = set()

    while url:
        if url in seen_urls:
            break
        seen_urls.add(url)
        try:
            resp = requests.get(url, params=params, timeout=(5, 15), allow_redirects=False)
            data = resp.json()
        except (requests.RequestException, ValueError):
            raise ExchangeError("pages_failed") from None
        if resp.status_code != 200 or not isinstance(data, dict) or data.get("error"):
            raise ExchangeError("pages_failed")

        items = data.get("data", [])
        if not isinstance(items, list):
            raise ExchangeError("pages_failed")

        for item in items:
            if not isinstance(item, dict):
                continue
            page_id = str(item.get("id") or "").strip()
            page_token = str(item.get("access_token") or "").strip()
            if not page_id or not page_token:
                continue
            name = str(item.get("name") or "").strip() or f"Page {page_id}"
            tasks = item.get("tasks") if isinstance(item.get("tasks"), list) else []
            can_publish = (not tasks) or ("CREATE_CONTENT" in tasks) or ("MANAGE" in tasks)
            pages[page_id] = {
                "id": page_id,
                "name": name,
                "access_token": page_token,
                "can_publish": bool(can_publish),
            }

        paging = data.get("paging")
        next_url = paging.get("next") if isinstance(paging, dict) else None
        url = next_url if isinstance(next_url, str) and next_url.startswith("https://graph.facebook.com/") else None
        params = None

    return list(pages.values())


class CallbackLogFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) == 5 and isinstance(args[2], str):
            path = args[2].partition("?")[0]
            if path == CALLBACK_PATH:
                record.args = (*args[:2], path, *args[3:])
        return True
