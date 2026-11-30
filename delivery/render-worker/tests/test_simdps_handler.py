"""Pin the production arm the SimDPS image runs.

The image's ``_inpaint`` is the only place the arm is chosen. A silent revert to
upstream ``method="solo"`` defaults must fail here rather than in a staged take.
"""

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from sow_render_worker import simdps_audio

HANDLER = Path(__file__).resolve().parents[2] / "simdps-worker" / "handler.py"


@pytest.fixture
def worker_handler(monkeypatch):
    monkeypatch.setitem(sys.modules, "simdps_audio", simdps_audio)
    spec = importlib.util.spec_from_file_location("simdps_image_handler", HANDLER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _FakeTorch:
    """Stand-in for the slice of torch the helper touches."""

    @staticmethod
    def from_numpy(array):
        return SimpleNamespace(array=np.asarray(array))


class _FakeInpainter:
    def __init__(self):
        self.call = None

    def inpaint(self, audio, sample_rate, gap, **kwargs):
        self.call = {
            "audio": audio.array,
            "sample_rate": sample_rate,
            "gap": gap,
            **kwargs,
        }
        # ``_inpaint`` returns the raw result; the caller reads its fields.
        return SimpleNamespace(audio=None, sample_rate=sample_rate, window=(0, 0), gap=(0, 0))


def test_inpaint_runs_the_rated_solo_lowpass_arm(worker_handler):
    inpainter = _FakeInpainter()
    montage = np.full((960, 2), 1024, dtype=np.int16)
    guide = np.ones((960, 2), dtype=np.float32)

    worker_handler._inpaint(inpainter, _FakeTorch, montage, guide, (480, 960), 4321)

    call = inpainter.call
    assert call["method"] == "solo"
    assert call["config"] == "solo_lowpass"
    assert call["weight"] == 0.2
    assert call["steps"] == 100
    assert call["raw"] is True
    assert call["seed"] == 4321
    assert call["sample_rate"] == 44100
    assert call["gap"] == (480 / 44100, 960 / 44100)
    # The montage crosses to float32 in [-1, 1] and the guide is transposed.
    assert call["audio"].shape == (2, 960)
    assert call["audio"].dtype == np.float32
    assert call["audio"][0, 0] == pytest.approx(1024 / 32768)
    assert call["source"].array.shape == (2, 960)


def test_handler_reports_the_arm_and_weight(worker_handler, monkeypatch):
    inpainter = _FakeInpainter()

    class _ResultAudio:
        def detach(self):
            return self

        def cpu(self):
            return self

        def numpy(self):
            return np.zeros((1, 2, 480), dtype=np.float32)

    inpainter.inpaint = lambda audio, sample_rate, gap, **kwargs: SimpleNamespace(
        audio=_ResultAudio(), sample_rate=sample_rate, window=(0, 480), gap=(0, 480)
    )
    monkeypatch.setattr(
        worker_handler,
        "download",
        lambda payload, name, **kwargs: np.zeros((kwargs["frames"], 2), dtype=np.int16),
    )
    monkeypatch.setattr(worker_handler, "write_seam", lambda *a, **k: None)
    monkeypatch.setattr(
        worker_handler, "extract_fill", lambda *a, **k: np.zeros((480, 2), dtype=np.float32)
    )
    payload = {
        "version": 1,
        "submission_id": "11111111-1111-4111-8111-111111111111",
        "seed": 7,
        "a_frames": 100,
        "fill_frames": 480,
        "b_frames": 100,
        "guide_frames": 480,
    }
    handler = worker_handler.make_handler(
        inpainter, _FakeTorchWithCuda(), 3.0, "a" * 32 + ".r2.cloudflarestorage.com", "bucket"
    )
    monkeypatch.setattr(worker_handler, "validate", lambda *a, **k: (100, 480, 100, 480))

    output = handler({"input": payload})

    assert output["arm"] == "solo_lowpass"
    assert output["candidate_weight"] == 0.2
    assert output["steps"] == 100
    assert output["version"] == 1


class _FakeTorchWithCuda(_FakeTorch):
    cuda = SimpleNamespace(get_device_name=lambda: "NVIDIA L4")
