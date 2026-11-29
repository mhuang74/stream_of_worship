from __future__ import annotations

import array
import math
import subprocess
import wave
from copy import deepcopy
from pathlib import Path

import pytest

import depop_render as depop


def write_source(path: Path, samples: list[int]) -> str:
    with wave.open(str(path), "wb") as wav:
        wav.setparams((2, 2, depop.SAMPLE_RATE, 0, "NONE", "not compressed"))
        wav.writeframes(array.array("h", [sample for sample in samples for _ in range(2)]))
    return str(path)


def entry(start_ms, *clips, crossfade_ms=0):
    clip_entries = []
    offset = start_ms / 1000
    for path, start, end in clips:
        clip_entries.append(
            {
                "path": path,
                "source_start_seconds": start,
                "source_end_seconds": end,
                "start_time_seconds": offset,
            }
        )
        offset += end - start
    return {
        "item": object(),
        "start_ms": start_ms,
        "duration_ms": round(offset * 1000 - start_ms, 6),
        "crossfade_ms": crossfade_ms,
        "clips": clip_entries,
    }


def render(entries, graph) -> array.array:
    command = ["ffmpeg", "-v", "error"]
    for path in depop.audio_engine._ordered_distinct_paths(entries):
        command.extend(["-i", path])
    command.extend(["-filter_complex", graph, "-map", "[outa]", "-f", "f32le", "-"])
    result = subprocess.run(command, check=True, capture_output=True)
    samples = array.array("f")
    samples.frombytes(result.stdout)
    return samples[::2]


def middle_clip_filter(graph):
    return next(part for part in graph.split(";") if part.endswith("[c1]"))


def peak_step(samples, second):
    center = round(second * depop.SAMPLE_RATE)
    return max(abs(samples[i] - samples[i - 1]) for i in range(center - 8, center + 9))


def arrangement_source(tmp_path, snap_start, snap_end):
    rate = depop.SAMPLE_RATE
    samples = [-16384] * rate
    start = round((0.105 if snap_start else 0.07) * rate)
    end = round((0.195 if snap_end else 0.23) * rate)
    samples[start:end] = [16384] * (end - start)
    for crossing, slope in [(start, 128), (end, -128)]:
        for offset in range(-128, 128):
            samples[crossing + offset] = offset * slope
    return write_source(tmp_path / "arrangement.wav", samples)


@pytest.mark.parametrize(
    ("snap_start", "snap_end"),
    [(True, False), (False, True), (True, True), (False, False)],
)
def test_zero_snap_treats_each_interior_clip_edge(tmp_path, snap_start, snap_end):
    path = arrangement_source(tmp_path, snap_start, snap_end)
    entries = [entry(0, (path, 0.3, 0.4), (path, 0.1, 0.2), (path, 0.5, 0.6))]
    dispositions = {}
    graph = depop.build_depop_filter_complex(
        entries, normalize=False, strategy="zero-snap", dispositions=dispositions
    )
    middle = middle_clip_filter(graph)
    assert ("afade=t=in:st=0:d=0.010" in middle) is not snap_start
    assert ("afade=t=out:st=0.090:d=0.010" in middle) is not snap_end
    assert ("adelay=" in middle) is snap_start
    assert ("atrim=end=0.100000" in middle) is (snap_start or snap_end)

    ramp = "ramp 10ms"
    assert dispositions[(0, 1, "start")] == ("zero-snap" if snap_start else ramp)
    assert dispositions[(0, 1, "end")] == ("zero-snap" if snap_end else ramp)
    assert dispositions[(0, 0, "end")] == dispositions[(0, 2, "start")] == ramp
    joins = [seam for seam in depop.describe_seams(entries) if seam["kind"] == "arrangement-join"]
    assert [depop.describe_seam_treatment(seam, dispositions) for seam in joins] == [
        f"{ramp} → zero-snap" if snap_start else ramp,
        f"zero-snap → {ramp}" if snap_end else ramp,
    ]

    samples = render(entries, graph)
    assert len(samples) == round(0.3 * depop.SAMPLE_RATE)
    if snap_start != snap_end:
        opposite_edge = 0.2 if snap_start else 0.1
        # Render the old behavior with the neighboring ramp still in place.
        unprotected_middle = middle.replace(
            ",afade=t=out:st=0.090:d=0.010" if snap_start else ",afade=t=in:st=0:d=0.010",
            "",
        )
        unprotected = render(entries, graph.replace(middle, unprotected_middle))
        assert peak_step(unprotected, opposite_edge) > 0.45
        assert peak_step(samples, opposite_edge) < 0.005


