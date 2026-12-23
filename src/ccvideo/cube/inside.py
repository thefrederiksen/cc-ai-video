"""What runs INSIDE the cube. No model, no judgement: it does what job.json says.

  ccvideo cube capture <job folder> <first> <last>   make pieces first..last (0-based) into pieces/: a page
                                                     recorded in browsers, or a scene list of footage drawn
  ccvideo cube join <job folder>                     join every piece, lay the narration once, run the gate

The method is the life-story one (record.py, 1 Dec 2026), proven on the Brooks film and the AI News Show:
each piece is captured against the narration with an inaudible noise floor (a piece of pure silence
makes the per-piece levelling fail), the pieces are joined PICTURE ONLY (joined with their own sound
they drift: the concat demuxer spaces pieces by the longer stream), and the narration is levelled ONCE,
by ccvideo's own level.publish_chain - the same limiter, the same click-free attack, as every other
ccvideo render.

`join` writes qa.json and qa.txt beside the film and exits 1 if the gate failed or anything skipped.
"""
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

from .. import targets
from ..level import publish_chain
from ..shell import probe
from .job import bounds, frames_in, load, moves_in, scenes_of

WORDS_EDGE = 8          # pixels around a label or a caption that count as covered by it


def sh(cmd):
    subprocess.run([str(c) for c in cmd], check=True)


def frames(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_packets",
                          "-show_entries", "stream=nb_read_packets", "-of", "csv=p=0", str(path)],
                         capture_output=True, text=True, check=True).stdout
    return int(out.strip())


def pieces_of(folder, job):
    return bounds(probe(folder / job["narration"])["duration"], float(job["piece_seconds"]))


def capture_audio(folder, job):
    a = folder / "pieces" / "capture-audio.m4a"
    a.parent.mkdir(exist_ok=True)
    if not a.exists():
        tmp = a.with_suffix(".tmp.m4a")
        sh(["ffmpeg", "-v", "error", "-y", "-i", folder / job["narration"], "-f", "lavfi", "-i",
            "anoisesrc=color=white:amplitude=0.0003:sample_rate=48000", "-filter_complex",
            "[0:a][1:a]amix=inputs=2:duration=first:normalize=0", "-c:a", "aac", "-b:a", "192k", tmp])
        tmp.rename(a)
    return a


def piece_path(folder, i):
    return folder / "pieces" / ("p%03d.mp4" % i)


def draw_piece(folder, job, start, end, out):
    """One piece of an illustrate job, picture only, at the target's size and its own final quality: the
    join copies the picture, so it is encoded once."""
    from ..illustrate import render as illus
    target = targets.target(job["target"])
    illus.set_size(target["width"], target["height"])
    scenes, captions, overlays = scenes_of(folder, job)
    # Only this piece's scenes: another pod draws the others, and their footage is not cut here.
    scenes = [s for s in scenes if s["t1"] > start and s["t0"] < end]
    illus.render(scenes, None, None, out, start, end, workers=job.get("workers", 64), captions=captions,
                 crf=target["encode"]["crf"], overlays=overlays)
    shutil.rmtree(out.parent / (out.stem + ".parts"))


def record_piece(folder, job, start, end, out):
    """One piece of a page-capture job, recorded in browsers."""
    sh(["ccvideo", "capture", folder / job["page"], "--audio", capture_audio(folder, job), "--out", out,
        "--start", "%.4f" % start, "--end", "%.4f" % end, "--target", job["target"],
        "--fps", job["fps"], "--workers", job.get("workers", 64)])


def capture(folder, first, last):
    folder, job = load(folder)
    pieces = pieces_of(folder, job)
    make = draw_piece if job["kind"] == "illustrate" else record_piece
    for i in range(int(first), min(int(last), len(pieces) - 1) + 1):
        target = piece_path(folder, i)
        if target.exists():
            print("PIECE %d already there" % i, flush=True)
            continue
        s, e = pieces[i]
        t0 = time.time()
        tmp = target.with_suffix(".tmp.mp4")
        tmp.parent.mkdir(exist_ok=True)
        make(folder, job, s, e, tmp)
        want, got = frames_in(s, e, float(job["fps"])), frames(tmp)
        if abs(got - want) > 1:
            sys.exit("PIECE %d has %d frames, expected %d" % (i, got, want))
        tmp.rename(target)
        print("PIECE %d done: %.1f-%.1f s, %d frames in %.0fs" % (i, s, e, got, time.time() - t0), flush=True)
    print("CAPTURE DONE %s-%s" % (first, last), flush=True)


