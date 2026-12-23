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
    ff("-f", "lavfi", "-i", "sine=frequency=220:duration=5", "-ar", "48000", tmp_path / "narration.wav")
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
    assert shape == "1080,1920" and abs(inside.frames(out) - 150) <= 1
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
    assert inside.our_moves(f, j) == [(2.0, 5.0)]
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
    scenes, caps, _ = inside.scenes_of(folder, json.loads((folder / "job.json").read_text()))
    render.prepare_clips(scenes)
    c = render.Canvas(captions=caps)
    band = (slice(int(1920 * 0.66) - 14, int(1920 * 0.66) - 4), slice(400, 680))       # above the letters, on the plate
    assert grey(c.frame(scenes, 3.0))[band].max() < 60
    assert np.array_equal(np.asarray(c.frame(scenes, 1.0))[band], np.asarray(c.picture(scenes, 1.0))[band])


# ---- checked before anything is rented ------------------------------------------------------------

def test_a_move_too_short_to_measure_is_never_passed_over(folder, tmp_path):
    """A screen of 2.0 s was reported N/A, and the gate let N/A through: nobody had looked at the move."""
    change(folder, "scenes.json", lambda s: s["scenes"][1].update(at=3))
    f, j = folder.resolve(), json.loads((folder / "job.json").read_text())
    ranges = inside.our_moves(f, j)
    assert ranges == [(3.0, 5.0)]
    verdict, detail = steady.check_ranges(folder / "a.mp4", ranges)
    assert verdict == "SKIP" and "0:03.0-0:05.0 SKIP: 2.0 s is too short to measure" in detail
    with pytest.raises(SystemExit, match="the camera move at 3.0 s lasts 2.0 s"):
        cubejob.load(folder)


def test_a_fast_move_of_ours_is_measured_and_one_that_was_not_found_is_no_pass(folder, tmp_path):
    """A pan across a desktop in 2.4 s passes 12 px a frame at its middle and was taken for a cut: STEADY said N/A for
    it, and PASS for the film because another move was measured. Found by the first rented render, 22 Dec 2026."""
    el = dict(type="screen", path=str(folder / "page.png"), from_box=[0, 0, 1200], to_box=[800, 0, 1200], t_in=0.0, enter=0)
    render.render([{"t0": 0.0, "t1": 2.4, "bg": "dark", "leave": 0, "elements": [el]}], None, None, tmp_path / "fast.mp4", 0.0, 2.4)
    verdict, detail = steady.check_ranges(tmp_path / "fast.mp4", [(0.0, 2.4)])
    assert verdict == "PASS" and "1 glides" in detail, detail
    ff("-loop", "1", "-i", folder / "page.png", "-t", "3", "-r", "30", "-vf", "scale=1920:1080", "-pix_fmt", "yuv420p", tmp_path / "still.mp4")
    verdict, detail = steady.check_ranges(tmp_path / "still.mp4", [(0.0, 3.0)])
    assert verdict == "SKIP" and "no camera move found" in detail


def test_the_gate_fails_a_film_whose_move_nobody_measured(folder, monkeypatch):
    f, j = cubejob.load(folder)
    monkeypatch.setattr(inside, "moves_in", lambda *a: [(3.0, 5.0)])
    real = qarun.run_checks
    monkeypatch.setattr(qarun, "run_checks", lambda out, **k: [
        r if r["check"] == "STEADY" else dict(r, result="PASS") for r in real(out, **dict(k, script_path=None))])
    ff("-i", folder / "a.mp4", "-i", folder / "narration.wav", "-vf", "tpad=stop_mode=clone:stop_duration=2", folder / "t.mp4")
    assert inside.gate(f, j, folder / "t.mp4") == 1
    assert "SKIP STEADY" in (folder / "qa.txt").read_text() and "GATE FAIL" in (folder / "qa.txt").read_text()


