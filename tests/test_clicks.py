"""The click detector, and the qa CLICK check built on it.

A check that finds nothing on a broken input is broken: every test that expects a pass is paired
with one that plants a click in the same audio and must see it caught, at the right time.
"""
import subprocess
import wave

import numpy as np
import pytest

from ccvideo import clicks
from ccvideo.qa.run import run_checks

SR = clicks.SR


def speech_like(seconds=12.0, seed=1):
    """Voiced syllables (a moving pitch with harmonics), hissed consonants, hard onsets out of
    digital silence and pauses - everything real speech does that must NOT read as a click."""
    rng = np.random.default_rng(seed)
    t = np.arange(int(seconds * SR)) / SR
    x = np.zeros_like(t)
    pos = 0.4
    while pos < seconds - 1.0:
        dur = rng.uniform(0.15, 0.35)
        a, b = int(pos * SR), int((pos + dur) * SR)
        tt = t[a:b] - pos
        f0 = rng.uniform(95, 160) * (1 + 0.1 * np.sin(2 * np.pi * 3 * tt))
        ph = 2 * np.pi * np.cumsum(f0) / SR
        voiced = sum(np.sin(k * ph) / k for k in range(1, 12))
        env = np.clip(np.sin(np.pi * tt / dur), 0, 1) ** 0.5           # starts and ends steeply, as a "t" does
        x[a:b] += 0.25 * env * voiced
        if rng.random() < 0.4:                            # an "s" after the vowel
            n = int(rng.uniform(0.06, 0.12) * SR)
            hiss = np.diff(rng.normal(0, 0.06, n + 1))    # bright noise
            x[b:b + n] += hiss * np.hanning(n)
        pos += dur + rng.choice([0.03, 0.08, 0.25, 0.6])
    return x / np.abs(x).max() * 0.7


def write_wav(path, x):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes((np.clip(x, -1, 1) * 32767).astype("<i2").tobytes())


def plant_step(x, at, size=0.45):
    """What the 0.1 ms limiter did to the Brooks narration: the waveform jumps in one sample and
    stays there for a few milliseconds before coming back."""
    y = x.copy()
    i = int(at * SR)
    y[i:i + int(0.004 * SR)] += size
    return y


def test_clean_speech_has_no_clicks():
    assert clicks.in_samples(speech_like()) == []


def test_a_planted_step_is_found_at_its_time():
    found = clicks.in_samples(plant_step(speech_like(), 5.237))
    assert len(found) >= 1
    assert any(abs(c.seconds - 5.237) < 0.002 for c in found), found
    assert all(abs(c.seconds - 5.239) < 0.004 for c in found), found     # its up and its down


def test_a_spike_in_a_pause_is_found():
    x = np.zeros(4 * SR)
    x[SR:SR + 2 * SR] = 0.0005 * np.random.default_rng(3).normal(size=2 * SR)   # room tone
    x[int(2.5 * SR):int(2.5 * SR) + 3] += [0.12, 0.2, 0.08]                       # a crackle
    found = clicks.in_samples(x)
    assert [round(c.seconds, 2) for c in found] == [2.5]


def test_a_small_voice_transient_is_not_a_click():
    """The model's raw voice has glottal pulses that bend 0.05 at 77x their surroundings."""
    x = speech_like()
    i = int(3.3 * SR)
    x[i:i + 4] += [-0.03, -0.05, -0.03, -0.01]
    assert clicks.in_samples(x) == []


def test_a_click_on_the_boundary_between_two_decoded_blocks_is_found_once():
    edge = clicks.BLOCK_S
    x = np.concatenate([speech_like(), speech_like(seed=2)])
    found = clicks.in_samples(plant_step(x, edge))
    near = [c for c in found if abs(c.seconds - edge) < 0.01]
    assert len(near) == 1, found


