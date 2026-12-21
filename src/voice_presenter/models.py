"""Typed data models for windows, actions, and routing decisions."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

ActionType = Literal[
    "focus_window",
    "launch_app",
    "switch_workspace",
    "send_key",
    "type_text",
    "set_audio",
    "ppt_slide",
    "word_doc",
    "noop",
]

WordCommand = Literal[
    "new",
    "save",
    "save_as",
    "close",
    "close_no_save",
    "quit",
    "quit_no_save",
]

AudioAction = Literal[
    "mute",
    "unmute",
    "toggle_mute",
    "volume_up",
    "volume_down",
]

PptCommand = Literal[
    "next",
    "previous",
    "first",
    "last",
    "goto",
    "start",
    "exit",
    "black_screen",
]


class WindowInfo(BaseModel):
    """Normalized representation of an open desktop window across OSes."""

    id: str = Field(description="OS-specific handle (Hyprland address or Win32 HWND)")
    app: str = Field(description="Application class or process executable name")
    title: str = Field(description="Visible window title")
    workspace: str | int | None = Field(default=None, description="Workspace or desktop id")
    focused: bool = Field(default=False, description="Whether the window currently has focus")
    extra: dict[str, Any] = Field(default_factory=dict)

    def compact_summary(self) -> str:
        """Compact single-line representation for LLM prompts (sanitized against injection)."""
        safe_title = "".join(max(ch, " ") for ch in self.title)
        safe_title = " ".join(safe_title.split())[:90]
        safe_app = "".join(max(ch, " ") for ch in self.app)[:40]
        ws = f" [ws:{self.workspace}]" if self.workspace is not None else ""
        focus = " *ACTIVE*" if self.focused else ""
        return f"- id={self.id} | app={safe_app} | title={safe_title!r}{ws}{focus}"


class Action(BaseModel):
    """Flat, allowlisted desktop action schema optimized for 3B–8B local LLMs."""

    type: ActionType
    target_window_id: str | None = Field(
        default=None,
        description="Exact window id from the open window list, or null for the active window.",
    )
    app: str | None = Field(
        default=None,
        description=(
            "Allowlisted application key for launch_app: word, excel, powerpoint, chrome, "
            "edge, browser, calculator, notepad, explorer, outlook, paint, pdf."
        ),
    )
    key: str | None = Field(
        default=None,
        description=(
            "Canonical key name for send_key: right, left, up, down, page_down, page_up, "
            "home, end, f5, f11, escape, space, enter, tab, ctrl+tab, ctrl+shift+tab, "
            "ctrl+plus, ctrl+minus, ctrl+0, alt+tab, b, w."
        ),
    )
    repeat: int = Field(
        default=1,
        ge=1,
        le=10,
        description="Number of times to repeat a key press (1-10).",
    )
    workspace: int | None = Field(
        default=None,
        ge=1,
        le=10,
        description="Target workspace/desktop number (1-10) for switch_workspace.",
    )
    text: str | None = Field(
        default=None,
        max_length=200,
        description="Unicode text to type for type_text.",
    )
    audio_action: AudioAction | None = Field(
        default=None,
        description="Audio command for set_audio.",
    )
    ppt_command: PptCommand | None = Field(
        default=None,
        description="PowerPoint slideshow command for ppt_slide.",
    )
    slide_number: int | None = Field(
        default=None,
        ge=1,
        le=500,
        description="1-based slide index when ppt_command == 'goto'.",
    )
    word_command: WordCommand | None = Field(
        default=None,
        description="Microsoft Word document command for word_doc.",
    )
    filename: str | None = Field(
        default=None,
        max_length=120,
        description="Document name (without path) when word_command == 'save_as'.",
    )


class LLMRoutePayload(BaseModel):
    """Strict JSON schema returned by the local router LLM."""

    should_execute: bool = Field(
        description="True only if the user clearly issued a computer-control command."
    )
    confidence: float = Field(
        ge=0.0,
        le=1.0,
        description="Confidence score between 0.0 and 1.0.",
    )
    reason: str = Field(
        default="",
        description="Optional short explanation.",
    )
    actions: list[Action] = Field(
        default_factory=list,
        description="Ordered list of safe actions to execute.",
    )


class RouteDecision(BaseModel):
    """Final routing decision emitted by fast-path or LLM router."""

    should_execute: bool
    confidence: float = Field(ge=0.0, le=1.0)
    reason: str
    actions: list[Action] = Field(default_factory=list)
    source: Literal["fast_path", "llm", "none"] = "none"
    latency_ms: float = 0.0
    raw_command: str = ""
