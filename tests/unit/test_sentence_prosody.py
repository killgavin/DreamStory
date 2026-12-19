"""Sentence-prosody planning: units, parsing, mapping, SSML, chunking."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace

from app.audio.profile import stage_prosody
from app.config.settings import AppSettings, AudioSettings
from app.models import (
    JobManifest,
    PronunciationOverride,
    ProsodyAnnotation,
    ProsodyPlan,
    StoryPhase,
    StoryResult,
    StorySegment,
    TTSProsodySpan,
    TTSProvider,
    TTSRequest,
)
from app.story.prosody import (
    PROSODY_VERSION,
    prosody_system_prompt,
    parse_prosody_plan,
    prosody_units,
    segment_prosody_spans,
    story_snapshot_hash,
)
from app.tts.chunking import split_tts_request
from app.tts.providers import build_azure_ssml, tts_cache_key


def _story() -> StoryResult:
    return StoryResult(
        title="種子",
        language="zh-TW",
        segments=(
            StorySegment(
                0,
                "小狐狸忽然發現，樹洞裡竟然藏著一顆發光的種子。那是什麼呢？",
                StoryPhase.EXPLORATION,
            ),
            StorySegment(1, "夜深了，種子安靜地睡著了。晚安。", StoryPhase.ENDING),
        ),
    )


def test_units_include_sentence_and_clause_candidates() -> None:
    units = prosody_units(_story())
    ids = [unit.unit_id for unit in units]
    assert "s0-0" in ids and "c0-0-0" in ids and "c0-0-1" in ids and "s0-1" in ids
    clause = next(unit for unit in units if unit.unit_id == "c0-0-0")
    assert clause.text == "小狐狸忽然發現，"


def test_parse_drops_unknown_duplicate_and_bad_enum() -> None:
    story = _story()
    raw = json.dumps({"schema_version": 1, "annotations": [
        {"unit_id": "s0-0", "intent": "discovery", "pace": "slightly_quicker"},
        {"unit_id": "s0-0", "intent": "calm"},
        {"unit_id": "nope", "intent": "calm"},
        {"unit_id": "s0-1", "intent": "bogus"},
        {"unit_id": "s1-0", "intent": "ending", "pace": "slower", "pause_after": "reveal"},
        "junk",
    ]})
    plan = parse_prosody_plan(raw, story, 2)
    assert [item.unit_id for item in plan.annotations] == ["s0-0", "s1-0"]
    assert plan.version == PROSODY_VERSION
    assert plan.story_sha256 == story_snapshot_hash(story, 2)


def test_mapping_clause_override_ending_no_accelerate_and_clamp() -> None:
    story = _story()
    plan = ProsodyPlan(
        PROSODY_VERSION,
        story_snapshot_hash(story, 2),
        (
            ProsodyAnnotation("c0-0-0", "discovery", "slightly_quicker"),
            ProsodyAnnotation("c0-0-1", "reassuring", "slower", "reveal"),
            ProsodyAnnotation("s1-0", "curious", "slightly_quicker"),
        ),
    )
    spans = segment_prosody_spans(
        plan, story, 0, user_rate=1.0, base=stage_prosody("exploration", "zh-TW-YunJheNeural")
    )
    assert spans[0].rate == 1.05  # 1.0 * 1.06 clamped at ceiling
    assert spans[0].pitch_percent == 1.5
    assert spans[1].rate == 0.94
    assert spans[1].pause_after_ms == 350  # 子句 pause 忽略，停頓僅句級
    ending = segment_prosody_spans(
        plan, story, 1, user_rate=0.9, base=stage_prosody("ending", "zh-TW-YunJheNeural")
    )
    # Ending never accelerates and positive pitch delta is suppressed.
    assert ending[0].rate == 0.846  # 0.9*0.94, no accelerate
    assert ending[0].pitch_percent == -2.0


def test_female_voice_pitch_locked_zero_including_intent_delta() -> None:
    story = _story()
    plan = ProsodyPlan(
        PROSODY_VERSION, story_snapshot_hash(story, 2),
        (ProsodyAnnotation("s0-0", "discovery", "slightly_quicker"),),
    )
    spans = segment_prosody_spans(
        plan, story, 0, user_rate=0.8,
        base=stage_prosody("exploration", "zh-TW-HsiaoChenNeural"),
    )
    assert spans and all(span.pitch_percent == 0.0 for span in spans)


def test_contour_only_when_enabled() -> None:
    story = _story()
    plan = ProsodyPlan(
        PROSODY_VERSION, story_snapshot_hash(story, 2),
        (ProsodyAnnotation("s0-0", "discovery", "slightly_quicker"),),
    )
    male = stage_prosody("exploration", "zh-TW-YunJheNeural")
    off = segment_prosody_spans(plan, story, 0, user_rate=0.9, base=male)
    on = segment_prosody_spans(
        plan, story, 0, user_rate=0.9, base=male, contour_enabled=True,
    )
    assert off[0].contour is None
    assert on[0].contour is not None
    # pitch_locked_zero (female/unknown/unspecified) forbids contour too:
    # it is a pitch curve and would reintroduce the pitch shift.
    for voice in (None, "zh-TW-HsiaoChenNeural", "zh-TW-HsiaoYuNeural", "voice-a"):
        locked = segment_prosody_spans(
            plan, story, 0, user_rate=0.9,
            base=stage_prosody("exploration", voice), contour_enabled=True,
        )
        assert locked and all(span.contour is None for span in locked)
        assert all(span.pitch_percent == 0.0 for span in locked)


def test_ssml_spans_breaks_and_cache_key() -> None:
    request = TTSRequest(
        text="小狐狸忽然發現，樹洞裡有種子。那是什麼呢？",
        provider=TTSProvider.AZURE,
        rate=0.9,
        comma_silence_ms=280,
        prosody_version=PROSODY_VERSION,
        prosody_spans=(
            TTSProsodySpan(0, 8, 0.963, 1.5),
            TTSProsodySpan(8, 15, 0.837, -1.5, pause_after_ms=850),
            TTSProsodySpan(15, 21, 0.9, 0.0, pause_after_ms=450),
        ),
    )
    ssml = build_azure_ssml(request)
    assert 'rate="-4%"' in ssml and 'rate="-16%"' in ssml
    assert '<break time="850ms" />' in ssml
    assert 'type="Sentenceboundary-exact" value="0ms"' in ssml
    # Cache identity: identical request hits, and changing only the
    # spans (every other parameter fixed) must change the key, so this
    # cannot pass through some other field differing.
    assert tts_cache_key(request) == tts_cache_key(replace(request))
    no_spans = replace(request, prosody_spans=(), prosody_version="")
    assert tts_cache_key(request) != tts_cache_key(no_spans)


def test_cache_key_distinguishes_each_span_field() -> None:
    base_span = TTSProsodySpan(0, 8, 0.9, 0.0, pause_after_ms=450)
    base = TTSRequest(
        text="小狐狸忽然發現了種子。", provider=TTSProvider.AZURE, rate=0.9,
        comma_silence_ms=280, prosody_version=PROSODY_VERSION,
        prosody_spans=(base_span,),
    )
    variants = (
        replace(base_span, rate=0.837),                      # only rate
        replace(base_span, pitch_percent=1.5),               # only pitch
        replace(base_span, contour="(0%,+0st) (100%,+1st)"),  # only contour
        replace(base_span, pause_after_ms=850),              # only pause
    )
    keys = {tts_cache_key(base)}
    for span in variants:
        key = tts_cache_key(replace(base, prosody_spans=(span,)))
        assert key not in keys
        keys.add(key)


def test_disabled_prosody_matches_legacy_ssml_and_cache_key() -> None:
    # With sentence prosody off the runner builds a request with no
    # spans; that request must stay byte-identical to the legacy form.
    legacy = TTSRequest(
        text="小狐狸忽然發現了種子。", provider=TTSProvider.AZURE, rate=0.9,
        comma_silence_ms=280,
    )
    ssml = build_azure_ssml(legacy)
    assert ssml.count("<prosody") == 1
    assert "<break" not in ssml
    assert "Sentenceboundary-exact" not in ssml
    assert tts_cache_key(legacy) == tts_cache_key(replace(legacy))


def test_phoneme_override_crossing_span_boundary_is_kept() -> None:
    text = "他走進銀行裡面存錢。"
    override = PronunciationOverride(
        start=3, end=5, matched_text="銀行",
        reading_bopomofo="ㄧㄣˊ ㄏㄤˊ",
        source_text_sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
    )
    request = TTSRequest(
        text=text, provider=TTSProvider.AZURE, rate=0.9,
        pronunciation_overrides=(override,),
        prosody_version=PROSODY_VERSION,
        # The boundary at 4 cuts 銀行 in half; the reading must survive.
        prosody_spans=(
            TTSProsodySpan(0, 4, 0.963, 1.5),
            TTSProsodySpan(4, len(text), 0.837, -1.5, pause_after_ms=450),
        ),
    )
    ssml = build_azure_ssml(request)
    assert '<phoneme alphabet="sapi" ph="ㄧㄣˊ ㄏㄤˊ">銀行</phoneme>' in ssml
    # Merged into one piece carrying the first span's rate.
    assert ssml.count("<prosody") == 1
    assert 'rate="-4%"' in ssml


def test_phoneme_override_merges_only_spans_it_truly_crosses() -> None:
    # Spans A(0-4) B(4-8) C(8-12); the override 6-10 crosses only the
    # B|C boundary at 8, so B and C merge but A keeps its own prosody.
    text = "一二三四五六七八九十甲乙"
    override = PronunciationOverride(
        start=6, end=10, matched_text="七八九十",
        reading_bopomofo="ㄑㄧ ㄅㄚ ㄐㄧㄡˇ ㄕˊ",
        source_text_sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
    )
    request = TTSRequest(
        text=text, provider=TTSProvider.AZURE, rate=0.9,
        pronunciation_overrides=(override,),
        prosody_version=PROSODY_VERSION,
        prosody_spans=(
            TTSProsodySpan(0, 4, 0.9, 0.0),
            TTSProsodySpan(4, 8, 1.0, 0.0),
            TTSProsodySpan(8, 12, 0.8, 0.0, pause_after_ms=450),
        ),
    )
    ssml = build_azure_ssml(request)
    assert '<phoneme alphabet="sapi" ph="ㄑㄧ ㄅㄚ ㄐㄧㄡˇ ㄕˊ">七八九十</phoneme>' in ssml
    # A survives as its own piece; only B+C merged (carrying B's rate).
    assert ssml.count("<prosody") == 2
    assert 'rate="-10%"' in ssml
    assert 'rate="+0%"' in ssml
    assert 'rate="-20%"' not in ssml


def test_prosody_version_mismatch_falls_back_to_stage_profile() -> None:
    story = _story()
    stale = ProsodyPlan(
        "sentence-prosody-v0", story_snapshot_hash(story, 2),
        (ProsodyAnnotation("s0-0", "discovery", "slightly_quicker"),),
    )
    assert segment_prosody_spans(
        stale, story, 0, user_rate=0.9, base=stage_prosody("exploration")
    ) == ()


def test_chunking_slices_spans_and_boundary_pause() -> None:
    sentence = "小狐狸沿著森林裡的小路慢慢走著，看見樹下有一道微弱的光。"
    text = sentence * 30
    spans = tuple(
        TTSProsodySpan(i * len(sentence), (i + 1) * len(sentence), 0.837, -1.5,
                       pause_after_ms=850)
        for i in range(30)
    )
    request = TTSRequest(
        text=text, provider=TTSProvider.AZURE, rate=0.9,
        prosody_spans=spans, prosody_version=PROSODY_VERSION,
    )
    chunks = split_tts_request(request)
    assert len(chunks) > 1
    for chunk in chunks:
        assert all(span.end <= len(chunk.text) for span in chunk.request.prosody_spans)
    assert any(chunk.pause_extra_ms == 850 for chunk in chunks[:-1])


def test_manifest_prosody_roundtrip_and_legacy() -> None:
    story = _story()
    plan = ProsodyPlan(
        PROSODY_VERSION, story_snapshot_hash(story, 2),
        (ProsodyAnnotation("s0-0", "discovery", "slightly_quicker"),),
    )
    manifest = JobManifest(story=story, prosody=plan, text_format_version=2)
    restored = JobManifest.from_dict(manifest.to_dict())
    assert restored.prosody == plan
    legacy = manifest.to_dict()
    del legacy["prosody"]
    assert JobManifest.from_dict(legacy).prosody is None


def test_settings_defaults_and_roundtrip() -> None:
    settings = AppSettings()
    assert settings.audio.sentence_prosody_enabled is True
    assert settings.audio.prosody_contour_enabled is False
    restored = AppSettings.from_dict(settings.to_dict())
    assert restored.audio == settings.audio
    legacy = settings.to_dict()
    del legacy["audio"]["sentence_prosody_enabled"]
    del legacy["audio"]["prosody_contour_enabled"]
    assert AppSettings.from_dict(legacy).audio.sentence_prosody_enabled is True
    assert AudioSettings(sentence_prosody_enabled=False).sentence_prosody_enabled is False


def test_consecutive_sentence_enders_merge() -> None:
    story = StoryResult("t", "zh-TW", (StorySegment(
        0, "真的嗎？！他愣住了……然後笑了。", StoryPhase.EXPLORATION),))
    sentences = [u.text for u in prosody_units(story) if u.kind == "sentence"]
    assert sentences == ["真的嗎？！", "他愣住了……", "然後笑了。"]


def test_clause_cuts_require_adjacent_length_and_exclude_dunhao() -> None:
    story = StoryResult("t", "zh-TW", (StorySegment(
        0, "蘋果、香蕉、橘子都放在桌上，他慢慢走過去拿起一個。", StoryPhase.EXPLORATION),))
    clauses = [u.text for u in prosody_units(story) if u.kind == "clause"]
    assert clauses == ["蘋果、香蕉、橘子都放在桌上，", "他慢慢走過去拿起一個。"]
    story2 = StoryResult("t", "zh-TW", (StorySegment(
        0, "他走進森林裡面，啊，又停下來聽風的聲音。", StoryPhase.EXPLORATION),))
    clauses2 = [u.text for u in prosody_units(story2) if u.kind == "clause"]
    assert all(len(c) >= 4 for c in clauses2)


def test_schema_version_and_non_string_unit_id() -> None:
    story = _story()
    for bad in ({"annotations": []}, {"schema_version": 2, "annotations": []},
                {"schema_version": True, "annotations": []}):
        try:
            parse_prosody_plan(json.dumps(bad), story, 2)
            raise AssertionError("should raise")
        except ValueError:
            pass
    plan = parse_prosody_plan(json.dumps({"schema_version": 1, "annotations": [
        {"unit_id": ["s0-0"], "intent": "calm"},
        {"unit_id": 3, "intent": "calm"},
        {"unit_id": "c0-0-0", "intent": "discovery", "pause_after": "reveal"},
        {"unit_id": "s0-1", "intent": "curious", "pause_after": "brief"},
    ]}), story, 2)
    by_id = {a.unit_id: a for a in plan.annotations}
    assert set(by_id) == {"c0-0-0", "s0-1"}
    assert by_id["c0-0-0"].pause_after == "default"  # 子句停頓強制預設
    assert by_id["s0-1"].pause_after == "brief"


def test_winding_down_no_accelerate_and_contour_restricted() -> None:
    story = StoryResult("t", "zh-TW", (StorySegment(
        0, "他忽然發現樹洞裡有一顆發光的種子。", StoryPhase.WINDING_DOWN),))
    plan = ProsodyPlan(PROSODY_VERSION, story_snapshot_hash(story, 2),
                       (ProsodyAnnotation("s0-0", "discovery", "slightly_quicker"),))
    spans = segment_prosody_spans(plan, story, 0, user_rate=1.0,
                                  base=stage_prosody("winding_down"),
                                  contour_enabled=True)
    assert spans[0].rate == 0.96  # 降溫階段禁加速
    assert spans[0].contour is None  # 降溫階段不套上揚 contour


def test_standard_mode_prompt_distinguishes_non_bedtime() -> None:
    bedtime = prosody_system_prompt(bedtime=True)
    standard = prosody_system_prompt(bedtime=False)
    assert "睡前" in bedtime
    assert "非睡前" in standard and "逐漸安靜" not in standard


def test_dragon_voice_detection_and_soft_prompt() -> None:
    from app.story.prosody import DRAGON_VOICE_WARNING, is_dragon_voice

    assert is_dragon_voice("zh-TW-HsiaoChen:DragonLatestNeural")
    assert not is_dragon_voice("zh-TW-HsiaoChenNeural")
    assert not is_dragon_voice(None)
    assert "prosody" in DRAGON_VOICE_WARNING
    prompt = prosody_system_prompt()
    assert "柔和優先" in prompt and "不要為了製造起伏強制快慢對比" in prompt
    assert "每段至少標註一至兩句" not in prompt


def test_adjacent_identical_spans_merge_for_phrase_flow() -> None:
    from app.story.prosody import _merge_adjacent_spans
    from app.models import TTSProsodySpan
    merged = _merge_adjacent_spans([
        TTSProsodySpan(0, 5, 0.9, -1.0),
        TTSProsodySpan(5, 10, 0.9, -1.0, pause_after_ms=400),
        TTSProsodySpan(10, 15, 0.9, -1.0),
    ])
    # Pause-bearing span never merges forward (break must survive).
    assert [(s.start, s.end, s.pause_after_ms) for s in merged] == [(0, 10, 400), (10, 15, 0)]


def test_contour_spans_never_merge() -> None:
    from app.story.prosody import _merge_adjacent_spans
    contour = "(0%,+0st) (100%,-1st)"
    merged = _merge_adjacent_spans([
        TTSProsodySpan(0, 5, 0.9, -1.0, contour=contour),
        TTSProsodySpan(5, 10, 0.9, -1.0, contour=contour),
        TTSProsodySpan(10, 15, 0.9, -1.0),
        TTSProsodySpan(15, 20, 0.9, -1.0),
    ])
    # Identical contour still must not merge (time-% curve would stretch);
    # plain identical neighbours still do.
    assert [(s.start, s.end) for s in merged] == [(0, 5), (5, 10), (10, 20)]


def test_ssml_merge_final_output_keeps_text_phoneme_and_break() -> None:
    text = "他走進銀行裡面存錢。夜深了，晚安。"
    override = PronunciationOverride(
        start=3, end=5, matched_text="銀行",
        reading_bopomofo="ㄧㄣˊ ㄏㄤˊ",
        source_text_sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
    )
    contour = "(0%,+0st) (100%,-1st)"
    request = TTSRequest(
        text=text, provider=TTSProvider.AZURE, rate=0.9,
        pronunciation_overrides=(override,),
        prosody_version=PROSODY_VERSION,
        prosody_spans=(
            TTSProsodySpan(0, 6, 0.9, -1.0),
            TTSProsodySpan(6, 10, 0.9, -1.0, pause_after_ms=400),
            TTSProsodySpan(10, 14, 0.9, -1.0, contour=contour),
            TTSProsodySpan(14, len(text), 0.9, -1.0, contour=contour),
        ),
    )
    ssml = build_azure_ssml(request)
    # First two plain spans merge into one element; contour pieces stay
    # separate even though identical.
    assert ssml.count("<prosody") == 3
    assert ssml.count(f'contour="{contour}"') == 2
    # Nothing lost in merging: full text, phoneme, and the break.
    assert '<phoneme alphabet="sapi" ph="ㄧㄣˊ ㄏㄤˊ">銀行</phoneme>' in ssml
    assert '<break time="400ms" />' in ssml
    import re
    spoken = re.sub(r"<[^>]+>", "", ssml)
    assert spoken == text
