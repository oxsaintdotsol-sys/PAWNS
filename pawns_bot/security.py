"""Security utilities: authenticated PII encryption at rest and legal document hashing."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
from typing import Any


def hash_document_text(text: str) -> str:
    """Return a deterministic SHA-256 hex digest of an agreement/disclosure document."""
    return hashlib.sha256(text.strip().encode("utf-8")).hexdigest()


def mask_sensitive(value: str, visible: int = 4) -> str:
    """Mask sensitive strings (IDs, emails, phone numbers) for safe logging/previews."""
    cleaned = (value or "").strip()
    if not cleaned:
        return ""
    if len(cleaned) <= visible:
        return "*" * len(cleaned)
    return ("*" * max(3, len(cleaned) - visible)) + cleaned[-visible:]


def _derive_keys(key_material: str, salt: bytes) -> tuple[bytes, bytes]:
    derived = hashlib.pbkdf2_hmac(
        "sha256",
        key_material.encode("utf-8"),
        salt,
        120_000,
        dklen=64,
    )
    return derived[:32], derived[32:]


def _xor_keystream(data: bytes, enc_key: bytes, nonce: bytes) -> bytes:
    out = bytearray(len(data))
    counter = 0
    offset = 0
    while offset < len(data):
        block = hashlib.sha256(enc_key + nonce + counter.to_bytes(4, "big")).digest()
        chunk = data[offset : offset + len(block)]
        for i, b in enumerate(chunk):
            out[offset + i] = b ^ block[i]
        offset += len(chunk)
        counter += 1
    return bytes(out)


def encrypt_value(plaintext: str, key_material: str) -> str:
    """Encrypt plaintext using encrypt-then-MAC (PBKDF2-SHA256 + SHA256-CTR + HMAC-SHA256)."""
    if not key_material:
        raise ValueError("Encryption key material is required")
    raw = plaintext.encode("utf-8")
    salt = secrets.token_bytes(16)
    nonce = secrets.token_bytes(16)
    enc_key, mac_key = _derive_keys(key_material, salt)
    ciphertext = _xor_keystream(raw, enc_key, nonce)
    tag = hmac.new(mac_key, b"v1" + salt + nonce + ciphertext, hashlib.sha256).digest()
    token = base64.urlsafe_b64encode(salt + nonce + tag + ciphertext).decode("ascii")
    return f"v1:{token}"


def decrypt_value(token: str, key_material: str) -> str:
    """Verify HMAC tag and decrypt a v1 encrypted token."""
    if not token or not token.startswith("v1:"):
        raise ValueError("Unsupported encrypted token format")
    raw = base64.urlsafe_b64decode(token[3:].encode("ascii"))
    if len(raw) < 64:
        raise ValueError("Corrupted encrypted token")
    salt = raw[:16]
    nonce = raw[16:32]
    tag = raw[32:64]
    ciphertext = raw[64:]
    enc_key, mac_key = _derive_keys(key_material, salt)
    expected_tag = hmac.new(mac_key, b"v1" + salt + nonce + ciphertext, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected_tag):
        raise ValueError("Encrypted payload authentication failed")
    plaintext = _xor_keystream(ciphertext, enc_key, nonce)
    return plaintext.decode("utf-8")


def encrypt_json(payload: dict[str, Any], key_material: str) -> str:
    """Serialize a dictionary to JSON and encrypt it at rest."""
    return encrypt_value(json.dumps(payload, sort_keys=True, default=str), key_material)


def decrypt_json(token: str, key_material: str) -> dict[str, Any]:
    """Decrypt and deserialize a JSON dictionary."""
    return json.loads(decrypt_value(token, key_material))

