"""Audio capture, trigger detection, and speech-to-text components."""

from voice_presenter.audio.capture import UtteranceCapture, list_input_devices
from voice_presenter.audio.stt import STTBackend, build_stt_backend
from voice_presenter.audio.triggers import SpokenTriggerGate, TriggerResult, WakeWordDetector

__all__ = [
    "STTBackend",
    "SpokenTriggerGate",
    "TriggerResult",
    "UtteranceCapture",
    "WakeWordDetector",
    "build_stt_backend",
    "list_input_devices",
]
