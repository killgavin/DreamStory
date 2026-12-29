import pytest

from app.llm import FakeLLMAdapter, LLMGenerationService, LLMError, LLMErrorCode
from app.models import StoryRequest
from app.story.dedup import content_hash, duplicate_hints
from app.story.validation import (
    StoryQualityError,
    StoryValidationError,
    StoryValidator,
    story_generation_prompt,
    validate_topic,
)
from app.tts.duration import (
    LEGACY_PACING_POLICY,
    NEW_WORK_PACING_POLICY,
    count_speech_chars,
)


def test_topic_length_and_whitespace_boundaries_have_ui_error_codes():
    assert validate_topic(" x ") == "x"
    assert len(validate_topic("x" * 100)) == 100
    for value, code in (("", "TOPIC_REQUIRED"), ("   ", "TOPIC_REQUIRED"), ("x" * 101, "TOPIC_TOO_LONG")):
        with pytest.raises(StoryValidationError) as error:
            validate_topic(value)
        assert error.value.code == code


def test_fake_provider_returns_valid_original_story_without_network():
    fake = FakeLLMAdapter()
    story = LLMGenerationService(fake).generate(StoryRequest("星星旅行"))
    StoryValidator().validate(story)
    assert story.language == "zh-TW"
    assert len(story.segments) == 4
    assert story.metadata["manual_review_required"] is True


def test_story_prompt_v2_contains_target_chars_and_inclusive_suggested_bounds() -> None:
    """Send the calculated target and inclusive tolerance range to the LLM."""
    prompt = story_generation_prompt(StoryRequest(
        topic="星星旅行", duration_min=10, locale="zh-TW", prompt_version="v2", rate=0.9
    ))
    assert "目標字數：約 1620 字" in prompt
    assert "建議範圍 1377–1863 字（含上下界）" in prompt
    assert "設定時長與字數只是參考值" in prompt
    assert "偏離此範圍仍是有效故事" in prompt
    assert "故事主題：星星旅行" in prompt
    assert "目標時長（參考值）：約 10 分鐘" in prompt


def test_story_prompt_version_selects_v1_compatibly_and_v2_guidance() -> None:
    """Keep v1 prompts readable, v2 at the 180 baseline and v3 at 250."""
    legacy = story_generation_prompt(StoryRequest("森林", duration_min=15, prompt_version="v1"))
    v2 = story_generation_prompt(StoryRequest("森林", duration_min=15, prompt_version="v2", rate=1.0))
    v3 = story_generation_prompt(StoryRequest("森林", duration_min=15, prompt_version="v3", rate=1.0))

    assert "原創睡前故事寫作助手" in legacy
    assert "目標字數" not in legacy

    v2_target, v2_lower, v2_upper = LEGACY_PACING_POLICY.generation_targets(15, 1.0)
    assert (v2_target, v2_lower, v2_upper) == (2700, 2295, 3105)
    assert f"目標字數：約 {v2_target} 字" in v2
    assert f"建議範圍 {v2_lower}–{v2_upper} 字（含上下界）" in v2

    v3_target, v3_lower, v3_upper = NEW_WORK_PACING_POLICY.generation_targets(15, 1.0)
    assert (v3_target, v3_lower, v3_upper) == (3750, 3187, 4313)
    assert f"目標字數：約 {v3_target} 字" in v3
    assert f"建議範圍 {v3_lower}–{v3_upper} 字（含上下界）" in v3
    assert "並非驗收條件" in v3
    assert f"目標字數：約 {v2_target} 字" not in v3

    with pytest.raises(ValueError, match="unsupported story prompt version"):
        story_generation_prompt(StoryRequest("森林", duration_min=15, prompt_version="v9"))


def test_story_length_guidance_neither_rejects_short_story_nor_causes_retry() -> None:
    """Allow an otherwise valid short story without length-based retries."""
    request = StoryRequest("森林", duration_min=60)
    _, lower_chars, _ = NEW_WORK_PACING_POLICY.generation_targets(request.duration_min, request.rate)
    prompt = story_generation_prompt(request)
    fake = FakeLLMAdapter()
    story = LLMGenerationService(fake).generate(request)
    generated_chars = count_speech_chars(story.title + "".join(segment.text for segment in story.segments))
    assert f"建議範圍 {lower_chars}–" in prompt
    assert generated_chars < lower_chars
    assert story.title == "星星和山谷的夜航"
    assert len(fake.calls) == 1


