"""Safe action executor with cooldown and dry-run protection."""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from voice_presenter.adapters.base import OSAdapter
from voice_presenter.models import Action, RouteDecision


@dataclass
class ExecutionResult:
    executed: bool
    dry_run: bool
    summary: list[str] = field(default_factory=list)
    skipped_reason: str = ""


class ActionExecutor:
    """Executes validated RouteDecision actions against the active OSAdapter."""

    def __init__(
        self,
        adapter: OSAdapter,
        *,
        dry_run: bool = False,
        cooldown_seconds: float = 0.8,
        notifications: bool = False,
    ) -> None:
        self.adapter = adapter
        self.dry_run = dry_run
        self.cooldown_seconds = cooldown_seconds
        self.notifications = notifications
        self._last_exec_ts = 0.0

    def execute(self, decision: RouteDecision, *, bypass_cooldown: bool = False) -> ExecutionResult:
        if not decision.should_execute or not decision.actions:
            return ExecutionResult(
                executed=False,
                dry_run=self.dry_run,
                skipped_reason=decision.reason or "No actions to execute.",
            )

        now = time.monotonic()
        if not bypass_cooldown and (now - self._last_exec_ts) < self.cooldown_seconds:
            return ExecutionResult(
                executed=False,
                dry_run=self.dry_run,
                skipped_reason="Cooldown active (ignored rapid duplicate).",
            )

        summaries: list[str] = []
        for action in decision.actions:
            desc = self._describe(action)
            summaries.append(desc)
            if not self.dry_run:
                self._run_action(action)

        self._last_exec_ts = now
        if self.notifications and not self.dry_run:
            self.adapter.notify("Voice Presenter", "; ".join(summaries))

        return ExecutionResult(executed=True, dry_run=self.dry_run, summary=summaries)

    def _run_action(self, action: Action) -> None:
        if action.type == "focus_window" and action.target_window_id:
            self.adapter.focus_window(action.target_window_id)
        elif action.type == "switch_workspace" and action.workspace is not None:
            self.adapter.switch_workspace(action.workspace)
        elif action.type == "send_key" and action.key:
            self.adapter.send_key(
                action.key,
                target_window_id=action.target_window_id,
                repeat=action.repeat,
            )
        elif action.type == "type_text" and action.text:
            self.adapter.type_text(action.text)
        elif action.type == "set_audio" and action.audio_action:
            self.adapter.set_audio(action.audio_action)
        elif action.type == "ppt_slide" and action.ppt_command:
            count = action.repeat if action.ppt_command in {"next", "previous"} else 1
            for _ in range(max(1, count)):
                self.adapter.ppt_slide(
                    action.ppt_command,
                    slide_number=action.slide_number,
                    target_window_id=action.target_window_id,
                )

    @staticmethod
    def _describe(action: Action) -> str:
        if action.type == "focus_window":
            return f"focus_window({action.target_window_id})"
        if action.type == "switch_workspace":
            return f"switch_workspace({action.workspace})"
        if action.type == "send_key":
            target = f", target={action.target_window_id}" if action.target_window_id else ""
            rep = f" x{action.repeat}" if action.repeat > 1 else ""
            return f"send_key({action.key}{rep}{target})"
        if action.type == "type_text":
            return f"type_text({action.text!r})"
        if action.type == "set_audio":
            return f"set_audio({action.audio_action})"
        if action.type == "ppt_slide":
            extra = f" #{action.slide_number}" if action.slide_number else ""
            rep = (
                f" x{action.repeat}"
                if action.ppt_command in {"next", "previous"} and action.repeat > 1
                else ""
            )
            return f"ppt_slide({action.ppt_command}{extra}{rep})"
        return "noop"
