"""Original stereo score for the explainer, synthesized from the notes below."""

import numpy as np

RATE = 48_000
TAU = 2 * np.pi


def tone(mix, at, beats, note, level, pan, interval=0.68, bell=False):
    start = round(at * RATE)
    count = min(round(beats * interval * RATE), len(mix) - start)
    if count <= 0:
        return
    time = np.arange(count) / RATE
    phase = TAU * 440 * 2 ** ((note - 69) / 12) * time
    attack = np.minimum(time / (0.009 if bell else 0.025), 1)
    release = np.minimum((count / RATE - time) / 0.24, 1)
    decay = np.exp(-time * (2.7 if bell else 1.7))
    harmonics = np.sin(phase) + 0.29 * np.sin(2 * phase) * np.exp(-3 * time)
    harmonics += (0.16 if bell else 0.06) * np.sin(3.01 * phase) * np.exp(-5 * time)
    sample = level * attack * release * decay * harmonics
    balance = np.array([np.sqrt((1 - pan) / 2), np.sqrt((1 + pan) / 2)])
    mix[start : start + count] += sample[:, None] * balance


def compose(duration, handoff):
    outgoing, bridge, incoming, end = handoff
    mix = np.zeros((round(duration * RATE), 2))
    # Sparse repeating voicings under narration.
    progression = [(48, 55, 64), (45, 55, 60), (41, 53, 60), (43, 55, 62)]
    for start, stop in ((0, outgoing), (end, duration)):
        for index, bar in enumerate(np.arange(start, stop - 0.5, 2.72)):
            chord = progression[index % len(progression)]
            for beat, note in enumerate((chord[0], chord[1], chord[2], chord[1])):
                span = min(1.32, (stop - bar) / 0.68 - beat)
                if span > 0:
                    tone(mix, bar + beat * 0.68, span, note, 0.035, (beat - 1) * 0.2)

    # Outgoing piano answers a high, rising bell figure. The lower register
    # returns underneath the incoming phrase to make its entry audible.
    for offset, note in [(0, 64), (0.55, 67), (1.1, 69), (1.64, 67)]:
        tone(mix, outgoing + offset, 1.7, note, 0.145, -0.32)
    tone(mix, outgoing, 3.25, 48, 0.13, -0.12)
    for offset, note in [(0, 72), (0.48, 74), (0.98, 76), (1.52, 74), (2.08, 77)]:
        tone(mix, bridge + offset, 2.1, note, 0.13, 0.23, bell=True)
    tone(mix, bridge + 0.3, 3.8, 55, 0.07, 0.12)
    for offset, note in [(0, 72), (0.42, 69), (0.87, 65), (1.25, 67)]:
        tone(mix, incoming + offset, 2.45, note, 0.145, 0.17)
    tone(mix, incoming, 3.45, 41, 0.16, -0.08)
    tone(mix, incoming, 3.0, 60, 0.07, 0.32)
    tone(mix, duration - 2.1, 3.1, 72, 0.045, 0.02, bell=True)

    # Cross-feed three short room reflections to keep the piano and bells connected.
    dry = mix.copy()
    for seconds, gain in [(0.071, 0.13), (0.117, 0.08), (0.189, 0.045)]:
        delay = round(seconds * RATE)
        mix[delay:] += dry[:-delay, ::-1] * gain
    fade = round(0.45 * RATE)
    mix[-fade:] *= np.linspace(1, 0, fade)[:, None]
    return mix
