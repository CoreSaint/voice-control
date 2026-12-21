"""Cross-platform microphone capture (PipeWire on Linux, WASAPI on Windows) with VAD."""

from __future__ import annotations

import queue
from collections import deque
from collections.abc import Callable, Iterator
from typing import Any

import numpy as np
import sounddevice as sd

from voice_presenter.config import AudioConfig

FRAME_DURATION_S = 0.08  # 80 ms (1280 samples @ 16kHz — matches openWakeWord & low-latency VAD)


def list_input_devices() -> list[dict[str, Any]]:
    """Return available audio input devices."""
    devices = sd.query_devices()
    default_in = sd.default.device[0] if isinstance(sd.default.device, (list, tuple)) else None
    result: list[dict[str, Any]] = []
    for idx, dev in enumerate(devices):
        if int(dev.get("max_input_channels", 0)) > 0:
            result.append(
                {
                    "index": idx,
                    "name": str(dev["name"]),
                    "channels": int(dev["max_input_channels"]),
                    "default_samplerate": float(dev["default_samplerate"]),
                    "is_default": idx == default_in,
                }
            )
    return result


def resolve_device(device_spec: str) -> int | None:
    """Resolve an empty string, integer index, or substring device name."""
    spec = device_spec.strip()
    if not spec:
        return None
    if spec.isdigit():
        return int(spec)
    lowered = spec.lower()
    for dev in list_input_devices():
        if lowered in dev["name"].lower():
            return int(dev["index"])
    raise ValueError(f"Audio input device matching {device_spec!r} not found.")


class UtteranceCapture:
    """Streams microphone frames and yields segmented speech utterances as 16kHz float32 arrays."""

    def __init__(self, config: AudioConfig) -> None:
        self.config = config
        self.frame_samples = int(config.sample_rate * FRAME_DURATION_S)

    @staticmethod
    def _rms(frame: np.ndarray) -> float:
        return float(np.sqrt(np.mean(np.square(frame, dtype=np.float32)) + 1e-12))

    def iter_utterances(
        self,
        stop_check: Callable[[], bool] | None = None,
        is_paused: Callable[[], bool] | None = None,
        wake_detector: Any | None = None,
        on_wake: Callable[[float], None] | None = None,
        on_level: Callable[[float], None] | None = None,
    ) -> Iterator[np.ndarray]:
        """Yield speech segments.

        If `wake_detector` is supplied, audio stays idle until the wake word fires, then
        captures the single command utterance immediately following it.
        """
        audio_q: queue.Queue[np.ndarray] = queue.Queue(maxsize=200)
        device_idx = resolve_device(self.config.device)

        def _callback(indata: np.ndarray, frames: int, time_info: Any, status: Any) -> None:
            del frames, time_info, status
            try:
                audio_q.put_nowait(indata[:, 0].copy())
            except queue.Full:
                pass

        pre_roll_frames = max(1, int(self.config.pre_roll_s / FRAME_DURATION_S))
        silence_limit = max(1, int(self.config.silence_duration_s / FRAME_DURATION_S))
        min_speech_frames = max(1, int(self.config.min_speech_s / FRAME_DURATION_S))
        max_speech_frames = max(10, int(self.config.max_speech_s / FRAME_DURATION_S))
        wake_listen_timeout = max(15, int(4.5 / FRAME_DURATION_S))

        pre_roll: deque[np.ndarray] = deque(maxlen=pre_roll_frames)
        recording: list[np.ndarray] = []
        in_speech = False
        silent_frames = 0
        speech_frames = 0
        armed = wake_detector is None
        armed_wait_frames = 0

        with sd.InputStream(
            device=device_idx,
            samplerate=self.config.sample_rate,
            channels=1,
            dtype="float32",
            blocksize=self.frame_samples,
            callback=_callback,
        ):
            while not (stop_check and stop_check()):
                try:
                    frame = audio_q.get(timeout=0.2)
                except queue.Empty:
                    continue

                if is_paused and is_paused():
                    if in_speech:
                        recording = []
                        in_speech = False
                        silent_frames = 0
                        speech_frames = 0
                    if on_level:
                        on_level(0.0)
                    continue

                rms = self._rms(frame)
                if on_level:
                    on_level(rms)

                if not armed and wake_detector is not None:
                    detected, score = wake_detector.process_frame(frame)
                    if detected:
                        armed = True
                        armed_wait_frames = 0
                        recording.clear()
                        pre_roll.clear()
                        in_speech = False
                        silent_frames = 0
                        speech_frames = 0
                        if on_wake:
                            on_wake(score)
                    continue

                is_voice = rms >= self.config.vad_rms_threshold

                if not in_speech:
                    pre_roll.append(frame)
                    if is_voice:
                        in_speech = True
                        recording = list(pre_roll)
                        speech_frames = 1
                        silent_frames = 0
                    elif wake_detector is not None:
                        armed_wait_frames += 1
                        if armed_wait_frames >= wake_listen_timeout:
                            armed = False
                else:
                    recording.append(frame)
                    if is_voice:
                        speech_frames += 1
                        silent_frames = 0
                    else:
                        silent_frames += 1

                    done_by_silence = silent_frames >= silence_limit
                    done_by_cap = len(recording) >= max_speech_frames
                    if done_by_silence or done_by_cap:
                        if speech_frames >= min_speech_frames:
                            yield np.concatenate(recording)
                        recording = []
                        in_speech = False
                        silent_frames = 0
                        speech_frames = 0
                        if wake_detector is not None:
                            armed = False
                            armed_wait_frames = 0
