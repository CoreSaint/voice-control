"""Local and HTTP Speech-to-Text backends optimized for Polish and English."""

from __future__ import annotations

import gc
import io
import logging
import wave
from abc import ABC, abstractmethod

import httpx
import numpy as np

from voice_presenter.config import STTConfig

logger = logging.getLogger(__name__)


class STTBackend(ABC):
    """Speech-to-text interface accepting 16kHz mono float32 numpy arrays."""

    @abstractmethod
    def transcribe(self, audio_f32: np.ndarray, sample_rate: int = 16000) -> str:
        """Transcribe a spoken utterance to text."""

    def close(self) -> None:
        """Release any held resources (no-op by default)."""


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
    """Cross-platform local Whisper engine with automatic CUDA -> CPU int8 fallback."""

    def __init__(self, config: STTConfig, language: str = "pl") -> None:
        self.config = config
        self.language = language
        try:
            from faster_whisper import WhisperModel  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError(
                "faster-whisper is not installed. Install it with: uv sync --extra stt"
            ) from exc

        self._whisper_cls = WhisperModel
        device = (config.device or "auto").strip() or "auto"
        compute_type = (config.compute_type or "auto").strip() or "auto"
        if device == "auto":
            device = self._detect_device()
        if compute_type == "auto":
            compute_type = "float16" if device == "cuda" else "int8"

        model_name = self._resolve_model_name(config.model, device)
        self._model, self.resolved_model, self.resolved_device = self._init_with_fallback(
            model_name=model_name,
            device=device,
            compute_type=compute_type,
        )

    @staticmethod
    def _resolve_model_name(configured: str, device: str) -> str:
        if configured == "auto":
            return "large-v3-turbo" if device == "cuda" else "small"
        return configured

    def _init_with_fallback(
        self, model_name: str, device: str, compute_type: str
    ) -> tuple[object, str, str]:
        if device == "cuda":
            try:
                model = self._whisper_cls(model_name, device="cuda", compute_type=compute_type)
                # Verify CUDA/cuDNN runtime DLLs actually work before accepting CUDA
                segs, _ = model.transcribe(
                    np.zeros(1600, dtype=np.float32),
                    language=self.language or None,
                    beam_size=1,
                    vad_filter=False,
                )
                list(segs)
                return model, model_name, "cuda"
            except Exception as exc:  # noqa: BLE001 — fall back cleanly when cuBLAS/cuDNN DLLs missing
                logger.warning(
                    "CUDA Whisper init/warmup failed (%s); falling back to CPU int8", exc
                )
                cpu_model = self._resolve_model_name(self.config.model, "cpu")
                model = self._whisper_cls(
                    cpu_model,
                    device="cpu",
                    compute_type="int8",
                    cpu_threads=self.config.cpu_threads,
                )
                return model, cpu_model, "cpu"

        model = self._whisper_cls(
            model_name,
            device=device,
            compute_type=compute_type,
            cpu_threads=self.config.cpu_threads if device == "cpu" else 0,
        )
        return model, model_name, device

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
        del sample_rate  # UtteranceCapture always outputs 16kHz float32
        segments, _ = self._model.transcribe(  # type: ignore[attr-defined]
            audio_f32,
            language=self.language or None,
            initial_prompt=self.config.initial_prompt or None,
            beam_size=1,
            temperature=0.0,  # Disable 6x temperature fallback retries on noisy clips
            repetition_penalty=1.1,
            no_repeat_ngram_size=3,
            no_speech_threshold=0.55,
            vad_filter=self.config.vad_filter,
            vad_parameters={"threshold": 0.65, "min_speech_duration_ms": 250}
            if self.config.vad_filter
            else None,
            condition_on_previous_text=False,
        )
        return " ".join(seg.text.strip() for seg in segments).strip()

    def close(self) -> None:
        self._model = None
        gc.collect()


class ParakeetSTT(STTBackend):
    """NVIDIA Parakeet TDT 0.6B v3 via onnx-asr (25 EU languages incl. Polish, fast on CPU/Windows)."""

    DEFAULT_MODEL = "nemo-parakeet-tdt-0.6b-v3"

    def __init__(self, config: STTConfig, language: str = "pl") -> None:
        self.config = config
        self.language = language
        try:
            import onnx_asr  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError(
                "onnx-asr is not installed. Install it with: uv sync --extra parakeet"
            ) from exc

        model_name = self.DEFAULT_MODEL if config.model == "auto" else config.model
        quant = config.parakeet_quantization or "int8"
        self.resolved_model = f"{model_name}:{quant}"
        self.resolved_device = "onnx-cpu"
        self._model = onnx_asr.load_model(model_name, quantization=quant)

    def transcribe(self, audio_f32: np.ndarray, sample_rate: int = 16000) -> str:
        result = self._model.recognize(audio_f32, sample_rate=sample_rate)
        if isinstance(result, str):
            return result.strip()
        return str(result).strip()

    def close(self) -> None:
        self._model = None
        gc.collect()


class OpenAIWhisperSTT(STTBackend):
    """Sends WAV audio to any local/remote OpenAI-compatible Whisper endpoint."""

    def __init__(self, config: STTConfig, language: str = "pl") -> None:
        self.config = config
        self.language = language
        self._client = httpx.Client(timeout=15.0)

    def close(self) -> None:
        self._client.close()

    def transcribe(self, audio_f32: np.ndarray, sample_rate: int = 16000) -> str:
        wav_bytes = _encode_wav_bytes(audio_f32, sample_rate)
        headers = {}
        if self.config.api_key:
            headers["Authorization"] = f"Bearer {self.config.api_key}"

        model = "whisper-1" if self.config.model == "auto" else self.config.model
        data = {"model": model, "language": self.language}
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
    if config.backend == "parakeet":
        return ParakeetSTT(config, language=language)
    if config.backend == "openai_api":
        return OpenAIWhisperSTT(config, language=language)
    raise ValueError(f"Unknown STT backend: {config.backend!r}")
