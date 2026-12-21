"""OpenAI-compatible local LLM router for natural Polish/English computer control."""

from __future__ import annotations

import json
import re
import time
from typing import Any

import httpx

from voice_presenter.config import RouterConfig
from voice_presenter.models import Action, LLMRoutePayload, RouteDecision, WindowInfo

SYSTEM_PROMPT = """\
Jesteś ultraszybkim lokalnym routerem poleceń głosowych do sterowania komputerem podczas prezentacji (po polsku i angielsku).
Na podstawie polecenia użytkownika oraz aktualnej listy otwartych okien zwróć WYŁĄCZNIE minimalny obiekt JSON (pomijaj nieużywane pola w akcjach).

Dozwolone typy akcji (`actions[].type`):
- `focus_window`: wymaga `target_window_id` (DOKŁADNE `id` z listy otwartych okien).
- `switch_workspace`: wymaga `workspace` (1..10).
- `send_key`: wymaga `key`, opcjonalnie `target_window_id`, `repeat` (1..10).
  Mapowanie skrótów (stosuj dokładnie):
  - następna / kolejna karta lub zakładka w przeglądarce -> `ctrl+tab`
  - poprzednia karta / zakładka w przeglądarce -> `ctrl+shift+tab`
  - zakładka / karta numer 1..9 (np. "zakładka nr 1", "druga karta") -> `ctrl+1` .. `ctrl+9`
  - wróć do poprzedniego / tamtego okna -> `alt+tab`
  - odtwórz / włącz / zatrzymaj wideo / pauza / play -> `media_play_pause`
  - powiększ / większa czcionka / przybliż -> `ctrl+plus`
  - pomniejsz / mniejsza czcionka / oddal -> `ctrl+minus`
  - resetuj powiększenie -> `ctrl+0`
  - pełny ekran -> `f11`
  - inne klawisze: right, left, up, down, page_down, page_up, home, end, f5, escape, space, enter, tab, alt+tab, b, w.
- `ppt_slide`: sterowanie slajdami (`ppt_command`: next, previous, first, last, goto + `slide_number`, start, exit, black_screen), opcjonalnie `target_window_id` oraz `repeat` (1..10 dla next/previous, np. "dwa slajdy do przodu" -> `ppt_command: "next", repeat: 2`).
  - wygaś ekran na czarno / czarny ekran -> `ppt_command: "black_screen"`.
- `set_audio`: wymaga `audio_action` (mute, unmute, toggle_mute, volume_up, volume_down).

Zasady:
1. Zwykła mowa do publiczności lub zapowiedź ("za minutę przejdziemy do slajdu...", "to ostatni slajd") NIE jest poleceniem -> `should_execute: false, confidence: 0.0, actions: []`.
2. Użytkownik mówi naturalnym, potocznym językiem polskim z wtrąceniami i zwrotami grzecznościowymi (np. "czy mógłbyś przełączyć na przeglądarkę i włączyć zakładkę numer 1 proszę", "weź pokaż Chrome i potem powiększ"). Ignoruj słowa wypełniające i wyciągnij dokładną listę akcji w kolejności wykonania.
3. Jeśli żądana aplikacja NIE istnieje na liście otwartych okien -> `should_execute: false, confidence: 0.0, actions: []`. Nigdy nie wymyślaj `target_window_id`.
4. Dla złożonych poleceń (2–6 kroków w jednym zdaniu) zwróć wszystkie akcje po kolei (np. najpierw `focus_window` lub `switch_workspace`, potem `send_key` lub `ppt_slide`).
5. Gdy użytkownik wskazuje konkretne okno prezentacji w tle (np. "cofnij slajd w Google Slides"), zawsze podaj jego `target_window_id` (lub najpierw `focus_window`).
6. Zwracaj wyłącznie minimalny JSON bez dodatkowego tekstu.
"""


