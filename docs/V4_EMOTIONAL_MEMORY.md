# Phase 4: Optional Emotional Memory

## Consent and scope

Emotional memory is default-off. It becomes active only when the child has assented
and the linked parent or guardian has separately consented. Either person can revoke;
revocation disables the feature and deletes all stored voice observations for that
child. Existing mood, journal, and assessment records retain their existing lifecycle.

The child controls assent in **My emotional memory**. The parent controls consent on
the owned child's details page. The parent page exposes consent state only, not the
child's emotional timeline.

## Data flow

- The ASP.NET API derives the child profile from the authorized Child Buddy voice
  session; callers cannot submit a child profile ID.
- Python sends only an eligible state, explicit/inferred origin, source-turn ID,
  evidence-strength/quality categories, uncertainty, and analysis-quality marker.
  It never sends transcript text or audio to the memory endpoint.
- An observation is accepted only for an active Child Buddy session, when both
  consents are present and the evidence is usable, good quality, moderate/strong, and
  not highly uncertain. Inferred neutral or SER-only cues are rejected.
- A unique `(voice session, source turn)` key makes retries idempotent. Explicit
  self-reports and tentative inferences remain separate records.
- Observations expire 30 days after creation. Timeline reads exclude expired entries,
  and a hosted retention worker physically deletes expired rows every six hours.
  Correction marks a matching active observation as corrected; the child can delete
  any voice observation from the timeline. Revoking consent clears all voice rows.
- Existing records are projected at read time rather than duplicated: mood values,
  only the journal's explicit emotion choice, and the original assessment pattern.
  Journal prose and model-derived journal sentiment are not copied into the timeline.

## Timeline and summaries

The timeline is child-only and bounded to 90 days per request, 50 rows per page, and
20 pages. Assessment results remain assessment context and are never translated into
emotion labels. Explicit reports and inferred voice cues display as separate sources.

Weekly repeated explicit patterns require the same value from the same source on at
least three distinct reporting days. Tentative cues are summarized separately and
are explicitly described as fallible, not self-reports. Daily summaries report only
recorded activity. Missing check-ins are never treated as evidence of a feeling.

The Child Buddy receives only a compact summary and a few recent source-projected
items when consent is active. It is instructed to treat this as incomplete, ask how
the child feels now, and not diagnose. Parent Buddy's context construction is unchanged
and does not receive the new voice-level timeline or summary.

## Verification and limitations

`DotNet_Project.Tests/EmotionalMemoryServiceTests.cs` covers consent, safe timeline
projection, pagination, pattern thresholds, correction/deletion, idempotency, and
expiry. `DotNet_Project.Tests/VoiceApiTests.cs` covers service-token-only writes and
Child Buddy/Parent Buddy separation. `voice-agent/tests/test_emotional_memory.py`
covers the payload boundary, evidence gates, corrections, and backend failure
handling.

This feature does not establish that inferred emotions are accurate, calibrated, or
valid for children. Tentative inferences are not clinical findings or safeguarding
signals. The 30-day policy applies only to new voice observations; it does not change
the retention policy for existing chat messages, journals, or assessments.
