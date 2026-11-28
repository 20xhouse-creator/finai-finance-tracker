"""PIN lock & WebAuthn (Fingerprint / Face ID) authentication (stdlib only)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import struct
import time
from typing import Any

SESSION_COOKIE_NAME = "finai_session"
SESSION_TTL_SECONDS = 30 * 60  # 30 minutes max token lifetime
MAX_FAILED_ATTEMPTS = 5
LOCKOUT_SECONDS = 60
CHALLENGE_TTL_SECONDS = 120

# In-memory rate limit tracker: ip -> {"fails": int, "locked_until": float}
_ATTEMPTS: dict[str, dict[str, Any]] = {}

# In-memory one-time WebAuthn challenges: challenge_b64 -> {"expires": float, "kind": str, "rp_id": str}
_CHALLENGES: dict[str, dict[str, Any]] = {}

# ==================== NIST P-256 (secp256r1) PURE-PYTHON ECDSA ====================

_P256_P = 0xFFFFFFFF00000001000000000000000000000000FFFFFFFFFFFFFFFFFFFFFFFF
_P256_A = _P256_P - 3
_P256_B = 0x5AC635D8AA3A93E7B3EBBD55769886BC651D06B0CC53B0F63BCE3C3E27D2604B
_P256_N = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551
_P256_GX = 0x6B17D1F2E12C4247F8BCE6E563A440F277037D812DEB33A0F4A13945D898C296
_P256_GY = 0x4FE342E2FE1A7F9B8EE7EB4A7C0F9E162BCE33576B315ECECBB6406837BF51F5


def _p256_on_curve(x: int, y: int) -> bool:
    if not (0 <= x < _P256_P and 0 <= y < _P256_P):
        return False
    return (y * y - (x * x * x + _P256_A * x + _P256_B)) % _P256_P == 0


def _p256_add(p1: tuple[int, int] | None, p2: tuple[int, int] | None) -> tuple[int, int] | None:
    if p1 is None:
        return p2
    if p2 is None:
        return p1
    x1, y1 = p1
    x2, y2 = p2
    if x1 == x2:
        if (y1 + y2) % _P256_P == 0:
            return None
        lam = (3 * x1 * x1 + _P256_A) * pow(2 * y1, -1, _P256_P) % _P256_P
    else:
        lam = (y2 - y1) * pow(x2 - x1, -1, _P256_P) % _P256_P
    x3 = (lam * lam - x1 - x2) % _P256_P
    y3 = (lam * (x1 - x3) - y1) % _P256_P
    return (x3, y3)


def _p256_mul(k: int, point: tuple[int, int]) -> tuple[int, int] | None:
    result: tuple[int, int] | None = None
    addend: tuple[int, int] | None = point
    k = k % _P256_N
    while k > 0:
        if k & 1:
            result = _p256_add(result, addend)
        addend = _p256_add(addend, addend)
        k >>= 1
    return result


def parse_der_ecdsa_sig(der: bytes) -> tuple[int, int]:
    """Parse ASN.1 DER-encoded ECDSA signature into (r, s)."""
    if len(der) < 8 or der[0] != 0x30:
        raise ValueError("Chữ ký DER không hợp lệ.")
    idx = 2
    if der[1] & 0x80:
        len_bytes = der[1] & 0x7F
        idx = 2 + len_bytes
    if idx >= len(der) or der[idx] != 0x02:
        raise ValueError("Thiếu thành phần r trong chữ ký DER.")
    r_len = der[idx + 1]
    r_start = idx + 2
    r_end = r_start + r_len
    r = int.from_bytes(der[r_start:r_end], "big")

    if r_end >= len(der) or der[r_end] != 0x02:
        raise ValueError("Thiếu thành phần s trong chữ ký DER.")
    s_len = der[r_end + 1]
    s_start = r_end + 2
    s_end = s_start + s_len
    s = int.from_bytes(der[s_start:s_end], "big")
    return r, s


def verify_p256_signature(pub_x: int, pub_y: int, message: bytes, der_sig: bytes) -> bool:
    """Verify an ES256 (ECDSA P-256 + SHA-256) signature."""
    if not _p256_on_curve(pub_x, pub_y):
        return False
    try:
        r, s = parse_der_ecdsa_sig(der_sig)
    except Exception:
        return False
    if not (1 <= r < _P256_N and 1 <= s < _P256_N):
        return False

    z = int.from_bytes(hashlib.sha256(message).digest(), "big")
    w = pow(s, -1, _P256_N)
    u1 = (z * w) % _P256_N
    u2 = (r * w) % _P256_N
    pt = _p256_add(_p256_mul(u1, (_P256_GX, _P256_GY)), _p256_mul(u2, (pub_x, pub_y)))
    if pt is None:
        return False
    return (pt[0] % _P256_N) == r


def extract_p256_from_spki(spki_bytes: bytes) -> tuple[int, int]:
    """Extract uncompressed P-256 (x, y) coordinates from DER SubjectPublicKeyInfo."""
    # Standard P-256 SPKI ends with 0x04 || x(32) || y(32) (65 bytes)
    if len(spki_bytes) < 65 or spki_bytes[-65] != 0x04:
        raise ValueError("Thiết bị phải hỗ trợ khóa WebAuthn ECDSA P-256 (ES256).")
    raw = spki_bytes[-64:]
    x = int.from_bytes(raw[:32], "big")
    y = int.from_bytes(raw[32:], "big")
    if not _p256_on_curve(x, y):
        raise ValueError("Khóa công khai P-256 không hợp lệ.")
    return x, y


def b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def b64url_decode(val: str) -> bytes:
    s = (val or "").strip()
    pad = "=" * ((4 - len(s) % 4) % 4)
    return base64.urlsafe_b64decode(s + pad)


# ==================== PIN & SESSION AUTH ====================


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
    """Derive a stable HMAC signing key bound to current PIN/secret."""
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
    return f"{expires}.{nonce}.{b64url_encode(sig)}"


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
    return hmac.compare_digest(sig_b64, b64url_encode(expected_sig))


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
    _CHALLENGES.clear()


# ==================== WEBAUTHN (FINGERPRINT / FACE ID) ====================


def _cleanup_challenges() -> None:
    now = time.time()
    expired = [k for k, v in _CHALLENGES.items() if float(v.get("expires", 0)) <= now]
    for k in expired:
        _CHALLENGES.pop(k, None)


def issue_webauthn_challenge(kind: str, rp_id: str) -> str:
    _cleanup_challenges()
    ch = b64url_encode(secrets.token_bytes(32))
    _CHALLENGES[ch] = {
        "expires": time.time() + CHALLENGE_TTL_SECONDS,
        "kind": kind,
        "rp_id": rp_id,
    }
    return ch


def consume_webauthn_challenge(challenge: str, expected_kind: str, expected_rp_id: str) -> bool:
    _cleanup_challenges()
    rec = _CHALLENGES.pop(challenge, None)
    if not rec:
        return False
    if float(rec.get("expires", 0)) <= time.time():
        return False
    return rec.get("kind") == expected_kind and rec.get("rp_id") == expected_rp_id


def sign_biometric_cert(config: dict[str, Any], cred_record: dict[str, Any]) -> str:
    """Create a PIN-bound HMAC-signed public-key certificate.

    Stored on the user's device so Fingerprint / Face ID keeps working even after
    Render Free tier restarts/wipes ephemeral disk. Automatically invalidated if
    FINAI_PIN changes!
    """
    payload_bytes = json.dumps(cred_record, sort_keys=True, separators=(",", ":")).encode("utf-8")
    payload_b64 = b64url_encode(payload_bytes)
    sig = hmac.new(_signing_key(config), b"bio-cert::" + payload_b64.encode("ascii"), hashlib.sha256).digest()
    return f"{payload_b64}.{b64url_encode(sig)}"


def verify_biometric_cert(config: dict[str, Any], cert_token: str) -> dict[str, Any]:
    if not cert_token or "." not in cert_token:
        raise ValueError("Chứng chỉ vân tay không hợp lệ. Vui lòng đăng ký lại vân tay trong Cài đặt.")
    payload_b64, sig_b64 = cert_token.strip().split(".", 1)
    expected = hmac.new(_signing_key(config), b"bio-cert::" + payload_b64.encode("ascii"), hashlib.sha256).digest()
    if not hmac.compare_digest(sig_b64, b64url_encode(expected)):
        raise ValueError("Chứng chỉ vân tay đã hết hiệu lực (có thể mã PIN vừa thay đổi). Hãy mở bằng PIN và đăng ký lại.")
    try:
        rec = json.loads(b64url_decode(payload_b64).decode("utf-8"))
        if not isinstance(rec, dict) or not rec.get("credential_id") or not rec.get("pub_x") or not rec.get("pub_y"):
            raise ValueError("Dữ liệu khóa vân tay bị thiếu.")
        return rec
    except ValueError:
        raise
    except Exception as e:
        raise ValueError("Không đọc được chứng chỉ vân tay.") from e


def verify_webauthn_registration(
    config: dict[str, Any],
    rp_id: str,
    expected_origin: str,
    credential_id: str,
    client_data_b64: str,
    public_key_spki_b64: str,
    device_label: str = "",
) -> dict[str, Any]:
    if not credential_id or not client_data_b64 or not public_key_spki_b64:
        raise ValueError("Thiếu dữ liệu đăng ký vân tay từ trình duyệt.")

    client_data = json.loads(b64url_decode(client_data_b64).decode("utf-8"))
    if client_data.get("type") != "webauthn.create":
        raise ValueError("Loại xác thực WebAuthn không hợp lệ.")
    if client_data.get("origin") != expected_origin:
        raise ValueError("Origin không khớp với trang web hiện tại.")
    if not consume_webauthn_challenge(str(client_data.get("challenge") or ""), "register", rp_id):
        raise ValueError("Phiên đăng ký vân tay đã hết hạn. Vui lòng thử lại.")

    pub_x, pub_y = extract_p256_from_spki(b64url_decode(public_key_spki_b64))
    record = {
        "credential_id": credential_id,
        "rp_id": rp_id,
        "pub_x": f"{pub_x:064x}",
        "pub_y": f"{pub_y:064x}",
        "label": (device_label or "Thiết bị này")[:60],
        "created_at": int(time.time()),
    }
    cert = sign_biometric_cert(config, record)
    return {"credential_id": credential_id, "cert": cert, "label": record["label"]}


def verify_webauthn_assertion(
    config: dict[str, Any],
    rp_id: str,
    expected_origin: str,
    cert_token: str,
    credential_id: str,
    client_data_b64: str,
    auth_data_b64: str,
    signature_b64: str,
) -> bool:
    rec = verify_biometric_cert(config, cert_token)
    if rec.get("credential_id") != credential_id:
        raise ValueError("Khóa vân tay không khớp với thiết bị đã đăng ký.")
    if rec.get("rp_id") != rp_id:
        raise ValueError("Tên miền xác thực vân tay không khớp.")

    client_data_bytes = b64url_decode(client_data_b64)
    client_data = json.loads(client_data_bytes.decode("utf-8"))
    if client_data.get("type") != "webauthn.get":
        raise ValueError("Loại xác thực WebAuthn không hợp lệ.")
    if client_data.get("origin") != expected_origin:
        raise ValueError("Origin không khớp.")
    if not consume_webauthn_challenge(str(client_data.get("challenge") or ""), "login", rp_id):
        raise ValueError("Thử thách vân tay đã hết hạn. Vui lòng chạm lại nút Vân tay.")

    auth_data = b64url_decode(auth_data_b64)
    if len(auth_data) < 37:
        raise ValueError("Dữ liệu authenticatorData không hợp lệ.")

    rp_id_hash = auth_data[:32]
    expected_rp_hash = hashlib.sha256(rp_id.encode("utf-8")).digest()
    if not hmac.compare_digest(rp_id_hash, expected_rp_hash):
        raise ValueError("RP ID Hash không khớp.")

    flags = auth_data[32]
    user_present = bool(flags & 0x01)
    user_verified = bool(flags & 0x04)
    if not (user_present and user_verified):
        raise ValueError("Thiết bị chưa xác minh sinh trắc học (Vân tay / Face ID).")

    # Verify ECDSA P-256 signature over authData || SHA256(clientDataJSON)
    signed_payload = auth_data + hashlib.sha256(client_data_bytes).digest()
    pub_x = int(rec["pub_x"], 16)
    pub_y = int(rec["pub_y"], 16)
    sig_bytes = b64url_decode(signature_b64)

    if not verify_p256_signature(pub_x, pub_y, signed_payload, sig_bytes):
        raise ValueError("Chữ ký vân tay không hợp lệ.")

    # Verify signCount is readable (4-byte big-endian unsigned int at bytes 33..37)
    _sign_count = struct.unpack(">I", auth_data[33:37])[0]
    return True
