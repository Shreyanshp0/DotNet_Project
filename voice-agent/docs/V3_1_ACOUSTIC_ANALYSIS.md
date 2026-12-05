# MindCare Voice Buddy — Acoustic Analysis

> **Scope Notice:** Acoustic features produced by V3.1 are **objective signal observations only**, not validated emotional classifications, clinical assessments, or psychological inferences.

The observation envelope remains schema version `1.0` for compatibility. New feature fields are identified by `feature_version = "2.0"`; consumers should treat optional measurements as nullable.

---

## 1. Existing Integration Point

In `voice-agent/apps/agent/main.py` (`mindcare_entrypoint`), LiveKit `AgentSession` delivers incoming WebRTC `rtc.AudioFrame` streams to `MindCareAssistant.stt_node(audio, model_settings)` and finalizes user turns via `conversation_item_added` (`item.role == "user"`).

- **Audio Tap (`MindCareAssistant.stt_node`)**: Copies incoming PCM bytes into a bounded per-turn `BoundedAudioBuffer` inside a `try/except` block and yields every `rtc.AudioFrame` unmodified to `Agent.default.stt_node(...)`. Sarvam STT, Silero VAD, and interruption handling are completely unchanged.
- **Turn Finalization (`main.py` -> `MindCareAssistant.finalize_turn_audio`)**: When `conversation_item_added` fires for a user message, the accumulated turn buffer is drained and submitted via non-blocking `put_nowait` to `AsyncAcousticProcessor`. Results retain their turn ID and the background emotion worker waits up to 1 s for the matching observation, rather than consuming a stale result from a prior turn.
- **Child-Only Isolation**: `AsyncAcousticProcessor` is instantiated only when `mode == "child_buddy"`. `parent_buddy` sessions pass `acoustic_processor=None` and never run or receive acoustic observations.
- **Personalized Baselines**: A process-wide `AcousticBaselineManager` retains only bounded observation summaries. Session baselines are isolated by tenant, child and session; personalized baselines are isolated by tenant and child.

---

## 2. Architecture Overview

```text
rtc.AudioFrame stream
  │
  ▼ (non-blocking tap, yields frame unchanged)
MindCareAssistant.stt_node ──► BoundedAudioBuffer (max 30s)
  │                                  │
  ▼                                  ▼ (on user conversation_item_added)
Agent.default.stt_node       AsyncAcousticProcessor (bounded queue, max 8)
  (Sarvam STT + VAD)                 │
                                     ▼ (thread executor + 0.5s timeout)
                             AcousticAnalyzer (pure NumPy)
                                     │
                       ┌─────────────┴─────────────┐
                       ▼                           ▼
             latest observation             BaselineManager
             (transient session)       (summary-only, in-memory)
```

---

## 3. Audio Input Format

- **LiveKit Input**: `int16` PCM (`rtc.AudioFrame.data`), 1 or more channels, at any supported sample rate (`8000`, `16000`, `24000`, `32000`, `44100`, `48000` Hz).
- **Direct Analyzer Input**: `bytes | bytearray | memoryview | np.ndarray` (int16 or float32).
- **Internal Normalization**: Multi-channel audio is averaged to mono float32 in `[-1.0, 1.0]`. If `sample_rate != 16000`, audio is resampled to `16000` Hz (exact integer box-decimation for integer ratios such as `48000 -> 16000`, linear interpolation otherwise) without mutating caller buffers.

---

## 4. Feature Definitions

All fields are defined in `AcousticObservation` (`schema_version = "1.0"`, `feature_version = "2.0"`, `analysis_type = "acoustic_observation"`):

