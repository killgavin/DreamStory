"""Prompt loading helpers for packaged, versioned story prompts."""

from pathlib import Path

from app.tts.duration import NEW_WORK_PROMPT_VERSION

#: Prompt version that newly created stories resolve to. The idiom *research*
#: prompt version is owned separately by ``app.story.idiom_research``.
PROMPT_VERSION = NEW_WORK_PROMPT_VERSION
#: Bumped with the B3 idiom-bedtime policy (idiom usage in winding_down,
#: ending only settles). A new value gives new-work bedtime idiom drafts a
#: distinct cache identity so they never reuse a pre-B3 draft.
IDIOM_BEDTIME_PROMPT_VERSION = "idiom-bedtime-v2"
#: Polish prompt identity for the story cache key.  Polish runs per
#: imported chunk (which may hold several paragraphs); v2 requires
#: preserving paragraph boundaries instead of collapsing to one
#: paragraph, and v3 adds the listening-narrative / minimal-edit rules.
#: Bumping this keeps older polished drafts out of cache.
POLISH_PROMPT_VERSION = "polish-v3"
#: Base story-cache processor identity, shared by every processing mode.
#: Prompt/policy changes append a mode-scoped suffix (below) instead of
#: bumping this base, so unrelated modes keep hitting their cached drafts.
STORY_PROCESSOR_VERSION = "story-validation-v1"


def story_processor_version(
    processing_mode: str,
    *,
    pacing_policy_version: str | None = None,
    idiom_bedtime: bool = False,
) -> str:
    """Compose the story-cache processor identity for one request.

    The base is mode-independent and unchanged; only the mode whose
    prompt/policy actually changed carries a suffix (POLISH prompt,
    idiom-bedtime policy, non-legacy pacing), so a polish-prompt change
    invalidates polish drafts only, never GENERATE/DIRECT cache entries.
    """
    version = STORY_PROCESSOR_VERSION
    if pacing_policy_version is not None:
        version = f"{version}:{pacing_policy_version}"
    if idiom_bedtime:
        version = f"{version}:{IDIOM_BEDTIME_PROMPT_VERSION}"
    if processing_mode == "polish":
        version = f"{version}:{POLISH_PROMPT_VERSION}"
    return version


_PROMPT_ROOT = Path(__file__).resolve().parents[2] / "prompts"
_PROMPT_FILES = frozenset({
    "story_v1.txt",
    "story_v2.txt",
    "story_v3.txt",
    "review_v1.txt",
    "polish_v1.txt",
    "pronunciation_review_v1.txt",
    "prosody_v1.txt",
    "idiom_story_v1.txt",
    "idiom_story_v2.txt",
    "idiom_bedtime_story_v1.txt",
    "idiom_review_v1.txt",
    "idiom_research_v1.txt",
    "story_plan_v1.txt",
    "story_writing_v1.txt",
    "story_structure_review_v1.txt",
})


def load_prompt(name: str) -> str:
    """Read only known prompt files from the repository prompt directory."""
    if name not in _PROMPT_FILES:
        raise ValueError("unknown prompt version")
    text = (_PROMPT_ROOT / name).read_text(encoding="utf-8").strip()
    if not text:
        raise ValueError("prompt must not be empty")
    return text
