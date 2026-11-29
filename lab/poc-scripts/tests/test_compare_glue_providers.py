"""Offline checks for the paid provider comparison harness."""

import sys
from pathlib import Path
from unittest.mock import Mock

import numpy as np
import pytest
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import compare_glue_providers as compare
import glue_provider_report as report


@pytest.fixture
def snapshot():
    return {
        "prefix": "glue-simdps-tmp/poc/test",
        "name": "A <test> songset",
        "locations": [
            {"id": index, "label": f"Location {index}", "duration_ms": duration}
            for index, duration in enumerate(compare.DURATIONS_MS)
        ],
    }


def test_report_matrix_blind_order_and_missing_audio(tmp_path, snapshot):
    first = snapshot["locations"][0]
    key = compare.cell_key(first, 42001, "modal")
    compare.save(
        tmp_path / f"{key}.json",
        {
            "status": "completed",
            "clip": "missing.wav",
            "submission_id": "modal-123",
        },
    )
    result = report.report_data(tmp_path, snapshot)
    assert len(result["rows"]) == 8
    assert sum(len(row["cells"]) for row in result["rows"]) == 24
    assert len({cell["id"] for row in result["rows"] for cell in row["cells"]}) == 24
    assert [row["seed"] for row in result["rows"]] == [42001, 42002] * 4
    assert result["counts"]["modal"] == {"missing clip": 1, "submitted": 1, "not started": 7}
    assert result["counts"]["runpod"] == {"not started": 8}
    first_cells = {cell["provider"]: cell for cell in result["rows"][0]["cells"]}
    assert first_cells["modal"]["audio"] is None
    assert first_cells["modal"]["error"] == "The local listening WAV is missing"
    assert result == report.report_data(tmp_path, snapshot)
    report.write_report(tmp_path, snapshot)
    html = (tmp_path / "report.html").read_text()
    assert "A <test> songset" not in html
    assert "The local listening WAV is missing" in html


def test_intent_survives_interrupt_and_never_resubmits(tmp_path, snapshot, monkeypatch):
    location = snapshot["locations"][0]
    provider = "runpod"
    key = compare.cell_key(location, 42001, provider)
    cell = tmp_path / f"{key}.json"
    client = Mock()
    client.prepare.return_value = ({"submission_id": "existing", "seed": 42001}, {"input": {}})

    def interrupt(attempt, prepared, path, checkpoint):
        assert compare.read(cell)["submission_id"] == "existing"
        attempt["remote_id"] = "remote-existing"
        checkpoint()
        raise KeyboardInterrupt

    client.submit.side_effect = interrupt
    with pytest.raises(KeyboardInterrupt):
        compare.run_cell(tmp_path, provider, location, 42001, client)

    def recover(attempt, path, checkpoint):
        assert attempt["submission_id"] == "existing"
        assert attempt["remote_id"] == "remote-existing"
        path.write_bytes(b"retained response")

    client.recover.side_effect = recover

    def stage(root, location, attempt, raw_path, clip_path):
        assert raw_path.read_bytes() == b"retained response"
        attempt["status"] = "completed"

    monkeypatch.setattr(compare, "stage_clip", stage)
    for _ in range(2):
        result = compare.run_cell(tmp_path, provider, location, 42001, client)
        assert result["status"] == "completed"
    assert client.prepare.call_count == client.submit.call_count == client.recover.call_count == 1


def test_runpod_verifies_first_cell_before_remaining_submissions(tmp_path, snapshot, monkeypatch):
    run = Mock(return_value={"status": "ambiguous"})
    monkeypatch.setattr(compare, "run_cell", run)
    compare.run_provider(tmp_path, snapshot, "runpod", object())
    assert run.call_count == 1
    run.reset_mock(return_value=True)
    run.return_value = {"status": "completed"}
    compare.run_provider(tmp_path, snapshot, "runpod", object())
    assert run.call_count == 8


def test_staging_preserves_original_pcm_and_exact_fill(tmp_path, snapshot):
    location = snapshot["locations"][0]
    rate = compare.SAMPLE_RATE
    frames = compare.milliseconds_to_frames(location["duration_ms"])
    original = np.full((12 * rate, 2), [[-500, 700]], dtype=np.int16)
    excerpt = tmp_path / "ref-0-B.wav"
    sf.write(excerpt, original, rate, subtype="PCM_16")
    location.update(
        descriptor={"target": "intro", "beats": 8, "toTempoBpm": 64.6},
        sides={"B": {"seconds": 12, "sha256": compare.digest(excerpt.read_bytes())}},
    )
    raw = tmp_path / "response.pcm"
    generated = np.full((frames, 2), 1000, dtype="<i2")
    raw.write_bytes(np.concatenate((generated, original)).astype("<i2").tobytes())
    clip = tmp_path / "clip.wav"
    attempt = {
        "provider": "runpod",
        "route": {"a_frames": 0, "fill_frames": frames, "b_frames": len(original)},
    }
    compare.stage_clip(tmp_path, location, attempt, raw, clip)
    assert attempt["status"] == "completed"
    assert (attempt["fill_start"], attempt["fill_end"]) == (0, frames)
    assert np.array_equal(compare.read_wav(clip)[frames:], original[: 6 * rate])
    assert len(compare.read_wav(clip)) == frames + 6 * rate


def test_gpu_receipt_rejects_mismatched_seed_and_model():
    fields = {
        "submission_id": "r",
        "seed": 42001,
        "a_frames": 1,
        "fill_frames": 2,
        "b_frames": 3,
        "steps": 50,
        "upstream_revision": "u",
        "checkpoint_revision": "c",
    }
    route = {**fields, "model": "m"}
    response = {**fields, "model_id": "m", "version": 1}
    compare.verify_gpu_response(route, response)
    with pytest.raises(ValueError, match="does not match"):
        compare.verify_gpu_response(route, {**response, "seed": 42002})
    with pytest.raises(ValueError, match="does not match"):
        compare.verify_gpu_response(route, {**response, "model_id": "different"})
