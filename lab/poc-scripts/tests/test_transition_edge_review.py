"""Verify the sample geometry and isolation of the listening treatments."""

import hashlib

import numpy as np
import pytest
import soundfile as sf

import transition_edge_review as review


def stereo(amplitude, frames=review.SR):
    return np.broadcast_to(np.asarray(amplitude, dtype=np.float32), (frames, 2)).copy()


@pytest.mark.parametrize("method,width", [("crossfade-30", 1323), ("crossfade-120", 5292)])
def test_crossfade_mixes_two_sources_and_moves_the_second_edge(method, width):
    parts = (stereo([0.3, 0]), stereo([0, 0.4]), stereo([-0.2, 0]))
    clip, edges, spans = review.treated_clip(parts, method)
    assert len(clip) == 3 * review.SR - 2 * width
    for i, edge in enumerate(edges):
        start = (i + 1) * (review.SR - width)
        assert (edge["startFrame"], edge["endFrame"], edge["overlapFrames"]) == (
            start,
            start + width,
            width,
        )
        left, right = parts[i : i + 2]
        theta = np.linspace(0, np.pi / 2, width)[:, None]
        expected = left[-width:] * np.cos(theta) + right[:width] * np.sin(theta)
        np.testing.assert_allclose(clip[start : start + width], expected, atol=1e-7)
    for label, part in zip(review.PARTS, parts):
        start, end = spans[label]["clipFrames"]
        np.testing.assert_array_equal(clip[start + width : end - width], part[width:-width])


def test_ramp_and_zero_crossing_fallback_share_the_same_local_window():
    left, fill = stereo([0.6, 0.3]), stereo([0.1, 0.2])
    parts = (left, fill, fill[:0])
    ramp, edges, _ = review.treated_clip(parts, "ramp")
    fallback, fallback_edges, _ = review.treated_clip(parts, "zero-snap")
    assert edges[0]["rampFrames"] == 441
    assert fallback_edges[0]["fallback"] == "no-zero-crossing"
    np.testing.assert_array_equal(ramp, fallback)
    np.testing.assert_array_equal(ramp[: review.SR - 441], left[:-441])
    np.testing.assert_array_equal(ramp[review.SR - 1 : review.SR + 1], np.zeros((2, 2)))
    np.testing.assert_array_equal(ramp[review.SR + 441 :], fill[441:])
    assert len(edges) == 1


def test_zero_crossing_cuts_inward_and_reports_both_removals():
    left, fill = stereo([0.3, 0.4]), stereo([0.1, 0.2])
    left[-16] = 0
    fill[20] = 0
    clip, edges, _ = review.treated_clip((left, fill, fill[:0]), "zero-snap")
    assert edges[0]["trimFrames"] == [15, 20]
    assert edges[0]["startFrame"] == edges[0]["endFrame"] == len(left) - 15
    np.testing.assert_array_equal(clip, np.concatenate((left[:-15], fill[20:])))


def test_loudness_measurement_uses_stereo_and_limits_each_side():
    frames = 2 * review.SR
    left = stereo([0.8, 0], frames)
    fill = stereo([0, 0.08], frames)
    right = stereo([0.002, 0.001], frames)
    parts = (left, fill, right)
    for method, gains in (("take-gain", [0, 6]), ("two-sided-gain", [-6, 6])):
        clip, edges, _ = review.treated_clip(parts, method)
        first, second = (edge["loudness"] for edge in edges)
        assert first["measuredRmsDbfs"] == pytest.approx([-4.9485, -24.9485], abs=1e-4)
        assert first["measurementFrames"] == [8820, 8820]
        assert first["gainDb"] == gains
        assert second["skippedBelowFloor"]
        assert second["gainDb"] == [0, 0]
        taper = 33075
        assert first["taperFrames"] == [taper if gains[0] else 0, taper]
        np.testing.assert_array_equal(clip[: frames - taper], left[:-taper])
        np.testing.assert_array_equal(clip[frames + taper : 2 * frames], fill[taper:])
        np.testing.assert_array_equal(clip[2 * frames :], right)
        assert clip[frames, 1] == pytest.approx(fill[0, 1] * 10 ** (6 / 20))
        assert clip[frames + taper - 1, 1] == fill[taper - 1, 1]


def test_combined_overlaps_gain_staged_sources():
    parts = (stereo([0.45, 0.2]), stereo([0.25, 0.1]), stereo([0.2, 0.1]))
    staged, _, _ = review.treated_clip(parts, "two-sided-gain")
    blended, edges, _ = review.treated_clip(parts, "combined")
    for i, edge in enumerate(edges):
        hard_splice = (i + 1) * review.SR
        width = edge["overlapFrames"]
        theta = np.linspace(0, np.pi / 2, width)[:, None]
        expected = staged[hard_splice - width : hard_splice] * np.cos(theta) + staged[
            hard_splice : hard_splice + width
        ] * np.sin(theta)
        np.testing.assert_allclose(
            blended[edge["startFrame"] : edge["endFrame"]], expected, atol=1e-7
        )


def test_combined_uses_a_ramp_when_the_requested_overlap_does_not_fit():
    left, fill = stereo([0.4, 0.3], 2000), stereo([0.2, 0.1])
    clip, edges, _ = review.treated_clip((left, fill, fill[:0]), "combined")
    assert len(clip) == len(left) + len(fill)
    assert edges[0]["fallback"] == "insufficient-overlap"
    assert edges[0]["treatment"] == "linear-ramp"
    assert edges[0]["rampFrames"] == 441


def test_lossless_output_identity_and_shared_peak(tmp_path, monkeypatch):
    parts = (stereo([0.95, 0.9]), stereo([0.95, 0.8]), stereo([0.8, 0.85]))

    def inputs(_root):
        take = {"provider": "elevenlabs", "variants": []}
        return (
            {"songsetId": "one", "songsetName": "Test set"},
            [(parts, {"id": "junction-1", "takes": [take]}, take)],
        )

    monkeypatch.setattr(review, "load_inputs", inputs)
    site = review.build_review(tmp_path).parent
    manifest = review.read_json(site / "manifest.json")
    gain = manifest["sharedPeak"]["gain"]
    assert 0 < gain < 1
    for variant in manifest["locations"][0]["takes"][0]["variants"]:
        path = site / variant["clip"]["file"]
        assert hashlib.sha256(path.read_bytes()).hexdigest() == variant["clip"]["sha256"]
        samples, rate = sf.read(path, dtype="float32", always_2d=True)
        expected, _, _ = review.treated_clip(parts, variant["method"])
        assert rate == review.SR and len(samples) == variant["clip"]["frames"]
        np.testing.assert_allclose(samples, expected * gain, atol=2**-23, rtol=0)
    review.build_review(tmp_path)
    assert review.read_json(site / "manifest.json") == manifest
