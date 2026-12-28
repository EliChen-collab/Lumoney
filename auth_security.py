"""Password hashing, opaque sessions, CSRF and basic auth throttling."""
from __future__ import annotations
import hashlib, hmac, os, secrets, threading, time
from datetime import datetime, timedelta, timezone
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
PASSWORDS = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=2, hash_len=32, salt_len=16)
SESSION_TTL_SECONDS = max(900, min(int(os.getenv("SESSION_TTL_SECONDS", "1209600")), 2592000))
SESSION_COOKIE = "lumoney_session"
_rate_lock = threading.Lock()
_rate_buckets: dict[str, list[float]] = {}
def hash_password(password: str) -> str:
    if not isinstance(password, str) or len(password) < 12 or len(password) > 1024:
        raise ValueError("Password must be between 12 and 1024 characters.")
    return PASSWORDS.hash(password)
def verify_password(encoded: str, password: str) -> bool:
    try:
        return PASSWORDS.verify(encoded, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError, TypeError):
        return False
def new_session_material():
    token, csrf = secrets.token_urlsafe(48), secrets.token_urlsafe(32)
    return token, token_digest(token), csrf
def token_digest(value: str) -> str:
    secret = os.getenv("SESSION_SECRET", "lumoney-development-session-secret-change-me").encode()
    return hmac.new(secret, value.encode(), hashlib.sha256).hexdigest()
def csrf_valid(expected: str, supplied: str | None) -> bool:
    return bool(supplied) and hmac.compare_digest(token_digest(expected), token_digest(supplied))
def session_expiry():
    return datetime.now(timezone.utc) + timedelta(seconds=SESSION_TTL_SECONDS)
def rate_limited(key: str, limit: int = 8, window: int = 900) -> bool:
    now = time.monotonic()
    with _rate_lock:
        recent = [t for t in _rate_buckets.get(key, []) if now - t < window]
        if len(recent) >= limit:
            _rate_buckets[key] = recent
            return True
        recent.append(now)
        _rate_buckets[key] = recent
        return False
