from __future__ import annotations

import json
import os
from threading import Lock

from cryptography.fernet import Fernet, InvalidToken

from .config import APP_DIR

_SERVICE = "ShortsManager"
_ACCOUNT = "credential-encryption-key"
_KEY_FILE = APP_DIR / ".local-encryption-key"
_cipher: Fernet | None = None
_cipher_lock = Lock()


def _get_or_create_key() -> bytes:
    if _KEY_FILE.exists():
        return _KEY_FILE.read_bytes().strip()

    key: str | None = None
    try:
        import keyring
        key = keyring.get_password(_SERVICE, _ACCOUNT)
        if not key:
            key = Fernet.generate_key().decode("ascii")
            keyring.set_password(_SERVICE, _ACCOUNT, key)
    except Exception:
        # Fallback for Linux/headless systems. On macOS, keyring uses Keychain.
        if _KEY_FILE.exists():
            key = _KEY_FILE.read_text(encoding="ascii").strip()
        else:
            key = Fernet.generate_key().decode("ascii")
            fd = os.open(_KEY_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="ascii") as f:
                f.write(key)
    if not key:
        raise RuntimeError("Không thể khởi tạo khóa mã hóa cục bộ.")
    return key.encode("ascii")


def cipher() -> Fernet:
    global _cipher
    with _cipher_lock:
        if _cipher is None:
            _cipher = Fernet(_get_or_create_key())
        return _cipher


def encrypt_json(payload: dict) -> str:
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    return cipher().encrypt(raw).decode("ascii")


def _decrypt(token: bytes) -> bytes:
    try:
        return cipher().decrypt(token)
    except InvalidToken:
        if not _KEY_FILE.exists():
            raise
        # Older releases could store credentials under both the local and Keychain keys.
        try:
            import keyring
            key = keyring.get_password(_SERVICE, _ACCOUNT)
        except Exception:
            key = None
        if not key:
            raise
        return Fernet(key.encode("ascii")).decrypt(token)


def decrypt_json(token: str) -> dict:
    try:
        raw = _decrypt(token.encode("ascii"))
        value = json.loads(raw.decode("utf-8"))
    except (InvalidToken, ValueError) as exc:
        raise RuntimeError("Không giải mã được thông tin tài khoản. Hãy kiểm tra khóa cục bộ và Keychain.") from exc
    if not isinstance(value, dict):
        raise RuntimeError("Dữ liệu tài khoản không hợp lệ.")
    return value
