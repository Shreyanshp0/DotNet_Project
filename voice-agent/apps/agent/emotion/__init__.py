"""Acoustic & Emotion Intelligence foundation for MindCare Voice Buddy (V3.1 & V3.2)."""

from apps.agent.emotion.acoustic_analyzer import AcousticAnalyzer, AsyncAcousticProcessor
from apps.agent.emotion.acoustic_config import AcousticConfig
from apps.agent.emotion.acoustic_models import AcousticObservation
from apps.agent.emotion.baseline_manager import AcousticBaselineManager, BaselineSnapshot
from apps.agent.emotion.emotion_config import EmotionConfig
from apps.agent.emotion.emotion_engine import EmotionAnalyzer, EmotionIntelligenceEngine
from apps.agent.emotion.emotion_models import (
    ConversationTurnContext,
    EmotionAnalysisInput,
    EmotionCueObservation,
    TranscriptInput,
)
from apps.agent.emotion.response_adapter import adapt_response_guidance
from apps.agent.emotion.ser_config import SERConfig
from apps.agent.emotion.ser_models import SERPrediction
from apps.agent.emotion.speech_emotion_provider import (
    SpeechEmotionProvider,
    TransformersSpeechEmotionProvider,
    get_ser_provider,
)
from apps.agent.emotion.telemetry import EmotionTelemetry

__all__ = [
    "AcousticAnalyzer",
    "AcousticConfig",
    "AcousticObservation",
    "AcousticBaselineManager",
    "AsyncAcousticProcessor",
    "BaselineSnapshot",
    "ConversationTurnContext",
    "EmotionAnalysisInput",
    "EmotionAnalyzer",
    "EmotionConfig",
    "EmotionCueObservation",
    "EmotionIntelligenceEngine",
    "SERConfig",
    "SERPrediction",
    "SpeechEmotionProvider",
    "TransformersSpeechEmotionProvider",
    "get_ser_provider",
    "EmotionTelemetry",
    "TranscriptInput",
    "adapt_response_guidance",
]