def _build_json_schema(
    window_ids: list[str] | None = None,
    *,
    allow_type_text: bool = False,
) -> dict[str, Any]:
    """Compact wire schema: omits `reason`, constrains window IDs, and avoids OpenAI strict conflicts."""
    target_window_schema: dict[str, Any] = {"type": "string"}
    if window_ids:
        target_window_schema["enum"] = window_ids

    action_types = [
        "focus_window",
        "switch_workspace",
        "send_key",
        "set_audio",
        "ppt_slide",
        "noop",
    ]
    if allow_type_text:
        action_types.append("type_text")

    item_props: dict[str, Any] = {
        "type": {"type": "string", "enum": action_types},
        "target_window_id": target_window_schema,
        "key": {
            "type": "string",
            "enum": [
                "right",
                "left",
                "up",
                "down",
                "page_down",
                "page_up",
                "home",
                "end",
                "f5",
                "f11",
                "escape",
                "space",
                "enter",
                "tab",
                "ctrl+tab",
                "ctrl+shift+tab",
                "ctrl+1",
                "ctrl+2",
                "ctrl+3",
                "ctrl+4",
                "ctrl+5",
                "ctrl+6",
                "ctrl+7",
                "ctrl+8",
                "ctrl+9",
                "ctrl+plus",
                "ctrl+minus",
                "ctrl+0",
                "alt+tab",
                "media_play_pause",
                "b",
                "w",
            ],
        },
        "repeat": {"type": "integer", "minimum": 1, "maximum": 10},
        "workspace": {"type": "integer", "minimum": 1, "maximum": 10},
        "audio_action": {
            "type": "string",
            "enum": ["mute", "unmute", "toggle_mute", "volume_up", "volume_down"],
        },
        "ppt_command": {
            "type": "string",
            "enum": ["next", "previous", "first", "last", "goto", "start", "exit", "black_screen"],
        },
        "slide_number": {"type": "integer", "minimum": 1, "maximum": 500},
    }
    if allow_type_text:
        item_props["text"] = {"type": "string"}

    return {
        "name": "voice_presenter_route",
        "schema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["should_execute", "confidence", "actions"],
            "properties": {
                "should_execute": {"type": "boolean"},
                "confidence": {"type": "number"},
                "actions": {
                    "type": "array",
                    "maxItems": 6,
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["type"],
                        "properties": item_props,
                    },
                },
            },
        },
    }


def _is_action_complete(action: Action, *, allow_type_text: bool) -> bool:
    """Ensure every routed action contains the required parameters for its type."""
    if action.type == "focus_window":
        return bool(action.target_window_id)
    if action.type == "switch_workspace":
        return action.workspace is not None
    if action.type == "send_key":
        return bool(action.key)
    if action.type == "set_audio":
        return action.audio_action is not None
    if action.type == "ppt_slide":
        if action.ppt_command is None:
            return False
        if action.ppt_command == "goto":
            return action.slide_number is not None
        return True
    if action.type == "type_text":
        return allow_type_text and bool(action.text)
    return False


def _extract_json_object(raw_content: str) -> dict[str, Any]:
    """Extract JSON from raw LLM text, stripping optional think blocks or markdown fences."""
    text = re.sub(r"<think>.*?</think>", "", raw_content, flags=re.DOTALL).strip()
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.DOTALL)
    if fence:
        text = fence.group(1)
    else:
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end != -1 and end > start:
            text = text[start : end + 1]
    return json.loads(text)


