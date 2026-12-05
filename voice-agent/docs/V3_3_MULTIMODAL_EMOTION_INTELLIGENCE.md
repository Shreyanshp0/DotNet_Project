# MindCare Voice Buddy — V3.3 Multimodal Emotion Intelligence

## Scope and safety

This phase adds source-aware, transient evidence handling for Child Buddy. It is not
a clinical assessment, a calibrated emotion-recognition system, or a mechanism for
notifying parents. Safety classification remains independent and authoritative.
Parent Buddy does not initialize or receive this pipeline.

## 1. Architecture

```text
Finalized Child Buddy turn
  ├─ transcript + bounded recent turns
  ├─ turn-matched acoustic summary (descriptive only)
  └─ optional local English SER prediction (good-quality audio only)
          │
          ▼
  EmotionIntelligenceEngine
    ├─ local verbal/self-report assessment
    ├─ source and quality gates
    ├─ optional bounded Gemini contextual interpretation
    ├─ MultimodalEmotionFusion
    └─ optional valence/arousal + separate vocal-activation description
          │
          ▼
  transient EmotionCueObservation → private response tone guidance
```

Fusion and optional Gemini analysis run in the existing background voice-intelligence
worker. The LiveKit event loop, STT, TTS, and safety classifier do not depend on
emotion analysis succeeding.

## 2. Evidence sources

`EmotionCueObservation.evidence_sources` records each source separately with
availability, quality, source ID, timestamp, turn ID, optional state, and optional
confidence plus its kind. A score from one source is not treated as comparable to a
score from another.

| Source | Meaning | Gate / treatment |
|---|---|---|
| Acoustic | Relative vocal measurements, pauses, and quality | Descriptive only; partial/insufficient data is not emotion evidence |
| SER | Four-class local model score | Current pinned SUPERB model, good-quality English audio only; supporting signal, never a sole final classifier |
| Verbal | Deterministic analysis of the current transcript | Negation, past reference, questions, refusal, and corrections are handled before fusion |
| Self-report | Child's direct statement, denial, or correction | Highest precedence for what the child says they feel; no model may overwrite it |
| Gemini | Structured linguistic and contextual interpretation | Optional; receives no audio and cannot override a clear current statement |
| Context | Up to four bounded turns from this session and an optional prior cue | Secondary context only; cannot outweigh the current statement |

Evidence and conflicts are transient in-process objects. Transcript/audio processing
does not add an emotional profile or persistent timeline.

## 3. Fusion and conflict rules

`MultimodalEmotionFusion` applies source-specific gates and precedence rather than
averaging confidence values:

1. A direct current self-report is retained when SER or Gemini disagrees. The
   disagreement is recorded and uncertainty increases; the child is not asked to
   repeat a feeling they already stated.
2. A correction clears the inferred cue. For example, “No, I'm not sad. I'm just
   tired” returns an uncertain, non-clarifying result rather than reintroducing
   sadness or claiming the child is neutral.
3. If verbal/contextual interpretations conflict without a direct report, fusion
   abstains to `uncertain`.
4. SER cannot independently select a final emotion. SER without grounded verbal or
   contextual support is `insufficient`/`uncertain`.
5. Poor audio rejects SER and limits acoustic use. Missing evidence is represented as
   unavailable, never as neutral.
6. Acoustic activation may differ from the words, but it does not contradict a child's
   stated feeling by itself. Loudness, quietness, or vocal energy is not an anger or
   sadness label.
7. Conversation context and an earlier cue are secondary. They cannot override a
   clear current statement.

Output distinguishes `supported`, `tentative`, `conflicting`, `insufficient`, and
`uncertain`. No emotional inference is an acceptable result.

## 4. Valence and arousal

`ValenceArousalObservation` complements, but does not replace, discrete emotion
labels:

- Valence is an illustrative coordinate in `[-1.0, 1.0]` (negative to positive).
- Arousal is an illustrative coordinate in `[0.0, 1.0]` (low to high activation).
- Either dimension may be `None`. Each present value must identify its evidence
  basis, and Pydantic rejects out-of-range and non-finite values.
- Direct verbal examples use small heuristic anchors: happiness `+0.65`, sadness
  `-0.65`, anger `-0.55`, frustration `-0.45`, nervousness `-0.35`, and an explicit
  “fine/okay” report `0.0`. These are interface coordinates, not validated scales.
