"""Adapt response tone without exposing internal labels or confidence scores."""

import re

from apps.agent.emotion.emotion_evidence import evaluate_verbal
from apps.agent.emotion.emotion_models import EmotionCueObservation

_TONE_GUIDANCE = {
    "sadness": (
        "Tone note: Be warm, acknowledge what the child said, listen before offering advice, "
        "and leave room for them to share more."
    ),
    "happiness": (
        "Tone note: Share the positive moment warmly and naturally without exaggerating."
    ),
    "anger": (
        "Tone note: Keep your wording calm, acknowledge the concern, and offer space rather than arguing."
    ),
    "frustration": (
        "Tone note: Acknowledge the effort, keep the reply concise, and offer one optional next step."
    ),
    "nervousness": (
        "Tone note: Use calm, short reassurance and offer one gentle, optional next step."
    ),
    "excitement": (
        "Tone note: Share the positive moment warmly and naturally without exaggerating."
    ),
}
_UNCERTAINTY = re.compile(
    r"\b(?:i\s+don'?t\s+know\s+what'?s\s+wrong|i\s+don'?t\s+know\s+how\s+i\s+feel|"
    r"not\s+sure\s+what\s+i\s+feel)\b",
    re.I,
)


def adapt_response_guidance(
    cue: EmotionCueObservation | None,
    *,
    session_id: str = "",
    corrected_recently: bool = False,
    emotion_history: list[EmotionCueObservation] | None = None,
    current_text: str = "",
) -> str:
    """Return private tone instructions, giving current words precedence over old cues."""
    current = evaluate_verbal(current_text) if current_text.strip() else None
    if corrected_recently and current is None:
        return ""
    if current is not None and current.corrected:
        return (
            "Tone note: Accept the child's correction, do not repeat or infer the rejected feeling, "
            "and continue from what they said instead."
        )
    if current is not None and current.explicit_self_report:
        if current.denied_state is not None:
            return (
                "Tone note: Accept the child's words, do not reintroduce a feeling they denied, "
                "and avoid asking them to confirm it."
            )
        return (
            "Tone note: Respond to the feeling the child stated in their words; acknowledge it "
            "without asking them to confirm or replacing it with another interpretation."
        )
    if current_text and _UNCERTAINTY.search(current_text):
        return (
            "Tone note: Do not name an emotion. Invite the child to share what feels most important "
            "with one gentle, optional question."
        )

    if cue is not None:
        if session_id and cue.session_id and cue.session_id != session_id:
            return ""
        if not cue.is_expired() and cue.analysis_quality != "insufficient":
            if cue.child_correction or cue.self_report_present:
                return ""
            if cue.possible_sarcasm:
                return (
                    "Tone note: Respond to the current words first; keep your tone warm and calm "
                    "without assuming positive phrasing is literal."
                )
            if cue.possible_state not in ("neutral", "uncertain") and cue.uncertainty != "high":
                note = _TONE_GUIDANCE.get(cue.possible_state, "")
                if note and cue.requires_clarification:
                    return f"{note} Do not announce an inference; make any check-in optional."
                return note

    if emotion_history and not corrected_recently:
        for past in reversed(emotion_history[-4:]):
            if session_id and past.session_id and past.session_id != session_id:
                continue
            if past.is_expired() or past.interpretation_status == "conflicting":
                continue
            if past.possible_sarcasm or past.possible_state in ("sadness", "frustration", "nervousness"):
                return (
                    "Tone note: Keep your tone warm, calm, and unhurried; do not infer or announce "
                    "a feeling that the child has not stated."
                )
    return ""
