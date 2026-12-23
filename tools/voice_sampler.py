"""PyInstaller entry shim for the standalone voice sampler executable.

Build from the repository root (Windows):
    pyinstaller --onefile --windowed --name VoiceSampler ^
        --add-data "app/voice_samples/assets;app/voice_samples/assets" ^
        tools/voice_sampler.py
See app/voice_samples/README.md for details.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.voice_samples.__main__ import main

if __name__ == "__main__":
    main()
