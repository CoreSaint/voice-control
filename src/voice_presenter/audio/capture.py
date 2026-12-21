"""Cross-platform microphone capture (PipeWire/WASAPI) with resampling and adaptive VAD."""

from __future__ import annotations

import logging
import queue
import sys
import threading
from collections import deque
from collections.abc import Callable, Iterator
from typing import Any

import numpy as np
import sounddevice as sd

from voice_presenter.config import AudioConfig

logger = logging.getLogger(__name__)

TARGET_SAMPLE_RATE = 16000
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


def resample_to_16k(frame: np.ndarray, src_rate: int, target_samples: int) -> np.ndarray:
    """Anti-aliased resample of a 1D float32 frame from `src_rate` to 16 kHz."""
    if src_rate == TARGET_SAMPLE_RATE and len(frame) == target_samples:
        return frame
    if len(frame) <= 1:
        return np.zeros(target_samples, dtype=np.float32)
    arr = np.asarray(frame, dtype=np.float32)
    if src_rate > TARGET_SAMPLE_RATE and len(arr) >= 15:
        ratio = TARGET_SAMPLE_RATE / float(src_rate)
        cutoff = 0.45 * ratio
        half = 7
        n = np.arange(-half, half + 1, dtype=np.float32)
        kernel = np.sinc(2.0 * cutoff * n) * np.hanning(len(n)).astype(np.float32)
        kernel /= float(np.sum(kernel))
        padded = np.pad(arr, half, mode="edge")
        arr = np.convolve(padded, kernel, mode="valid").astype(np.float32)
    x_old = np.linspace(0.0, 1.0, num=len(arr), dtype=np.float32)
    x_new = np.linspace(0.0, 1.0, num=target_samples, dtype=np.float32)
    return np.interp(x_new, x_old, arr).astype(np.float32)


