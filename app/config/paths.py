"""Windows per-user locations used by the application."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping


@dataclass(frozen=True)
class DreamStoryPaths:
    local_root: Path
    jobs_dir: Path
    story_cache_dir: Path
    tts_cache_dir: Path
    default_output_dir: Path

    @classmethod
    def from_environment(
        cls,
        environ: Mapping[str, str] | None = None,
        home: Path | None = None,
    ) -> DreamStoryPaths:
        values = os.environ if environ is None else environ
        user_home = Path(home) if home is not None else Path(values.get("USERPROFILE") or Path.home())
        local_app_data = values.get("LOCALAPPDATA")
        local_root = Path(local_app_data) / "DreamStory" if local_app_data else user_home / "AppData" / "Local" / "DreamStory"
        return cls(
            local_root=local_root,
            jobs_dir=local_root / "data" / "jobs",
            story_cache_dir=local_root / "data" / "cache" / "story",
            tts_cache_dir=local_root / "data" / "cache" / "tts",
            default_output_dir=user_home / "Music" / "DreamStory",
        )

    @property
    def settings_file(self) -> Path:
        return self.local_root / "settings.json"

    def output_dir(self, configured: str = "") -> Path:
        if not configured.strip():
            return self.default_output_dir
        expanded = os.path.expandvars(configured)
        return Path(expanded).expanduser()