@pytest.mark.parametrize("fn, said", [
    (lambda s: s["captions"].append({"t0": 1.0, "t1": 2.0, "text": "too soon"}), "caption 1 starts at 1.00s"),
    (lambda s: s["scenes"][1].update(at="hello there"), "'hello there' is not spoken"),
    (lambda s: s.update(overlays=[{"type": "label", "t0": 0, "t1": 2, "text": "a"}, {"type": "label", "t0": 1, "t1": 3, "text": "b"}]),
     "overlay 1, a label, starts at 1.00s"),
    (lambda s: s.update(overlays=[{"type": "line", "t0": 0, "t1": 2, "text": "far too many words " * 12}]), "too long to read at a glance"),
    (lambda s: s["scenes"][1]["elements"][0].update(marks=[{"at": 3, "box": [2300, 0, 200, 40]}]), "leaves the 2400x1600 picture"),
])
def test_what_the_pod_would_refuse_is_refused_before_a_pod_is_rented(folder, fn, said):
    change(folder, "scenes.json", fn)
    with pytest.raises(SystemExit) as e:
        cubejob.load(folder)
    assert said in str(e.value)


# ---- a recording of a screen ------------------------------------------------------------------------

@pytest.fixture
def recorded(folder):
    """20 s, 1280x720: in second n a white square stands in column n. The recorder wrote no frame between 2 and 12."""
    ff("-f", "lavfi", "-i", "color=black:size=1280x720:rate=10:duration=20", "-vf",
       "geq=lum='if(eq(floor(X/64),floor(T)),235,16)':cb=128:cr=128,"
       "select='lt(t,2)+gte(t,12)'", "-fps_mode", "vfr", "-pix_fmt", "yuv420p", folder / "rec.mkv")
    return folder


def recording(folder, seconds=2.0, **el):
    el = dict({"type": "recording", "path": str(folder / "rec.mkv"), "start": 0.0, "end": 2.0, "t_in": 0.0}, **el)
    s = [{"t0": 0.0, "t1": seconds, "bg": "dark", "elements": [el]}]
    render.prepare_clips(s)
    return s


def column(img):
    """The recording's second, read back from where its white column stands in a whole wide frame."""
    return int(np.argmax(grey(img)[300:900].mean(axis=0)) / (render.W / 20.0))


def test_a_recording_shows_its_own_seconds_faster_when_it_is_sped_up(recorded):
    s = recording(recorded, seconds=2.0, start=12.0, end=20.0, speed=4.0, clock_from=0)
    c = render.Canvas()
    assert [column(c.frame(s, t)) for t in (0.05, 0.55, 1.05, 1.9)] == [12, 14, 16, 19]


def test_a_recorder_that_wrote_nothing_while_the_screen_stood_still_loses_no_time(recorded):
    s = recording(recorded, seconds=4.0, start=8.0, end=16.0, speed=2.0, clock_from=0)
    c = render.Canvas()
    assert [column(c.frame(s, t)) for t in (0.0, 1.0, 1.9, 2.1, 3.6)] == [1, 1, 1, 12, 15]


def test_the_speed_is_always_shown_and_the_clock_runs_in_the_recordings_own_time(recorded, monkeypatch):
    said = []
    real = render.Canvas.tag
    monkeypatch.setattr(render.Canvas, "tag", lambda self, img, text, *a, **k: (said.append(text), real(self, img, text, *a, **k))[1])
    c = render.Canvas()
    c.frame(recording(recorded, seconds=2.0, start=12.0, end=20.0, speed=4.0, clock_from=-4.4), 1.5)
    assert sorted(said) == ["0:22", "4x"], "the job began 4.4 s before the recording did"
    said.clear()
    c.frame(recording(recorded, seconds=2.5, start=12.0, end=20.0, speed=4.0, clock_from=10.0), 1.5)
    assert sorted(said) == ["0:08", "4x"]
    said.clear()
    c.frame(recording(recorded, seconds=2.5, start=12.0, end=20.0, speed=4.0, clock_from=10.0), 2.4)
    assert "0:10" in said, "the clock stops where the recording does"
    said.clear()
    c.frame(recording(recorded), 1.0)
    assert said == [], "at its own speed it carries no speed"


@pytest.mark.parametrize("change_, plate", [
    (dict(seconds=2.0, start=12.0, end=20.0, speed=4.0, clock_from=-4.4), "4x speed  |  job time 0:22"),
    (dict(seconds=2.0, start=12.0, end=14.0, clock_from=10.0), "job time 0:03"),
    (dict(), None),
])
def test_the_corner_can_say_in_words_what_its_numbers_are(recorded, monkeypatch, change_, plate):
    said = []
    monkeypatch.setattr(render.Canvas, "tag", lambda self, img, text, *a, **k: said.append(text) or 0)
    render.Canvas().frame(recording(recorded, corner="words", **change_), 1.5)
    assert said == ([plate] if plate else [])


