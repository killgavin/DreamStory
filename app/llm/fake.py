"""Deterministic, offline fake provider for development and automated tests."""

from __future__ import annotations

from collections.abc import Callable

from app.llm.adapter import LLMError, LLMErrorCode, RemoteAuthorization
from app.models import StoryPhase, StoryRequest, StoryResult, StorySegment


class FakeLLMAdapter:
    """Return a valid original fixture without credentials or network access."""

    def __init__(self, *, response: StoryResult | None = None,
                 polish_transform: Callable[[str], str] | None = None) -> None:
        self.response = response
        self.polish_transform = polish_transform or (lambda text: text.strip())
        self.calls: list[tuple[StoryRequest, tuple[str, ...]]] = []
        self.polish_calls: list[str] = []

    def generate(self, request: StoryRequest, *, authorization: RemoteAuthorization | None = None,
                 duplicate_hints: tuple[str, ...] = ()) -> StoryResult:
        """Generate a four-phase zh-TW fixture and record only non-secret inputs."""
        self.calls.append((request, duplicate_hints))
        if self.response is not None:
            return self.response
        return StoryResult(
            title="星星和山谷的夜航",
            language="zh-TW",
            segments=(
                StorySegment(0, "小鹿和小熊在山谷邊看著星光，微風帶來淡淡花香。", StoryPhase.OPENING, 120),
                StorySegment(1, "他們沿著溪流散步，聽見水聲，也遇見提著燈籠的小狐狸。", StoryPhase.EXPLORATION, 240),
                StorySegment(2, "三位朋友坐在草地上分享點心，遠方的雲慢慢染上月色。", StoryPhase.WINDING_DOWN, 150),
                StorySegment(3, "他們道別後各自回家，記得這趟安靜而溫暖的夜間旅行。", StoryPhase.ENDING, 90),
            ),
            metadata={
                "source": "fake",
                "manual_review_required": True,
                "characters": ["小鹿", "小熊", "小狐狸"],
            },
        )

    def polish_text(self, text: str, *, authorization: RemoteAuthorization | None = None,
                    cancel_event: object | None = None) -> str:
        """Produce an injectable local derivative without changing its source."""
        if cancel_event is not None and callable(getattr(cancel_event, "is_set", None)) and cancel_event.is_set():
            raise LLMError(LLMErrorCode.CANCELLED, "operation cancelled; caller may retain the source version")
        self.polish_calls.append(text)
        result = self.polish_transform(text)
        if not isinstance(result, str) or not result.strip():
            raise LLMError(LLMErrorCode.INVALID_LLM_OUTPUT, "polish response was invalid")
        return result
