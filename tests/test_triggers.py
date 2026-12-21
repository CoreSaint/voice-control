"""Unit tests for spoken prefix and presentation-mode trigger gating."""

from voice_presenter.audio.triggers import SpokenTriggerGate
from voice_presenter.config import TriggerConfig


def test_prefix_trigger_strips_prefix_preserving_polish_diacritics() -> None:
    gate = SpokenTriggerGate(TriggerConfig(mode="prefix"))
    res = gate.check("Dell, przełącz na przeglądarkę i następny slajd")
    assert res.triggered is True
    assert res.matched_trigger == "dell"
    assert res.command == "przełącz na przeglądarkę i następny slajd"


def test_multiword_prefix_works_mid_sentence() -> None:
    gate = SpokenTriggerGate(TriggerConfig(mode="prefix"))
    res = gate.check("I to kończy ten temat, hej dell następny slajd")
    assert res.triggered is True
    assert res.matched_trigger == "hej dell"
    assert res.command == "następny slajd"


def test_prefix_mode_ignores_normal_presentation_talk() -> None:
    gate = SpokenTriggerGate(TriggerConfig(mode="prefix"))
    assert gate.check("Następny slajd pokazuje wyniki kwartalne").triggered is False
    assert gate.check("Następny slajd").triggered is False
    assert gate.check("Dell").triggered is False


def test_single_word_trigger_works_inside_continuous_sentence() -> None:
    gate = SpokenTriggerGate(TriggerConfig(mode="prefix"))
    res = gate.check("No dobra, i teraz dell drugi slajd")
    assert res.triggered is True
    assert res.matched_trigger == "dell"
    assert res.command == "drugi slajd"

    res_variant = gate.check("Okay del, przełącz na przeglądarkę")
    assert res_variant.triggered is True
    assert res_variant.matched_trigger == "del"
    assert res_variant.command == "przełącz na przeglądarkę"


def test_presentation_mode_allows_natural_cues_but_ignores_long_sentences() -> None:
    gate = SpokenTriggerGate(TriggerConfig(mode="presentation"))
    cue = gate.check("Następny slajd proszę")
    assert cue.triggered is True
    assert cue.matched_trigger == "cue:nastepny slajd"

    ord_cue = gate.check("No dobra, drugi slajd proszę")
    assert ord_cue.triggered is True
    assert ord_cue.command == "drugi slajd"

    # Talking *about* the next slide in a sentence must NOT accidentally advance it
    talk = gate.check("Jak widzicie na następny slajd wrócimy za chwilę")
    assert talk.triggered is False
