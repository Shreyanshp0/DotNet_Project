from apps.agent.adaptive_engine import AdaptiveConversationEngine
from apps.agent.language import Language
from apps.agent.mindcare_client import (
    MindCareActivityFeedback,
    MindCareApiClient,
    MindCareMemoryItem,
    MindCareSessionContext,
)


def _memory(
    category: str,
    key: str,
    value: str,
    *,
    source_type: str = "UserStated",
    confidence: str = "Inferred",
) -> MindCareMemoryItem:
    return MindCareMemoryItem(
        category=category,
        key=key,
        value=value,
        source_type=source_type,
        confidence=confidence,
    )


def test_context_normalization_preserves_memory_provenance_and_activity_feedback() -> None:
    payload = MindCareApiClient._normalize_context_payload(
        {
            "sessionId": "s1",
            "role": "ChildBuddy",
            "userId": "u1",
            "memories": [
                {
                    "category": "CommunicationPreference",
                    "key": "support_style",
                    "value": "Prefers listening before suggestions",
                    "confidence": "Inferred",
                    "sourceType": "UserStated",
                }
            ],
            "activityFeedback": {
                "recentCompletedTitles": ["Breathing break"],
                "recentSkippedTitles": ["Grounding"],
                "unhelpfulOrSkippedCategories": ["Relaxation"],
            },
        }
    )
    context = MindCareSessionContext.model_validate(payload)

    assert context.memories[0].source_type == "UserStated"
    assert context.activity_feedback is not None
    assert context.activity_feedback.recent_completed_titles == ["Breathing break"]
    assert context.activity_feedback.recent_skipped_titles == ["Grounding"]
    assert context.activity_feedback.unhelpful_or_skipped_categories == ["Relaxation"]


def test_adaptive_guidance_uses_only_explicit_preferences_and_current_corrections() -> None:
    engine = AdaptiveConversationEngine()
    inferred = _memory(
        "CommunicationPreference",
        "support_style",
        "Prefers listening before suggestions",
        source_type="VoiceCandidate",
    )
    explicit = _memory(
        "CommunicationPreference",
        "support_style",
        "Prefers listening before suggestions",
    )

    assert "Listen first" not in engine.guidance(
        "I had a hard day.", "child_buddy", [inferred]
    )
    assert "Listen first" in engine.guidance(
        "I had a hard day.", "child_buddy", [explicit]
    )
    assert "Listen first" not in engine.guidance(
        "Actually, I'm okay, not frustrated.",
        "child_buddy",
        [explicit],
    )
    assert engine.guidance("I had a hard day.", "parent_buddy", [explicit]) == ""


def test_activity_selection_requires_explicit_intent_and_respects_provenance_age_and_feedback() -> None:
    engine = AdaptiveConversationEngine()

    assert engine.select_activity("I feel nervous.", "child_buddy", 12) is None
    assert engine.select_activity("I feel nervous.", "parent_buddy", 12) is None

    requested = engine.select_activity(
        "I feel nervous. What can I do?",
        "child_buddy",
        12,
    )
    assert requested is not None
    assert requested.capability == "breathing.start"

    inferred_grounding = _memory(
        "ActivityPreference",
        "preferred_activity",
        "Grounding",
        source_type="VoiceCandidate",
    )
    explicit_grounding = _memory(
        "ActivityPreference",
        "preferred_activity",
        "Grounding",
    )
    assert engine.select_activity(
        "I feel nervous. What can I do?",
        "child_buddy",
        12,
        [inferred_grounding],
    ).capability == "breathing.start"
    assert engine.select_activity(
        "I feel nervous. What can I do?",
        "child_buddy",
        12,
        [explicit_grounding],
    ).capability == "game.start"

    assert engine.select_activity(
        "Could you suggest a grounding activity?",
        "child_buddy",
        7,
    ) is None

    declined_breathing = _memory(
        "ActivityPreference",
        "declined_activity_breathing",
        "Does not want breathing exercises suggested",
    )
    assert engine.select_activity(
        "I feel nervous. What can I do?",
        "child_buddy",
        12,
        [declined_breathing],
    ).capability == "game.start"

    inferred_decline = _memory(
        "ActivityPreference",
        "declined_activity_breathing",
        "Does not want breathing exercises suggested",
        source_type="VoiceCandidate",
    )
    assert engine.select_activity(
        "I feel nervous. What can I do?",
        "child_buddy",
        12,
        [inferred_decline],
    ).capability == "breathing.start"


def test_activity_selector_avoids_recent_feedback_and_declined_offers() -> None:
    engine = AdaptiveConversationEngine()
    engine.note_suggested("breathing.start")
    engine.note_declined("breathing.start")

    alternative = engine.select_activity(
        "I feel stressed. What can I do?",
        "child_buddy",
        12,
    )
    assert alternative is not None
    assert alternative.capability == "game.start"

    engine = AdaptiveConversationEngine()
    unhelpful_breathing = MindCareActivityFeedback(
        recent_completed_titles=[],
        recent_skipped_titles=[],
        unhelpful_or_skipped_categories=["Relaxation"],
    )
    alternative = engine.select_activity(
        "I feel stressed. What can I do?",
        "child_buddy",
        12,
        feedback=unhelpful_breathing,
    )
    assert alternative is not None
    assert alternative.capability == "game.start"

    engine = AdaptiveConversationEngine()
    feedback = MindCareActivityFeedback(
        recent_completed_titles=["Breathing break"],
        recent_skipped_titles=[],
        unhelpful_or_skipped_categories=[],
    )
    alternative = engine.select_activity(
        "I feel stressed. What can I do?",
        "child_buddy",
        12,
        feedback=feedback,
    )
    assert alternative is not None
    assert alternative.capability == "game.start"


def test_activity_offer_uses_the_current_conversation_language() -> None:
    offer = AdaptiveConversationEngine().select_activity(
        "Could you suggest a grounding activity?",
        "child_buddy",
        12,
        language=Language.HINDI,
    )

    assert offer is not None
    assert "क्या आप" in offer.prompt(Language.HINDI)
