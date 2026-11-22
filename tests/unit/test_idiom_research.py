"""Offline unit tests for grounded idiom research and its verification logic."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence

import pytest

from app.models import IdiomResearch, ResearchSource, ResearchVerificationStatus
from app.story.idiom_research import (
    PROMPT_VERSION,
    IdiomResearchError,
    IdiomResearchService,
    StaticSourceProvider,
    decide_verification_status,
    parse_idiom_research,
    research_prompt,
)

IDIOM = "畫蛇添足"
SOURCE = ResearchSource(
    title="教育部《成語典》：畫蛇添足",
    locator="https://dict.idioms.moe.edu.tw/idiomView.jsp?ID=123",
    publisher="教育部",
    retrieved_via="fixture",
)
_CJK = re.compile(r"[\u4e00-\u9fff]")


def _payload(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "idiom": IDIOM,
        "meaning": "多做無益，反而破壞原本的成果。",
        "source_title": SOURCE.title,
        "core_event": "楚國幾名門客比賽畫蛇，其中一人先畫完又添上腳。",
        "causality": "先畫完的人自認有餘裕，於是替蛇添足。",
        "outcome": "添足的蛇不成蛇，該門客因此失去原本的獎賞。",
        "moral": "做事應恰如其分，過度添加反而敗事。",
        "people": ["楚國門客"],
        "immutable_facts": ["比賽畫蛇", "替蛇添足", "失去獎賞"],
        "uncertainties": [],
    }
    base.update(overrides)
    return base


@pytest.mark.parametrize(
    ("status", "sources", "overrides"),
    [
        (ResearchVerificationStatus.UNVERIFIED, (), {}),
        (ResearchVerificationStatus.PARTIAL, (SOURCE,), {"uncertainties": ["作者不詳"]}),
        (ResearchVerificationStatus.PARTIAL, (SOURCE,), {"source_title": "不存在的文獻"}),
        (ResearchVerificationStatus.PARTIAL, (SOURCE,), {"immutable_facts": []}),
        (ResearchVerificationStatus.VERIFIED, (SOURCE,), {}),
    ],
)
def test_parse_preserves_fields_and_derives_status(
    status: ResearchVerificationStatus,
    sources: tuple[ResearchSource, ...],
    overrides: dict[str, object],
) -> None:
    payload = _payload(**overrides)
    research = parse_idiom_research(
        json.dumps(payload, ensure_ascii=False), idiom=IDIOM, sources=sources
    )

    assert research.verification_status is status
    assert research.idiom == IDIOM
    assert research.meaning == payload["meaning"]
    assert research.core_event == payload["core_event"]
    assert research.moral == payload["moral"]
    assert research.research_prompt_version == PROMPT_VERSION
    assert isinstance(research.people, tuple)
    assert isinstance(research.immutable_facts, tuple)
    assert isinstance(research.uncertainties, tuple)
    assert all(isinstance(item, str) for item in research.uncertainties)


def test_parse_trims_requested_idiom_instead_of_echoed_value() -> None:
    research = parse_idiom_research(
        _payload(idiom=f" 成語：{IDIOM} "), idiom=f"  {IDIOM}  ", sources=(SOURCE,)
    )
    assert research.idiom == IDIOM


def test_model_written_sources_are_ignored_and_cannot_verify() -> None:
    payload = _payload(
        sources=[
            {
                "title": "維基百科：畫蛇添足",
                "locator": "https://example.invalid/fabricated",
                "retrieved_via": "model",
            }
        ],
        uncertainties=[],
    )
    research = parse_idiom_research(payload, idiom=IDIOM, sources=())

    assert research.verification_status is ResearchVerificationStatus.UNVERIFIED
    assert research.sources == ()
    assert "example.invalid" not in json.dumps(research.to_dict(), ensure_ascii=False)


def test_provider_source_with_matching_title_and_no_uncertainty_is_verified() -> None:
    research = parse_idiom_research(_payload(), idiom=IDIOM, sources=(SOURCE,))

    assert research.verification_status is ResearchVerificationStatus.VERIFIED
    assert research.sources == (SOURCE,)
    assert research.uncertainties == ()


def test_provider_source_with_uncertainty_is_only_partial() -> None:
    research = parse_idiom_research(
        _payload(uncertainties=["出處作者不詳"]), idiom=IDIOM, sources=(SOURCE,)
    )

    assert research.verification_status is ResearchVerificationStatus.PARTIAL
    assert research.uncertainties == ("出處作者不詳",)


def test_source_locator_is_an_acceptable_match_for_verification() -> None:
    research = parse_idiom_research(
        _payload(source_title=SOURCE.locator), idiom=IDIOM, sources=(SOURCE,)
    )
    assert research.verification_status is ResearchVerificationStatus.VERIFIED


def test_wrong_idiom_in_payload_is_reported_as_mismatch() -> None:
    with pytest.raises(IdiomResearchError) as error:
        parse_idiom_research(_payload(idiom="守株待兔"), idiom=IDIOM, sources=(SOURCE,))

    assert error.value.code == "IDIOM_RESEARCH_MISMATCH"
    assert "IDIOM_RESEARCH_MISMATCH" in str(error.value)


@pytest.mark.parametrize(
    "raw",
    [
        "{not json",
        json.dumps(["不是物件"], ensure_ascii=False),
        json.dumps(_payload(meaning=""), ensure_ascii=False),
        json.dumps(_payload(core_event="   "), ensure_ascii=False),
        json.dumps(_payload(people="楚國門客"), ensure_ascii=False),
        json.dumps(_payload(immutable_facts=["比賽畫蛇", 7]), ensure_ascii=False),
        json.dumps(_payload(uncertainties=[""]), ensure_ascii=False),
        json.dumps(_payload(verification_status="VERIFIED"), ensure_ascii=False),
    ],
)
def test_invalid_payloads_raise_localized_invalid_error(raw: str) -> None:
    with pytest.raises(IdiomResearchError) as error:
        parse_idiom_research(raw, idiom=IDIOM, sources=(SOURCE,))

    message = str(error.value)
    assert error.value.code == "IDIOM_RESEARCH_INVALID"
    assert message.startswith("IDIOM_RESEARCH_INVALID:")
    assert _CJK.search(message)
    assert "http" not in message


def test_parse_accepts_mapping_payload_and_rejects_bad_source_objects() -> None:
    research = parse_idiom_research(_payload(), idiom=IDIOM, sources=[SOURCE])
    assert research.verification_status is ResearchVerificationStatus.VERIFIED

    with pytest.raises(IdiomResearchError) as error:
        parse_idiom_research(_payload(), idiom=IDIOM, sources=["不是來源"])  # type: ignore[list-item]
    assert error.value.code == "IDIOM_RESEARCH_INVALID"


def test_offline_service_without_provider_returns_unverified_and_never_raises() -> None:
    research = IdiomResearchService().research(f"  {IDIOM} ")

    assert research.verification_status is ResearchVerificationStatus.UNVERIFIED
    assert research.idiom == IDIOM
    assert research.sources == ()
    assert "未設定查證模型" in research.uncertainties[0]
    for field in (
        research.meaning,
        research.source_title,
        research.core_event,
        research.causality,
        research.outcome,
        research.moral,
    ):
        assert field.strip()
    dumped = json.dumps(research.to_dict(), ensure_ascii=False)
    assert "已查證" not in dumped
    assert research.verification_status is not ResearchVerificationStatus.VERIFIED


def test_offline_service_keeps_provider_sources_but_stays_unverified() -> None:
    service = IdiomResearchService(
        provider=None, source_provider=StaticSourceProvider((SOURCE,))
    )
    research = service.research(IDIOM)

    assert research.sources == (SOURCE,)
    assert research.verification_status is ResearchVerificationStatus.UNVERIFIED


class _RecordingResearchProvider:
    """Prefer ``research`` and record the retrieved evidence it was given."""

    def __init__(self, payload: Mapping[str, object]) -> None:
        self.payload = payload
        self.calls: list[tuple[str, tuple[ResearchSource, ...], object | None]] = []

    def research(
        self,
        idiom: str,
        sources: Sequence[ResearchSource],
        *,
        authorization: object | None = None,
    ) -> Mapping[str, object]:
        self.calls.append((idiom, tuple(sources), authorization))
        return self.payload

    def complete_json(
        self, system_prompt: str, user_prompt: str, *, authorization: object | None = None
    ) -> str:  # pragma: no cover - must not be called when research exists
        raise AssertionError("complete_json should not be used when research exists")


class _JsonProvider:
    """Minimal ``complete_json`` only provider; no network access."""

    def __init__(self, response: str | None = None) -> None:
        self.response = response
        self.calls: list[tuple[str, str, object | None]] = []

    def complete_json(
        self, system_prompt: str, user_prompt: str, *, authorization: object | None = None
    ) -> str:
        self.calls.append((system_prompt, user_prompt, authorization))
        return json.dumps(self.response or _payload(), ensure_ascii=False)


def test_service_prefers_research_method_and_passes_sources() -> None:
    provider = _RecordingResearchProvider(_payload())
    research = IdiomResearchService(
        provider, StaticSourceProvider({IDIOM: (SOURCE,)})
    ).research(IDIOM, authorization="token")

    assert research.verification_status is ResearchVerificationStatus.VERIFIED
    assert provider.calls == [(IDIOM, (SOURCE,), "token")]


def test_service_parses_json_from_complete_json_provider() -> None:
    provider = _JsonProvider()
    research = IdiomResearchService(provider, StaticSourceProvider((SOURCE,))).research(IDIOM)

    assert research.verification_status is ResearchVerificationStatus.VERIFIED
    system_prompt, user_prompt, _ = provider.calls[0]
    assert "JSON" in system_prompt
    assert IDIOM in user_prompt
    assert SOURCE.locator in user_prompt


def test_service_without_usable_provider_capability_fails_loudly() -> None:
    class _Empty:
        pass

    with pytest.raises(IdiomResearchError) as error:
        IdiomResearchService(_Empty()).research(IDIOM)  # type: ignore[arg-type]
    assert error.value.code == "IDIOM_RESEARCH_FAILED"


def test_static_source_provider_mapping_and_shared_tuple() -> None:
    shared = StaticSourceProvider((SOURCE,))
    assert shared.fetch("任何成語") == (SOURCE,)

    mapping = StaticSourceProvider({" 畫蛇添足 ": (SOURCE,)})
    assert mapping.fetch(IDIOM) == (SOURCE,)
    assert mapping.fetch("守株待兔") == ()


def test_research_prompt_contains_idiom_locators_and_no_fabrication_rule() -> None:
    prompt = research_prompt(IDIOM, (SOURCE,))

    assert IDIOM in prompt
    assert SOURCE.title in prompt
    assert SOURCE.locator in prompt
    assert "不得新增、推測或虛構任何出處" in prompt
    assert "uncertainties" in prompt
    assert "JSON" in prompt

    empty_prompt = research_prompt(IDIOM, ())
    assert IDIOM in empty_prompt
    assert "沒有任何已取回的外部來源" in empty_prompt
    assert "未查證" in empty_prompt
    assert "uncertainties" in empty_prompt


def test_decide_verification_status_is_pure_and_deterministic() -> None:
    assert (
        decide_verification_status(
            sources=(),
            claimed_source_title=SOURCE.title,
            uncertainties=(),
            people=("甲",),
            immutable_facts=("事實",),
        )
        is ResearchVerificationStatus.UNVERIFIED
    )
    assert (
        decide_verification_status(
            sources=(SOURCE,),
            claimed_source_title="  成 語 典  ",
            uncertainties=(),
            people=(),
            immutable_facts=("事實",),
        )
        is ResearchVerificationStatus.VERIFIED
    )
    assert (
        decide_verification_status(
            sources=(SOURCE,),
            claimed_source_title="",
            uncertainties=(),
            people=(),
            immutable_facts=("事實",),
        )
        is ResearchVerificationStatus.PARTIAL
    )


def test_requested_idiom_must_be_present_and_within_length() -> None:
    for bad in ("", "   ", "成" * 41):
        with pytest.raises(IdiomResearchError) as error:
            parse_idiom_research(_payload(), idiom=bad, sources=(SOURCE,))
        assert error.value.code == "IDIOM_RESEARCH_INVALID"
        assert _CJK.search(str(error.value))

    with pytest.raises(IdiomResearchError) as service_error:
        IdiomResearchService().research(" ")
    assert service_error.value.code == "IDIOM_RESEARCH_INVALID"


def test_research_result_is_always_an_idiom_research_model() -> None:
    assert isinstance(parse_idiom_research(_payload(), idiom=IDIOM, sources=()), IdiomResearch)
