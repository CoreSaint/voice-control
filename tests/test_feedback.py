"""Unit tests for audio feedback chimes and Polish confirmation phrasing."""

import numpy as np

from voice_presenter.audio.feedback import (
    action_to_polish_phrase,
    build_ok_chime,
    build_skip_chime,
)
from voice_presenter.models import Action


def test_chime_buffers_valid_and_bounded() -> None:
    ok = build_ok_chime(0.65)
    skip = build_skip_chime(0.65)
    assert ok.dtype == np.float32 and len(ok) > 1000
    assert skip.dtype == np.float32 and len(skip) > 1000
    assert float(np.max(np.abs(ok))) <= 1.0
    assert float(np.max(np.abs(skip))) <= 1.0


def test_action_to_polish_phrase() -> None:
    assert action_to_polish_phrase([Action(type="ppt_slide", ppt_command="next")]) == "Następny slajd"
    assert (
        action_to_polish_phrase([Action(type="ppt_slide", ppt_command="goto", slide_number=10)])
        == "Slajd 10"
    )
    assert (
        action_to_polish_phrase(
            [
                Action(type="focus_window", target_window_id="1002"),
                Action(type="send_key", key="ctrl+3"),
            ]
        )
        == "Zakładka 3"
    )
    assert action_to_polish_phrase([Action(type="switch_workspace", workspace=2)]) == "Panel 2"
    assert action_to_polish_phrase([Action(type="send_key", key="f5")]) == "Odświeżam"
    assert action_to_polish_phrase([Action(type="set_audio", audio_action="mute")]) == "Wyciszono"