def test_the_corner_tags_stay_inside_the_frame_and_off_each_other(recorded):
    for size in ((1920, 1080), (1080, 1920)):
        render.set_size(*size)
        s = recording(recorded, start=12.0, end=20.0, speed=4.0, clock_from=0.0, from_box=[0, 0, 400])
        with_, without = (render.Canvas(overlays=o).frame(s, 1.0) for o in (
            [{"type": "label", "t0": 0, "t1": 2, "text": "Job 1 of 3: made-up invoices"}], []))
        rows, cols = np.nonzero(np.abs(grey(with_) - grey(without)) > 20)
        assert cols.min() >= 40 and rows.min() >= 36 and cols.max() < size[0] - 40
        assert render.clock_text(3725) == "1:02:05"


@pytest.mark.parametrize("change_, said", [
    (dict(end=21.0), "is not inside a recording of 20.00 s"),
    (dict(start=12.0, end=13.0, speed=0.5), "never slower"),
    (dict(start=12.0, end=12.5), "would stand still at the end"),
    (dict(start=12.0, end=20.0, speed=2.0), "would stop before its end"),
    (dict(to_box=[0, 0, 640]), "both to_box and zoom_at"),
    (dict(to_box=[0, 0, 640], zoom_t=1.0), "the zoom takes 3 s and does not fit"),
    (dict(from_box=[900, 0, 640]), "leaves the 1280x720 picture"),
    (dict(clock_from=1.0), "clock_from 1 must be"),
    (dict(start=12.0, end=20.0, speed=4.0), "at 4x without a clock"),
    (dict(corner="word"), "corner 'word' is not one of: numbers, words"),
])
def test_a_recording_that_cannot_be_shown_is_named(recorded, change_, said):
    with pytest.raises(SystemExit) as e:
        recording(recorded, **change_)
    assert said in str(e.value)


def test_a_job_with_a_bad_recording_is_refused_before_a_pod_is_rented(recorded):
    el = {"type": "recording", "path": "rec.mkv", "start": 0, "end": 3, "from_box": [0, 0, 300], "to_box": [400, 0, 300], "zoom_at": 2.0}
    change(recorded, "scenes.json", lambda s: s["scenes"][1].update(elements=[el]))
    f, j = cubejob.load(recorded)
    assert inside.our_moves(f, j) == [(2.0, 2.0 + render.ZOOM)] and inside.pages(f, j) == [(2.0, 5.0)]
    change(recorded, "scenes.json", lambda s: s["scenes"][1]["elements"][0].update(end=9))
    with pytest.raises(SystemExit, match="scene 1: 9.00 s of recording at 1x"):
        cubejob.load(recorded)
    (recorded / "rec.mkv").write_text("not a film")
    with pytest.raises(SystemExit, match="rec.mkv cannot be read"):
        cubejob.load(recorded)


def test_a_zoom_into_a_recording_glides_and_ends_on_its_region(folder, tmp_path):
    """The instrument that fails whole-pixel steps passes this one, on a picture full of detail."""
    ff("-loop", "1", "-framerate", "30", "-t", "5", "-i", folder / "page.png", "-vf", "crop=1920:1080:0:0", "-pix_fmt", "yuv420p",
       "-crf", "12", folder / "rec.mkv")
    s = recording(folder, seconds=5.0, end=5.0, from_box=[0, 0, 1920], to_box=[600, 300, 960], zoom_t=1.0)
    c = render.Canvas()
    end = np.asarray(c.frame(s, 4.0).convert("L"), dtype=np.int16)
    want = Image.open(folder / "page.png").convert("L").resize((1920, 1080), Image.BICUBIC, box=(600, 300, 1560, 840))
    assert np.abs(end - np.asarray(want, dtype=np.int16)).mean() < 6
    render.set_size(960, 540)
    s = recording(folder, seconds=5.0, end=5.0, from_box=[0, 0, 1920], to_box=[600, 300, 960], zoom_t=1.0)
    render.render(s, None, None, tmp_path / "zoom.mp4", 0.0, 5.0)
    verdict, detail = steady.check_ranges(tmp_path / "zoom.mp4", [(1.0, 1.0 + render.ZOOM)])
    spare = (render.ZOOM - 2 * steady.EDGE) * render.FPS / steady.MIN_GLIDE_FRAMES
    assert spare > 1.5, "a busy recording hides the camera in some frames, and the rest must still be enough"
    assert verdict == "PASS", detail


