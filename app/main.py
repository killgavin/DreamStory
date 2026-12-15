"""DreamStory application entry point and packaged-runtime self-check."""

from __future__ import annotations

import argparse
import platform
import shutil
import struct
import sys


def self_check() -> int:
    """Check the offline desktop runtime without creating a Tk window."""
    failures: list[str] = []
    if sys.version_info[:2] != (3, 12):
        failures.append("Python 3.12 runtime is required")
    if platform.system() != "Windows" or struct.calcsize("P") != 8:
        failures.append("Windows x64 runtime is required")
    try:
        import tkinter

        tkinter.Tcl()
    except Exception:
        failures.append("Tkinter runtime is unavailable")
    if not shutil.which("ffmpeg"):
        failures.append("ffmpeg is not available on PATH")
    if not shutil.which("ffprobe"):
        failures.append("ffprobe is not available on PATH")
    try:
        from app.story.prompts import load_prompt

        load_prompt("story_v1.txt")
        load_prompt("story_v2.txt")
        load_prompt("story_v3.txt")
        load_prompt("review_v1.txt")
        load_prompt("polish_v1.txt")
        load_prompt("idiom_story_v1.txt")
        load_prompt("idiom_story_v2.txt")
        load_prompt("idiom_bedtime_story_v1.txt")
        load_prompt("idiom_review_v1.txt")
        load_prompt("idiom_research_v1.txt")
        load_prompt("story_plan_v1.txt")
        load_prompt("story_writing_v1.txt")
        load_prompt("story_structure_review_v1.txt")
    except Exception:
        failures.append("packaged prompt resources are unavailable")
    if failures:
        if sys.stderr is not None:
            for failure in failures:
                print(f"SELF_CHECK_FAILED: {failure}", file=sys.stderr)
        return 2
    if sys.stdout is not None:
        print("SELF_CHECK_OK: Windows x64, Python 3.12, Tkinter, prompts, FFmpeg and ffprobe")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="DreamStory")
    parser.add_argument("--self-check", action="store_true", help="check packaged offline runtime and exit")
    options = parser.parse_args(argv)
    if options.self_check:
        return self_check()
    from app.gui.main_window import launch

    launch()
    return 0
