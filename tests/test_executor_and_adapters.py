"""Unit tests for executor safety, Hyprland parser, Windows key maps, and config loading."""

import json
from pathlib import Path

from voice_presenter.adapters.base import MockOSAdapter
from voice_presenter.adapters.linux_hyprland import HYPR_KEY_MAP, parse_hyprctl_clients
from voice_presenter.adapters.windows import WIN_KEY_MAP
from voice_presenter.config import load_config
from voice_presenter.executor import ActionExecutor
from voice_presenter.models import Action, RouteDecision


def test_hyprland_and_windows_share_identical_canonical_keys() -> None:
    assert set(HYPR_KEY_MAP.keys()) == set(WIN_KEY_MAP.keys())


def test_parse_hyprctl_clients() -> None:
    sample = json.dumps(
        [
            {
                "address": "0xabc",
                "mapped": True,
                "class": "zen",
                "title": "Prezentacja - Google Slides",
                "workspace": {"id": 2, "name": "2"},
                "focusHistoryID": 1,
            },
            {
                "address": "0xdef",
                "mapped": True,
                "class": "Alacritty",
                "title": "nvim",
                "workspace": {"id": 1, "name": "1"},
                "focusHistoryID": 0,
            },
            {
                "address": "0xhidden",
                "mapped": False,
                "class": "hidden",
                "title": "invisible",
                "workspace": {"id": 1},
            },
        ]
    )
    windows = parse_hyprctl_clients(sample, active_address="0xdef")
    assert len(windows) == 2
    assert windows[0].id == "0xdef"
    assert windows[0].focused is True
    assert windows[1].id == "0xabc"
    assert windows[1].workspace == 2


def test_executor_dry_run_and_real_execution() -> None:
    mock = MockOSAdapter()
    decision = RouteDecision(
        should_execute=True,
        confidence=0.98,
        reason="Switch & next slide",
        actions=[
            Action(type="focus_window", target_window_id="0xabc"),
            Action(type="ppt_slide", ppt_command="next", target_window_id="0xabc"),
        ],
    )

    dry_exec = ActionExecutor(mock, dry_run=True, cooldown_seconds=0.0)
    res_dry = dry_exec.execute(decision)
    assert res_dry.executed is True
    assert res_dry.dry_run is True
    assert mock.events == []

    real_exec = ActionExecutor(mock, dry_run=False, cooldown_seconds=0.0)
    res_real = real_exec.execute(decision)
    assert res_real.executed is True
    assert mock.events == [
        ("focus_window", "0xabc"),
        ("ppt_slide", "next", None, "0xabc"),
    ]


def test_load_example_config() -> None:
    example = Path(__file__).resolve().parent.parent / "config.example.toml"
    cfg = load_config(example)
    assert cfg.general.language == "pl"
    assert cfg.stt.backend == "parakeet"
    assert cfg.stt.model == "auto"
    assert cfg.router.llm_model == "gemma4:e4b"
