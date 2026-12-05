# Phase 5: Adaptive MindCare Buddy

## Scope and privacy

Phase 5 adds deterministic, child-led communication and activity adaptation to the
existing Child Buddy. It reuses child-scoped AIMemory and action-plan feedback; it
does not add a preference database, model, or LLM pipeline.

The voice context exposes recent completed/skipped activity titles and unhelpful
categories as structured feedback only for Child Buddy. Parent Buddy does not receive
that structured child selector input. Existing parent-safe report and action-plan
context remains unchanged. Memory personalization is limited to items whose
`SourceType` is `UserStated` or whose confidence is `Confirmed`; inferred
voice/emotion candidates are not treated as preferences.

Explicit listening-first and breathing-avoidance statements can be stored in
child-scoped AIMemory for 90 days. The child can review, update, or delete memories
through the existing memory controls. No transcript or audio is stored by this
feature.

## Behavior

- The adaptive engine uses the current utterance, explicit corrections, age where
  known, explicit/confirmed preferences, recent activity feedback, active activity
  titles, and in-session offers/declines.
- Optional activities are offered only after a direct activity request or an
  explicit request for help with a stated feeling. An inferred emotion or vocal cue
  alone never triggers an activity offer.
- Optional offers ask permission, use the current English/Hindi/Hinglish language,
  and start only after the child accepts. A decline suppresses repeat offers during
  that session. Explicit direct activity requests retain the existing capability
  flow.
- Recent completed, skipped, active, or explicitly declined activities are avoided
  when choosing an optional offer. Negative feedback categories also steer the
  selector away from that activity category.
- Communication guidance favors listening when requested, respects current
  corrections over saved guidance, and keeps ordinary conversation from becoming a
  wellbeing check-in.
- Existing immediate-danger and uncertainty handling remains ahead of adaptive
  selection. Adaptation does not bypass capability authorization or confirmation.

The selector currently offers the existing gentle breathing and grounding
capabilities. Known ages below six are not offered breathing, and known ages below
eight are not offered grounding; an unknown age does not add an age gate.

## Verification

Focused Python checks cover provenance, correction precedence, explicit intent,
age gating, language, activity feedback, and decline/repetition handling:

```bash
cd voice-agent
.venv/bin/pytest -q tests/test_v5_adaptive_mindcare_buddy.py
```

Focused .NET checks cover extraction, bounded activity feedback, and Child Buddy /
Parent Buddy context separation:

```bash
dotnet test DotNet_Project.Tests/DotNet_Project.Tests.csproj --no-restore \
  --filter "FullyQualifiedName~AIPersonalizationPhase3Tests|FullyQualifiedName~WorkflowAndMemoryH6Tests|FullyQualifiedName~VoiceContextIntegrationTests"
```

This is a small rule-based selector, not clinical advice or a learned model. Its
activity catalog is intentionally limited to the two existing capabilities; new
activities should not be inferred from emotion labels alone.
