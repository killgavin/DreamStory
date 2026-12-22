"""Offline contract tests for pronunciation review UI helpers."""

from __future__ import annotations

import hashlib
import queue
import threading
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

from app.config.settings import AppSettings
from app.gui.pronunciation_review_dialog import (
    candidate_context,
    codepoint_to_tk_index,
    make_chunk_authorization,
    override_signature,
    PronunciationReviewDialog,
    remove_confirmed_override,
    sentence_preview_range,
    set_confirmed_override,
)
from app.models import JobState, PronunciationCandidate, PronunciationCandidateState, PronunciationOverride


def test_codepoint_offsets_and_candidate_context_keep_emoji_and_combining_marks() -> None:
    """Keep Python source positions stable for supplementary and combining characters."""
    text = "A😀銀行 e\u0301 後文"
    candidate = PronunciationCandidate(
        quote="😀銀行", target_character="行", reading_bopomofo="ㄏㄤˊ", reason="詞語語境",
        chunk_id="chunk-1", source_text_sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
        start=3, end=4, state=PronunciationCandidateState.LOCATABLE,
    )

    assert codepoint_to_tk_index(text, 3) == "1.0+3c"
    assert text[3:4] == candidate.target_character
    assert "e\u0301" in candidate_context(text, candidate)
    assert sentence_preview_range("前句。銀行行員！後句", 4, 5) == (3, 8)


def test_chunk_authorization_requires_current_host_and_verified_zero_cost() -> None:
    """Reject authorization when the host or NT$0 quota facts do not match."""
    settings = replace(AppSettings().llm, base_url="https://llm.example/v1", allow_remote=True)

    allowed = make_chunk_authorization(settings, "llm.example", confirmed=True)
    denied = make_chunk_authorization(settings, "other.example", confirmed=True)
    refused = make_chunk_authorization(settings, "llm.example", confirmed=False)
    unknown_cost = make_chunk_authorization(settings, "llm.example", confirmed=True, estimated_cost_twd=None)
    unverified_quota = make_chunk_authorization(settings, "llm.example", confirmed=True, quota_verified=False)

    assert allowed is not None and allowed.permits(settings)
    assert denied is None
    assert refused is None
    assert unknown_cost is None
    assert unverified_quota is None


def test_fake_preview_uses_sentence_range_and_cleans_temporary_audio() -> None:
    """Verify selected position expands to its sentence and the temp WAV is cleaned."""
    path = Path("preview.wav")
    calls: list[tuple[object, ...]] = []

    class Runner:
        settings = SimpleNamespace(tts=SimpleNamespace(provider="mock"))

        def preview_pronunciation(self, job_id, start, end, **kwargs):
            calls.append(("preview", job_id, start, end, kwargs["cancel_event"]))
            return path

        def cleanup_pronunciation_preview(self, job_id, preview_path):
            calls.append(("cleanup", job_id, preview_path))

    dialog = object.__new__(PronunciationReviewDialog)
    dialog.runner = Runner()
    dialog.job_id = "job-1"
    dialog.text = "前句。銀行行員！後句"
    dialog.manifest = SimpleNamespace(tts_provider="mock")
    dialog._active_range = lambda: (4, 5, "行")
    dialog.worker = None
    dialog.events = queue.Queue()
    dialog.operation_id = 0
    dialog.cancel_event = threading.Event()
    dialog.status_var = SimpleNamespace(set=lambda _value: None)
    dialog.azure_key_provider = None
    dialog.azure_prepare = lambda: False
    dialog._azure_active = False
    dialog.azure_finish = lambda: None
    dialog.audio_player = lambda actual_path, cancel: calls.append(("play", actual_path, cancel.is_set()))

    dialog.start_preview()
    assert dialog.worker is not None
    dialog.worker.join(timeout=2)

    assert not dialog.worker.is_alive()
    assert calls == [
        ("preview", "job-1", 3, 8, dialog.cancel_event),
        ("play", path, False),
        ("cleanup", "job-1", path),
    ]


def test_cancel_wakes_revision_worker_waiting_for_ui_plan_decision() -> None:
    """Ensure cancelling a pending revision releases its worker without creating a child."""
    planned = threading.Event()
    create_calls: list[bool] = []

    class Runner:
        def plan_pronunciation_revision(self, _job_id, _overrides):
            return SimpleNamespace(estimated_azure_calls=0)

        def create_pronunciation_revision(self, *_args, **_kwargs):
            create_calls.append(True)

    dialog = object.__new__(PronunciationReviewDialog)
    dialog.runner = Runner()
    dialog.job_id = "parent"
    override = PronunciationOverride(0, 1, "行", "ㄏㄤˊ", "a" * 64)
    dialog.overrides = (override,)
    dialog.base_overrides = ()
    dialog.manifest = SimpleNamespace(state=JobState.COMPLETED)
    dialog.worker = None
    dialog.events = queue.Queue()
    dialog.operation_id = 0
    dialog.cancel_event = threading.Event()
    dialog.status_var = SimpleNamespace(set=lambda _value: None)
    dialog._authorization_waiters = {}
    dialog.audio_stopper = lambda: None
    dialog._azure_active = False
    dialog.azure_finish = lambda: None

    dialog.start_revision()
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        try:
            kind, _payload = dialog.events.get(timeout=0.02)
        except queue.Empty:
            continue
        if kind == "plan":
            planned.set()
            break
    assert planned.is_set()
    dialog.cancel()
    assert dialog.worker is not None
    dialog.worker.join(timeout=2)

    assert not dialog.worker.is_alive()
    assert dialog._revision_waiter is None
    assert create_calls == []


