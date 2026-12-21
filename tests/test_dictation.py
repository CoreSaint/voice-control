"""Unit tests for Polish/English dictation mode and one-shot typing commands."""

from voice_presenter.router.dictation import (
    extract_one_shot_dictation,
    match_dictation_start,
    match_dictation_stop,
)
from voice_presenter.router.fast_path import match_fast_path


def test_dictation_start_variants() -> None:
    for phrase in [
        "zacznij dyktowanie",
        "Rozpocznij dyktowanie proszę",
        "włącz dyktowanie",
        "tryb dyktowania",
        "dyktowanie",
        "zacznij pisać",
        "zapisz tekst...",
        "zapisuj tekst",
        "start dictation",
    ]:
        assert match_dictation_start(phrase) is True, phrase

    assert match_dictation_start("następny slajd") is False
    assert match_dictation_start("wpisz dzień dobry") is False


def test_dictation_stop_variants_with_and_without_trigger() -> None:
    for phrase in [
        "koniec dyktowania",
        "Zakończ dyktowanie.",
        "wyłącz dyktowanie",
        "stop dyktowanie",
        "zatrzymaj dyktowanie",
        "Dell, koniec dyktowania",
        "Del zakończ dyktowanie proszę",
        "Koniec zapisów",
        "koniec zapisu",
        "stop dictation",
    ]:
        assert match_dictation_stop(phrase) is True, phrase

    assert match_dictation_stop("Dzisiaj omawiamy przepisy drogowe.") is False


def test_one_shot_dictation_preserves_polish_diacritics_and_casing() -> None:
    assert (
        extract_one_shot_dictation("wpisz Dzień dobry, zaczynamy wykład!")
        == "Dzień dobry, zaczynamy wykład!"
    )
    assert extract_one_shot_dictation("proszę napisz Zażółć gęślą jaźń") == "Zażółć gęślą jaźń"
    assert extract_one_shot_dictation("dyktuj Ustawa o ruchu drogowym") == "Ustawa o ruchu drogowym"
    assert extract_one_shot_dictation("wpisz tekst Test 123") == "Test 123"
    assert extract_one_shot_dictation("type Hello world") == "Hello world"
    assert extract_one_shot_dictation("wpisz") is None


def test_fast_path_routes_one_shot_dictation_even_with_app_keywords() -> None:
    # Dictated text containing "przełącz" or "Google" must NOT be stolen by LLM guards
    res = match_fast_path("wpisz Otwórz Google i przełącz na stronę")
    assert res is not None
    assert res.source == "fast_path"
    assert len(res.actions) == 1
    assert res.actions[0].type == "type_text"
    assert res.actions[0].text == "Otwórz Google i przełącz na stronę"
