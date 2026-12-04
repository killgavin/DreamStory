"""Deterministic, offline fake provider for development and automated tests."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping

from app.llm.adapter import LLMError, LLMErrorCode, RemoteAuthorization
from app.models import NarrativeStyle, ResearchSource, StoryKind, StoryPhase, StoryRequest, StoryResult, StorySegment


class FakeLLMAdapter:
    """Return a valid original fixture without credentials or network access."""

    def __init__(self, *, response: StoryResult | None = None,
                 polish_transform: Callable[[str], str] | None = None,
                 research_response: Mapping[str, object] | str | None = None,
                 review_response: Mapping[str, object] | str | None = None) -> None:
        self.response = response
        self.polish_transform = polish_transform or (lambda text: text.strip())
        self.research_response = research_response
        self.review_response = review_response
        self.calls: list[tuple[StoryRequest, tuple[str, ...]]] = []
        self.polish_calls: list[str] = []
        self.research_calls: list[str] = []
        self.review_calls: list[str] = []

    def generate(self, request: StoryRequest, *, authorization: RemoteAuthorization | None = None,
                 duplicate_hints: tuple[str, ...] = ()) -> StoryResult:
        """Generate a four-phase zh-TW fixture and record only non-secret inputs."""
        self.calls.append((request, duplicate_hints))
        if self.response is not None:
            return self.response
        if request.story_kind is StoryKind.IDIOM:
            return self._idiom_fixture(request)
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

    @staticmethod
    def _idiom_fixture(request: StoryRequest) -> StoryResult:
        """Return a source-faithful idiom fixture shaped for the selected style."""
        research = request.research
        people = list(research.people) if research is not None and research.people else ["農夫"]
        event = research.core_event if research is not None else "農夫在田裡工作"
        moral = research.moral if research is not None else "做事要腳踏實地"
        return StoryResult(
            title=f"{request.topic}的故事",
            language="zh-TW",
            segments=tuple(
                StorySegment(
                    index,
                    text,
                    phase=tuple(StoryPhase)[index]
                    if request.effective_narrative_style is NarrativeStyle.BEDTIME
                    else None,
                )
                for index, text in enumerate(
                    (
                        f"很久以前，{people[0]}在田裡工作，這天發生了意料之外的事。",
                        f"{event}。{people[0]}心裡想，也許以後都可以這樣輕鬆過日子。",
                        f"日子一天天過去，事情並沒有照著{people[0]}的期待發展。",
                        f"後來大家用「{request.topic}」提醒彼此：{moral}。",
                    )
                )
            ),
            metadata={
                "source": "fake-idiom",
                "manual_review_required": True,
                "characters": people,
            },
        )

    def research(
        self,
        idiom: str,
        sources: tuple[ResearchSource, ...],
        *,
        authorization: object | None = None,
    ) -> Mapping[str, object]:
        """Return an injectable research payload for offline idiom tests."""
        self.research_calls.append(idiom)
        if self.research_response is not None:
            return self.research_response
        return {
            "idiom": idiom,
            "meaning": "依原典引申的成語解釋",
            "source_title": sources[0].title if sources else "未查證",
            "core_event": "原典記載的核心事件",
            "causality": "事件發生的原因與後果",
            "outcome": "事件最後的結果",
            "moral": "成語的核心寓意",
            "people": [],
            "immutable_facts": ["原典核心事件不可替換"],
            "uncertainties": [],
        }

    def complete_json(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        authorization: object | None = None,
        cancel_event: object | None = None,
    ) -> str:
        """Answer review prompts with a deterministic offline verdict."""
        if cancel_event is not None and callable(getattr(cancel_event, "is_set", None)) and cancel_event.is_set():
            raise LLMError(LLMErrorCode.CANCELLED, "operation cancelled; caller may retain the source version")
        if "審查" in system_prompt or "review" in system_prompt.lower():
            self.review_calls.append(user_prompt)
            payload = self.review_response or {"status": "PASS", "reasons": []}
            return json.dumps(payload, ensure_ascii=False)
        self.review_calls.append(user_prompt)
        payload = self.review_response or {"status": "NEEDS_REVISION", "reasons": ["fake provider requires an explicit review fixture"]}
        return json.dumps(payload, ensure_ascii=False)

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