def test_invalid_json_schema_and_unsafe_content_are_rejected():
    validator = StoryValidator()
    with pytest.raises(StoryValidationError):
        validator.parse('{"title":"x","language":"zh-TW","segments":[]}')
    with pytest.raises(StoryQualityError):
        validator.parse({
            "title": "請快點睡著",
            "language": "zh-TW",
            "characters": ["小鹿", "小熊"],
            "segments": [
                {"index": i, "text": f"這是第{i}段安靜的繁體故事。", "phase": phase, "estimated_sec": seconds}
                for i, (phase, seconds) in enumerate(zip(
                    ("opening", "exploration", "winding_down", "ending"), (20, 45, 25, 10)
                ))
            ],
        })


def test_story_accepts_any_cast_size_and_is_not_rejected_by_phase_ratios():
    """B2: cast size and phase percentage are guidance, not acceptance gates."""
    validator = StoryValidator()
    base = {
        "title": "山谷旅行",
        "language": "zh-TW",
        "characters": ["小鹿"],
        "segments": [
            {"index": index, "text": f"第{index}段故事。", "phase": phase, "estimated_sec": seconds}
            for index, (phase, seconds) in enumerate(zip(
                ("opening", "exploration", "winding_down", "ending"), (20, 45, 25, 10)
            ))
        ],
    }
    # A single character is a valid bedtime cast.
    assert validator.parse(base).metadata["characters"] == ["小鹿"]
    # Zero characters (pure scene exploration) is equally valid.
    scene = dict(base, characters=[])
    assert validator.parse(scene).metadata["characters"] == []
    # Many characters are fine too.
    many = dict(base, characters=[f"人物{i}" for i in range(7)])
    assert len(validator.parse(many).metadata["characters"]) == 7
    # A clearly off-guidance phase split (80/10/5/5) no longer rejects the story.
    skewed = dict(base, characters=["小鹿"])
    skewed["segments"] = [
        {"index": 0, "text": "開場。", "phase": "opening", "estimated_sec": 80},
        {"index": 1, "text": "展開。", "phase": "exploration", "estimated_sec": 10},
        {"index": 2, "text": "收束。", "phase": "winding_down", "estimated_sec": 5},
        {"index": 3, "text": "結尾。", "phase": "ending", "estimated_sec": 5},
    ]
    StoryValidator().parse(skewed)
    # A malformed cast entry is still a contract error.
    with pytest.raises(StoryValidationError):
        validator.parse(dict(base, characters=["小鹿", "  "]))
    # Phase order and completeness are still enforced.
    broken = dict(base, characters=["小鹿"])
    broken["segments"] = [
        {"index": 0, "text": "開場。", "phase": "exploration", "estimated_sec": 20},
        {"index": 1, "text": "展開。", "phase": "opening", "estimated_sec": 45},
        {"index": 2, "text": "收束。", "phase": "winding_down", "estimated_sec": 25},
        {"index": 3, "text": "結尾。", "phase": "ending", "estimated_sec": 10},
    ]
    with pytest.raises((StoryValidationError, StoryQualityError)):
        validator.parse(broken)


def test_generation_retries_semantic_failure_at_most_twice():
    fake = FakeLLMAdapter()
    service = LLMGenerationService(fake, semantic_reviewer=lambda story: ("結尾尚未完整",))
    with pytest.raises(Exception) as error:
        service.generate(StoryRequest("森林"))
    assert len(fake.calls) == 3
    assert error.value.code == "STORY_QUALITY_REJECTED"
    assert error.value.manual_review_required is True
    assert error.value.regeneration_attempts == 2


def test_duplicate_hints_contain_hashes_not_titles_or_summaries():
    hints = duplicate_hints(["星星的旅行"], ["一段過去故事摘要"])
    assert len(hints) == 2
    assert "星星的旅行" not in " ".join(hints)
    assert "一段過去故事摘要" not in " ".join(hints)
    assert content_hash("同一 內容") == content_hash("同一\n內容")


def test_polish_returns_a_derived_version_without_mutating_source_and_can_cancel():
    source = "  原始故事文字。  "
    fake = FakeLLMAdapter(polish_transform=lambda text: text.strip() + "修飾")
    service = LLMGenerationService(fake)
    derived = service.polish_text(source)
    assert derived == "原始故事文字。修飾"
    assert source == "  原始故事文字。  "
    assert fake.polish_calls == [source]

    import threading
    cancelled = threading.Event()
    cancelled.set()
    with pytest.raises(LLMError) as error:
        service.polish_text(source, cancel_event=cancelled)
    assert error.value.code == LLMErrorCode.CANCELLED
    assert source == "  原始故事文字。  "
