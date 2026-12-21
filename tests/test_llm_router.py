"""Unit tests for the OpenAI-compatible local LLM router."""

import json

import httpx

from voice_presenter.config import RouterConfig
from voice_presenter.models import WindowInfo
from voice_presenter.router.llm_router import LLMRouter

SAMPLE_WINDOWS = [
    WindowInfo(id="0x111", app="Alacritty", title="demo.py", workspace=1, focused=True),
    WindowInfo(id="0x222", app="zen", title="Prezentacja Q4 - Google Slides", workspace=2),
]


def _mock_client(response_payload: dict, status_code: int = 200) -> httpx.Client:
    def _handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, json=response_payload)

    return httpx.Client(transport=httpx.MockTransport(_handler))


def test_llm_router_multi_step_polish_command() -> None:
    llm_json = {
        "should_execute": True,
        "confidence": 0.94,
        "reason": "Przełączenie na prezentację w przeglądarce i przejście do kolejnego slajdu.",
        "actions": [
            {"type": "focus_window", "target_window_id": "0x222"},
            {"type": "ppt_slide", "ppt_command": "next", "target_window_id": "0x222"},
        ],
    }
    client = _mock_client({"choices": [{"message": {"content": json.dumps(llm_json)}}]})
    router = LLMRouter(RouterConfig(llm_model="ministral-3:8b"), client=client)

    decision = router.route("przełącz na prezentację i następny slajd", windows=SAMPLE_WINDOWS)
    assert decision.should_execute is True
    assert decision.source == "llm"
    assert len(decision.actions) == 2
    assert decision.actions[0].type == "focus_window"
    assert decision.actions[0].target_window_id == "0x222"
    assert decision.actions[1].type == "ppt_slide"


def test_llm_router_rejects_hallucinated_window_id() -> None:
    llm_json = {
        "should_execute": True,
        "confidence": 0.95,
        "reason": "Focus unknown window",
        "actions": [{"type": "focus_window", "target_window_id": "0x999_FAKE"}],
    }
    client = _mock_client({"choices": [{"message": {"content": json.dumps(llm_json)}}]})
    router = LLMRouter(RouterConfig(), client=client)

    decision = router.route("przełącz na Slacka", windows=SAMPLE_WINDOWS)
    assert decision.should_execute is False
    assert decision.actions == []
    assert "unknown window id" in decision.reason


def test_llm_router_enforces_confidence_threshold() -> None:
    llm_json = {
        "should_execute": True,
        "confidence": 0.42,
        "reason": "Niejasna komenda",
        "actions": [{"type": "send_key", "key": "right"}],
    }
    client = _mock_client({"choices": [{"message": {"content": json.dumps(llm_json)}}]})
    router = LLMRouter(RouterConfig(min_confidence=0.75), client=client)

    decision = router.route("może dalej", windows=SAMPLE_WINDOWS)
    assert decision.should_execute is False
    assert decision.actions == []


def test_llm_router_strips_think_tags_and_fences() -> None:
    content = (
        "<think>User wants to zoom in.</think>\n"
        "```json\n"
        '{"should_execute": true, "confidence": 0.9, "reason": "Zoom", '
        '"actions": [{"type": "send_key", "key": "ctrl+plus"}]}\n'
        "```"
    )
    client = _mock_client({"choices": [{"message": {"content": content}}]})
    router = LLMRouter(RouterConfig(), client=client)

    decision = router.route("zrób większą czcionkę", windows=SAMPLE_WINDOWS)
    assert decision.should_execute is True
    assert decision.actions[0].key == "ctrl+plus"
