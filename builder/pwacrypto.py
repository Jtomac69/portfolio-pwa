"""Cifratura condivisa tra builder, app Docker e PWA (WebCrypto).

Busta JSON: {"v":1,"kdf":"pbkdf2-sha256","it":N,"salt":b64,"iv":b64,"ct":b64}
- chiave: PBKDF2-HMAC-SHA256(passphrase, salt, it) -> 256 bit
- payload: JSON UTF-8 compresso gzip, cifrato AES-256-GCM (il tag di 16 byte e in coda a ct, come WebCrypto)
"""
from __future__ import annotations

import base64
import gzip
import json
import os

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

ITERATIONS = 310_000          # OWASP 2023 per PBKDF2-SHA256; ~0,5 s su iPad Air 3


def _key(passphrase: str, salt: bytes, it: int) -> bytes:
    return PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=it).derive(passphrase.encode())


def encrypt(obj, passphrase: str, it: int = ITERATIONS) -> str:
    if not passphrase or len(passphrase) < 12:
        raise ValueError("passphrase troppo corta (minimo 12 caratteri)")
    salt, iv = os.urandom(16), os.urandom(12)
    raw = gzip.compress(json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode(), mtime=0)
    ct = AESGCM(_key(passphrase, salt, it)).encrypt(iv, raw, None)
    b = lambda x: base64.b64encode(x).decode()
    return json.dumps({"v": 1, "kdf": "pbkdf2-sha256", "it": it, "salt": b(salt), "iv": b(iv), "ct": b(ct)})


def decrypt(envelope: str, passphrase: str):
    e = json.loads(envelope)
    d = base64.b64decode
    raw = AESGCM(_key(passphrase, d(e["salt"]), int(e["it"]))).decrypt(d(e["iv"]), d(e["ct"]), None)
    return json.loads(gzip.decompress(raw))
