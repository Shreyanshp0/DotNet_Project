"""Deterministic, child-led communication and activity adaptation."""

import re
from collections import deque
from dataclasses import dataclass

from apps.agent.emotion.emotion_evidence import evaluate_verbal
from apps.agent.language import Language
from apps.agent.mindcare_client import (
    AgentMode,
    MindCareActivityFeedback,
    MindCareMemoryItem,
)


@dataclass(frozen=True)
class ActivityOffer:
    capability: str
    category: str
    names: tuple[str, ...]
    parameters: dict[str, str | int]
    prompts: dict[Language, str]

    def prompt(self, language: Language) -> str:
        return self.prompts.get(language, self.prompts[Language.ENGLISH])


_ACTIVITIES = (
    ActivityOffer(
        capability="breathing.start",
        category="Relaxation",
        names=("breathing", "breath", "relaxation"),
        parameters={"style": "Gentle", "durationMinutes": 3},
        prompts={
            Language.ENGLISH: "Would you like to try a short breathing exercise together? It may give you a moment to pause, and it's completely okay to skip it.",
            Language.HINDI: "क्या आप साथ में एक छोटा साँस लेने का अभ्यास करना चाहेंगे? इससे थोड़ा ठहराव मिल सकता है, और इसे छोड़ना भी बिल्कुल ठीक है।",
            Language.HINGLISH: "Kya aap saath mein ek short breathing exercise try karna चाहेंगे? Isse थोड़ा pause मिल सकता है, और skip करना भी बिल्कुल ठीक है।",
        },
    ),
    ActivityOffer(
        capability="game.start",
        category="Emotional Awareness",
        names=("grounding", "5 senses", "5-4-3-2-1"),
        parameters={"gameType": "Grounding"},
        prompts={
            Language.ENGLISH: "Would you like to try a quick 5-senses grounding activity? It can help bring attention to what's around you, and you can skip it if you'd rather not.",
            Language.HINDI: "क्या आप पाँच इंद्रियों वाली एक छोटी grounding गतिविधि करना चाहेंगे? इससे आसपास की चीज़ों पर ध्यान देने में मदद मिल सकती है, और आप चाहें तो मना कर सकते हैं।",
            Language.HINGLISH: "Kya aap ek quick 5-senses grounding activity try karna चाहेंगे? Isse aas-paas par ध्यान देने में मदद मिल सकती है, aur aap चाहें तो skip कर सकते हैं।",
        },
    ),
)

_LISTENING_REQUEST = re.compile(
    r"\b(?:just listen|listen first|i just need to vent|i just want to talk|i only want to talk|"
    r"don't give (?:me )?advice|do not give (?:me )?advice|no advice|"
    r"not looking for solutions|बस सुनो|सिर्फ सुनो|सलाह मत दो|bas suno|sirf suno)\b",
    re.I,
)
_LISTENING_PREFERENCE = re.compile(r"\b(?:listen|listening|no advice|before suggestions)\b", re.I)
_ADVICE_REQUEST = re.compile(
    r"\b(?:what should i do|what can i do|any advice|give me advice|"
    r"any suggestions|suggest something|help me decide|क्या करूँ|kya karoon)\b",
    re.I,
)
_CALM_REQUEST = re.compile(
    r"\b(?:help me calm down|i want to calm down|help me relax|"
    r"i need to relax|calming activity|relaxing activity|breathe with me|"
    r"grounding activity|5 senses)\b",
    re.I,
)
_ACTIVITY_REQUEST = re.compile(
    r"\b(?:suggest|recommend|try|do|start)\b.*\b(?:activity|exercise|breathing|grounding)\b|"
    r"\b(?:activity|exercise|breathing|grounding)\b.*\b(?:suggest|recommend|try|do|start)\b",
    re.I,
)
_ENCOURAGEMENT_REQUEST = re.compile(
    r"\b(?:i want to try|i'm trying|i am trying|i finished|i completed|"
    r"i made progress|help me get started|small step|my goal)\b",
    re.I,
)
_NO_ACTIVITY = re.compile(
    r"\b(?:no activity|don't want (?:an activity|to do an exercise)|"
    r"do not want (?:an activity|to do an exercise)|no exercises please)\b",
    re.I,
)
_HELP_WITH_FEELINGS = re.compile(
    r"\b(?:help me|what should i do|what can i do|any suggestions|any advice)\b|"
    r"(?:क्या करूँ|क्या करूं|क्या कर सकता हूँ|क्या कर सकती हूँ)|"
    r"\b(?:kya karoon|kya karu|kya kar sakta hoon|kya kar sakti hoon)\b",
    re.I,
)
_STATED_FEELING = re.compile(
    r"\b(?:i(?:'m| am)\s+(?:feeling\s+)?(?:stressed|anxious|nervous|worried|sad|upset|"
    r"frustrated|scared|overwhelmed)|i\s+feel(?:ing)?\s+(?:stressed|anxious|nervous|"
    r"worried|sad|upset|frustrated|scared|overwhelmed))\b|"
    r"(?:मैं\s+(?:बहुत\s+)?(?:परेशान|चिंतित|घबराया|घबराई)\s+हूँ|"
    r"मुझे\s+(?:तनाव|घबराहट|चिंता)\s+हो\s+रही)|"
    r"\b(?:main\s+(?:bahut\s+)?(?:pareshan|chintit|ghabraya|ghabrayi)\s+hoon|"
    r"mujhe\s+(?:tanaav|ghabrahat|tension)\s+ho\s+rahi)\b",
    re.I,
)


