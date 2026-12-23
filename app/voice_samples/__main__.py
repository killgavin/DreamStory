"""Standalone entry point: python -m app.voice_samples"""

from __future__ import annotations

import tkinter as tk

from app.voice_samples.dialog import VoiceSampleDialog


def main() -> None:
    root = tk.Tk()
    root.withdraw()
    dialog = VoiceSampleDialog(root)
    dialog.window.protocol("WM_DELETE_WINDOW", root.destroy)
    root.mainloop()


if __name__ == "__main__":
    main()