class UtteranceCapture:
    """Streams microphone frames on a dedicated thread and yields 16 kHz float32 speech segments.

    Key reliability features:
    - Dedicated capture thread: live mic meter NEVER freezes during Whisper/LLM calls.
    - Automatic WASAPI sample-rate fallback + resampling to 16 kHz for USB/BT headsets.
    - Rolling low-percentile ambient floor prevents VAD lock-up if room noise rises.
    - Tail overlap on max-duration cap avoids splitting triggers at the 5s boundary.
    """

    def __init__(self, config: AudioConfig) -> None:
        self.config = config
        self.frame_samples = int(TARGET_SAMPLE_RATE * FRAME_DURATION_S)
        self.noise_floor: float = 0.0

    @staticmethod
    def _rms(frame: np.ndarray) -> float:
        return float(np.sqrt(np.mean(np.square(frame, dtype=np.float32)) + 1e-12))

    def effective_threshold(self) -> float:
        """Dynamic threshold staying gently above ambient room noise without suppressing speech."""
        if not self.config.adaptive_vad:
            return self.config.vad_rms_threshold
        adaptive = min(self.noise_floor * 1.35 + 0.004, 0.045)
        return max(self.config.vad_rms_threshold, adaptive)

    def _open_stream(
        self,
        device_idx: int | None,
        callback: Callable[..., None],
    ) -> tuple[sd.InputStream, int]:
        """Prefer device native sample rate on Windows (avoids poor MME 16 kHz resampling)."""
        preferred_rates: list[int] = []
        try:
            dev_info = sd.query_devices(device_idx, "input")
            dev_default = round(float(dev_info["default_samplerate"]))
            if sys.platform == "win32" and dev_default > 0:
                preferred_rates.append(dev_default)
        except Exception as exc:  # noqa: BLE001
            logger.debug("Could not query default samplerate: %s", exc)
        if TARGET_SAMPLE_RATE not in preferred_rates:
            preferred_rates.append(TARGET_SAMPLE_RATE)
        if self.config.sample_rate not in preferred_rates:
            preferred_rates.append(self.config.sample_rate)

        last_err: Exception | None = None
        for rate in preferred_rates:
            block = max(1, round(rate * FRAME_DURATION_S))
            try:
                stream = sd.InputStream(
                    device=device_idx,
                    samplerate=rate,
                    channels=1,
                    dtype="float32",
                    blocksize=block,
                    callback=callback,
                )
                if rate != TARGET_SAMPLE_RATE:
                    logger.info("Opened mic at %d Hz; resampling frames to 16000 Hz", rate)
                return stream, rate
            except sd.PortAudioError as exc:
                last_err = exc
                continue
        raise last_err or RuntimeError("Failed to open audio input stream.")

    def iter_utterances(
        self,
        stop_check: Callable[[], bool] | None = None,
        is_paused: Callable[[], bool] | None = None,
        wake_detector: Any | None = None,
        on_wake: Callable[[float], None] | None = None,
        on_level: Callable[[float, float], None] | None = None,
    ) -> Iterator[np.ndarray]:
        """Yield 16 kHz float32 speech segments while capturing asynchronously."""
        utterance_q: queue.Queue[np.ndarray] = queue.Queue(maxsize=8)
        error_holder: list[BaseException] = []
        local_stop = threading.Event()

        def _should_stop() -> bool:
            return local_stop.is_set() or bool(stop_check and stop_check())

        def _capture_thread() -> None:
            audio_q: queue.Queue[np.ndarray] = queue.Queue(maxsize=64)
            try:
                device_idx = resolve_device(self.config.device)

                def _callback(
                    indata: np.ndarray, frames: int, time_info: Any, status: Any
                ) -> None:
                    del frames, time_info, status
                    try:
                        audio_q.put_nowait(indata[:, 0].copy())
                    except queue.Full:
                        pass

                pre_roll_frames = max(1, int(self.config.pre_roll_s / FRAME_DURATION_S))
                silence_limit = max(1, int(self.config.silence_duration_s / FRAME_DURATION_S))
                min_speech_frames = max(1, int(self.config.min_speech_s / FRAME_DURATION_S))
                max_speech_frames = max(10, int(self.config.max_speech_s / FRAME_DURATION_S))
                overlap_frames = max(2, int(0.8 / FRAME_DURATION_S))
                wake_listen_timeout = max(15, int(4.5 / FRAME_DURATION_S))

                pre_roll: deque[np.ndarray] = deque(maxlen=pre_roll_frames)
                rms_window: deque[float] = deque(maxlen=60)  # ~4.8s rolling noise tracker
                recording: list[np.ndarray] = []
                in_speech = False
                silent_frames = 0
                speech_frames = 0
                armed = wake_detector is None
                armed_wait_frames = 0
                calib_samples: list[float] = []

                stream, actual_rate = self._open_stream(device_idx, _callback)
                with stream:
                    while not _should_stop():
                        try:
                            raw_frame = audio_q.get(timeout=0.15)
                        except queue.Empty:
                            continue

                        frame = resample_to_16k(raw_frame, actual_rate, self.frame_samples)
                        rms = self._rms(frame)

                        if is_paused and is_paused():
                            if in_speech:
                                recording = []
                                in_speech = False
                                silent_frames = 0
                                speech_frames = 0
                            pre_roll.clear()
                            if on_level:
                                on_level(rms, self.effective_threshold())
                            continue

                        rms_window.append(rms)

                        # Quick ~0.5s startup ambient calibration (15th percentile avoids speech spikes)
                        if self.config.adaptive_vad and len(calib_samples) < 6:
                            calib_samples.append(rms)
                            self.noise_floor = float(np.percentile(calib_samples, 15))
                            if on_level:
                                on_level(rms, self.effective_threshold())
                            continue

                        # Continuously track ambient floor even during sustained fan/room noise
                        if self.config.adaptive_vad and len(rms_window) >= 15:
                            low_p = float(np.percentile(rms_window, 15))
                            self.noise_floor = 0.94 * self.noise_floor + 0.06 * low_p

                        thresh = self.effective_threshold()
                        if on_level:
                            on_level(rms, thresh)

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

                        is_voice = rms >= thresh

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
                                    clip = np.concatenate(recording)
                                    if utterance_q.full():
                                        try:
                                            utterance_q.get_nowait()
                                        except queue.Empty:
                                            pass
                                    utterance_q.put_nowait(clip)
                                # Keep 0.8s tail overlap on cap splits so mid-sentence triggers aren't cut
                                if done_by_cap and wake_detector is None:
                                    tail = recording[-overlap_frames:]
                                    pre_roll.clear()
                                    pre_roll.extend(tail[-pre_roll_frames:])
                                recording = []
                                in_speech = False
                                silent_frames = 0
                                speech_frames = 0
                                if wake_detector is not None:
                                    armed = False
                                    armed_wait_frames = 0
            except BaseException as exc:  # noqa: BLE001 — propagate worker stream failure to caller
                error_holder.append(exc)

        thread = threading.Thread(target=_capture_thread, name="vp-audio-capture", daemon=True)
        thread.start()
        try:
            while not _should_stop():
                if error_holder:
                    raise error_holder[0]
                try:
                    yield utterance_q.get(timeout=0.15)
                except queue.Empty:
                    continue
        finally:
            local_stop.set()
            thread.join(timeout=2.5)
