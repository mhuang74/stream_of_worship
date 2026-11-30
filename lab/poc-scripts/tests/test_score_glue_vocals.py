"""Tests for the SimDPS vocal screen's clip selection and cache keying."""

from __future__ import annotations

import hashlib
import io
import json
import types

import numpy as np
import soundfile as sf

import score_glue_vocals as vocab


def wav_bytes(seconds: float, amplitude: float) -> bytes:
    frames = np.full((int(44100 * seconds), 2), amplitude, dtype=np.float32)
    buffer = io.BytesIO()
    sf.write(buffer, frames, 44100, format="WAV", subtype="PCM_16")
    return buffer.getvalue()


def test_control_pairs_uses_the_staged_clip(tmp_path):
    (tmp_path / "j1-x-runpod.pcm").write_bytes(b"\x00\x00" * 100)
    (tmp_path / "j1-x-runpod.wav").write_bytes(wav_bytes(0.5, 0.1))
    (tmp_path / "j1-x-runpod.json").write_text(
        json.dumps(
            {
                "status": "completed",
                "clip": "j1-x-runpod.wav",
                "fill_start": 1,
                "fill_end": 2,
            }
        )
    )

    pairs = vocab.control_pairs(tmp_path, "runpod")

    # The window indexes the staged listening clip, not the raw pcm it was cut from.
    assert pairs == [(tmp_path / "j1-x-runpod.wav", (1, 2))]


def test_measure_recomputes_when_the_staged_clip_changes(tmp_path, monkeypatch):
    clip = tmp_path / "j1-x-runpod.wav"
    clip.write_bytes(wav_bytes(1.0, 0.2))
    sidecar = tmp_path / "vocals" / "j1-x-runpod.json"
    sidecar.parent.mkdir(parents=True)
    sidecar.write_text(
        json.dumps({"window_frames": None, "clip_sha256": "0" * 64, "vocals_rms_dbfs": -20.0})
    )
    (tmp_path / "vocals" / "j1-x-runpod.vocals.flac").write_bytes(wav_bytes(0.1, 0.05))
    (tmp_path / "vocals" / "j1-x-runpod.instrumental.flac").write_bytes(wav_bytes(0.1, 0.05))

    calls = []

    def remote(payload, filename, request_id):
        calls.append(filename)
        return {"vocals": wav_bytes(0.1, 0.05), "instrumental": wav_bytes(0.1, 0.05)}

    monkeypatch.setattr(
        vocab,
        "separator",
        lambda: types.SimpleNamespace(separate=types.SimpleNamespace(remote=remote)),
    )

    record = vocab.measure(tmp_path, clip, None, force=False)

    assert calls == ["j1-x-runpod.wav"]
    assert record["clip_sha256"] == hashlib.sha256(clip.read_bytes()).hexdigest()
    assert json.loads(sidecar.read_text()) == record

    again = vocab.measure(tmp_path, clip, None, force=False)

    assert calls == ["j1-x-runpod.wav"]
    assert again == record
