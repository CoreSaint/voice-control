"""Abstract OS adapter interface and in-memory mock for testing."""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
from abc import ABC, abstractmethod
from dataclasses import dataclass, field

from voice_presenter.models import AudioAction, PptCommand, WindowInfo, WordCommand

logger = logging.getLogger(__name__)

# Allowlisted applications: canonical key -> (window match tokens, Windows ShellExecute targets, Linux commands)
ALLOWED_APPS: dict[str, tuple[tuple[str, ...], tuple[str, ...], tuple[list[str], ...]]] = {
    "word": (
        ("winword", "microsoft word", "libreoffice writer"),
        ("winword",),
        (["libreoffice", "--writer"],),
    ),
    "excel": (
        ("excel", "libreoffice calc"),
        ("excel",),
        (["libreoffice", "--calc"],),
    ),
    "powerpoint": (
        ("powerpnt", "powerpoint", "libreoffice impress"),
        ("powerpnt",),
        (["libreoffice", "--impress"],),
    ),
    "chrome": (
        ("chrome", "chromium"),
        ("chrome",),
        (["google-chrome"], ["chromium"], ["chromium-browser"]),
    ),
    "edge": (
        ("msedge", "microsoft edge"),
        ("msedge",),
        (["microsoft-edge"],),
    ),
    "browser": (
        ("chrome", "msedge", "firefox", "brave", "opera", "chromium"),
        ("chrome", "msedge"),
        (["google-chrome"], ["chromium"], ["firefox"]),
    ),
    "calculator": (
        ("calculator", "kalkulator", "calc"),
        ("calc",),
        (["gnome-calculator"], ["kcalc"], ["qalculate-gtk"]),
    ),
    "notepad": (
        ("notepad", "notatnik"),
        ("notepad",),
        (["gedit"], ["kate"], ["mousepad"]),
    ),
    "explorer": (
        ("explorer", "eksplorator", "nautilus", "dolphin", "thunar"),
        ("explorer",),
        (["nautilus"], ["dolphin"], ["thunar"]),
    ),
    "outlook": (
        ("outlook", "thunderbird", "poczta", "mail"),
        ("outlook", "mailto:"),
        (["thunderbird"],),
    ),
    "paint": (
        ("mspaint", "paint"),
        ("mspaint",),
        (["kolourpaint"], ["gimp"]),
    ),
    "pdf": (
        ("acrobat", "acrord32", "foxit", "sumatrapdf", "evince", "okular", ".pdf"),
        ("Acrobat", "AcroRd32"),
        (["evince"], ["okular"]),
    ),
}