def a_zoom_under_words(folder, monkeypatch, tremble=0.0):
    """(film, its moves, bare) as the gate gets them, seconds from 1.5 on: a recording with pale things to follow in five
    places only, three of them where the label, the clock and the caption stand still, white on black. tremble: the camera goes to
    and fro, that part of its way each frame."""
    img = Image.new("RGB", (1920, 1080), "white")
    d = ImageDraw.Draw(img)
    rng = np.random.default_rng(7)
    for x, y in ((0, 0), (1400, 0), (760, 700), (760, 0), (760, 400)):
        for _ in range(500):
            a, b = x + int(rng.integers(0, 480)), y + int(rng.integers(0, 360))
            d.rectangle((a, b, a + int(rng.integers(4, 30)), b + int(rng.integers(3, 12))), fill=int(rng.integers(190, 240)) * 0x010101)
    img.save(folder / "rec.png")
    ff("-loop", "1", "-framerate", "30", "-t", "5", "-i", folder / "rec.png", "-pix_fmt", "yuv420p", "-crf", "8", folder / "rec.mkv")
    (folder / "rec.png").unlink()
    el = {"type": "recording", "path": "rec.mkv", "start": 0, "end": 5, "from_box": [0, 0, 1920], "to_box": [240, 135, 1440],
          "zoom_at": 1.0, "clock_from": 0}
    (folder / "scenes.json").write_text(json.dumps({
        "scenes": [{"at": 0, "leave": 0, "elements": [el]}],
        "overlays": [{"type": "label", "t0": 0, "t1": 5, "text": "Demo: a made-up company, all of it"}],
        "captions": [{"t0": 0.2, "t1": 4.8, "text": "a caption that stands still while the camera moves"}]}))
    change(folder, "job.json", lambda j: j.update(target="youtube"))
    f, j = cubejob.load(folder)
    asked = {}
    monkeypatch.setattr(qarun, "run_checks", lambda out, **k: asked.update(k) or [])
    glide = render.ease_move
    if tremble:
        monkeypatch.setattr(render, "ease_move", lambda k: glide(k) + (
            0 if k <= 0 or k >= 1 else tremble * (-1) ** int(round(k * render.ZOOM * render.FPS))))
    render.set_size(1920, 1080)
    scenes, captions, overlays = inside.scenes_of(f, j)
    render.render(scenes, None, None, folder / "zoom.mp4", 1.5, 3.5, captions=captions, overlays=overlays, crf=18)
    monkeypatch.setattr(render, "ease_move", glide)
    inside.gate(f, j, folder / "zoom.mp4")
    assert asked["moves"] == [(1.0, 1.0 + render.ZOOM)]
    return folder / "zoom.mp4", [(a - 1.5, b - 1.5) for a, b in asked["moves"]], lambda t: asked["bare"](t + 1.5)


def test_a_zoom_is_measured_without_the_words_that_stand_still_on_it(folder, monkeypatch):
    """The label, the clock and the caption hid the camera, and a film with a good zoom was refused twice: 23 Dec 2026."""
    film, moves, bare = a_zoom_under_words(folder, monkeypatch)
    assert steady.check_ranges(film, moves)[0] == "SKIP", "with the words on it there is nothing to measure"
    verdict, detail = steady.check_ranges(film, moves, bare)
    assert verdict == "PASS" and "1 glides" in detail, detail


def test_a_zoom_that_trembles_still_fails_without_its_words(folder, monkeypatch):
    """The film's own pixels are measured: the drawing it is compared with glides, and the file does not."""
    film, moves, bare = a_zoom_under_words(folder, monkeypatch, tremble=0.02)
    verdict, detail = steady.check_ranges(film, moves, bare)
    assert verdict == "FAIL" and "shaking" in detail, detail


