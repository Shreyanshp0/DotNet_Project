"""Minimal V3.3 response adaptation helper for Child Buddy.

Produces tentative, non-clinical conversational tone guidance from active
EmotionCueObservation without revealing internal labels or overriding safety.
"""

from apps.agent.emotion.emotion_models import EmotionCueObservation

_TONE_GUIDANCE = {
    "sadness": (
        "Tone note: The child may be feeling low. Respond with extra warmth and gentle "
        "validation, avoid jumping straight to advice, and check in softly if helpful."
    ),
    "happiness": (
        "Tone note: The child may be feeling happy. Share their positive moment warmly "
        "without assuming more than they said."
    ),
    "anger": (
        "Tone note: The child may be feeling angry. Stay calm, acknowledge their words, "
        "and offer space rather than arguing or escalating."
    ),
    "frustration": (
        "Tone note: The child may be feeling frustrated. Acknowledge the effort warmly, "
        "avoid sounding pushy, and offer a small, optional next step."
    ),
    "nervousness": (
        "Tone note: The child may be feeling worried or nervous. Keep your tone calm, "
        "reassuring, and unhurried."
    ),
    "excitement": (
        "Tone note: The child may be feeling excited. Share their enthusiasm warmly "
        "without over-exaggerating."
    ),
}


def adapt_response_guidance(
    cue: EmotionCueObservation | None,
    *,
    session_id: str = "",
    corrected_recently: bool = False,
    emotion_history: list[EmotionCueObservation] | None = None,
) -> str:
    """Return tentative tone guidance for an active, non-expired child cue or recent mood arc, or ''."""
    if corrected_recently:
        return ""
    if cue is not None:
        if session_id and cue.session_id and cue.session_id != session_id:
            return ""
        if not cue.is_expired() and cue.analysis_quality != "insufficient":
            if cue.possible_sarcasm:
                return (
                    "Tone note: The child may be using sarcasm or humor to mask a tough moment. "
                    "Don't take positive words literally or sound overly cheerful—respond warmly and gently check in on how their day really went."
                )
            if cue.possible_state not in ("neutral", "uncertain") and cue.uncertainty != "high":
                note = _TONE_GUIDANCE.get(cue.possible_state, "")
                if note:
                    if cue.requires_clarification:
                        return f"{note} Phrase any check-in tentatively and respect if they correct you."
                    return note

    # Multi-turn mood arc continuity: if a recent cue in this session showed distress/sarcasm, keep tone calm
    if emotion_history:
        for past in reversed(emotion_history[-4:]):
            if session_id and past.session_id and past.session_id != session_id:
                continue
            if past.possible_sarcasm or past.possible_state in ("sadness", "frustration", "nervousness"):
                return (
                    "Tone note: Earlier in this conversation the child had a tough moment; "
                    "keep your tone warm, calm, and unhurried rather than overly peppy."
                )
    return ""
