"""Authenticated, versioned cache records shared by Redis and local disk."""
import hmac
import os
import pickle
import struct
import time

HEADER = struct.Struct("!4sd")
MAGIC = b"F1C1"
_LOCAL_SECRET = os.urandom(32)


def _cache_mac(key: str, payload: bytes) -> bytes:
    # Separate cache signatures from login tokens and bind each value to its key.
    from app.security import auth_secret
    secret = auth_secret() if os.getenv("AUTH_PEPPER") or os.getenv("BOT_TOKEN") else _LOCAL_SECRET
    derived = hmac.digest(secret, b"f1hub/cache/v1", "sha256")
    mac = hmac.new(derived, key.encode() + b"\0", "sha256")
    mac.update(payload)
    return mac.digest()


def pack(key, value, expires):
    body = HEADER.pack(MAGIC, expires) + pickle.dumps(value)
    return body + _cache_mac(key, body)


def unpack(key, raw):
    body, signature = raw[:-32], raw[-32:]
    if not hmac.compare_digest(_cache_mac(key, body), signature):
        raise ValueError("Unsigned cache entry")
    magic, expires = HEADER.unpack_from(body)
    if magic != MAGIC or expires <= time.time():
        raise ValueError("Expired cache entry")
    return expires, pickle.loads(body[HEADER.size:])