| Field | Unit / Type | Description |
|---|---|---|
| `duration_ms` | `float` | Total buffer duration in milliseconds. |
| `speech_duration_ms` | `float` | Duration of frames with RMS >= `silence_rms_threshold`. |
| `silence_duration_ms` | `float` | `duration_ms - speech_duration_ms`. |
| `speaking_rate_wpm` | `float \| null` | Utterance-level `word_count / (speech_duration_ms / 60000)` when transcript word count is available; `null` otherwise. |
| `rms_energy_mean` | `float \| null` | Mean frame-level RMS energy. |
| `rms_energy_variance` | `float \| null` | Variance of frame-level RMS energy. |
| `pitch_mean_hz` | `float \| null` | Mean F0 across voiced frames (Hz). |
| `pitch_median_hz` | `float \| null` | Median F0 across voiced frames (Hz). |
| `pitch_std_hz` | `float \| null` | Standard deviation of F0 across voiced frames (Hz). |
| `pitch_range_hz` | `float \| null` | `max(F0) - min(F0)` across voiced frames (Hz). |
| `voiced_frame_ratio` | `float \| null` | `voiced_frames / total_frames`. |
| `speech_rms_energy_median` / `_mad` / `_p90` | `float \| null` | Robust distribution summaries over detected speech frames. |
| `spectral_centroid_hz` | `float \| null` | Magnitude-weighted spectral center of detected speech frames. |
| `spectral_bandwidth_hz` | `float \| null` | Magnitude-weighted spread around the spectral centroid. |
| `spectral_rolloff_hz` | `float \| null` | Frequency below which 85% of frame magnitude occurs. |
| `spectral_flux` | `float \| null` | Mean positive frame-to-frame change in normalized magnitude. |
| `zero_crossing_rate` | `float \| null` | Mean normalized zero crossings over detected speech frames. |
| `mfcc_mean` / `mfcc_std` | `list[float] \| null` | Mean and standard deviation of 8 MFCCs; frame matrices are discarded. |
| `clipped_sample_ratio` | `float \| null` | Fraction of input samples at or near full scale. |
| `pause_count` | `int` | Count of silent runs >= `min_pause_duration_ms` bounded by speech. |
| `average_pause_duration_ms`, `longest_pause_duration_ms`, `pause_duration_p50_ms`, `pause_duration_p90_ms` | `float \| null` | Summaries of interior pause durations; leading/trailing silence is excluded. |
| `analysis_quality` | `"good" \| "partial" \| "insufficient"` | `"good"` only with reliable pitch, speech activity and low clipping; `"partial"` when measurements are incomplete or degraded; `"insufficient"` when too short, invalid, oversized or unsupported. |
| `quality_reasons` | `list[str]` | Non-diagnostic reasons measurements may be unreliable. |
| `sample_rate` | `int` | Input sample rate. |
| `analysis_timestamp` | `str` | UTC ISO-8601 timestamp. |

---

## 5. Algorithms and Thresholds

Centralized in `AcousticConfig` (`apps/agent/emotion/acoustic_config.py`):

- **Framing**: `25 ms` Hann-windowed frames, `10 ms` hop (`400` / `160` samples at `16 kHz`).
- **Energy & Activity**: Frame RMS `sqrt(mean(x^2))`; the VAD uses the configured floor plus a bounded adaptive noise-floor threshold. High-zero-crossing, unvoiced broadband noise is not counted as speech.
- **Pause Detection**: Contiguous inactive runs between first and last detected speech frames with duration `>= 150 ms`; leading and trailing silence do not become pauses.
- **Pitch Estimation**: FFT-accelerated normalized autocorrelation with cumulative energy normalization, searching lags down to `1200 Hz` and selecting the first local peak `>= max(0.45, 0.9 * max_corr)` with parabolic interpolation, then filtering to `[75.0, 550.0] Hz`. At least 2 voiced frames are required to report pitch statistics.
- **Spectral Features**: 25 ms Hann frames; FFT magnitude supplies centroid, bandwidth, rolloff and spectral flux. MFCCs use 24 triangular mel filters and an 8-coefficient DCT. Only summary vectors are returned.
- **Quality**: Very short/invalid/oversized input returns `insufficient`; silence, unvoiced/noisy audio, unreliable pitch and clipping return `partial`; baseline comparisons and baseline updates require `good`.
- **Bounds & Timeouts**: `min_audio_duration_ms = 200.0`, `max_buffer_duration_ms = 30000.0`, `max_queue_size = 8`, `analysis_timeout_s = 1.0`.

---

## 6. Dependencies and Licensing Considerations

- **NumPy** (`numpy==2.5.5`, BSD-3-Clause): Already present in `voice-agent/requirements.txt`.
- **No new dependencies added**: Avoided `librosa`, `scipy`, `openSMILE`, and external AI/ML models to keep container size, startup time, and licensing surface minimal.

---

## 7. Performance Measurements

Measured in `voice-agent/.venv` (`Python 3.12.16`, NumPy 2.5.5; 10 warm iterations per condition) on synthetic mono PCM audio:

| Sample Rate | Audio Duration | Avg Extraction | Max Extraction | Overhead vs Audio |
|---|---|---|---|---|
| 16,000 Hz | 1.0 s | 20.41 ms | 23.04 ms | 2.04% |
| 16,000 Hz | 4.0 s | 83.99 ms | 89.88 ms | 2.10% |
| 48,000 Hz | 4.0 s | 84.76 ms | 86.41 ms | 2.12% |

- **Maximum Segment**: A 30 s, 16 kHz segment completed in `591.36 ms`; the async processing timeout is 1 s. The measured process peak RSS was `49.1–55.7 MiB` across the sequential benchmark cases (includes interpreter and NumPy).
- **Bounded Buffer Memory**: `30 s` at `48 kHz` mono `int16` = `2,880,000` bytes (~2.75 MiB); at `16 kHz` = `960,000` bytes (~0.92 MiB).
- **Concurrency & Timeouts**: `AsyncAcousticProcessor` runs analysis in a thread executor with a 1 s timeout, bounded queue (`maxsize=8`), and `turn_id` deduplication (`deque(maxlen=128)`). Processing does not block the LiveKit event loop.

---

## 8. Privacy Behavior

- Raw audio is **never** written to disk, logged, or sent to any external service.
- `AcousticObservation` contains **no** transcript text, user/child IDs, or emotion labels.
- Raw audio remains transient and is never retained by the baseline manager. The manager stores only numeric summaries in process memory, keyed by trusted tenant/child identity and session. Personalized summaries expire after 30 days, session summaries after 1 hour, and each tier is capped at 500 tracks. Session close clears its session baseline; a personalized baseline can be reset independently. No derived baseline is persisted to the ASP.NET database or exposed to `parent_buddy`. The existing contextual Gemini integration receives only its selected acoustic summary values; raw audio and baseline identities are not sent.
- The manager is process-local: worker restart clears baselines, and separate worker processes do not share them. No durable or cross-process persistence is configured.
- Diagnostic logs emit only `turn_id`, `analysis_quality`, `duration_ms`, and `proc_ms`.

---

## 9. Test Coverage

`voice-agent/tests/test_acoustic_analysis.py` and `voice-agent/tests/test_emotion_intelligence.py` cover:

- **Audio validation**: Supported sample rates, mono/stereo, unsupported rates, empty/None, malformed PCM, non-finite float input, short and oversized buffers.
- **Signal conditions**: Silence, very quiet input, broadband noise, clipping, pitch range rejection, and interior pauses.
- **Feature extraction**: RMS and pitch summaries, MFCC/spectral summaries, pause distribution, speaking rate and schema bounds.
- **Baselines**: Multi-observation initialization, gradual update, outlier and quality rejection, child/tenant/session isolation, reset and expiration.
- **Reliability & privacy**: Exception safety, timeout handling, queue and buffer bounds, deduplication, concurrent sessions, cancellation/close, and transient-only observation handling.

---

## 10. Known Limitations

- **Utterance-level speaking rate**: Sarvam STT (`saaras:v4`, `with_timestamps=False`) does not provide word-level timestamps in the current integration; `speaking_rate_wpm` is an utterance-level estimate (`word_count / speech_duration_ms`) when `word_count` is supplied, and `null` otherwise.
- **Noisy / multi-speaker environments**: This lightweight energy VAD and single-channel autocorrelation cannot reliably separate overlapping speakers or all steady background sounds; quality may be partial.
- **Resampling**: Non-integer sample rate ratios (e.g. `44100 -> 16000`) use linear interpolation rather than polyphase sinc filtering, which is sufficient for `< 550 Hz` F0 and RMS energy but not intended for high-frequency spectral analysis.
- **Baseline scope**: Personalized baselines are in-memory and process-local, not durable across restarts or shared across worker replicas. Adding persistent baselines requires a separately reviewed retention, authorization and deletion design.
- **Interpretation**: Synthetic signals validate feature plumbing and bounds only; they do not establish emotion recognition accuracy or child-specific behavioral validity.

---

## 11. Consuming V3.1 Output in Future V3.2

V3.2 can subscribe to `AsyncAcousticProcessor`'s `on_observation(turn_id, AcousticObservation)` callback or read `MindCareVoiceIntelligence.latest_acoustic_observation` to combine objective acoustic trends (e.g., baseline-relative changes in `pitch_median_hz`, `rms_energy_mean`, `pause_count`, `speaking_rate_wpm`) with conversational context, while preserving all child-safety and privacy guardrails.
