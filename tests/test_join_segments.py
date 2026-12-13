"""Joining segments: the sound must hold exactly as many samples as the picture runs.

A stream copy of each segment's AAC keeps its encoder priming (1024 samples a seam), so the
joined audio outlasts the picture - by about 0.9 s over 28 segments in a real video. The
timestamps still line up, so a player looks fine; a transcoder that follows samples (every
platform re-encodes an upload) puts the voice behind the picture. Both halves are asserted:
the old stream copy really drifts here, and join_segments does not.
"""

import subprocess

from ccvideo import targets
from ccvideo.generate.assemble import audio_sample_seconds, join_segments
from ccvideo.shell import duration

SEGMENTS = 12


def make_segment(path, seconds, tone):
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error",
         "-f", "lavfi", "-i", "color=c=gray:s=320x180:r=30:d=%s" % seconds,
         "-f", "lavfi", "-i", "sine=frequency=%d:sample_rate=44100:duration=%s" % (tone, seconds),
         "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-ar", "44100", "-ac", "1",
         "-shortest", str(path)],
        check=True)


def segments(tmp_path):
    pieces = []
    for i in range(SEGMENTS):
        piece = tmp_path / ("seg-%02d.mp4" % i)
        make_segment(piece, 1.0 + (i % 3) * 0.5, 300 + 40 * i)
        pieces.append(piece)
    return pieces


def test_a_stream_copy_join_holds_more_sound_than_picture(tmp_path):
    """The defect this guards against, shown to be real on this ffmpeg."""
    pieces = segments(tmp_path)
    listing = tmp_path / "list.txt"
    listing.write_text("".join("file '%s'\n" % str(p).replace("\\", "/") for p in pieces))
    copied = tmp_path / "copied.mp4"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0",
                    "-i", str(listing), "-c", "copy", str(copied)], check=True)
    picture = sum(duration(p) for p in pieces)
    assert audio_sample_seconds(copied) - picture > 0.2


def test_join_segments_keeps_sound_and_picture_the_same_length(tmp_path):
    pieces = segments(tmp_path)
    joined = tmp_path / "joined.mp4"
    join_segments(pieces, tmp_path / "list.txt", joined, targets.profile("stills"))
    picture = sum(duration(p) for p in pieces)
    assert abs(audio_sample_seconds(joined) - picture) < 0.05
    assert abs(duration(joined) - picture) < 0.1


def high_band_snr(tmp_path, prof, tag):
    """Signal over codec noise in 4-16 kHz after TWO AAC generations (segment, then the join),
    on a 150 Hz buzz whose harmonics fall away like voiced speech's, all the way up."""
    import wave

    import numpy as np
    src = tmp_path / ("voice-%s.wav" % tag)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi",
                    "-i", "aevalsrc=0.25*(2*mod(t*150\,1)-1):s=44100:d=4",
                    "-af", "lowpass=f=1500:p=1,volume=4", "-ac", "1",
                    str(src)], check=True)
    one, two, back = (tmp_path / ("%s-%s" % (tag, n)) for n in ("one.m4a", "two.m4a", "back.wav"))
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(src)] + targets.audio_args(prof)
                   + [str(one)], check=True)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(one)] + targets.audio_args(prof)
                   + [str(two)], check=True)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(two), "-ac", "1", "-ar", "44100",
                    "-c:a", "pcm_s16le", str(back)], check=True)

    def load(p):
        w = wave.open(str(p))
        return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(float)

    ref, out = load(src), load(back)
    n = min(len(ref), len(out)) - 8820
    ref, out = ref[4410:4410 + n], out[4410:4410 + n]
    # Per-frame spectrum MAGNITUDES, so a harmless phase shift is not counted as noise but
    # static (energy added or smeared in the band) is.
    size = 2048
    window = np.hanning(size)
    f = np.fft.rfftfreq(size, 1 / 44100.0)
    band = (f >= 4000) & (f < 16000)
    signal = noise = 0.0
    for i in range(0, n - size, size // 2):
        a = np.abs(np.fft.rfft(ref[i:i + size] * window))[band]
        b = np.abs(np.fft.rfft(out[i:i + size] * window))[band]
        signal += (a ** 2).sum()
        noise += ((b - a) ** 2).sum()
    return 10 * np.log10(signal / noise)


def test_a_narrated_video_no_longer_turns_high_frequencies_to_static(tmp_path):
    """The narrated slideshow's sound must clearly beat the old 72k on the same signal. On a real
    narration the old 72k left the 4-16 kHz band ~4 dB above the codec noise (heard as static);
    192k left it 27-29 dB clean. A synthetic buzz is harder for AAC than a voice, so this asserts
    the gap, not the real-voice figure."""
    old = high_band_snr(tmp_path, dict(targets.profile("stills"), audio_kbps="72k"), "old")
    new = high_band_snr(tmp_path, targets.profile("stills"), "new")
    assert new - old > 4
