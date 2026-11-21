"""Suite-wide guards for GUI tests that would otherwise open blocking Tk modals.

Why this exists: ``tkinter.messagebox.showerror`` (and ``showwarning`` /
``showinfo``) open a modal window and wait for a human click. In headless or
unattended runs nobody can click, so the call blocks the Tk event loop forever
and pytest never returns -- previously the whole ``pytest tests`` run stalled
at 54% and the faulthandler dump showed the blocking ``showerror`` frame.

The application modules import the ``tkinter.messagebox`` module object
(``from tkinter import messagebox``), so replacing the attributes on that one
module object also redirects ``app.gui.main_window`` and
``app.gui.pronunciation_review_dialog`` without touching production code.

Individual tests keep full control: a ``monkeypatch.setattr`` on the same
attribute wins for the duration of that test and is restored afterwards.
"""

from __future__ import annotations

from typing import Callable

import pytest

try:  # tkinter is optional for pure-logic tests; degrade gracefully without it.
    from tkinter import messagebox as _tk_messagebox
except Exception:  # pragma: no cover - exercised only on Tk-less interpreters
    _tk_messagebox = None  # type: ignore[assignment]

_MODAL_FUNCTIONS = ("showerror", "showwarning", "showinfo")

# Shared recorder inspected through the ``recorded_dialogs`` fixture.
_RECORDED: list[tuple[str, str, str]] = []


def _make_recorder(kind: str) -> Callable[..., str]:
    def _record(title: object = "", message: object = "", **_kwargs: object) -> str:
        _RECORDED.append((kind, str(title), str(message)))
        return "ok"

    return _record


@pytest.fixture(scope="session", autouse=True)
def _disable_blocking_tk_modals():
    """Replace modal message boxes with recorders for the whole session."""
    if _tk_messagebox is None:
        yield _RECORDED
        return
    saved: dict[str, Callable[..., str]] = {}
    for kind in _MODAL_FUNCTIONS:
        original = getattr(_tk_messagebox, kind, None)
        if original is None:
            continue
        saved[kind] = original
        setattr(_tk_messagebox, kind, _make_recorder(kind))
    try:
        yield _RECORDED
    finally:
        for kind, original in saved.items():
            setattr(_tk_messagebox, kind, original)
        _RECORDED.clear()


@pytest.fixture(autouse=True)
def _clear_recorded_dialogs(_disable_blocking_tk_modals):
    """Keep the recorder empty before and after every test."""
    _RECORDED.clear()
    yield
    _RECORDED.clear()


@pytest.fixture
def recorded_dialogs(_disable_blocking_tk_modals) -> list[tuple[str, str, str]]:
    """Return the ``(kind, title, message)`` tuples recorded during this test."""
    return _RECORDED