def test_only_what_lies_under_the_words_is_taken_from_the_drawing(folder, monkeypatch):
    f, j = cubejob.load(folder)
    under, covered = inside.bare_picture(f, j)(3.0)
    assert not covered.any(), "nothing is written on this picture"
    change(folder, "scenes.json", lambda s: s.update(overlays=[{"type": "label", "t0": 2, "t1": 5, "text": "Demo"}]))
    under, covered = inside.bare_picture(f, j)(3.0)
    y, x = np.nonzero(covered)
    assert 0.005 < covered.mean() < 0.05 and y.max() < 260 and x.max() < 400
    alter = steady.uncovered(lambda t: (under, covered), 0, 30.0)
    film = np.full(under.shape, 77.0, np.float32)
    assert (alter(0, film)[~covered] == 77).all() and (alter(0, film)[covered] == under[covered]).all()
    assert inside.bare_picture(f, dict(j, kind="page-capture")) is None


# ---- a marked quote, a table, a plain line ---------------------------------------------------------------

def test_a_mark_is_drawn_over_its_quote_and_nowhere_else(folder):
    change(folder, "scenes.json", lambda s: s["scenes"][1]["elements"][0].update(
        from_box=[0, 0, 850], to_box=[0, 0, 850], marks=[{"at": 3, "box": [100, 200, 400, 100]}]))
    s = scenelib.load(folder / "scenes.json", None, end=5.0, base=folder)[1:]
    render.set_size(1080, 1920)
    c = render.Canvas()
    before, half, after = (np.asarray(c.frame(s, t), dtype=np.int16) for t in (2.9, 3.1, 4.5))
    k = 1080 / 850.0
    box = (slice(int(205 * k), int(295 * k)), slice(int(105 * k), int(495 * k)))
    changed = np.abs(after - before).max(axis=2) > 30
    round_it = np.zeros_like(changed)
    round_it[int(198 * k):int(302 * k), int(98 * k):int(502 * k)] = True
    assert changed[box].mean() > 0.4 and not changed[~round_it].any()
    part = np.abs(half - before).max(axis=2) > 30
    assert 0.2 < part.sum() / changed.sum() < 0.8, "the marker is on its way"
    assert after[box][..., 2].max() < 120 < after[box][..., 0].max(), "yellow, and the black words under it still black"


TABLE = {"type": "table", "t_in": 0.0, "head": ["Plan", "A month", "Hours a week"], "items": [
    {"t_in": 0.5, "cells": ["Plus", "$20", "1"]}, {"t_in": 2.0, "cells": ["Business", "$25", "5"]}]}


def test_the_rows_of_a_table_arrive_one_at_a_time_and_none_is_moved_by_the_next():
    for size in ((1920, 1080), (1080, 1920)):
        render.set_size(*size)
        s, c = [{"t0": 0.0, "t1": 5.0, "bg": "dark", "elements": [TABLE]}], render.Canvas()
        head, one, two = (grey(c.frame(s, t)) for t in (0.2, 1.5, 4.0))
        first, second = np.nonzero(np.abs(one - head).max(axis=1) > 60)[0], np.nonzero(np.abs(two - one).max(axis=1) > 60)[0]
        assert len(first) and len(second) and second.min() > first.max()
        caption = 0.66 if size[1] > size[0] else 0.84
        assert second.max() < size[1] * caption, "clear of the caption"


def test_a_short_table_is_spread_over_the_frame():
    for frame, room in (((1920, 1080), 1620), ((1080, 1920), 960)):
        size, cols, *_ = render.table_layout(TABLE, frame=frame)
        assert size >= 60 and room * 0.6 < sum(cols) <= room + 0.01


def test_a_table_too_big_to_read_on_a_phone_is_refused():
    wide = dict(TABLE, head=["Plan", "What it costs each month", "What you get for it"], items=[
        {"t_in": 0, "cells": ["Business Premium", "about 25 dollars a person", "about 5 hours a week"]}])
    assert render.table_layout(wide, frame=(1920, 1080))[0] >= 40
    with pytest.raises(SystemExit, match="too wide or too long"):
        render.table_layout(wide, frame=(1080, 1920))
    with pytest.raises(SystemExit, match="rows of as many cells"):
        render.table_layout(dict(TABLE, items=[{"cells": ["a"]}]))


