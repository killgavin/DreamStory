"""PyInstaller entry shim for the standalone DreamStory CLI executable.

Build from the repository root (Windows), console variant so prompts and
progress stay visible (the GUI DreamStory.spec stays windowed):

    pyinstaller --onefile --console --name DreamStoryCLI ^
        --add-data "prompts;prompts" ^
        --add-data "app/voice_samples/assets;app/voice_samples/assets" ^
        tools/dreamstory_cli.py

Day to day, ``python -m app.cli`` from the repository root is enough;
this shim only exists so a double-clickable/batch-friendly exe can be
built without touching the GUI packaging.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
