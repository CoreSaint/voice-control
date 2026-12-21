"""Unit tests for the Polish & English ultra-fast deterministic matcher."""

import pytest

from voice_presenter.router.fast_path import match_fast_path, normalize_text


def test_normalize_polish_diacritics() -> None:
    assert normalize_text("Następny slajd, proszę! Łódź.") == "nastepny slajd prosze lodz"


@pytest.mark.parametrize(
    ("phrase", "expected_type", "expected_field", "expected_value"),
    [
        ("następny slajd", "ppt_slide", "ppt_command", "next"),
        ("kolejny slajd proszę", "ppt_slide", "ppt_command", "next"),
        ("nastepna strona", "ppt_slide", "ppt_command", "next"),
        ("poprzedni slajd", "ppt_slide", "ppt_command", "previous"),
        ("cofnij slajd proszę", "ppt_slide", "ppt_command", "previous"),
        ("pierwszy slajd", "ppt_slide", "ppt_command", "first"),
        ("ostatni slajd", "ppt_slide", "ppt_command", "last"),
        ("rozpocznij prezentację", "ppt_slide", "ppt_command", "start"),
        ("wyjdź z prezentacji", "ppt_slide", "ppt_command", "exit"),
        ("czarny ekran", "ppt_slide", "ppt_command", "black_screen"),
        ("pełny ekran", "send_key", "key", "f11"),
        ("powiększ", "send_key", "key", "ctrl+plus"),
        ("pomniejsz", "send_key", "key", "ctrl+minus"),
        ("następna karta", "send_key", "key", "ctrl+tab"),
        ("wycisz", "set_audio", "audio_action", "mute"),
        ("głośniej", "set_audio", "audio_action", "volume_up"),
        ("next slide please", "ppt_slide", "ppt_command", "next"),
    ],
)
def test_fast_path_polish_and_english(
    phrase: str, expected_type: str, expected_field: str, expected_value: str
) -> None:
    decision = match_fast_path(phrase)
    assert decision is not None
    assert decision.should_execute is True
    assert decision.source == "fast_path"
    assert len(decision.actions) == 1
    action = decision.actions[0]
    assert action.type == expected_type
    assert getattr(action, expected_field) == expected_value


def test_fast_path_slide_number_and_counts() -> None:
    goto_num = match_fast_path("przejdź do slajdu 7")
    assert goto_num is not None
    assert goto_num.actions[0].ppt_command == "goto"
    assert goto_num.actions[0].slide_number == 7

    goto_word = match_fast_path("slajd numer pięć")
    assert goto_word is not None
    assert goto_word.actions[0].slide_number == 5

    goto_ordinal = match_fast_path("drugi slajd")
    assert goto_ordinal is not None
    assert goto_ordinal.actions[0].ppt_command == "goto"
    assert goto_ordinal.actions[0].slide_number == 2

    goto_ordinal2 = match_fast_path("przejdź na trzeci slajd proszę")
    assert goto_ordinal2 is not None
    assert goto_ordinal2.actions[0].slide_number == 3

    multi_fwd = match_fast_path("dwa slajdy dalej")
    assert multi_fwd is not None
    assert multi_fwd.actions[0].type == "ppt_slide"
    assert multi_fwd.actions[0].ppt_command == "next"
    assert multi_fwd.actions[0].repeat == 2

    multi_back = match_fast_path("3 slajdy wstecz")
    assert multi_back is not None
    assert multi_back.actions[0].type == "ppt_slide"
    assert multi_back.actions[0].ppt_command == "previous"
    assert multi_back.actions[0].repeat == 3

    # Edge cases caught by independent review
    assert match_fast_path("pokaz slajdow") is not None
    assert match_fast_path("pokaż slajd 5") is not None
    first_nav = match_fast_path("przejdź na pierwszy slajd")
    assert first_nav is not None and first_nav.actions[0].ppt_command == "first"
    last_nav = match_fast_path("na ostatni slajd")
    assert last_nav is not None and last_nav.actions[0].ppt_command == "last"
    assert match_fast_path("no next slide") is None


def test_fast_path_workspace_switch() -> None:
    d1 = match_fast_path("pulpit 2")
    assert d1 is not None
    assert d1.actions[0].type == "switch_workspace"
    assert d1.actions[0].workspace == 2

    d2 = match_fast_path("obszar roboczy trzeci")
    assert d2 is not None
    assert d2.actions[0].workspace == 3


@pytest.mark.parametrize(
    "phrase",
    [
        "przełącz na przeglądarkę i następny slajd",
        "pokaż terminal z kodem",
        "otwórz okno z wykresami",
        "dzisiaj porozmawiamy o architekturze mikroserwisów",
        "poprzedni slajd w Google Slides",
        "następny slajd w PowerPoint",
        "dalej przetwarza dane w tle",
        "panel 1 i zakładka 3",
        "następny slajd a potem powiększ",
        "czy mógłbyś przełączyć na przeglądarkę i włączyć zakładkę numer 1 proszę",
    ],
)
def test_fast_path_defers_complex_or_normal_speech_to_llm(phrase: str) -> None:
    assert match_fast_path(phrase) is None


