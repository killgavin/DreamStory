"""Ground idiom research before a story is written, without trusting the model.

Core logic: sources are retrieved out-of-band by a ``ResearchSourceProvider``
and are the *only* accepted evidence.  The model analyses the idiom and the
verification status is derived deterministically from the retrieved sources
plus the model's own uncertainty/fact lists, never from a URL the model wrote.

Key risk: a model can invent a citation and then "verify" itself.  The payload's
``sources`` field is therefore ignored entirely, and VERIFIED is unreachable
when the source provider returned nothing.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Protocol

from app.models import IdiomResearch, ResearchSource, ResearchVerificationStatus
from app.story.prompts import load_prompt


PROMPT_VERSION = "v1"

_REQUIRED_TEXT_FIELDS = (
    "idiom",
    "meaning",
    "source_title",
    "core_event",
    "causality",
    "outcome",
    "moral",
)
_OPTIONAL_LIST_FIELDS = ("people", "immutable_facts", "uncertainties")
# ``sources`` is accepted but ignored; verification_status is NOT accepted so a
# model cannot declare its own status.
_ALLOWED_FIELDS = frozenset((*_REQUIRED_TEXT_FIELDS, *_OPTIONAL_LIST_FIELDS, "sources"))

_OFFLINE_PLACEHOLDER = "未查證"
_OFFLINE_UNCERTAINTY = "未設定查證模型；僅保留使用者提供來源"
_RESEARCH_PROMPT_FILE = "idiom_research_v1.txt"


class IdiomResearchError(ValueError):
    """Raised for every idiom-research failure; ``code`` is safe for the UI."""

    code = "IDIOM_RESEARCH_FAILED"

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        self.code = code or type(self).code


class ResearchSourceProvider(Protocol):
    """Retrieve real documents for an idiom; implementations must be explicit."""

    def fetch(self, idiom: str) -> tuple[ResearchSource, ...]: ...


class StoryProviderLike(Protocol):
    """Duck-typed research provider accepted by :class:`IdiomResearchService`.

    The service prefers ``research(idiom, sources, *, authorization=None)`` and
    falls back to ``complete_json(system_prompt, user_prompt, *, authorization=None)``.
    A Protocol cannot express "one of these two methods", so callers are checked
    at call time instead of by ``isinstance``.
    """

    def complete_json(
        self, system_prompt: str, user_prompt: str, *, authorization: object | None = None
    ) -> str: ...

    def research(
        self, idiom: str, sources: Sequence[ResearchSource], *, authorization: object | None = None
    ) -> Mapping[str, object]: ...


class StaticSourceProvider:
    """Offline, testable provider returning pre-baked sources.

    ``sources`` is either a mapping of idiom -> sources or one shared tuple that
    is returned for every idiom.
    """

    def __init__(
        self,
        sources: Mapping[str, tuple[ResearchSource, ...]] | tuple[ResearchSource, ...] = (),
    ) -> None:
        if isinstance(sources, Mapping):
            for idiom, items in sources.items():
                if not isinstance(idiom, str):
                    raise IdiomResearchError(
                        "IDIOM_RESEARCH_INVALID: 來源對照表的鍵必須是成語字串",
                        code="IDIOM_RESEARCH_INVALID",
                    )
            self._by_idiom = {
                _canonical_idiom(idiom): tuple(items) for idiom, items in sources.items()
            }
            self._shared: tuple[ResearchSource, ...] = ()
        else:
            self._by_idiom = {}
            self._shared = tuple(sources)
        for items in (*self._by_idiom.values(), self._shared):
            if any(not isinstance(item, ResearchSource) for item in items):
                raise IdiomResearchError(
                    "IDIOM_RESEARCH_INVALID: 來源清單只能包含 ResearchSource",
                    code="IDIOM_RESEARCH_INVALID",
                )

    def fetch(self, idiom: str) -> tuple[ResearchSource, ...]:
        return self._by_idiom.get(_canonical_idiom(idiom), self._shared)


def research_prompt(idiom: str, sources: Sequence[ResearchSource]) -> str:
    """Build the user prompt that carries the retrieved evidence verbatim."""
    requested = idiom.strip()
    if sources:
        lines = [
            f"請求查證的成語：{requested}",
            "",
            "【已取回來源】只能把下列來源當作史實依據：",
        ]
        for index, source in enumerate(sources, start=1):
            lines.append(f"{index}. 標題：{source.title}")
            lines.append(f"   位置：{source.locator}")
            if source.publisher:
                lines.append(f"   出版者：{source.publisher}")
            lines.append(f"   取得方式：{source.retrieved_via}")
        lines.extend(
            [
                "",
                "【規則】",
                "1. 只能使用上述已取回來源；不得新增、推測或虛構任何出處、網址、書名或篇名。",
                "2. 不得把對話、心理、場景等文學細節當成史實。",
                "3. 來源沒有寫到、或來源彼此矛盾的事實，必須列入 uncertainties，不得自行補成確定。",
                "4. source_title 必須採用上述來源之一的標題，不可自行改寫成不存在的文獻。",
                "5. 以繁體中文與台灣自然用語輸出，只輸出 JSON，不要 Markdown 或說明。",
                "",
                "【JSON 欄位】",
                "idiom, meaning, source_title, core_event, causality, outcome, moral 為非空字串；",
                "people, immutable_facts, uncertainties 為字串陣列（可為空陣列）。",
                "不要輸出 sources 欄位；模型自行填寫的來源一律忽略。",
            ]
        )
        return "\n".join(lines)

    return "\n".join(
        [
            f"請求查證的成語：{requested}",
            "",
            "【已取回來源】目前沒有任何已取回的外部來源。",
            "因此這個成語的所有內容都必須視為未查證：不得虛構出處、網址、書名、篇名、人物或事件。",
            "請把所有無法由可靠來源確認的事項（至少包含出處與核心事件）逐條列入 uncertainties，",
            "並在 meaning、core_event、causality、outcome、moral、source_title 中只描述可合理確定的內容；",
            "若無法確定，明確寫出「未查證」，不要編造。",
            "",
            "【規則】",
            "1. 沒有已取回來源時，不得聲稱任何內容已經查證，也不得自行補上來源。",
            "2. 不得把對話、心理、場景等文學細節當成史實。",
            "3. 以繁體中文與台灣自然用語輸出，只輸出 JSON，不要 Markdown 或說明。",
            "",
            "【JSON 欄位】",
            "idiom, meaning, source_title, core_event, causality, outcome, moral 為非空字串；",
            "people, immutable_facts, uncertainties 為字串陣列（可為空陣列）。",
            "不要輸出 sources 欄位；模型自行填寫的來源一律忽略。",
        ]
    )


def parse_idiom_research(
    payload: str | Mapping[str, object],
    *,
    idiom: str,
    sources: Sequence[ResearchSource],
) -> IdiomResearch:
    """Validate a model payload and derive the verification status.

    The ``sources`` argument must come from a ``ResearchSourceProvider``.  Any
    ``sources`` value inside the payload is ignored on purpose: a citation the
    model wrote itself is not evidence and can never upgrade the result.
    """
    requested = _requested_idiom(idiom)
    data = _coerce_payload(payload)
    _reject_unknown_fields(data)

    values: dict[str, str] = {}
    for field in _REQUIRED_TEXT_FIELDS:
        values[field] = _required_text(data, field)

    payload_idiom = _normalized(values["idiom"])
    if _normalized(requested) not in payload_idiom:
        raise IdiomResearchError(
            "IDIOM_RESEARCH_MISMATCH: 模型回傳的成語與請求的成語不一致",
            code="IDIOM_RESEARCH_MISMATCH",
        )

    people = _optional_text_list(data, "people")
    immutable_facts = _optional_text_list(data, "immutable_facts")
    uncertainties = _optional_text_list(data, "uncertainties")

    retrieved = tuple(sources)
    if any(not isinstance(source, ResearchSource) for source in retrieved):
        raise _invalid("來源必須是 ResearchSource")

    status = decide_verification_status(
        sources=retrieved,
        claimed_source_title=values["source_title"],
        uncertainties=uncertainties,
        people=people,
        immutable_facts=immutable_facts,
    )
    try:
        return IdiomResearch(
            idiom=requested,
            meaning=values["meaning"],
            source_title=values["source_title"],
            core_event=values["core_event"],
            causality=values["causality"],
            outcome=values["outcome"],
            moral=values["moral"],
            sources=retrieved,
            people=people,
            immutable_facts=immutable_facts,
            uncertainties=uncertainties,
            verification_status=status,
            research_prompt_version=PROMPT_VERSION,
        )
    except ValueError as exc:  # models.ContractError is a ValueError
        raise _invalid("查證結果不符合資料模型限制") from exc


def decide_verification_status(
    *,
    sources: Sequence[ResearchSource],
    claimed_source_title: str,
    uncertainties: Sequence[str],
    people: Sequence[str],
    immutable_facts: Sequence[str],
) -> ResearchVerificationStatus:
    """Deterministically grade the result; the model never chooses the status.

    VERIFIED needs a retrieved source, a title/locator match, no recorded
    uncertainty, at least one immutable fact, and no people conflict.  People
    can only be compared with the model's own list (no second roster is
    fetched), which the specification explicitly trusts; ``_people_conflict``
    keeps that hook explicit for a future cross-check.
    """
    if not sources:
        return ResearchVerificationStatus.UNVERIFIED
    claimed = claimed_source_title.strip()
    matched = bool(claimed) and any(_source_matches(claimed, source) for source in sources)
    if matched and not uncertainties and immutable_facts and not _people_conflict(people):
        return ResearchVerificationStatus.VERIFIED
    return ResearchVerificationStatus.PARTIAL


class IdiomResearchService:
    """Run idiom research with a real provider or a safe offline fallback."""

    def __init__(
        self,
        provider: StoryProviderLike | None = None,
        source_provider: ResearchSourceProvider | None = None,
    ) -> None:
        self._provider = provider
        self._source_provider = source_provider

    def research(self, idiom: str, *, authorization: object | None = None) -> IdiomResearch:
        requested = _requested_idiom(idiom)
        sources = self._fetch_sources(requested)

        if self._provider is None:
            # Offline: keep whatever real sources exist but never claim research.
            return IdiomResearch(
                idiom=requested,
                meaning=_OFFLINE_PLACEHOLDER,
                source_title=_OFFLINE_PLACEHOLDER,
                core_event=_OFFLINE_PLACEHOLDER,
                causality=_OFFLINE_PLACEHOLDER,
                outcome=_OFFLINE_PLACEHOLDER,
                moral=_OFFLINE_PLACEHOLDER,
                sources=sources,
                people=(),
                immutable_facts=(),
                uncertainties=(_OFFLINE_UNCERTAINTY,),
                verification_status=ResearchVerificationStatus.UNVERIFIED,
                research_prompt_version=PROMPT_VERSION,
            )

        raw = self._call_provider(requested, sources, authorization)
        return parse_idiom_research(raw, idiom=requested, sources=sources)

    def _fetch_sources(self, idiom: str) -> tuple[ResearchSource, ...]:
        if self._source_provider is None:
            return ()
        fetched = self._source_provider.fetch(idiom)
        sources = tuple(fetched)
        if any(not isinstance(source, ResearchSource) for source in sources):
            raise _invalid("來源提供者回傳了非 ResearchSource 的內容")
        return sources

    def _call_provider(
        self,
        idiom: str,
        sources: tuple[ResearchSource, ...],
        authorization: object | None,
    ) -> str | Mapping[str, object]:
        research = getattr(self._provider, "research", None)
        if callable(research):
            return research(idiom, sources, authorization=authorization)

        complete_json = getattr(self._provider, "complete_json", None)
        if callable(complete_json):
            return complete_json(
                _load_research_prompt(),
                research_prompt(idiom, sources),
                authorization=authorization,
            )

        raise IdiomResearchError(
            "IDIOM_RESEARCH_FAILED: 查證模型必須提供 research() 或 complete_json()"
        )


def _load_research_prompt() -> str:
    """Load the v1 research system prompt.

    The prompt registry is owned elsewhere and may not know this filename yet,
    so a direct read of the packaged file is used only as a fallback.
    """
    try:
        return load_prompt(_RESEARCH_PROMPT_FILE)
    except ValueError:
        path = Path(__file__).resolve().parents[2] / "prompts" / _RESEARCH_PROMPT_FILE
        try:
            text = path.read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise IdiomResearchError(
                "IDIOM_RESEARCH_FAILED: 無法載入成語查證提示詞"
            ) from exc
        if not text:
            raise IdiomResearchError("IDIOM_RESEARCH_FAILED: 成語查證提示詞為空")
        return text


def _requested_idiom(idiom: object) -> str:
    if not isinstance(idiom, str) or not idiom.strip():
        raise _invalid("必須提供非空的成語")
    requested = idiom.strip()
    # IdiomResearch enforces 1..40; validate here so every public entry point
    # reports the same localized error instead of leaking a contract error.
    if len(requested) > 40:
        raise _invalid("成語長度必須為 1 到 40 個字元")
    return requested


def _coerce_payload(payload: object) -> dict[str, object]:
    if isinstance(payload, str):
        try:
            parsed = json.loads(payload)
        except json.JSONDecodeError as exc:
            raise _invalid("查證模型回傳的內容不是有效 JSON") from exc
        if not isinstance(parsed, dict):
            raise _invalid("查證模型回傳的 JSON 必須是物件")
        return parsed
    if isinstance(payload, Mapping):
        return dict(payload)
    raise _invalid("查證模型回傳的內容必須是 JSON 字串或物件")


def _reject_unknown_fields(data: Mapping[str, object]) -> None:
    unknown = sorted(str(key) for key in data if key not in _ALLOWED_FIELDS)
    if unknown:
        raise _invalid("查證模型回傳了未允許的欄位")


def _required_text(data: Mapping[str, object], field: str) -> str:
    if field not in data:
        raise _invalid(f"缺少必要欄位 {field}")
    value = data[field]
    if not isinstance(value, str):
        raise _invalid(f"欄位 {field} 必須是字串")
    if not value.strip():
        raise _invalid(f"欄位 {field} 不得為空")
    return value.strip()


def _optional_text_list(data: Mapping[str, object], field: str) -> tuple[str, ...]:
    if field not in data:
        return ()
    value = data[field]
    if isinstance(value, (str, bytes)) or not isinstance(value, (list, tuple)):
        raise _invalid(f"欄位 {field} 必須是字串陣列")
    items: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise _invalid(f"欄位 {field} 的每個項目都必須是非空字串")
        items.append(item.strip())
    return tuple(items)


def _invalid(message: str) -> IdiomResearchError:
    return IdiomResearchError(f"IDIOM_RESEARCH_INVALID: {message}", code="IDIOM_RESEARCH_INVALID")


def _canonical_idiom(idiom: str) -> str:
    return _normalized(idiom)


def _normalized(text: str) -> str:
    return "".join(text.split()).casefold()


def _source_matches(claimed: str, source: ResearchSource) -> bool:
    needle = _normalized(claimed)
    if not needle:
        return False
    for candidate in (source.title, source.locator):
        haystack = _normalized(candidate)
        if haystack and (needle in haystack or haystack in needle):
            return True
    return False


def _people_conflict(people: Sequence[str]) -> bool:
    """Return whether the model's people list contradicts itself.

    No independent roster is retrieved, so the only available list is the
    model's own one and the specification trusts it.  The hook stays explicit
    so a future cross-check needs no change at the call sites.
    """
    del people
    return False


__all__ = [
    "PROMPT_VERSION",
    "IdiomResearchError",
    "IdiomResearchService",
    "ResearchSourceProvider",
    "StaticSourceProvider",
    "StoryProviderLike",
    "decide_verification_status",
    "parse_idiom_research",
    "research_prompt",
]
