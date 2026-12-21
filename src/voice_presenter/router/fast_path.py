"""Diacritic-tolerant Polish & English ultra-fast deterministic command matcher (~1 ms)."""

from __future__ import annotations

import re
import time
import unicodedata

from voice_presenter.models import Action, RouteDecision

# Polish & English cardinal/ordinal number words for slide counts & workspace numbers
NUMBER_WORDS: dict[str, int] = {
    "jeden": 1,
    "pierwszy": 1,
    "pierwsza": 1,
    "pierwszego": 1,
    "one": 1,
    "first": 1,
    "dwa": 2,
    "dwie": 2,
    "drugi": 2,
    "druga": 2,
    "drugiego": 2,
    "two": 2,
    "second": 2,
    "trzy": 3,
    "trzeci": 3,
    "trzecia": 3,
    "trzeciego": 3,
    "three": 3,
    "third": 3,
    "cztery": 4,
    "czwarty": 4,
    "czwarta": 4,
    "four": 4,
    "fourth": 4,
    "piec": 5,
    "piaty": 5,
    "piata": 5,
    "five": 5,
    "fifth": 5,
    "szesc": 6,
    "szosty": 6,
    "six": 6,
    "siedem": 7,
    "siodmy": 7,
    "seven": 7,
    "osiem": 8,
    "osmy": 8,
    "eight": 8,
    "dziewiec": 9,
    "dziewiaty": 9,
    "nine": 9,
    "dziesiec": 10,
    "dziesiaty": 10,
    "ten": 10,
}

# Leading Polish fillers (excludes bare English "no" before English commands)
LEADING_FILLERS = re.compile(
    r"^(?:(?:dobra|okej|ok|teraz|prosze|poprosze|no dobra|no to|czy mozesz|mozesz|moglbys|wez|eee|yyy|yy|ee|e)\s+)+"
)
TRAILING_FILLERS = re.compile(r"(?:\s+(?:prosze|poprosze|please|now|teraz))+$")


