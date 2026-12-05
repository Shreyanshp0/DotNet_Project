# MindCare Voice Agent

This directory contains MindCare's Python real-time voice service: a LiveKit worker
for Child Buddy and Parent Buddy, plus a small FastAPI service for voice sessions and
approved knowledge retrieval. It is one component of the larger MindCare product, whose
main web application and authoritative user, child, journal, chat, and wellbeing data
are in the repository's ASP.NET Core application.

> **Safety:** MindCare Buddy is a supportive, non-clinical tool. Acoustic and emotion
> outputs are tentative conversation cues, not diagnoses, mental-health assessments,
> or emergency monitoring.

## What this service does

- Supports Child Buddy and Parent Buddy in English, Hindi, and Hinglish.
- Uses LiveKit for real-time audio, Sarvam for speech recognition and synthesis, and
  Gemini for conversational responses.
- Keeps turn analysis in background workers so it does not block speech generation.
- Uses deterministic safety checks and role-scoped context. Parent Buddy does not use
  the child emotion engine.
- For Child Buddy, combines bounded acoustic descriptions, optional local SER, verbal
  evidence, recent conversation context, and optional Gemini contextual interpretation.
  Real-time cues remain transient. Optional long-term memory requires separate child
  assent and parent/guardian consent; SER is disabled by default.

```mermaid
flowchart LR
    C["MindCare voice client"] <-->|audio| LK["LiveKit"] <--> W["Python voice worker"]
    W --> STT["Sarvam STT"]
    STT --> LLM["Gemini response"]
    LLM --> TTS["Sarvam TTS"]
    TTS --> W
    W -. "authorized context / memory adapter" .-> NET["ASP.NET Core MindCare API"]
    W -. "background, child mode only" .-> A["Bounded acoustic analysis"]
    A -. "optional, English only" .-> SER["Local Wav2Vec2 SER"]
    STT -. "transcript + bounded context" .-> E["Independent evidence assessment"]
    A --> E
    SER --> E
    E -. "structured evidence only; no raw audio" .-> GC["Gemini contextual interpretation"]
    E --> F["Source-aware, transient fusion"]
    GC --> F
    F --> VA["Cue + optional valence/arousal"]
```

The optional SER path reuses the bounded per-turn PCM queue. Audio is analyzed locally;
raw audio is not sent to Gemini or to the model host. Only good-quality, sufficiently
long English audio is eligible. Acoustic measurements describe delivery and do not
become emotion labels. Explicit child reports and corrections take precedence;
contradictory evidence lowers certainty or leads to abstention, and SER cannot determine
an emotional interpretation by itself. Missing evidence is not treated as neutral.
Valence/arousal coordinates are optional and illustrative, not calibrated measures.
Cues remain transient unless they pass the explicit opt-in persistence gate. Saved
observations contain only a bounded state, source turn reference, evidence category,
and timestamps; transcripts and audio are not copied. Parent Buddy does not receive
the child emotional-memory context.

The ASP.NET application owns consent, persistence, timeline projections, corrections,
and expiry. Python submits eligible Child Buddy cues through the session-authorized
API and degrades gracefully when that API is unavailable. See
[`V4_EMOTIONAL_MEMORY.md`](docs/V4_EMOTIONAL_MEMORY.md) for the policy and data-flow
details. The Python service does not replace the main MindCare application or its data
store.

## Local development

### Requirements

- Python 3.12
- A LiveKit server or LiveKit Cloud project
- Sarvam and Gemini API credentials for live STT/TTS and conversational responses
- The ASP.NET Core application for the full MindCare product; the Python service can
  also be run independently for development

### Install and configure

From this directory:

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
cp .env.example .env
```

Set the LiveKit URL and credentials, `SARVAM_API_KEY`, `GEMINI_API_KEY`, and
`MINDCARE_SERVICE_TOKEN` in `.env`. Configure `MINDCARE_API_BASE_URL` for the
ASP.NET application when its voice endpoints are available. Never commit `.env`.

Run the local LiveKit server, FastAPI service, and agent in separate terminals:

```bash
livekit-server --dev
.venv/bin/uvicorn apps.api.main:app --port 8000
.venv/bin/python -m apps.agent.main dev
```

The Python API health check is `http://127.0.0.1:8000/health`. Its knowledge index is
warmed in the background on startup. Start the ASP.NET Core application separately
using the repository-root instructions. `scripts/start.sh` is a convenience launcher
for the Python workspace's local browser demo; it is not the main MindCare web
application.

### Tests

```bash
.venv/bin/python -m pytest
```

The test suite includes offline tests for the voice worker, mode isolation, safety,
acoustic analysis, emotion fusion, optional SER, and deterministic Child Buddy
personalization. The SER tests use a fake provider and do not download model weights.

## Optional speech-emotion recognition

### Model choice and limitations

Three English candidates were compared. Reported scores below come from their model
cards and use different evaluation protocols; they are not directly comparable.

