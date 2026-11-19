"""Prompt loading helpers for packaged, versioned story prompts."""

from pathlib import Path


PROMPT_VERSION = "v2"
_PROMPT_ROOT = Path(__file__).resolve().parents[2] / "prompts"


def load_prompt(name: str) -> str:
    """Read only known prompt files from the repository prompt directory."""
    if name not in {
        "story_v1.txt",
        "story_v2.txt",
        "review_v1.txt",
        "polish_v1.txt",
        "pronunciation_review_v1.txt",
    }:
        raise ValueError("unknown prompt version")
    text = (_PROMPT_ROOT / name).read_text(encoding="utf-8").strip()
    if not text:
        raise ValueError("prompt must not be empty")
    return text
