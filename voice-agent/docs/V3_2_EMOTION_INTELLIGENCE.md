# MindCare Voice Buddy — V3.2: Emotion Intelligence Foundation

> **Scope & Safety Notice:** V3.2 is a **tentative conversational cue engine**, NOT a clinically validated emotion-recognition system, diagnostic tool, or psychological profiler. Its output is internal to the active `child_buddy` voice session and is never used to diagnose or notify parents.

Phase 3 extends this foundation with source-typed evidence, dedicated multimodal
fusion, valence/arousal dimensions, and safer response adaptation. See
[V3_3_MULTIMODAL_EMOTION_INTELLIGENCE.md](V3_3_MULTIMODAL_EMOTION_INTELLIGENCE.md)
for the current combined design.

---

## 1. V3.1 Dependency and Verification

V3.1 (`apps/agent/emotion/acoustic_*.py`) was verified prior to V3.2 implementation:
- `MindCareAssistant.stt_node` taps incoming `rtc.AudioFrame` bytes into a bounded `BoundedAudioBuffer` (`max 30 s`) without altering frames sent to Sarvam STT.
- `AsyncAcousticProcessor` runs pure-NumPy feature extraction in a thread executor (`max_queue_size=8`, `0.5 s` timeout, `turn_id` deduplication) and updates `MindCareVoiceIntelligence.latest_acoustic_observation`.
- V3.1 baseline suite passed (`121 passed` in `9.27 s`).

---

## 2. Architecture and Integration Point

```text
VoiceTurn + transcript + turn-matched acoustic observation + optional SER + recent_turns (max 4)
        │
        ▼ (inside MindCareVoiceIntelligence._process, child_buddy only)
EmotionIntelligenceEngine
  ├─ prepare_context()        -> session-isolated recent turns
  ├─ evaluate_verbal()        -> negation, past-tense, questions, corrections, multilingual cues
  ├─ evaluate_acoustic()      -> supporting observations + baseline-relative deltas
  ├─ evaluate_ser()           -> optional English-only local SER evidence (good audio only)
  ├─ _call_provider()         -> compact structured Gemini context (2.5 s timeout, no raw audio)
  ├─ MultimodalEmotionFusion  -> source-aware gates, explicit-report priority, conflict/abstention
  └─ valence_arousal          -> optional illustrative dimensions + separate vocal activation
```

- **Integration Point**: `MindCareVoiceIntelligence._process` (`apps/agent/mindcare_intelligence.py`) invokes `EmotionIntelligenceEngine.evaluate` asynchronously after turn finalization, exclusively when `mode == "child_buddy"`.
- **Non-blocking**: Acoustic extraction, optional SER loading/inference, and emotion fusion run outside `stt_node` and `llm_node`; they never block response generation or TTS.

---

## 3. Input and Output Contracts

- **Input (`EmotionAnalysisInput`, `schema_version="1.0"`)**: `session_id`, `TranscriptInput(text, language, is_final)`, optional `AcousticObservation`, optional validated `SERPrediction`, and bounded `recent_turns`.
- **Output (`EmotionCueObservation`, `schema_version="1.0"`, `analysis_type="emotion_cue_observation"`)**:
  - `possible_state`: `"sadness" | "happiness" | "anger" | "excitement" | "frustration" | "nervousness" | "neutral" | "uncertain"`
  - `confidence`: `float` in `[0.0, 0.85]` (heuristic estimate only, never a calibrated probability; `NaN`/`Inf` rejected)
  - `evidence_strength`: `"none" | "weak" | "moderate" | "strong"`
  - `evidence`: `EvidenceBundle(verbal, acoustic, ser, contextual)`
  - `conflicting_evidence`: `list[str]`
  - `evidence_sources`: transient source/status/quality/turn/timestamp records; confidence is optional and source-specific
  - `source_conflicts`, `interpretation_status`, `uncertainty_reasons`
  - `self_report_present`, `child_correction`, optional `valence_arousal`
  - `uncertainty`: `"low" | "moderate" | "high"`
  - `requires_clarification`: `bool`
  - `analysis_quality`: `"usable" | "limited" | "insufficient"`
  - `language`, `analysis_timestamp`

---

## 4. Verbal Evidence Analysis