def test_revision_override_edits_are_local_and_support_removal() -> None:
    """Revision editing creates a child-only settings set and can restore defaults."""
    digest = "a" * 64
    original = PronunciationOverride(2, 3, "行", "ㄏㄤˊ", digest)
    replacement = PronunciationOverride(2, 3, "行", "ㄒㄧㄥˊ", digest)
    parent_overrides = (original,)

    revised = set_confirmed_override(parent_overrides, replacement, replace_existing=True)
    assert revised == (replacement,)
    assert parent_overrides == (original,)
    assert override_signature(revised) != override_signature((original,))
    assert remove_confirmed_override(revised, 2, 3) == ()


def _poll_revision_plan(monkeypatch, estimated_cost_ntd, *, answer=True):
    """Drive the dialog's plan event with a fake Azure revision plan."""
    prompts: list[tuple[object, ...]] = []

    def askyesno(*args, **kwargs):
        prompts.append(args)
        return answer

    monkeypatch.setattr(
        "app.gui.pronunciation_review_dialog.messagebox.askyesno", askyesno
    )
    plan = SimpleNamespace(
        estimated_azure_calls=1,
        estimated_cost_ntd=estimated_cost_ntd,
        regenerate_segment_indices=(0,),
        reused_segment_indices=(),
        requires_full_regeneration=False,
    )
    dialog = object.__new__(PronunciationReviewDialog)
    dialog.events = queue.Queue()
    dialog.events.put(("plan", (0, plan)))
    dialog.operation_id = 0
    dialog.window = SimpleNamespace(winfo_exists=lambda: False)
    dialog.status_var = SimpleNamespace(set=lambda _value: None)
    dialog.azure_prepare = lambda: True
    dialog._azure_active = False
    response = [False, False]
    dialog._revision_waiter = (threading.Event(), response)
    dialog._poll()
    return dialog, response, prompts


def test_azure_revision_unknown_cost_asks_user_to_verify_zero(monkeypatch) -> None:
    """None is unknown, not NT$0: explicit F0-headroom confirmation gates it."""
    dialog, response, prompts = _poll_revision_plan(monkeypatch, None)

    assert response == [True, True]
    assert dialog._revision_azure_verified is True
    assert len(prompts) == 1
    assert "無法估算" in prompts[0][1]
    assert "不等於 NT$0" in prompts[0][1]
    assert "F0 免費層" in prompts[0][1]
    assert "剩餘免費額度" in prompts[0][1]


def test_azure_revision_unknown_cost_cancel_does_not_authorize(monkeypatch) -> None:
    dialog, response, prompts = _poll_revision_plan(monkeypatch, None, answer=False)
    assert response == [False, False]
    assert dialog._revision_azure_verified is False
    assert len(prompts) == 1


def test_azure_revision_known_zero_cost_uses_zero_wording(monkeypatch) -> None:
    dialog, response, prompts = _poll_revision_plan(monkeypatch, 0)
    assert response == [True, True]
    assert "預估費用：NT$0.00" in prompts[0][1]
    assert "無法估算" not in prompts[0][1]


def test_azure_revision_known_positive_cost_still_blocked(monkeypatch) -> None:
    """A known non-zero estimate blocks without prompting."""
    dialog, response, prompts = _poll_revision_plan(monkeypatch, 12.5)

    assert response == [False, False]
    assert dialog._revision_azure_verified is False
    assert prompts == []


def test_revision_cancel_clears_stale_azure_authorization() -> None:
    """A rerun/cancel never inherits the previous run's Azure verification."""
    dialog = object.__new__(PronunciationReviewDialog)
    dialog.operation_id = 0
    dialog.cancel_event = threading.Event()
    dialog._authorization_waiters = {}
    dialog._revision_azure_verified = True
    response = [True, True]
    dialog._revision_waiter = (threading.Event(), response)
    dialog.audio_stopper = lambda: None
    dialog.status_var = SimpleNamespace(set=lambda _value: None)
    dialog.cancel()
    assert response == [False, False]
    assert dialog._revision_azure_verified is False
