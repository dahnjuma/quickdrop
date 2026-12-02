import hashlib
import hmac
import secrets
import time
from datetime import datetime, timedelta, timezone

import jwt

from . import config


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str | None) -> bool:
    if not stored:
        return False
    try:
        _, salt_hex, digest_hex = stored.split("$")
        digest = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt_hex), n=2**14, r=8, p=1, dklen=32)
        return hmac.compare_digest(digest.hex(), digest_hex)
    except ValueError:
        return False


def create_token(user_id: int) -> str:
    exp = datetime.now(timezone.utc) + timedelta(minutes=config.TOKEN_TTL_MINUTES)
    return jwt.encode({"sub": str(user_id), "exp": exp}, config.SECRET_KEY, algorithm="HS256")


def decode_token(token: str) -> int | None:
    try:
        return int(jwt.decode(token, config.SECRET_KEY, algorithms=["HS256"])["sub"])
    except (jwt.PyJWTError, KeyError, ValueError):
        return None


def new_salt() -> str:
    return secrets.token_hex(8)


def derive_pin(purpose: str, ref: int, salt: str) -> str:
    """6-digit PIN derived from the server secret and a per-record salt. Nothing readable is stored,
    but the owner can be shown it again in the app (useful when they lose it)."""
    digest = hmac.new(config.SECRET_KEY.encode(), f"pin:{purpose}:{ref}:{salt}".encode(), hashlib.sha256).digest()
    return f"{int.from_bytes(digest[:8], 'big') % 10**6:06d}"


def pin_ok(purpose: str, ref: int, salt: str | None, pin: str) -> bool:
    return bool(salt) and hmac.compare_digest(derive_pin(purpose, ref, salt), pin)


# --- very small in-memory login throttle (replace with Redis when running >1 instance) ---
_FAILS: dict[str, list[float]] = {}
_WINDOW, _MAX = 15 * 60, 5


def login_blocked(key: str) -> bool:
    now = time.time()
    _FAILS[key] = [t for t in _FAILS.get(key, []) if now - t < _WINDOW]
    return len(_FAILS[key]) >= _MAX


def record_login_failure(key: str) -> None:
    _FAILS.setdefault(key, []).append(time.time())


def clear_login_failures(key: str) -> None:
    _FAILS.pop(key, None)
