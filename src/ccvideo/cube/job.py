"""What a job folder must hold before the cube will take it, and how a film is cut into pieces.

job.json, beside the files it names:

  {"job": "brooks-clean", "kind": "page-capture", "page": "page.html", "narration": "narration.wav",
   "script": "narration.script.txt", "target": "youtube-master", "fps": 30, "piece_seconds": 60,
   "out": "brooks-clean.mp4"}

The script is REQUIRED. Without it the gate's hear-back (SPEECH) and ending (TAIL) checks skip, and a
skip is not a pass: a film that was never heard back is not a film the cube vouches for.

Every check here runs on the submitting machine before a pod is rented, so a broken job costs nothing.
"""
import json
import math
from pathlib import Path

from .. import targets

KINDS = ("page-capture",)
REQUIRED = ("job", "kind", "page", "narration", "script", "target", "fps", "piece_seconds", "out")
FILES = ("page", "narration", "script")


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
    for k in FILES:
        if k in job and not (folder / job[k]).is_file():
            problems.append("%s %r is not in the folder" % (k, job[k]))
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
