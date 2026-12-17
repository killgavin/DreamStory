"""Offline coverage for local background-music synthesis and settings."""

from __future__ import annotations

import wave
from pathlib import Path

from app.audio.bgm import (
    ALPHA_TREMOLO_DEPTH,
    ALPHA_TREMOLO_HZ,
    BGM_VERSION,
    CHORD_SECONDS,
    PHASE_RHYTHM_DEPTH,
    PHASE_RHYTHM_HZ,
    TEMPO_BPM,
    alpha_tremolo_gain,
    cue_from_text,
    normalize_phase_fractions,
    phase_music_params,
    resolve_music_cue,
    rhythm_at,
    synthesize_bgm_wav,
)
from app.audio.processor import BGM_LEVEL_DB, BGM_VOLUME, bgm_volume_for_db
from app.config.settings import AppSettings, AudioSettings, SettingsError
from app.models import JobManifest, MusicCue, MusicMood, MusicTexture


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
    assert AudioSettings().background_music_volume_db == -15.0
    settings = AppSettings.from_dict({"schema_version": 2, "audio": {"background_music_enabled": False}})
    assert settings.audio.background_music_enabled is False
    assert settings.audio.background_music_volume_db == -15.0
    legacy = AppSettings.from_dict({"schema_version": 2, "audio": {}})
    assert legacy.audio.background_music_enabled is True
    assert legacy.audio.background_music_volume_db == -15.0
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
    assert BGM_VERSION == "local-bgm-content-v2"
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

    assert BGM_LEVEL_DB == -15.0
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


def test_rhythm_slows_across_phases_with_shallower_depth() -> None:
    assert PHASE_RHYTHM_HZ == (10.0, 8.0, 6.0, 4.0)
    assert list(PHASE_RHYTHM_DEPTH) == sorted(PHASE_RHYTHM_DEPTH, reverse=True)
    centers = [rhythm_at(fraction) for fraction in (0.10, 0.425, 0.775, 0.95)]
    assert all(abs(hz - expected) < 0.1 for (hz, _), expected in zip(centers, PHASE_RHYTHM_HZ))
    assert all(abs(depth - expected) < 0.005 for (_, depth), expected in zip(centers, PHASE_RHYTHM_DEPTH))
    # Between centers the frequency eases down instead of jumping.
    midway_hz, midway_depth = rhythm_at(0.25)
    assert 8.0 < midway_hz < 10.0
    assert PHASE_RHYTHM_DEPTH[1] < midway_depth < PHASE_RHYTHM_DEPTH[0]
    assert normalize_phase_fractions((2, 4.5, 2.5, 1.0)) == (0.2, 0.45, 0.25, 0.10)
    # Stored legacy fractions are preserved as-is, not rewritten.
    assert normalize_phase_fractions((2, 4, 2.5, 1.5)) == (0.2, 0.4, 0.25, 0.15)
    assert normalize_phase_fractions((1, 1)) == (0.20, 0.45, 0.25, 0.10)


def test_phase_params_follow_story_curve() -> None:
    cue = MusicCue(mood="gentle_tension", brightness=0.5, melody_density=0.5,
                    phase_intensity=(0.5, 0.9, 0.4, 0.2), source="plan")
    opening, exploration, winding, ending = (phase_music_params(cue, i) for i in range(4))
    assert opening.brightness > exploration.brightness  # problem segment darkens
    assert exploration.darkness > 0.5
    assert winding.brightness > exploration.brightness  # resolution warms back up
    assert ending.melody_density < opening.melody_density  # sparse landing
    assert ending.tempo_factor < opening.tempo_factor  # slower landing
    assert [p.rhythm_hz for p in (opening, exploration, winding, ending)] == [10.0, 8.0, 6.0, 4.0]


def test_keyword_fallback_cue_and_plan_preference() -> None:
    assert cue_from_text("小船停在海邊，海浪輕輕拍著沙灘。").texture is MusicTexture.OCEAN_BREATH
    assert cue_from_text("窗邊的雨聲陪著她，雨夜很安靜。").texture is MusicTexture.RAIN_SOFT
    assert cue_from_text("森林裡微風吹過樹葉。").texture is MusicTexture.FOREST_BREEZE
    assert cue_from_text("夏夜的院子傳來蟲鳴。").texture is MusicTexture.NIGHT_CRICKETS
    assert cue_from_text("他很好奇，想探險找祕密。").mood is MusicMood.CURIOUS
    plain = cue_from_text("小安把布包送到管理室。")
    assert plain.source == "default" and plain.texture is MusicTexture.NONE
    planned = MusicCue(mood="calm", texture="rain_soft", source="plan")
    assert resolve_music_cue(planned, "海邊海浪") is planned
    assert resolve_music_cue(MusicCue(), "海邊海浪").texture is MusicTexture.OCEAN_BREATH


def test_content_cue_synthesis_is_deterministic_and_differs_by_cue(tmp_path: Path) -> None:
    ocean = MusicCue(mood="calm", texture="ocean_breath", tempo_bpm=36, source="plan")
    rain = MusicCue(mood="warm", texture="rain_soft", tempo_bpm=44, source="plan")
    first = synthesize_bgm_wav(tmp_path / "o1.wav", 6.0, seed="job-1", cue=ocean)
    second = synthesize_bgm_wav(tmp_path / "o2.wav", 6.0, seed="job-1", cue=ocean)
    other = synthesize_bgm_wav(tmp_path / "r.wav", 6.0, seed="job-1", cue=rain)
    assert first.read_bytes() == second.read_bytes()
    assert first.read_bytes() != other.read_bytes()
    with wave.open(str(first), "rb") as audio:
        assert audio.getnchannels() == 1
        assert abs(audio.getnframes() / 44_100 - 6.0) < 0.01


def test_manifest_music_cue_roundtrip_and_legacy() -> None:
    cue = MusicCue(mood="curious", texture="forest_breeze", tempo_bpm=44, source="keyword")
    manifest = JobManifest(background_music_enabled=True, background_music_cue=cue)
    restored = JobManifest.from_dict(manifest.to_dict())
    assert restored.background_music_cue == cue
    legacy = manifest.to_dict()
    legacy.pop("background_music_cue")
    assert JobManifest.from_dict(legacy).background_music_cue is None
