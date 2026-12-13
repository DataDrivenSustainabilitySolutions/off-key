"""Unit tests for AES-256-GCM envelope encryption and dual-KEK rotation."""

import base64
import os

import pytest
from off_key_core.security.envelope import (
    CredentialKeyUnavailableError,
    EnvelopeDecryptionError,
    KeyRing,
    SealedEnvelope,
    decode_kek,
    generate_kek,
    kek_fingerprint,
)


def test_decode_kek_accepts_base64url_standard_base64_and_hex():
    raw = os.urandom(32)
    assert decode_kek(raw.hex()) == raw
    assert decode_kek(base64.urlsafe_b64encode(raw).decode()) == raw
    assert decode_kek(base64.urlsafe_b64encode(raw).decode().rstrip("=")) == raw
    assert decode_kek(base64.b64encode(raw).decode()) == raw


def test_decode_kek_rejects_wrong_length():
    with pytest.raises(ValueError, match="32 bytes"):
        decode_kek("short-key")
    with pytest.raises(ValueError, match="32 bytes"):
        decode_kek((b"x" * 16).hex())


def test_seal_and_open_round_trip():
    ring = KeyRing.from_raw(generate_kek())
    assert ring.configured is True
    assert ring.primary_id is not None

    envelope = ring.seal(
        "mqtt-prod", "mqtt", {"username": "plant", "password": "s3cr3t-value"}
    )
    assert envelope.kek_id == ring.primary_id
    assert b"s3cr3t-value" not in envelope.ciphertext
    assert b"s3cr3t-value" not in envelope.wrapped_dek

    opened = ring.open("mqtt-prod", "mqtt", envelope)
    assert opened == {"username": "plant", "password": "s3cr3t-value"}


def test_aad_blocks_record_id_or_protocol_swap():
    ring = KeyRing.from_raw(generate_kek())
    envelope = ring.seal("cred-a", "mqtt", {"username": "u", "password": "p"})

    with pytest.raises(EnvelopeDecryptionError):
        ring.open("cred-b", "mqtt", envelope)
    with pytest.raises(EnvelopeDecryptionError):
        ring.open("cred-a", "http", envelope)

    # Tampering ciphertext fails authentication
    tampered = SealedEnvelope(
        kek_id=envelope.kek_id,
        wrapped_dek=envelope.wrapped_dek,
        dek_nonce=envelope.dek_nonce,
        ciphertext=bytes([envelope.ciphertext[0] ^ 0xFF]) + envelope.ciphertext[1:],
        data_nonce=envelope.data_nonce,
    )
    with pytest.raises(EnvelopeDecryptionError):
        ring.open("cred-a", "mqtt", tampered)


def test_dual_kek_zero_downtime_rotation():
    old_kek = generate_kek()
    new_kek = generate_kek()

    ring_v1 = KeyRing.from_raw(old_kek)
    sealed_v1 = ring_v1.seal("api-1", "http", {"token": "tok-123"})
    assert sealed_v1.kek_id == kek_fingerprint(decode_kek(old_kek))

    # Stage 1: deploy new primary with old as previous -> still opens v1 records
    ring_v2 = KeyRing.from_raw(new_kek, old_kek)
    assert ring_v2.open("api-1", "http", sealed_v1) == {"token": "tok-123"}

    # Stage 2: re-wrap DEK under primary KEK
    rewrapped = ring_v2.rewrap("api-1", "http", sealed_v1)
    assert rewrapped.kek_id == ring_v2.primary_id
    assert rewrapped.ciphertext == sealed_v1.ciphertext
    assert rewrapped.wrapped_dek != sealed_v1.wrapped_dek

    # Stage 3: drop old KEK -> rewrapped record opens cleanly, old record fails closed
    ring_v3 = KeyRing.from_raw(new_kek)
    assert ring_v3.open("api-1", "http", rewrapped) == {"token": "tok-123"}
    with pytest.raises(CredentialKeyUnavailableError):
        ring_v3.open("api-1", "http", sealed_v1)


def test_unconfigured_keyring_fails_closed():
    ring = KeyRing.from_raw("")
    assert ring.configured is False
    with pytest.raises(CredentialKeyUnavailableError):
        ring.seal("cred", "mqtt", {"username": "u", "password": "p"})
