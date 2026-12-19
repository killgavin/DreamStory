# 37 Bedtime audio profile (listening feedback, 2026-12-18)

## Problem

Finished bedtime file measured: 8:12, -19.5 LUFS integrated, LRA 2.3 LU,
true peak -3.55 dBTP, narration starting immediately, ~1 s tail, only 7
pauses over 0.4 s (longest 1.06 s). Listener: too loud, raising the music
alone felt wrong, still fast and flat (one speed throughout), not bedtime-like,
abrupt start/end.

## Decision (ChatGPT/Gemini discussion, middle values)

All parameters live in `app/audio/profile.py`
(`BEDTIME_AUDIO_PROFILE_VERSION = "bedtime-audio-v2"`, joins the TTS cache
key; bump it when values change).

- **Loudness**: bedtime target **-24 LUFS** (v2; was -23), true peak ≤ **-3 dBTP**,
  two-pass (measure the rendered mix, apply one fixed gain capped by the
  peak ceiling with 0.5 dB encode margin, i.e. -3.5 dBTP pre-encode;
  the encoded MP3 is then measured and re-encoded at reduced gain if it
  exceeds the ceiling, bounded to 3 encodes; the peak cap is never
  overridden by a gain floor). Mix intermediates are float PCM
  (`pcm_f32le`) so hot narration plus bed cannot clip before the final
  gain. One-pass dynamic `loudnorm` compressed the dynamics flat and is
  now only a measurement-failure fallback, recorded as a warning.
- **Stage prosody** (relative to the user's chosen rate, effective rate
  clamped at 0.75 because Azure drags below about -25%):

  | phase | rate factor | pitch | gain | sentence | comma | paragraph |
  |---|---|---|---|---|---|---|
  | opening | 0.94 | -1% | -0.5 dB | 400 ms | 225 ms | 700 ms |
  | exploration | 1.00 | 0% | 0 dB | 350 ms | 200 ms | 800 ms |
  | winding_down | 0.90 | -3% | -1 dB | 500 ms | 250 ms | 900 ms |
  | ending | 0.88 | -5% | -2.5 dB | 600 ms | 250 ms | 1000 ms |

  Pauses use Azure SSML `mstts:silence`
  (`Sentenceboundary-exact` / `Comma-exact` / `Tailing-exact`); the
  paragraph pause rides only the last TTS chunk of a segment; earlier
  chunks carry the sentence/comma pause their ending punctuation calls
  for (no leading silence on the next chunk, so pauses never stack;
  hard cuts mid-sentence get none). Pronunciation
  phoneme markup is unchanged. Stage gain is applied at merge time in
  FFmpeg, so the TTS cache stays gain-independent.
- **Intro/outro**: 6 s music intro (2.5 s fade-in, bed eases down to the
  under-narration level over the last 1.5 s) and 15 s outro (bed rises back,
  9 s final fade). Without music, 1.0 s / 2.5 s silence padding instead.
- **Narration EQ** (v2, front/back softening approved by listening test):
  front ~70% stronger "B" (highpass 75 Hz, +1.2 dB @ 250 Hz, -3.5 dB @
  3.2 kHz, -1 dB @ 6 kHz, -3.5 dB shelf @ 6 kHz), back lighter "A"
  (+0.8 / -2.5 / -2.5 dB), 5 s crossfade. No reverb, no sidechain ducking.
- **Ending voice fade** (v2): last 12 s of narration ease down -4 dB
  (smoothstep, voice only; music outro shape unchanged), mirroring the
  user's own reading analysis: slower articulation, shorter pauses,
  target roughly 165-180 chars/min, settling by volume not dragging.
- **Music bed default**: -15 dB relative to narration (was -12 dB).
  This default change is **global** (all modes share the one setting);
  existing stored user settings keep their value; the slider semantics are
  unchanged (-24 to -6 dB). A failed music mix degrades to narration-only
  with a warning, same as a failed music synthesis; only narration
  failure fails the job. Fades use `curve=hsin`.

## Scope

Bedtime style only (`effective_narrative_style is BEDTIME`, including
idiom-bedtime and original). Standard idiom-origin mode keeps its previous
behaviour exactly: one-pass dynamic `loudnorm` (-19 LUFS / -2 dBTP)
followed by the 4 s ending fade on the whole mix, music bed 3 s fade-in /
4 s fade-out, no stage prosody, no EQ, no intro/outro. The only shared
changes are float mix intermediates, `curve=hsin` fades, the global
-15 dB bed default above, and music-mix failure degradation.
Segments without a phase use the winding_down (calm middle) prosody.

Mock TTS mirrors the shape: chunk duration includes the stage-rate stretch
and pause estimate, and the paragraph pause is real trailing silence, so
offline measurement sees the same pauses/intro/outro as Azure output.

## Verification

`tests/integration/test_bedtime_audio.py` renders four mock stage segments
with music and measures: duration = intro + narration + outro, integrated
loudness -24 ±1 LUFS, true peak ≤ -3.0 dBTP, music present through the
intro and outro windows. `tests/unit/test_audio_profile.py` covers stage
ordering, rate clamping, SSML silence/pitch/phoneme coexistence, legacy SSML
shape, and cache-key separation. Real Azure prosody/silence audibility and
Windows listening remain to be verified by the user.