class AdaptiveConversationEngine:
    """Uses current intent and explicit preferences, never an inferred cue alone."""

    def __init__(self) -> None:
        self._recently_suggested: deque[str] = deque(maxlen=6)
        self._recently_declined: deque[str] = deque(maxlen=6)

    def guidance(
        self,
        text: str,
        mode: AgentMode,
        memories: list[MindCareMemoryItem] | None = None,
        language: Language = Language.ENGLISH,
    ) -> str:
        if mode != "child_buddy":
            return ""

        current = evaluate_verbal(text, language.value)
        if current.corrected:
            strategy = (
                "Accept the child's correction as authoritative. Do not repeat the rejected "
                "interpretation; continue from what the child says now."
            )
        elif _LISTENING_REQUEST.search(text) or self._prefers_listening(memories):
            strategy = (
                "Listen first: reflect the child's words, do not rush into advice or activities, "
                "and ask at most one gentle, open question."
            )
        elif _CALM_REQUEST.search(text):
            strategy = (
                "Use a calm, grounded style with short sentences. Offer one optional next step "
                "only if requested; do not assume an exercise is wanted."
            )
        elif _ADVICE_REQUEST.search(text) or _HELP_WITH_FEELINGS.search(text):
            strategy = (
                "Be supportive and practical: acknowledge the request, give at most one small "
                "next step, and keep any follow-up question optional."
            )
        elif _ENCOURAGEMENT_REQUEST.search(text):
            strategy = (
                "Be encouraging without exaggerated praise. Recognize effort and suggest one "
                "small achievable next step only when useful."
            )
        else:
            strategy = (
                "Use a curious, conversational style. Do not turn ordinary conversation into a "
                "wellbeing check-in; ask a follow-up only when it fits naturally."
            )

        if self._prefers_short_replies(memories):
            strategy += " Keep the reply especially brief, in one or two short sentences."
        return f"Adaptive conversation guidance: {strategy}"

    def select_activity(
        self,
        text: str,
        mode: AgentMode,
        age: int | None,
        memories: list[MindCareMemoryItem] | None = None,
        feedback: MindCareActivityFeedback | None = None,
        active_activities: list[str] | None = None,
        language: Language = Language.ENGLISH,
    ) -> ActivityOffer | None:
        if mode != "child_buddy" or not text.strip() or _NO_ACTIVITY.search(text):
            return None

        current = evaluate_verbal(text, language.value)
        if current.corrected:
            return None
        requested = bool(
            _CALM_REQUEST.search(text)
            or _ACTIVITY_REQUEST.search(text)
            or (_STATED_FEELING.search(text) and _HELP_WITH_FEELINGS.search(text))
        )
        if _LISTENING_REQUEST.search(text) or not requested:
            return None

        preferences = self._explicit_preferences(memories)
        preferred = next(
            (
                item.value.lower()
                for item in preferences
                if item.category.casefold() == "activitypreference"
                and item.key.casefold() == "preferred_activity"
            ),
            "",
        )
        avoided_names = {
            name
            for item in preferences
            if item.category.casefold() == "activitypreference"
            and item.key.startswith("declined_activity_")
            for name in self._names_in(item.value)
        }
        avoided_categories = {
            category.lower()
            for category in (
                feedback.unhelpful_or_skipped_categories if feedback is not None else []
            )
        }
        avoided_titles = [
            *(feedback.recent_completed_titles if feedback is not None else []),
            *(feedback.recent_skipped_titles if feedback is not None else []),
            *(active_activities or []),
        ]
        avoided_names.update(name for title in avoided_titles for name in self._names_in(title))
        avoided_names.update(self._recently_suggested)
        avoided_names.update(self._recently_declined)

        requested_text = text.lower()
        if any(name in requested_text for name in ("ground", "5 senses", "5-4-3-2-1")):
            requested_capability = "game.start"
            ordered = sorted(_ACTIVITIES, key=lambda a: a.capability != "game.start")
        elif "breath" in requested_text or "calm" in requested_text or "relax" in requested_text:
            requested_capability = "breathing.start"
            ordered = sorted(_ACTIVITIES, key=lambda a: a.capability != "breathing.start")
        elif preferred:
            requested_capability = None
            ordered = sorted(
                _ACTIVITIES,
                key=lambda a: not any(name in preferred for name in a.names),
            )
        else:
            requested_capability = None
            ordered = list(_ACTIVITIES)

        for activity in ordered:
            if requested_capability and activity.capability != requested_capability:
                continue
            if age is not None and (age < (6 if activity.capability == "breathing.start" else 8) or age > 25):
                continue
            if activity.category.lower() in avoided_categories:
                continue
            if activity.capability in self._recently_suggested or activity.capability in self._recently_declined:
                continue
            if any(name in avoided_names for name in activity.names):
                continue
            return activity
        return None

    def note_suggested(self, capability: str) -> None:
        if capability in {activity.capability for activity in _ACTIVITIES} and capability not in self._recently_suggested:
            self._recently_suggested.append(capability)

    def note_declined(self, capability: str) -> None:
        if capability in {activity.capability for activity in _ACTIVITIES} and capability not in self._recently_declined:
            self._recently_declined.append(capability)

    def activity_for(self, capability: str) -> ActivityOffer | None:
        return next((activity for activity in _ACTIVITIES if activity.capability == capability), None)

    @staticmethod
    def _explicit_preferences(
        memories: list[MindCareMemoryItem] | None,
    ) -> list[MindCareMemoryItem]:
        return [
            item
            for item in memories or []
            if item.source_type.casefold() == "userstated"
            or item.confidence.casefold() == "confirmed"
        ]

    @classmethod
    def _prefers_listening(cls, memories: list[MindCareMemoryItem] | None) -> bool:
        return any(
            item.category.casefold() == "communicationpreference"
            and item.key.casefold() == "support_style"
            and _LISTENING_PREFERENCE.search(item.value)
            for item in cls._explicit_preferences(memories)
        )

    @classmethod
    def _prefers_short_replies(cls, memories: list[MindCareMemoryItem] | None) -> bool:
        return any(
            item.category.casefold() == "communicationpreference"
            and item.key.casefold() == "reply_length"
            and "short" in item.value.casefold()
            for item in cls._explicit_preferences(memories)
        )

    @staticmethod
    def _names_in(value: str) -> set[str]:
        lowered = value.casefold()
        return {
            name
            for activity in _ACTIVITIES
            for name in activity.names
            if name in lowered
        }
