"""Spoken trigger gate (prefix / presentation cues) and optional openWakeWord detector."""

from __future__ import annotations

import re
from dataclasses import dataclass

import numpy as np

from voice_presenter.config import TriggerConfig
from voice_presenter.router.fast_path import NUMBER_WORDS, normalize_text

WORD_SPAN_RE = re.compile(r"[^\W_]+")
# Leading/trailing polite fillers allowed around presentation cues (deliberately excludes "to"!)
CUE_LEADING_FILLERS = re.compile(r"^(?:(?:no|dobra|okej|ok|teraz|yyy|eee|prosze|poprosze)\s+)+")
CUE_TRAILING_FILLERS = re.compile(r"(?:\s+(?:prosze|poprosze|please|teraz|now))+$")
ORDINAL_CUE_RE = re.compile(
    r"(?:przejdz na |przejdz do |na )?"
    r"(?:(?:pierwszy|drugi|trzeci|czwarty|piaty|szosty|siodmy|osmy|dziewiaty|dziesiaty)\s+slajd"
    r"|slajd\s+(?:numer\s+|nr\s+)?(\w+))"
)


@dataclass
class TriggerResult:
    triggered: bool
    command: str = ""
    matched_trigger: str = ""


class SpokenTriggerGate:
    """Filters transcribed speech so normal presentation talk does not trigger actions."""

    def __init__(self, config: TriggerConfig) -> None:
        self.config = config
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

        # 1. Trigger word at start or anywhere inside a sentence (preserving Polish diacritics)
        for prefix in self._prefixes:
            if norm == prefix:
                return TriggerResult(triggered=False)
            extracted = self._extract_after_phrase(raw, prefix)
            if extracted:
                return TriggerResult(triggered=True, command=extracted, matched_trigger=prefix)

        # 2. Natural presentation cues without a prefix (only in "presentation" mode)
        # Note: deliberately does NOT strip "to" so "To ostatni slajd" / "To koniec prezentacji"
        # spoken as narration will NEVER trigger actions.
        if self.config.mode == "presentation":
            cue_norm = CUE_LEADING_FILLERS.sub("", norm)
            cue_norm = CUE_TRAILING_FILLERS.sub("", cue_norm).strip()
            if cue_norm in self._cues:
                return TriggerResult(
                    triggered=True,
                    command=cue_norm,
                    matched_trigger=f"cue:{cue_norm}",
                )
            m = ORDINAL_CUE_RE.fullmatch(cue_norm)
            if m:
                tail_num = m.group(1)
                if tail_num is None or tail_num.isdigit() or tail_num in NUMBER_WORDS:
                    return TriggerResult(
                        triggered=True,
                        command=cue_norm,
                        matched_trigger=f"cue:{cue_norm}",
                    )

        return TriggerResult(triggered=False)

    @staticmethod
    def _extract_after_phrase(raw: str, normalized_phrase: str) -> str:
        """Match `normalized_phrase` on word boundaries using character spans (punctuation-safe)."""
        matches = list(WORD_SPAN_RE.finditer(raw))
        norm_words = [normalize_text(m.group(0)) for m in matches]
        target = normalized_phrase.split()
        tlen = len(target)
        if tlen == 0 or len(norm_words) < tlen:
            return ""
        for i in range(len(norm_words) - tlen + 1):
            if norm_words[i : i + tlen] == target:
                end_pos = matches[i + tlen - 1].end()
                remainder = raw[end_pos:].lstrip(" ,.:;!?-–—")
                if remainder.strip():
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
