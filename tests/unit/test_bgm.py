"""Offline coverage for local background-music synthesis and settings."""

from __future__ import annotations

import wave
from pathlib import Path

from app.audio.bgm import (
    BGM_VERSION,
    theme_for_seed,
    cue_from_text,
    motif_for_seed,
    normalize_phase_fractions,
    phase_arrangement,
    phase_music_params,
    resolve_music_cue,
    synthesize_bgm_wav,
)
from app.audio.processor import BGM_LEVEL_DB, bgm_volume_for_db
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


def test_bgm_version_is_pinned() -> None:
    # Exact pin: the version joins cache/manifest identity, so a silent
    # change would orphan previously synthesized beds.
    assert BGM_VERSION == "local-bgm-chord-piano-v5"


def test_bgm_mix_level_defaults_to_minus_12_db() -> None:
    import math

    assert BGM_LEVEL_DB == -15.0
    assert abs(20 * math.log10(bgm_volume_for_db(BGM_LEVEL_DB)) - BGM_LEVEL_DB) < 0.1
    for level_db in (-24.0, -18.0, -15.0, -12.0, -9.0, -6.0):
        assert abs(20 * math.log10(bgm_volume_for_db(level_db)) - level_db) < 1e-9
    # Louder setting means a larger linear factor.
    assert bgm_volume_for_db(-6) > bgm_volume_for_db(-12) > bgm_volume_for_db(-24)


def test_bgm_volume_for_db_rejects_out_of_range() -> None:
    import pytest

    for invalid in (-25, -5, "loud", True, None):
        with pytest.raises(ValueError):
            bgm_volume_for_db(invalid)  # type: ignore[arg-type]


def test_phase_fractions_normalize_and_default() -> None:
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


def test_bgm_streaming_failure_cleans_temps_and_preserves_target(tmp_path, monkeypatch):
    import app.audio.bgm as bgm_module

    target = tmp_path / "bgm.wav"
    target.write_bytes(b"previous good bed")
    real_open = wave.open

    def failing_open(path, mode="rb", *args, **kwargs):
        if mode == "wb":
            raise OSError("disk full (injected)")
        return real_open(path, mode, *args, **kwargs)

    monkeypatch.setattr(bgm_module.wave, "open", failing_open)
    try:
        synthesize_bgm_wav(target, 5.0, seed="job-1")
    except OSError:
        pass
    else:  # pragma: no cover
        raise AssertionError("injected failure must propagate")
    assert target.read_bytes() == b"previous good bed"
    assert not (tmp_path / "bgm.wav.float-tmp").exists()
    assert not (tmp_path / "bgm.wav.wav-tmp").exists()

    # Failure while assembling (float temp already created) also cleans.
    monkeypatch.undo()
    def failing_assemble(*_args):
        raise OSError("write failed (injected)")

    monkeypatch.setattr(bgm_module, "_assemble_regions", failing_assemble)
    try:
        synthesize_bgm_wav(target, 5.0, seed="job-1")
    except OSError:
        pass
    else:  # pragma: no cover
        raise AssertionError("injected failure must propagate")
    assert target.read_bytes() == b"previous good bed"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["bgm.wav"]


def test_bgm_long_bed_streams_without_temp_residue(tmp_path):
    # Ten minutes exercises many streaming chunks and phase boundaries;
    # the 100k-char E2E covers the full pipeline with BGM enabled.
    target = synthesize_bgm_wav(tmp_path / "long.wav", 600.0, seed="job-long")
    with wave.open(str(target), "rb") as audio:
        assert abs(audio.getnframes() / 44_100 - 600.0) < 0.01
    assert sorted(p.name for p in tmp_path.iterdir()) == ["long.wav"]


def _read_pcm(path):
    from array import array

    with wave.open(str(path), "rb") as audio:
        data = array("h")
        data.frombytes(audio.readframes(audio.getnframes()))
    return data


def _rms(data) -> float:
    import math

    return math.sqrt(sum(x * x for x in data) / len(data)) / 32767 if data else 0.0


def test_motif_is_deterministic_per_story_seed() -> None:
    assert motif_for_seed("kite-story") == motif_for_seed("kite-story")
    assert 3 <= len(motif_for_seed("kite-story")) <= 5
    motifs = {motif_for_seed(f"story-{i}") for i in range(20)}
    assert len(motifs) > 1  # different stories get different themes


