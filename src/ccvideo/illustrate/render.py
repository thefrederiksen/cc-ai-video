"""Draw a scene list over a narration, frame by frame, and encode it with the voice.

What makes this kind of video watchable, learned by reading a well-made one frame by frame:

  MOTION ALL THE TIME. Something moves every half second - text typing on, a line drawing,
      a marker sliding, a loader turning, a dashed flow crawling. A still frame for three
      seconds reads as a slide, and a slide is where people stop watching.
  CONTRAST. A near-black field, one bright accent and one warm marker colour. Navy on navy
      is polite and nobody remembers it.
  HEAVY TYPE. Key words are big and black-weight. Labels are small and plain.
  SETUP, THEN PAYOFF. A dashed empty slot arrives first; the thing fills it ON its word.
  GLOW AND DEPTH. Bright things bloom a little, and every scene pushes in slowly.
  VARIETY. A pale scene now and then resets the eye.

Every element still arrives ON its word - that is the whole effect. The anchors are resolved
in scenes.py; this module only draws.
"""

import math
import os
import subprocess
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from .. import budget

W, H, FPS = 1920, 1080, 30      # the frame; set_size changes W and H (a vertical film is 1080x1920)
ENTER = 0.35    # seconds an element takes to arrive
LEAVE = 0.22    # seconds a scene takes to clear before the next one
PUSH = 0.035    # how far every scene pushes in across its length

THEMES = {
    "dark": {
        "bg": (8, 10, 14), "panel": (22, 26, 33), "rule": (52, 60, 70), "text": (242, 245, 247),
        "muted": (118, 128, 140), "accent": (32, 212, 190), "accent_fill": (12, 150, 136),
        "warm": (255, 140, 26), "card_text": (242, 245, 247), "dot": (26, 30, 38),
    },
    "light": {
        "bg": (176, 194, 194), "panel": (14, 16, 20), "rule": (120, 138, 140), "text": (14, 16, 20),
        "muted": (70, 86, 90), "accent": (0, 118, 108), "accent_fill": (0, 118, 108),
        "warm": (255, 128, 10), "card_text": (242, 245, 247), "dot": (160, 178, 178),
    },
}

# Open fonts shipped inside the package (SIL Open Font License, licenses beside them), so a
# video renders to the same pixels on Windows, macOS and Linux. The first videos used Windows'
# own Segoe UI, which cannot be copied to another machine and does not exist off Windows.
FONT_DIR = Path(__file__).resolve().parent.parent / "fonts"
FONT_FILES = {"head": "Inter-Black.ttf", "label": "Inter-SemiBold.ttf", "mono": "CascadiaMono-Regular.ttf"}


PLATE = 235          # how solid, of 255, the plate behind a caption over a page is
PAGES = ("screen", "recording", "table")      # pictures that are themselves words to read
TAG = 42             # the letters of a corner label, a clock and a speed
MARKER, MARK_SECONDS = (255, 226, 74), 0.6    # the marker pen over a quote, and how long one stroke takes
LINE_FOOT = {False: 0.84, True: 0.64}         # where the plate of a plain line ends: above the caption, wide and upright
LINE_PAD = 34
LINE_ROWS = 3
TABLE_WIDE, TABLE_UPRIGHT = (150, 130, 1620, 720), (60, 380, 960, 800)      # x, y, w, h: clear of label and caption
TABLE_SIZES = {"wide": (88, 44), "upright": (84, 38)}        # the letters: the largest, and the smallest a phone reads


def _mix(a, b, k):
    return tuple(int(a[i] + (b[i] - a[i]) * k) for i in range(3))


def ease(k):
    k = max(0.0, min(1.0, k))
    return 1 - (1 - k) ** 3


def back(k):
    """Ease out with a small overshoot: things land with a bit of weight."""
    k = max(0.0, min(1.0, k))
    c = 1.70158
    return 1 + (c + 1) * (k - 1) ** 3 + c * (k - 1) ** 2


def progress(t, t_in, length=ENTER):
    return ease((t - t_in) / length) if t >= t_in else 0.0


_SCRIM = []


def set_size(w, h):
    """The frame every later frame is drawn at. Worker processes are told it with their job."""
    global W, H
    if (w, h) != (W, H):
        W, H = int(w), int(h)
        _SCRIM.clear()


def _scrim():
    """A picture is a backdrop, not the message: darken it most where the words sit - the
    left, the top and the bottom - so heavy type over a bright photograph still reads. An
    upright frame has no free left side: its words sit across the upper half and its captions
    below the middle, so it is darkened evenly, and more at the very top and bottom."""
    if not _SCRIM and H > W:
        ys = np.linspace(0, 1, H)
        edge = np.clip(np.minimum(ys, 1 - ys) / 0.25, 0, 1)
        _SCRIM.append(np.repeat((0.55 + 0.23 * edge)[:, None, None], W, axis=1).astype(np.float32))
    if not _SCRIM:
        xs = np.clip(np.linspace(0, 1, W) / 0.7, 0, 1)
        ys = np.clip(np.linspace(0, 1, H) / 0.35, 0, 1)
        left = 0.38 + 0.52 * xs ** 1.4
        top = 0.55 + 0.45 * ys
        bottom = 0.5 + 0.5 * np.clip((1 - np.linspace(0, 1, H)) / 0.35, 0, 1)
        rows = np.minimum(top, bottom)
        _SCRIM.append((np.minimum(left[None, :], rows[:, None]))[:, :, None].astype(np.float32))
    return _SCRIM[0]


CLIP_ENTER = 0.5   # seconds a clip takes to fade in


def clip_cache():
    """Where clips are cut into frames: CCVIDEO_CACHE, else ~/.cache/ccvideo."""
    root = os.environ.get("CCVIDEO_CACHE") or str(Path.home() / ".cache" / "ccvideo")
    return Path(root) / "clips"


def clip_dir(el):
    """The frame folder for one clip element. Keyed on the file, its size and time, and every
    setting that changes the frames, so editing the source or the element never reuses stale
    frames."""
    import hashlib
    src = Path(el["path"]).resolve()
    st = src.stat()
    key = "|".join(str(v) for v in (src, st.st_size, int(st.st_mtime), el.get("clip_start", 0.0),
                                    el.get("speed", 1.0), W, H, FPS, _focus(el), el.get("cut_frames")))
    return clip_cache() / hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]


def _focus(el):
    """(x, y), 0 to 1: which part of a full-screen clip is kept when its shape is not the frame's.
    0.5 is the middle. An upright film out of wide footage needs it: the subject is rarely in the
    middle third. A framed clip (with w) is cropped where it is drawn, not here."""
    if "w" in el:
        return (0.5, 0.5)
    return (float(el.get("focus_x", 0.5)), float(el.get("focus_y", 0.5)))


def _clip_seconds(el, scene):
    """How long the clip is on screen: from its word until it leaves or the scene ends."""
    return min(el.get("t_out", scene["t1"]) + LEAVE, scene["t1"]) - el["t_in"]


# An upright film can show two regions of one recording at once, one above the other: x, y, w, h of each, for a frame
# 1080 wide. The strip between them is the caption's, so it never lies over what is being typed.
STACK = ((0, 0, 1080, 890), (0, 1090, 1080, 830))


def stack_views(name, frame=None):
    """The two parts of the frame a stacked recording fills."""
    fw, fh = frame or (W, H)
    if fh <= fw:
        raise SystemExit("%s: a stack is for an upright film" % Path(name).name)
    return [tuple(int(round(v * fw / 1080.0)) for v in part) for part in STACK]


HOLD = 1.0           # seconds a recording may stand on its last frame when its line runs a little longer
ZOOM = 3.0           # seconds a zoom into a recording takes: STEADY can measure it also when the recording is busy
JPEGS = "%05d.jpg"


def recording_boxes(el, size, frame=None):
    """(from, to) camera boxes of a recording of `size`. With only from_box, or none, the camera holds still. Of a
    stacked one: the boxes of the part above and the part below, which both hold still."""
    if "stack" in el:
        views = stack_views(el["path"], frame)
        if len(el["stack"]) != len(views) or {"from_box", "to_box", "zoom_t"} & set(el):
            raise SystemExit("%s: a stack is two regions, and neither moves" % Path(el["path"]).name)
        return tuple(screen_box(size, r, el["path"], v[2:]) for r, v in zip(el["stack"], views))
    a = screen_box(size, el.get("from_box"), el["path"], frame)
    return a, screen_box(size, el["to_box"], el["path"], frame) if "to_box" in el else a


CORNERS = ("numbers", "words")     # how a recording gives its speed and clock: "4x" "0:56", or "4x speed | job time 0:56"


