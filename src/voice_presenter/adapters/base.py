"""Abstract OS adapter interface and in-memory mock for testing."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field

from voice_presenter.models import AudioAction, PptCommand, WindowInfo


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

    def notify(self, title: str, message: str) -> None:
        self.events.append(("notify", title, message))
