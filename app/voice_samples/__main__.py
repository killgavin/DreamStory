"""Standalone entry point: python -m app.voice_samples"""

from __future__ import annotations

import tkinter as tk

from app.voice_samples.dialog import VoiceSampleDialog


def main() -> None:
    root = tk.Tk()
    root.withdraw()
    # Standalone: not transient to the withdrawn root (that left the
    # window unmapped), and closing the dialog ends the process.
    VoiceSampleDialog(root, standalone=True, on_close=root.destroy)
    root.mainloop()


if __name__ == "__main__":
    main()