def test_arrangement_ladder_and_small_problem() -> None:
    cue = MusicCue(mood="warm", melody_density=0.4, source="plan")
    opening = phase_arrangement(cue, 0)
    exploration = phase_arrangement(cue, 1, small_problem=True)
    ending = phase_arrangement(cue, 3)
    # Chord rhythm carries the contrast: exploration changes chord
    # twice per bar with a garnish; opening/ending one chord per bar,
    # ending restrikes softest (single long-sustain chords).
    assert exploration.chords_per_bar == 2
    assert opening.chords_per_bar == ending.chords_per_bar == 1
    assert exploration.garnish and not opening.garnish and not ending.garnish
    assert ending.restrike_scale < opening.restrike_scale
    assert exploration.velocity > opening.velocity > ending.velocity
    # Small problem darkens exploration (borrowed minor iv).
    assert exploration.progression[1] == (5, 3)
    assert phase_arrangement(cue, 1).progression[1] == (5, 4)
    assert opening.motif_mode == ending.motif_mode == "full"


def test_bed_has_no_silent_gaps_and_rms_is_aligned(tmp_path: Path) -> None:
    cue = MusicCue(mood="warm", texture="forest_breeze", source="plan")
    path = synthesize_bgm_wav(
        tmp_path / "bed.wav", 60.0, seed="kite-story", cue=cue,
        intro_seconds=6.0, outro_seconds=15.0, small_problem=True,
    )
    data = _read_pcm(path)
    assert abs(len(data) / 44_100 - 60.0) < 0.01
    # RMS-aligned bed: consistent loudness regardless of crest factor.
    assert 0.09 < _rms(data) < 0.17
    assert max(max(data), -min(data)) / 32767 <= 0.89
    # Every half-second window carries energy: narration pauses fill.
    window = 22_050
    for start in range(window, len(data) - window, window):
        assert _rms(data[start:start + window]) > 0.008


def test_phase_energy_curve(tmp_path: Path) -> None:
    cue = MusicCue(mood="warm", texture="forest_breeze", source="plan")
    plain = synthesize_bgm_wav(
        tmp_path / "plain.wav", 60.0, seed="kite-story", cue=cue,
        intro_seconds=6.0, outro_seconds=15.0, small_problem=True,
    )
    data = _read_pcm(plain)
    # Narration span 6..45s, fractions 20/45/25/10: exploration is
    # denser/louder than the sparse ending.
    exploration = data[int(13.8 * 44_100):int(31.35 * 44_100)]
    ending = data[int(41.1 * 44_100):int(45 * 44_100)]
    assert _rms(exploration) > _rms(ending) * 1.3


def test_keyword_fallback_renders_through_new_engine(tmp_path: Path) -> None:
    cue = resolve_music_cue(None, "森林裡微風吹過樹葉，阿禾放起橘色風箏。")
    assert cue.texture is MusicTexture.FOREST_BREEZE
    path = synthesize_bgm_wav(tmp_path / "kw.wav", 12.0, seed="kw", cue=cue)
    assert _rms(_read_pcm(path)) > 0.05


def test_theme_diversity_across_stories() -> None:
    import hashlib

    signatures = set()
    first_three = set()
    for i in range(100):
        seed = hashlib.sha256(f"小安把第{i}個布包送到管理室。".encode()).hexdigest()
        pitches, rhythm = theme_for_seed(seed)
        assert 3 <= len(pitches) <= 5
        assert len(set(pitches)) >= 2
        assert max(pitches) - min(pitches) <= 12
        assert all(abs(b - a) <= 7 for a, b in zip(pitches, pitches[1:]))
        signatures.add((pitches, rhythm))
        first_three.add((pitches[:3], rhythm[:2]))
    assert len(signatures) >= 90
    assert len(first_three) >= 25
    # The named collision pair from review now differs.
    pair = [
        theme_for_seed(hashlib.sha256(t.encode()).hexdigest())
        for t in ("小安把第0個布包送到管理室。", "小安把第3個布包送到管理室。")
    ]
    assert pair[0] != pair[1]


