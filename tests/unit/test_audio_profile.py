"""Bedtime audio profile: stage prosody, SSML silences, cache identity."""

from __future__ import annotations

import xml.etree.ElementTree as ET

from app.audio.profile import (
    BEDTIME_STAGE_PROSODY,
    BEDTIME_TARGET_LUFS,
    INTRO_SECONDS,
    MIN_EFFECTIVE_RATE,
    OUTRO_SECONDS,
    effective_rate,
    stage_prosody,
)
from app.audio.profile import chunk_trailing_silence_ms
from app.models import PronunciationOverride, StoryPhase, TTSProvider, TTSRequest
from app.tts.chunking import split_tts_request
from app.tts.providers import build_azure_ssml, tts_cache_key


def test_stage_prosody_walks_downhill():
    opening = BEDTIME_STAGE_PROSODY["opening"]
    ending = BEDTIME_STAGE_PROSODY["ending"]
    assert ending.rate_factor < opening.rate_factor
    assert ending.pitch_percent < opening.pitch_percent
    assert ending.gain_db < opening.gain_db
    assert ending.sentence_silence_ms > opening.sentence_silence_ms
    assert ending.paragraph_silence_ms > opening.paragraph_silence_ms
    assert BEDTIME_TARGET_LUFS == -24.0
    assert INTRO_SECONDS == 6.0 and OUTRO_SECONDS == 15.0


def test_effective_rate_scales_and_clamps():
    ending = stage_prosody(StoryPhase.ENDING)
    assert effective_rate(1.0, ending) == 0.94
    # A+ base 0.8: exact effective rates, all above the 0.75 floor.
    assert [effective_rate(0.8, stage_prosody(phase)) for phase in StoryPhase] == [
        0.768, 0.8, 0.768, 0.752,
    ]
    # 0.79 x 0.94 = 0.7426 would drag; hard floor max(0.75, ...) holds.
    assert effective_rate(0.79, ending) == MIN_EFFECTIVE_RATE
    assert stage_prosody(None).sentence_silence_ms == 700  # calm middle


def test_a_plus_stage_values_and_pitch_split_by_voice():
    from app.audio.profile import ENDING_VOICE_FADE_DB
    factors = [BEDTIME_STAGE_PROSODY[p].rate_factor for p in
               ("opening", "exploration", "winding_down", "ending")]
    assert factors == [0.96, 1.00, 0.96, 0.94]
    gains = [BEDTIME_STAGE_PROSODY[p].gain_db for p in
             ("opening", "exploration", "winding_down", "ending")]
    assert gains == [0.0, 0.0, -0.6, -1.2]
    assert gains[-1] + ENDING_VOICE_FADE_DB == -3.0  # tail total
    assert BEDTIME_STAGE_PROSODY["winding_down"].sentence_silence_ms == 700
    assert BEDTIME_STAGE_PROSODY["ending"].sentence_silence_ms == 900
    # Male keeps gentle drop; female/unknown exactly 0, locked.
    assert stage_prosody("ending", "zh-TW-YunJheNeural").pitch_percent == -2.0
    assert stage_prosody("winding_down", "zh-TW-YunJheNeural").pitch_percent == -1.0
    # Unspecified (None) is unknown too: only YunJhe drops pitch.
    for voice in (None, "", "zh-TW-HsiaoChenNeural", "zh-TW-HsiaoYuNeural",
                  "zh-TW-HsiaoChen:DragonLatestNeural", "voice-a"):
        for phase in StoryPhase:
            resolved = stage_prosody(phase, voice)
            assert resolved.pitch_percent == 0.0 and resolved.pitch_locked_zero


