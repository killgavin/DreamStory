"""Voice catalogue for the sample-listening tool (no GUI, no app imports).

Three sections: Gemini prebuilt voices, Azure Taiwan (zh-TW) voices, and
Azure multilingual voices speaking zh-TW (Taiwan accent). Sample WAV files
live under ``assets/<provider>/`` next to this module, named after the
voice id (``:`` becomes ``_``); a missing file simply disables playback.
"""

from __future__ import annotations

from dataclasses import dataclass

SAMPLE_TEXT = "夜裡的風輕輕吹過窗邊，小風箏看著月亮，慢慢閉上眼睛，準備聽一個溫柔的故事。"


@dataclass(frozen=True)
class VoiceSample:
    provider: str  # "gemini" or "azure" (sample folder / selection routing)
    voice_id: str
    display_name: str
    description: str


@dataclass(frozen=True)
class VoiceSection:
    key: str
    title: str
    voices: tuple[VoiceSample, ...]


#: Official Gemini prebuilt voices with the official one-word description
#: and a Traditional Chinese gloss (checked 2026-12-23, 30 voices).
GEMINI_VOICE_DESCRIPTIONS: dict[str, tuple[str, str]] = {
    "Achernar": ("Soft", "柔和"),
    "Achird": ("Friendly", "友善"),
    "Algenib": ("Gravelly", "沙啞"),
    "Algieba": ("Smooth", "滑順"),
    "Alnilam": ("Firm", "堅定"),
    "Aoede": ("Breezy", "輕快"),
    "Autonoe": ("Bright", "明亮"),
    "Callirrhoe": ("Easy-going", "隨和"),
    "Charon": ("Informative", "資訊型"),
    "Despina": ("Smooth", "滑順"),
    "Enceladus": ("Breathy", "氣聲"),
    "Erinome": ("Clear", "清晰"),
    "Fenrir": ("Excitable", "興奮"),
    "Gacrux": ("Mature", "成熟"),
    "Iapetus": ("Clear", "清晰"),
    "Kore": ("Firm", "堅定"),
    "Laomedeia": ("Upbeat", "歡快"),
    "Leda": ("Youthful", "年輕"),
    "Orus": ("Firm", "堅定"),
    "Puck": ("Upbeat", "歡快"),
    "Pulcherrima": ("Forward", "直接"),
    "Rasalgethi": ("Informative", "資訊型"),
    "Sadachbia": ("Lively", "活潑"),
    "Sadaltager": ("Knowledgeable", "博學"),
    "Schedar": ("Even", "平穩"),
    "Sulafat": ("Warm", "溫暖"),
    "Umbriel": ("Easy-going", "隨和"),
    "Vindemiatrix": ("Gentle", "溫柔"),
    "Zephyr": ("Bright", "明亮"),
    "Zubenelgenubi": ("Casual", "隨性"),
}

GEMINI_VOICES: tuple[str, ...] = tuple(GEMINI_VOICE_DESCRIPTIONS)

#: Azure publishes gender/locale rather than Gemini-style adjectives.
AZURE_TAIWAN_VOICES: tuple[tuple[str, str, str], ...] = (
    ("zh-TW-HsiaoChenNeural", "HsiaoChen 曉臻", "女聲，臺灣華語"),
    ("zh-TW-HsiaoYuNeural", "HsiaoYu 曉雨", "女聲，臺灣華語"),
    ("zh-TW-YunJheNeural", "YunJhe 雲哲", "男聲，臺灣華語"),
)

#: Azure multilingual voices; synthesis wraps text in
#: <lang xml:lang="zh-TW"> so they speak with a Taiwan accent
#: (see build_azure_ssml). Mainland-accent zh-CN voices were removed
#: 2026-12-23 at the user's request.
AZURE_MULTILINGUAL_VOICES: tuple[tuple[str, str, str], ...] = (
    ("en-US-AvaMultilingualNeural", "Ava", "女聲，多語臺灣腔"),
    ("en-US-AndrewMultilingualNeural", "Andrew", "男聲，多語臺灣腔"),
    ("en-US-EmmaMultilingualNeural", "Emma", "女聲，多語臺灣腔"),
    ("en-US-BrianMultilingualNeural", "Brian", "男聲，多語臺灣腔"),
)

#: zh-CN voices removed 2026-12-23; stored settings referencing them
#: fall back to a Taiwan voice instead of synthesizing mainland accent.
REMOVED_AZURE_VOICE_IDS: frozenset[str] = frozenset({
    "zh-CN-XiaoxiaoNeural",
    "zh-CN-XiaohanNeural",
    "zh-CN-XiaoyiNeural",
    "zh-CN-YunxiNeural",
})

#: Backwards-compatible flat Azure list (Taiwan first, then candidates).
AZURE_SAMPLE_VOICES: tuple[tuple[str, str, str], ...] = (
    AZURE_TAIWAN_VOICES + AZURE_MULTILINGUAL_VOICES
)


def voice_sections() -> tuple[VoiceSection, ...]:
    return (
        VoiceSection(
            key="gemini",
            title="Gemini 預建聲線（30）",
            voices=tuple(
                VoiceSample(
                    provider="gemini",
                    voice_id=voice,
                    display_name=voice,
                    description="{}（{}）".format(*GEMINI_VOICE_DESCRIPTIONS[voice]),
                )
                for voice in GEMINI_VOICES
            ),
        ),
        VoiceSection(
            key="azure-tw",
            title="Azure 臺灣華語（zh-TW，3）",
            voices=tuple(
                VoiceSample("azure", voice_id, name, description)
                for voice_id, name, description in AZURE_TAIWAN_VOICES
            ),
        ),
        VoiceSection(
            key="azure-multilingual",
            title="Azure 多語聲線（臺灣腔，4）",
            voices=tuple(
                VoiceSample("azure", voice_id, name, description)
                for voice_id, name, description in AZURE_MULTILINGUAL_VOICES
            ),
        ),
    )
