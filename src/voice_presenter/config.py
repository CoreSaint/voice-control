"""Configuration loader with UTF-8/BOM-safe TOML, frozen PyInstaller, and env support."""

from __future__ import annotations

import os
import sys
import tomllib
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field


class GeneralConfig(BaseModel):
    language: str = "pl"
    dry_run: bool = False
    cooldown_seconds: float = 0.8
    notifications: bool = False
    allow_type_text: bool = True


class TriggerConfig(BaseModel):
    mode: Literal["prefix", "presentation", "wakeword"] = "prefix"
    prefixes: list[str] = Field(
        default_factory=lambda: [
            "dell",
            "del",
            "dellu",
            "delu",
            "hej dell",
            "hej del",
        ]
    )
    presentation_cues: list[str] = Field(
        default_factory=lambda: [
            "następny slajd",
            "kolejny slajd",
            "poprzedni slajd",
            "cofnij slajd",
            "pierwszy slajd",
            "ostatni slajd",
            "pełny ekran",
            "koniec prezentacji",
        ]
    )
    wakeword_model: str = "hey_jarvis"
    wakeword_threshold: float = 0.5
    follow_up_enabled: bool = False
    follow_up_seconds: float = 6.0


class AudioConfig(BaseModel):
    device: str = ""
    sample_rate: int = 16000
    vad_rms_threshold: float = 0.020
    adaptive_vad: bool = True
    silence_duration_s: float = 0.75
    min_speech_s: float = 0.30
    max_speech_s: float = 5.0
    pre_roll_s: float = 0.45


class STTConfig(BaseModel):
    backend: Literal["parakeet", "faster_whisper", "openai_api"] = "parakeet"
    # faster_whisper: "auto" picks large-v3-turbo on CUDA GPUs and fast multilingual "small" on CPU
    # parakeet: defaults to "nemo-parakeet-tdt-0.6b-v3" (25 EU languages incl. Polish, INT8 ONNX)
    model: str = "auto"
    device: str = "auto"
    compute_type: str = "auto"
    cpu_threads: int = 8
    vad_filter: bool = False
    parakeet_quantization: str = "int8"
    initial_prompt: str = (
        "Dell, wpisz, napisz, zacznij dyktowanie, koniec dyktowania, następny slajd, "
        "kolejny slajd, poprzedni slajd, cofnij slajd, pierwszy slajd, drugi slajd, "
        "ostatni slajd, przełącz na przeglądarkę, przełącz na prezentację, pełny ekran, "
        "wyjdź z prezentacji, powiększ, pomniejsz, wycisz, głośniej, ciszej, pulpit."
    )
    api_url: str = "http://127.0.0.1:8000/v1/audio/transcriptions"
    api_key: str = ""


class RouterConfig(BaseModel):
    enable_fast_path: bool = True
    enable_llm: bool = True
    llm_base_url: str = "http://127.0.0.1:11434/v1"
    llm_api_key: str = "local"
    llm_model: str = "gemma4:e4b"
    llm_timeout_s: float = 10.0
    min_confidence: float = 0.70
    use_structured_output: bool = True
    context_window_size: int = 4
    disable_thinking: bool = True


class FeedbackConfig(BaseModel):
    mode: Literal["off", "chime", "voice"] = "chime"
    voice: str = "pl_PL-gosia-medium"
    volume: float = 0.65


class SpeakerConfig(BaseModel):
    enabled: bool = False
    threshold: float = 0.45
    profile_path: str = ""


class AppConfig(BaseModel):
    general: GeneralConfig = Field(default_factory=GeneralConfig)
    trigger: TriggerConfig = Field(default_factory=TriggerConfig)
    audio: AudioConfig = Field(default_factory=AudioConfig)
    stt: STTConfig = Field(default_factory=STTConfig)
    router: RouterConfig = Field(default_factory=RouterConfig)
    feedback: FeedbackConfig = Field(default_factory=FeedbackConfig)
    speaker: SpeakerConfig = Field(default_factory=SpeakerConfig)


def load_config(path: str | Path | None = None) -> AppConfig:
    """Load configuration from TOML file (UTF-8 with or without BOM) and apply env overrides."""
    data: dict = {}
    candidate_paths: list[Path] = []
    if path is not None:
        candidate_paths.append(Path(path))
    else:
        env_path = os.environ.get("VOICE_PRESENTER_CONFIG")
        if env_path:
            candidate_paths.append(Path(env_path))
        if getattr(sys, "frozen", False):
            candidate_paths.append(Path(sys.executable).resolve().parent / "config.toml")
        cwd = Path.cwd()
        candidate_paths.extend(
            [
                cwd / "config.toml",
                *[parent / "config.toml" for parent in cwd.parents[:3]],
                Path(__file__).resolve().parents[2] / "config.toml",
                Path.home() / ".config" / "voice-presenter" / "config.toml",
            ]
        )

    for candidate in candidate_paths:
        if candidate.is_file():
            # utf-8-sig safely strips any UTF-8 BOM written by Windows Notepad / PowerShell 5.1
            data = tomllib.loads(candidate.read_text(encoding="utf-8-sig"))
            break
    else:
        if path is not None:
            raise FileNotFoundError(f"Config file not found: {path}")

    cfg = AppConfig.model_validate(data)

    if env_url := os.environ.get("VOICE_PRESENTER_LLM_URL"):
        cfg.router.llm_base_url = env_url
    if env_model := os.environ.get("VOICE_PRESENTER_LLM_MODEL"):
        cfg.router.llm_model = env_model
    if env_lang := os.environ.get("VOICE_PRESENTER_LANGUAGE"):
        cfg.general.language = env_lang

    return cfg
