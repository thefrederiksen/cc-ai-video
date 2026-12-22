"""An illustrate job: real footage and real screens over a narration, wide or upright, drawn in the cube.

Everything here runs on small generated files; nothing is rented.
"""
import json
import subprocess

import numpy as np
import pytest
from PIL import Image, ImageDraw

from ccvideo.cube import inside
from ccvideo.cube import job as cubejob
from ccvideo.illustrate import render, scenes as scenelib
from ccvideo.qa import picture, run as qarun, steady


def ff(*args):
    subprocess.run(["ffmpeg", "-v", "error", "-y"] + [str(a) for a in args], check=True)


@pytest.fixture(autouse=True)
def frame_size(tmp_path_factory, monkeypatch):
    monkeypatch.setenv("CCVIDEO_CACHE", str(tmp_path_factory.mktemp("cache")))
    yield
    render.set_size(1920, 1080)


@pytest.fixture
def folder(tmp_path):
    ff("-f", "lavfi", "-i", "sine=frequency=220:duration=4", "-ar", "48000", tmp_path / "narration.wav")
    ff("-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30:duration=3", "-pix_fmt", "yuv420p", tmp_path / "a.mp4")
    page = Image.new("RGB", (2400, 1600), "white")
    d = ImageDraw.Draw(page)
    for y in range(0, 1600, 80):
        for x in range(0, 2400, 120):
            d.rectangle((x + (y % 60), y, x + 60, y + 24), fill="black")
    page.save(tmp_path / "page.png")
    (tmp_path / "script.txt").write_text("=== SEG p00c00\nTEXT:\nhello there\n")
    (tmp_path / "scenes.json").write_text(json.dumps({
        "scenes": [
            {"at": 0, "leave": 0, "elements": [{"type": "clip", "path": "a.mp4", "zoom": 0, "enter": 0}]},
            {"at": 2, "leave": 0, "elements": [{"type": "screen", "path": "page.png", "from_box": [0, 0, 850],
                                                "to_box": [200, 100, 700], "enter": 0}]}],
        "captions": [{"t0": 0.2, "t1": 1.5, "text": "hello there"}]}))
    (tmp_path / "job.json").write_text(json.dumps({
        "job": "t-1", "kind": "illustrate", "scenes": "scenes.json", "narration": "narration.wav",
        "script": "script.txt", "target": "shorts", "fps": 30, "piece_seconds": 10, "out": "t.mp4", "workers": 1}))
    return tmp_path


def change(folder, name, fn):
    data = json.loads((folder / name).read_text())
    fn(data)
    (folder / name).write_text(json.dumps(data))


def grey(img):
    return np.asarray(img.convert("L"), dtype=np.int16)


def test_an_illustrate_job_is_accepted_and_a_page_job_still_needs_its_page(folder):
    assert cubejob.load(folder)[1]["kind"] == "illustrate"
    change(folder, "job.json", lambda j: j.update(kind="page-capture"))
    with pytest.raises(SystemExit, match="no 'page'"):
        cubejob.load(folder)


def test_a_picture_that_is_not_in_the_folder_is_refused_before_anything_is_rented(folder):
    change(folder, "scenes.json", lambda s: s["scenes"][0]["elements"][0].update(path="../other/a.mp4"))
    with pytest.raises(SystemExit, match="scene 0: the picture '../other/a.mp4' is not in the folder"):
        cubejob.load(folder)


def test_a_film_with_no_picture_and_a_wrong_rate_are_refused(folder):
    change(folder, "scenes.json", lambda s: s.update(scenes=[{"at": 0, "elements": [
        {"type": "text", "text": "words alone", "x": 0, "y": 0}]}]))
    change(folder, "job.json", lambda j: j.update(fps=25))
    with pytest.raises(SystemExit) as e:
        cubejob.load(folder)
    assert "shows no picture at all" in str(e.value) and "drawn at 30 fps" in str(e.value)


def test_a_piece_is_drawn_upright_with_every_frame_and_opens_on_its_picture(folder):
    inside.capture(folder, 0, 0)
    out = folder / "pieces" / "p000.mp4"
    shape = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries", "stream=width,height",
                            "-of", "csv=p=0", str(out)], capture_output=True, text=True).stdout.strip()
    assert shape == "1080,1920" and abs(inside.frames(out) - 120) <= 1
    ff("-i", out, "-frames:v", "1", folder / "first.png")
    assert grey(Image.open(folder / "first.png")).mean() > 40, "the first frame is the clip, not black"
    assert not list((folder / "pieces").glob("*.parts"))


def test_the_focus_keeps_the_side_it_names(folder):
    render.set_size(1080, 1920)
    shown = []
    for x in (0.0, 1.0):
        s = [{"t0": 0.0, "t1": 1.0, "bg": "dark", "elements": [
            {"type": "clip", "path": str(folder / "a.mp4"), "t_in": 0.0, "focus_x": x, "enter": 0, "zoom": 0}]}]
        render.prepare_clips(s)
        shown.append(grey(render.Canvas().frame(s, 0.5)))
    assert np.abs(shown[0] - shown[1]).mean() > 10


def test_a_clip_too_short_for_its_line_still_stops_the_build(folder):
    s = [{"t0": 0.0, "t1": 5.0, "bg": "dark", "elements": [{"type": "clip", "path": str(folder / "a.mp4"), "t_in": 0.0}]}]
    with pytest.raises(SystemExit, match="pick a longer clip"):
        render.prepare_clips(s)


