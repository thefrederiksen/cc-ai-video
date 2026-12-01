"""Clicks: a step of a few samples that the waveform around it does not explain.

ONE DETECTOR, SHARED. `ccvideo qa` runs it on a finished video (the CLICK check), and the owner's
narration tooling - `narrate` and the voice judge in devthrottle_internal/marketing/voice - call
it through `ccvideo clicks`, so a narration and the video it ends up in are held to the same
definition of a click. Do not copy it; call it.

WHY IT EXISTS. On 1 Dec 2026 the Fred Brooks film shipped with audible ticks in the narration:
nothing listened for them. They were made by the narration's publish limiter (ffmpeg alimiter
with a 0.1 ms attack), which drops its gain within a sample or two on a loud peak; each drop is a
step in the waveform. Every check that existed passed the film - loudness, true peak, silences,
the hear-back - because a click is too short to move any of them.

HOW. A click is a sample whose SECOND DIFFERENCE (x[i] - 2x[i-1] + x[i-2], how sharply the
waveform bends there) is far larger than the waveform's bending in the 10 ms on BOTH sides of it.
Each side is the median of ten 1 ms blocks, measured from 3 ms away so the click's own samples are
not in their own background, and a median so that two steps close together (a pulse: up, then
back down) cannot hide each other. Speech, even a hard "t" or "k", bends the waveform as sharply
around its loudest sample as at it; a step does not, so it stands RATIO times over both sides.
And it must bend by MIN_BEND of full scale: a step, not a voice transient.

The numbers, measured 1 Dec 2026 (decoded at 48 kHz mono), RATIO 40 and MIN_BEND 0.1:
  - NONE in the owner's real recorded voice (reference.wav, talks of 2 and 10 minutes), in six
    paragraphs of voiced narration straight from the model before it was levelled, or in two
    music beds;
  - 39 in the Brooks narration as published and 34 in the finished Brooks film (worst 292x);
  - the raw paragraphs put through the publish limiter at attack=0.1 ms: 7 to 16 events (the
    first version of this rule); at attack=5 ms: none.
Smaller bends (0.01 to 0.1) ARE found in clicky files, but the model's raw voice has them too -
glottal pulses at the start of a word reach 77x at 0.05 - so counting them would fail clean
narration. They are left out on purpose; lowering MIN_BEND is a decision to re-measure, not tune.

Decoding streams through ffmpeg a block at a time, so a two-hour file costs the same memory as a
ten-second one (devlinux ran out of memory decoding whole films on 1 Dec 2026).
"""
import json
import subprocess
import warnings
from dataclasses import dataclass

import numpy as np

SR = 48000
RATIO = 40.0          # how many times its background a bend must be
MIN_BEND = 0.1        # ... and a tenth of full scale: a step, not a voice transient (see above)
CORE_MS, GAP_MS, SIDE_MS = 1.0, 1.0, 10.0
MERGE_S = 0.02        # bends closer than this are one click
BLOCK_S = 10.0        # decode this much at a time


@dataclass(frozen=True)
class Click:
    seconds: float    # where, from the start of the file
    ratio: float      # how many times its background the bend was
    bend: float       # the second difference itself, full scale


def _margin(sr):
    return int((3 * CORE_MS + GAP_MS + SIDE_MS) * sr / 1000) + 3