def recording_problems(el, seconds, shape, frame=None):
    """Why a recording cannot be shown for `seconds`: its times, its speed, its regions. `shape` is probe()'s."""
    p = []
    try:
        start, end, speed = float(el["start"]), float(el["end"]), float(el.get("speed", 1.0))
    except (KeyError, TypeError, ValueError):
        return ["a recording needs start and end, in seconds of the recording"]
    if not 0 <= start < end or end > shape["duration"] + 0.05:
        return ["%.2f to %.2f s is not inside a recording of %.2f s" % (start, end, shape["duration"])]
    if speed < 1:
        p.append("speed %g: a recording is shown as it happened or faster, never slower" % speed)
    elif abs((end - start) / speed - seconds) > (HOLD if (end - start) / speed < seconds else 1.0 / FPS + 0.001):
        p.append("%.2f s of recording at %gx last %.2f s and the scene %.2f: the picture would %s"
                 % (end - start, speed, (end - start) / speed, seconds,
                    "stand still at the end" if (end - start) / speed < seconds else "stop before its end"))
    if "clock_from" in el and not float(el["clock_from"]) <= start:
        p.append("clock_from %g must be at or before the second it starts at" % float(el["clock_from"]))
    if "clock_from" not in el and speed != 1:
        p.append("it is shown at %gx without a clock: clock_from must say when its job began" % speed)
    if el.get("corner", CORNERS[0]) not in CORNERS:
        p.append("corner %r is not one of: %s" % (el["corner"], ", ".join(CORNERS)))
    if ("to_box" in el) != ("zoom_t" in el):
        p.append("a zoom needs both to_box and zoom_at")
    elif "to_box" in el and el["to_box"] == el.get("from_box"):
        p.append("the zoom goes nowhere: from_box and to_box are the same")
    elif "zoom_t" in el and not el["t_in"] - 0.001 <= el["zoom_t"] <= el["t_in"] + seconds - ZOOM + 0.001:
        p.append("the zoom takes %g s and does not fit between %.2f and the scene's end" % (ZOOM, el["zoom_t"]))
    try:
        recording_boxes(el, (shape["width"], shape["height"]), frame)
    except SystemExit as e:
        p.append(str(e))
    return p


def clock_problems(scenes):
    """Why the clocks of a film's recordings do not tell the truth together. Two shots of one recording leave something
    out between them, and the viewer sees that only when both carry a clock that began at the same moment."""
    shots = {}
    for n, s in enumerate(scenes):
        for el in s["elements"]:
            if el["type"] == "recording":
                shots.setdefault(str(el["path"]), []).append((n, el.get("clock_from")))
    p = []
    for path, rows in shots.items():
        name = Path(path).name
        if len(rows) > 1:
            p += ["scene %d: %s is shown more than once, so every shot of it needs clock_from: a cut must show as a jump"
                  % (n, name) for n, c in rows if c is None]
        if len({float(c) for _, c in rows if c is not None}) > 1:
            p.append("%s has clocks that began at different seconds (%s): the time left out between its shots would not show"
                     % (name, ", ".join("scene %d: %g" % (n, c) for n, c in rows if c is not None)))
    return p


def _frame_before(src, seconds):
    """The time of the picture that is on screen at `seconds`: the last frame at or before it. A screen
    recorder writes no frame while nothing changes, so that can be long before."""
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=pts_time",
                          "-of", "csv=p=0", str(src)], capture_output=True, text=True, check=True).stdout
    times = [float(x.strip(",")) for x in out.split() if x.strip(",") not in ("", "N/A")]
    before = [t for t in times if t <= seconds + 0.0005]
    return max(before) if before else min(times)


def prepare_recording(el, scene, n):
    """Cut one recording into frames at the video's rate, already sped up, in the recording's own pixels:
    only the part the camera sees, so a zoom stays as sharp as the recording is."""
    import hashlib

    from ..shell import probe
    src = Path(el["path"])
    if not src.exists():
        raise SystemExit("recording %s does not exist (scene %d)" % (src, n))
    shape = probe(src)
    bad = recording_problems(el, el.get("t_out", scene["t1"]) - el["t_in"], shape)
    if bad:
        raise SystemExit("recording %s (scene %d): %s" % (src.name, n, "; ".join(bad)))
    boxes = recording_boxes(el, (shape["width"], shape["height"]))
    # Whole, even pixels, two to spare on each side for the resampling at the edges.
    x, y = (max(0, int(min(b[i] for b in boxes)) - 2) // 2 * 2 for i in (0, 1))
    w, h = (min(full - full % 2, int(math.ceil(max(b[i] for b in boxes))) + 3) // 2 * 2 - at
            for i, full, at in ((2, shape["width"], x), (3, shape["height"], y)))
    start, end, speed = float(el["start"]), float(el["end"]), float(el.get("speed", 1.0))
    st = src.stat()
    key = "|".join(str(v) for v in ("recording", src.resolve(), st.st_size, int(st.st_mtime), start, end, speed, FPS,
                                    x, y, w, h))
    folder = clip_cache() / hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]
    done = folder / "frames.txt"
    if not done.exists():
        folder.mkdir(parents=True, exist_ok=True)
        for old in folder.glob("*.jpg"):
            old.unlink()
        seen = _frame_before(src, start)
        cmd = ["ffmpeg", "-y", "-loglevel", "error", "-ss", "%.4f" % max(0.0, seen - 0.0005), "-i", str(src), "-an", "-vf",
               "crop=%d:%d:%d:%d,setpts=(PTS-%.4f/TB)/%.6f,fps=%d:start_time=0" % (w, h, x, y, start - seen, speed, FPS),
               "-frames:v", str(int(math.ceil((end - start) / speed * FPS - 0.001))), "-q:v", "2", str(folder / JPEGS)]
        print("  cutting recording %s, %.1f-%.1f s at %gx, into frames" % (src.name, start, end, speed), flush=True)
        if subprocess.run(budget.ffmpeg(cmd)).returncode != 0:
            raise SystemExit("ffmpeg could not cut recording %s into frames" % src)
        count = len(list(folder.glob("*.jpg")))
        if count == 0:
            raise SystemExit("recording %s gave no frames from %.2fs" % (src, start))
        done.write_text(str(count), encoding="utf-8")
    # The recorder wrote no frame after the last change: the last one is what the screen went on showing.
    el.update(clip_frames=str(folder), clip_count=int(done.read_text(encoding="utf-8")), boxes=[
        [b[0] - x, b[1] - y, b[2] - x, b[3] - y] for b in boxes])


def prepare_clips(scenes):
    """Cut every clip in the scene list into numbered frames at the video's size and rate, once.

    Run BEFORE any frame is drawn and before worker processes start, so no two workers ever cut
    the same clip. A frame is then read by number, so any worker can draw any frame - the split
    across processes stays exact. A clip shorter than its time on screen stops the build: a clip
    that froze or looped where the narration did not would look like a fault."""
    bad = clock_problems(scenes)
    if bad:
        raise SystemExit("; ".join(bad))
    for n, scene in enumerate(scenes):
        for el in scene["elements"]:
            if el["type"] == "recording":
                prepare_recording(el, scene, n)
            if el["type"] != "clip":
                continue
            src = Path(el["path"])
            if not src.exists():
                raise SystemExit("clip %s does not exist (scene %d)" % (src, n))
            need = _clip_seconds(el, scene)
            # Only what is on screen is cut, and a second more: a minute of stock footage under a
            # five-second line is not decoded whole.
            el["cut_frames"] = int(math.ceil(need * FPS)) + FPS
            fx, fy = _focus(el)
            folder = clip_dir(el)
            done = folder / "frames.txt"
            if not done.exists():
                folder.mkdir(parents=True, exist_ok=True)
                for old in folder.glob("*.jpg"):
                    old.unlink()
                speed = float(el.get("speed", 1.0))
                cmd = ["ffmpeg", "-y", "-loglevel", "error", "-ss", "%.3f" % el.get("clip_start", 0.0),
                       "-i", str(src), "-an",
                       "-vf", "setpts=PTS/%g,fps=%d,scale=%d:%d:force_original_aspect_ratio=increase:"
                              "flags=lanczos,crop=%d:%d:(iw-ow)*%g:(ih-oh)*%g" % (speed, FPS, W, H, W, H, fx, fy),
                       "-frames:v", str(el["cut_frames"]), "-q:v", "2", str(folder / "%05d.jpg")]
                print("  cutting clip %s into frames" % src.name, flush=True)
                if subprocess.run(budget.ffmpeg(cmd)).returncode != 0:
                    raise SystemExit("ffmpeg could not cut clip %s into frames" % src)
                count = len(list(folder.glob("*.jpg")))
                if count == 0:
                    raise SystemExit("clip %s gave no frames from %.2fs" % (src, el.get("clip_start", 0.0)))
                done.write_text(str(count), encoding="utf-8")
            count = int(done.read_text(encoding="utf-8"))
            if count < int(math.ceil(need * FPS)):
                raise SystemExit(
                    "clip %s gives %.2fs from %.2fs at speed %g, but scene %d keeps it on screen "
                    "for %.2fs - pick a longer clip, an earlier clip_start or a lower speed"
                    % (src.name, count / float(FPS), el.get("clip_start", 0.0),
                       el.get("speed", 1.0), n, need))
            el["clip_frames"] = str(folder)
            el["clip_count"] = count


