"""Credential encryption at rest (Phase 14, FR-014 + §7.4).

API/webhook credentials are stored server-side ENCRYPTED and never exposed
back to browser code. Fernet (AES-128-CBC + HMAC-SHA256, ``cryptography``)
with the key from ``MP_CREDENTIALS_KEY``.

- Generate a key:
  ``python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"``
- Unset key: credential operations FAIL with a clear configuration error —
  the system never falls back to plaintext storage (ADR-012: honest).
- Wrong/rotated key: decryption fails with ``CREDENTIAL_DECRYPT_FAILED`` —
  the operator re-connects the source (rotation is an audited action).
"""

from __future__ import annotations

import secrets

from cryptography.fernet import Fernet, InvalidToken

CRYPTO_UNCONFIGURED = "CREDENTIALS_KEY_UNCONFIGURED"
CRYPTO_DECRYPT_FAILED = "CREDENTIAL_DECRYPT_FAILED"


class CredentialCryptoError(Exception):
    """A credential-crypto configuration/decryption failure — PERMANENT."""

    def __init__(self, message: str, *, error_code: str) -> None:
        super().__init__(message)
        self.message = message
        self.error_code = error_code


class CredentialCrypto:
    """Encrypt/decrypt short secret payloads with one Fernet key.

    ``None`` key = unconfigured: every operation raises honestly instead of
    degrading to plaintext.
    """

    def __init__(self, key: str | None) -> None:
        self._fernet: Fernet | None = None
        if key:
            try:
                self._fernet = Fernet(key.encode())
            except (ValueError, TypeError) as exc:
                raise CredentialCryptoError(
                    "MP_CREDENTIALS_KEY is not a valid Fernet key.",
                    error_code=CRYPTO_UNCONFIGURED,
                ) from exc

    @property
    def configured(self) -> bool:
        return self._fernet is not None

    def encrypt(self, plaintext: str) -> str:
        if self._fernet is None:
            raise CredentialCryptoError(
                "Credential storage is not configured: set MP_CREDENTIALS_KEY "
                "(a Fernet key) before connecting API sources.",
                error_code=CRYPTO_UNCONFIGURED,
            )
        return self._fernet.encrypt(plaintext.encode()).decode()

    def decrypt(self, token: str) -> str:
        if self._fernet is None:
            raise CredentialCryptoError(
                "Credential storage is not configured: set MP_CREDENTIALS_KEY.",
                error_code=CRYPTO_UNCONFIGURED,
            )
        try:
            return self._fernet.decrypt(token.encode()).decode()
        except InvalidToken as exc:
            raise CredentialCryptoError(
                "Stored credentials cannot be decrypted with the configured key "
                "(the key changed?). Reconnect the source.",
                error_code=CRYPTO_DECRYPT_FAILED,
            ) from exc

    @staticmethod
    def generate_webhook_secret() -> str:
        """A fresh provider-webhook shared secret (shown to the owner ONCE)."""
        return secrets.token_urlsafe(32)
