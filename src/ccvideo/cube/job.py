"""What a job folder must hold before the cube will take it, and how a film is cut into pieces.

job.json, beside the files it names:

  {"job": "brooks-clean", "kind": "page-capture", "page": "page.html", "narration": "narration.wav",
   "script": "narration.script.txt", "target": "youtube-master", "fps": 30, "piece_seconds": 60,
   "out": "brooks-clean.mp4"}

  {"job": "daily-full", "kind": "illustrate", "scenes": "scenes.json", "narration": "narration.wav",
   "script": "narration.script.txt", "target": "youtube", "fps": 30, "piece_seconds": 60, "out": "full.mp4"}

page-capture records an HTML page; illustrate draws a scene list (illustrate/scenes.py) of real footage and
real screens, recorded or still, at the target's own frame size, every picture named by its path inside the folder. An
illustrate job may name "words", the word timings its anchors quote; without it every anchor is a number.

The script is REQUIRED. Without it the gate's hear-back (SPEECH) and ending (TAIL) checks skip, and a
skip is not a pass: a film that was never heard back is not a film the cube vouches for.

Every check here runs on the submitting machine before a pod is rented, so a broken job costs nothing.
"""
import json
import math
from pathlib import Path

from .. import targets
from ..qa.steady import MIN_MOVE
from ..shell import MediaError, probe

KINDS = {"page-capture": "page", "illustrate": "scenes"}      # each kind, and the file it draws from
REQUIRED = ("job", "kind", "narration", "script", "target", "fps", "piece_seconds", "out")
PICTURES = ("clip", "screen", "recording", "image", "photo")


def scenes_of(folder, job):
    """(scenes, captions, overlays) of an illustrate job, every anchor in seconds and every picture's path whole."""
    from ..illustrate import scenes as scenelib
    total = probe(folder / job["narration"])["duration"]
    f = folder / job["scenes"]
    return (scenelib.load(f, folder / job["words"] if "words" in job else None, end=total, base=folder),
            scenelib.captions(f), scenelib.overlays(f))


def moves_in(scenes, frame=None):
    """[(start, end)] of every camera move, and the part of the frame it fills when that is not all of it."""
    from ..illustrate.render import ZOOM, view_of
    out = []
    for s in scenes:
        for el in s["elements"]:
            if el["type"] == "screen":
                move = (el["t_in"], el.get("t_out", s["t1"]))
            elif el["type"] == "recording" and "zoom_t" in el:
                move = (el["zoom_t"], el["zoom_t"] + ZOOM)
            else:
                continue
            out.append(move + ((view_of(el, frame),) if el.get("band") else ()))
    return out


def scene_problems(folder, job):
    """What is wrong with an illustrate job's scene list, found by the very code that reads it on the pod: every
    anchor is spoken, captions and overlays do not run into each other, every picture is a file of the folder and
    lasts as long as it is shown, every region lies inside it, every table and line can be read, and every camera
    move of ours is long enough to be measured."""
    from ..illustrate.render import FPS
    p = [] if job.get("fps") == FPS else ["an illustrate job is drawn at %d fps, not %r" % (FPS, job.get("fps"))]
    try:
        scenes, _, overlays = scenes_of(folder, job)
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        return p + ["%s is not a scene list: %r" % (job["scenes"], e)]
    except SystemExit as e:
        return p + ["%s: %s" % (job["scenes"], e)]
    if not any(el["type"] in PICTURES for s in scenes for el in s["elements"]):
        p.append("%s shows no picture at all" % job["scenes"])
    t = targets.target(job["target"]) if job.get("target") in targets.TARGETS else None
    size = (t["width"], t["height"]) if t else None
    for n, s in enumerate(scenes):
        for el in s["elements"]:
            p += ["scene %d: %s" % (n, x) for x in element_problems(folder, el, s, size)]
    if size:
        p += what_exits(line_layout_of, [o["text"] for o in overlays if o["type"] == "line"], size)
    if p:
        return p
    short = [m for m in moves_in(scenes, size) if m[1] - m[0] < MIN_MOVE - 0.001]
    p += ["the camera move at %.1f s lasts %.1f s: under %.1f s nothing can measure whether it shakes"
          % (m[0], m[1] - m[0], MIN_MOVE) for m in short]
    return p


def line_layout_of(text, size):
    from ..illustrate.render import line_layout
    line_layout(text, frame=size)


def what_exits(fn, items, *more):
    """The refusals `fn` gives for the items."""
    out = []
    for x in items:
        try:
            fn(x, *more)
        except SystemExit as e:
            out.append(str(e))
    return out


def element_problems(folder, el, scene, size):
    """What is wrong with one element of a scene, for a frame of `size` (None: the target is not known)."""
    from PIL import Image

    from ..illustrate.render import recording_problems, screen_box, table_layout, view_of
    if el["type"] == "table":
        return what_exits(lambda e: table_layout(e, frame=size), [el]) if size else []
    if el["type"] not in PICTURES:
        return []
    f = Path(str(el.get("path"))).resolve()
    if folder not in f.parents or not f.is_file():
        return ["the picture %r is not in the folder" % (Path(str(el.get("path"))).relative_to(folder).as_posix()
                                                         if el.get("path") else None)]
    if size is None:
        return []
    if el["type"] == "recording":
        try:
            shape = probe(f)
        except MediaError as e:
            return ["the recording %s cannot be read: %s" % (f.name, str(e).strip()[-200:])]
        return recording_problems(el, el.get("t_out", scene["t1"]) - el["t_in"], shape, size)
    if el["type"] != "screen":
        return []
    try:
        with Image.open(f) as img:
            w, h = img.size
    except OSError as e:
        return [str(e)]
    p = what_exits(lambda key: screen_box((w, h), el.get(key), f, view_of(el, size)[2:]), ("from_box", "to_box"))
    for m in el.get("marks", []):
        x, y, mw, mh = m["box"]
        if mw <= 0 or mh <= 0 or x < 0 or y < 0 or x + mw > w or y + mh > h:
            p.append("the mark %s leaves the %dx%d picture" % (m["box"], w, h))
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
    if source == "scenes" and all(k in job and (folder / job[k]).is_file() for k in ("scenes", "narration")) \
            and ("words" not in job or (folder / job["words"]).is_file()):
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
