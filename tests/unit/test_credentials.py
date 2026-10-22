import pytest

from app.security.credentials import CredentialStoreError, WindowsCredentialStore


class _WindowsBackend:
    __module__ = "keyring.backends.Windows"
    priority = 1


class _KeyringApi:
    def __init__(self, backend=None):
        self.backend = backend or _WindowsBackend()
        self.values = {}

    def get_keyring(self):
        return self.backend

    def set_password(self, service, account, secret):
        self.values[(service, account)] = secret

    def get_password(self, service, account):
        return self.values.get((service, account))

    def delete_password(self, service, account):
        self.values.pop((service, account), None)


def test_credential_facade_uses_only_windows_keyring_backend():
    api = _KeyringApi()
    store = WindowsCredentialStore(api)
    store.set_secret("llm", "test-secret")
    assert store.get_secret("llm") == "test-secret"
    store.clear_secret("llm")
    assert store.get_secret("llm") is None
    store.clear_secret("llm")


def test_credential_facade_fails_closed_for_non_windows_backend():
    class FileBackend:
        __module__ = "keyrings.alt.file"
        priority = 1

    with pytest.raises(CredentialStoreError):
        WindowsCredentialStore(_KeyringApi(FileBackend())).get_secret("llm")

