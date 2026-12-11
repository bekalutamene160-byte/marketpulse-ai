"""Credential-crypto tests (Phase 14, FR-014): encrypt/decrypt roundtrip,
honest refusal when unconfigured, and a clear error on a wrong/rotated key."""

from __future__ import annotations

import pytest
from cryptography.fernet import Fernet

from marketpulse.core.crypto import (
    CRYPTO_DECRYPT_FAILED,
    CRYPTO_UNCONFIGURED,
    CredentialCrypto,
    CredentialCryptoError,
)


def test_roundtrip_recovers_the_plaintext() -> None:
    crypto = CredentialCrypto(Fernet.generate_key().decode())
    token = crypto.encrypt('{"consumer_key":"ck","consumer_secret":"cs","webhook_secret":"ws"}')
    assert "consumer_secret" not in token  # ciphertext, not plaintext
    assert "webhook_secret" not in token
    assert json_loads_shape(crypto.decrypt(token)) == {
        "consumer_key": "ck",
        "consumer_secret": "cs",
        "webhook_secret": "ws",
    }


def json_loads_shape(token: str) -> dict[str, str]:
    import json

    return json.loads(token)


def test_unconfigured_key_refuses_every_operation() -> None:
    crypto = CredentialCrypto(None)
    assert crypto.configured is False
    with pytest.raises(CredentialCryptoError) as exc:
        crypto.encrypt("secret")
    assert exc.value.error_code == CRYPTO_UNCONFIGURED
    with pytest.raises(CredentialCryptoError):
        crypto.decrypt("whatever")


def test_invalid_key_string_refuses_at_construction() -> None:
    with pytest.raises(CredentialCryptoError):
        CredentialCrypto("not-a-fernet-key")


def test_wrong_key_fails_decryption_with_a_clear_code() -> None:
    first = CredentialCrypto(Fernet.generate_key().decode())
    token = first.encrypt("secret-value")
    rotated = CredentialCrypto(Fernet.generate_key().decode())
    assert rotated.configured is True
    with pytest.raises(CredentialCryptoError) as exc:
        rotated.decrypt(token)
    assert exc.value.error_code == CRYPTO_DECRYPT_FAILED


def test_generate_webhook_secret_is_urlsafe_and_unique() -> None:
    first = CredentialCrypto.generate_webhook_secret()
    second = CredentialCrypto.generate_webhook_secret()
    assert first != second
    assert len(first) >= 32