- Arousal is populated from explicit activation words such as “calm” (`0.2`) or
  “energetic” (`0.8`); otherwise it remains unknown unless Gemini provides a
  grounded value and basis. The system does not assume excitement has positive
  valence or that distress has high arousal.
- `vocal_activation` is a separate baseline-relative description
  (`lower_than_baseline`, `typical`, `higher_than_baseline`, `mixed`, or
  `unavailable`). It is not emotional arousal.

Neither the dimensions nor the model's softmax score are calibrated or clinically
validated.

## 5. Confidence and uncertainty

Existing confidence values remain bounded heuristic/model scores. SER's configured
minimum eligibility score and caps are operational gates, not calibration. Fusion
does not average values across sources. Contradictions produce a conflict status or
abstention; missing or rejected sources stay missing or rejected. The synthetic
evaluation suite measures rule behavior only and cannot establish reliability
diagrams, ECE, Brier score, or real-world accuracy.

## 6. Gemini's role and request shape

The existing structured Gemini provider is reused; no additional model or inference
provider is added. Its compact JSON request may contain the current transcript and
language, bounded same-session turns, verbal/self-report summary, eligible SER
summary and uncertainty, selected good-quality acoustic fields, an optional prior
cue, and preliminary conflicts. It never contains raw audio, child identity, or
baseline histories.

Gemini provides context-sensitive interpretation, not the only classifier. Its
Pydantic response is validated; state and dimension estimates require sufficient
confidence plus verbal or contextual grounding. Invalid, timed-out, ungrounded, or
unavailable responses fall back to local gates. Valence/arousal fields are optional,
range-checked, and require an explicit verbal/context basis. Prior cues expire after
two minutes.

## 7. Child corrections and response adaptation

The current transcript is checked before stale tone guidance or proactive cue-based
offers are used. A direct statement is acknowledged without a redundant emotion
question; a correction suppresses and clears the earlier cue. Uncertain speech does
not cause the response adapter to announce an inferred label.

Response guidance is private prompt guidance about warmth, pacing, and whether to
offer one optional next step. It contains no internal emotion labels or confidence
values. It does not modify safety decisions or the Parent Buddy context.

## 8. Privacy and safeguarding

- No raw audio is persisted or sent to Gemini by this feature; local SER inference
  remains on-device/worker-host.
- Emotion observations, source summaries, and prior cues are transient and
  session-scoped. The queue is bounded, recent context remains capped at four turns,
  and session close clears pending SER results.
- Parent Buddy receives no emotion engine, audio processor, or child emotion cues.
- Inferred emotions are not diagnoses, are not exposed in parent-facing interfaces,
  and do not trigger safeguarding decisions or notifications.
- Existing independent safety handling remains authoritative.

## 9. Performance and reliability

- Existing acoustic queue remains bounded (8 items); the turn-intelligence queue is
  bounded to 32 items and drops the oldest pending analysis turn with a warning when
  overloaded. The underlying conversation persistence path is unchanged.
- Acoustic extraction, local SER warm-up/inference, and emotion analysis stay outside
  the LiveKit response event loop. SER inference is deduplicated by turn ID and
  remains subject to its existing timeout.
- Gemini context analysis remains bounded by the existing 2.5-second emotion
  provider timeout. Provider failures fall back to local evidence or abstention.
- Model reuse, default-off SER, and all existing voice/session contracts are
  preserved. No new runtime dependency was introduced.

The existing synthetic benchmark covers software-path overhead, not production
concurrency or emotion accuracy. Representative real-time load testing remains
future work.

## 10. Tests

Run the voice-agent suite from `voice-agent/`:

```bash
.venv/bin/python -m pytest
```

Focused multimodal coverage lives in `tests/test_multimodal_emotion.py`; existing
emotion, SER, hardening, and worker suites cover timeouts, fallback, session/role
isolation, expired cues, and the unchanged safety path. The current full suite passes
with `239 passed`. Tests use mock Gemini/model outputs and do not download SER weights
or call live APIs.

## 11. Implemented versus future research

**Implemented:** source-typed transient evidence; explicit report/correction
precedence; conflict handling and abstention; optional valence/arousal coordinates;
separate descriptive vocal activation; structured Gemini contextual interpretation;
private response guidance; bounded processing; and deterministic offline tests.

**Not established / future research:** calibration, real-world child-speech validity,
Hindi/Hinglish SER, model fine-tuning or replacement, clinical usefulness, commercial
dataset rights, and performance under production concurrency. The current
`superb/wav2vec2-base-superb-er` model and revision are unchanged in this phase.
