"""Audio capture, trigger detection, and speech-to-text components."""

from voice_presenter.audio.capture import UtteranceCapture, list_input_devices
from voice_presenter.audio.feedback import AudioFeedback, action_to_polish_phrase
from voice_presenter.audio.speaker import SpeakerVerifier
from voice_presenter.audio.stt import STTBackend, build_stt_backend
from voice_presenter.audio.triggers import SpokenTriggerGate, TriggerResult, WakeWordDetector

__all__ = [
    "AudioFeedback",
    "STTBackend",
    "SpeakerVerifier",
    "SpokenTriggerGate",
    "TriggerResult",
    "UtteranceCapture",
    "WakeWordDetector",
    "action_to_polish_phrase",
    "build_stt_backend",
    "list_input_devices",
]
