"""Pronunciation review dialog with a Tk-safe worker and explicit remote gates."""

from __future__ import annotations

import hashlib
import queue
import threading
from dataclasses import replace
from pathlib import Path
from tkinter import StringVar, Toplevel, messagebox, ttk
from tkinter.scrolledtext import ScrolledText
from typing import Any, Callable
from urllib.parse import urlsplit

from app.config.settings import LLMSettings
from app.llm.adapter import RemoteAuthorization
from app.models import (
    JobState,
    PronunciationCandidate,
    PronunciationCandidateState,
    PronunciationAnalysisChunk,
    PronunciationAnalysisResult,
    PronunciationOverride,
    PronunciationOverrideSource,
)


def play_preview_audio(path: Path, cancel_event: threading.Event) -> None:
    """Play a preview WAV in the worker thread unless cancellation was requested."""
    if cancel_event.is_set():
        return
    import winsound

    winsound.PlaySound(str(path), winsound.SND_FILENAME)


def stop_preview_audio() -> None:
    """Stop an active Windows preview without touching Tk state."""
    import winsound

    winsound.PlaySound(None, winsound.SND_PURGE)


def codepoint_to_tk_index(text: str, offset: int) -> str:
    """Translate a Python code-point offset into a Tk Text index."""
    if not 0 <= offset <= len(text):
        raise ValueError("text offset is outside the snapshot")
    before = text[:offset]
    return f"1.0+{len(before)}c"


def sentence_preview_range(text: str, start: int, end: int) -> tuple[int, int]:
    """Expand a selected pronunciation span to its containing sentence."""
    if not 0 <= start < end <= len(text):
        raise ValueError("preview span is outside the snapshot")
    separators = "。！？!?；;\n"
    left = max((index + 1 for index, char in enumerate(text[:start]) if char in separators), default=0)
    right = next((index + 1 for index in range(end, len(text)) if text[index] in separators), len(text))
    return left, right


def candidate_context(text: str, candidate: PronunciationCandidate, radius: int = 24) -> str:
    """Return a bounded context for both located and unlocated candidate hints."""
    if candidate.start is None:
        return candidate.quote
    left = max(0, candidate.start - radius)
    right = min(len(text), candidate.end + radius)
    return text[left:right]


def make_chunk_authorization(
    settings: LLMSettings,
    host: str,
    *,
    confirmed: bool,
    quota_verified: bool = True,
    estimated_cost_twd: float | None = 0,
) -> RemoteAuthorization | None:
    """Create a single-chunk authorization only from an explicit zero-cost decision."""
    if not confirmed:
        return None
    authorization = RemoteAuthorization(
        user_enabled=True,
        target_host=host,
        quota_policy_verified=quota_verified,
        estimated_cost_twd=estimated_cost_twd,
        per_story_budget_twd=0,
    )
    return authorization if authorization.permits(settings) else None


def set_confirmed_override(
    overrides: tuple[PronunciationOverride, ...],
    override: PronunciationOverride,
    *,
    replace_existing: bool = False,
) -> tuple[PronunciationOverride, ...]:
    """Return a conflict-checked local override set without writing a manifest."""
    retained: list[PronunciationOverride] = []
    for existing in overrides:
        if (existing.start, existing.end) == (override.start, override.end):
            if existing == override:
                return overrides
            if not replace_existing:
                raise ValueError("a different pronunciation is already set at this position")
            continue
        if existing.start < override.end and override.start < existing.end:
            raise ValueError("pronunciation override overlaps another confirmed position")
        retained.append(existing)
    retained.append(override)
    return tuple(sorted(retained, key=lambda item: (item.start, item.end)))


def remove_confirmed_override(
    overrides: tuple[PronunciationOverride, ...], start: int, end: int
) -> tuple[PronunciationOverride, ...]:
    """Return a local override set with one exact position removed."""
    retained = tuple(item for item in overrides if (item.start, item.end) != (start, end))
    if len(retained) == len(overrides):
        raise ValueError("no confirmed override exists at this position")
    return retained


