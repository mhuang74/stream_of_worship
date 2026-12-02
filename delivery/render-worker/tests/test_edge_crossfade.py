"""Shared DSP and timeline fixtures, including the real FFmpeg mix graph."""

import json
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from sow_render_worker import audio_engine
from sow_render_worker.audio_engine import GlueClip, SongsetItem, build_ffmpeg_filter_complex
from sow_render_worker.chapters import TransitionWindow, generate_chapters_manifest
from sow_render_worker.edge_crossfade import frames, mix_edge, plan_edge

FIXTURE = json.loads(
    (
        Path(__file__).resolve().parents[2]
        / "webapp/src/test/fixtures/edge-crossfade.cross_language.json"
    ).read_text()
)


@pytest.mark.parametrize("case", FIXTURE["pcm"], ids=lambda case: case["name"])
def test_shared_pcm(case):
    rate = FIXTURE["sampleRate"]
    plan = plan_edge(case["ms"], case["leftFrames"] / rate / 2, case["rightFrames"] / rate / 2)
    overlap = frames(plan.overlap_seconds, rate)
    assert overlap == case["overlapFrames"]
    left = np.tile(np.array(case["left"], dtype=np.float32), (case["leftFrames"], 1))
    right = np.tile(np.array(case["right"], dtype=np.float32), (case["rightFrames"], 1))
    patch = mix_edge(
        left,
        right,
        rate,
        overlap,
        frames(plan.left_seconds, rate),
        frames(plan.right_seconds, rate),
    )
    assert len(patch) == case["patchFrames"]
    for index, left_value, right_value in case["probes"]:
        assert patch[index] == pytest.approx([left_value, right_value], abs=1e-6)
    assert left[0] == pytest.approx(case["left"])
    assert right[0] == pytest.approx(case["right"])


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="FFmpeg is required")
def test_worker_mix_replaces_edge_pcm_and_preserves_ordinary_join(tmp_path, monkeypatch):
    test = FIXTURE["timeline"]
    rate = 44100
    song_seconds = test["recordingSeconds"]
    take_seconds = test["takeSeconds"]
    levels = {"a": 0.2, "b": 0.3, "c": -0.15, "intro": 0.1, "junction": 0.4, "outro": 0.2}

    def samples(level, seconds):
        return np.tile(np.array([level, -level / 2], dtype=np.float32), (frames(seconds, rate), 1))

    def save(name, seconds):
        path = tmp_path / f"{name}.wav"
        sf.write(path, samples(levels[name], seconds), rate, subtype="PCM_32")
        return str(path)

    paths = {item: save(item, song_seconds) for item in ("a", "b", "c")}

    class Assets:
        def download_audio(self, hash_prefix):
            return paths[hash_prefix]

    def item(name, **kwargs):
        return SongsetItem(
            name, "set", name, recording_hash_prefix=name, duration_seconds=song_seconds, **kwargs
        )

    items = [
        item("a"),
        item("b"),
        item("c", crossfade_enabled=True, crossfade_duration_seconds=test["ordinaryFadeSeconds"]),
    ]
    intro = GlueClip(
        save("intro", take_seconds), "intro", take_seconds, "", exit_ms=test["introMs"]
    )
    junction = GlueClip(
        save("junction", take_seconds),
        "junction",
        take_seconds,
        "",
        entrance_ms=test["entranceMs"],
        exit_ms=test["exitMs"],
    )
    outro = GlueClip(
        save("outro", take_seconds),
        "outro",
        take_seconds,
        "",
        entrance_ms=test["outroMs"],
    )
    mixes = []

    def capture_mix(entries, *_args, **_kwargs):
        graph = build_ffmpeg_filter_complex(entries, normalize=False, mix_rate=rate)
        cmd = ["ffmpeg", "-v", "error"]
        for path in audio_engine._ordered_distinct_paths(entries):
            cmd.extend(["-i", path])
        cmd.extend(["-filter_complex", graph, "-map", "[outa]", "-f", "f32le", "-"])
        output = subprocess.run(cmd, capture_output=True, check=True, timeout=10).stdout
        mixes.append(np.frombuffer(output, "<f4").reshape(-1, 2))

    monkeypatch.setattr(audio_engine, "concatenate_audio_files", capture_mix)
    result = audio_engine.generate_songset_audio(
        items,
        str(tmp_path / "mix.mp3"),
        Assets(),
        glue_clips={"b": junction},
        intro=intro,
        outro=outro,
    )
    assert result.total_duration_seconds == pytest.approx(test["totalSeconds"])
    admission = audio_engine.calculate_total_duration(
        items,
        Assets(),
        glue_clips={"b": junction},
        intro=intro,
        outro=outro,
    )
    assert admission + intro.seconds + outro.seconds == pytest.approx(result.total_duration_seconds)
    assert [segment.start_time_seconds for segment in result.segments] == pytest.approx(
        test["starts"]
    )
    visual = [
        (0, result.intro_end),
        (result.glue_windows[0].start_seconds, result.glue_windows[0].end_seconds),
        (result.outro_start, result.total_duration_seconds),
    ]
    for pair, expected in zip(visual, test["visualWindows"], strict=True):
        assert pair == pytest.approx(expected)
    manifest = generate_chapters_manifest(
        list(result.segments),
        lambda _recording: "[00:00.25]Lyrics",
        result.total_duration_seconds,
        transition_windows=tuple(
            TransitionWindow(*pair, target)
            for pair, target in zip(visual, ("intro", "junction", "outro"), strict=True)
        ),
        edge_treatment_version=1,
    )
    assert [chapter.start_seconds for chapter in manifest.chapters] == pytest.approx(test["starts"])
    assert [chapter.lines[0].start_seconds for chapter in manifest.chapters] == pytest.approx(
        [start + 0.25 for start in test["starts"]]
    )
    mix = mixes[0]
    assert len(mix) == frames(test["totalSeconds"], rate)
    for left, right, seam, width in (
        ("intro", "a", 1, intro.exit_ms),
        ("a", "junction", 4.88, junction.entrance_ms),
        ("junction", "b", 5.76, junction.exit_ms),
        ("c", "outro", 12.64, outro.entrance_ms),
    ):
        left_width = 0.5 if left in ("intro", "junction") else 0.75
        right_width = 0.5 if right in ("junction", "outro") else 0.75
        overlap = frames(width / 1000, rate)
        want = mix_edge(
            samples(levels[left], left_width), samples(levels[right], right_width), rate, overlap
        )
        begin = frames(seam - left_width, rate)
        np.testing.assert_allclose(mix[begin : begin + len(want)], want, atol=2e-6)
    midpoint = frames(test["starts"][2] + 0.5, rate)
    np.testing.assert_allclose(
        mix[midpoint], samples((levels["b"] + levels["c"]) / 2, 1)[0], atol=2e-6
    )
