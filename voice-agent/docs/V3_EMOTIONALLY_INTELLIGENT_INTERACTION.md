# MindCare Voice Buddy — V3 Emotionally Intelligent Interaction (Consolidated Architecture)

## Overview

The V3 initiative adds privacy-preserving, non-clinical conversational and acoustic awareness to **Child Buddy** without altering MindCare's live LiveKit + Sarvam STT/TTS + Gemini + ASP.NET SQLite architecture.

| Phase | Module(s) | Responsibility |
|---|---|---|
| **V3.1 Acoustic Analysis** | `apps/agent/emotion/acoustic_*.py`, `MindCareAssistant.stt_node` | Non-blocking pure-NumPy extraction of duration, RMS energy, pauses, and pitch into bounded transient observations. |
| **V3.2 Emotion Intelligence Foundation** | Acoustic, SER, verbal, and context modules | Optional English-only local SER, descriptive acoustic evidence, deterministic verbal guards, and non-clinical uncertainty. |
| **V3.3 Multimodal Emotion Intelligence** | `multimodal_fusion.py`, `valence_arousal.py`, response adapter | Source-aware evidence, child self-report and correction priority, conflict abstention, optional illustrative dimensions, and private response guidance. See [V3_3_MULTIMODAL_EMOTION_INTELLIGENCE.md](V3_3_MULTIMODAL_EMOTION_INTELLIGENCE.md). |
| **V3.4 Hardening & Evaluation** | `telemetry.py`, cue TTL/expiry, idempotency, `evaluation/emotion/` | Session-scoped cue expiry, correction invalidation, bounded queues, reconnection buffer reset, structured telemetry, and synthetic English/Hindi/Hinglish logic evaluation. |

## Key Invariants
1. **Safety first**: `safety.py` and ASP.NET `VoiceSafetyService` always take precedence.
2. **Privacy by design**: No raw audio persistence, no permanent emotion profiles, and strict `parent_buddy` isolation.
3. **Graceful degradation**: Every V3 component is optional and bounded; failures fall back to normal voice conversation.
4. **No mind-reading**: A child’s clear statement outranks inferred signals; missing or conflicting evidence can abstain.
5. **No confidence calibration claim**: Model scores and rule-based confidence remain uncalibrated; valence/arousal values are illustrative only.
