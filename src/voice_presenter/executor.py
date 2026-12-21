"""Safe action executor with cooldown, opt-in typing, and dry-run protection."""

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
        allow_type_text: bool = False,
    ) -> None:
        self.adapter = adapter
        self.dry_run = dry_run
        self.cooldown_seconds = cooldown_seconds
        self.notifications = notifications
        self.allow_type_text = allow_type_text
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
        valid_actions = [
            a
            for a in decision.actions
            if not (a.type == "type_text" and not self.allow_type_text)
            and self._describe(a) not in {"", "noop"}
        ]
        for idx, action in enumerate(valid_actions):
            desc = self._describe(action)
            summaries.append(desc)
            if not self.dry_run:
                self._run_action(action)
                # Let newly focused windows/workspaces settle before delivering chained shortcuts
                if idx + 1 < len(valid_actions) and action.type in {
                    "focus_window",
                    "launch_app",
                    "switch_workspace",
                }:
                    time.sleep(0.15)

        if not summaries:
            return ExecutionResult(
                executed=False,
                dry_run=self.dry_run,
                skipped_reason="All planned actions were filtered or no-ops.",
            )

        self._last_exec_ts = time.monotonic()
        if self.notifications and not self.dry_run:
            self.adapter.notify("Voice Presenter", "; ".join(summaries))

        return ExecutionResult(executed=True, dry_run=self.dry_run, summary=summaries)

    def _run_action(self, action: Action) -> None:
        if action.type == "focus_window" and action.target_window_id:
            self.adapter.focus_window(action.target_window_id)
        elif action.type == "launch_app" and action.app:
            self.adapter.launch_app(action.app)
        elif action.type == "switch_workspace" and action.workspace is not None:
            self.adapter.switch_workspace(action.workspace)
        elif action.type == "send_key" and action.key:
            self.adapter.send_key(
                action.key,
                target_window_id=action.target_window_id,
                repeat=action.repeat,
            )
        elif action.type == "type_text" and action.text and self.allow_type_text:
            self.adapter.type_text(action.text)
        elif action.type == "set_audio" and action.audio_action:
            self.adapter.set_audio(action.audio_action)
        elif action.type == "ppt_slide" and action.ppt_command:
            count = action.repeat if action.ppt_command in {"next", "previous"} else 1
            for i in range(max(1, count)):
                self.adapter.ppt_slide(
                    action.ppt_command,
                    slide_number=action.slide_number,
                    target_window_id=action.target_window_id,
                )
                if i + 1 < count:
                    time.sleep(0.06)
        elif action.type == "word_doc" and action.word_command:
            self.adapter.word_doc(action.word_command, filename=action.filename)

    @staticmethod
    def _describe(action: Action) -> str:
        if action.type == "focus_window" and action.target_window_id:
            return f"focus_window({action.target_window_id})"
        if action.type == "launch_app" and action.app:
            return f"launch_app({action.app})"
        if action.type == "switch_workspace" and action.workspace is not None:
            return f"switch_workspace({action.workspace})"
        if action.type == "send_key" and action.key:
            target = f", target={action.target_window_id}" if action.target_window_id else ""
            rep = f" x{action.repeat}" if action.repeat > 1 else ""
            return f"send_key({action.key}{rep}{target})"
        if action.type == "type_text" and action.text:
            return f"type_text({action.text!r})"
        if action.type == "set_audio" and action.audio_action:
            return f"set_audio({action.audio_action})"
        if action.type == "ppt_slide" and action.ppt_command:
            extra = f" #{action.slide_number}" if action.slide_number else ""
            rep = (
                f" x{action.repeat}"
                if action.ppt_command in {"next", "previous"} and action.repeat > 1
                else ""
            )
            return f"ppt_slide({action.ppt_command}{extra}{rep})"
        if action.type == "word_doc" and action.word_command:
            fn = f", {action.filename!r}" if action.filename else ""
            return f"word_doc({action.word_command}{fn})"
        return "noop"