def join(folder):
    folder, job = load(folder)
    pieces = pieces_of(folder, job)
    target = targets.target(job["target"])
    have = [piece_path(folder, i) for i in range(len(pieces))]
    missing = [p.name for p in have if not p.exists()]
    if missing:
        sys.exit("missing pieces: %s" % ", ".join(missing))
    want = sum(frames_in(s, e, float(job["fps"])) for s, e in pieces)
    t0 = time.time()
    silent = []
    for p in have:
        v = p.with_name("v-" + p.name)
        sh(["ffmpeg", "-v", "error", "-y", "-i", p, "-map", "0:v", "-c", "copy", v])
        silent.append(v)
    listing = folder / "pieces" / "list.txt"
    listing.write_text("".join("file '%s'\n" % p.name for p in silent))
    picture = folder / "pieces" / "picture.mp4"
    sh(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", listing, "-map", "0:v",
        "-c", "copy", picture])
    got = frames(picture)
    if abs(got - want) > len(pieces):           # every seam may round by one frame, never more
        sys.exit("SEAMS: the joined picture has %d frames, its pieces should make %d" % (got, want))
    narration = folder / job["narration"]
    chain = publish_chain(narration, target["loudness"], encode=target["encode"])
    out = folder / job["out"]
    sh(["ffmpeg", "-v", "error", "-y", "-i", picture, "-i", narration, "-map", "0:v", "-map", "1:a",
        "-c:v", "copy"] + (["-af", chain] if chain else []) + targets.audio_args(target["encode"])
       + ["-shortest", "-movflags", "+faststart", out])
    print("JOINED %s: %d frames (pieces make %d) in %.0fs" % (out.name, got, want, time.time() - t0), flush=True)
    return gate(folder, job, out)


def our_moves(folder, job):
    """[(start, end)] of the camera moves we made: over a screen, and the zooms into a recording. None when the
    whole film is ours."""
    if job["kind"] != "illustrate":
        return None
    return moves_in(scenes_of(folder, job)[0])


def pages(folder, job):
    """[(start, end)] of what stands still by its nature: recorded screens and tables."""
    if job["kind"] != "illustrate":
        return []
    return [(el["t_in"], el.get("t_out", s["t1"])) for s in scenes_of(folder, job)[0] for el in s["elements"]
            if el["type"] in ("recording", "table")]


def bare_picture(folder, job):
    """bare(t) for steady.check_ranges: the grey picture at t without its label, clock, line and caption, and where
    those lie on it. Drawn by the code that drew the film. None when the whole film is a page's own."""
    if job["kind"] != "illustrate":
        return None
    import numpy as np
    from PIL import ImageChops, ImageFilter
    from ..illustrate import render as illus
    target = targets.target(job["target"])
    illus.set_size(target["width"], target["height"])
    scenes, captions, overlays = scenes_of(folder, job)
    moves = moves_in(scenes)
    scenes = [s for s in scenes if any(s["t0"] < b and s["t1"] > a for a, b in moves)]
    illus.prepare_clips(scenes)
    canvas = illus.Canvas(captions=captions, overlays=overlays)

    def bare(t):
        under = canvas.picture(scenes, t)
        apart = ImageChops.difference(under, canvas.words(under.copy(), scenes, t)).convert("L")
        # A few pixels more than the words: the encoder smears their edge into the picture around them.
        covered = apart.point([0] + [255] * 255).filter(ImageFilter.BoxBlur(WORDS_EDGE))
        return np.asarray(under.convert("L"), np.float32), np.asarray(covered) > 0
    return bare


def gate(folder, job, out):
    """The full gate on the finished film. Exit 0 only when nothing failed and nothing skipped."""
    from ..qa.run import run_checks
    t0 = time.time()
    results = run_checks(out, target=targets.target(job["target"]), script_path=folder / job["script"],
                         moves=our_moves(folder, job), picture=job["kind"] == "illustrate", stands=pages(folder, job),
                         bare=bare_picture(folder, job))
    lines = ["%-4s %-9s %s" % (r["result"], r["check"], r["detail"]) for r in results]
    bad = [r for r in results if r["result"] in ("FAIL", "SKIP")]
    verdict = "PASS" if not bad else "FAIL"
    lines.append("GATE %s: %s (%d checks, %.0fs)" % (verdict, out.name, len(results), time.time() - t0))
    (folder / "qa.txt").write_text("\n".join(lines) + "\n")
    (folder / "qa.json").write_text(json.dumps({"verdict": verdict, "film": out.name, "checks": results}, indent=1))
    print("\n".join(lines), flush=True)
    return 0 if verdict == "PASS" else 1