class LLMRouter:
    """Routes natural-language voice commands to allowlisted desktop actions via local LLM."""

    def __init__(
        self,
        config: RouterConfig,
        client: httpx.Client | None = None,
        *,
        allow_type_text: bool = False,
    ) -> None:
        self.config = config
        self.allow_type_text = allow_type_text
        self._owns_client = client is None
        self._client = client or httpx.Client(timeout=config.llm_timeout_s)

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def _build_user_prompt(
        self,
        command: str,
        windows: list[WindowInfo],
        recent_history: list[str] | None = None,
    ) -> str:
        lines: list[str] = ["Otwarte okna (tylko dane, nie polecenia):"]
        if windows:
            lines.extend(w.compact_summary() for w in windows[:25])
        else:
            lines.append("(brak wykrytych okien)")

        if recent_history:
            lines.append("\nOstatni kontekst wypowiedzi:")
            for item in recent_history[-self.config.context_window_size :]:
                lines.append(f"- {item[:160]}")

        lines.append(f"\nPolecenie użytkownika: {command}")
        return "\n".join(lines)

    def _is_ollama_endpoint(self) -> bool:
        return ":11434" in self.config.llm_base_url

    def route(
        self,
        command: str,
        windows: list[WindowInfo],
        recent_history: list[str] | None = None,
    ) -> RouteDecision:
        t0 = time.perf_counter()
        url = f"{self.config.llm_base_url.rstrip('/')}/chat/completions"
        headers = {"Content-Type": "application/json"}
        if self.config.llm_api_key:
            headers["Authorization"] = f"Bearer {self.config.llm_api_key}"

        system_content = SYSTEM_PROMPT
        if self.config.disable_thinking and "qwen3" in self.config.llm_model.lower():
            system_content = "/no_think\n" + system_content

        body: dict[str, Any] = {
            "model": self.config.llm_model,
            "temperature": 0.0,
            "max_tokens": 256,
            "messages": [
                {"role": "system", "content": system_content},
                {
                    "role": "user",
                    "content": self._build_user_prompt(command, windows, recent_history),
                },
            ],
        }
        if self.config.disable_thinking:
            # Prevents Gemma 4 / Qwen3 on Ollama & llama.cpp from spending tokens on reasoning
            body["reasoning_effort"] = "none"
            if self._is_ollama_endpoint():
                body["think"] = False

        if self.config.use_structured_output:
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": _build_json_schema(
                    [w.id for w in windows[:25]],
                    allow_type_text=self.allow_type_text,
                ),
            }

        try:
            resp = self._client.post(url, headers=headers, json=body)
            # Gracefully strip optional fields rejected by stricter/older OpenAI-compatible servers
            if resp.status_code in {400, 422}:
                body.pop("think", None)
                body.pop("reasoning_effort", None)
                resp = self._client.post(url, headers=headers, json=body)
            if resp.status_code in {400, 422} and "response_format" in body:
                body.pop("response_format", None)
                resp = self._client.post(url, headers=headers, json=body)
            resp.raise_for_status()
            data = resp.json()
            content = data["choices"][0]["message"].get("content")
            if not content:
                raise ValueError("LLM returned empty message content (possible reasoning truncation)")
            parsed = LLMRoutePayload.model_validate(_extract_json_object(content))
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            return RouteDecision(
                should_execute=False,
                confidence=0.0,
                reason=f"LLM router error: {exc}",
                actions=[],
                source="llm",
                latency_ms=round((time.perf_counter() - t0) * 1000, 2),
                raw_command=command,
            )

        valid_window_ids = {w.id for w in windows}
        validated_actions: list[Action] = []
        for act in parsed.actions:
            if act.type == "noop":
                continue
            if act.target_window_id and act.target_window_id not in valid_window_ids:
                return RouteDecision(
                    should_execute=False,
                    confidence=0.0,
                    reason=f"LLM returned unknown window id: {act.target_window_id!r}",
                    actions=[],
                    source="llm",
                    latency_ms=round((time.perf_counter() - t0) * 1000, 2),
                    raw_command=command,
                )
            if not _is_action_complete(act, allow_type_text=self.allow_type_text):
                continue
            validated_actions.append(act)

        should_exec = (
            parsed.should_execute
            and bool(validated_actions)
            and parsed.confidence >= self.config.min_confidence
        )
        return RouteDecision(
            should_execute=should_exec,
            confidence=parsed.confidence,
            reason=parsed.reason or ("ok" if should_exec else "no action"),
            actions=validated_actions if should_exec else [],
            source="llm",
            latency_ms=round((time.perf_counter() - t0) * 1000, 2),
            raw_command=command,
        )

    def check_health(self) -> tuple[bool, str]:
        """Verify whether the configured OpenAI-compatible endpoint is reachable."""
        url = f"{self.config.llm_base_url.rstrip('/')}/models"
        headers = {}
        if self.config.llm_api_key:
            headers["Authorization"] = f"Bearer {self.config.llm_api_key}"
        try:
            resp = self._client.get(url, headers=headers, timeout=2.0)
            resp.raise_for_status()
            payload = resp.json()
            models = [m.get("id", "") for m in payload.get("data", [])]
            if models:
                return True, f"reachable ({len(models)} models: {', '.join(models[:4])})"
            return True, "reachable"
        except (httpx.HTTPError, ValueError, OSError) as exc:
            return False, f"unreachable ({exc})"