def test_assemble_complementary_weights_and_outro_no_wrap(tmp_path: Path) -> None:
    from array import array

    from app.audio.bgm import SAMPLE_RATE, _FloatFile, _assemble_regions

    def assemble(boundaries, regions, kinds):
        total = boundaries[-1]
        handle = _FloatFile(tmp_path / "assemble.float", total)
        try:
            _assemble_regions(handle, boundaries, regions, kinds)
            return handle.read(0, total)
        finally:
            handle.close()

    second = SAMPLE_RATE
    constant = assemble(
        [0, 3 * second, 6 * second],
        [array("f", [1.0] * second), array("f", [1.0] * second)],
        ["phase", "phase"],
    )
    assert min(constant) == max(constant) == 1.0
    outro = array("f", [i / second for i in range(15 * second)])
    placed = assemble(
        [0, 6 * second, 21 * second],
        [array("f", [0.5] * second), outro],
        ["phase", "outro"],
    )
    assert list(placed[-second:]) == list(outro[-second:])
    assert list(placed[-second:]) != list(outro[:second])
    tiny = assemble(
        [0, second // 4, second // 2, 3 * second // 4, second],
        [array("f", [v] * (second // 10)) for v in (0.2, 0.8, 0.2, 0.8)],
        ["phase"] * 4,
    )
    assert len(tiny) == second
    assert 0.2 - 1e-6 <= min(tiny) and max(tiny) <= 0.8 + 1e-6


def test_long_bed_has_no_low_energy_gap(tmp_path: Path) -> None:
    import hashlib
    import math

    seed = hashlib.sha256("小安把布包送到管理室。".encode()).hexdigest()
    path = synthesize_bgm_wav(
        tmp_path / "long600.wav", 600.0, seed=seed,
        intro_seconds=6.0, outro_seconds=15.0,
    )
    data = _read_pcm(path)
    window = 4410  # 100 ms
    longest = current = 0
    for index in range(60, 5850):  # narration span 6..585 s
        seg = data[index * window:(index + 1) * window]
        rms = math.sqrt(sum(x * x for x in seg) / len(seg)) / 32767
        current = current + 1 if rms < 0.008 else 0
        longest = max(longest, current)
    assert longest <= 8  # <= 0.8 s continuous low energy
    exploration = _rms(data[int(121.8 * 44_100):int(382.35 * 44_100)])
    ending = _rms(data[int(527.1 * 44_100):int(585 * 44_100)])
    assert exploration > ending * 1.3
    assert exploration < ending * 2.6  # gap converged, not ~12 dB


def test_bgm_compensation_db_ceilings() -> None:
    import pytest

    from app.audio.processor import bgm_compensation_db

    def windows(db: float, count: int = 100):
        return [(10 ** (db / 10), 4410)] * count

    # Music as loud as voice: pulled to the -8 dB overall ceiling.
    assert bgm_compensation_db(windows(-30), windows(-30)) == pytest.approx(-8.0)
    # Already quiet music: no compensation, slider untouched.
    assert bgm_compensation_db(windows(-20), windows(-38)) == 0.0
    # Mid case: only enough to reach the ceiling.
    assert bgm_compensation_db(windows(-24), windows(-30)) == pytest.approx(-2.0)
    with pytest.raises(ValueError):
        bgm_compensation_db(windows(-90), windows(-30))


def test_bgm_compensation_db_catches_cross_second_quiet_phrase() -> None:
    """P1-04 round 2: a weak phrase straddling a whole-second boundary.

    12 s narration at -20 dBFS with 5.5-6.5 s dropped 15/20 dB.
    Fixed non-overlapping 1 s windows averaged the weak second with
    the louder halves around it and let the music sit above the
    narration (+3.56/+8.52 dB at the default -15 dB slider in the
    reviewers' real-stem probe; +8.97 dB at -6 dB).  Sliding 1 s
    windows stepped 100 ms must pull the worst window to <= 0 dB.
    Music levels here stand in for the two slider positions.
    """
    import math

    from app.audio.processor import bgm_compensation_db

    def windows(voice_db: float, drop_db: float, music_db: float):
        voice = []
        for i in range(120):  # 12 s of 100 ms windows
            db = voice_db - drop_db if 55 <= i < 65 else voice_db
            voice.append((10 ** (db / 10), 4410))
        return voice, [(10 ** (music_db / 10), 4410)] * 120

    def worst_sliding_db(voice, music) -> float:
        worst = -120.0
        for start in range(0, len(voice) - 9):
            voice_sq = sum(ms * f for ms, f in voice[start:start + 10])
            music_sq = sum(ms * f for ms, f in music[start:start + 10])
            worst = max(worst, 10 * math.log10(music_sq / voice_sq))
        return worst

    # (drop, music level for slider -15 / -6): before compensation the
    # worst sliding window is above the narration; after, never.
    for drop_db, music_db in [(15, -29), (20, -29), (15, -20), (20, -20)]:
        voice, music = windows(-20, drop_db, music_db)
        assert worst_sliding_db(voice, music) > 0
        compensation = bgm_compensation_db(voice, music)
        assert compensation < 0
        assert worst_sliding_db(voice, music) + compensation <= 0.01


def test_bgm_compensation_db_catches_quiet_tail() -> None:
    """P1-04 round 3: a weak final phrase shorter than one second.

    The sliding windows originally stopped at the last full 1 s
    window, so a quiet tail of 0.5-0.9 s was averaged with the
    louder narration before it and the music could sit several dB
    above the closing words.  Windows starting in the last second
    now shrink to the narration end (still needing >= 0.5 s active
    voice), pulling the worst qualifying window to <= 0 dB.
    """
    import math

    from app.audio.processor import bgm_compensation_db

    def build(total_bins: int, tail_bins: int, drop_db: float,
              music_db: float, last_frames: int = 4410):
        voice, music = [], []
        for i in range(total_bins):
            frames = last_frames if i == total_bins - 1 else 4410
            db = -20 - drop_db if i >= total_bins - tail_bins else -20
            voice.append((10 ** (db / 10), frames))
            music.append((10 ** (music_db / 10), frames))
        return voice, music

    def worst_window_db(voice, music) -> float:
        worst = -120.0
        for start in range(len(voice)):
            end = min(start + 10, len(voice))
            if sum(f for _, f in voice[start:end]) < 0.5 * 44_100:
                continue
            voice_sq = sum(ms * f for ms, f in voice[start:end])
            music_sq = sum(ms * f for ms, f in music[start:end])
            worst = max(worst, 10 * math.log10(music_sq / voice_sq))
        return worst

    # Reviewer counterexamples: 2.9 s tail 0.8 s, 12.65 s tail
    # 0.65 s (last bin a partial 50 ms), whole-second 12.0 s tail
    # 0.6 s; music levels stand in for slider -15 / -6.
    cases = [
        build(29, 8, 20, -29),
        build(29, 8, 15, -20),
        build(127, 7, 20, -29, last_frames=2205),
        build(127, 7, 20, -20, last_frames=2205),
        build(120, 6, 20, -20),
        build(120, 5, 20, -29),   # tail exactly 0.5 s
        build(120, 9, 20, -29),   # tail 0.9 s
        build(120, 10, 20, -29),  # tail a full 1.0 s
    ]
    for voice, music in cases:
        assert worst_window_db(voice, music) > 0
        compensation = bgm_compensation_db(voice, music)
        assert compensation < 0
        assert worst_window_db(voice, music) + compensation <= 0.01

    # Boundary: a 22049-frame tail (< 0.5 s) is not forced into its
    # own window; one frame more (22050) qualifies and is protected.
    loud = [(10 ** (-20 / 10), 4410)] * 120
    music = [(10 ** (-29 / 10), 4410)] * 120
    short_tail = loud + [(10 ** (-40 / 10), 22_049)]
    assert bgm_compensation_db(
        short_tail, music + [(10 ** (-29 / 10), 22_049)]) == 0.0
    exact_tail = loud + [(10 ** (-40 / 10), 22_050)]
    compensation = bgm_compensation_db(
        exact_tail, music + [(10 ** (-29 / 10), 22_050)])
    assert worst_window_db(
        exact_tail, music + [(10 ** (-29 / 10), 22_050)]
    ) + compensation <= 0.01

    # Short narration (< 1 s) keeps the whole-span fallback.
    voice = [(10 ** (-30 / 10), 4410)] * 5
    assert bgm_compensation_db(voice, voice) == -8.0


def _drift_windows(levels_db, block_windows=450):
    """Speech-like 100 ms windows: 80% active at the block level,
    20% pauses, so the active mask has something to exclude."""
    windows = []
    for level in levels_db:
        mean_square = 10 ** (level / 10)
        for i in range(block_windows):
            windows.append((mean_square if i % 5 else 1e-6, 4410))
    return windows


def _leveled_block_levels(windows, gains, block_windows=450):
    import math

    levels = []
    for start in range(0, len(windows), block_windows):
        energy = [
            windows[i][0] * 10 ** (gains[i] / 10)
            for i in range(start, start + block_windows)
            if i % 5
        ]
        levels.append(10 * math.log10(sum(energy) / len(energy)))
    return levels


def test_narration_leveling_flattens_segment_drift():
    from app.audio.processor import narration_leveling_gains_db

    # Whole-piece TTS drift like the 2027-01-02 report: minutes 5-6
    # ran 4-5 dB hot.  Two hot blocks among even ones must come back
    # within 1 dB of the rest.
    windows = _drift_windows([-20, -20, -15, -15, -20, -20])
    gains = narration_leveling_gains_db(windows)
    levels = _leveled_block_levels(windows, gains)
    assert max(levels) - min(levels) <= 1.0
    # Gain cap and smoothness: no staircase, no pumping-rate moves.
    assert max(abs(gain) for gain in gains) <= 6.0
    assert max(
        abs(gains[i] - gains[i - 1]) for i in range(1, len(gains))
    ) <= 0.021


def test_narration_leveling_leaves_even_silent_and_short_alone():
    from app.audio.processor import narration_leveling_gains_db

    even = _drift_windows([-20] * 6)
    assert narration_leveling_gains_db(even) == [0.0] * len(even)
    silent = [(0.0, 4410)] * 2000
    assert narration_leveling_gains_db(silent) == [0.0] * 2000
    short = _drift_windows([-15, -25], block_windows=200)  # 40 s
    assert narration_leveling_gains_db(short) == [0.0] * len(short)
    # Mostly pauses with a little voice: no measurable blocks, no gain.
    sparse = [(1e-6, 4410)] * 3000
    assert narration_leveling_gains_db(sparse) == [0.0] * 3000


def test_narration_leveling_ignores_pause_noise_floor():
    from app.audio.processor import narration_leveling_gains_db

    # Roundtable P1-01: even -20 dBFS narration whose middle minute
    # pauses carry a -42 dBFS noise floor.  The old P90-25 dB mask
    # counted that noise as voice and manufactured up to 5.8 dB of
    # drift; the tighter leveling mask must leave it untouched at
    # every pause ratio the reviewers probed (1/3/5/8 s per 10 s).
    voice = (10 ** (-20 / 10), 4410)
    noise = (10 ** (-42 / 10), 4410)
    for pause_windows in (10, 30, 50, 80):
        windows = []
        for i in range(1800):  # 180 s
            in_middle_minute = 600 <= i < 1200
            in_pause = i % 100 < pause_windows
            windows.append(noise if in_middle_minute and in_pause else voice)
        assert narration_leveling_gains_db(windows) == [0.0] * len(windows)


def test_narration_leveling_long_story_applies_gain(tmp_path: Path):
    import math
    import shutil
    import struct

    import pytest

    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg must be supplied on PATH")
    from app.audio.processor import AudioProcessor, _window_mean_squares

    # Roundtable P1-02: 12 minutes of continuous drift.  The old
    # FFmpeg volume expression died at ~97 slope terms (8.5-9 min)
    # and silently fell back to unleveled audio; leveling must now
    # actually apply and converge the minute levels.
    narration = tmp_path / "narration.wav"
    sample_rate = 8000  # processor converts to 44.1 kHz float PCM
    with wave.open(str(narration), "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(sample_rate)
        for second in range(720):
            level_db = -23.0 + 5.0 * second / 719  # -23 -> -18 dBFS
            amplitude = round(32767 * 10 ** (level_db / 20))
            audio.writeframes(
                struct.pack("<h", amplitude) * sample_rate
            )
    processor = AudioProcessor()
    leveled = processor._level_narration(narration, tmp_path, 720.0)
    assert leveled != narration
    windows = _window_mean_squares(leveled, 0, 720 * 44_100)
    minute_levels = []
    for minute in range(12):
        block = windows[minute * 600 : (minute + 1) * 600]
        energy = sum(ms * frames for ms, frames in block)
        frames = sum(frames for _, frames in block)
        minute_levels.append(10 * math.log10(energy / frames))
    assert max(minute_levels) - min(minute_levels) <= 1.0
