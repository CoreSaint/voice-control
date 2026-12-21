"""Polish & English dictation mode and one-shot typing command helpers."""

from __future__ import annotations

import re

from voice_presenter.router.fast_path import LEADING_FILLERS, TRAILING_FILLERS, normalize_text

WORD_SPAN_RE = re.compile(r"[^\W_]+")

DICTATION_START_PHRASES: frozenset[str] = frozenset(
    {
        "zacznij dyktowanie",
        "rozpocznij dyktowanie",
        "wlacz dyktowanie",
        "tryb dyktowania",
        "dyktowanie",
        "zacznij dyktowac",
        "zacznij pisac",
        "rozpocznij pisanie",
        "zacznij pisanie",
        "wlacz pisanie",
        "zapisz tekst",
        "zapisuj tekst",
        "zapisuj",
        "pisz tekst",
        "wpisuj tekst",
        "zacznij zapisywac",
        "zacznij zapis",
        "zapisz nowy tekst",
        "start dictation",
        "begin dictation",
        "dictation mode",
        "enable dictation",
    }
)

DICTATION_STOP_PHRASES: frozenset[str] = frozenset(
    {
        "koniec dyktowania",
        "zakoncz dyktowanie",
        "wylacz dyktowanie",
        "stop dyktowanie",
        "stop dyktowania",
        "zatrzymaj dyktowanie",
        "przestan dyktowac",
        "koniec pisania",
        "zakoncz pisanie",
        "wylacz pisanie",
        "przestan pisac",
        "koniec zapisu",
        "koniec zapisow",
        "koniec zapisania",
        "koniec zapis",
        "zakoncz zapis",
        "zakoncz zapisywanie",
        "stop dictation",
        "end dictation",
        "exit dictation",
        "cancel dictation",
    }
)

# Multi-word prefixes checked before single-word verbs (all diacritic-normalized)
ONE_SHOT_VERBS: tuple[tuple[str, ...], ...] = (
    ("wpisz", "tekst"),
    ("napisz", "tekst"),
    ("wstaw", "tekst"),
    ("type", "text"),
    ("wpisz",),
    ("napisz",),
    ("pisz",),
    ("dyktuj",),
    ("wpisuj",),
    ("podyktuj",),
    ("type",),
    ("write",),
    ("dictate",),
)

_LEADING_FILLER_WORDS: frozenset[str] = frozenset(
    {"dobra", "okej", "ok", "teraz", "prosze", "poprosze", "no", "eee", "yyy", "yy", "ee", "e"}
)


def _clean_phrase(text: str) -> str:
    norm = normalize_text(text)
    cleaned = LEADING_FILLERS.sub("", norm)
    cleaned = TRAILING_FILLERS.sub("", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def match_dictation_start(command: str) -> bool:
    """Return True if the triggered command asks to enter continuous dictation mode."""
    return _clean_phrase(command) in DICTATION_START_PHRASES


def match_dictation_stop(transcript: str, prefixes: list[str] | None = None) -> bool:
    """Return True if speech asks to stop dictation mode (with or without a trigger prefix)."""
    cleaned = _clean_phrase(transcript)
    if cleaned in DICTATION_STOP_PHRASES:
        return True
    # Also accept "<trigger> koniec dyktowania"
    for p in prefixes or ("dell", "del", "dellu", "delu", "komputer", "computer"):
        np = normalize_text(p)
        if np and cleaned.startswith(np + " "):
            rest = _clean_phrase(cleaned[len(np) + 1 :])
            if rest in DICTATION_STOP_PHRASES:
                return True
    return False


def extract_one_shot_dictation(command: str) -> str | None:
    """If command starts with a typing verb ('wpisz ...', 'napisz ...', 'dyktuj ...'),
    return the exact original text to type (preserving Polish diacritics & casing).
    """
    raw = command.strip()
    if not raw:
        return None
    matches = list(WORD_SPAN_RE.finditer(raw))
    if not matches:
        return None
    norm_words = [normalize_text(m.group(0)) for m in matches]

    idx = 0
    while idx < len(norm_words) and norm_words[idx] in _LEADING_FILLER_WORDS:
        idx += 1

    for verb_tokens in ONE_SHOT_VERBS:
        vlen = len(verb_tokens)
        if idx + vlen <= len(norm_words) and tuple(norm_words[idx : idx + vlen]) == verb_tokens:
            end_pos = matches[idx + vlen - 1].end()
            remainder = raw[end_pos:].lstrip(" ,.:;!?-–—")
            if remainder.strip():
                return remainder.strip()
            return None
    return None
