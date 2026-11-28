"""PIN lock authentication & session management (stdlib only, PBKDF2 + HMAC cookies)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import secrets
import time
from typing import Any

SESSION_COOKIE_NAME = "finai_session"
SESSION_TTL_SECONDS = 30 * 60  # 30 minutes max token lifetime
MAX_FAILED_ATTEMPTS = 5
LOCKOUT_SECONDS = 60

# In-memory rate limit tracker: ip -> {"fails": int, "locked_until": float}
_ATTEMPTS: dict[str, dict[str, Any]] = {}


def validate_pin_format(pin: str) -> str:
    cleaned = (pin or "").strip()
    if not re.match(r"^\d{4,8}$", cleaned):
        raise ValueError("Mã PIN phải gồm từ 4 đến 8 chữ số (0-9).")
    return cleaned


def hash_pin(pin: str, salt_hex: str | None = None) -> tuple[str, str]:
    salt = bytes.fromhex(salt_hex) if salt_hex else secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", pin.encode("utf-8"), salt, 120_000)
    return digest.hex(), salt.hex()


def verify_pin_against_config(pin: str, config: dict[str, Any]) -> bool:
    candidate = (pin or "").strip()
    if not candidate:
        return False

    env_pin = os.environ.get("FINAI_PIN", "").strip()
    if env_pin:
        return hmac.compare_digest(candidate, env_pin)

    stored_hash = str(config.get("pin_hash") or "").strip()
    stored_salt = str(config.get("pin_salt") or "").strip()
    if not stored_hash or not stored_salt:
        return False

    calc_hash, _ = hash_pin(candidate, stored_salt)
    return hmac.compare_digest(calc_hash, stored_hash)


def is_pin_enabled(config: dict[str, Any]) -> bool:
    if os.environ.get("FINAI_PIN", "").strip():
        return True
    return bool(config.get("pin_hash") and config.get("pin_salt"))


def is_pin_env_managed() -> bool:
    return bool(os.environ.get("FINAI_PIN", "").strip())


def _signing_key(config: dict[str, Any]) -> bytes:
    """Derive a stable HMAC signing key so cookies survive cloud container sleep/wake."""
    env_secret = os.environ.get("FINAI_SESSION_SECRET", "").strip()
    if env_secret:
        seed = env_secret
    elif os.environ.get("FINAI_PIN", "").strip():
        seed = f"finai-env-pin::{os.environ['FINAI_PIN'].strip()}"
    else:
        seed = f"finai-cfg::{config.get('pin_hash', '')}::{config.get('pin_salt', '')}"
    return hashlib.sha256(seed.encode("utf-8")).digest()


def create_session_token(config: dict[str, Any], ttl_seconds: int = SESSION_TTL_SECONDS) -> str:
    expires = int(time.time()) + ttl_seconds
    nonce = secrets.token_urlsafe(12)
    payload = f"{expires}.{nonce}".encode("utf-8")
    sig = hmac.new(_signing_key(config), payload, hashlib.sha256).digest()
    sig_b64 = base64.urlsafe_b64encode(sig).decode("ascii").rstrip("=")
    return f"{expires}.{nonce}.{sig_b64}"


def verify_session_token(token: str, config: dict[str, Any]) -> bool:
    if not token:
        return False
    parts = token.strip().split(".")
    if len(parts) != 3:
        return False
    expires_s, nonce, sig_b64 = parts
    try:
        expires = int(expires_s)
    except ValueError:
        return False
    if expires < int(time.time()):
        return False

    payload = f"{expires_s}.{nonce}".encode("utf-8")
    expected_sig = hmac.new(_signing_key(config), payload, hashlib.sha256).digest()
    expected_b64 = base64.urlsafe_b64encode(expected_sig).decode("ascii").rstrip("=")
    return hmac.compare_digest(sig_b64, expected_b64)


def extract_cookie(cookie_header: str, name: str = SESSION_COOKIE_NAME) -> str:
    if not cookie_header:
        return ""
    for part in cookie_header.split(";"):
        if "=" not in part:
            continue
        k, v = part.split("=", 1)
        if k.strip() == name:
            return v.strip()
    return ""


def check_rate_limit(client_ip: str) -> tuple[bool, int]:
    """Return (allowed, retry_after_seconds)."""
    rec = _ATTEMPTS.get(client_ip)
    if not rec:
        return True, 0
    now = time.time()
    locked_until = float(rec.get("locked_until", 0))
    if locked_until > now:
        return False, max(1, int(locked_until - now))
    if locked_until and locked_until <= now:
        _ATTEMPTS.pop(client_ip, None)
    return True, 0


def record_failed_attempt(client_ip: str) -> int:
    """Increment failed counter; returns remaining attempts before lockout."""
    rec = _ATTEMPTS.get(client_ip) or {"fails": 0, "locked_until": 0.0}
    rec["fails"] = int(rec.get("fails", 0)) + 1
    if rec["fails"] >= MAX_FAILED_ATTEMPTS:
        rec["locked_until"] = time.time() + LOCKOUT_SECONDS
        rec["fails"] = 0
        _ATTEMPTS[client_ip] = rec
        return 0
    _ATTEMPTS[client_ip] = rec
    return MAX_FAILED_ATTEMPTS - rec["fails"]


def clear_failed_attempts(client_ip: str) -> None:
    _ATTEMPTS.pop(client_ip, None)


def reset_rate_limits() -> None:
    """Helper for unit tests."""
    _ATTEMPTS.clear()
