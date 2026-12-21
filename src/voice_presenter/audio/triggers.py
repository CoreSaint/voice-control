"""Spoken trigger gate (prefix / presentation cues) and optional openWakeWord detector."""

from __future__ import annotations

import re
from dataclasses import dataclass

import numpy as np

from voice_presenter.config import TriggerConfig
from voice_presenter.router.fast_path import normalize_text


@dataclass
class TriggerResult:
    triggered: bool
    command: str = ""
    matched_trigger: str = ""


class SpokenTriggerGate:
    """Filters transcribed speech so normal presentation talk does not trigger actions."""

    def __init__(self, config: TriggerConfig) -> None:
        self.config = config
        # Longest prefixes first so "hej komputer" matches before "komputer"
        self._prefixes = sorted(
            {normalize_text(p) for p in config.prefixes if p.strip()},
            key=len,
            reverse=True,
        )
        self._cues = {normalize_text(c) for c in config.presentation_cues if c.strip()}

    def check(self, transcript: str) -> TriggerResult:
        raw = transcript.strip()
        if not raw:
            return TriggerResult(triggered=False)

        norm = normalize_text(raw)
        if not norm:
            return TriggerResult(triggered=False)

        # 1. Prefix check at start of utterance (e.g. "Komputer, następny slajd")
        for prefix in self._prefixes:
            if norm == prefix:
                return TriggerResult(triggered=False)
            if norm.startswith(prefix + " "):
                cmd = self._strip_prefix_preserving_diacritics(raw, prefix)
                if cmd:
                    return TriggerResult(triggered=True, command=cmd, matched_trigger=prefix)

        # 2. Trigger word anywhere inside a continuous sentence (e.g. "no dobra, komputer, drugi slajd")
        for prefix in self._prefixes:
            m = re.search(rf"(?:^|\s){re.escape(prefix)}\s+(.+)$", norm)
            if m:
                extracted = self._extract_after_phrase(raw, prefix)
                if extracted:
                    return TriggerResult(triggered=True, command=extracted, matched_trigger=prefix)

        # 3. Natural presentation cues without a prefix (only in "presentation" mode)
        if self.config.mode == "presentation":
            cue_norm = re.sub(
                r"\b(prosze|poprosze|please|no|to|dobra|okej|ok|teraz|yyy|eee)\b", "", norm
            )
            cue_norm = re.sub(r"\s+", " ", cue_norm).strip()
            if cue_norm in self._cues:
                return TriggerResult(
                    triggered=True,
                    command=raw,
                    matched_trigger=f"cue:{cue_norm}",
                )
            # Also match short ordinal slide cues in presentation mode (e.g. "drugi slajd", "slajd 5")
            if re.fullmatch(
                r"(?:przejdz na |na )?(?:(?:pierwszy|drugi|trzeci|czwarty|piaty|szosty|siodmy|osmy|dziewiaty|dziesiaty)\s+slajd|slajd\s+(?:numer\s+|nr\s+)?\d{1,3})",
                cue_norm,
            ):
                return TriggerResult(
                    triggered=True,
                    command=cue_norm,
                    matched_trigger=f"cue:{cue_norm}",
                )

        return TriggerResult(triggered=False)

    @staticmethod
    def _strip_prefix_preserving_diacritics(raw: str, normalized_prefix: str) -> str:
        """Drop the leading N words matching the prefix while preserving Polish characters."""
        prefix_word_count = len(normalized_prefix.split())
        tokens = re.findall(r"\S+", raw)
        # Walk tokens until we have consumed `prefix_word_count` word-like tokens
        consumed = 0
        idx = 0
        while idx < len(tokens) and consumed < prefix_word_count:
            if normalize_text(tokens[idx]):
                consumed += len(normalize_text(tokens[idx]).split())
            idx += 1
        remainder = " ".join(tokens[idx:]).lstrip(" ,.:;!?-")
        return remainder.strip()

    @staticmethod
    def _extract_after_phrase(raw: str, normalized_phrase: str) -> str:
        words = re.findall(r"\S+", raw)
        norm_words = [normalize_text(w) for w in words]
        target = normalized_phrase.split()
        tlen = len(target)
        for i in range(len(norm_words) - tlen + 1):
            if norm_words[i : i + tlen] == target:
                remainder = " ".join(words[i + tlen :]).lstrip(" ,.:;!?-")
                return remainder.strip()
        return ""


class WakeWordDetector:
    """Optional openWakeWord audio detector (~1-2% CPU, runs directly on 80ms 16kHz frames)."""

    def __init__(self, model_name: str = "hey_jarvis", threshold: float = 0.5) -> None:
        self.model_name = model_name
        self.threshold = threshold
        try:
            from openwakeword.model import Model as OWWModel  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError(
                "Wake-word mode requires optional dependencies. "
                "Install them with: uv sync --extra wakeword"
            ) from exc

        self._model = OWWModel(wakeword_models=[model_name], inference_framework="onnx")

    def process_frame(self, frame_f32: np.ndarray) -> tuple[bool, float]:
        """Process a 16kHz float32 audio frame (~1280 samples / 80ms)."""
        pcm16 = np.clip(frame_f32 * 32767.0, -32768, 32767).astype(np.int16)
        scores = self._model.predict(pcm16)
        best = max((float(v) for v in scores.values()), default=0.0)
        if best >= self.threshold:
            self._model.reset()
            return True, best
        return False, best
