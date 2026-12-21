"""Audio confirmation feedback: silent, gentle synthetic chime, or local Polish Piper TTS.

Includes automatic microphone gating (`is_mic_gated`) so Parakeet/Whisper never
hears or triggers on its own chime or spoken reply.
"""

from __future__ import annotations

import logging
import os
import queue
import sys
import threading
import time
from pathlib import Path
from typing import Any

import numpy as np
import sounddevice as sd

from voice_presenter.config import FeedbackConfig
from voice_presenter.models import Action

logger = logging.getLogger(__name__)

CHIME_SAMPLE_RATE = 24000
ECHO_TAIL_SECONDS = 0.30


def _default_voices_dir() -> Path:
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "VoicePresenter"
    else:
        base = Path.home() / ".local" / "share" / "voice-presenter"
    voices_dir = base / "voices"
    voices_dir.mkdir(parents=True, exist_ok=True)
    return voices_dir


def _tone(freq_hz: float, duration_s: float, sample_rate: int = CHIME_SAMPLE_RATE) -> np.ndarray:
    n = max(1, round(duration_s * sample_rate))
    t = np.linspace(0.0, duration_s, num=n, endpoint=False, dtype=np.float32)
    wave = np.sin(2.0 * np.pi * freq_hz * t).astype(np.float32)
    # Smooth 12 ms cosine fade-in/out to eliminate speaker pops
    fade_n = min(n // 2, int(0.012 * sample_rate))
    if fade_n > 1:
        ramp = 0.5 * (1.0 - np.cos(np.linspace(0.0, np.pi, fade_n, dtype=np.float32)))
        wave[:fade_n] *= ramp
        wave[-fade_n:] *= ramp[::-1]
    return wave


def build_ok_chime(volume: float = 0.55) -> np.ndarray:
    """Crisp, pleasant ascending two-note confirmation blip (~140 ms)."""
    gap = np.zeros(int(0.015 * CHIME_SAMPLE_RATE), dtype=np.float32)
    chime = np.concatenate([_tone(660.0, 0.055), gap, _tone(880.0, 0.075)])
    return np.clip(chime * (0.28 * volume), -1.0, 1.0).astype(np.float32)


def build_skip_chime(volume: float = 0.55) -> np.ndarray:
    """Soft, low single-note cue when a command is skipped or errors (~90 ms)."""
    chime = _tone(310.0, 0.09)
    return np.clip(chime * (0.24 * volume), -1.0, 1.0).astype(np.float32)


def action_to_polish_phrase(actions: list[Action]) -> str:
    """Convert an executed action list into a short, natural Polish confirmation phrase."""
    if not actions:
        return "Gotowe"

    # Prefer the most informative action when chaining focus_window + another action
    primary = actions[-1]
    if primary.type == "ppt_slide":
        cmd = primary.ppt_command
        if cmd == "next":
            return f"{primary.repeat} slajdy dalej" if primary.repeat > 1 else "Następny slajd"
        if cmd == "previous":
            return f"{primary.repeat} slajdy wstecz" if primary.repeat > 1 else "Poprzedni slajd"
        if cmd == "goto" and primary.slide_number is not None:
            return f"Slajd {primary.slide_number}"
        if cmd == "first":
            return "Pierwszy slajd"
        if cmd == "last":
            return "Ostatni slajd"
        if cmd == "start":
            return "Start prezentacji"
        if cmd == "exit":
            return "Koniec prezentacji"
        if cmd == "black_screen":
            return "Czarny ekran"

    if primary.type == "switch_workspace" and primary.workspace is not None:
        return f"Panel {primary.workspace}"

    if primary.type == "focus_window":
        return "Przełączam okno"

    if primary.type == "launch_app" and primary.app:
        app_phrases = {
            "word": "Otwieram Worda",
            "excel": "Otwieram Excela",
            "powerpoint": "Otwieram PowerPointa",
            "chrome": "Otwieram Chrome",
            "edge": "Otwieram Edge",
            "browser": "Otwieram przeglądarkę",
            "calculator": "Otwieram kalkulator",
            "notepad": "Otwieram notatnik",
            "explorer": "Otwieram pliki",
            "outlook": "Otwieram pocztę",
            "paint": "Otwieram Painta",
            "pdf": "Otwieram PDF",
        }
        return app_phrases.get(primary.app, "Otwieram aplikację")

    if primary.type == "set_audio":
        mapping = {
            "mute": "Wyciszono",
            "unmute": "Włączono dźwięk",
            "toggle_mute": "Przełączono dźwięk",
            "volume_up": "Głośniej",
            "volume_down": "Ciszej",
        }
        return mapping.get(primary.audio_action or "", "Dźwięk")

    if primary.type == "type_text":
        return "Wpisano"

    if primary.type == "word_doc" and primary.word_command:
        word_phrases = {
            "new": "Nowy dokument",
            "save": "Zapisano dokument",
            "save_as": "Zapisano dokument",
            "close": "Zamknięto dokument",
            "close_no_save": "Zamknięto bez zapisywania",
            "quit": "Zamknięto Worda",
            "quit_no_save": "Zamknięto Worda bez zapisywania",
        }
        return word_phrases.get(primary.word_command, "Gotowe")

    if primary.type == "send_key" and primary.key:
        k = primary.key.lower()
        if k.startswith("ctrl+") and len(k) == 6 and k[-1].isdigit():
            return f"Zakładka {k[-1]}"
        key_phrases = {
            "ctrl+tab": "Kolejna zakładka",
            "ctrl+shift+tab": "Poprzednia zakładka",
            "f5": "Odświeżam",
            "f11": "Pełny ekran",
            "alt+tab": "Poprzednie okno",
            "ctrl+plus": "Powiększam",
            "ctrl+minus": "Pomniejszam",
            "ctrl+0": "Normalny rozmiar",
            "page_down": "W dół",
            "page_up": "W górę",
            "space": "Pauza",
            "media_play_pause": "Odtwarzanie",
            "ctrl+n": "Nowy dokument",
            "ctrl+s": "Zapisano",
            "ctrl+w": "Zamykam zakładkę",
        }
        return key_phrases.get(k, "Gotowe")

    return "Gotowe"


class AudioFeedback:
    """Non-blocking audio feedback player with chime + cached Polish Piper TTS + mic gating."""

    def __init__(self, config: FeedbackConfig) -> None:
        self.config = config
        self._lock = threading.Lock()
        self._muted_until: float = 0.0
        self._play_q: queue.Queue[tuple[str, str] | None] = queue.Queue(maxsize=4)
        self._stop_event = threading.Event()
        self._piper_voice: Any | None = None
        self._voice_cache: dict[str, tuple[np.ndarray, int]] = {}
        self._worker = threading.Thread(
            target=self._playback_loop, name="vp-audio-feedback", daemon=True
        )
        self._worker.start()

    def set_mode(self, mode: str) -> None:
        with self._lock:
            self.config.mode = mode  # type: ignore[assignment]

    def is_mic_gated(self) -> bool:
        """True while confirmation audio is playing (plus a brief acoustic echo tail)."""
        return time.monotonic() < self._muted_until

    def play_ok(self, actions: list[Action]) -> None:
        with self._lock:
            mode = self.config.mode
        if mode == "off":
            return
        phrase = action_to_polish_phrase(actions) if mode == "voice" else ""
        self._enqueue(("ok", phrase))

    def play_skip(self) -> None:
        with self._lock:
            mode = self.config.mode
        if mode == "off":
            return
        phrase = "Nie zrozumiałem" if mode == "voice" else ""
        self._enqueue(("skip", phrase))

    def play_phrase(self, phrase: str) -> None:
        """Play a custom Polish voice announcement (or ok chime in chime mode)."""
        with self._lock:
            mode = self.config.mode
        if mode == "off":
            return
        self._enqueue(("ok", phrase if mode == "voice" else ""))

    def close(self) -> None:
        self._stop_event.set()
        try:
            self._play_q.put_nowait(None)
        except queue.Full:
            pass
        self._worker.join(timeout=1.5)

    def _enqueue(self, item: tuple[str, str]) -> None:
        if self._play_q.full():
            try:
                self._play_q.get_nowait()
            except queue.Empty:
                pass
        try:
            self._play_q.put_nowait(item)
        except queue.Full:
            pass

    def _load_piper_voice(self) -> Any:
        if self._piper_voice is not None:
            return self._piper_voice

        from piper_tts import PiperVoice, download_voices  # type: ignore[import-not-found]

        voices_dir = _default_voices_dir()
        voice_name = self.config.voice
        onnx_path = voices_dir / f"{voice_name}.onnx"
        if not onnx_path.is_file():
            logger.info("Downloading Polish Piper voice %s into %s...", voice_name, voices_dir)
            download_voices.download_voice(voice_name, voices_dir)

        self._piper_voice = PiperVoice.load(onnx_path)
        logger.info("Loaded Piper voice %s (%d Hz)", voice_name, self._piper_voice.config.sample_rate)
        return self._piper_voice

    def _synthesize_polish(self, phrase: str) -> tuple[np.ndarray, int]:
        if cached := self._voice_cache.get(phrase):
            return cached

        voice = self._load_piper_voice()
        chunks = [chunk.audio_int16_array for chunk in voice.synthesize(phrase)]
        if not chunks:
            return np.zeros(1, dtype=np.float32), int(voice.config.sample_rate)

        pcm16 = np.concatenate(chunks)
        audio = (pcm16.astype(np.float32) / 32768.0) * min(1.0, max(0.1, self.config.volume))
        sr = int(voice.config.sample_rate)
        self._voice_cache[phrase] = (audio, sr)
        return audio, sr

    def _play_buffer(self, audio: np.ndarray, sample_rate: int) -> None:
        duration = len(audio) / float(sample_rate)
        self._muted_until = max(self._muted_until, time.monotonic() + duration + ECHO_TAIL_SECONDS)
        try:
            sd.play(audio, samplerate=sample_rate, blocking=True)
        except Exception as exc:  # noqa: BLE001 — audio output failure should never crash app
            logger.debug("Feedback audio playback failed: %s", exc)
        finally:
            self._muted_until = max(self._muted_until, time.monotonic() + ECHO_TAIL_SECONDS)

    def _playback_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                item = self._play_q.get(timeout=0.2)
            except queue.Empty:
                continue
            if item is None:
                break

            kind, phrase = item
            with self._lock:
                mode = self.config.mode
                vol = self.config.volume
            if mode == "off":
                continue

            if mode == "voice" and phrase:
                try:
                    audio, sr = self._synthesize_polish(phrase)
                    self._play_buffer(audio, sr)
                    continue
                except Exception as exc:  # noqa: BLE001 — fall back to chime if Piper fails
                    logger.warning("Piper TTS failed (%s); falling back to chime", exc)

            chime = build_ok_chime(vol) if kind == "ok" else build_skip_chime(vol)
            self._play_buffer(chime, CHIME_SAMPLE_RATE)
