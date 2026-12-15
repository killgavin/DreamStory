"""Offline coverage for local background-music synthesis and settings."""

from __future__ import annotations

import wave
from pathlib import Path

from app.audio.bgm import (
    ALPHA_TREMOLO_DEPTH,
    ALPHA_TREMOLO_HZ,
    BGM_VERSION,
    CHORD_SECONDS,
    TEMPO_BPM,
    alpha_tremolo_gain,
    synthesize_bgm_wav,
)
from app.audio.processor import BGM_LEVEL_DB, BGM_VOLUME, bgm_volume_for_db
from app.config.settings import AppSettings, AudioSettings, SettingsError
from app.models import JobManifest


def test_bgm_synthesis_is_deterministic_and_valid_wav(tmp_path: Path) -> None:
    first = synthesize_bgm_wav(tmp_path / "a.wav", 5.0, seed="job-1")
    second = synthesize_bgm_wav(tmp_path / "b.wav", 5.0, seed="job-1")
    other = synthesize_bgm_wav(tmp_path / "c.wav", 5.0, seed="job-2")
    assert first.read_bytes() == second.read_bytes()
    assert first.read_bytes() != other.read_bytes()
    with wave.open(str(first), "rb") as audio:
        assert audio.getnchannels() == 1
        assert audio.getframerate() == 44_100
        assert audio.getsampwidth() == 2
        assert abs(audio.getnframes() / 44_100 - 5.0) < 0.01
    assert BGM_VERSION


def test_background_music_setting_defaults_on_and_roundtrips() -> None:
    assert AudioSettings().background_music_enabled is True
    assert AudioSettings().background_music_volume_db == -12.0
    settings = AppSettings.from_dict({"schema_version": 2, "audio": {"background_music_enabled": False}})
    assert settings.audio.background_music_enabled is False
    assert settings.audio.background_music_volume_db == -12.0
    legacy = AppSettings.from_dict({"schema_version": 2, "audio": {}})
    assert legacy.audio.background_music_enabled is True
    assert legacy.audio.background_music_volume_db == -12.0
    custom = AppSettings.from_dict(
        {"schema_version": 2, "audio": {"background_music_volume_db": -9}}
    )
    assert custom.audio.background_music_volume_db == -9.0
    restored = AppSettings.from_dict(custom.to_dict())
    assert restored.audio.background_music_volume_db == -9.0


def test_background_music_volume_validation() -> None:
    import pytest

    for invalid in (-25, -5, "loud", True, None):
        with pytest.raises(SettingsError):
            AudioSettings(background_music_volume_db=invalid)  # type: ignore[arg-type]
    assert AudioSettings(background_music_volume_db=-24).background_music_volume_db == -24.0
    assert AudioSettings(background_music_volume_db=-6).background_music_volume_db == -6.0


def test_manifest_background_music_fields_legacy_compat() -> None:
    manifest = JobManifest(
        background_music_enabled=True,
        background_music_version=BGM_VERSION,
        background_music_volume_db=-9,
    )
    restored = JobManifest.from_dict(manifest.to_dict())
    assert restored.background_music_enabled is True
    assert restored.background_music_version == BGM_VERSION
    assert restored.background_music_volume_db == -9.0
    legacy = manifest.to_dict()
    legacy.pop("background_music_enabled")
    legacy.pop("background_music_version")
    legacy.pop("background_music_volume_db")
    restored_legacy = JobManifest.from_dict(legacy)
    assert restored_legacy.background_music_enabled is None
    assert restored_legacy.background_music_volume_db is None


def test_alpha_style_parameters_are_slow_and_shallow() -> None:
    assert BGM_VERSION == "local-bgm-alpha-v1"
    assert 8.0 <= ALPHA_TREMOLO_HZ <= 12.0
    assert 0 < ALPHA_TREMOLO_DEPTH <= 0.10
    assert TEMPO_BPM <= 50
    assert CHORD_SECONDS >= 4.0
    gains = [alpha_tremolo_gain(t / 1000) for t in range(1000)]
    assert max(gains) <= 1.0
    assert min(gains) >= 1.0 - ALPHA_TREMOLO_DEPTH - 1e-9
    # One full modulation period is 1/Hz seconds: gain repeats there.
    period = 1.0 / ALPHA_TREMOLO_HZ
    assert abs(alpha_tremolo_gain(0.013) - alpha_tremolo_gain(0.013 + period)) < 1e-9


def test_bgm_mix_level_defaults_to_minus_12_db() -> None:
    import math

    assert BGM_LEVEL_DB == -12.0
    assert abs(20 * math.log10(BGM_VOLUME) - BGM_LEVEL_DB) < 0.1
    for level_db in (-24.0, -18.0, -15.0, -12.0, -9.0, -6.0):
        assert abs(20 * math.log10(bgm_volume_for_db(level_db)) - level_db) < 1e-9
    # Louder setting means a larger linear factor.
    assert bgm_volume_for_db(-6) > bgm_volume_for_db(-12) > bgm_volume_for_db(-24)


def test_bgm_volume_for_db_rejects_out_of_range() -> None:
    import pytest

    for invalid in (-25, -5, "loud", True, None):
        with pytest.raises(ValueError):
            bgm_volume_for_db(invalid)  # type: ignore[arg-type]
