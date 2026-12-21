"""Lightweight 100% local ONNX speaker verification (WeSpeaker ResNet34-LM, ~26 MB, ~20 ms CPU).

Computes 256-dimensional L2-normalized voiceprints from 16 kHz audio using pure-NumPy
80-bin Kaldi-compatible log-mel filterbanks (zero PyTorch/torchaudio/librosa required).
"""

from __future__ import annotations

import logging
import os
import sys
import threading
from pathlib import Path

import numpy as np

logger = logging.getLogger(__name__)

WESPEAKER_REPO = "Wespeaker/wespeaker-voxceleb-resnet34-LM"
WESPEAKER_FILENAME = "voxceleb_resnet34_LM.onnx"


def default_speaker_profile_path() -> Path:
    """Default per-user location for the enrolled owner voiceprint (.npy)."""
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "VoicePresenter"
    else:
        base = Path.home() / ".local" / "share" / "voice-presenter"
    base.mkdir(parents=True, exist_ok=True)
    return base / "owner_voiceprint.npy"


def _hz_to_mel(hz: np.ndarray | float) -> np.ndarray | float:
    return 1127.0 * np.log(1.0 + np.asarray(hz, dtype=np.float64) / 700.0)


def _mel_to_hz(mel: np.ndarray | float) -> np.ndarray | float:
    return 700.0 * (np.exp(np.asarray(mel, dtype=np.float64) / 1127.0) - 1.0)


def _kaldi_mel_filterbank(
    sample_rate: int = 16000,
    n_fft: int = 512,
    n_mels: int = 80,
    low_freq: float = 20.0,
    high_freq: float = 7600.0,
) -> np.ndarray:
    """Build Kaldi-compatible triangular Mel filterbank matrix of shape (n_fft // 2 + 1, n_mels)."""
    n_bins = n_fft // 2 + 1
    fft_freqs = np.linspace(0.0, sample_rate / 2.0, n_bins, dtype=np.float64)
    mel_points = np.linspace(float(_hz_to_mel(low_freq)), float(_hz_to_mel(high_freq)), n_mels + 2)
    hz_points = np.asarray(_mel_to_hz(mel_points), dtype=np.float64)

    fb = np.zeros((n_bins, n_mels), dtype=np.float32)
    for m in range(n_mels):
        f_left, f_center, f_right = hz_points[m], hz_points[m + 1], hz_points[m + 2]
        if f_center > f_left:
            up = (fft_freqs - f_left) / (f_center - f_left)
        else:
            up = np.zeros_like(fft_freqs)
        if f_right > f_center:
            down = (f_right - fft_freqs) / (f_right - f_center)
        else:
            down = np.zeros_like(fft_freqs)
        fb[:, m] = np.maximum(0.0, np.minimum(up, down)).astype(np.float32)
    return fb


_MEL_FB_CACHE: dict[int, np.ndarray] = {}


