"""Canonical story-text format contract (paragraph segments, versioned join).

Core logic: one segment is one natural paragraph and never contains a
newline.  The version numbers name the *join rule*, not the story's age:
v1 concatenates segments with no separator (legacy manifests without
``text_format_version``, and re-segmented pronunciation-revision
children whose segment text already embeds the separators), exactly
as before, so existing pronunciation offsets and cache hashes keep
their meaning.  Format v2 (new output) joins paragraphs with a blank
line.  Never branch on ``version == 1`` to mean "old story".  Every consumer that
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

from app.models import StoryResult, StorySegment, join_story_segments

TEXT_FORMAT_VERSION_LEGACY = 1
TEXT_FORMAT_VERSION_CURRENT = 2
SUPPORTED_TEXT_FORMAT_VERSIONS = (TEXT_FORMAT_VERSION_LEGACY, TEXT_FORMAT_VERSION_CURRENT)

# Any run of newlines (with optional surrounding spaces/tabs) is a
# paragraph boundary inside model output.  A single newline is treated
# the same as a blank line: in narration text a line break only ever
# marks a paragraph/dialogue break, and splitting there preserves the
# author's intent better than gluing sentences together with a space.
_PARAGRAPH_BREAK = re.compile(r"[ \t]*\n(?:[ \t]*\n)+[ \t]*|[ \t]*\n[ \t]*")


def canonical_story_text(story: StoryResult, text_format_version: int) -> str:
    """Return the one canonical full text for ``story`` under its format.

    The version is required (no legacy default) so a caller that forgets
    it fails loudly instead of silently joining a v2 story as v1.
    """
    return join_story_segments(story.segments, text_format_version)


def segment_text_ranges(
    story: StoryResult, text_format_version: int
) -> tuple[tuple[int, int], ...]:
    """Map each segment to its [start, end) range in the canonical text."""
    if type(text_format_version) is not int or text_format_version not in SUPPORTED_TEXT_FORMAT_VERSIONS:
        raise ValueError(f"unsupported text_format_version: {text_format_version!r}")
    separator = 2 if text_format_version == TEXT_FORMAT_VERSION_CURRENT else 0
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
    ``estimated_sec`` is redistributed by character share only when a
    segment actually splits (unsplit segments keep their exact value).
    Blank segments are dropped.  If nothing survives, or dropping blanks
    would erase a phase entirely, raise ``ValueError``: callers must
    never persist the un-normalized story labelled as format v2.
    (StorySegment already rejects blank text, so these branches are a
    contract guard against pathological model output, not a normal path.)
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
                estimated = (
                    segment.estimated_sec
                    if len(pieces) == 1
                    else segment.estimated_sec * len(piece) / total_chars
                )
            segments.append(
                StorySegment(
                    index=len(segments),
                    text=piece,
                    phase=segment.phase,
                    estimated_sec=estimated,
                )
            )
    if not segments:
        raise ValueError("story text cannot be normalized: every segment is blank")
    phases_before = {segment.phase for segment in story.segments if segment.phase is not None}
    phases_after = {segment.phase for segment in segments if segment.phase is not None}
    if phases_before and phases_after != phases_before:
        raise ValueError(
            "story text cannot be normalized: a phase would be erased "
            f"({sorted(phase.value for phase in phases_before - phases_after)})"
        )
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
