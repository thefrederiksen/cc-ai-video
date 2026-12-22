"""What a job folder must hold before the cube will take it, and how a film is cut into pieces.

job.json, beside the files it names:

  {"job": "brooks-clean", "kind": "page-capture", "page": "page.html", "narration": "narration.wav",
   "script": "narration.script.txt", "target": "youtube-master", "fps": 30, "piece_seconds": 60,
   "out": "brooks-clean.mp4"}

  {"job": "daily-full", "kind": "illustrate", "scenes": "scenes.json", "narration": "narration.wav",
   "script": "narration.script.txt", "target": "youtube", "fps": 30, "piece_seconds": 60, "out": "full.mp4"}

page-capture records an HTML page; illustrate draws a scene list (illustrate/scenes.py) of real footage and
real screens, at the target's own frame size, every picture named by its path inside the folder. An
illustrate job may name "words", the word timings its anchors quote; without it every anchor is a number.

The script is REQUIRED. Without it the gate's hear-back (SPEECH) and ending (TAIL) checks skip, and a
skip is not a pass: a film that was never heard back is not a film the cube vouches for.

Every check here runs on the submitting machine before a pod is rented, so a broken job costs nothing.
"""
import json
import math
from pathlib import Path

from .. import targets

KINDS = {"page-capture": "page", "illustrate": "scenes"}      # each kind, and the file it draws from
REQUIRED = ("job", "kind", "narration", "script", "target", "fps", "piece_seconds", "out")
PICTURES = ("clip", "screen", "image", "photo")


def scene_problems(folder, job):
    """What is wrong with an illustrate job's scene list: every picture is a file of the folder, and
    every region of a screen lies inside it."""
    from PIL import Image

    from ..illustrate.render import FPS, screen_box
    p = [] if job.get("fps") == FPS else ["an illustrate job is drawn at %d fps, not %r" % (FPS, job.get("fps"))]
    try:
        scenes = json.loads((folder / job["scenes"]).read_text(encoding="utf-8"))["scenes"]
        named = [(n, el) for n, s in enumerate(scenes) for el in s["elements"] if el["type"] in PICTURES]
    except (ValueError, KeyError, TypeError) as e:
        return p + ["%s is not a scene list: %r" % (job["scenes"], e)]
    if not named:
        p.append("%s shows no picture at all" % job["scenes"])
    for n, el in named:
        f = (folder / str(el.get("path"))).resolve()
        if folder not in f.parents or not f.is_file():
            p.append("scene %d: the picture %r is not in the folder" % (n, el.get("path")))
        elif el["type"] == "screen" and job.get("target") in targets.TARGETS:
            t = targets.target(job["target"])
            try:
                with Image.open(f) as img:
                    for key in ("from_box", "to_box"):
                        screen_box(img.size, el.get(key), f, (t["width"], t["height"]))
            except (SystemExit, OSError) as e:
                p.append("scene %d: %s" % (n, e))
    return p


def load(folder):
    """(folder, job) for a job folder, or SystemExit naming everything that is wrong with it."""
    folder = Path(folder).resolve()
    path = folder / "job.json"
    if not path.exists():
        raise SystemExit("%s has no job.json - see `ccvideo cube --help` for what it holds" % folder)
    try:
        job = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as e:
        raise SystemExit("%s is not valid JSON: %s" % (path, e))
    problems = ["job.json has no %r" % k for k in REQUIRED if k not in job]
    if job.get("kind") and job["kind"] not in KINDS:
        problems.append("kind %r is not one the cube runs (it runs: %s)" % (job["kind"], ", ".join(KINDS)))
    if job.get("target") and job["target"] not in targets.TARGETS:
        problems.append("target %r is not a ccvideo target" % job["target"])
    source = KINDS.get(job.get("kind"))
    if source and source not in job:
        problems.append("job.json has no %r" % source)
    for k in (*KINDS.values(), "narration", "script", "words"):
        if k in job and not (folder / job[k]).is_file():
            problems.append("%s %r is not in the folder" % (k, job[k]))
    if source == "scenes" and "scenes" in job and (folder / job["scenes"]).is_file():
        problems += scene_problems(folder, job)
    if "piece_seconds" in job and not (10 <= float(job["piece_seconds"]) <= 600):
        problems.append("piece_seconds must be 10 to 600, not %r" % job["piece_seconds"])
    if "job" in job and not str(job["job"]).replace("-", "").replace("_", "").isalnum():
        problems.append("job name %r must be letters, digits, - and _ only" % job["job"])
    if problems:
        raise SystemExit("the cube refuses %s:\n  %s" % (path, "\n  ".join(problems)))
    return folder, job


def bounds(total, piece_seconds):
    """[(start, end)] seconds of every piece of a `total`-second film."""
    n = math.ceil(total / piece_seconds - 1e-9)
    return [(i * piece_seconds, min((i + 1) * piece_seconds, total)) for i in range(n)]


def frames_in(start, end, fps):
    return math.ceil(round((end - start) * fps, 6))