`evaluate_verbal` (`emotion_evidence.py`) checks:
1. **Explicit child corrections** (e.g., `"No, I'm not frustrated, actually I'm fine"`, `"नहीं मैं ठीक हूँ"`) -> clear the earlier cue and return `uncertain` with `requires_clarification=False`.
2. **Refusal to talk** (e.g., `"I don't want to talk"`) -> returns `uncertain` with `requires_clarification=False`.
3. **Questions about emotions** & **past-tense distancing** without present anchors -> prevents false positives from stories or curiosity.
4. **Negation** (English, Hindi, Hinglish) -> prevents `"I'm not sad"` from triggering `sadness`.
5. **Tentative cues** across English, Hindi (Devanagari), and Hinglish.

---

## 5. Acoustic Evidence Analysis

`evaluate_acoustic` consumes V3.1/V2-feature `AcousticObservation` as **supporting evidence only**:
- Never applies universal pitch or volume thresholds to infer emotions.
- Rejects `insufficient` and excludes `partial` observations from baseline comparison and emotion fusion.
- `AcousticBaselineManager` requires three good-quality observations, summarizes them with medians, keeps a rolling window of 15, and rejects outliers using median absolute deviation with feature-specific minimum tolerances.
- With trusted tenant and child identifiers, compares against the child's in-memory personalized baseline across sessions; otherwise it falls back to the session baseline. Energy, pitch variation, speaking rate and pause changes are phrased as deviations, not emotion labels.
- Personalized and session baselines are separate and do not mix across tenant/child/session keys. No raw audio is stored.
- Flags silent audio (`speech_duration_ms == 0`) when paired with high-arousal verbal cues as conflicting evidence.

---

## 6. Context Handling

`prepare_context` (`emotion_context.py`) retains at most `4` recent turns (`max_recent_turns=4`), strips empty text, truncates to 240 chars, and drops any turn whose `session_id` does not match the active session.

---

## 7. Evidence Fusion Approach

`MultimodalEmotionFusion` consumes independent source records; it does not average
their confidence values:
- A current explicit child report determines the reported feeling. Conflicting
  SER/Gemini cues remain recorded as conflicts and do not replace the report.
- A child correction invalidates the earlier inference and produces an uncertain,
  non-clarifying result so the rejected cue is not repeated.
- Acoustic measurements remain descriptive. Baseline-relative vocal activation is
  kept separate from emotional arousal; volume, pitch, and pauses do not map directly
  to discrete emotion labels.
- SER is eligible only with good-quality audio and supported English. It can support
  or conflict with other evidence, but an SER-only result is `uncertain`/`insufficient`
  rather than an emotional label.
- Gemini receives a bounded transcript, recent context, source summaries, and
  preliminary conflicts; raw audio is never sent. Its contextual result cannot
  override a clear current statement or correction.
- Missing observations remain unavailable. Ordinary text without an emotional cue is
  not converted into `neutral`; the engine may abstain.
- Conflicting inferred signals reduce certainty or trigger abstention. Source
  precedence is heuristic, not a validated reliability weighting scheme.

The backward-compatible `fuse_evidence` function delegates to the dedicated fusion
component for any existing internal callers.

---

## 8. Uncertainty Rules

- `confidence` remains a bounded heuristic/model score, not a calibrated probability.
- Output status distinguishes `supported`, `tentative`, `conflicting`,
  `insufficient`, and `uncertain`.
- Missing sources do not count as neutral or corroborating evidence. It is valid to
  return no emotional inference.
- Valence is an illustrative coordinate in `[-1, 1]`; arousal is an illustrative
  coordinate in `[0, 1]`. Both are optional and have explicit evidence-basis fields.
  Unsupported dimensions remain `None`; excitement does not imply positive valence,
  and distress does not imply high arousal.
- Acoustic `vocal_activation` is a relative delivery description, not emotional
  arousal. Neither dimension is clinically validated or calibrated.

---

## 9. Multilingual Limitations

- Supports English, Hindi (Devanagari), and Hinglish (code-switched).
- Deterministic rules are explicitly scoped to each script/vocabulary; unknown or unrecognized speech (`"..."`) falls back to `uncertain`.
- Nuanced sarcasm or idiomatic Hinglish relies on the optional Gemini structured analyzer (`providers.build_emotion_analyzer`).
- The optional SER model is English-only; non-English turns are excluded from SER inference and its output is never treated as a Hindi/Hinglish prediction.

---

## 10. Privacy and Safety Boundaries

