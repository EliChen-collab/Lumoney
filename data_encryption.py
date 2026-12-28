"""Authenticated encryption for private financial records (AES-256-GCM)."""
from __future__ import annotations
import base64, json, os, secrets
from pathlib import Path
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

ROOT = Path(__file__).resolve().parent

def _key() -> bytes:
    value = os.getenv("DATA_ENCRYPTION_KEY", "").strip()
    if value:
        try:
            key = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
        except Exception as exc:
            raise RuntimeError("DATA_ENCRYPTION_KEY must be URL-safe base64 for exactly 32 random bytes.") from exc
        if len(key) != 32:
            raise RuntimeError("DATA_ENCRYPTION_KEY must decode to exactly 32 bytes.")
        return key
    if os.getenv("APP_ENV", "development").lower() == "production":
        raise RuntimeError("Production requires DATA_ENCRYPTION_KEY (32 random bytes, URL-safe base64) from the deployment secret store.")
    path = ROOT / "data" / ".data_encryption_key"
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as stream:
            stream.write(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode("ascii"))
    except FileExistsError:
        pass
    os.chmod(path, 0o600)
    value = path.read_text(encoding="ascii").strip()
    key = base64.urlsafe_b64decode(value)
    if len(key) != 32:
        raise RuntimeError("Local data-encryption key file is invalid.")
    return key

def encrypt_json(value, associated_data: str) -> str:
    nonce = secrets.token_bytes(12)
    raw = json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str).encode("utf-8")
    encrypted = AESGCM(_key()).encrypt(nonce, raw, associated_data.encode("utf-8"))
    return "v1." + base64.urlsafe_b64encode(nonce + encrypted).decode("ascii")

def decrypt_json(value: str, associated_data: str):
    if not isinstance(value, str) or not value.startswith("v1."):
        raise ValueError("Encrypted financial data has an unsupported format.")
    raw = base64.urlsafe_b64decode(value[3:])
    if len(raw) < 29:
        raise ValueError("Encrypted financial data is truncated.")
    plain = AESGCM(_key()).decrypt(raw[:12], raw[12:], associated_data.encode("utf-8"))
    return json.loads(plain.decode("utf-8"))


def generate_key() -> str:
    """Generate a deployable 32-byte key; print only when explicitly called by an operator."""
    return base64.urlsafe_b64encode(secrets.token_bytes(32)).decode("ascii")
