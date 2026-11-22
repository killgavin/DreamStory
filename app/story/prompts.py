"""Prompt loading helpers for packaged, versioned story prompts."""

from pathlib import Path


PROMPT_VERSION = "v2"
_PROMPT_ROOT = Path(__file__).resolve().parents[2] / "prompts"
_PROMPT_FILES = frozenset({
    "story_v1.txt",
    "story_v2.txt",
    "review_v1.txt",
    "polish_v1.txt",
    "pronunciation_review_v1.txt",
    "idiom_story_v1.txt",
    "idiom_review_v1.txt",
    "idiom_research_v1.txt",
})


def load_prompt(name: str) -> str:
    """Read only known prompt files from the repository prompt directory."""
    if name not in _PROMPT_FILES:
        raise ValueError("unknown prompt version")
    text = (_PROMPT_ROOT / name).read_text(encoding="utf-8").strip()
    if not text:
        raise ValueError("prompt must not be empty")
    return text