def test_streaming_from_a_file_finds_what_the_samples_hold(tmp_path):
    x = plant_step(plant_step(speech_like(seconds=25), 3.5), 18.25)
    f = tmp_path / "a.wav"
    write_wav(f, x)
    found, seconds = clicks.in_file(f)
    assert abs(seconds - 25) < 0.01
    assert {int(c.seconds) for c in found} == {3, 18}
    # Decoded a block at a time from the file, the same clicks as the samples held in memory.
    assert [c.seconds for c in found] == [c.seconds for c in clicks.in_samples(x)]


def test_samples_that_are_not_numbers_are_an_error_not_a_pass():
    x = speech_like()
    x[100] = np.nan
    with pytest.raises(ValueError):
        clicks.in_samples(x)


def test_a_file_that_cannot_be_heard_is_an_error_not_a_pass(tmp_path):
    f = tmp_path / "not-audio.wav"
    f.write_text("this is not audio")
    with pytest.raises(RuntimeError):
        clicks.in_file(f)
    assert clicks.main(str(f)) == 2


def test_the_cli_exit_code_says_whether_there_were_clicks(tmp_path, capsys):
    good, bad = tmp_path / "good.wav", tmp_path / "bad.wav"
    write_wav(good, speech_like())
    write_wav(bad, plant_step(speech_like(), 7.5))
    assert clicks.main(str(good)) == 0
    assert clicks.main(str(bad)) == 1
    assert "0:07.50" in capsys.readouterr().out


def _click_row(path):
    rows = [r for r in run_checks(path, speech=False, steady=False) if r["check"] == "CLICK"]
    assert len(rows) == 1, "qa did not run its CLICK check"
    return rows[0]


def test_qa_fails_a_file_with_a_click_and_names_the_time(tmp_path):
    f = tmp_path / "bad.wav"
    write_wav(f, plant_step(speech_like(), 9.104))
    row = _click_row(f)
    assert row["result"] == "FAIL"
    assert "0:09.10" in row["detail"]


def test_qa_passes_the_same_audio_without_the_click(tmp_path):
    f = tmp_path / "good.wav"
    write_wav(f, speech_like())
    row = _click_row(f)
    assert row["result"] == "PASS", row
    assert "12.0s of audio" in row["detail"]


def _through(chain, x):
    y = subprocess.run(["ffmpeg", "-v", "error", "-f", "f32le", "-ar", str(SR), "-ac", "1", "-i", "-",
                        "-af", chain, "-f", "f32le", "-"], input=x.astype("<f4").tobytes(),
                       capture_output=True, check=True).stdout
    return np.frombuffer(y, "<f4")


def test_the_levelling_limiter_adds_no_click():
    """level.py's chain, pushing +8 dB of speech into a -2.7 dB ceiling as a quiet narration is."""
    from ccvideo.level import _chain
    chain = _chain(8.0, -2.7)
    assert "attack=5:" in chain
    assert clicks.in_samples(_through(chain, speech_like(seconds=20))) == []


def test_the_old_0_1_ms_limiter_clicks_on_the_same_audio():
    """Proves the test above can fail: the attack it replaced is caught on the same audio."""
    from ccvideo.level import _chain
    chain = _chain(8.0, -2.7).replace("attack=5:", "attack=0.1:")
    assert len(clicks.in_samples(_through(chain, speech_like(seconds=20)))) >= 10


def test_the_levelling_limiter_does_not_delay_the_audio():
    """latency=1 keeps the look-ahead from shifting the audio 5 ms against the picture.

    Without it alimiter delays its output by the attack (240 samples at 48 kHz) and every cut
    made on word timings lands late; test_remove_range caught it (1 Dec 2026).
    """
    from ccvideo.level import _chain
    chain = _chain(0.0, -1.0)
    assert ":latency=1" in chain
    x = np.zeros(SR, dtype=np.float32)
    x[SR // 2] = 0.5  # one impulse well under the ceiling
    y = _through(chain, x)
    assert int(np.argmax(np.abs(y))) == SR // 2
