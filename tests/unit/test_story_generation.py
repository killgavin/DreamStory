import pytest

from app.llm import FakeLLMAdapter, LLMGenerationService, LLMError, LLMErrorCode
from app.models import StoryRequest
from app.story.dedup import content_hash, duplicate_hints
from app.story.validation import StoryQualityError, StoryValidationError, StoryValidator, validate_topic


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
                    ("opening", "exploration", "winding_down", "ending"), (20, 40, 25, 15)
                ))
            ],
        })


def test_story_requires_two_to_four_characters_and_target_phase_ratios():
    validator = StoryValidator()
    base = {
        "title": "山谷旅行",
        "language": "zh-TW",
        "characters": ["小鹿"],
        "segments": [
            {"index": index, "text": f"第{index}段故事。", "phase": phase, "estimated_sec": seconds}
            for index, (phase, seconds) in enumerate(zip(
                ("opening", "exploration", "winding_down", "ending"), (20, 40, 25, 15)
            ))
        ],
    }
    with pytest.raises(StoryValidationError):
        validator.parse(base)
    base["characters"] = ["小鹿", "小熊"]
    base["segments"][2]["estimated_sec"] = 50
    with pytest.raises(StoryQualityError):
        validator.parse(base)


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