@pytest.mark.parametrize("ramp_contiguous", [False, True])
@pytest.mark.parametrize("snap_start", [True, False])
def test_zero_snap_respects_contiguous_join_gate(tmp_path, ramp_contiguous, snap_start):
    path = arrangement_source(tmp_path, snap_start, not snap_start)
    preceding = (path, 0.3, 0.4) if snap_start else (path, 0.0, 0.1)
    following = (path, 0.2, 0.3) if snap_start else (path, 0.5, 0.6)
    entries = [entry(0, preceding, (path, 0.1, 0.2), following)]
    dispositions = {}
    graph = depop.build_depop_filter_complex(
        entries,
        normalize=False,
        strategy="zero-snap",
        ramp_contiguous=ramp_contiguous,
        dispositions=dispositions,
    )
    direction = "out" if snap_start else "in"
    side = "end" if snap_start else "start"
    assert (f"afade=t={direction}" in middle_clip_filter(graph)) is ramp_contiguous
    assert dispositions.get((0, 1, side)) == ("ramp 10ms" if ramp_contiguous else None)


@pytest.fixture
def song_source(tmp_path):
    return write_source(tmp_path / "song.wav", [8192] * depop.SAMPLE_RATE)


@pytest.mark.parametrize("gap_ms", [1, 1000])
def test_crossfade_keeps_gapped_songs_on_their_original_timeline(
    song_source, gap_ms, monkeypatch
):
    entries = [
        entry(0, (song_source, 0.1, 0.3)),
        entry(200 + gap_ms, (song_source, 0.1, 0.3)),
    ]

    def unexpected_probe(path):
        pytest.fail(f"Probed a gapped junction: {path}")

    monkeypatch.setattr(depop, "get_audio_info", unexpected_probe)
    report = {}
    dispositions = {}
    graph = depop.build_depop_filter_complex(
        entries, normalize=False, strategy="crossfade", dispositions=dispositions, report=report
    )
    assert report["spliceCrossfadableJunctions"] == 0
    assert dispositions[(0, 0, "end")] == dispositions[(1, 0, "start")] == "ramp 10ms"
    assert graph == depop.build_depop_filter_complex(entries, normalize=False, strategy="ramp")
    samples = render(entries, graph)
    end = round(0.2 * depop.SAMPLE_RATE)
    # FFmpeg quantizes adelay to whole samples.
    start = int((200 + gap_ms) * depop.SAMPLE_RATE / 1000)
    assert len(samples) == start + end
    assert all(sample == 0 for sample in samples[end:start + 1])
    assert samples[start + 1] > 0


@pytest.mark.parametrize("source_limit", ["incoming", "outgoing", "probe"])
def test_crossfade_requires_source_material_on_both_sides(song_source, source_limit, monkeypatch):
    outgoing_start = 0.8 if source_limit == "outgoing" else 0.1
    incoming_start = 0.0 if source_limit == "incoming" else 0.1
    entries = [
        entry(0, (song_source, outgoing_start, outgoing_start + 0.2)),
        entry(200, (song_source, incoming_start, incoming_start + 0.2)),
    ]
    if source_limit == "probe":
        monkeypatch.setattr(depop, "get_audio_info", lambda path: None)
    report = {}
    graph = depop.build_depop_filter_complex(
        entries, normalize=False, strategy="crossfade", report=report
    )
    assert report["spliceCrossfadableJunctions"] == 0
    assert graph == depop.build_depop_filter_complex(entries, normalize=False, strategy="ramp")


def test_crossfade_preserves_two_overlaps_between_three_adjacent_songs(song_source):
    entries = [entry(start_ms, (song_source, 0.1, 0.3)) for start_ms in (0, 200, 400)]
    original_timing = deepcopy([(item["start_ms"], item["clips"]) for item in entries])
    report = {}
    dispositions = {}
    graph = depop.build_depop_filter_complex(
        entries, normalize=False, strategy="crossfade", dispositions=dispositions, report=report
    )
    assert [(item["start_ms"], item["clips"]) for item in entries] == original_timing
    assert report["spliceCrossfadableJunctions"] == 2
    assert graph.count("d=0.015000:curve=qsin") == 4
    seam_edges = [(0, 0, "end"), (1, 0, "start"), (1, 0, "end"), (2, 0, "start")]
    assert [dispositions[key] for key in seam_edges] == ["splice-crossfade 15.0ms"] * 4
    samples = render(entries, graph)
    assert len(samples) == pytest.approx(0.6 * depop.SAMPLE_RATE, abs=1)
    for second in (0.2, 0.4):
        for offset in (-0.010, 0.010):
            assert samples[round((second + offset) * depop.SAMPLE_RATE)] == pytest.approx(0.25)
        for offset in (-0.005, 0, 0.005):
            phase = (offset + 0.0075) / 0.015
            # The sum of the equal-power gains is sqrt(1 + sin(pi * phase)).
            expected = 0.25 * math.sqrt(1 + math.sin(math.pi * phase))
            assert samples[round((second + offset) * depop.SAMPLE_RATE)] == pytest.approx(
                expected, abs=0.001
            )


@pytest.mark.parametrize("normalize", [False, True])
def test_baseline_matches_production_graph(song_source, normalize):
    entries = [
        entry(0, (song_source, 0.1, 0.2), (song_source, 0.3, 0.4)),
        entry(175, (song_source, 0.1, 0.3), crossfade_ms=25),
    ]
    assert depop.build_depop_filter_complex(
        entries, normalize=normalize, strategy="baseline"
    ) == depop.audio_engine.build_ffmpeg_filter_complex(entries, normalize=normalize)