def extract_fbank80(audio_f32: np.ndarray, sample_rate: int = 16000) -> np.ndarray:
    """Compute Kaldi-style 80-bin log-mel filterbank features with CMN, shape (1, T, 80)."""
    wav = np.asarray(audio_f32, dtype=np.float32).reshape(-1)
    if wav.size < 400:
        wav = np.pad(wav, (0, 400 - wav.size))

    # Scale float32 [-1, 1] to Kaldi int16-equivalent range and apply pre-emphasis
    wav = wav * 32768.0
    wav = wav - float(np.mean(wav))
    pre = np.empty_like(wav)
    pre[0] = wav[0]
    pre[1:] = wav[1:] - 0.97 * wav[:-1]

    frame_len = round(0.025 * sample_rate)  # 400
    frame_step = round(0.010 * sample_rate)  # 160
    n_fft = 512

    num_frames = max(1, 1 + (pre.size - frame_len) // frame_step)
    pad_len = (num_frames - 1) * frame_step + frame_len
    if pad_len > pre.size:
        pre = np.pad(pre, (0, pad_len - pre.size))

    idx = np.arange(frame_len)[None, :] + np.arange(num_frames)[:, None] * frame_step
    frames = pre[idx]

    # Povey window (Hamming raised to 0.85, Kaldi default)
    n = np.arange(frame_len, dtype=np.float32)
    window = np.power(0.5 - 0.5 * np.cos(2.0 * np.pi * n / (frame_len - 1)), 0.85)
    frames = frames * window[None, :]

    spec = np.fft.rfft(frames, n=n_fft, axis=1)
    power = (spec.real**2 + spec.imag**2).astype(np.float32)

    fb = _MEL_FB_CACHE.get(sample_rate)
    if fb is None:
        fb = _kaldi_mel_filterbank(sample_rate=sample_rate, n_fft=n_fft, n_mels=80)
        _MEL_FB_CACHE[sample_rate] = fb

    mel = np.matmul(power, fb)
    log_mel = np.log(np.maximum(mel, 1e-10)).astype(np.float32)
    # Cepstral Mean Normalization (required by WeSpeaker inference)
    log_mel -= np.mean(log_mel, axis=0, keepdims=True)
    return log_mel[None, :, :]


def _trim_silence(audio_f32: np.ndarray, sample_rate: int = 16000) -> np.ndarray:
    """Keep active speech frames so leading/trailing room silence doesn't dilute the voiceprint."""
    wav = np.asarray(audio_f32, dtype=np.float32).reshape(-1)
    frame = int(sample_rate * 0.04)  # 40 ms
    if wav.size < frame * 4:
        return wav
    n_frames = wav.size // frame
    trimmed = wav[: n_frames * frame].reshape(n_frames, frame)
    rms = np.sqrt(np.mean(trimmed**2, axis=1))
    peak = float(np.max(rms))
    if peak <= 1e-6:
        return wav
    keep = rms >= peak * 0.18
    if int(np.sum(keep)) < 4:
        return wav
    return trimmed[keep].reshape(-1)


class SpeakerVerifier:
    """Local WeSpeaker ResNet34-LM ONNX speaker verifier (~20 ms on CPU)."""

    def __init__(
        self,
        profile_path: Path | str | None = None,
        threshold: float = 0.45,
        repo_id: str = WESPEAKER_REPO,
        filename: str = WESPEAKER_FILENAME,
    ) -> None:
        self.profile_path = Path(profile_path) if profile_path else default_speaker_profile_path()
        self.threshold = float(threshold)
        self.repo_id = repo_id
        self.filename = filename
        self._session = None
        self._session_lock = threading.Lock()
        self._input_name: str = "feats"
        self._profile: np.ndarray | None = None
        self._load_profile_if_exists()

    @property
    def is_enrolled(self) -> bool:
        return self._profile is not None

    def _ensure_session(self) -> None:
        if self._session is not None:
            return
        with self._session_lock:
            if self._session is not None:
                return
            import onnxruntime as ort
            from huggingface_hub import hf_hub_download

            model_path = hf_hub_download(self.repo_id, self.filename)
            opts = ort.SessionOptions()
            opts.intra_op_num_threads = 2
            opts.inter_op_num_threads = 1
            self._session = ort.InferenceSession(
                model_path, sess_options=opts, providers=["CPUExecutionProvider"]
            )
            self._input_name = self._session.get_inputs()[0].name
            logger.info("Loaded WeSpeaker ONNX model from %s", model_path)

    def _load_profile_if_exists(self) -> None:
        if self.profile_path.is_file():
            try:
                vec = np.load(self.profile_path).astype(np.float32).reshape(-1)
                norm = float(np.linalg.norm(vec))
                if vec.size > 0 and norm > 1e-6:
                    self._profile = vec / norm
                    logger.info("Loaded owner voiceprint from %s", self.profile_path)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Failed to load voiceprint %s: %s", self.profile_path, exc)

    def embed(self, audio_f32: np.ndarray, sample_rate: int = 16000) -> np.ndarray:
        """Return an L2-normalized 256-dim speaker embedding for the given 16 kHz clip."""
        self._ensure_session()
        assert self._session is not None
        active = _trim_silence(audio_f32, sample_rate=sample_rate)
        feats = extract_fbank80(active, sample_rate=sample_rate)
        emb = self._session.run(None, {self._input_name: feats})[0].reshape(-1).astype(np.float32)
        norm = float(np.linalg.norm(emb))
        return emb / norm if norm > 1e-6 else emb

    def enroll_samples(self, clips: list[np.ndarray], sample_rate: int = 16000) -> np.ndarray:
        """Compute and save the average L2-normalized voiceprint from 1+ spoken samples."""
        if not clips:
            raise ValueError("At least one audio sample is required for voice enrollment.")
        usable = [c for c in clips if float(np.sqrt(np.mean(np.square(c, dtype=np.float32)))) >= 0.003]
        if not usable:
            raise ValueError(
                "Nagrane próbki są zbyt ciche (brak głosu z mikrofonu). Sprawdź mikrofon i spróbuj ponownie."
            )
        embs = [self.embed(c, sample_rate=sample_rate) for c in usable]
        avg = np.mean(np.stack(embs, axis=0), axis=0).astype(np.float32)
        norm = float(np.linalg.norm(avg))
        profile = avg / norm if norm > 1e-6 else avg
        self.profile_path.parent.mkdir(parents=True, exist_ok=True)
        np.save(self.profile_path, profile)
        self._profile = profile
        logger.info("Saved owner voiceprint (%d samples) to %s", len(clips), self.profile_path)
        return profile

    def clear_profile(self) -> None:
        self._profile = None
        if self.profile_path.is_file():
            self.profile_path.unlink(missing_ok=True)

    def verify(self, audio_f32: np.ndarray, sample_rate: int = 16000) -> tuple[bool, float]:
        """Return (is_owner, cosine_similarity). If not enrolled, returns (True, 1.0)."""
        if self._profile is None:
            return True, 1.0
        emb = self.embed(audio_f32, sample_rate=sample_rate)
        score = float(np.dot(emb, self._profile))
        return score >= self.threshold, score