def _bends(x, sr):
    """(|second difference|, background) for every sample of x.

    The background of a sample is the MEDIAN of the 1 ms block loudnesses (RMS of the second
    difference) in the SIDE_MS before it and, separately, after it - skipping the block it is in
    and the one next to it each way - and the larger of the two. A median, not a mean: two clicks
    a few milliseconds apart (a pulse: up, then back down) must not each count as the other's
    background and hide both."""
    d = np.zeros_like(x)
    d[2:] = x[2:] - 2 * x[1:-1] + x[:-2]
    blk = max(1, int(CORE_MS * sr / 1000))
    side = int(SIDE_MS / CORE_MS)
    skip = int(GAP_MS / CORE_MS) + 1
    nb = -(-len(x) // blk)
    pad = np.zeros(nb * blk)
    pad[:len(d)] = d * d
    brms = np.sqrt(pad.reshape(nb, blk).mean(1))
    # Outside the file there is nothing; NaN keeps it out of the median.
    ext = np.concatenate([np.full(side + skip, np.nan), brms, np.full(side + skip + 1, np.nan)])
    win = np.lib.stride_tricks.sliding_window_view(ext, side)
    k = np.arange(nb) + side + skip
    with warnings.catch_warnings():         # an all-NaN window (the file's own edge) is expected
        warnings.simplefilter("ignore", RuntimeWarning)
        left = np.nanmedian(win[k - skip - side], axis=1)  # blocks k-12 .. k-3
        right = np.nanmedian(win[k + skip + 1], axis=1)   # blocks k+3 .. k+12
    bg = np.fmax(np.nan_to_num(left, nan=0.0), np.nan_to_num(right, nan=0.0))
    return np.abs(d), np.repeat(bg, blk)[:len(x)]


class _Finder:
    """Feeds blocks of samples, keeps the margin each block needs from its neighbours, and
    merges bends into clicks across block edges."""

    def __init__(self, sr):
        self.sr, self.m = sr, _margin(sr)
        self.carry = np.zeros(0)
        self.start = 0            # global index of carry[0]
        self.first = True
        self.found, self.last = [], None

    def _scan(self, buf, lo, hi):
        bend, bg = _bends(buf, self.sr)
        bend, bg = bend[lo:hi], bg[lo:hi]
        hit = np.where((bend > RATIO * (bg + 1e-5)) & (bend > MIN_BEND))[0]
        merge = int(MERGE_S * self.sr)
        for j in hit:
            g = self.start + lo + int(j)
            r = float(bend[j] / (bg[j] + 1e-5))
            if self.last is not None and g - self.last <= merge:
                prev = self.found[-1]
                if r > prev.ratio:
                    self.found[-1] = Click(prev.seconds, r, max(prev.bend, float(bend[j])))
            else:
                self.found.append(Click(round(g / self.sr, 3), r, float(bend[j])))
            self.last = g

    def feed(self, block):
        if not np.isfinite(block).all():
            # NaN compares false with everything, so it would read as "no click" - fail closed.
            raise ValueError("the audio holds samples that are not numbers; nothing was measured")
        buf = np.concatenate([self.carry, block])
        if len(buf) < 3 * self.m:
            self.carry = buf
            return
        lo = 0 if self.first else self.m
        hi = len(buf) - self.m
        self._scan(buf, lo, hi)
        self.first = False
        self.carry = buf[hi - self.m:]
        self.start += hi - self.m

    def close(self):
        if len(self.carry):
            self._scan(self.carry, 0 if self.first else self.m, len(self.carry))
        return [Click(c.seconds, round(c.ratio, 1), round(c.bend, 4)) for c in self.found]


def in_samples(x, sr=SR):
    """Every click in a mono array of samples (floats, full scale 1.0)."""
    f = _Finder(sr)
    x = np.asarray(x, dtype=np.float64)
    step = int(BLOCK_S * sr)
    for a in range(0, len(x), step):
        f.feed(x[a:a + step])
    return f.close()


def in_file(path, sr=SR):
    """Every click in the first audio stream of any file ffmpeg can read, decoded to mono at sr
    a block at a time. Raises if the file has no audio or cannot be decoded: a click check that
    could not listen must never read as "no clicks"."""
    p = subprocess.Popen(["ffmpeg", "-v", "error", "-nostdin", "-i", str(path), "-map", "a:0",
                          "-ac", "1", "-ar", str(sr), "-f", "f32le", "-"],
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    f = _Finder(sr)
    want = int(BLOCK_S * sr) * 4
    total, tail = 0, b""
    while True:
        raw = p.stdout.read(want)
        if not raw:
            break
        raw = tail + raw
        cut = len(raw) // 4 * 4
        tail = raw[cut:]
        block = np.frombuffer(raw[:cut], dtype=np.float32).astype(np.float64)
        total += len(block)
        f.feed(block)
    err = p.stderr.read().decode(errors="replace").strip()
    if p.wait() != 0:
        raise RuntimeError("could not decode the audio of %s: %s" % (path, err[-400:]))
    if total == 0:
        raise RuntimeError("%s has no audio samples, so nothing was listened to" % path)
    return f.close(), total / sr


def clock(seconds):
    m, s = divmod(seconds, 60)
    return "%d:%05.2f" % (m, s)


def describe(found, limit=12):
    return ", ".join("%s (%.0fx)" % (clock(c.seconds), c.ratio) for c in found[:limit]) + (
        " and %d more" % (len(found) - limit) if len(found) > limit else "")


def main(path, as_json=False):
    """`ccvideo clicks FILE`: exit 0 with no clicks, 1 with any, 2 when it could not listen."""
    try:
        found, seconds = in_file(path)
    except RuntimeError as e:
        print("CLICKS NOT CHECKED: %s" % e)
        return 2
    if as_json:
        print(json.dumps({"file": str(path), "seconds": round(seconds, 3),
                          "ratio": RATIO, "min_bend": MIN_BEND,
                          "clicks": [c.__dict__ for c in found]}))
    elif found:
        print("%d click(s) in %.1fs of audio: %s" % (len(found), seconds, describe(found, 50)))
    else:
        print("no clicks in %.1fs of audio" % seconds)
    return 1 if found else 0
