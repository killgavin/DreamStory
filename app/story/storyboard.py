"""Deterministic, offline storyboard (分鏡腳本) derivation from a finished story.

Purpose
    Turn one finished :class:`~app.models.StoryResult` into an animation
    storyboard whose shots cite the exact narration text they illustrate. The
    board is the bridge between the written story and a future image/video
    stage, and is deliberately produced without any LLM, randomness or clock.

Core logic
    - The narration text is the concatenation of every segment text, in order.
    - That text is cut into contiguous slices at Chinese/English sentence
      punctuation (``。！？!?；;`` and newlines) inside a window around
      ``chars_per_shot``; a sentence longer than the window is hard-cut at the
      limit. No character is dropped or duplicated, so
      ``"".join(shot.story_text for shot in shots)`` reproduces the story
      exactly, and that is what ``validate_storyboard`` re-checks.
    - ``visual`` / ``action`` / ``sound_effect`` are derived from that same
      slice through fixed keyword tables, never from free generation.

Key risk
    A storyboard is bound to exactly one story version through
    ``story_snapshot_sha256`` (SHA-256 of the concatenated narration text, the
    same value :class:`~app.models.JobManifest` binds to). As soon as the story
    is edited the board is stale and must be regenerated -- silently reusing it
    would let a stale shot list contradict the narration. Because the shots are
    only descriptions, they must never add characters or events that are not in
    the original text, and only the pure narration text is ever sent to TTS;
    ``storyboard_to_markdown`` exists for humans and never feeds the speech
    pipeline.

Pacing (``STORYBOARD_VERSION``)
    ``v2`` marks boards whose ``estimated_sec`` comes from the unified pacing
    policy (a provisional 250 chars/minute fallback for new work). ``v1`` boards
    were timed at 250 chars/minute through a hardcoded constant, so they stay
    valid because validity depends only on the story SHA-256, contiguous
    sequences and exact text concatenation -- never on the version string.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

from app.imports.text_source import sha256_text
from app.models import Storyboard, StoryboardShot, StoryResult
from app.tts.duration import NEW_WORK_PACING_POLICY, PacingPolicy

#: Board versions record which pacing baseline timed the board, because a
#: version string that lied about its baseline would mislead any later
#: re-timing migration. New boards are ``v2:<pacing policy version>``, e.g.
#: ``v2:pacing-v2`` (unified 250 fallback) or ``v2:pacing-v1`` (legacy 180).
#: Historical ``v1`` boards were timed at 250 through a hardcoded constant and
#: remain readable. Validity is still decided only by the story SHA-256,
#: contiguous sequences and exact text concatenation — never by the version.
STORYBOARD_VERSION = "v2"

# Advisory pacing only: at the new-work pacing baseline a single shot of ~8
# seconds holds roughly one long sentence. The public default of
# ``chars_per_shot=120`` intentionally groups several sentences per shot for
# animation purposes; UI or future pacing code may combine this constant with
# chars_per_shot freely.
SHOT_TARGET_SECONDS = 8.0

_VISUAL_SNIPPET_CHARS = 24
_ACTION_EXCERPT_CHARS = 60
_MAX_SOUND_EFFECTS = 3
_DEFAULT_SOUND_EFFECT = "環境底噪"

_BOUNDARY_CHARS = frozenset("。！？!?；;\n")

# Ordered tables: the first match wins, so output is fully deterministic.
_SOUND_EFFECT_KEYWORDS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("雨",), "雨聲"),
    (("風",), "風聲"),
    (("溪", "河", "水"), "流水聲"),
    (("鳥",), "鳥鳴"),
    (("腳步",), "腳步聲"),
    (("門",), "木門聲"),
    (("燈",), "燈火輕響"),
    (("雷",), "遠雷"),
)

_ATMOSPHERE_KEYWORDS: tuple[tuple[str, str], ...] = (
    ("夜", "夜色"),
    ("月", "月光"),
    ("雨", "雨意"),
    ("霧", "霧氣"),
    ("雪", "寒意"),
    ("風", "風動"),
    ("火", "火光"),
    ("燈", "微光"),
    ("森林", "林間"),
    ("海", "海濱"),
    ("山", "山野"),
)


class StoryboardError(ValueError):
    """Raised when a storyboard cannot be produced from, or no longer matches, a story."""

    code = "STORYBOARD_INVALID"


def story_snapshot_sha256(story: StoryResult, text_format_version: int = 1) -> str:
    """Return the SHA-256 of the concatenated narration text (UTF-8).

    Core logic: hash exactly what the TTS pipeline speaks, in segment order, so
    the digest changes whenever any spoken character changes.
    Key risk: hashing anything else (title, metadata, shot descriptions) would
    let an edited story keep a "valid" board.
    """
    return sha256_text(_story_text(story, text_format_version))


def generate_storyboard(
    story: StoryResult,
    *,
    chars_per_shot: int = 120,
    rate: float = 1.0,
    prompt_version: str | None = None,
    story_kind: str = "original",
    policy: PacingPolicy | None = None,
    text_format_version: int = 1,
) -> Storyboard:
    """Build the deterministic storyboard for ``story``.

    Core logic: split the narration text into contiguous sentence-aware slices,
    then attach the fixed keyword tables for visual/action/sound and the
    speech-duration estimate for each slice from one pacing policy.
    Key risk: the produced board is only valid for this exact story text; any
    later edit requires regenerating it, and shots must only restate the
    original text rather than invent new characters or events. Timing is
    advisory, so an unknown ``prompt_version`` only affects estimates.
    """
    window = _validated_chars_per_shot(chars_per_shot)
    pace = _validated_rate(rate)
    pacing = _resolve_pacing_policy(policy, prompt_version, story_kind)

    text = _story_text(story, text_format_version)
    if not text:
        raise StoryboardError("故事沒有可用的朗讀文字，無法產生分鏡")

    slices = _split_shots(text, window)
    if not slices:
        raise StoryboardError("故事沒有可用的朗讀文字，無法產生分鏡")

    names = _metadata_characters(story)
    shots = tuple(
        StoryboardShot(
            shot_id=f"shot-{sequence:03d}",
            sequence=sequence,
            story_text=chunk,
            visual=_visual_for(chunk),
            characters=_shot_characters(chunk, names),
            action=_action_for(chunk),
            sound_effect=_sound_effect_for(chunk),
            estimated_sec=_estimated_seconds(chunk, pace, pacing),
        )
        for sequence, chunk in enumerate(slices)
    )

    if "".join(shot.story_text for shot in shots) != text:
        raise AssertionError("storyboard splitter did not preserve the story text")

    return Storyboard(
        story_sha256=story_snapshot_sha256(story, text_format_version),
        shots=shots,
        # Report the baseline that actually timed these shots, so a legacy
        # 180-timed board can never claim the new 250 fallback.
        storyboard_version=f"{STORYBOARD_VERSION}:{pacing.version}",
    )


def validate_storyboard(story: StoryResult, storyboard: Storyboard, text_format_version: int = 1) -> None:
    """Raise :class:`StoryboardError` unless ``storyboard`` still matches ``story``.

    Core logic: the board is current only when its snapshot hash, contiguous
    sequences, exact text concatenation, non-empty descriptions and character
    names all agree with the story.
    Key risk: skipping this check silently ships shots that describe text the
    narration no longer contains, or characters the source never introduced.
    """
    if not isinstance(storyboard, Storyboard):
        raise StoryboardError("沒有可驗證的分鏡")

    expected_sha = story_snapshot_sha256(story, text_format_version)
    if storyboard.story_sha256 != expected_sha:
        raise StoryboardError("分鏡綁定的故事版本與目前故事不同，請重新產生分鏡")

    shots = tuple(storyboard.shots)
    sequences = [shot.sequence for shot in shots]
    if sequences != list(range(len(shots))):
        raise StoryboardError("分鏡鏡頭順序必須從 0 開始連續編號")

    story_text = _story_text(story, text_format_version)
    if "".join(shot.story_text for shot in shots) != story_text:
        raise StoryboardError("分鏡文字與故事原文不一致（有文字被改寫、遺漏或重複）")

    for shot in shots:
        if not shot.story_text.strip() or not shot.visual.strip():
            raise StoryboardError(f"{shot.shot_id} 缺少故事文字或畫面描述")

    allowed = set(_metadata_characters(story))
    for shot in shots:
        unknown = [name for name in shot.characters if name not in allowed]
        if unknown:
            raise StoryboardError(
                f"{shot.shot_id} 出現故事人物清單以外的人物：{'、'.join(unknown)}"
            )


def storyboard_is_current(story: StoryResult, storyboard: Storyboard | None, text_format_version: int = 1) -> bool:
    """Return whether ``storyboard`` is still valid for ``story``.

    Core logic: a thin boolean wrapper around :func:`validate_storyboard` so the
    GUI can ask "is the storyboard stale?" without handling exceptions.
    Key risk: treating a missing board as current would let an edited story
    export shots that no longer match the narration.
    """
    if not isinstance(storyboard, Storyboard):
        return False
    try:
        validate_storyboard(story, storyboard, text_format_version)
    except StoryboardError:
        return False
    return True


def storyboard_to_markdown(storyboard: Storyboard, *, title: str) -> str:
    """Render ``storyboard`` as a human-editable Markdown script.

    Core logic: one section per shot listing ID, order, the story text it cites,
    the visual, characters, action, suggested sound and estimated seconds, all
    with ``\\n`` newlines and a single trailing newline.
    Key risk: this document is for humans only. It must never be read back as
    narration (it would add non-story text to the audio), so no URLs, sources or
    narration hints are included.
    """
    if not isinstance(title, str) or not title.strip():
        raise StoryboardError("分鏡腳本需要標題")

    lines: list[str] = [
        f"# 分鏡腳本：{_single_line(title)}",
        "",
        f"- 分鏡版本：{storyboard.storyboard_version}",
        f"- 故事版本（SHA-256 前 12 碼）：{storyboard.story_sha256[:12]}",
        f"- 鏡頭數：{len(storyboard.shots)}",
        "",
        "> 本文件只描述畫面與音效，朗讀一律使用故事原文；故事一經修改，此分鏡即失效，需重新產生。",
        "",
    ]

    for shot in storyboard.shots:
        lines.append(f"## {shot.shot_id}")
        lines.append("")
        lines.append(f"- 順序：{shot.sequence + 1}")
        lines.append("- 對應故事文字：")
        text_lines = shot.story_text.rstrip("\n").split("\n")
        lines.extend(f"  {line}" if line else "  " for line in text_lines)
        lines.append(f"- 畫面描述：{_single_line(shot.visual)}")
        lines.append(
            f"- 人物：{'、'.join(shot.characters)}" if shot.characters else "- 人物：（無）"
        )
        lines.append(f"- 動作：{_single_line(shot.action)}")
        lines.append(f"- 建議音效：{_single_line(shot.sound_effect)}")
        lines.append(f"- 預估時間(秒)：{shot.estimated_sec:.1f}")
        lines.append("")

    return "\n".join(lines).rstrip("\n") + "\n"


def _resolve_pacing_policy(
    policy: PacingPolicy | None,
    prompt_version: str | None,
    story_kind: str = "original",
) -> PacingPolicy:
    """Return the pacing policy for one board.

    Core logic: an explicit ``policy`` wins, an explicit ``prompt_version`` is
    resolved through the shared mapping, and the default is the new-work policy
    so freshly generated boards use the unified 250 fallback.
    Key risk: mixing two baselines in one board would make shot timings
    incomparable, so exactly one policy is chosen here.
    """
    if policy is not None:
        if not isinstance(policy, PacingPolicy):
            raise StoryboardError("policy 必須是 PacingPolicy")
        return policy
    if prompt_version is not None:
        if not isinstance(prompt_version, str) or not prompt_version.strip():
            raise StoryboardError("prompt_version 必須是非空字串")
        from app.tts.duration import pacing_policy_for_prompt_version

        return pacing_policy_for_prompt_version(prompt_version, story_kind=story_kind)
    return NEW_WORK_PACING_POLICY


def _story_text(story: StoryResult, text_format_version: int = 1) -> str:
    from app.story.text_format import canonical_story_text

    return canonical_story_text(story, text_format_version)


def _single_line(text: str) -> str:
    return " ".join(text.split())


def _validated_chars_per_shot(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise StoryboardError("chars_per_shot 必須是正整數")
    return value


def _validated_rate(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise StoryboardError("rate 必須是數字")
    if not math.isfinite(value) or value <= 0:
        raise StoryboardError("rate 必須大於 0")
    return float(value)


def _split_shots(text: str, chars_per_shot: int) -> tuple[str, ...]:
    """Cut ``text`` into contiguous slices without losing a single character."""
    if not text:
        return ()

    total = len(text)
    slices: list[str] = []
    start = 0
    while start < total:
        hard_end = min(start + chars_per_shot, total)
        end = hard_end
        if hard_end < total:
            window_start = start + max(1, chars_per_shot // 2)
            for position in range(hard_end - 1, window_start - 1, -1):
                if text[position] in _BOUNDARY_CHARS:
                    end = position + 1
                    break
        # Never emit a whitespace-only shot (the model contract rejects it).
        # Extending the slice forward, or appending a whitespace-only tail to
        # the previous shot, keeps the concatenation lossless.
        while end < total and not text[start:end].strip():
            end += 1
        chunk = text[start:end]
        if not chunk.strip():
            if not slices:
                raise StoryboardError("故事朗讀文字不可只含空白")
            slices[-1] += chunk
            break
        slices.append(chunk)
        start = end
    return tuple(slices)


def _metadata_characters(story: StoryResult) -> tuple[str, ...]:
    metadata = story.metadata
    if not isinstance(metadata, Mapping):
        return ()
    raw = metadata.get("characters")
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return ()
    names: list[str] = []
    for item in raw:
        if isinstance(item, str) and item.strip() and item not in names:
            names.append(item)
    return tuple(names)


def _shot_characters(story_text: str, names: tuple[str, ...]) -> tuple[str, ...]:
    """Return metadata names that literally appear, in order of appearance.

    Core logic: filter the story's declared names by literal presence in this
    shot, then sort by first occurrence so the shot reads in story order.
    Key risk: sorting by the metadata list instead would silently impose an
    arbitrary authoring order; inventing names is never allowed, so a name that
    is absent from the shot text is dropped rather than guessed.
    """
    positions = [(story_text.find(name), index, name) for index, name in enumerate(names)]
    found = sorted(item for item in positions if item[0] >= 0)
    return tuple(name for _, _, name in found)


def _atmosphere(text: str) -> str:
    for keyword, label in _ATMOSPHERE_KEYWORDS:
        if keyword in text:
            return label
    return ""


def _visual_for(story_text: str) -> str:
    flat = _single_line(story_text)
    snippet = flat[:_VISUAL_SNIPPET_CHARS]
    if len(flat) > _VISUAL_SNIPPET_CHARS:
        snippet += "…"
    atmosphere = _atmosphere(flat)
    suffix = f"；氛圍：{atmosphere}" if atmosphere else ""
    return f"畫面：{snippet}（依故事文字延伸的場景構圖{suffix}）"


def _action_for(story_text: str) -> str:
    flat = _single_line(story_text)
    if len(flat) > _ACTION_EXCERPT_CHARS:
        excerpt = flat[: _ACTION_EXCERPT_CHARS - 1].rstrip() + "…"
    else:
        excerpt = flat
    return f"動作：{excerpt}"


def _sound_effect_for(story_text: str) -> str:
    """Map fixed keywords in ``story_text`` onto at most three sound labels."""
    effects = [
        label
        for keywords, label in _SOUND_EFFECT_KEYWORDS
        if any(keyword in story_text for keyword in keywords)
    ]
    if not effects:
        return _DEFAULT_SOUND_EFFECT
    return "、".join(effects[:_MAX_SOUND_EFFECTS])


def _estimated_seconds(story_text: str, rate: float, policy: PacingPolicy) -> float:
    """Estimate shot seconds through the shared policy; advisory, never a gate."""
    return max(1.0, round(policy.seconds_for(story_text, rate), 1))
