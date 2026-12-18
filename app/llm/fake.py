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
                 review_response: Mapping[str, object] | str | None = None,
                 plan_response: Mapping[str, object] | str | None = None,
                 structure_review_response: Mapping[str, object] | str | None = None,
                 prosody_response: Mapping[str, object] | str | None = None) -> None:
        self.response = response
        self.polish_transform = polish_transform or (lambda text: text.strip())
        self.research_response = research_response
        self.review_response = review_response
        self.plan_response = plan_response
        self.structure_review_response = structure_review_response
        self.prosody_response = prosody_response
        self.prosody_calls: list[str] = []
        self.calls: list[tuple[StoryRequest, tuple[str, ...]]] = []
        self.polish_calls: list[str] = []
        self.research_calls: list[str] = []
        self.review_calls: list[str] = []
        self.plan_calls: list[str] = []
        self.structure_review_calls: list[str] = []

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
                StorySegment(1, "他們沿著溪流散步，聽見水聲，也遇見提著燈籠的小狐狸。", StoryPhase.EXPLORATION, 270),
                StorySegment(2, "三位朋友坐在草地上分享點心，遠方的雲慢慢染上月色。", StoryPhase.WINDING_DOWN, 150),
                StorySegment(3, "他們道別後各自回家，記得這趟安靜而溫暖的夜間旅行。", StoryPhase.ENDING, 60),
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
        if request.effective_narrative_style is NarrativeStyle.BEDTIME:
            return StoryResult(
                title=f"{request.topic}的小故事",
                language="zh-TW",
                segments=tuple(
                    StorySegment(index, text, phase=tuple(StoryPhase)[index])
                    for index, text in enumerate((
                        "今晚月光落在窗台上，小安抱著枕頭聽風聲。",
                        "小安遇到一件小事，心裡閃過想偷懶的念頭，又慢慢把事情做好。",
                        f"事情做好了，小安想起媽媽說過，這就叫「{request.topic}」。",
                        "房間安靜下來，窗台上的月光慢慢移動。晚安。",
                    ))
                ),
                metadata={"source": "fake-idiom-bedtime", "manual_review_required": True, "characters": ["小安"]},
            )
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
        """Answer planning/review prompts with deterministic offline fixtures."""
        if cancel_event is not None and callable(getattr(cancel_event, "is_set", None)) and cancel_event.is_set():
            raise LLMError(LLMErrorCode.CANCELLED, "operation cancelled; caller may retain the source version")
        if "朗讀導演" in system_prompt:
            self.prosody_calls.append(user_prompt)
            if self.prosody_response is not None:
                payload = self.prosody_response
                return payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
            # Sparse deterministic fixture: annotate the first sentence of
            # each segment slower/reassuring so offline flows exercise spans.
            import re as _re
            ids = _re.findall(r'"unit_id": "(s\d+-0)"', user_prompt)
            return json.dumps({"schema_version": 1, "annotations": [
                {"unit_id": unit_id, "intent": "reassuring", "pace": "slower",
                 "pause_after": "brief"} for unit_id in ids
            ]}, ensure_ascii=False)
        if "故事規劃助手" in system_prompt:
            self.plan_calls.append(user_prompt)
            if self.plan_response is not None:
                payload = self.plan_response
                return payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
            return json.dumps(self._plan_fixture(user_prompt), ensure_ascii=False)
        if "架構審查員" in system_prompt:
            self.structure_review_calls.append(user_prompt)
            payload = self.structure_review_response or {"status": "PASS", "reasons": []}
            return payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
        if "審查" in system_prompt or "review" in system_prompt.lower():
            self.review_calls.append(user_prompt)
            payload = self.review_response or {"status": "PASS", "reasons": []}
            return json.dumps(payload, ensure_ascii=False)
        self.review_calls.append(user_prompt)
        payload = self.review_response or {"status": "NEEDS_REVISION", "reasons": ["fake provider requires an explicit review fixture"]}
        return json.dumps(payload, ensure_ascii=False)

    @staticmethod
    def _plan_fixture(user_prompt: str) -> dict[str, object]:
        """Return a mode-shaped valid plan so offline flows need no network."""
        idiom = "idiom-" in user_prompt
        bedtime = "idiom-bedtime" in user_prompt or "original-bedtime" in user_prompt
        plan: dict[str, object] = {
            "topic_type": "idiom_metaphor" if idiom else "imagery",
            "interpretation": "依主題核心創作一則完整故事。",
            "must_preserve": ["主題核心"],
            "must_not_do": ["不加入驚嚇或暴力細節"],
            "bedtime_adaptation": "",
            "bedtime_template": None,
            "small_problem": "",
            "peak_position": None,
            "resolution_position": None,
            "refrain": "",
            "landing_image": "",
            "sensory_dimming": "",
            "bridge_note": "",
            "modern_usage_example": "",
            "music": {
                "mood": "calm",
                "texture": "forest_breeze",
                "tempo_bpm": 38,
                "brightness": 0.45,
                "melody_density": 0.35,
                "phase_intensity": [0.5, 0.7, 0.4, 0.2],
            },
        }
        if bedtime:
            plan.update(
                bedtime_adaptation="把主題縮小成睡前小問題，能量逐步往下走。",
                bedtime_template="small_problem",
                small_problem="主角遇到一個小小的困難，需要平和地解決。",
                peak_position=0.6,
                resolution_position=0.7,
                refrain="晚安，慢慢來。",
                landing_image="月光安靜地落在窗台上。",
                sensory_dimming="燈光變柔、聲音變小、腳步變慢。",
            )
        if idiom and not bedtime:
            plan.update(
                bridge_note="先講典故核心，再自然走到成語寓意。",
                modern_usage_example="在學校做勞作時，提醒自己恰如其分就好。",
            )
        return plan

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