def override_signature(overrides: tuple[PronunciationOverride, ...]) -> tuple[tuple[object, ...], ...]:
    """Return the confirmed settings used to detect local revision edits."""
    return tuple(
        (item.start, item.end, item.matched_text, item.reading_bopomofo, item.source_text_sha256)
        for item in sorted(overrides, key=lambda item: (item.start, item.end))
        if item.active
    )


class PronunciationReviewDialog:
    """Review a frozen pronunciation snapshot without touching Tk from workers."""

    def __init__(
        self,
        parent: Any,
        runner: Any,
        job_id: str,
        *,
        revision_mode: bool = False,
        azure_prepare: Callable[[], bool] | None = None,
        azure_key_provider: Callable[[], str | None] | None = None,
        azure_finish: Callable[[], None] | None = None,
        gemini_prepare: Callable[..., bool] | None = None,
        gemini_key_provider: Callable[[], str | None] | None = None,
        gemini_finish: Callable[[], None] | None = None,
        on_complete: Callable[[], None] | None = None,
        audio_player: Callable[[Path, threading.Event], None] | None = None,
        audio_stopper: Callable[[], None] | None = None,
    ) -> None:
        """Create a modal review window bound to one immutable runner snapshot."""
        self.runner = runner
        self.job_id = job_id
        self.revision_mode = revision_mode
        self.azure_prepare = azure_prepare or (lambda: False)
        self.azure_key_provider = azure_key_provider
        self.azure_finish = azure_finish or (lambda: None)
        self._azure_active = False
        self.gemini_prepare = gemini_prepare or (lambda *a, **k: False)
        self.gemini_key_provider = gemini_key_provider
        self.gemini_finish = gemini_finish or (lambda: None)
        self._gemini_active = False
        self.on_complete = on_complete or (lambda: None)
        self.audio_player = audio_player or play_preview_audio
        self.audio_stopper = audio_stopper or stop_preview_audio
        self.events: queue.Queue[tuple[str, object]] = queue.Queue()
        self.cancel_event = threading.Event()
        self.worker: threading.Thread | None = None
        self.operation_id = 0
        self.preview_path: Path | None = None
        self._authorization_waiters: dict[str, tuple[threading.Event, list[RemoteAuthorization | None]]] = {}
        self.text, self.source_hash = runner.get_pronunciation_snapshot(job_id)
        if hashlib.sha256(self.text.encode("utf-8")).hexdigest() != self.source_hash:
            raise ValueError("pronunciation snapshot hash is invalid")
        self.manifest = runner.jobs.load(job_id)
        self.candidates = tuple(self.manifest.pronunciation_candidates)
        self.overrides = tuple(item for item in self.manifest.pronunciation_overrides if item.active)
        self.base_overrides = self.overrides
        self._revision_waiter: tuple[threading.Event, list[bool]] | None = None
        self.window = Toplevel(parent)
        self.window.title("發音校正" if revision_mode else "多音字檢查")
        self.window.geometry("900x680")
        self.window.transient(parent)
        self.window.grab_set()
        self.status_var = StringVar(value="候選僅供人工判斷，分析不保證找全，也不代表音檔已確認錯音。")
        self.reading_var = StringVar()
        self._build()
        self._render_candidates()
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self.window.after(50, self._poll)

    def _build(self) -> None:
        """Build candidate, source-text, edit, preview, and revision controls."""
        body = ttk.Frame(self.window, padding=10)
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=1)
        body.columnconfigure(1, weight=2)
        body.rowconfigure(1, weight=1)
        ttk.Label(body, text="候選與已確認讀音設定").grid(row=0, column=0, sticky="w")
        self.candidate_tree = ttk.Treeview(body, columns=("range", "target", "reading", "state"), show="headings", height=12)
        for key, label, width in (("range", "位置", 100), ("target", "字詞", 100), ("reading", "建議注音", 110), ("state", "狀態", 90)):
            self.candidate_tree.heading(key, text=label)
            self.candidate_tree.column(key, width=width, anchor="w")
        self.candidate_tree.grid(row=1, column=0, sticky="nsew", padx=(0, 10))
        self.candidate_tree.bind("<<TreeviewSelect>>", self._candidate_selected)
        self.story_text = ScrolledText(body, wrap="word", height=20)
        self.story_text.grid(row=1, column=1, sticky="nsew")
        self.story_text.insert("1.0", self.text)
        self.story_text.bind("<Key>", lambda _event: "break")
        self.story_text.bind("<<Paste>>", lambda _event: "break")
        self.story_text.bind("<<Cut>>", lambda _event: "break")
        controls = ttk.Frame(body)
        controls.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(10, 0))
        ttk.Label(controls, text="注音（單一中文字詞位置）").grid(row=0, column=0, sticky="w")
        ttk.Entry(controls, textvariable=self.reading_var, width=24).grid(row=0, column=1, sticky="w", padx=6)
        ttk.Button(controls, text="採用／儲存選定位置", command=self.save_selected).grid(row=0, column=2, padx=4)
        ttk.Button(controls, text="移除選定位置覆寫", command=self.remove_selected).grid(row=0, column=3, padx=4)
        ttk.Button(controls, text="忽略選定建議", command=self.ignore_selected).grid(row=0, column=4, padx=4)
        ttk.Button(controls, text="AI 檢查多音字", command=self.start_analysis).grid(row=1, column=0, pady=6, sticky="w")
        ttk.Button(controls, text="試聽選定位置", command=self.start_preview).grid(row=1, column=1, pady=6, sticky="w")
        ttk.Button(controls, text="停止試聽／取消", command=self.cancel).grid(row=1, column=2, pady=6, sticky="w")
        if self.revision_mode:
            ttk.Button(controls, text="預覽並建立修正版", command=self.start_revision).grid(row=1, column=3, pady=6, sticky="w")
        ttk.Label(body, textvariable=self.status_var, wraplength=850).grid(row=3, column=0, columnspan=2, sticky="w")

    def _render_candidates(self) -> None:
        """Render suggestions and their non-effective review states."""
        self.candidate_tree.delete(*self.candidate_tree.get_children())
        self.story_text.tag_remove("candidate", "1.0", "end")
        for index, candidate in enumerate(self.candidates):
            where = f"{candidate.start}:{candidate.end}" if candidate.start is not None else "需人工定位"
            state_label = "已忽略" if candidate.state.value == "ignored" else (
                "已採用" if candidate.state.value == "adopted" else "待確認"
            )
            self.candidate_tree.insert(
                "", "end", iid=f"candidate-{index}",
                values=(where, candidate.quote, candidate.reading_bopomofo, state_label),
            )
            if (
                candidate.start is not None
                and candidate.source_text_sha256 == self.source_hash
                and self.text[candidate.start:candidate.end] == candidate.target_character
            ):
                self.story_text.tag_add(
                    "candidate",
                    codepoint_to_tk_index(self.text, candidate.start),
                    codepoint_to_tk_index(self.text, candidate.end),
                )
        self.story_text.tag_configure("candidate", background="#fff2c6")
        for override in self.overrides:
            self.candidate_tree.insert(
                "", "end", iid=f"override-{override.start}-{override.end}",
                values=(f"{override.start}:{override.end}", override.matched_text, override.reading_bopomofo, "已確認"),
            )

    def _selected_candidate(self) -> PronunciationCandidate | None:
        """Return the candidate represented by the current tree selection."""
        selection = self.candidate_tree.selection()
        if not selection or selection[0].startswith("override-"):
            return None
        return self.candidates[int(selection[0].split("-")[-1])]

    def _selected_override(self) -> PronunciationOverride | None:
        """Return a confirmed override row, if selected."""
        selection = self.candidate_tree.selection()
        if not selection or not selection[0].startswith("override-"):
            return None
        _, start, end = selection[0].split("-")
        return next((item for item in self.overrides if item.start == int(start) and item.end == int(end)), None)

    def _candidate_selected(self, _event: Any = None) -> None:
        """Show candidate context and mark its verified source location."""
        override = self._selected_override()
        if override is not None:
            self.reading_var.set(override.reading_bopomofo)
            self.status_var.set(f"已確認覆寫：{override.matched_text}（{override.start}:{override.end}）")
            self._highlight(override.start, override.end)
            return
        candidate = self._selected_candidate()
        if candidate is None:
            return
        if candidate.state.value == "ignored":
            self.status_var.set("此建議已忽略；如要使用，請先執行新的分析。")
            return
        self.reading_var.set(candidate.reading_bopomofo)
        self.status_var.set(f"上下文：{candidate_context(self.text, candidate)}　理由：{candidate.reason}")
        if candidate.start is not None:
            self._highlight(candidate.start, candidate.end)

    def _highlight(self, start: int, end: int) -> None:
        """Highlight a code-point range after translating it to a Tk index."""
        self.story_text.configure(state="normal")
        self.story_text.tag_remove("target", "1.0", "end")
        first = codepoint_to_tk_index(self.text, start)
        last = codepoint_to_tk_index(self.text, end)
        self.story_text.tag_add("target", first, last)
        self.story_text.tag_configure("target", background="#ffe28a")
        self.story_text.see(first)

    def _active_range(self) -> tuple[int, int, str] | None:
        """Resolve a candidate or manual text selection against the frozen text."""
        override = self._selected_override()
        if override is not None:
            return override.start, override.end, override.matched_text
        candidate = self._selected_candidate()
        if candidate is not None and candidate.start is not None:
            return candidate.start, candidate.end, candidate.target_character
        try:
            first = self.story_text.index("sel.first")
            last = self.story_text.index("sel.last")
        except Exception:
            return None
        # Tk index conversion via the selected prefix preserves code-point positions.
        start = len(self.story_text.get("1.0", first))
        end = len(self.story_text.get("1.0", last))
        selected = self.text[start:end]
        return (start, end, selected) if selected else None

    def save_selected(self) -> None:
        """Save one confirmed override after showing its exact location and reading."""
        current = self._active_range()
        if current is None:
            self.status_var.set("請選一筆可定位候選，或在故事文字選取單一中文字詞位置。")
            return
        candidate = self._selected_candidate()
        if candidate is not None and candidate.state.value == "ignored":
            self.status_var.set("此建議已忽略，不能採用。")
            return
        start, end, matched = current
        if not 0 <= start < end <= len(self.text) or self.text[start:end] != matched:
            self.status_var.set("所選位置與原文快照不符，請重新選取。")
            return
        self._highlight(start, end)
        override = PronunciationOverride(
            start=start,
            end=end,
            matched_text=matched,
            reading_bopomofo=self.reading_var.get().strip(),
            source_text_sha256=self.source_hash,
            source=PronunciationOverrideSource.ADOPTED_CANDIDATE
            if self._selected_candidate() is not None and self._selected_candidate().start is not None
            else PronunciationOverrideSource.MANUAL,
        )
        context_start, context_end = sentence_preview_range(self.text, start, end)
        if not messagebox.askyesno(
            "確認發音設定",
            f"請確認單一位置與讀音：\n位置：{start}:{end}\n目標：{matched}\n注音：{override.reading_bopomofo}\n"
            f"上下文：\n{self.text[context_start:context_end]}\n\n只會套用到此位置，故事正文不會修改。要保存嗎？",
            parent=self.window,
        ):
            return
        replace_existing = any(item.start == start and item.end == end for item in self.overrides)
        if replace_existing and not messagebox.askyesno("取代注音", "此位置已有確認設定。要取代嗎？", parent=self.window):
            return
        try:
            if self.revision_mode:
                self.overrides = set_confirmed_override(
                    self.overrides, override, replace_existing=replace_existing
                )
            else:
                manifest = self.runner.save_pronunciation_override(
                    self.job_id, override, replace_existing=replace_existing
                )
                self.manifest = manifest
                self.overrides = tuple(item for item in manifest.pronunciation_overrides if item.active)
            self._render_candidates()
            if candidate is not None and candidate.start is not None:
                self._persist_candidate_state(candidate, PronunciationCandidateState.ADOPTED)
            action = "已加入修正版草稿" if self.revision_mode else "已保存"
            self.status_var.set(f"{action}「{matched}」的注音 {override.reading_bopomofo}；故事正文未變更。")
        except (ValueError, OSError) as exc:
            self.status_var.set(f"無法保存此位置（{type(exc).__name__}）；請重新確認位置與注音。")

    def remove_selected(self) -> None:
        """Remove only the override at the selected exact code-point range."""
        current = self._active_range()
        if current is None:
            self.status_var.set("請先選取有覆寫的位置。")
            return
        start, end, _matched = current
        try:
            if self.revision_mode:
                self.overrides = remove_confirmed_override(self.overrides, start, end)
            else:
                manifest = self.runner.remove_pronunciation_override(self.job_id, start, end)
                self.manifest = manifest
                self.overrides = tuple(item for item in manifest.pronunciation_overrides if item.active)
            self._render_candidates()
            message = "修正版將在該位置恢復 Provider 預設發音。" if self.revision_mode else (
                "已移除該位置覆寫，後續合成會使用 Provider 預設發音。"
            )
            self.status_var.set(message)
        except (ValueError, OSError) as exc:
            self.status_var.set(f"無法移除覆寫（{type(exc).__name__}）。")

    def ignore_selected(self) -> None:
        """Persist a per-candidate ignore decision without touching confirmed overrides."""
        candidate = self._selected_candidate()
        if candidate is None:
            self.status_var.set("請先選取要忽略的候選建議。")
            return
        try:
            self._persist_candidate_state(candidate, PronunciationCandidateState.IGNORED)
            self._render_candidates()
            self.status_var.set("已忽略選定建議；它不會影響試聽或正式合成。")
        except (ValueError, OSError):
            self.status_var.set("無法保存忽略狀態；來源版本可能已變更。")

    def _persist_candidate_state(
        self, candidate: PronunciationCandidate, state: PronunciationCandidateState
    ) -> None:
        """Persist an adopted or ignored candidate independently of overrides."""
        from dataclasses import replace

        updated = replace(candidate, state=state)
        self.candidates = tuple(updated if item is candidate else item for item in self.candidates)
        partial = any(record.state.value in {"failed", "cancelled"} for record in self.manifest.pronunciation_chunks)
        result = PronunciationAnalysisResult(
            source_text_sha256=self.source_hash,
            candidates=self.candidates,
            chunks=self.manifest.pronunciation_chunks,
            partial=partial,
        )
        if self.revision_mode:
            self.manifest = replace(
                self.manifest,
                pronunciation_candidates=self.candidates,
                pronunciation_chunks=result.chunks,
            )
        else:
            self.manifest = self.runner.jobs.save_pronunciation_analysis(self.job_id, result)
        self._render_candidates()

    def _new_worker(self, name: str, action: Callable[[threading.Event], object]) -> None:
        """Run a blocking runner operation and report completion through a queue."""
        if self.worker is not None and self.worker.is_alive():
            return
        self.operation_id += 1
        operation = self.operation_id
        self.cancel_event = threading.Event()
        def work() -> None:
            """Run the blocking action and marshal either result or failure."""
            try:
                self.events.put((name, (operation, action(self.cancel_event))))
            except Exception as exc:
                self.events.put(
                    ("error", (operation, self.runner._error_code(exc), self.runner._error_detail(exc)))
                )
            finally:
                if self._azure_active:
                    self.azure_finish()
                    self._azure_active = False
                if getattr(self, "_gemini_active", False):
                    self.gemini_finish()
                    self._gemini_active = False
        self.worker = threading.Thread(target=work, name=f"pronunciation-{name}", daemon=True)
        self.worker.start()
        self.status_var.set("工作執行中；可取消，不會阻塞介面。")

    def _authorization(
        self, chunk: PronunciationAnalysisChunk, index: int, total: int
    ) -> RemoteAuthorization | None:
        """Wait for UI-thread authorization scoped to exactly one analysis chunk."""
        host = urlsplit(self.runner.settings.llm.base_url).hostname or "未知主機"
        request_id = f"{self.operation_id}:{index}"
        ready = threading.Event()
        answer: list[RemoteAuthorization | None] = [None]
        self._authorization_waiters[request_id] = (ready, answer)
        self.events.put(("authorize", (request_id, chunk, index, total, host)))
        ready.wait()
        return answer[0]

    def start_analysis(self) -> None:
        """Start chunked analysis only after per-chunk UI authorization."""
        if not self.text.strip():
            self.status_var.set("故事文字是空白；沒有送出分析請求。")
            return
        self.cancel_event.clear()
        snapshot_hash = self.source_hash
        self._new_worker("analysis", lambda cancel: self.runner.analyze_pronunciation(
            self.job_id,
            authorization_callback=self._authorization,
            cancel_event=cancel,
            persist=not self.revision_mode,
        ))
        self._analysis_hash = snapshot_hash

    def start_preview(self) -> None:
        """Generate and play one sentence preview without touching final audio."""
        if self.worker is not None and self.worker.is_alive():
            self.status_var.set("請先等待或取消目前工作，再開始試聽。")
            return
        current = self._active_range()
        if current is None:
            self.status_var.set("請先選取一個可試聽的位置。")
            return
        start, end, _matched = current
        start, end = sentence_preview_range(self.text, start, end)
        provider = self.manifest.tts_provider or self.runner.settings.tts.provider
        cost_verified = False
        gemini_verified = False
        if provider == "gemini":
            if any(item.active and item.start < end and start < item.end for item in self.overrides):
                self.status_var.set(
                    "Gemini 不支援發音校正（pronunciation overrides），已停止且未送出請求；"
                    "請改用 Azure，或停用發音校正後再試。"
                )
                return
            actual_voice, fallback_from = self.runner.resolve_gemini_voice(
                self.manifest.request.voice_id,
                recorded_provider=self.manifest.tts_provider,
            )
            if not getattr(self, "gemini_prepare", lambda *a, **k: False)(
                1, voice_id=actual_voice, fallback_from=fallback_from
            ):
                return
            self._gemini_active = True
            gemini_verified = True
        elif provider == "azure":
            if not messagebox.askyesno("Azure Speech 試聽費用確認", "本次試聽須確認 credentials 可用且新增費用為 NT$0；未知或超出額度請選否。確認後才會呼叫 Azure。", parent=self.window, default="no"):
                self.status_var.set("已取消 Azure 試聽；沒有送出請求。")
                return
            if not self.azure_prepare():
                return
            self._azure_active = True
            cost_verified = True
        def preview(cancel: threading.Event) -> Path:
            """Synthesize and play the selected sentence in the worker thread."""
            path = self.runner.preview_pronunciation(
                self.job_id, start, end,
                azure_key_provider=self.azure_key_provider,
                azure_cost_verified=cost_verified,
                gemini_key_provider=getattr(self, "gemini_key_provider", None),
                gemini_cost_verified=gemini_verified,
                cancel_event=cancel,
            )
            try:
                self.audio_player(path, cancel)
            finally:
                self.runner.cleanup_pronunciation_preview(self.job_id, path)
            return path
        self._new_worker("preview", preview)

    def start_revision(self) -> None:
        """Preview the segment plan and require approval before creating a child."""
        if self.worker is not None and self.worker.is_alive():
            self.status_var.set("請先等待目前操作完成。")
            return
        if self.manifest.state is not JobState.COMPLETED:
            self.status_var.set("只有已完成的工作可以建立發音修正版。")
            return
        if override_signature(self.overrides) == override_signature(self.base_overrides):
            self.status_var.set("尚未修改此修正版的發音設定。")
            return
        _provider = getattr(self.manifest, "tts_provider", None) or getattr(
            getattr(getattr(self.runner, "settings", None), "tts", None), "provider", None
        )
        if _provider == "gemini":
            self.status_var.set(
                "Gemini 不支援發音校正（pronunciation overrides），未建立修正版；"
                "請改用 Azure，或停用發音校正後再試。"
            )
            return
        overrides = self.overrides
        self._revision_azure_verified = False
        def plan_and_run(cancel: threading.Event) -> object:
            """Wait for the UI decision before starting a revision child job."""
            plan = self.runner.plan_pronunciation_revision(self.job_id, overrides)
            decision = threading.Event()
            response: list[bool] = [False, False]
            self._revision_waiter = decision, response
            self.events.put(("plan", (self.operation_id, plan)))
            decision.wait()
            if not response[0] or cancel.is_set():
                return "已取消修正版。"
            return self.runner.create_pronunciation_revision(
                self.job_id, overrides, plan,
                confirm_full_regeneration=plan.requires_full_regeneration,
                azure_cost_verified=response[1],
                azure_key_provider=self.azure_key_provider,
                cancel_event=cancel,
            )
        self._new_worker("revision", plan_and_run)

    def cancel(self) -> None:
        """Invalidate the active result and request a safe cancellation boundary."""
        self.operation_id += 1
        self.cancel_event.set()
        for ready, _answer in self._authorization_waiters.values():
            ready.set()
        revision_waiter = getattr(self, "_revision_waiter", None)
        if revision_waiter is not None:
            decision, response = revision_waiter
            response[0] = False
            if len(response) > 1:
                response[1] = False
            self._revision_azure_verified = False
            decision.set()
            self._revision_waiter = None
        try:
            self.audio_stopper()
        except (ImportError, RuntimeError):
            pass
        self.status_var.set("已要求取消；不會授權後續分析區塊。")

    def _poll(self) -> None:
        """Apply worker events, dialogs, and Tk changes on the UI thread only."""
        try:
            while True:
                kind, payload = self.events.get_nowait()
                if kind == "authorize":
                    request_id, chunk, index, total, host = payload
                    request_operation = int(request_id.split(":", 1)[0])
                    waiter = self._authorization_waiters.pop(request_id, None)
                    if request_operation != self.operation_id or waiter is None:
                        if waiter is not None:
                            waiter[0].set()
                        continue
                    allowed = messagebox.askyesno(
                        "LLM 分析區塊授權",
                        f"用途：檢查多音字並提出注音候選\n目標主機：{host}\n區塊：{index}/{total}\n\n本次請求新增費用必須可核實為 NT$0。拒絕或取消不會送出後續區塊。\n\n區塊字數：{len(chunk.text)}",
                        parent=self.window,
                        default="no",
                    )
                    ready, answer = waiter
                    if allowed:
                        answer[0] = make_chunk_authorization(
                            self.runner.settings.llm, host, confirmed=True, quota_verified=True,
                            estimated_cost_twd=0,
                        )
                    ready.set()
                elif kind == "plan":
                    operation, plan = payload
                    if operation != self.operation_id:
                        continue
                    auth_ok = True
                    if plan.estimated_azure_calls:
                        # estimated_cost_ntd=None means unknown, never NT$0:
                        # the user must explicitly confirm F0 free-tier
                        # headroom below.  Only a known non-zero estimate
                        # blocks outright.
                        if plan.estimated_cost_ntd not in (None, 0):
                            self.status_var.set("修正版預估費用不是 NT$0；已停止，沒有建立 child 工作或呼叫 Azure。")
                            auth_ok = False
                        else:
                            if plan.estimated_cost_ntd is None:
                                cost_text = "無法估算（未知，不等於 NT$0）"
                                lead = (
                                    "費用無法估算。請確認目前使用 Azure F0 免費層"
                                    "且仍有剩餘免費額度；無法確認請選否，"
                                    "不會送出 Azure 請求。\n"
                                )
                            else:
                                cost_text = f"NT${plan.estimated_cost_ntd:.2f}"
                                lead = "開始前請確認 Azure credentials 可用，且新增費用為 NT$0；超出額度請選否。\n"
                            auth_ok = messagebox.askyesno(
                                "Azure 修正版費用確認",
                                lead +
                                f"需合成片段：{plan.regenerate_segment_indices}\nAzure 呼叫數：{plan.estimated_azure_calls}\n"
                                f"預估費用：{cost_text}\n"
                                f"全篇重合成：{'是' if plan.requires_full_regeneration else '否'}\n\n繼續嗎？",
                                parent=self.window,
                                default="no",
                            )
                            if auth_ok:
                                auth_ok = bool(self.azure_prepare())
                                self._azure_active = auth_ok
                    else:
                        auth_ok = messagebox.askyesno(
                            "確認建立修正版",
                            f"重用片段：{plan.reused_segment_indices}\n重合成片段：{plan.regenerate_segment_indices}\n建立獨立 child 工作並保留原音檔？",
                            parent=self.window,
                        )
                    verified = auth_ok and bool(plan.estimated_azure_calls)
                    self._revision_azure_verified = verified
                    revision_waiter = getattr(self, "_revision_waiter", None)
                    if revision_waiter is None:
                        self._revision_azure_verified = False
                        continue
                    event, response = revision_waiter
                    response[0] = auth_ok
                    if len(response) > 1:
                        response[1] = verified
                    event.set()
                    self._revision_waiter = None
                    self.status_var.set("修正版預檢完成；正在依確認的片段計畫執行。" if auth_ok else "已取消修正版，沒有建立 child 工作。")
                elif kind in {"analysis", "preview", "revision"}:
                    operation, result = payload
                    if operation != self.operation_id:
                        continue
                    if kind == "analysis":
                        current, digest = self.runner.get_pronunciation_snapshot(self.job_id)
                        if digest != self.source_hash or current != self.text:
                            self.status_var.set("來源文字已變更；已丟棄過期分析結果。")
                            continue
                        if self.revision_mode:
                            self.candidates = tuple(result.candidates)
                            self.manifest = replace(
                                self.manifest,
                                pronunciation_candidates=self.candidates,
                                pronunciation_chunks=result.chunks,
                            )
                        else:
                            self.manifest = self.runner.jobs.load(self.job_id)
                            self.candidates = tuple(self.manifest.pronunciation_candidates)
                        self._render_candidates()
                        self.status_var.set("分析完成；候選僅供人工判斷。" + ("部分區塊未完成。" if result.partial else ""))
                    elif kind == "revision" and hasattr(result, "job_id"):
                        self.status_var.set(f"已建立修正版工作 {result.job_id}；原完成音檔保留。")
                        self.on_complete()
                    else:
                        self.status_var.set("試聽已完成。")
                elif kind == "error":
                    operation, code, detail = payload
                    if operation == self.operation_id:
                        message = f"操作失敗（{code}）；錯誤細節已過濾敏感資訊。"
                        if detail:
                            message = f"{message}\n詳細：{detail}"
                        self.status_var.set(message)
                        messagebox.showerror("發音工作失敗", message, parent=self.window)
        except queue.Empty:
            pass
        if self.window.winfo_exists():
            self.window.after(50, self._poll)

    def close(self) -> None:
        """Cancel active work before destroying the review window."""
        if self.worker is not None and self.worker.is_alive():
            self.cancel()
            self.status_var.set("取消要求已送出；工作完成後再關閉視窗。")
            return
        self.window.destroy()
