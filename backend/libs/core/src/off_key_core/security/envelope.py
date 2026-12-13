"""AES-256-GCM envelope encryption with zero-downtime dual-KEK rotation.

Each database credential record is encrypted with a fresh 256-bit data
encryption key (DEK), and the DEK is wrapped by an operator-supplied key
encryption key (KEK). Associated authenticated data (AAD) binds both ciphertexts
to the record id and protocol so ciphertext rows cannot be swapped across
records or protocols.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
from dataclasses import dataclass
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

_KEY_LEN = 32
_NONCE_LEN = 12


class EnvelopeError(Exception):
    """Base error for envelope encryption operations."""


class CredentialKeyUnavailableError(EnvelopeError):
    """Raised when no matching KEK is configured to seal or open a record."""


class EnvelopeDecryptionError(EnvelopeError):
    """Raised when AEAD authentication fails (wrong key, tamper, or AAD mismatch)."""


@dataclass(frozen=True)
class SealedEnvelope:
    """Persisted form of an envelope-encrypted secret payload."""

    kek_id: str
    wrapped_dek: bytes
    dek_nonce: bytes
    ciphertext: bytes
    data_nonce: bytes


def decode_kek(raw: str) -> bytes:
    """Decode a 32-byte KEK from 64-char hex or base64/base64url text."""
    text = raw.strip()
    if not text:
        raise ValueError("KEK value is empty")
    if len(text) == _KEY_LEN * 2:
        try:
            key = bytes.fromhex(text)
        except ValueError:
            key = b""
        if len(key) == _KEY_LEN:
            return key
    padded = text + "=" * ((4 - len(text) % 4) % 4)
    for decoder in (base64.urlsafe_b64decode, base64.b64decode):
        try:
            key = decoder(padded.encode("ascii"))
        except Exception:
            continue
        if len(key) == _KEY_LEN:
            return key
    raise ValueError(
        "Credential encryption key must decode to exactly 32 bytes "
        "(64 hex characters or base64/base64url)."
    )


def kek_fingerprint(key: bytes) -> str:
    """Stable non-secret 16-hex-character identifier for a KEK."""
    return hashlib.sha256(key).hexdigest()[:16]


def generate_kek() -> str:
    """Generate a fresh 32-byte KEK encoded as URL-safe base64."""
    return base64.urlsafe_b64encode(os.urandom(_KEY_LEN)).decode("ascii")


def _data_aad(record_id: str, protocol: str) -> bytes:
    return f"cred:{protocol}:{record_id}".encode()


def _dek_aad(record_id: str, protocol: str, kek_id: str) -> bytes:
    return f"dek:{protocol}:{record_id}:{kek_id}".encode()


class KeyRing:
    """Operator KEK ring supporting a primary key and optional previous key."""

    def __init__(self, primary: bytes | None, previous: bytes | None = None) -> None:
        if primary is not None and len(primary) != _KEY_LEN:
            raise ValueError("Primary KEK must be 32 bytes")
        if previous is not None and len(previous) != _KEY_LEN:
            raise ValueError("Previous KEK must be 32 bytes")
        self._primary_id: str | None = kek_fingerprint(primary) if primary else None
        self._keys: dict[str, bytes] = {}
        if previous is not None:
            self._keys[kek_fingerprint(previous)] = previous
        if primary is not None:
            self._keys[kek_fingerprint(primary)] = primary

    @classmethod
    def from_raw(
        cls,
        primary_raw: str | None,
        previous_raw: str | None = None,
    ) -> KeyRing:
        primary = (
            decode_kek(primary_raw) if primary_raw and primary_raw.strip() else None
        )
        previous = (
            decode_kek(previous_raw) if previous_raw and previous_raw.strip() else None
        )
        return cls(primary=primary, previous=previous)

    @property
    def configured(self) -> bool:
        return self._primary_id is not None

    @property
    def primary_id(self) -> str | None:
        return self._primary_id

    def _require_primary(self) -> tuple[str, bytes]:
        if self._primary_id is None:
            raise CredentialKeyUnavailableError(
                "Credential encryption key is not configured by the operator."
            )
        return self._primary_id, self._keys[self._primary_id]

    def seal(
        self,
        record_id: str,
        protocol: str,
        payload: dict[str, Any],
    ) -> SealedEnvelope:
        """Encrypt a JSON-serializable credential dict under a fresh DEK."""
        kek_id, kek = self._require_primary()
        dek = os.urandom(_KEY_LEN)
        data_nonce = os.urandom(_NONCE_LEN)
        dek_nonce = os.urandom(_NONCE_LEN)
        plaintext = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode(
            "utf-8"
        )
        ciphertext = AESGCM(dek).encrypt(
            data_nonce, plaintext, _data_aad(record_id, protocol)
        )
        wrapped_dek = AESGCM(kek).encrypt(
            dek_nonce, dek, _dek_aad(record_id, protocol, kek_id)
        )
        return SealedEnvelope(
            kek_id=kek_id,
            wrapped_dek=wrapped_dek,
            dek_nonce=dek_nonce,
            ciphertext=ciphertext,
            data_nonce=data_nonce,
        )

    def _unwrap_dek(
        self,
        record_id: str,
        protocol: str,
        envelope: SealedEnvelope,
    ) -> bytes:
        kek = self._keys.get(envelope.kek_id)
        if kek is None:
            raise CredentialKeyUnavailableError(
                "No configured credential encryption key matches "
                f"kek_id={envelope.kek_id}."
            )
        try:
            return AESGCM(kek).decrypt(
                envelope.dek_nonce,
                envelope.wrapped_dek,
                _dek_aad(record_id, protocol, envelope.kek_id),
            )
        except InvalidTag as exc:
            raise EnvelopeDecryptionError("Failed to unwrap credential DEK") from exc

    def open(
        self,
        record_id: str,
        protocol: str,
        envelope: SealedEnvelope,
    ) -> dict[str, Any]:
        """Unwrap the DEK and decrypt the credential payload."""
        dek = self._unwrap_dek(record_id, protocol, envelope)
        try:
            plaintext = AESGCM(dek).decrypt(
                envelope.data_nonce,
                envelope.ciphertext,
                _data_aad(record_id, protocol),
            )
        except InvalidTag as exc:
            raise EnvelopeDecryptionError(
                "Failed to decrypt credential payload"
            ) from exc
        data = json.loads(plaintext.decode("utf-8"))
        if not isinstance(data, dict):
            raise EnvelopeDecryptionError("Decrypted credential payload is invalid")
        return data

    def rewrap(
        self,
        record_id: str,
        protocol: str,
        envelope: SealedEnvelope,
    ) -> SealedEnvelope:
        """Re-wrap an existing DEK under the primary KEK without decrypting data."""
        primary_id, primary_kek = self._require_primary()
        if envelope.kek_id == primary_id:
            return envelope
        dek = self._unwrap_dek(record_id, protocol, envelope)
        new_dek_nonce = os.urandom(_NONCE_LEN)
        new_wrapped = AESGCM(primary_kek).encrypt(
            new_dek_nonce, dek, _dek_aad(record_id, protocol, primary_id)
        )
        return SealedEnvelope(
            kek_id=primary_id,
            wrapped_dek=new_wrapped,
            dek_nonce=new_dek_nonce,
            ciphertext=envelope.ciphertext,
            data_nonce=envelope.data_nonce,
        )
