"""Fail-closed Windows Credential Locker access through keyring."""

from __future__ import annotations

from typing import Any


SERVICE_NAME = "DreamStory"


class CredentialStoreError(RuntimeError):
    """Raised when the Windows credential backend is unavailable."""


class WindowsCredentialStore:
    def __init__(self, keyring_api: Any | None = None) -> None:
        self._keyring_api = keyring_api

    def _api(self) -> Any:
        if self._keyring_api is None:
            try:
                import keyring
            except ImportError as exc:
                raise CredentialStoreError("Windows Credential Manager is unavailable") from exc
            self._keyring_api = keyring
        try:
            backend = self._keyring_api.get_keyring()
            backend_module = type(backend).__module__
            backend_priority = float(getattr(backend, "priority", 0))
        except Exception:
            raise CredentialStoreError("Windows Credential Manager is unavailable") from None
        if backend_priority <= 0 or not backend_module.startswith("keyring.backends.Windows"):
            raise CredentialStoreError("refusing to use a non-Windows credential backend")
        return self._keyring_api

    def set_secret(self, account: str, secret: str) -> None:
        if not account.strip() or not secret:
            raise CredentialStoreError("account and secret are required")
        try:
            self._api().set_password(SERVICE_NAME, account, secret)
        except CredentialStoreError:
            raise
        except Exception:
            raise CredentialStoreError("credential could not be stored") from None

    def get_secret(self, account: str) -> str | None:
        if not account.strip():
            raise CredentialStoreError("account is required")
        try:
            return self._api().get_password(SERVICE_NAME, account)
        except CredentialStoreError:
            raise
        except Exception:
            raise CredentialStoreError("credential could not be read") from None

    def clear_secret(self, account: str) -> None:
        if not account.strip():
            raise CredentialStoreError("account is required")
        try:
            api = self._api()
            if api.get_password(SERVICE_NAME, account) is None:
                return
            api.delete_password(SERVICE_NAME, account)
        except CredentialStoreError:
            raise
        except Exception:
            raise CredentialStoreError("credential could not be cleared") from None

