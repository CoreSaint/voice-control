"""Local and HTTP Speech-to-Text backends optimized for Polish and English."""

from __future__ import annotations

import io
import wave
from abc import ABC, abstractmethod

import httpx
import numpy as np

from voice_presenter.config import STTConfig


class STTBackend(ABC):
    """Speech-to-text interface accepting 16kHz mono float32 numpy arrays."""

    @abstractmethod
    def transcribe(self, audio_f32: np.ndarray, sample_rate: int = 16000) -> str:
        """Transcribe a spoken utterance to text."""


def _encode_wav_bytes(audio_f32: np.ndarray, sample_rate: int) -> bytes:
    pcm16 = np.clip(audio_f32 * 32767.0, -32768, 32767).astype(np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm16.tobytes())
    return buf.getvalue()


class FasterWhisperSTT(STTBackend):
    """Cross-platform local Whisper engine (defaults to large-v3-turbo for Polish)."""

    def __init__(self, config: STTConfig, language: str = "pl") -> None:
        self.config = config
        self.language = language
        try:
            from faster_whisper import WhisperModel  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError(
                "faster-whisper is not installed. Install it with: uv sync --extra stt"
            ) from exc

        device = config.device
        compute_type = config.compute_type
        if device == "auto":
            device = self._detect_device()
        if compute_type == "auto":
            compute_type = "float16" if device == "cuda" else "int8"

        model_name = config.model
        if model_name == "auto":
            model_name = "large-v3-turbo" if device == "cuda" else "small"

        self.resolved_model = model_name
        self.resolved_device = device
        self._model = WhisperModel(
            model_name,
            device=device,
            compute_type=compute_type,
            cpu_threads=config.cpu_threads if device == "cpu" else 0,
        )

    @staticmethod
    def _detect_device() -> str:
        try:
            import ctranslate2  # type: ignore[import-not-found]

            if ctranslate2.get_cuda_device_count() > 0:
                return "cuda"
        except (ImportError, RuntimeError):
            return "cpu"
        return "cpu"

    def transcribe(self, audio_f32: np.ndarray, sample_rate: int = 16000) -> str:
        del sample_rate  # faster-whisper expects 16kHz float32 directly
        segments, _ = self._model.transcribe(
            audio_f32,
            language=self.language or None,
            initial_prompt=self.config.initial_prompt or None,
            beam_size=1,
            vad_filter=True,
            condition_on_previous_text=False,
        )
        return " ".join(seg.text.strip() for seg in segments).strip()


class OpenAIWhisperSTT(STTBackend):
    """Sends WAV audio to any local/remote OpenAI-compatible Whisper endpoint."""

    def __init__(self, config: STTConfig, language: str = "pl") -> None:
        self.config = config
        self.language = language
        self._client = httpx.Client(timeout=15.0)

    def transcribe(self, audio_f32: np.ndarray, sample_rate: int = 16000) -> str:
        wav_bytes = _encode_wav_bytes(audio_f32, sample_rate)
        headers = {}
        if self.config.api_key:
            headers["Authorization"] = f"Bearer {self.config.api_key}"

        data = {"model": self.config.model, "language": self.language}
        if self.config.initial_prompt:
            data["prompt"] = self.config.initial_prompt

        files = {"file": ("utterance.wav", wav_bytes, "audio/wav")}
        resp = self._client.post(self.config.api_url, headers=headers, data=data, files=files)
        resp.raise_for_status()
        payload = resp.json()
        return str(payload.get("text", "")).strip()


def build_stt_backend(config: STTConfig, language: str = "pl") -> STTBackend:
    if config.backend == "faster_whisper":
        return FasterWhisperSTT(config, language=language)
    if config.backend == "openai_api":
        return OpenAIWhisperSTT(config, language=language)
    raise ValueError(f"Unknown STT backend: {config.backend!r}")
