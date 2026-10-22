"""Persistent Windows User environment-variable operations for API keys."""

from __future__ import annotations

import os

from app.config.settings import SettingsError, validate_environment_variable_name


class EnvironmentVariableError(RuntimeError):
    """Raised when a User-scoped environment variable cannot be changed."""


def save_user_environment_variable(name: str, value: str) -> None:
    """Persist one value in HKCU and make it visible to this process immediately."""
    try:
        clean_name = validate_environment_variable_name(name)
        if not isinstance(value, str) or not value or "\x00" in value:
            raise EnvironmentVariableError("environment variable value is invalid")
        try:
            import winreg
        except ImportError:
            raise EnvironmentVariableError("Windows user environment is unavailable") from None

        key_path = r"Environment"
        try:
            with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_SET_VALUE) as key:
                winreg.SetValueEx(key, clean_name, 0, winreg.REG_SZ, value)
        except OSError:
            raise EnvironmentVariableError("environment variable could not be saved") from None
        os.environ[clean_name] = value
    except SettingsError:
        raise EnvironmentVariableError("environment variable name is invalid") from None


def clear_user_environment_variable(name: str) -> None:
    """Remove one User-scoped value and its current-process copy only."""
    try:
        clean_name = validate_environment_variable_name(name)
        try:
            import winreg
        except ImportError:
            raise EnvironmentVariableError("Windows user environment is unavailable") from None

        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Environment",
                0,
                winreg.KEY_SET_VALUE,
            ) as key:
                try:
                    winreg.DeleteValue(key, clean_name)
                except FileNotFoundError:
                    pass
        except FileNotFoundError:
            pass
        except OSError:
            raise EnvironmentVariableError("environment variable could not be cleared") from None
        os.environ.pop(clean_name, None)
    except SettingsError:
        raise EnvironmentVariableError("environment variable name is invalid") from None