- **Authoritative safety**: `safety.py` runs independently in `MindCareAssistant.llm_node` and `evaluate_capability`; emotion cues never suppress or alter `IMMEDIATE_DANGER` or `CONCERNING` handling.
- **No raw audio to Gemini**: The emotion provider receives text, bounded recent turns, structured verbal evidence, eligible SER summary, selected acoustic summary fields, and conflicts. Raw audio, child identity, and stored baseline summaries are not sent.
- **Local optional SER**: Good-quality bounded audio may be processed by the pinned Transformers model in a background thread. Inference audio is not uploaded; enabling SER downloads model files from Hugging Face. SER is disabled by default and is not constructed in Parent Buddy mode.
- **Transient-only cues**: Emotion cues are not persisted to the ASP.NET database. A guarded cue may inform `guidance()` inside the active child session; raw acoustic snapshots are not added to response-generation guidance and nothing is exposed to `parent_buddy` (`emotion_engine=None` in `parent_buddy`).
- **Baseline lifecycle**: Session baselines expire after 1 hour and are cleared on session close. Personalized summaries are held in process memory for at most 30 days and can be reset independently. The manager is capped at 500 tracks per scope and 15 observations per track; worker restarts and separate worker processes do not share these baselines.

---

## 11. Performance Measurements

- **Local fallback latency** (50 runs, synthetic `AcousticObservation`): `avg = 0.076 ms`, `max = 0.653 ms`.
- **Provider timeout**: `2.5 s` bounded `asyncio.wait_for`, falling back to local analysis on timeout, rate limit, or invalid JSON.
- **Memory**: Baseline observation histories are bounded to 15 summaries per track and 500 tracks per scope; recent turns remain bounded to 4.
- **Optional SER smoke test**: With Python 3.12, `torch 2.15.0+cpu`, and `transformers 4.57.6`, cached-model warm-up was about `2.02 s`; three inferences on a 2-second synthetic 16 kHz waveform took `533 ms`, `224 ms`, and `215 ms`, with about `770 MB` process peak RSS. These are pipeline timings only, not emotion-accuracy measurements or a production SLA.

---

## 12. Test Results

`voice-agent/tests/test_emotion_intelligence.py` plus the acoustic and MindCare regression suites cover:
- Verbal cues (sadness, excitement, frustration, nervousness, neutral), negation, past-tense, emotion questions, child corrections, sarcasm.
- Missing/partial/silent/conflicting acoustic observations, multi-observation personalized and session baselines, baseline-relative deviations, missing pitch, and explicit correction precedence.
- English, Hindi, Hinglish, and ambiguous inputs.
- Provider invalid schema, timeout, rate limit, NaN confidence, session isolation, concurrent sessions, cancellation, safety & `parent_buddy` isolation.
- The full voice-agent suite currently passes with `239 passed`; focused SER and multimodal cases cover local-model schema, default-off configuration, quality/language gates, timeout/failure handling, child corrections, source conflicts, and confidence caps.

---

## 13. Known Limitations

- `confidence` is an internal heuristic / model score, **not** a calibrated probability.
- Without live Gemini access (e.g., offline fallback), subtle sarcasm or novel Hinglish idioms default to `uncertain`.
- The optional English SER model was trained/evaluated on acted adult IEMOCAP speech. It is not validated for children, Hindi/Hinglish, or felt emotion; its dataset terms require separate legal review despite Apache-2.0 metadata on the model card.
- Personalized baselines are volatile process-local summaries, not durable records; restart or worker-replica changes reset or isolate them.

---

## 14. Response Guidance

`MindCareVoiceIntelligence.latest_emotion_cue` is consumed by `MindCareAssistant.prepare_turn` through `mindcare_prompts.turn_context` and `response_adapter.py`. Tone guidance does not include internal labels or confidence values. Current child words suppress stale-cue guidance; corrections are accepted without reintroducing the rejected feeling. `safety.py` remains authoritative.

---

## 15. Optional SER Model

The default provider is `superb/wav2vec2-base-superb-er`, pinned to revision
`441a7599c3b22107314dcbd9166621c5c83f2cc5`. It loads only when
`SER_ENABLED=true`, uses `trust_remote_code=False`, and runs locally through
`AsyncAcousticProcessor`. The provider rejects non-English, malformed, too-short,
oversized, clipped, or very quiet audio and returns a validated unavailable result
instead of changing speech behavior.

Install optional dependencies using `requirements-ser.txt`; see the root
[README](../README.md) for model comparison, setup, model-card references, and the
IEMOCAP licensing caveat. The optional dependencies are deliberately absent from the
base requirements.