def test_ssml_carries_silences_pitch_percent_and_phoneme():
    override = PronunciationOverride(
        start=2, end=4, matched_text="小熊", reading_bopomofo="ㄒㄧㄠˇ ㄒㄩㄥˊ",
        source_text_sha256="0" * 64,
    )
    request = TTSRequest(
        "今天小熊來了，慢慢走。晚安。",
        provider=TTSProvider.AZURE,
        rate=0.75,
        pitch_percent=-5.0,
        sentence_silence_ms=950,
        comma_silence_ms=350,
        trailing_silence_ms=1600,
        pronunciation_overrides=(override,),
    )
    ssml = build_azure_ssml(request)
    root = ET.fromstring(ssml)
    voice = root.find("{http://www.w3.org/2001/10/synthesis}voice")
    silences = {
        item.attrib["type"]: item.attrib["value"]
        for item in voice
        if item.tag.endswith("}silence")
    }
    assert silences == {
        "Sentenceboundary-exact": "950ms",
        "Comma-exact": "350ms",
        "Tailing-exact": "1600ms",
    }
    prosody = voice.find("{http://www.w3.org/2001/10/synthesis}prosody")
    assert prosody.attrib == {"rate": "-25%", "pitch": "-5%"}
    phonemes = prosody.findall("{http://www.w3.org/2001/10/synthesis}phoneme")
    assert [(item.text, item.tail) for item in phonemes] == [("小熊", "來了，慢慢走。晚安。")]


def test_ssml_without_profile_stays_legacy_shape():
    request = TTSRequest("小熊", provider=TTSProvider.AZURE, rate=0.9)
    ssml = build_azure_ssml(request)
    assert "mstts" not in ssml
    assert 'xmlns="http://www.w3.org/2001/10/synthesis"' in ssml
    prosody = ET.fromstring(ssml).find("{http://www.w3.org/2001/10/synthesis}voice/{http://www.w3.org/2001/10/synthesis}prosody")
    assert prosody.attrib == {"rate": "-10%", "pitch": "+0Hz"}


def test_cache_key_changes_with_prosody_only_when_set():
    base = TTSRequest("相同文字", provider=TTSProvider.AZURE)
    bedtime = TTSRequest(
        "相同文字", provider=TTSProvider.AZURE,
        pitch_percent=-3.0, sentence_silence_ms=750,
    )
    assert tts_cache_key(base) != tts_cache_key(bedtime)
    assert tts_cache_key(base) == tts_cache_key(
        TTSRequest("相同文字", provider=TTSProvider.AZURE)
    )


def test_chunk_boundary_pause_follows_ending_punctuation():
    prosody = stage_prosody(StoryPhase.ENDING)
    assert chunk_trailing_silence_ms("星星亮了。", prosody) == 900
    assert chunk_trailing_silence_ms("她小聲問？」", prosody) == 900
    assert chunk_trailing_silence_ms("風慢慢吹，", prosody) == 250
    assert chunk_trailing_silence_ms("沒有標點的硬切", prosody) == 0


def test_override_never_split_across_chunk_boundary():
    # Override truly straddles the 500-char hard cut (499..501 in one
    # over-long sentence); the cut must move so it stays whole in one chunk.
    text = "星" * 499 + "小熊" + "月" * 300 + "。"
    override = PronunciationOverride(
        start=499, end=501, matched_text="小熊",
        reading_bopomofo="ㄒㄧㄠˇ ㄒㄩㄥˊ", source_text_sha256="0" * 64,
    )
    request = TTSRequest(
        text, provider=TTSProvider.AZURE, pronunciation_overrides=(override,)
    )
    chunks = split_tts_request(request)
    assert len(chunks) > 1
    assert chunks[0].end == 499  # cut moved before the override, not through it
    holders = [c for c in chunks if c.request.pronunciation_overrides]
    assert len(holders) == 1
    local = holders[0].request.pronunciation_overrides[0]
    assert (local.start, local.end) == (0, 2)
    assert holders[0].text[local.start:local.end] == "小熊"


def test_bedtime_narration_graph_front_back_eq_and_ending_fade():
    from app.audio.processor import AudioProcessor
    graph = AudioProcessor._bedtime_narration_graph(100.0, 6.0, 15.0, 121.0)
    assert "asplit=2" in graph
    # Correlated front/back: complementary linear gains summing to 1,
    # never equal-power cos/sin (+3 dB midpoint bump).
    assert "cos(" not in graph and "sin(" not in graph
    assert "1-(t-70.000)/5.000" in graph and "(t-70.000)/5.000" in graph
    assert "g=-3.5" in graph and "g=-2.5" in graph  # front B stronger, back A lighter
    assert "lt(t,88.000)" in graph  # last 12 s voice fade
    short = AudioProcessor._bedtime_narration_graph(0.5, 1.0, 2.5, 4.0)
    assert "asplit" not in short
