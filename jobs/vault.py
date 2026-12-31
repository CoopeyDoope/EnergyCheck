"""Encryption shared with docs/store.js: PBKDF2-SHA256, then AES-256-GCM over gzipped JSON."""
import base64
import gzip
import hashlib
import json
import os
import unicodedata

from cryptography.hazmat.primitives.ciphers.aead import AESGCM


def derive(passphrase: str, cfg: dict) -> bytes:
    text = unicodedata.normalize("NFC", passphrase.strip()).encode()
    return hashlib.pbkdf2_hmac("sha256", text, base64.b64decode(cfg["salt"]), cfg["iterations"], 32)


def seal(obj, key: bytes) -> str:
    iv = os.urandom(12)
    ct = AESGCM(key).encrypt(iv, gzip.compress(json.dumps(obj, separators=(",", ":")).encode()), None)
    return json.dumps({"v": 1, "iv": base64.b64encode(iv).decode(), "ct": base64.b64encode(ct).decode()})


def unseal(text: str, key: bytes):
    box = json.loads(text)
    plain = AESGCM(key).decrypt(base64.b64decode(box["iv"]), base64.b64decode(box["ct"]), None)
    return json.loads(gzip.decompress(plain))
