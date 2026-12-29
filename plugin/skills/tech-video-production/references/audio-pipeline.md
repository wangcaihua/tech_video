# Audio-Only & TTS Voiceover Mastering Reference

Read this reference when handling TTS synthesis, pronunciation fixes, clipped endings, uneven volume, batch leveling of existing audio files, or acoustic QA via [voiceover_master.py](../scripts/voiceover_master.py).

## Problems Solved

1. **Clipped final syllables ("上一句没说完就接下一句")**: Mandarin declarative endings drop `6–10 dB` (`-44 ~ -52 dBFS`). `ffmpeg silenceremove` mistakes soft trailing syllables for silence and chops `250–700 ms`. We decode to `24 kHz` float32 PCM and trim *only* pure digital zero-padding (`< -60 dB` 10ms peak), preserving a `45 ms` leading consonant guard and `150 ms` trailing decay guard.
2. **Volume swings ("声音忽大忽小")**: Sentence openings boom at `-23 dBFS` while second halves fade to `-34 dBFS`, and single-pass `ffmpeg loudnorm` pumps on short clips. We apply a two-stage lookahead broadcast leveler: `O(N)` prefix-sum `±320 ms` gated speech envelope (~450 ms 3-pass `uniform_filter1d` Gaussian smoothing), whole-clip gated active speech RMS lock to `-18.5 dBFS` (`~0.33 dB` spread across 85+ clips), and a zero-overshoot `5 ms` lookahead `-2.0 dBFS` B-spline soft limiter (`minimum_filter1d` + 2-pass `uniform_filter1d`) with cosine edge fades.
3. **Polyphone & word-segmentation errors**: Subtitles stay 100% verbatim while spoken TTS text is normalized via [pronunciation-dict.json](./pronunciation-dict.json) + optional `--pronunciation-dict` or per-segment `ttsText`.
4. **In-process GIL-releasing speed (`120x+` faster than `ffmpeg` subprocesses)**: Uses `miniaudio` CFFI + `soundfile` (`libsndfile`) + vectorized `NumPy`/`SciPy` across `ThreadPoolExecutor` (`~160–330 ms` for 85 clips / 10+ min audio).

## Subcommands (`scripts/voiceover_master.py`)

### 1. `build` — Incremental TTS Synthesis, Mastering, Master WAV & Inline Audit
```bash
uv run --project <plugin-root> --no-dev --frozen python <skill-dir>/scripts/voiceover_master.py build \
  --manifest src/data/storyboard.json \
  --audio-dir public/audio \
  --master-wav public/audio/shots/master.wav \
  --output src/data/timeline.json \
  --remotion-ts src/data/timeline.ts \
  --run-audit
```
- SHA-256 hash cache over `provider|voice|rate|normalized_tts_text` per segment (subsequent runs only re-synthesize edited lines).
- **Expressive Prosody Controls (Per-Segment)**: Each segment object optionally supports:
  - `emphasis`: `"normal"` (`0.0 dB`), `"key"` (`+1.2 dB` + `0.15 s` pre-pause on non-first segments), or `"aside"` (`-1.2 dB`). Peak soft-limiting still strictly enforces `--peak-ceiling`.
  - `pauseAfterSec`: semantic pause duration in `[0.0, 3.0]` seconds replacing `--inter-gap` after rhetorical questions or logical pivots.
  - `rate`: per-segment speaking rate override (e.g. `"-6%"`, `"+6%"`), falling back to shot/global `rate` and participating in the SHA-256 TTS cache key.
- `--master-wav` emits one continuous sample-exact `24 kHz PCM_16` WAV across all shots (`0.0 ms` drift for 45+ min courses).
- `--run-audit` runs all 5 acoustic gates in-process (~`40–80 ms`, zero extra `uv` startup).
- Key flags: `--pronunciation-dict`, `--target-rms` (`-18.5`), `--peak-ceiling` (`-2.0`), `--lead-in` (`0.25`), `--inter-gap` (`0.35`), `--tail-pad` (`0.65`), `--min-interval` (`0.5`), `--workers` (up to `8`).

### 2. `level` — Master Existing Audio Files (Without TTS)
```bash
uv run --project <plugin-root> --no-dev --frozen python <skill-dir>/scripts/voiceover_master.py level \
  --input raw_clips_dir/ \
  --output-wav mastered_wavs_dir/ \
  --target-rms -18.5 \
  --peak-ceiling -2.0 \
  --output out/level_report.json
```

### 3. `audit` — Standalone 5-Gate Acoustic Integrity Check
```bash
uv run --project <plugin-root> --no-dev --frozen python <skill-dir>/scripts/voiceover_master.py audit \
  --timeline src/data/timeline.json \
  --audio-dir public/audio \
  --max-rms-spread 0.8 \
  --max-half-swing 4.0 \
  --output out/audio_audit.json
```
Enforces 5 hard gates (exits code `1` on any violation):
1. Cross-segment normalized active RMS spread (`activeRmsDb - targetRmsOffsetDb`) `<= 0.8 dB` (keeps unintended volume swings tight while allowing intentional `emphasis: "key"/"aside"` dynamics)
2. Intra-sentence 1st-vs-2nd-half swing `<= 4.0 dB`
3. Tail `60 ms` energy `<= -38.0 dB` (catches clipped final syllables)
4. True-peak headroom `<= -1.0 dBFS`
5. Speaking-rate sanity (`1.9 <= units/sec <= 10.2` for >=6 units)

## Rate Limiting & Reliability

- Cross-process OS file lock on `~/.cache/tech-video-studio/ratelimit_<provider>.lock` (`0o600`) using `time.monotonic()` (default `0.5s` / `2 req/s`, configurable via `--min-interval`).
- Transient network/stream errors or HTTP 429 retry up to `4` times with exponential backoff plus randomized jitter (`2^attempt + uniform(0.1, 0.8)s`), logging to `stderr` and raising `RateLimitError` on exhaustion. Permanent 4xx / missing-key errors fail fast without retrying.

## Common Mistakes

1. **Using `ffmpeg silenceremove` (especially with `areverse`)**: Chops Mandarin soft sentence endings. Always trim at `-60 dB` peak with `>= 140 ms` tail guard.
2. **Using single-pass `ffmpeg loudnorm` on 4–8s clips**: Causes 3s pumping ramps. Always use lookahead gated RMS leveling.
3. **Mutating subtitle `text` for pronunciation**: Never write homophones (`掉用`, `五航`, `腮进`) into visible subtitles—only put them in `pronunciation-dict.json` or `ttsText`.
4. **Spawning per-clip `ffmpeg` subprocesses or pure-Python sample loops**: ~124x slower than in-process `miniaudio` + vectorized `NumPy`/`SciPy`.
