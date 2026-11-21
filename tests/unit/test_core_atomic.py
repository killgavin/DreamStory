"""Tests for the bounded atomic-replace retry helper."""

from __future__ import annotations

import errno

import pytest

from app.core import atomic


def _sharing_violation() -> PermissionError:
    exc = PermissionError(errno.EACCES, "in use")
    exc.winerror = 5
    return exc


def _fail_first_calls(monkeypatch, failures: int) -> list[int]:
    """Patch `os.replace` to raise `failures` sharing violations, then delegate."""
    real_replace = atomic.os.replace
    calls: list[int] = []

    def flaky_replace(src, dst):
        calls.append(1)
        if len(calls) <= failures:
            raise _sharing_violation()
        return real_replace(src, dst)

    monkeypatch.setattr(atomic.os, "replace", flaky_replace)
    return calls


def test_transient_sharing_violations_are_retried(monkeypatch, tmp_path):
    source = tmp_path / "value.tmp"
    target = tmp_path / "value.bin"
    source.write_text("payload", encoding="utf-8")
    calls = _fail_first_calls(monkeypatch, failures=2)
    delays: list[float] = []

    atomic.replace_atomically(source, target, sleep=delays.append)

    assert len(calls) == 3
    assert delays == [0.02, 0.04]
    assert target.read_text(encoding="utf-8") == "payload"


def test_exhausted_attempts_raise_and_sleep_once_per_retry(monkeypatch, tmp_path):
    source = tmp_path / "value.tmp"
    target = tmp_path / "value.bin"
    source.write_text("payload", encoding="utf-8")
    calls = _fail_first_calls(monkeypatch, failures=99)
    delays: list[float] = []

    with pytest.raises(PermissionError):
        atomic.replace_atomically(source, target, attempts=4, sleep=delays.append)

    assert len(calls) == 4
    assert delays == [0.02, 0.04, 0.08]


def test_default_delays_double_up_to_the_attempt_budget(monkeypatch, tmp_path):
    source = tmp_path / "value.tmp"
    target = tmp_path / "value.bin"
    source.write_text("payload", encoding="utf-8")
    _fail_first_calls(monkeypatch, failures=99)
    delays: list[float] = []

    with pytest.raises(PermissionError):
        atomic.replace_atomically(source, target, sleep=delays.append)

    assert delays == [0.02, 0.04, 0.08, 0.16]


def test_backoff_delay_is_capped_by_the_exponent_limit(monkeypatch, tmp_path):
    source = tmp_path / "value.tmp"
    target = tmp_path / "value.bin"
    source.write_text("payload", encoding="utf-8")
    _fail_first_calls(monkeypatch, failures=99)
    delays: list[float] = []

    with pytest.raises(PermissionError):
        atomic.replace_atomically(source, target, attempts=6, sleep=delays.append)

    assert delays == pytest.approx([0.02, 0.04, 0.08, 0.16, 0.32])


def test_single_attempt_never_sleeps(monkeypatch, tmp_path):
    source = tmp_path / "value.tmp"
    target = tmp_path / "value.bin"
    source.write_text("payload", encoding="utf-8")
    calls = _fail_first_calls(monkeypatch, failures=99)
    delays: list[float] = []

    with pytest.raises(PermissionError):
        atomic.replace_atomically(source, target, attempts=1, sleep=delays.append)

    assert len(calls) == 1
    assert delays == []


def test_non_transient_oserror_raises_immediately(monkeypatch, tmp_path):
    calls: list[int] = []

    def always_missing(src, dst):
        calls.append(1)
        raise FileNotFoundError(errno.ENOENT, "missing")

    monkeypatch.setattr(atomic.os, "replace", always_missing)
    delays: list[float] = []
    missing = tmp_path / "missing.tmp"

    with pytest.raises(FileNotFoundError):
        atomic.replace_atomically(missing, tmp_path / "dest.bin", sleep=delays.append)

    assert len(calls) == 1
    assert delays == []


@pytest.mark.parametrize("attempts", [0, -1])
def test_attempts_must_be_positive(attempts, tmp_path):
    with pytest.raises(ValueError):
        atomic.replace_atomically(tmp_path / "a", tmp_path / "b", attempts=attempts)


def test_negative_base_delay_is_rejected(tmp_path):
    with pytest.raises(ValueError):
        atomic.replace_atomically(tmp_path / "a", tmp_path / "b", base_delay=-0.01)


def test_helper_never_removes_the_source_on_failure(monkeypatch, tmp_path):
    source = tmp_path / "value.tmp"
    target = tmp_path / "value.bin"
    source.write_text("payload", encoding="utf-8")
    _fail_first_calls(monkeypatch, failures=99)

    with pytest.raises(PermissionError):
        atomic.replace_atomically(source, target, attempts=2, sleep=lambda _: None)

    assert source.read_text(encoding="utf-8") == "payload"
    assert not target.exists()


def test_real_replace_moves_content_and_drops_the_source(tmp_path):
    source = tmp_path / "value.tmp"
    target = tmp_path / "value.bin"
    source.write_text("payload", encoding="utf-8")

    atomic.replace_atomically(source, target, sleep=lambda _: pytest.fail("no retry expected"))

    assert target.read_text(encoding="utf-8") == "payload"
    assert not source.exists()
