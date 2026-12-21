"""Hybrid two-speed command router (Polish/English fast-path + local LLM)."""

from __future__ import annotations

from voice_presenter.config import RouterConfig
from voice_presenter.models import RouteDecision, WindowInfo
from voice_presenter.router.fast_path import match_fast_path
from voice_presenter.router.llm_router import LLMRouter


class CommandRouter:
    """Tries deterministic fast-path first (~1 ms), then falls back to local LLM."""

    def __init__(
        self,
        config: RouterConfig,
        llm_router: LLMRouter | None = None,
        *,
        allow_type_text: bool = False,
    ) -> None:
        self.config = config
        self.llm = llm_router or LLMRouter(config, allow_type_text=allow_type_text)

    def close(self) -> None:
        self.llm.close()

    def route(
        self,
        command: str,
        windows: list[WindowInfo],
        recent_history: list[str] | None = None,
    ) -> RouteDecision:
        if self.config.enable_fast_path:
            fast = match_fast_path(command)
            if fast is not None:
                return fast

        if self.config.enable_llm:
            return self.llm.route(command, windows, recent_history=recent_history)

        return RouteDecision(
            should_execute=False,
            confidence=0.0,
            reason="No fast-path match and LLM routing is disabled.",
            actions=[],
            source="none",
            raw_command=command,
        )


__all__ = ["CommandRouter", "LLMRouter", "match_fast_path"]