class Canvas:
    def __init__(self, brand=None, captions=(), overlays=()):
        self.captions = list(captions)
        self.overlays = list(overlays)
        self.fonts = {}
        self.images = {}
        self.clip_last = {}
        self.bases = {name: self._background(p) for name, p in THEMES.items()}

    def font(self, size, kind="head"):
        key = (size, kind)
        if key not in self.fonts:
            path = FONT_DIR / FONT_FILES[kind]
            if not path.exists():
                raise SystemExit("font %s is missing from the package (%s) - reinstall ccvideo"
                                 % (FONT_FILES[kind], path))
            self.fonts[key] = ImageFont.truetype(path, size)
        return self.fonts[key]

    def _background(self, p):
        img = Image.new("RGB", (W, H), p["bg"])
        d = ImageDraw.Draw(img)
        for x in range(0, W, 48):
            for y in range(0, H, 48):
                d.point((x, y), fill=p["dot"])
                d.point((x + 1, y), fill=p["dot"])
        for (cx, cy, sx, sy) in ((36, 36, 1, 1), (W - 36, 36, -1, 1),
                                 (36, H - 36, 1, -1), (W - 36, H - 36, -1, -1)):
            d.line([(cx, cy), (cx + 26 * sx, cy)], fill=p["rule"], width=2)
            d.line([(cx, cy), (cx, cy + 26 * sy)], fill=p["rule"], width=2)
        return img

    # ------------------------------------------------------------------ helpers

    def c(self, p, name, a=1.0):
        if isinstance(name, list):      # an RGB colour read back from a JSON scene list
            name = tuple(name)
        return _mix(p["bg"], p.get(name, name if isinstance(name, tuple) else p["text"]), a)

    def icon(self, d, kind, cx, cy, s, colour, bg):
        r = s / 2
        if kind == "check":
            d.line([(cx - r * .6, cy), (cx - r * .15, cy + r * .45), (cx + r * .65, cy - r * .5)], fill=colour, width=int(s / 7))
        elif kind == "cross":
            d.line([(cx - r * .5, cy - r * .5), (cx + r * .5, cy + r * .5)], fill=colour, width=int(s / 7))
            d.line([(cx - r * .5, cy + r * .5), (cx + r * .5, cy - r * .5)], fill=colour, width=int(s / 7))
        elif kind == "dot":
            d.ellipse((cx - r * .5, cy - r * .5, cx + r * .5, cy + r * .5), fill=colour)
        elif kind == "tri":
            d.polygon([(cx, cy - r * .55), (cx + r * .55, cy + r * .45), (cx - r * .55, cy + r * .45)], fill=colour)
        elif kind == "square":
            d.rectangle((cx - r * .45, cy - r * .45, cx + r * .45, cy + r * .45), fill=colour)
        elif kind == "mail":
            d.rectangle((cx - r * .7, cy - r * .45, cx + r * .7, cy + r * .45), outline=colour, width=int(s / 12))
            d.line([(cx - r * .7, cy - r * .45), (cx, cy + r * .1), (cx + r * .7, cy - r * .45)], fill=colour, width=int(s / 12))
        elif kind == "code":
            w = int(s / 10)
            d.line([(cx - r * .25, cy - r * .5), (cx - r * .7, cy), (cx - r * .25, cy + r * .5)], fill=colour, width=w)
            d.line([(cx + r * .25, cy - r * .5), (cx + r * .7, cy), (cx + r * .25, cy + r * .5)], fill=colour, width=w)
        elif kind == "chat":
            d.rounded_rectangle((cx - r * .7, cy - r * .5, cx + r * .7, cy + r * .3), radius=int(r * .2), outline=colour, width=int(s / 12))
            d.polygon([(cx - r * .35, cy + r * .28), (cx - r * .5, cy + r * .65), (cx - r * .05, cy + r * .28)], fill=colour)
        elif kind == "question":
            f = self.font(int(s * .8), "head")
            tw = d.textlength("?", font=f)
            d.text((cx - tw / 2, cy - s * .52), "?", font=f, fill=colour)

    def cover(self, path, w, h, focus_y=0.3):
        """The photograph cropped to fill w x h, keeping the point `focus_y` down the picture
        in frame - faces sit in the upper third of a portrait."""
        key = (path, int(w), int(h), focus_y)
        if key not in self.images:
            src = Image.open(path).convert("RGB")
            scale = max(w / src.width, h / src.height)
            src = src.resize((max(int(w), int(src.width * scale + 0.5)),
                              max(int(h), int(src.height * scale + 0.5))), Image.LANCZOS)
            ox = (src.width - w) / 2
            oy = min(max(0.0, src.height * focus_y - h / 2), src.height - h)
            self.images[key] = src.crop((int(ox), int(oy), int(ox) + int(w), int(oy) + int(h)))
        return self.images[key]

    def paste(self, img, picture, x, y, alpha, radius=0):
        """Put a picture on the frame at (x, y), faded by alpha, optionally with round corners."""
        mask = Image.new("L", picture.size, 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, picture.width - 1, picture.height - 1),
                                               radius=radius, fill=int(255 * max(0.0, min(1.0, alpha))))
        img.paste(picture, (int(x), int(y)), mask)

    @staticmethod
    def credit(path):
        """'Photo: author, license' from the credit file ccvideo photo fetch wrote, or None."""
        meta = Path(str(path) + ".json")
        if not meta.exists():
            return None
        import json as _json
        info = _json.loads(meta.read_text(encoding="utf-8"))
        author = info.get("author", "unknown")
        if len(author) > 44:
            author = author[:41] + "..."
        text = "Photo: %s, %s" % (author, info.get("license", ""))
        return text.encode("ascii", "replace").decode()

    def dashed_line(self, d, a, b, colour, width=3, dash=14, gap=10, offset=0.0):
        (ax, ay), (bx, by) = a, b
        length = math.hypot(bx - ax, by - ay)
        if length < 1:
            return
        step = dash + gap
        pos = -(offset % step)
        while pos < length:
            s, e = max(0.0, pos), min(length, pos + dash)
            if e > s:
                d.line([(ax + (bx - ax) * s / length, ay + (by - ay) * s / length),
                        (ax + (bx - ax) * e / length, ay + (by - ay) * e / length)], fill=colour, width=width)
            pos += step

    def dashed_rect(self, d, box, colour, t=0.0):
        x0, y0, x1, y1 = box
        crawl = t * 30
        for a, b in (((x0, y0), (x1, y0)), ((x1, y0), (x1, y1)), ((x1, y1), (x0, y1)), ((x0, y1), (x0, y0))):
            self.dashed_line(d, a, b, colour, width=2, dash=12, gap=8, offset=crawl)

    # ------------------------------------------------------------------ elements

    def text(self, img, d, p, el, t, alpha):
        size = el.get("size", 90)
        f = self.font(size, el.get("font", "head"))
        parts = el.get("parts") or [{"text": el["text"], "colour": el.get("colour", "text"), "t_in": el["t_in"]}]
        x, y = el["x"], el["y"]
        max_w = el.get("wrap", W - x - 140)
        line_h = int(size * 1.12)
        cx, cy = x, y
        per_char = el.get("per_char", 0.028)
        for part in parts:
            if t < part["t_in"]:
                break
            k = ease((t - part["t_in"]) / 0.3)
            shown = int((t - part["t_in"]) / per_char) if el.get("mode", "type") == "type" else 10 ** 6
            colour = self.c(p, part.get("colour", "text"), alpha)
            used = 0
            lines, seg_x = [], cx
            for i, word in enumerate(part["text"].split(" ")):
                token = word + (" " if i < len(part["text"].split(" ")) - 1 else "")
                if used >= shown:
                    break
                visible = token[:max(0, shown - used)]
                used += len(token)
                if cx + d.textlength(token, font=f) > x + max_w and cx > x:
                    lines.append((seg_x, cx, cy))
                    cx, cy = x, cy + line_h
                    seg_x = x
                d.text((cx, cy + (1 - k) * 22), visible, font=f, fill=colour,
                       stroke_width=int(el.get("stroke", 0)), stroke_fill=(8, 10, 14))
                cx += d.textlength(visible, font=f)
            if part.get("mark") == "underline" and t >= part["t_in"] + 0.25:
                m = ease((t - part["t_in"] - 0.25) / 0.4)
                for x0, x1, ly in lines + [(seg_x, cx, cy)]:
                    if x1 - x0 < 2:
                        continue
                    uy = ly + size * 1.05
                    d.rectangle((x0, uy, x0 + (x1 - x0) * m, uy + max(5, size // 14)),
                                fill=self.c(p, "warm", alpha))
        if el.get("cursor") and t >= el["t_in"] and int(t * 2.4) % 2 == 0:
            d.rectangle((cx + 8, cy + size * 0.18, cx + 8 + size * 0.09, cy + size * 1.02),
                        fill=self.c(p, "accent", alpha))

    def box(self, img, d, p, el, t, alpha):
        raw = (t - el["t_in"]) / ENTER
        if raw <= 0:
            return
        k = back(raw)
        a = alpha * min(1.0, raw * 1.6)
        x, y, w, h = el["x"], el["y"], el["w"], el["h"]
        grow = 0.82 + 0.18 * k
        cx, cy = x + w / 2, y + h / 2
        x0, y0, x1, y1 = cx - w * grow / 2, cy - h * grow / 2, cx + w * grow / 2, cy + h * grow / 2
        style = el.get("style", "solid")
        if "lit_t" in el and t >= el["lit_t"]:
            style = el.get("lit_style", "accent")
            if style == "colour" and "lit_fill" in el:
                el = dict(el, fill=el["lit_fill"])
        radius = el.get("radius", 10)
        text_colour = "card_text"
        if style == "dashed":
            self.dashed_rect(d, (x0, y0, x1, y1), self.c(p, "muted", a), t)
            text_colour = "muted"
        elif style == "accent":
            d.rounded_rectangle((x0, y0, x1, y1), radius=radius, fill=self.c(p, "accent_fill", a),
                                outline=self.c(p, "accent", a), width=3)
            text_colour = (255, 255, 255)
        elif style == "warm":
            d.rounded_rectangle((x0, y0, x1, y1), radius=radius, fill=self.c(p, "warm", a))
            text_colour = (14, 16, 20)
        elif style == "ring":
            # Outline only, in the warm marker colour: points at part of a real screenshot
            # without covering it.
            d.rounded_rectangle((x0, y0, x1, y1), radius=radius, outline=self.c(p, "warm", a),
                                width=el.get("width", 6))
        elif style == "colour":
            # A box in a colour the narration names - "blue means working, red means it needs
            # you" - which no theme colour can stand in for. `fill`, optional `outline` and
            # `text_colour` are RGB lists.
            fill = tuple(el["fill"])
            d.rounded_rectangle((x0, y0, x1, y1), radius=radius, fill=_mix(p["bg"], fill, a),
                                outline=_mix(p["bg"], tuple(el.get("outline", fill)), a), width=3)
            text_colour = tuple(el.get("text_colour", (255, 255, 255)))
        else:
            d.rounded_rectangle((x0, y0, x1, y1), radius=radius, fill=self.c(p, "panel", a),
                                outline=self.c(p, "rule", a), width=2)
        if el.get("marker"):
            d.rectangle((x1 - 16, y0 - 8, x1 - 2, y0 + 6), fill=self.c(p, "warm", a))
        tx = x0 + 28
        icon = el.get("icon")
        if icon:
            s = min(h * 0.55, 56)
            ib = (tx, cy - s / 2, tx + s, cy + s / 2)
            chip = style in ("accent", "warm", "colour")
            # The chip and its mark fade with the box: drawn at full strength, they stayed bright
            # while the label faded out and flashed as floating ticks at every scene change.
            d.rounded_rectangle(ib, radius=6, fill=_mix(p["bg"], (255, 255, 255), a) if not chip else self.c(p, "bg", a * .25))
            self.icon(d, icon, tx + s / 2, cy, s * 0.9,
                      _mix(p["bg"], (14, 16, 20), a) if not chip else _mix(p["bg"], (255, 255, 255), a), p["bg"])
            tx += s + 20
        label = el.get("text")
        if label:
            size = el.get("size", 40)
            f = self.font(size, el.get("font", "label"))
            tw = d.textlength(label, font=f)
            if el.get("align", "left" if icon else "center") == "center":
                tx = cx - tw / 2
            colour = text_colour if isinstance(text_colour, tuple) else self.c(p, text_colour, a)
            if isinstance(text_colour, tuple):
                colour = _mix(p["bg"], text_colour, a)
            d.text((tx, cy - size * 0.66), label, font=f, fill=colour)
        if el.get("spinner") and t >= el["t_in"]:
            r = min(w, h) * 0.13
            sx, sy = x1 - r * 2.2, cy
            start = (t * 360 * 1.1) % 360
            d.arc((sx - r, sy - r, sx + r, sy + r), start, start + 270, fill=(255, 255, 255), width=6)

    def flow(self, img, d, p, el, t, alpha):
        """A connector that draws on, then keeps crawling - dashes moving and a dot riding it."""
        k = progress(t, el["t_in"], el.get("length", 0.45))
        if k <= 0:
            return
        (ax, ay), (bx, by) = el["from"], el["to"]
        ex, ey = ax + (bx - ax) * k, ay + (by - ay) * k
        colour = self.c(p, "accent", alpha)
        self.dashed_line(d, (ax, ay), (ex, ey), colour, width=4, dash=16, gap=10, offset=-(t - el["t_in"]) * 60)
        if k >= 1:
            ang = math.atan2(by - ay, bx - ax)
            for side in (0.55, -0.55):
                d.line([(bx, by), (bx - 24 * math.cos(ang + side), by - 24 * math.sin(ang + side))], fill=colour, width=5)
            m = ((t - el["t_in"]) * 0.9) % 1.0
            dx, dy = ax + (bx - ax) * m, ay + (by - ay) * m
            d.ellipse((dx - 8, dy - 8, dx + 8, dy + 8), fill=self.c(p, "warm", alpha))

    def bars(self, img, d, p, el, t, alpha):
        size = el.get("size", 44)
        f = self.font(size, "label")
        fm = self.font(size, "mono")
        x, y = el["x"], el["y"]
        full = el.get("w", 560)
        for i, item in enumerate(el["items"]):
            k = progress(t, item["t_in"], 0.8)
            if k <= 0:
                continue
            a = alpha * min(1.0, k * 2)
            yy = y + i * 88
            d.text((x, yy), item["label"], font=f, fill=self.c(p, "text", a))
            bx = x + el.get("label_w", 200)
            d.rounded_rectangle((bx, yy + 10, bx + full, yy + 52), radius=8, fill=self.c(p, "panel", a))
            colour = "accent" if i == 0 else "rule"
            d.rounded_rectangle((bx, yy + 10, bx + max(16, full * item["value"] * k), yy + 52), radius=8,
                                fill=self.c(p, colour, a))
            d.text((bx + full + 24, yy), "%d%%" % round(item["value"] * 100 * k), font=fm, fill=self.c(p, "muted", a))

    def counter(self, img, d, p, el, t, alpha):
        if t < el["t_in"]:
            return
        k = ease((t - el["t_in"]) / el.get("length", 1.6))
        value = el["from"] + (el["to"] - el["from"]) * k
        f = self.font(el.get("size", 200), el.get("font", "head"))
        text = el.get("format", "%d") % value
        d.text((el["x"], el["y"]), text, font=f, fill=self.c(p, el.get("colour", "accent"), alpha))
        if el.get("suffix"):
            d.text((el["x"] + d.textlength(text, font=f) + 20, el["y"] + el.get("size", 200) * 0.52),
                   el["suffix"], font=self.font(int(el.get("size", 200) * 0.3), "head"), fill=self.c(p, "text", alpha))

    def ruler(self, img, d, p, el, t, alpha):
        k = progress(t, el["t_in"], 0.7)
        if k <= 0:
            return
        x0, x1, y = el["x0"], el["x1"], el["y"]
        a = alpha * k
        rule = self.c(p, "rule", a)
        d.line([(x0, y), (x0 + (x1 - x0) * k, y)], fill=rule, width=3)
        lo, hi = el["from_year"], el["to_year"]
        f = self.font(30, "mono")
        for year in range(lo, hi + 1):
            px = x0 + (x1 - x0) * (year - lo) / float(hi - lo)
            if px > x0 + (x1 - x0) * k:
                break
            big = year % el.get("step", 10) == 0
            d.line([(px, y - (14 if big else 6)), (px, y + (14 if big else 6))], fill=rule, width=3 if big else 1)
            if big:
                d.text((px - 36, y + 26), str(year), font=f, fill=self.c(p, "muted", a))
        if "move_t" in el:
            m = ease((t - el["move_t"]) / el.get("move_length", 2.0)) if t >= el["move_t"] else 0.0
            a0 = (el.get("mark_from", lo) - lo) / float(hi - lo)
            a1 = (el.get("mark_to", hi) - lo) / float(hi - lo)
            px0 = x0 + (x1 - x0) * a0
            px = px0 + (x1 - x0) * (a1 - a0) * m
            d.rectangle((px0, y - 5, px, y + 5), fill=self.c(p, "accent", a))
            d.ellipse((px0 - 11, y - 11, px0 + 11, y + 11), fill=self.c(p, "accent", a))
            d.ellipse((px - 13, y - 13, px + 13, y + 13), fill=self.c(p, "warm", a))

    def stack(self, img, d, p, el, t, alpha):
        x, y = el["x"], el["y"]
        w, h, gap = el.get("w", 420), el.get("h", 70), 14
        fm = self.font(30, "mono")
        for i, item in enumerate(el["items"]):
            raw = (t - item["t_in"]) / 0.45
            if raw <= 0:
                continue
            k = back(raw)
            a = alpha * min(1.0, raw * 2)
            top = y - (i + 1) * (h + gap) - (1 - k) * 140
            lit = "lit_t" in el and t >= el["lit_t"] + i * 0.14
            d.rounded_rectangle((x, top, x + w, top + h), radius=8,
                                fill=self.c(p, "accent_fill" if lit else "panel", a),
                                outline=self.c(p, "accent" if lit else "rule", a), width=2)
            d.text((x + 22, top + h / 2 - 20), "%02d" % (i + 1), font=fm,
                   fill=self.c(p, "text" if lit else "muted", a))
            if item.get("label"):
                fl = self.font(el.get("size", 36), "label")
                d.text((x + 90, top + h / 2 - el.get("size", 36) * 0.66), item["label"], font=fl,
                       fill=self.c(p, "card_text", a))
            else:
                d.rectangle((x + 90, top + h / 2 - 5, x + 90 + (w - 130) * (0.35 + 0.1 * (i % 4)), top + h / 2 + 5),
                            fill=self.c(p, "rule" if not lit else "text", a))

    def strike(self, img, d, p, el, t, alpha):
        k = progress(t, el["t_in"], 0.35)
        if k <= 0:
            return
        x, y, w = el["x"], el["y"], el["w"]
        d.line([(x, y + 4), (x + w * k, y - 8 * k)], fill=self.c(p, "warm", alpha), width=8)

    def chat(self, img, d, p, el, t, alpha):
        """A chat window that types its message out while the speaker talks."""
        k = progress(t, el["t_in"], 0.4)
        if k <= 0:
            return
        a = alpha * k
        x, y, w, h = el["x"], el["y"] + (1 - k) * 40, el["w"], el["h"]
        d.rounded_rectangle((x, y, x + w, y + h), radius=14, fill=self.c(p, "panel", a), outline=self.c(p, "rule", a), width=2)
        d.rectangle((x + 2, y + 2, x + w - 2, y + 54), fill=self.c(p, "bg", a * 0.6))
        for i, col in enumerate(("warm", "accent", "muted")):
            d.ellipse((x + 24 + i * 30, y + 18, x + 42 + i * 30, y + 36), fill=self.c(p, col, a))
        f = self.font(el.get("size", 40), "label")
        msg = el["message"]
        shown = msg[:max(0, int((t - el["t_in"] - 0.3) / el.get("per_char", 0.06)))]
        d.text((x + 34, y + 90), shown, font=f, fill=self.c(p, "text", a))
        if int(t * 2.4) % 2 == 0:
            cx = x + 34 + d.textlength(shown, font=f) + 6
            d.rectangle((cx, y + 94, cx + 5, y + 94 + el.get("size", 40)), fill=self.c(p, "accent", a))
        d.rounded_rectangle((x + w - 150, y + h - 74, x + w - 28, y + h - 24), radius=8, fill=self.c(p, "accent_fill", a))
        d.text((x + w - 128, y + h - 70), "Send", font=self.font(30, "label"), fill=_mix(p["bg"], (255, 255, 255), a))

    def person(self, img, d, p, el, t, alpha):
        """A real person, named - never a made-up face. Initials tile, name, one line of who."""
        raw = (t - el["t_in"]) / 0.45
        if raw <= 0:
            return
        k = back(raw)
        a = alpha * min(1.0, raw * 1.8)
        x, y = el["x"], el["y"] + (1 - k) * 60
        w, h = el.get("w", 760), el.get("h", 220)
        d.rounded_rectangle((x, y, x + w, y + h), radius=12, fill=self.c(p, "panel", a),
                            outline=self.c(p, "rule", a), width=2)
        tile = h - 40
        if el.get("photo"):
            face = self.cover(el["photo"], tile, tile, el.get("focus_y", 0.28))
            self.paste(img, face, x + 20, y + 20, a, radius=10)
        else:
            d.rounded_rectangle((x + 20, y + 20, x + 20 + tile, y + 20 + tile), radius=10,
                                fill=self.c(p, el.get("tile", "accent_fill"), a))
            initials = "".join(w_[0] for w_ in el["name"].replace("-", " ").split()[:2]).upper()
            fi = self.font(int(tile * 0.42), "head")
            tw = d.textlength(initials, font=fi)
            d.text((x + 20 + (tile - tw) / 2, y + 20 + tile * 0.2), initials, font=fi,
                   fill=_mix(p["bg"], (255, 255, 255), a))
        tx = x + tile + 50
        d.text((tx, y + 34), el["name"], font=self.font(el.get("size", 58), "head"), fill=self.c(p, "card_text", a))
        if el.get("detail"):
            d.text((tx, y + 34 + el.get("size", 58) * 1.25), el["detail"], font=self.font(32, "mono"),
                   fill=self.c(p, "muted", a))
        d.rectangle((x + w - 18, y - 8, x + w - 2, y + 8), fill=self.c(p, "warm", a))

    def photo(self, img, d, p, el, t, alpha):
        """A real photograph in a frame, pushing in slowly, credited underneath. For portraits,
        documents and small archive pictures a full-screen backdrop would blow up or crop."""
        raw = (t - el["t_in"]) / 0.5
        if raw <= 0:
            return
        k = back(raw)
        a = alpha * min(1.0, raw * 1.6)
        x, y, w, h = el["x"], el["y"] + (1 - k) * 50, el["w"], el["h"]
        pad = 10
        d.rounded_rectangle((x - pad, y - pad, x + w + pad, y + h + pad), radius=14,
                            fill=self.c(p, "panel", a), outline=self.c(p, "rule", a), width=2)
        zoom = 1.0 + el.get("zoom", 0.06) * min(1.0, max(0.0, t - el["t_in"]) / 12.0)
        big = self.cover(el["path"], int(w * zoom), int(h * zoom), el.get("focus_y", 0.35))
        ox, oy = (big.width - w) // 2, int((big.height - h) * el.get("focus_y", 0.35))
        self.paste(img, big.crop((ox, oy, ox + int(w), oy + int(h))), x, y, a, radius=8)
        d = ImageDraw.Draw(img)
        label = el.get("caption")
        if label:
            f = self.font(30, "mono")
            tw = d.textlength(label, font=f)
            d.rectangle((x + 16, y + h - 58, x + 16 + tw + 28, y + h - 14), fill=_mix(p["bg"], (10, 12, 16), a))
            d.text((x + 30, y + h - 54), label, font=f, fill=_mix(p["bg"], (236, 240, 242), a))
        credit = self.credit(el["path"])
        if credit:
            d.text((x, y + h + pad + 8), credit, font=self.font(20, "mono"), fill=self.c(p, "muted", a))

    def paper(self, img, d, p, el, t, alpha):
        """A page: a paper, a book, a headline. The title types on and the body lines draw in."""
        raw = (t - el["t_in"]) / 0.5
        if raw <= 0:
            return
        k = ease(raw)
        a = alpha * min(1.0, raw * 1.8)
        x, y, w, h = el["x"], el["y"] + (1 - k) * 50, el.get("w", 620), el.get("h", 780)
        paper_col = _mix(p["bg"], (238, 234, 222), a)
        ink = _mix(paper_col, (20, 20, 24), 1.0)
        d.rectangle((x + 14, y + 14, x + w + 14, y + h + 14), fill=_mix(p["bg"], (0, 0, 0), a * 0.6))
        d.rectangle((x, y, x + w, y + h), fill=paper_col)
        if el.get("kicker"):
            d.text((x + 40, y + 36), el["kicker"], font=self.font(26, "mono"), fill=_mix(paper_col, (110, 110, 110), 1.0))
        f = self.font(el.get("size", 44), "head")
        words = el["title"].split(" ")
        shown = int((t - el["t_in"]) / 0.03)
        line, lines = "", []
        for word in words:
            trial = (line + " " + word).strip()
            if d.textlength(trial, font=f) > w - 80 and line:
                lines.append(line)
                line = word
            else:
                line = trial
        lines.append(line)
        yy, used = y + 90, 0
        for ln in lines:
            vis = ln[:max(0, shown - used)]
            used += len(ln) + 1
            d.text((x + 40, yy), vis, font=f, fill=ink)
            yy += el.get("size", 44) * 1.2
        yy += 30
        n = int((h - (yy - y) - 40) / 34)
        for i in range(max(0, n)):
            m = ease((t - el["t_in"] - 0.6 - i * 0.05) / 0.4)
            if m <= 0:
                break
            ln_w = (w - 80) * (0.55 + 0.4 * ((i * 37) % 10) / 10.0) * m
            d.rectangle((x + 40, yy + i * 34, x + 40 + ln_w, yy + i * 34 + 10), fill=_mix(paper_col, (160, 158, 150), 1.0))
        if el.get("stamp_t") is not None and t >= el["stamp_t"]:
            m = back((t - el["stamp_t"]) / 0.35)
            f2 = self.font(int(46 * max(0.3, m)), "head")
            label = el.get("stamp", "")
            sw = d.textlength(label, font=f2)
            sx, sy = x + w - sw - 50, y + h - 120
            d.rectangle((sx - 16, sy - 8, sx + sw + 16, sy + 64), outline=self.c(p, "warm", alpha), width=5)
            d.text((sx, sy), label, font=f2, fill=self.c(p, "warm", alpha))

    def image(self, img, d, p, el, t, alpha, scene):
        path = el["path"]
        if path not in self.images:
            src = Image.open(path).convert("RGB")
            scale = max(W / src.width, H / src.height) * 1.02
            src = src.resize((int(src.width * scale), int(src.height * scale)), Image.LANCZOS)
            vig = Image.new("L", src.size, 0)
            vd = ImageDraw.Draw(vig)
            vd.ellipse((-src.width * .15, -src.height * .25, src.width * 1.15, src.height * 1.25), fill=255)
            vig = vig.filter(ImageFilter.GaussianBlur(160))
            src = Image.composite(src, Image.new("RGB", src.size, (0, 0, 0)), vig)
            self.images[path] = src
        src = self.images[path]
        k = progress(t, el["t_in"], 0.9)
        if k <= 0:
            return
        span = max(0.1, scene["t1"] - el["t_in"])
        z = 1.0 + el.get("zoom", 0.1) * min(1.0, (t - el["t_in"]) / span)
        cw, ch = W / z, H / z
        ox = (src.width - cw) * el.get("pan_x", 0.5)
        oy = (src.height - ch) * el.get("pan_y", 0.5)
        frame = src.crop((int(ox), int(oy), int(ox + cw), int(oy + ch))).resize((W, H), Image.BILINEAR)
        # `dim` darkens a bright photograph further, for type that must read over a white facade.
        frame = Image.fromarray((np.asarray(frame, dtype=np.float32) * _scrim() * el.get("dim", 1.0))
                                .astype(np.uint8))
        img.paste(Image.blend(img, frame, alpha * k))
        if el.get("caption") and t >= el.get("caption_t", el["t_in"] + 0.8):
            kc = progress(t, el.get("caption_t", el["t_in"] + 0.8), 0.4)
            f = self.font(34, "mono")
            tw = d.textlength(el["caption"], font=f)
            y0, x1 = H - 110, W - 90
            x0 = x1 - tw - 52
            d.rectangle((x1 - 12, y0, x1, y0 + 52), fill=_mix((0, 0, 0), p["warm"], alpha * kc))
            d.rectangle((x1 - 20 - (tw + 32) * kc, y0, x1 - 20, y0 + 52), fill=_mix((0, 0, 0), (10, 12, 16), alpha * kc))
            if kc > 0.9:
                d.text((x0, y0 + 6), el["caption"], font=f, fill=(236, 240, 242))
        credit = self.credit(path)
        if credit and t >= el["t_in"] + 0.8:
            f = self.font(20, "mono")
            tw = d.textlength(credit, font=f)
            d.text((W - 90 - tw, H - 52), credit, font=f, fill=_mix((0, 0, 0), (200, 206, 210), alpha))

    def clip_frame(self, el, t):
        """The clip's own frame for narration time t, as an image at the video's size."""
        if "clip_frames" not in el:
            raise SystemExit("clip %s was not prepared - call prepare_clips(scenes) first" % el["path"])
        n = min(el["clip_count"] - 1, max(0, int((t - el["t_in"]) * FPS)))
        last = self.clip_last.get(el["clip_frames"])
        if last and last[0] == n:
            return last[1]
        frame = Image.open(Path(el["clip_frames"]) / ("%05d.jpg" % (n + 1))).convert("RGB")
        self.clip_last[el["clip_frames"]] = (n, frame)
        return frame

    def clip(self, img, d, p, el, t, alpha, scene=None):
        """Stock footage, moving. Full screen behind the words by default (darkened where the
        words sit, like an image backdrop); with x, y, w, h it plays in a frame like a photo."""
        # `enter` 0 is a hard cut: a film's first frame is its picture, never black.
        enter = el.get("enter", CLIP_ENTER)
        k = progress(t, el["t_in"], enter) if enter else float(t >= el["t_in"])
        if k <= 0:
            return
        src = self.clip_frame(el, t)
        if "w" in el:
            raw = (t - el["t_in"]) / 0.5
            kk = back(raw)
            a = alpha * min(1.0, raw * 1.6)
            x, y, w, h = el["x"], el["y"] + (1 - kk) * 50, int(el["w"]), int(el["h"])
            pad = 10
            d.rounded_rectangle((x - pad, y - pad, x + w + pad, y + h + pad), radius=14,
                                fill=self.c(p, "panel", a), outline=self.c(p, "rule", a), width=2)
            scale = max(w / W, h / H)
            big = src.resize((max(w, int(W * scale + 0.5)), max(h, int(H * scale + 0.5))), Image.BILINEAR)
            ox = (big.width - w) // 2
            oy = int((big.height - h) * el.get("focus_y", 0.5))
            pic = big.crop((ox, oy, ox + w, oy + h))
            if el.get("dim", 1.0) != 1.0:
                pic = Image.fromarray((np.asarray(pic, dtype=np.float32) * el["dim"]).astype(np.uint8))
            self.paste(img, pic, x, y, a, radius=8)
            d = ImageDraw.Draw(img)
            label = el.get("caption")
            if label:
                f = self.font(30, "mono")
                tw = d.textlength(label, font=f)
                d.rectangle((x + 16, y + h - 58, x + 16 + tw + 28, y + h - 14), fill=_mix(p["bg"], (10, 12, 16), a))
                d.text((x + 30, y + h - 54), label, font=f, fill=_mix(p["bg"], (236, 240, 242), a))
            return
        span = max(0.1, scene["t1"] - el["t_in"])
        # `scale` frames the footage tighter from the first frame; with pan_x / pan_y it moves the
        # subject to one side so the words beside it do not land on a face.
        z = el.get("scale", 1.0) + el.get("zoom", 0.04) * min(1.0, (t - el["t_in"]) / span)
        if z > 1.001:
            cw, ch = W / z, H / z
            ox = (W - cw) * el.get("pan_x", 0.5)
            oy = (H - ch) * el.get("pan_y", 0.5)
            src = src.crop((int(ox), int(oy), int(ox + cw), int(oy + ch))).resize((W, H), Image.BILINEAR)
        arr = np.asarray(src, dtype=np.float32) * el.get("dim", 1.0)
        if el.get("scrim", True):
            arr = arr * _scrim()
        img.paste(Image.blend(img, Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8)), alpha * k))

    def screen(self, img, d, p, el, t, alpha, scene=None):
        """A real screen, full frame, seen through a camera that glides from the region `from_box` to
        `to_box` ([x, y, width] in the picture's own pixels; the height follows the frame's shape).
        Drawn as motion.py draws every move, from a fractional box, so it never shakes. The words of
        a screen are what the viewer came to read: it is never darkened."""
        enter = el.get("enter", CLIP_ENTER)
        k = progress(t, el["t_in"], enter) if enter else float(t >= el["t_in"])
        if k <= 0:
            return
        src = self.marked(el, t)
        a, b = (screen_box(src.size, el.get(key), el["path"]) for key in ("from_box", "to_box"))
        span = max(0.1, el.get("t_out", scene["t1"]) - el["t_in"])
        m = ease_move((t - el["t_in"]) / span)
        box = tuple(a[i] + (b[i] - a[i]) * m for i in range(4))
        img.paste(Image.blend(img, src.resize((W, H), Image.BICUBIC, box=box), alpha * k))

    def marked(self, el, t):
        """The picture of a screen with its marks drawn on it as far as they have got at `t`, like a marker pen
        over a quote. They are drawn on the picture itself, before the camera, so they move with the page."""
        if el["path"] not in self.images:
            self.images[el["path"]] = Image.open(el["path"]).convert("RGB")
        src = self.images[el["path"]]
        done = tuple((tuple(m["box"]), int(round(m["box"][2] * ease((t - m["t_in"]) / MARK_SECONDS))))
                     for m in el.get("marks", []) if t > m["t_in"])
        if not any(w for _, w in done):
            return src
        last = self.clip_last.get(("marked", el["path"]))
        if last and last[0] == done:
            return last[1]
        out = src.copy()
        for (x, y, _, h), w in done:
            if w <= 0:
                continue
            part = src.crop((int(x), int(y), int(x) + w, int(y + h)))
            arr = np.asarray(part, dtype=np.float32)
            # On a pale page the marker takes the blue out of the white; on a dark one it lays light on the black.
            arr = arr * (np.array(MARKER) / 255.0) if np.median(arr) > 110 else 255 - (255 - arr) * (
                1 - np.array(MARKER) * 0.45 / 255.0)
            out.paste(Image.fromarray(arr.astype(np.uint8)), (int(x), int(y)))
        self.clip_last[("marked", el["path"])] = (done, out)
        return out

    def recording(self, img, d, p, el, t, alpha, scene=None):
        """A screen recording, as it happened or sped up, seen through a camera that holds still and may zoom
        once, on a word; or two regions of it, one above the other. It cuts in and out: a computer does not fade."""
        n = min(el["clip_count"] - 1, max(0, int((t - el["t_in"]) * FPS + 0.001)))
        a, b = el["boxes"]
        if "stack" in el:
            views, boxes = stack_views(el["path"]), (tuple(a), tuple(b))
            img.paste((8, 10, 14), (0, 0, W, H))
        else:
            m = ease_move((t - el["zoom_t"]) / ZOOM) if "zoom_t" in el else 0.0
            views, boxes = [(0, 0, W, H)], (tuple(a[i] + (b[i] - a[i]) * m for i in range(4)),)
        key = ("recording", el["clip_frames"], len(views))
        last = self.clip_last.get(key)
        if not last or last[0] != (n, boxes):
            src = Image.open(Path(el["clip_frames"]) / (JPEGS % (n + 1))).convert("RGB")
            last = ((n, boxes), [src.resize(v[2:], Image.BICUBIC, box=(
                max(0.0, r[0]), max(0.0, r[1]), min(float(src.width), r[2]), min(float(src.height), r[3])))
                for v, r in zip(views, boxes)])
            self.clip_last[key] = last
        for v, part in zip(views, last[1]):
            img.paste(part, v[:2])

    def table(self, img, d, p, el, t, alpha):
        """A plain table, each row arriving on its own word, the place of the others kept free."""
        size, cols, head_h, row_h = table_layout(el, self.font)
        x, y, w, h = TABLE_UPRIGHT if H > W else TABLE_WIDE
        x += (w - sum(cols)) / 2
        y += (h - head_h - row_h * len(el["items"])) / 2
        f, fh = self.font(size, "label"), self.font(int(size * 0.72), "label")
        cx = x
        for text, cw in zip(el["head"], cols):
            d.text((cx, y), text, font=fh, fill=self.c(p, "accent", alpha))
            cx += cw
        d.line([(x, y + head_h - size * 0.35), (x + sum(cols), y + head_h - size * 0.35)], fill=self.c(p, "muted", alpha), width=3)
        for n, row in enumerate(el["items"]):
            k = progress(t, row["t_in"], 0.4)
            if k <= 0:
                continue
            top, cx = y + head_h + n * row_h + (1 - k) * 18, x
            for i, (text, cw) in enumerate(zip(row["cells"], cols)):
                d.text((cx, top), text, font=f, fill=self.c(p, "text" if i == 0 else (205, 212, 218), alpha * k))
                cx += cw
            if n + 1 < len(el["items"]):
                d.line([(x, top + row_h - size * 0.35), (x + sum(cols), top + row_h - size * 0.35)], fill=self.c(p, "rule", alpha * k), width=2)

    def plate(self, img, box, radius=14):
        mask = Image.new("L", img.size, 0)
        ImageDraw.Draw(mask).rounded_rectangle(box, radius=radius, fill=PLATE)
        img.paste((8, 10, 14), (0, 0), mask)

    def tag(self, img, text, y, left=None, right=None, colour=(255, 255, 255)):
        """A few words on a dark plate, from `left` or up to `right`. Gives the plate's other edge."""
        f = self.font(TAG, "label")
        d = ImageDraw.Draw(img)
        w = d.textlength(text, font=f) + 44
        x = left if left is not None else right - w
        self.plate(img, (x, y, x + w, y + TAG + 28))
        ImageDraw.Draw(img).text((x + 22, y + 10), text, font=f, fill=colour)
        return x + w if left is not None else x

    def corners(self, img, scenes, t):
        """What is true of the picture: its label, a recording's clock, and its speed. A recording that is
        played faster than it happened ALWAYS says so: no scene list can leave that out."""
        scene = next((s for s in scenes if s["t0"] <= t < s["t1"]), None)
        label = next((o for o in self.overlays if o["type"] == "label" and o["t0"] <= t < o["t1"]), None)
        rec = next((el for el in scene["elements"] if el["type"] == "recording" and t >= el["t_in"]), None) if scene else None
        upright = H > W
        x, y = (60, 130) if upright else (40, 36)
        if label:
            self.tag(img, label["text"], y, left=x)
        if rec is None:
            return img
        said = []
        speed = float(rec.get("speed", 1.0))
        words = rec.get("corner") == "words"        # alone, the two numbers look like a video player's own
        if speed != 1:
            said.append(("%gx speed" % speed if words else "%gx" % speed, (255, 190, 60)))
        if "clock_from" in rec:
            shown = min(float(rec["end"]), float(rec["start"]) + (t - rec["t_in"]) * speed)
            clock = clock_text(shown - float(rec["clock_from"]))
            said.append(("job time " + clock if words else clock, (255, 255, 255)))
        if words and said:
            said = [("  |  ".join(text for text, _ in said), (255, 255, 255))]      # one plate
        if upright:         # under the label: the app's own buttons are on the right, further down
            for text, colour in reversed(said):
                x = self.tag(img, text, y + (TAG + 38 if label else 0), left=x, colour=colour) + 14
        else:
            x = W - 40
            for text, colour in reversed(said):
                x = self.tag(img, text, y, right=x, colour=colour) - 14
        return img

    def line(self, img, t):
        """One plain line, large, on a dark plate of its own size over the lower part of the picture, which stays as
        bright as it is. It stays when the picture under it changes. Faces are in the upper half, the caption below."""
        on = next((o for o in self.overlays if o["type"] == "line" and o["t0"] <= t < o["t1"]), None)
        if on is None:
            return img
        k = ease((t - on["t0"]) / 0.35)
        f, rows, step = line_layout(on["text"], self.font)
        wide = max(f.getlength(text) for text in rows)
        x, y = (W - wide) / 2, H * LINE_FOOT[H > W] - LINE_PAD - step * len(rows) + (1 - k) * 18
        lay = img.copy()
        box = (x - LINE_PAD - 14, y - LINE_PAD, x + wide + LINE_PAD, y + step * len(rows) + LINE_PAD)
        self.plate(lay, box, radius=16)
        d = ImageDraw.Draw(lay)
        d.rounded_rectangle((box[0], box[1], box[0] + 14, box[3]), radius=7, fill=THEMES["dark"]["warm"])
        for n, text in enumerate(rows):
            d.text((x, y + n * step), text, font=f, fill=(255, 255, 255))
        return Image.blend(img, lay, k)

    def caption(self, img, t, plate=False, strip=None):
        """The line being spoken, drawn last and never bloomed. Along the bottom of a wide film; big,
        a few words at a time, below the middle of an upright one, clear of the app's own buttons.
        plate: on a dark plate of its own, because the picture under it is a page full of words, or not darkened.
        strip: (top, bottom) of the dark strip between two stacked regions, which is where it goes then."""
        cap = next((c for c in self.captions if c["t0"] <= t < c["t1"]), None)
        if cap is None:
            return img
        upright = H > W
        f = self.font(76 if upright else 42, "head" if upright else "label")
        room = W - (200 if upright else 400)
        d = ImageDraw.Draw(img)
        lines, line = [], ""
        for word in cap["text"].split():
            trial = (line + " " + word).strip()
            if line and d.textlength(trial, font=f) > room:
                lines.append(line)
                line = word
            else:
                line = trial
        lines.append(line)
        step = 92 if upright else 54
        y = int(H * 0.66) if upright else H - 64 - step * len(lines)
        if strip:
            y = int((strip[0] + strip[1] - step * len(lines)) / 2)
        elif plate:
            wide = max(d.textlength(text, font=f) for text in lines) / 2 + 36
            self.plate(img, (W / 2 - wide, y - 16, W / 2 + wide, y + step * len(lines) + 10), radius=18)
        for n, text in enumerate(lines):
            x = (W - d.textlength(text, font=f)) / 2
            d.text((x, y + n * step), text, font=f, fill=(255, 255, 255), stroke_width=7 if upright else 4,
                   stroke_fill=(8, 10, 14))
        return img

    # ------------------------------------------------------------------ frame

    def frame(self, scenes, t):
        return self.words(self.picture(scenes, t), scenes, t)

    def words(self, img, scenes, t):
        """Everything that lies on the picture and does not move with it: line, label, speed, clock and caption."""
        shown = [el for s in scenes if s["t0"] <= t < s["t1"] for el in s["elements"]]
        stacked = next((stack_views(el["path"]) for el in shown if "stack" in el), None)
        return self.caption(self.corners(self.line(img, t), scenes, t), t,
                            plate=any(el["type"] in PAGES or not el.get("scrim", True) for el in shown),
                            strip=(stacked[0][1] + stacked[0][3], stacked[1][1]) if stacked else None)

    def picture(self, scenes, t):
        scene = next((s for s in scenes if s["t0"] <= t < s["t1"]), None)
        if scene is None:
            return self.bases["dark"].copy()
        p = THEMES[scene.get("bg", "dark")]
        img = self.bases[scene.get("bg", "dark")].copy()
        d = ImageDraw.Draw(img)
        alpha = 1.0
        leave = scene.get("leave", LEAVE)        # 0 is a hard cut to the next scene
        if leave and t > scene["t1"] - leave:
            alpha = max(0.0, (scene["t1"] - t) / leave)
        has_image = False
        for el in scene["elements"]:
            if t < el["t_in"] and el["type"] != "text":
                continue
            a = alpha
            if "t_out" in el and t >= el["t_out"]:
                a = alpha * max(0.0, 1 - (t - el["t_out"]) / LEAVE)
                if a <= 0:
                    continue
            if el["type"] == "image":
                self.image(img, d, p, el, t, a, scene)
                d = ImageDraw.Draw(img)
                has_image = True
            elif el["type"] in ("screen", "recording"):
                getattr(self, el["type"])(img, d, p, el, t, a, scene)
                d = ImageDraw.Draw(img)
                has_image = True
            elif el["type"] == "table":
                self.table(img, d, p, el, t, a)
                has_image = True        # words to read: the frame is not pushed in on them
            elif el["type"] == "clip":
                self.clip(img, d, p, el, t, a, scene)
                d = ImageDraw.Draw(img)
                # A full-screen clip moves by itself; pushing the frame in on top of it as well
                # would scale the footage twice.
                has_image = has_image or "w" not in el
            else:
                getattr(self, el["type"])(img, d, p, el, t, a)
        if not has_image:
            z = 1.0 + PUSH * min(1.0, (t - scene["t0"]) / max(0.5, scene["t1"] - scene["t0"]))
            if z > 1.001:
                cw, ch = W / z, H / z
                img = img.crop((int((W - cw) / 2), int((H - ch) / 2), int((W + cw) / 2), int((H + ch) / 2))).resize((W, H), Image.BILINEAR)
        # A page is mostly white: its glow would wash the black words off it.
        if not scene.get("bloom", all(el["type"] not in PAGES for el in scene["elements"])):
            return img
        return self.bloom(img, scene.get("bg", "dark"))

    def bloom(self, img, bg):
        """Bright things glow a little. Measured on a quarter-size copy, so it costs almost nothing."""
        small = img.resize((W // 4, H // 4), Image.BILINEAR)
        arr = np.asarray(small).astype(np.float32)
        lum = arr.max(axis=2)
        threshold = 150 if bg == "dark" else 250
        mask = np.clip((lum - threshold) / 80.0, 0, 1)[..., None]
        glow = Image.fromarray((arr * mask).astype(np.uint8)).filter(ImageFilter.GaussianBlur(7))
        glow = np.asarray(glow.resize((W, H), Image.BILINEAR)).astype(np.float32)
        out = np.asarray(img).astype(np.float32) + glow * (0.55 if bg == "dark" else 0.0)
        return Image.fromarray(np.clip(out, 0, 255).astype(np.uint8))


def clock_text(seconds):
    s = int(max(0.0, seconds) + 0.001)
    return "%d:%02d:%02d" % (s // 3600, s // 60 % 60, s % 60) if s >= 3600 else "%d:%02d" % (s // 60, s % 60)


def _font(size, kind):
    return ImageFont.truetype(FONT_DIR / FONT_FILES[kind], size)


def line_layout(text, font=_font, frame=None):
    """(font, rows, step) of a plain line; SystemExit when it needs more rows than a glance takes."""
    fw, fh = frame or (W, H)
    size = 88 if fh > fw else 92
    f, room = font(size, "head"), fw - (140 if fh > fw else 360)

    def broken(width):
        rows, row = [], ""
        for word in text.split():
            trial = (row + " " + word).strip()
            if row and f.getlength(trial) > width:
                rows.append(row)
                row = word
            else:
                row = trial
        return rows + [row]

    # The narrowest rows that are no more in number: no single word is left on the last one.
    rows = broken(room)
    for width in range(int(room), 0, -20):
        tight = broken(width)
        if len(tight) > len(rows) or max(f.getlength(r) for r in tight) > width:
            break
        rows = tight
    if len(rows) > (LINE_ROWS + 1 if fh > fw else LINE_ROWS) or max(f.getlength(r) for r in rows) > room:
        raise SystemExit("the line %r is too long to read at a glance" % text)
    return f, rows, int(size * 1.22)


def table_layout(el, font=_font, frame=None):
    """(letter size, column widths, head height, row height): the largest letters the frame holds. SystemExit when
    even the smallest a phone can read do not fit."""
    fw, fh = frame or (W, H)
    head, rows = el["head"], [r["cells"] for r in el["items"]]
    if not head or not rows or any(len(r) != len(head) for r in rows):
        raise SystemExit("a table needs a head and rows of as many cells")
    room_w, room_h = (TABLE_UPRIGHT if fh > fw else TABLE_WIDE)[2:]
    big, small = TABLE_SIZES["upright" if fh > fw else "wide"]
    for size in range(big, small - 1, -2):
        f, fhd = font(size, "label"), font(int(size * 0.72), "label")
        cols = [max([fhd.getlength(head[i])] + [f.getlength(r[i]) for r in rows]) + size * 1.1 for i in range(len(head))]
        cols[-1] -= size * 1.1
        head_h, row_h = size * 1.7, size * 1.9
        if sum(cols) <= room_w and head_h + row_h * len(rows) <= room_h:
            # A short table is spread over the frame, or it is a few small words on an empty page.
            for i in range(len(cols) - 1):
                cols[i] += min((room_w - sum(cols)) / (len(cols) - 1 - i), size * 2.5)
            return size, cols, head_h, row_h
    raise SystemExit("the table %r is too wide or too long to read: fewer words, columns or rows" % (head,))


def ease_move(k):
    from ..motion import ease as camera_ease
    return camera_ease(k)


def screen_box(size, region, name, frame=None):
    """(left, top, right, bottom) of a camera region [x, y, width] in a picture of `size`, in the frame's
    own shape. None is the most of the picture the frame can show. A region off the picture is an error:
    its edge would be drawn as a smear nobody asked for. `frame` is the film's (width, height), by
    default the one being drawn."""
    w, h = size
    fw, fh = frame or (W, H)
    if region is None:
        width = min(w, h * fw / fh)
        region = [(w - width) / 2.0, (h - width * fh / fw) / 2.0, width]
    x, y, width = (float(v) for v in region)
    height = width * fh / fw
    if width <= 0 or x < -0.01 or y < -0.01 or x + width > w + 0.01 or y + height > h + 0.01:
        raise SystemExit("the region [%g, %g, %g] of %s is %g x %g in a %dx%d frame and leaves the %dx%d picture"
                         % (x, y, width, Path(name).name, width, height, fw, fh, w, h))
    return (max(0.0, x), max(0.0, y), min(float(w), x + width), min(float(h), y + height))


def _encode_chunk(job):
    """Render frames [first, last) of the job to a video-only file. Runs in a worker process."""
    scenes, start, first, last, fps, path, threads, size, captions, crf, overlays = job
    set_size(*size)
    canvas = Canvas(captions=captions, overlays=overlays)
    cmd = ["ffmpeg", "-y", "-loglevel", "error",
           "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", "%dx%d" % (W, H), "-r", str(fps), "-i", "-",
           # Near-lossless: these parts are an intermediate. Every later step (captions, the
           # platform) encodes again, and CRF 18 here was the first of three lossy passes.
           "-c:v", "libx264", "-preset", "medium", "-crf", str(crf), "-pix_fmt", "yuv420p",
           "-threads", str(threads), str(path)]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    try:
        for i in range(first, last):
            try:
                frame = canvas.frame(scenes, start + i / float(fps))
            except Exception as err:
                # A half-written part must never pass for a whole one: say which frame broke.
                proc.kill()
                raise RuntimeError("frame %d (%.2fs) of %s failed: %r"
                                   % (i, start + i / float(fps), path.name, err)) from err
            proc.stdin.write(frame.tobytes())
    finally:
        if proc.poll() is None:
            proc.stdin.close()
        code = proc.wait()
    if code != 0:
        raise SystemExit("ffmpeg failed encoding %s (exit %d)" % (path, code))
    return path


def render(scenes, brand, audio, out, start, end, fps=FPS, workers=1, captions=(), crf=10, overlays=()):
    """Encode [start, end) of the narration with the narration under it. `audio` None writes the
    picture alone. `crf` 10 is near-lossless, for a file that is encoded again; a caller whose file
    is the finished picture passes its target's own.

    With `workers` above one, the frames are split into that many runs, each drawn and encoded
    in its own process, then joined without re-encoding. Drawing is the slow part and every
    frame depends only on its own time, so the split is exact - no seam, no drift.
    """
    import multiprocessing

    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    frames = int(round((end - start) * fps))
    work = out.parent / (out.stem + ".parts")
    work.mkdir(exist_ok=True)
    budget.lower_priority()
    prepare_clips(scenes)
    workers = budget.workers(min(workers, frames // (fps * 2) or 1))
    bounds = [frames * n // workers for n in range(workers + 1)]
    # Each encoder gets its share of the HALF of the cores this library may use. Left to itself
    # x264 takes threads for the whole machine in every process.
    threads = budget.encoder_threads(workers)
    jobs = [(scenes, start, bounds[n], bounds[n + 1], fps, work / ("part-%03d.mp4" % n), threads, (W, H),
             list(captions), crf, list(overlays)) for n in range(workers)]
    print("  %d frames in %d run(s)" % (frames, workers), flush=True)
    if workers == 1:
        parts = [_encode_chunk(jobs[0])]
    else:
        with multiprocessing.Pool(workers) as pool:
            # Unordered, so a failed run stops the render at once rather than after every run
            # ahead of it has finished.
            parts = []
            for n, part in enumerate(pool.imap_unordered(_encode_chunk, jobs)):
                parts.append(part)
                print("  run %d/%d done" % (n + 1, workers), flush=True)
            parts.sort()
    return join(parts, audio, out, start, end)


def join(parts, audio, out, start, end):
    """Join rendered parts, in order, under [start, end) of the narration - no re-encode."""
    out = Path(out)
    listing = out.parent / (out.stem + ".parts") / "concat.txt"
    # ffmpeg reads a relative name in a concat list against the LIST's folder, not the working
    # one, so every part is named absolutely.
    listing.write_text("".join("file '%s'\n" % Path(p).resolve().as_posix() for p in parts),
                       encoding="utf-8")
    cmd = ["ffmpeg", "-y", "-loglevel", "error",
           "-f", "concat", "-safe", "0", "-i", str(listing)]
    if audio is None:
        cmd += ["-map", "0:v", "-c:v", "copy", str(out)]
    else:
        cmd += ["-ss", "%.3f" % start, "-t", "%.3f" % (end - start), "-i", str(audio),
                "-map", "0:v", "-map", "1:a", "-c:v", "copy",
                "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
                "-movflags", "+faststart", "-shortest", str(out)]
    if subprocess.run(budget.ffmpeg(cmd)).returncode != 0:
        raise SystemExit("ffmpeg failed joining %s" % out)
    return out


def _sample_chunk(job):
    """Draw every frame the picture score would look at, shrunk the same way. Worker process."""
    from ..qa import picture
    scenes, times, size = job
    set_size(*size)
    canvas = Canvas()
    out = []
    for t in times:
        img = canvas.frame(scenes, t).convert("L").resize((picture.W, picture.H), Image.BOX)
        out.append(np.asarray(img, dtype=np.int16))
    return out


def sample(scenes, start, end, workers=1):
    """(busy, diff) arrays for the frames of [start, end), drawn but never encoded - the picture
    score of a video before it is rendered. Same rate and same arithmetic as scoring the file."""
    import multiprocessing
    from ..qa import picture
    times = [start + i / float(picture.RATE) for i in range(int((end - start) * picture.RATE))]
    budget.lower_priority()
    prepare_clips(scenes)
    workers = budget.workers(min(workers, len(times) // 50 or 1))
    bounds = [len(times) * n // workers for n in range(workers + 1)]
    jobs = [(scenes, times[bounds[n]:bounds[n + 1]], (W, H)) for n in range(workers)]
    if workers == 1:
        grey = _sample_chunk(jobs[0])
    else:
        with multiprocessing.Pool(workers) as pool:
            grey = [g for part in pool.map(_sample_chunk, jobs) for g in part]
    busy, diff, prev = [], [], None
    for g in grey:
        b, d = picture.frame_busy(g, prev)
        busy.append(b)
        diff.append(d)
        prev = g
    return np.array(busy), np.array(diff)
