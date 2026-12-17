"""Canonical story-text format contract (paragraph segments, versioned join).

Core logic: one segment is one natural paragraph and never contains a
newline.  Format v1 (legacy manifests without ``text_format_version``)
concatenates segments with no separator, exactly as before, so existing
pronunciation offsets and cache hashes keep their meaning.  Format v2
(new output) joins paragraphs with a blank line.  Every consumer that
needs the full text -- editor, TTS snapshot, pronunciation offsets,
cache/storyboard hashes, BGM keyword scan -- must go through
:func:`canonical_story_text` with the manifest's version instead of
joining segments itself.

Key risk: silently changing the join for old stories would shift every
stored pronunciation offset after the first segment; the version split
exists to make that impossible.
"""

from __future__ import annotations

import re
from dataclasses import replace

from app.models import StoryResult, StorySegment

TEXT_FORMAT_VERSION_LEGACY = 1
TEXT_FORMAT_VERSION_CURRENT = 2
SUPPORTED_TEXT_FORMAT_VERSIONS = (TEXT_FORMAT_VERSION_LEGACY, TEXT_FORMAT_VERSION_CURRENT)

# Any run of newlines (with optional surrounding spaces/tabs) is a
# paragraph boundary inside model output.  A single newline is treated
# the same as a blank line: in narration text a line break only ever
# marks a paragraph/dialogue break, and splitting there preserves the
# author's intent better than gluing sentences together with a space.
_PARAGRAPH_BREAK = re.compile(r"[ \t]*\n(?:[ \t]*\n)+[ \t]*|[ \t]*\n[ \t]*")


def canonical_story_text(story: StoryResult, text_format_version: int = TEXT_FORMAT_VERSION_LEGACY) -> str:
    """Return the one canonical full text for ``story`` under its format."""
    if text_format_version == TEXT_FORMAT_VERSION_CURRENT:
        return "\n\n".join(segment.text for segment in story.segments)
    if text_format_version == TEXT_FORMAT_VERSION_LEGACY:
        return "".join(segment.text for segment in story.segments)
    raise ValueError(f"unsupported text_format_version: {text_format_version!r}")


def segment_text_ranges(
    story: StoryResult, text_format_version: int = TEXT_FORMAT_VERSION_LEGACY
) -> tuple[tuple[int, int], ...]:
    """Map each segment to its [start, end) range in the canonical text."""
    separator = 2 if text_format_version == TEXT_FORMAT_VERSION_CURRENT else 0
    if text_format_version not in SUPPORTED_TEXT_FORMAT_VERSIONS:
        raise ValueError(f"unsupported text_format_version: {text_format_version!r}")
    ranges: list[tuple[int, int]] = []
    cursor = 0
    for position, segment in enumerate(story.segments):
        if position:
            cursor += separator
        ranges.append((cursor, cursor + len(segment.text)))
        cursor += len(segment.text)
    return tuple(ranges)


def split_paragraphs(text: str) -> tuple[str, ...]:
    """Split raw text into trimmed paragraphs on any newline run."""
    unified = text.replace("\r\n", "\n").replace("\r", "\n")
    return tuple(part.strip() for part in _PARAGRAPH_BREAK.split(unified) if part.strip())


def normalize_story(story: StoryResult) -> StoryResult:
    """Return ``story`` with one newline-free paragraph per segment.

    Idempotent: normalizing an already-normalized story returns an equal
    story.  Split pieces inherit the source segment's phase;
    ``estimated_sec`` is redistributed by character share so phase
    duration ratios survive the split.  Blank segments are dropped; if
    that would erase a phase entirely the original story is returned
    unchanged for the caller's phase validation to reject, rather than
    silently inventing replacement text.
    """
    segments: list[StorySegment] = []
    for segment in story.segments:
        pieces = split_paragraphs(segment.text)
        if not pieces:
            continue
        total_chars = sum(len(piece) for piece in pieces)
        for piece in pieces:
            estimated = None
            if segment.estimated_sec is not None:
                estimated = segment.estimated_sec * len(piece) / total_chars
            segments.append(
                StorySegment(
                    index=len(segments),
                    text=piece,
                    phase=segment.phase,
                    estimated_sec=estimated,
                )
            )
    if not segments:
        return story
    phases_before = {segment.phase for segment in story.segments if segment.phase is not None}
    phases_after = {segment.phase for segment in segments if segment.phase is not None}
    if phases_before and phases_after != phases_before:
        return story
    if tuple(segments) == story.segments:
        return story
    return replace(story, segments=tuple(segments))


def story_from_editor_text(story: StoryResult, editable_text: str) -> StoryResult:
    """Build a v2 story from editor text, one paragraph per segment.

    Edited drafts lose the generated phase split (existing behaviour);
    paragraph breaks the user typed become segment boundaries and the
    canonical v2 text re-joins them with exactly one blank line.
    """
    pieces = split_paragraphs(editable_text)
    if not pieces:
        raise ValueError("draft text cannot be empty")
    return StoryResult(
        title=story.title,
        language=story.language,
        segments=tuple(StorySegment(index=index, text=piece) for index, piece in enumerate(pieces)),
        metadata=story.metadata,
    )