def test_fast_path_leading_slide_phrases_with_trailing_narration() -> None:
    # Real phrases captured in live Polish test session
    d1 = match_fast_path("następny slajd sytuację.")
    assert d1 is not None and d1.actions[0].ppt_command == "next"

    d2 = match_fast_path("poprzedni slajd, bardzo dobrze.")
    assert d2 is not None and d2.actions[0].ppt_command == "previous"

    d3 = match_fast_path("poprzedni slajd i znowu będziemy ze...")
    assert d3 is not None and d3.actions[0].ppt_command == "previous"

    d4 = match_fast_path("drugi slajd i teraz omówimy wyniki")
    assert d4 is not None and d4.actions[0].ppt_command == "goto" and d4.actions[0].slide_number == 2


def test_fast_path_browser_tab_numbers() -> None:
    t1 = match_fast_path("zakładka numer 1")
    assert t1 is not None and t1.actions[0].key == "ctrl+1"

    t2 = match_fast_path("druga zakładka")
    assert t2 is not None and t2.actions[0].key == "ctrl+2"

    t3 = match_fast_path("karta 5")
    assert t3 is not None and t3.actions[0].key == "ctrl+5"

    # Expanded popular commands from live Polish testing
    assert match_fast_path("zakładka kolejna") is not None
    r = match_fast_path("e odśwież stronę.")
    assert r is not None and r.actions[0].key == "f5"

    p = match_fast_path("panel 3 i będzie")
    assert p is not None and p.actions[0].type == "switch_workspace" and p.actions[0].workspace == 3

    p2 = match_fast_path("pokaż panel drugi")
    assert p2 is not None and p2.actions[0].workspace == 2

    prev = match_fast_path("wróć do poprzedniego panelu.")
    assert prev is not None and prev.actions[0].key == "alt+tab"

    sc = match_fast_path("przewiń w dół")
    assert sc is not None and sc.actions[0].key == "page_down"

    for media_cmd in ("włącz wideo", "play wideo", "odtwórz wideo", "graj wideo"):
        mc = match_fast_path(media_cmd)
        assert mc is not None and mc.actions[0].key == "media_play_pause"

    p3 = match_fast_path("Wróć panel trzy.")
    assert p3 is not None and p3.actions[0].workspace == 3


@pytest.mark.parametrize(
    ("phrase", "expected_app"),
    [
        ("otwórz Excela", "excel"),
        ("uruchom program Word", "word"),
        ("włącz PowerPointa", "powerpoint"),
        ("pokaż Chrome", "chrome"),
        ("otwórz przeglądarkę proszę", "browser"),
        ("uruchom kalkulator", "calculator"),
        ("otwórz notatnik", "notepad"),
        ("pokaż pocztę", "outlook"),
        ("otwórz eksplorator plików", "explorer"),
        ("start excel", "excel"),
        ("open calculator", "calculator"),
        ("otwórz Excela, zobaczmy czy teraz uda mu się.", "excel"),
        ("możesz otworzyć Excel, zobaczymy teraz.", "excel"),
        ("przeglądarkę plików", "explorer"),
        ("kalkulator", "calculator"),
    ],
)
def test_fast_path_launch_popular_apps(phrase: str, expected_app: str) -> None:
    d = match_fast_path(phrase)
    assert d is not None
    assert d.source == "fast_path"
    assert len(d.actions) == 1
    assert d.actions[0].type == "launch_app"
    assert d.actions[0].app == expected_app


def test_fast_path_new_and_save_document() -> None:
    for phrase in ("otwórz nowy dokument.", "pusty dokument", "utwórz nowy dokument", "new document"):
        d = match_fast_path(phrase)
        assert d is not None and d.actions[0].type == "word_doc" and d.actions[0].word_command == "new", phrase

    s = match_fast_path("zapisz dokument")
    assert s is not None and s.actions[0].type == "word_doc" and s.actions[0].word_command == "save"

    sa = match_fast_path("zapisz dokument jako Wykład grudzień.")
    assert sa is not None and sa.actions[0].type == "word_doc"
    assert sa.actions[0].word_command == "save_as"
    assert sa.actions[0].filename == "Wykład grudzień"

    sa2 = match_fast_path("zapisz jako Notatka 1")
    assert sa2 is not None and sa2.actions[0].word_command == "save_as"
    assert sa2.actions[0].filename == "Notatka 1"

    sa3 = match_fast_path("Proszę zapisz jako Raport grudzień")
    assert sa3 is not None and sa3.actions[0].word_command == "save_as"
    assert sa3.actions[0].filename == "Raport grudzień"

    # Bare app nouns followed by other words must NOT be hijacked as launch_app
    assert match_fast_path("word zapisz plik") is None
    assert match_fast_path("internet nie działa") is None

    cns = match_fast_path("zamknij dokument bez zapisywania")
    assert cns is not None and cns.actions[0].word_command == "close_no_save"

    qns = match_fast_path("zamknij Worda bez zapisywania")
    assert qns is not None and qns.actions[0].word_command == "quit_no_save"

    qw = match_fast_path("zamknij Worda")
    assert qw is not None and qw.actions[0].word_command == "quit"

    cd = match_fast_path("zamknij dokument")
    assert cd is not None and cd.actions[0].word_command == "close"