def test_a_line_on_two_rows_leaves_no_word_alone():
    _, rows, _ = render.line_layout("No keys to the kingdom on day one.", frame=(1920, 1080))
    assert " ".join(rows) == "No keys to the kingdom on day one." and len(rows) == 2 and len(rows[1].split()) > 2
    assert render.line_layout("One task at a time.", frame=(1920, 1080))[1] == ["One task at a time."]


def test_a_line_stands_through_a_change_of_picture_and_goes_when_its_time_is_up(folder):
    s = [{"t0": 0.0, "t1": 1.0, "bg": "dark", "leave": 0, "elements": [TABLE]}, {"t0": 1.0, "t1": 3.0, "bg": "light", "leave": 0, "elements": [TABLE]}]
    c, plain = render.Canvas(overlays=[{"type": "line", "t0": 0.0, "t1": 2.0, "text": "One task at a time."}]), render.Canvas()
    band = slice(int(1080 * 0.74), int(1080 * 0.82))
    for t in (0.9, 1.02):
        assert grey(c.frame(s, t))[band].max() > 240
    assert np.array_equal(np.asarray(c.frame(s, 2.5)), np.asarray(plain.frame(s, 2.5)))


def test_the_picture_behind_a_line_stays_as_bright_as_it_is_and_the_line_can_be_read(folder):
    """The first test film laid 86% black over the picture: white words on near black, the look the film is to avoid."""
    ff("-f", "lavfi", "-i", "color=0xD8D8D8:size=1920x1080:rate=30:duration=3", "-pix_fmt", "yuv420p", folder / "pale.mp4")
    for size in ((1920, 1080), (1080, 1920)):
        render.set_size(*size)
        s = [{"t0": 0.0, "t1": 2.0, "bg": "dark", "leave": 0, "bloom": False, "elements": [
            {"type": "clip", "path": str(folder / "pale.mp4"), "t_in": 0.0, "enter": 0, "zoom": 0, "scrim": False}]}]
        render.prepare_clips(s)
        caps = [{"t0": 0.0, "t1": 2.0, "text": "Then you can check it"}]
        on = render.Canvas(overlays=[{"type": "line", "t0": 0.0, "t1": 2.0, "text": "Start with a job you know."}])
        img, bare = grey(on.frame(s, 1.0)), grey(render.Canvas().frame(s, 1.0))
        touched = np.abs(img - bare) > 3
        rows, cols = np.nonzero(touched)
        assert touched.mean() < 0.25 and np.array_equal(img[~touched] > 200, bare[~touched] > 200)
        assert rows.min() > size[1] * 0.4, "the upper part, where the faces are, is free"
        plate = img[rows.min() + 20:rows.max() - 20, cols.min() + 30:cols.max() - 20]
        assert np.median(plate) < 40 and plate.max() > 250, "white on dark, whatever is behind it"
        words = np.abs(grey(render.Canvas(captions=caps).frame(s, 1.0)) - bare) > 3
        assert not (words & touched).any(), "clear of the caption"
        r = np.nonzero(words)[0]
        lit = grey(render.Canvas(captions=caps).frame(s, 1.0))[r.min() + 4, size[0] // 2]
        assert lit < 60, "a caption over a picture nobody darkened has a plate"


def test_a_page_to_read_may_stand_longer_than_footage_but_not_for_ever():
    still = [{"at": 10.0, "seconds": 4.0}, {"at": 30.0, "seconds": 7.0}, {"at": 50.0, "seconds": 3.0}]
    assert picture.frozen(still, []) == still
    assert picture.frozen(still, [(8.0, 40.0)]) == still[1:]
    assert picture.frozen(still, [(8.0, 40.0), (49.0, 51.5)]) == still[1:2], "1.5 s of it is footage: under two"


# ---- one clock for one recording -------------------------------------------------------------------------

def two_shots(folder, first, second):
    """Seconds 0 to 1 and 12 to 13 of one recording, one after the other."""
    el = {"type": "recording", "path": str(folder / "rec.mkv")}
    return [{"t0": 0.0, "t1": 1.0, "bg": "dark", "leave": 0, "elements": [dict(el, start=0.0, end=1.0, t_in=0.0, **first)]},
            {"t0": 1.0, "t1": 2.0, "bg": "dark", "leave": 0, "elements": [dict(el, start=12.0, end=13.0, t_in=1.0, **second)]}]


def test_what_is_left_out_between_two_shots_shows_as_a_jump_of_the_clock(recorded, monkeypatch):
    said = []
    monkeypatch.setattr(render.Canvas, "tag", lambda self, img, text, *a, **k: said.append(text) or 0)
    s, c = two_shots(recorded, dict(clock_from=0.0), dict(clock_from=0.0)), render.Canvas()
    render.prepare_clips(s)
    c.frame(s, 0.95), c.frame(s, 1.05)
    assert said == ["0:00", "0:12"]


@pytest.mark.parametrize("first, second, why", [
    (dict(clock_from=0.0), dict(clock_from=11.0), "clocks that began at different seconds"),     # 0:00 then 0:01: no cut to see
    (dict(clock_from=0.0), {}, "scene 1: rec.mkv is shown more than once"),
    ({}, {}, "a cut must show as a jump"),
])
def test_a_cut_that_the_clock_would_hide_is_refused_on_the_pod_and_before_it_is_rented(recorded, first, second, why):
    s = two_shots(recorded, first, second)
    with pytest.raises(SystemExit, match=why):
        render.prepare_clips(s)
    rows = [{"at": x["t0"], "elements": [{k: v for k, v in el.items() if k != "t_in"} | {"path": "rec.mkv"} for el in x["elements"]]}
            for x in s]
    rows[1]["elements"][0]["end"] = 16.0
    change(recorded, "scenes.json", lambda d: d.update(scenes=rows))
    change(recorded, "job.json", lambda d: d.update(target="youtube"))
    with pytest.raises(SystemExit, match=why):
        cubejob.load(recorded)


# ---- two regions of one recording, one above the other -----------------------------------------------------

def test_a_stack_fills_an_upright_film_with_two_regions_and_the_caption_is_on_neither(folder):
    ff("-loop", "1", "-framerate", "10", "-t", "2", "-i", folder / "page.png", "-vf", "crop=1920:1080:0:0", "-pix_fmt", "yuv420p",
       "-crf", "8", folder / "rec.mkv")
    render.set_size(1080, 1920)
    regions = [[1200, 100, 600], [100, 500, 600]]
    s = recording(folder, stack=regions)
    img, page = grey(render.Canvas().frame(s, 1.0)), Image.open(folder / "page.png").convert("L")
    views = render.stack_views("rec.mkv")
    for (x, y, w, h), (rx, ry, rw) in zip(views, regions):
        want = np.asarray(page.resize((w, h), Image.BICUBIC, box=(rx, ry, rx + rw, ry + rw * h / w)), dtype=np.int16)
        assert np.abs(img[y:y + h, x:x + w] - want).mean() < 6
    assert sum(w * h for *_, w, h in views) > 0.88 * 1080 * 1920, "not a strip on a black page"
    for text in ("The assistant reads an", "wwwwwwwwwww mmmmmmmmmmm"):          # one row, and two
        with_ = grey(render.Canvas(captions=[{"t0": 0, "t1": 2, "text": text}]).frame(s, 1.0))
        rows = np.nonzero(np.abs(with_ - img).max(axis=1) > 3)[0]
        assert rows.min() >= views[0][1] + views[0][3] and rows.max() < views[1][1]


def test_a_stack_that_cannot_be_shown_is_named(recorded):
    render.set_size(1080, 1920)
    for more, why in ((dict(stack=[[0, 0, 640]]), "a stack is two regions"),
                      (dict(stack=[[0, 0, 640], [900, 0, 640]]), "leaves the 1280x720 picture"),
                      (dict(stack=[[0, 0, 640]] * 2, from_box=[0, 0, 300]), "neither moves")):
        with pytest.raises(SystemExit, match=why):
            recording(recorded, **more)
    render.set_size(1920, 1080)
    with pytest.raises(SystemExit, match="a stack is for an upright film"):
        recording(recorded, stack=[[0, 0, 640]] * 2)


def test_the_steady_measure_can_be_run_on_its_own(folder, capsys):
    assert steady.main([str(folder / "a.mp4")]) == 0 and "STEADY" in capsys.readouterr().out