def test_a_screen_keeps_its_black_words_black_and_its_page_white(folder):
    s = scenelib.load(folder / "scenes.json", None, end=4.0, base=folder)[1:]
    img = grey(render.Canvas().frame(s, 3.0))
    assert img.min() < 20 and np.median(img) > 245


def test_a_region_off_the_screen_is_an_error_naming_it(folder):
    s = scenelib.load(folder / "scenes.json", None, end=4.0, base=folder)[1:]
    s[0]["elements"][0]["to_box"] = [2000, 0, 900]
    with pytest.raises(SystemExit, match="leaves the 2400x1600 picture"):
        render.Canvas().frame(s, 3.0)


def test_that_region_is_refused_before_anything_is_rented(folder):
    change(folder, "scenes.json", lambda s: s["scenes"][1]["elements"][0].update(from_box=[0, 0, 1000]))
    with pytest.raises(SystemExit, match="1000 x 1777.78 in a 1080x1920 frame and leaves"):
        cubejob.load(folder)
    change(folder, "job.json", lambda j: j.update(target="youtube"))
    assert cubejob.load(folder), "the same region fits a wide film"


def test_captions_show_only_in_their_own_time_and_inside_the_frame(folder):
    caps = [{"t0": 1.0, "t1": 2.0, "text": "a rather long line of words that needs more than one row to fit"}]
    for size in ((1920, 1080), (1080, 1920)):
        render.set_size(*size)
        plain, with_caps = render.Canvas(), render.Canvas(captions=caps)
        diff = lambda t: np.abs(grey(plain.frame([], t)) - grey(with_caps.frame([], t)))   # noqa: E731
        assert diff(0.5).max() == 0 and diff(2.5).max() == 0
        rows, cols = np.nonzero(diff(1.5) > 30)
        assert cols.min() > size[0] * 0.05 and cols.max() < size[0] * 0.95
        assert rows.min() > size[1] * 0.5 and rows.max() < size[1] * 0.97


def test_overlapping_or_empty_captions_are_refused(folder):
    change(folder, "scenes.json", lambda s: s["captions"].append({"t0": 1.0, "t1": 2.0, "text": "too soon"}))
    with pytest.raises(SystemExit, match="caption 1 starts at 1.00s"):
        scenelib.captions(folder / "scenes.json")


def test_our_moves_are_the_screens_only(folder):
    f, j = cubejob.load(folder)
    assert inside.our_moves(f, j) == [(2.0, 4.0)]
    assert inside.our_moves(f, dict(j, kind="page-capture")) is None


def test_steady_passes_a_gliding_screen_and_reads_na_for_footage_alone(folder, tmp_path):
    s = scenelib.load(folder / "scenes.json", None, end=7.0, base=folder)[1:]
    render.set_size(960, 540)
    render.render(s, None, None, tmp_path / "glide.mp4", 2.0, 7.0)
    verdict, detail = steady.check_ranges(tmp_path / "glide.mp4", [(0.0, 5.0)])
    assert verdict == "PASS", detail
    assert steady.check_ranges(tmp_path / "glide.mp4", [])[0] == "N/A"


def test_steady_fails_a_move_that_steps_in_whole_pixels(folder, tmp_path):
    src = np.asarray(Image.open(folder / "page.png"))
    enc = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", "960x540",
                            "-r", "30", "-i", "-", "-crf", "10", "-pix_fmt", "yuv420p", str(tmp_path / "jump.mp4")],
                           stdin=subprocess.PIPE)
    for n in range(150):
        x = 2 * int(n * 0.35 / 2)
        enc.stdin.write(src[x:x + 540, x:x + 960].tobytes())
    enc.stdin.close()
    assert enc.wait() == 0
    assert steady.check_ranges(tmp_path / "jump.mp4", [(0.0, 5.0)])[0] == "FAIL"


def test_the_gate_names_where_a_film_froze(tmp_path):
    ff("-f", "lavfi", "-i", "testsrc2=size=320x180:rate=30:duration=2", "-f", "lavfi", "-i",
       "sine=frequency=220:duration=6", "-vf", "tpad=stop_mode=clone:stop_duration=4", "-pix_fmt", "yuv420p",
       tmp_path / "f.mp4")
    row = [r for r in qarun.run_checks(tmp_path / "f.mp4", speech=False, moves=[], picture=True)
           if r["check"] == "PICTURE"][0]
    assert row["result"] == "FAIL" and "frozen at 0:02" in row["detail"]
    busy, diff = picture.measure(tmp_path / "f.mp4")
    assert picture.score(busy, diff)["still"] == [], "the default measure still allows six seconds"


def test_a_caption_over_a_page_stands_on_a_dark_plate_and_one_over_footage_does_not(folder):
    change(folder, "scenes.json", lambda s: s["captions"].append({"t0": 2.2, "t1": 3.5, "text": "hello page"}))
    render.set_size(1080, 1920)
    scenes, caps = inside.scenes_of(folder, json.loads((folder / "job.json").read_text()))
    render.prepare_clips(scenes)
    c = render.Canvas(captions=caps)
    band = (slice(int(1920 * 0.66) - 14, int(1920 * 0.66) - 4), slice(400, 680))       # above the letters, on the plate
    assert grey(c.frame(scenes, 3.0))[band].max() < 60
    assert np.array_equal(np.asarray(c.frame(scenes, 1.0))[band], np.asarray(c.picture(scenes, 1.0))[band])