def normalize_text(text: str) -> str:
    """Lowercase, strip Polish diacritics (including ł->l), and normalize punctuation/spaces."""
    s = text.strip().lower().replace("ł", "l")
    s = unicodedata.normalize("NFKD", s)
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = re.sub(r"[^\w\s]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


# Popular desktop apps for <1 ms deterministic open/focus (Polish declensions + English)
APP_ALIASES: dict[str, str] = {
    "word": "word",
    "worda": "word",
    "microsoft word": "word",
    "ms word": "word",
    "edytor tekstu": "word",
    "excel": "excel",
    "excela": "excel",
    "eksel": "excel",
    "eksela": "excel",
    "microsoft excel": "excel",
    "arkusz": "excel",
    "arkusz kalkulacyjny": "excel",
    "powerpoint": "powerpoint",
    "powerpointa": "powerpoint",
    "power point": "powerpoint",
    "power pointa": "powerpoint",
    "prezentacje": "powerpoint",
    "prezentacja": "powerpoint",
    "chrome": "chrome",
    "chroma": "chrome",
    "chrom": "chrome",
    "google chrome": "chrome",
    "edge": "edge",
    "edga": "edge",
    "microsoft edge": "edge",
    "przegladarke": "browser",
    "przegladarka": "browser",
    "internet": "browser",
    "browser": "browser",
    "kalkulator": "calculator",
    "calculator": "calculator",
    "calc": "calculator",
    "notatnik": "notepad",
    "notepad": "notepad",
    "eksplorator": "explorer",
    "eksplorator plikow": "explorer",
    "przegladarka plikow": "explorer",
    "przegladarke plikow": "explorer",
    "przegladarke aplikow": "explorer",
    "pliki": "explorer",
    "moj komputer": "explorer",
    "ten komputer": "explorer",
    "explorer": "explorer",
    "outlook": "outlook",
    "outlooka": "outlook",
    "poczte": "outlook",
    "poczta": "outlook",
    "mail": "outlook",
    "maila": "outlook",
    "paint": "paint",
    "painta": "paint",
    "pdf": "pdf",
    "adobe": "pdf",
    "acrobat": "pdf",
    "adobe reader": "pdf",
}

# Sorted longest-first so "microsoft word" / "eksplorator plikow" match before shorter aliases
_APP_ALIAS_PATTERN = "|".join(re.escape(k) for k in sorted(APP_ALIASES, key=len, reverse=True))
LAUNCH_APP_WITH_VERB_RE = re.compile(
    rf"^(?:otworz|otworzyc|uruchom|uruchomic|wlacz|wlaczyc|odpal|odpalic|pokaz|pokazac|"
    rf"przelacz na|przelaczyc na|przejdz na|przejdz do|open|start|launch|show|switch to)"
    rf"(?:\s+(?:program|aplikacje|okno|mi))?\s+({_APP_ALIAS_PATTERN})(?:\b|$)"
)
BARE_APP_RE = re.compile(rf"^({_APP_ALIAS_PATTERN})$")


def _parse_number(token: str) -> int | None:
    if token.isdigit():
        return int(token)
    return NUMBER_WORDS.get(token)


def match_fast_path(command: str) -> RouteDecision | None:
    """Match unambiguous, single-intent Polish/English presentation commands in <1 ms.

    Returns None for compound, window-specific, or open-ended commands so the LLM router
    can resolve them against the live list of open windows.
    """
    t0 = time.perf_counter()
    norm = normalize_text(command)
    cleaned = LEADING_FILLERS.sub("", norm)
    cleaned = TRAILING_FILLERS.sub("", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if not cleaned:
        return None

    # 0. One-shot dictation ("wpisz ...", "napisz ...", "dyktuj ...", "type ...")
    # Checked BEFORE compound/window-keyword guards so dictated text can contain any words.
    from voice_presenter.router.dictation import extract_one_shot_dictation

    dictated = extract_one_shot_dictation(command)
    if dictated:
        return RouteDecision(
            should_execute=True,
            confidence=0.98,
            reason="One-shot dictation",
            actions=[Action(type="type_text", text=dictated)],
            source="fast_path",
            latency_ms=round((time.perf_counter() - t0) * 1000, 2),
            raw_command=command,
        )

    # Never steal English negated phrases like "no next slide"
    if cleaned.startswith(("no ", "don t ", "dont ", "nie ")):
        return None

    # Never steal compound/chained commands (e.g. "panel 1 i zakładka 3", "następny slajd a potem powiększ")
    if re.search(
        r"\b(?:a potem|nastepnie|potem|oraz|i (?:zakladk|kart|wlacz|odtworz|powieksz|pomniejsz|nastepn|kolejn|poprzedn|cofnij|slajd|panel|pulpit|przelacz|pokaz|otworz|odswiez|wycisz|zatrzymaj|pauz|pelny|czarny))",
        cleaned,
    ):
        return None

    # 0b. Word document lifecycle (new, save, save as <name>, close, close without saving, quit Word)
    _save_as_matches = list(re.finditer(r"[^\W_]+", command.strip()))
    _save_as_norm = [normalize_text(m.group(0)) for m in _save_as_matches]
    _save_as_idx = 0
    while _save_as_idx < len(_save_as_norm) and _save_as_norm[_save_as_idx] in {
        "prosze", "poprosze", "teraz", "dobra", "okej", "ok", "czy", "mozesz", "moglbys", "wez"
    }:
        _save_as_idx += 1
    _save_as_rest = _save_as_norm[_save_as_idx:]
    _save_as_filename: str | None = None
    for _pat in (
        ("zapisz", "ten", "dokument", "jako"),
        ("zapisz", "ten", "plik", "jako"),
        ("zapisz", "dokument", "jako"),
        ("zapisz", "plik", "jako"),
        ("zapisac", "dokument", "jako"),
        ("zapisac", "plik", "jako"),
        ("zapisz", "jako"),
        ("zapisac", "jako"),
        ("save", "this", "document", "as"),
        ("save", "this", "file", "as"),
        ("save", "document", "as"),
        ("save", "file", "as"),
        ("save", "as"),
    ):
        plen = len(_pat)
        if len(_save_as_rest) > plen and tuple(_save_as_rest[:plen]) == _pat:
            end_pos = _save_as_matches[_save_as_idx + plen - 1].end()
            cand = command.strip()[end_pos:].strip(" .!?,;:-–—")
            if cand:
                _save_as_filename = cand
            break
    if _save_as_filename:
        return RouteDecision(
            should_execute=True,
            confidence=0.98,
            reason=f"Save Word document as {_save_as_filename!r}",
            actions=[Action(type="word_doc", word_command="save_as", filename=_save_as_filename)],
            source="fast_path",
            latency_ms=round((time.perf_counter() - t0) * 1000, 2),
            raw_command=command,
        )

    if re.match(
        r"^(?:(?:otworz|otworzyc|utworz|utworzyc|stworz|stworzyc|zrob|zrobic|zaloz|nowy|pusty)\s+)*"
        r"(?:nowy dokument\w*|nowego dokument\w*|pusty dokument\w*|nowy plik\w*|new document|blank document)(?:\b|$)",
        cleaned,
    ) or cleaned in {"utworz dokument", "stworz dokument", "utworzyc dokument", "stworzyc dokument"}:
        return RouteDecision(
            should_execute=True,
            confidence=0.98,
            reason="New Word document",
            actions=[Action(type="word_doc", word_command="new")],
            source="fast_path",
            latency_ms=round((time.perf_counter() - t0) * 1000, 2),
            raw_command=command,
        )

    if re.match(
        r"^(?:zapisz|zapisac)\s+(?:ten\s+)?(?:plik|dokument)(?:\b|$)",
        cleaned,
    ) or cleaned in {"save file", "save document"}:
        return RouteDecision(
            should_execute=True,
            confidence=0.98,
            reason="Save Word document",
            actions=[Action(type="word_doc", word_command="save")],
            source="fast_path",
            latency_ms=round((time.perf_counter() - t0) * 1000, 2),
            raw_command=command,
        )

    if re.match(
        r"^(?:zamknij|zamknac|wyjdz z)\s+(?:program\s+)?(?:worda|word)\s+(?:bez zapisywania|nie zapisuj|nie zapisujac)(?:\b|$)",
        cleaned,
    ) or cleaned in {"close word without saving", "quit word without saving"}:
        return RouteDecision(
            should_execute=True,
            confidence=0.98,
            reason="Quit Word without saving",
            actions=[Action(type="word_doc", word_command="quit_no_save")],
            source="fast_path",
            latency_ms=round((time.perf_counter() - t0) * 1000, 2),
            raw_command=command,
        )

    if re.match(
        r"^(?:zamknij|zamknac)(?:\s+(?:ten\s+)?(?:dokument|plik))?\s+(?:bez zapisywania|i nie zapisuj|nie zapisujac)(?:\b|$)",
        cleaned,
    ) or cleaned in {
        "nie zapisuj i zamknij",
        "nie zapisuj zamknij",
        "odrzuc zmiany",
        "close without saving",
        "close document without saving",
    }:
        return RouteDecision(
            should_execute=True,
            confidence=0.98,
            reason="Close document without saving",
            actions=[Action(type="word_doc", word_command="close_no_save")],
            source="fast_path",
            latency_ms=round((time.perf_counter() - t0) * 1000, 2),
            raw_command=command,
        )

    if re.match(
        r"^(?:zamknij|zamknac|wyjdz z)\s+(?:program\s+)?(?:worda|word)(?:\b|$)",
        cleaned,
    ) or cleaned in {"close word", "quit word"}:
        return RouteDecision(
            should_execute=True,
            confidence=0.98,
            reason="Close Word",
            actions=[Action(type="word_doc", word_command="quit")],
            source="fast_path",
            latency_ms=round((time.perf_counter() - t0) * 1000, 2),
            raw_command=command,
        )

    if re.match(
        r"^(?:zamknij|zamknac)\s+(?:ten\s+)?(?:dokument|plik)(?:\b|$)",
        cleaned,
    ) or cleaned in {"close document", "close file"}:
        return RouteDecision(
            should_execute=True,
            confidence=0.98,
            reason="Close document",
            actions=[Action(type="word_doc", word_command="close")],
            source="fast_path",
            latency_ms=round((time.perf_counter() - t0) * 1000, 2),
            raw_command=command,
        )

    # 0c. Deterministic allowlisted app open / focus ("otwórz Excela, ...", or bare exact "kalkulator")
    m_app = LAUNCH_APP_WITH_VERB_RE.match(cleaned) or BARE_APP_RE.fullmatch(cleaned)
    if m_app:
        target_name = m_app.group(1).strip()
        if canonical_app := APP_ALIASES.get(target_name):
            return RouteDecision(
                should_execute=True,
                confidence=0.98,
                reason=f"Launch/focus {canonical_app}",
                actions=[Action(type="launch_app", app=canonical_app)],
                source="fast_path",
                latency_ms=round((time.perf_counter() - t0) * 1000, 2),
                raw_command=command,
            )

    # Never greedily steal multi-step, app-targeted, or window-switching commands from the LLM router
    # (allow "pokaz slajdow" / "pokaz slajd N" / "pokaz panel N" to remain on the fast path)
    if re.search(
        r"\b(przelacz|otworz|przegladark|terminal|aplikacj|powerpoint|google|chrome|edge|excel|switch|focus|open|browser)\b",
        cleaned,
    ):
        return None
    if re.search(r"\bpokaz\b", cleaned) and not re.search(
        r"\bpokaz\s+(?:slajd|panel|pulpit|ekran|obszar)", cleaned
    ):
        return None

    def _decision(reason: str, actions: list[Action]) -> RouteDecision:
        return RouteDecision(
            should_execute=True,
            confidence=0.98,
            reason=reason,
            actions=actions,
            source="fast_path",
            latency_ms=round((time.perf_counter() - t0) * 1000, 2),
            raw_command=command,
        )

    # 1. First / last slide (supports "pierwszy slajd", "przejdź na pierwszy slajd", "na ostatni slajd")
    if cleaned in {
        "pierwszy slajd",
        "na pierwszy slajd",
        "przejdz na pierwszy slajd",
        "przejdz do pierwszego slajdu",
        "poczatek prezentacji",
        "na poczatek",
        "first slide",
        "go to first slide",
    }:
        return _decision("First slide", [Action(type="ppt_slide", ppt_command="first")])

    if cleaned in {
        "ostatni slajd",
        "na ostatni slajd",
        "przejdz na ostatni slajd",
        "przejdz do ostatniego slajdu",
        "na koniec",
        "last slide",
        "go to last slide",
    }:
        return _decision("Last slide", [Action(type="ppt_slide", ppt_command="last")])

    # 2. Jump to specific slide:
    #    - "slajd 5", "slajd numer 5", "przejdz do slajdu 3", "pokaz slajd 4", "go to slide 4"
    #    - "drugi slajd", "trzeci slajd", "przejdź na trzeci slajd"
    m = re.fullmatch(
        r"(?:przejdz do |przejdz na |skocz do |skocz na |idz do |pokaz |na |go to )?"
        r"(?:slajd(?:u)?|strony|strona|slide)\s+(?:numer\s+|nr\s+)?(\w+)",
        cleaned,
    )
    if not m:
        m = re.fullmatch(
            r"(?:przejdz na |przejdz do |skocz na |na |wlacz )?(\w+)\s+(?:slajd|strona|strone|slide)",
            cleaned,
        )
    if m:
        num = _parse_number(m.group(1))
        if num is not None and 1 <= num <= 500:
            return _decision(
                f"Jump to slide {num}",
                [Action(type="ppt_slide", ppt_command="goto", slide_number=num)],
            )

    # 3. Multi-slide forward/backward: "2 slajdy dalej", "dwa slajdy do przodu", "trzy slajdy wstecz"
    #    Uses ppt_slide(repeat=count) so unfocused PowerPoint COM AND keystroke fallback both work.
    m = re.fullmatch(
        r"(?:przejdz\s+|cofnij\s+|skip\s+|next\s+)?(\w+)\s+(?:slajd(?:y|ow)?|stron(?:y|e)?|slides?)\s*(dalej|do przodu|naprzod|wstecz|do tylu|w tyl|forward|back)?",
        cleaned,
    )
    if m:
        count = _parse_number(m.group(1))
        direction = m.group(2) or ""
        if count is not None and 2 <= count <= 10:
            if direction in {"wstecz", "do tylu", "w tyl", "back"} or cleaned.startswith("cofnij"):
                return _decision(
                    f"Previous {count} slides",
                    [Action(type="ppt_slide", ppt_command="previous", repeat=count)],
                )
            if direction in {"dalej", "do przodu", "naprzod", "forward"} or cleaned.startswith(
                ("next", "skip", "przejdz")
            ):
                return _decision(
                    f"Next {count} slides",
                    [Action(type="ppt_slide", ppt_command="next", repeat=count)],
                )

    # 4. Single slide navigation (Polish & English)
    if cleaned in {
        "nastepny slajd",
        "kolejny slajd",
        "nastepna strona",
        "kolejna strona",
        "slajd dalej",
        "dalej",
        "do przodu",
        "przejdz dalej",
        "next slide",
        "next page",
        "next",
    }:
        return _decision("Next slide", [Action(type="ppt_slide", ppt_command="next")])

    if cleaned in {
        "poprzedni slajd",
        "poprzednia strona",
        "cofnij slajd",
        "slajd wstecz",
        "cofnij",
        "wroc",
        "do tylu",
        "previous slide",
        "previous page",
        "go back",
        "back",
    }:
        return _decision("Previous slide", [Action(type="ppt_slide", ppt_command="previous")])

    # 5. Presentation lifecycle & screen blanking
    if cleaned in {
        "rozpocznij prezentacje",
        "uruchom prezentacje",
        "start prezentacji",
        "pokaz slajdow",
        "start presentation",
    }:
        return _decision("Start presentation", [Action(type="ppt_slide", ppt_command="start")])

    if cleaned in {
        "wyjdz z prezentacji",
        "zakoncz prezentacje",
        "koniec prezentacji",
        "zamknij prezentacje",
        "exit presentation",
        "stop presentation",
    }:
        return _decision("Exit presentation", [Action(type="ppt_slide", ppt_command="exit")])

    if cleaned in {"czarny ekran", "zgas ekran", "black screen"}:
        return _decision(
            "Toggle black screen", [Action(type="ppt_slide", ppt_command="black_screen")]
        )

    # 6. Fullscreen, zoom, browser tabs
    if cleaned in {"pelny ekran", "tryb pelnoekranowy", "fullscreen", "full screen"}:
        return _decision("Toggle fullscreen", [Action(type="send_key", key="f11")])

    if cleaned in {"powieksz", "przybliz", "zoom in"}:
        return _decision("Zoom in", [Action(type="send_key", key="ctrl+plus")])

    if cleaned in {"pomniejsz", "oddal", "zoom out"}:
        return _decision("Zoom out", [Action(type="send_key", key="ctrl+minus")])

    if cleaned in {"resetuj powiekszenie", "normalny rozmiar", "reset zoom"}:
        return _decision("Reset zoom", [Action(type="send_key", key="ctrl+0")])

    if cleaned in {
        "nastepna karta",
        "kolejna karta",
        "karta kolejna",
        "karta nastepna",
        "nastepna zakladka",
        "kolejna zakladka",
        "zakladka kolejna",
        "zakladka nastepna",
        "next tab",
    }:
        return _decision("Next browser tab", [Action(type="send_key", key="ctrl+tab")])

    if cleaned in {
        "poprzednia karta",
        "karta poprzednia",
        "poprzednia zakladka",
        "zakladka poprzednia",
        "previous tab",
    }:
        return _decision("Previous browser tab", [Action(type="send_key", key="ctrl+shift+tab")])

    if cleaned in {"odswiez", "odswiez strone", "przeladuj", "przeladuj strone", "refresh", "reload"}:
        return _decision("Refresh page", [Action(type="send_key", key="f5")])

    if cleaned in {
        "poprzednie okno",
        "wroc do poprzedniego okna",
        "wroc do tamtego okna",
        "poprzedni panel",
        "wroc do poprzedniego panelu",
        "previous window",
    }:
        return _decision("Switch to previous window", [Action(type="send_key", key="alt+tab")])

    if cleaned in {"przewin w dol", "w dol", "nizej", "scroll down"}:
        return _decision("Scroll down", [Action(type="send_key", key="page_down")])

    if cleaned in {"przewin w gore", "w gore", "wyzej", "scroll up"}:
        return _decision("Scroll up", [Action(type="send_key", key="page_up")])

    if cleaned in {
        "pauza",
        "zatrzymaj wideo",
        "wznow wideo",
        "wlacz wideo",
        "odtworz",
        "odtworz wideo",
        "uruchom wideo",
        "start wideo",
        "play",
        "play wideo",
        "wideo play",
        "graj",
        "graj wideo",
        "pause",
    }:
        return _decision("Play/pause media", [Action(type="send_key", key="media_play_pause")])

    if cleaned in {"zamknij karte", "zamknij zakladke", "close tab"}:
        return _decision("Close tab", [Action(type="send_key", key="ctrl+w")])

    # Jump to browser tab 1..9: "zakładka 1", "zakładka numer 3", "karta druga", "tab 2"
    m = re.fullmatch(
        r"(?:przejdz na |przejdz do |na )?(?:zakladk[aei]|kart[aei]|tab)\s+(?:numer\s+|nr\s+)?(\w+)",
        cleaned,
    )
    if not m:
        m = re.fullmatch(
            r"(?:przejdz na |na )?(\w+)\s+(?:zakladk[aei]|kart[aei]|tab)",
            cleaned,
        )
    if m:
        tab_num = _parse_number(m.group(1))
        if tab_num is not None and 1 <= tab_num <= 9:
            return _decision(
                f"Switch to browser tab {tab_num}",
                [Action(type="send_key", key=f"ctrl+{tab_num}")],
            )

    # 7. Workspace / panel / virtual desktop switching (exact or leading phrase)
    m = re.match(
        r"^(?:pokaz |przejdz na |wroc na |wroc |na )?(?:panel|pulpit|obszar roboczy|ekran|workspace|desktop)\s+(?:numer\s+|nr\s+)?(\w+)\b",
        cleaned,
    )
    if m:
        ws = _parse_number(m.group(1))
        if ws is not None and 1 <= ws <= 10:
            return _decision(
                f"Switch to workspace {ws}",
                [Action(type="switch_workspace", workspace=ws)],
            )

    # 8. Audio control
    if cleaned in {"wycisz", "wylacz dzwiek", "cisza", "mute"}:
        return _decision("Mute audio", [Action(type="set_audio", audio_action="mute")])

    if cleaned in {"odcisz", "wlacz dzwiek", "unmute"}:
        return _decision("Unmute audio", [Action(type="set_audio", audio_action="unmute")])

    if cleaned in {"glosniej", "podglosnij", "volume up"}:
        return _decision("Volume up", [Action(type="set_audio", audio_action="volume_up")])

    if cleaned in {"ciszej", "scisz", "volume down"}:
        return _decision("Volume down", [Action(type="set_audio", audio_action="volume_down")])

    # 9. Leading multi-word slide commands followed by continuous presentation speech
    #    e.g. "następny slajd sytuację", "poprzedni slajd, bardzo dobrze", "drugi slajd i teraz..."
    #    (Single-word commands like "dalej" stay exact-match only to avoid false positives.)
    leading_patterns: list[tuple[str, str, list[Action]]] = [
        (
            r"^(?:nastepny slajd|kolejny slajd|nastepna strona|kolejna strona|slajd dalej|next slide|next page)\b",
            "Next slide (leading phrase)",
            [Action(type="ppt_slide", ppt_command="next")],
        ),
        (
            r"^(?:poprzedni slajd|poprzednia strona|cofnij slajd|slajd wstecz|previous slide|previous page)\b",
            "Previous slide (leading phrase)",
            [Action(type="ppt_slide", ppt_command="previous")],
        ),
        (
            r"^(?:(?:przejdz na |na )?pierwszy slajd|poczatek prezentacji|first slide)\b",
            "First slide (leading phrase)",
            [Action(type="ppt_slide", ppt_command="first")],
        ),
        (
            r"^(?:(?:przejdz na |na )?ostatni slajd|last slide)\b",
            "Last slide (leading phrase)",
            [Action(type="ppt_slide", ppt_command="last")],
        ),
        (
            r"^(?:czarny ekran|zgas ekran|black screen)\b",
            "Toggle black screen (leading phrase)",
            [Action(type="ppt_slide", ppt_command="black_screen")],
        ),
    ]
    for pattern, reason, actions in leading_patterns:
        if re.match(pattern, cleaned):
            return _decision(reason, actions)

    # Leading slide number / ordinal with trailing speech: "slajd 5 i zobaczmy", "drugi slajd proszę teraz..."
    m = re.match(
        r"^(?:przejdz do |przejdz na |skocz do |na |go to )?"
        r"(?:slajd(?:u)?|slide)\s+(?:numer\s+|nr\s+)?(\w+)\b",
        cleaned,
    )
    if not m:
        m = re.match(
            r"^(?:przejdz na |na )?(drugi|trzeci|czwarty|piaty|szosty|siodmy|osmy|dziewiaty|dziesiaty)\s+(?:slajd|slide)\b",
            cleaned,
        )
    if m:
        num = _parse_number(m.group(1))
        if num is not None and 1 <= num <= 500:
            return _decision(
                f"Jump to slide {num} (leading phrase)",
                [Action(type="ppt_slide", ppt_command="goto", slide_number=num)],
            )

    return None
