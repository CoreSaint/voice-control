"""Unit tests for local WeSpeaker ONNX speaker verification and fbank extraction."""

from pathlib import Path

import numpy as np

from voice_presenter.audio.speaker import SpeakerVerifier, extract_fbank80


def test_extract_fbank80_shape_and_cmn() -> None:
    t = np.linspace(0.0, 1.5, 16000 * 3 // 2, dtype=np.float32)
    wav = (0.2 * np.sin(2.0 * np.pi * 240.0 * t)).astype(np.float32)
    feats = extract_fbank80(wav, sample_rate=16000)
    assert feats.ndim == 3
    assert feats.shape[0] == 1
    assert feats.shape[2] == 80
    assert feats.shape[1] >= 140
    # CMN means each frequency bin is ~zero-mean across time
    assert np.allclose(feats.mean(axis=1), 0.0, atol=1e-4)


def test_speaker_verifier_enroll_save_reload_and_verify(tmp_path: Path) -> None:
    profile = tmp_path / "owner.npy"
    verifier = SpeakerVerifier(profile_path=profile, threshold=0.5)
    assert verifier.is_enrolled is False
    # Unenrolled verifier allows speech through
    ok, score = verifier.verify(np.zeros(16000, dtype=np.float32))
    assert ok is True and score == 1.0

    # Mock deterministic embeddings without requiring network download in unit tests
    owner_vec = np.zeros(256, dtype=np.float32)
    owner_vec[0] = 1.0
    other_vec = np.zeros(256, dtype=np.float32)
    other_vec[1] = 1.0

    def _fake_embed(audio: np.ndarray, sample_rate: int = 16000) -> np.ndarray:
        del sample_rate
        return owner_vec if float(audio[0]) > 0.0 else other_vec

    verifier.embed = _fake_embed  # type: ignore[method-assign]
    verifier.enroll_samples([np.ones(16000, dtype=np.float32), np.ones(16000, dtype=np.float32)])
    assert verifier.is_enrolled is True
    assert profile.is_file()

    # Reload from disk into a fresh instance
    reloaded = SpeakerVerifier(profile_path=profile, threshold=0.5)
    reloaded.embed = _fake_embed  # type: ignore[method-assign]
    assert reloaded.is_enrolled is True

    ok_owner, s_owner = reloaded.verify(np.ones(16000, dtype=np.float32))
    assert ok_owner is True and s_owner > 0.99

    ok_other, s_other = reloaded.verify(-np.ones(16000, dtype=np.float32))
    assert ok_other is False and s_other < 0.01

    # Pure silence enrollment must be rejected so muted mic can't overwrite voiceprint
    import pytest

    with pytest.raises(ValueError, match="zbyt ciche"):
        reloaded.enroll_samples([np.zeros(16000, dtype=np.float32)])