class OSAdapter(ABC):
    """Cross-platform interface implemented by Linux Hyprland and Windows adapters."""

    @property
    @abstractmethod
    def name(self) -> str:
        """Human-readable adapter name."""

    @abstractmethod
    def list_windows(self) -> list[WindowInfo]:
        """Return currently open top-level windows."""

    @abstractmethod
    def focus_window(self, window_id: str) -> None:
        """Bring the given window to the foreground."""

    @abstractmethod
    def switch_workspace(self, workspace: int) -> None:
        """Switch to a 1-based workspace / virtual desktop."""

    @abstractmethod
    def send_key(
        self,
        key: str,
        target_window_id: str | None = None,
        repeat: int = 1,
    ) -> None:
        """Send a canonical key or shortcut (e.g. 'right', 'f5', 'ctrl+plus')."""

    @abstractmethod
    def type_text(self, text: str) -> None:
        """Type arbitrary Unicode text (including Polish diacritics)."""

    @abstractmethod
    def set_audio(self, action: AudioAction) -> None:
        """Mute, unmute, or adjust system output volume."""

    def ppt_slide(
        self,
        command: PptCommand,
        slide_number: int | None = None,
        target_window_id: str | None = None,
    ) -> None:
        """Control a slideshow. Subclasses may use native COM (PowerPoint) or keystrokes."""
        key_map: dict[PptCommand, str] = {
            "next": "right",
            "previous": "left",
            "first": "home",
            "last": "end",
            "start": "f5",
            "exit": "escape",
            "black_screen": "b",
        }
        if command == "goto" and slide_number is not None:
            # Universal fallback used by PowerPoint / Impress / PDF viewers: digits + Enter
            if target_window_id:
                self.focus_window(target_window_id)
            self.type_text(str(slide_number))
            self.send_key("enter", target_window_id=target_window_id)
            return

        if key := key_map.get(command):
            self.send_key(key, target_window_id=target_window_id)

    def notify(self, title: str, message: str) -> None:
        """Show a non-blocking desktop notification (no-op by default)."""

    def word_doc(self, command: WordCommand, filename: str | None = None) -> None:
        """Control Word/document creation, saving, and closing (COM on Windows, keys elsewhere)."""
        del filename
        if command == "new":
            self.send_key("ctrl+n")
        elif command in {"save", "save_as"}:
            self.send_key("ctrl+s")
        elif command in {"close", "close_no_save", "quit", "quit_no_save"}:
            self.send_key("ctrl+w")

    def launch_app(self, app: str) -> None:
        """Focus an allowlisted app if already open, otherwise launch it safely."""
        spec = ALLOWED_APPS.get(app.lower())
        if spec is None:
            raise ValueError(f"Application {app!r} is not in the allowlist.")
        match_tokens, win_targets, linux_cmds = spec

        # 1. If already open, bring existing window to front (process name first, then title)
        browser_apps = {"chrome", "msedge", "firefox", "brave", "opera", "chromium"}
        try:
            wins = self.list_windows()
            for w in wins:
                if any(tok in w.app.lower() for tok in match_tokens):
                    self.focus_window(w.id)
                    return
            for w in wins:
                if app.lower() not in {"chrome", "edge", "browser"} and any(
                    b in w.app.lower() for b in browser_apps
                ):
                    continue
                if any(tok in w.title.lower() for tok in match_tokens):
                    self.focus_window(w.id)
                    return
        except Exception as exc:  # noqa: BLE001 — fall through to launch if window list fails
            logger.debug("Window lookup before launch_app(%s) failed: %s", app, exc)

        # 2. Launch via OS-safe allowlisted command
        if sys.platform == "win32":
            last_err: Exception | None = None
            for target in win_targets:
                try:
                    os.startfile(target)  # type: ignore[attr-defined]
                    return
                except OSError as exc:
                    last_err = exc
            if last_err is not None:
                raise RuntimeError(f"Could not launch {app}: {last_err}") from last_err
        else:
            for cmd in linux_cmds:
                if shutil.which(cmd[0]):
                    subprocess.Popen(
                        cmd,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        start_new_session=True,
                    )
                    return
            raise RuntimeError(f"Could not find installed Linux app for {app!r}.")

    def health_check(self) -> dict[str, str]:
        """Return diagnostic checks for `voice-presenter doctor`."""
        return {"adapter": self.name}


@dataclass
class MockOSAdapter(OSAdapter):
    """Records all calls for unit tests and dry-run demos."""

    windows: list[WindowInfo] = field(default_factory=list)
    events: list[tuple] = field(default_factory=list)

    @property
    def name(self) -> str:
        return "mock"

    def list_windows(self) -> list[WindowInfo]:
        return list(self.windows)

    def focus_window(self, window_id: str) -> None:
        self.events.append(("focus_window", window_id))

    def launch_app(self, app: str) -> None:
        self.events.append(("launch_app", app))

    def switch_workspace(self, workspace: int) -> None:
        self.events.append(("switch_workspace", workspace))

    def send_key(
        self,
        key: str,
        target_window_id: str | None = None,
        repeat: int = 1,
    ) -> None:
        self.events.append(("send_key", key, target_window_id, repeat))

    def type_text(self, text: str) -> None:
        self.events.append(("type_text", text))

    def set_audio(self, action: AudioAction) -> None:
        self.events.append(("set_audio", action))

    def ppt_slide(
        self,
        command: PptCommand,
        slide_number: int | None = None,
        target_window_id: str | None = None,
    ) -> None:
        self.events.append(("ppt_slide", command, slide_number, target_window_id))

    def word_doc(self, command: WordCommand, filename: str | None = None) -> None:
        self.events.append(("word_doc", command, filename))

    def notify(self, title: str, message: str) -> None:
        self.events.append(("notify", title, message))
