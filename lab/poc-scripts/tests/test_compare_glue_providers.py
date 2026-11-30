"""Offline checks for the paid provider comparison harness."""

import sys
from pathlib import Path
from unittest.mock import Mock

import numpy as np
from string import ascii_uppercase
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


def fixture_variant_inputs(tmp_path):
    """A 3-song snapshot, its rated ElevenLabs clips and one synthetic arm run."""
    rate = compare.SAMPLE_RATE
    control = tmp_path / "control"
    control.mkdir()
    locations = [
        {"id": 0, "label": "Intro", "duration_ms": 7430, "descriptor": {"target": "intro"}},
        {"id": 1, "label": "A → B", "duration_ms": 7240, "descriptor": {"beats": 8}},
        {"id": 2, "label": "B → C", "duration_ms": 6877, "descriptor": {"beats": 8}},
        {"id": 3, "label": "Outro", "duration_ms": 6877, "descriptor": {"target": "outro"}},
    ]
    snapshot = {"prefix": "glue-variants/test", "name": "Fixture songset", "locations": locations}
    for location in locations:
        for seed in compare.SEEDS:
            key = compare.cell_key(location, seed, "elevenlabs")
            clip = control / f"{key}.wav"
            sf.write(clip, np.zeros((rate, 2), dtype=np.int16), rate, subtype="PCM_16")
            compare.save(control / f"{key}.json", {
                "status": "completed", "clip": clip.name, "fill_start": 0,
                "fill_end": rate, "sample_rate": rate, "wall_seconds": 1.5,
            })
    compare.save(control / "vocal-threshold.json", {"threshold_db": -12.0})
    (control / "vocals").mkdir()
    (control / "vocals" / "0-42001-elevenlabs.json").write_text(
        '{"vocal_energy_share_db": -30.0}'
    )

    runs = {}
    for column, name in report.VARIANT_RUNS.items():
        run_dir = tmp_path / name
        index = {"items": [{"file": f"context/song-0{n}.flac"} for n in (1, 2, 3)],
                 "junctions": []}
        (run_dir / "context").mkdir(parents=True)
        for junction, duration in ((1, 7240), (2, 6877)):
            (run_dir / f"junctions/j{junction}/full").mkdir(parents=True)
            to_frames = 2 * rate
            sf.write(run_dir / f"context/song-0{junction + 1}.flac",
                     np.zeros((to_frames, 2), dtype="float32"), rate, subtype="PCM_24")
            fill = compare.milliseconds_to_frames(duration)
            a_frames = 3 * rate
            full = np.zeros((a_frames + fill + to_frames, 2), dtype="float32")
            full[a_frames : a_frames + fill] = 0.25
            sf.write(run_dir / f"junctions/j{junction}/full/beats-8-t1.flac", full, rate,
                     subtype="PCM_24")
            take = {
                "id": f"j{junction}-beats-8-t1", "label": "beats-8-t1", "seed": 42001,
                "status": "check", "target_frames": fill, "wall_seconds": 30.0,
                "files": {"full": f"junctions/j{junction}/full/beats-8-t1.flac"},
                "model": {"sampling_seconds": 22.0},
            }
            index["junctions"].append({"id": f"j{junction}", "takes": [take]})
            (run_dir / "vocals").mkdir(exist_ok=True)
            (run_dir / "vocals" / f"j{junction}-beats-8-t1-raw.json").write_text(
                '{"vocal_energy_share_db": %s}' % (-40.0 if junction == 1 else -5.0)
            )
        compare.save(run_dir / "index.json", index)
        runs[column] = run_dir
    return control, snapshot, runs


def test_variant_report_has_one_column_per_variant_and_keeps_the_rated_reference(tmp_path):
    control, snapshot, runs = fixture_variant_inputs(tmp_path)
    root = tmp_path / "variants"

    report.write_variant_report(root, snapshot, runs, control_dir=control)

    data = report.variant_data(root, snapshot, runs, control)
    assert data["id"] == "variants"
    assert len(data["rows"]) == 8
    assert {cell["provider"] for row in data["rows"] for cell in row["cells"]} == set(
        report.VARIANT_COLUMNS
    )
    width = len(report.VARIANT_COLUMNS)
    assert all(len(row["cells"]) == width for row in data["rows"])
    letters = list(ascii_uppercase[: len(report.VARIANT_COLUMNS)])
    assert all([cell["letter"] for cell in row["cells"]] == letters for row in data["rows"])
    # Blind: the letters follow the alias hash, so the reference is not always slot A.
    assert any(row["cells"][0]["provider"] != "elevenlabs" for row in data["rows"])
    assert len({row["cells"][0]["provider"] for row in data["rows"]}) > 1
    first = {cell["provider"]: cell for cell in data["rows"][0]["cells"]}
    assert first["elevenlabs"]["audio"] and first["elevenlabs"]["note"] == "vocal share -30.00 dB · pass"
    assert first["stem-solo"]["audio"] is None
    assert first["stem-solo"]["status"].startswith("not generated")
    junction = {cell["provider"]: cell for cell in data["rows"][2]["cells"]}
    assert junction["elevenlabs"]["note"] == "vocal share not measured"
    assert junction["stem-multi"]["note"] == "vocal share -40.00 dB · pass"
    assert junction["stem-solo"]["note"] == "vocal share -40.00 dB · pass"
    second = {cell["provider"]: cell for cell in data["rows"][4]["cells"]}
    assert second["stem-search"]["note"] == "vocal share -5.00 dB · FAIL"
    assert junction["stem-multi"]["start"] == 3.0  # the fixture leaves 3 s of outgoing context
    assert junction["stem-multi"]["end"] == 3.0 + 7240 / 1000
    clip = root / junction["stem-multi"]["audio"]
    assert sf.info(clip).frames == 3 * compare.SAMPLE_RATE + compare.milliseconds_to_frames(7240) \
        + 2 * compare.SAMPLE_RATE
    assert data["counts"]["stem-multi"]["check"] == 2
    html = (root / "report.html").read_text()
    assert "Fixture songset" in html and '"threshold_db": -12.0' in html
    assert "repeat(var(--cols, 3)" in html