| Candidate | Language, data, and card result | Weight license and dataset caveat | Footprint and speed | Decision |
|---|---|---|---|---|
| [`superb/wav2vec2-base-superb-er`](https://huggingface.co/superb/wav2vec2-base-superb-er) | English; IEMOCAP; four labels (`neu/hap/ang/sad`); Transformers session-1 accuracy 0.6258 | Model card declares Apache-2.0; IEMOCAP has separate access and use terms | 378 MB checkpoint; about 757 MB repository storage; warm CPU inference measured below | Selected: smallest measured option with a standard Transformers interface |
| [`speechbrain/emotion-recognition-wav2vec2-IEMOCAP`](https://huggingface.co/speechbrain/emotion-recognition-wav2vec2-IEMOCAP) | English; IEMOCAP; card reports 78.7% accuracy (75.3 average) | Model card declares Apache-2.0; same IEMOCAP caveat | About 378 MB repository storage; no local timing measured | Not selected: requires custom model code and a SpeechBrain development install; score is not comparable |
| [`ehcalabres/wav2vec2-lg-xlsr-en-speech-emotion-recognition`](https://huggingface.co/ehcalabres/wav2vec2-lg-xlsr-en-speech-emotion-recognition) | English; RAVDESS; eight labels; card reports 0.8223 evaluation accuracy | Model card declares Apache-2.0; RAVDESS has separate licensing and commercial terms | 316.5M parameters; about 1.27 GB per F32 checkpoint and roughly 5.06 GB stored in the repository; no local timing measured | Not selected: substantially larger, with limited evaluation and intended-use detail |

The selected model's Hugging Face card declares Apache-2.0 metadata and its revision is
pinned in configuration. That metadata does **not** establish downstream rights for
training data. The model was trained using IEMOCAP; USC requires users to request the
dataset and accept its separate release terms, which restrict use. Obtain legal review
before commercial use or redistribution. RAVDESS likewise has separate dataset terms
and its official page describes commercial licensing; a model card's weight license
does not replace dataset clearance.

These are acted-adult English datasets. They do not establish validity for children,
Hindi, Hinglish, or a particular child's internal feelings. SER is therefore
experimental; this repository does not claim clinical or child-speech validity and
does not report emotion accuracy on real MindCare users.

### Enable it

Install the CPU PyTorch build first, then the optional requirements:

```bash
.venv/bin/python -m pip install --index-url https://download.pytorch.org/whl/cpu 'torch>=2.6,<3'
.venv/bin/python -m pip install -r requirements-ser.txt
```

For CUDA, install the PyTorch build matching the host from the
[official PyTorch selector](https://pytorch.org/get-started/locally/) before installing
`requirements-ser.txt`. SER dependencies are optional and are not added to the base
`requirements.txt`.

Set these in `.env`:

```dotenv
SER_ENABLED=true
SER_DEVICE=cpu
```

The model is loaded once per worker process in a background thread when an enabled
Child Buddy voice session starts. The pinned weights are downloaded from Hugging Face
to its local cache; inference itself is local. Model loading or inference never blocks
the LiveKit event loop. If the first turn arrives before warm-up finishes, times out,
is non-English, is poor quality, or is outside the configured duration, that turn gets
no SER evidence. STT, TTS, Gemini, and Parent Buddy behavior are unchanged.

Settings are defined in `packages/core/config.py` and listed in `.env.example`:

| Setting | Default | Purpose |
|---|---:|---|
| `SER_ENABLED` | `false` | Master opt-in; disabled unless explicitly enabled |
| `SER_MODEL_ID` / `SER_MODEL_REVISION` | SUPERB model / pinned commit | Model source and immutable revision |
| `SER_DEVICE` | `cpu` | `cpu`, `cuda`, or `auto` |
| `SER_TIMEOUT_SECONDS` | `2.0` | Per-turn background prediction timeout |
| `SER_MIN_AUDIO_DURATION_MS` | `1200` | Reject shorter segments |
| `SER_MAX_AUDIO_DURATION_MS` | `8000` | Bound model input length |
| `SER_MIN_CONFIDENCE` | `0.55` | Lower-confidence outputs are not used in fusion |

The model's four labels map to neutral, happiness, anger, and sadness. Its score is
un-calibrated supporting evidence only; an SER-only signal yields an uncertain or
insufficient result, never a final emotion label. A child's explicit statement is
preserved when models disagree, and a correction clears the earlier cue. See the
multimodal architecture document for source handling and response adaptation.

### Local CPU smoke benchmark

On Python 3.12 with `torch 2.15.0+cpu` and `transformers 4.57.6`, a cached-model
warm-up took about 2.02 s. Three inferences on a 2-second synthetic 16 kHz waveform
took 533 ms, 224 ms, and 215 ms; process peak RSS was about 770 MB. The first timing
includes one-time setup. This is a pipeline/performance smoke test only: the synthetic
signal does not validate emotion accuracy, and the numbers are not a production SLA.

## Further reading

- [MindCare product overview](../README.md)
- [Voice integration and current API status](../docs/MINDCARE_VOICE_AGENT_PHASE_A.md)
- [Acoustic analysis](docs/V3_1_ACOUSTIC_ANALYSIS.md)
- [Emotion intelligence and SER fusion](docs/V3_2_EMOTION_INTELLIGENCE.md)
- [Multimodal emotion intelligence (Phase 3)](docs/V3_3_MULTIMODAL_EMOTION_INTELLIGENCE.md)
- [IEMOCAP release terms](https://sail.usc.edu/iemocap/iemocap_release.htm)
- [IEMOCAP release-form license](https://sail.usc.edu/iemocap/Data_Release_Form_IEMOCAP.pdf)
- [RAVDESS dataset and licensing](https://zenodo.org/records/1188976)
