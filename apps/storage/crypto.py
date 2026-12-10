"""Application-level encryption for health data at rest (Law 151/2020, docs section 9).

* Rows holding personal or health data are stored as AES-256-GCM ciphertext.
  The row's table and primary key are the "associated data", so a ciphertext
  copied into another row does not decrypt.
* Values we must look up (a phone number) are stored only as a keyed HMAC
  ("blind index"), never in clear.
* Keys have an id. The current key encrypts; old keys (DATA_ENCRYPTION_OLD_KEYS)
  still decrypt until ``python -m apps.storage.keys rotate`` has re-encrypted
  every row with the current one.

Key format: ``<id>:<base64 of 32 random bytes>``, e.g. made by
``python -m apps.storage.keys new``. Keep keys out of the database and out of git
(a secrets manager in production).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
from datetime import datetime, timezone
from typing import Any

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

KEY_ID = re.compile(r"^[a-z0-9]{1,16}$")


class KeyConfigError(ValueError):
    pass


class DecryptionError(ValueError):
    pass


def parse_key(spec: str) -> tuple[str, bytes]:
    try:
        kid, b64 = spec.strip().split(":", 1)
        raw = base64.urlsafe_b64decode(b64 + "=" * (-len(b64) % 4))
    except ValueError as e:
        raise KeyConfigError("encryption key must look like '<id>:<base64>'") from e
    if not KEY_ID.match(kid):
        raise KeyConfigError("key id: 1-16 lower-case letters or digits")
    if len(raw) != 32:
        raise KeyConfigError("encryption key must be 32 bytes (AES-256)")
    return kid, raw


def new_key_spec() -> str:
    kid = "k" + datetime.now(timezone.utc).strftime("%Y%m%d%H%M")
    return f"{kid}:{base64.urlsafe_b64encode(os.urandom(32)).decode().rstrip('=')}"


class FieldCipher:
    def __init__(self, current: str, old: list[str] | None = None):
        kid, key = parse_key(current)
        self.current_id = kid
        self._keys = {kid: key}
        for spec in old or []:
            okid, okey = parse_key(spec)
            if okid in self._keys and self._keys[okid] != okey:
                raise KeyConfigError(f"two different keys share the id {okid!r}")
            self._keys.setdefault(okid, okey)
        # Separate sub-key for blind indexes, derived from the current key.
        self._index_key = HKDF(algorithm=SHA256(), length=32, salt=None,
                               info=b"patientai blind index v1").derive(key)

    @classmethod
    def from_settings(cls) -> "FieldCipher":
        from apps.agents.shared.config import get_settings
        s = get_settings()
        if not s.data_encryption_key:
            raise KeyConfigError("DATABASE_URL is set but DATA_ENCRYPTION_KEY is not: "
                                 "generate one with `python -m apps.storage.keys new`")
        old = [k for k in s.data_encryption_old_keys.split(",") if k.strip()]
        return cls(s.data_encryption_key, old)

    # -- encryption --------------------------------------------------------- #
    def encrypt(self, plaintext: bytes, aad: str) -> str:
        nonce = os.urandom(12)
        ct = AESGCM(self._keys[self.current_id]).encrypt(nonce, plaintext, aad.encode())
        b64 = lambda b: base64.urlsafe_b64encode(b).decode().rstrip("=")  # noqa: E731
        return f"{self.current_id}.{b64(nonce)}.{b64(ct)}"

    def decrypt(self, token: str, aad: str) -> bytes:
        try:
            kid, n64, c64 = token.split(".")
            key = self._keys[kid]
        except (ValueError, KeyError):
            raise DecryptionError("unknown key id or malformed ciphertext") from None
        unb64 = lambda s: base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))  # noqa: E731
        try:
            return AESGCM(key).decrypt(unb64(n64), unb64(c64), aad.encode())
        except Exception:
            raise DecryptionError("ciphertext failed authentication (wrong key, row or tampering)") from None

    def encrypt_json(self, obj: Any, aad: str) -> str:
        return self.encrypt(json.dumps(obj, ensure_ascii=False, default=str).encode(), aad)

    def decrypt_json(self, token: str, aad: str) -> Any:
        return json.loads(self.decrypt(token, aad))

    def key_id(self, token: str) -> str:
        return token.split(".", 1)[0]

    # -- lookup without clear text ------------------------------------------ #
    def blind_index(self, value: str, purpose: str) -> str:
        msg = f"{purpose}\x00{value.strip().lower()}".encode()
        return hmac.new(self._index_key, msg, hashlib.sha256).hexdigest()
