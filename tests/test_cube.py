"""The video cube's front door: the job check, the plan, the daily cap and the whole-machine switch.

Nothing here rents a pod: RunPod is replaced by a stub that records what would have been asked.
"""
import json
import subprocess

import pytest

from ccvideo import budget
from ccvideo.cube import job as cubejob
from ccvideo.cube import pods, submit


def tone(path, seconds):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=220:duration=%g" % seconds,
                    "-ar", "48000", str(path)], check=True)


@pytest.fixture
def folder(tmp_path):
    tone(tmp_path / "narration.wav", 150)
    (tmp_path / "page.html").write_text("<html></html>")
    (tmp_path / "script.txt").write_text("TEXT:\nhello\n")
    (tmp_path / "job.json").write_text(json.dumps({
        "job": "t-1", "kind": "page-capture", "page": "page.html", "narration": "narration.wav",
        "script": "script.txt", "target": "youtube-master", "fps": 30, "piece_seconds": 60, "out": "t.mp4"}))
    return tmp_path


def rewrite(folder, **change):
    j = json.loads((folder / "job.json").read_text())
    for k, v in change.items():
        if v is None:
            j.pop(k)
        else:
            j[k] = v
    (folder / "job.json").write_text(json.dumps(j))


def test_a_complete_job_folder_is_accepted(folder):
    f, j = cubejob.load(folder)
    assert j["job"] == "t-1" and f == folder.resolve()


def test_a_job_without_its_script_is_refused_before_anything_is_rented(folder):
    """No script means the hear-back skips, and a skip is not a pass."""
    rewrite(folder, script=None)
    with pytest.raises(SystemExit, match="no 'script'"):
        cubejob.load(folder)


def test_a_missing_file_an_unknown_kind_and_an_unknown_target_are_all_named(folder):
    (folder / "page.html").unlink()
    rewrite(folder, kind="slideshow", target="vhs")
    with pytest.raises(SystemExit) as e:
        cubejob.load(folder)
    text = str(e.value)
    assert "page 'page.html' is not in the folder" in text
    assert "kind 'slideshow'" in text and "target 'vhs'" in text


def test_pieces_cover_the_whole_film_and_the_last_one_is_short():
    assert cubejob.bounds(150.0, 60) == [(0, 60), (60, 120), (120, 150.0)]
    assert cubejob.bounds(120.0, 60) == [(0, 60), (60, 120.0)]


def test_the_plan_cuts_the_film_into_chunks_of_two_pieces(folder):
    f, j = cubejob.load(folder)
    st = submit.plan(f, j)
    assert st["pieces"] == 3
    assert [(c["first"], c["last"]) for c in st["chunks"]] == [(0, 1), (2, 2)]
    assert st["want_pods"] == 2 and st["phase"] == "capture"


class FakeRunPod:
    def __init__(self, running=(), free=True):
        self.running, self.free, self.asked, self.terminated = list(running), free, [], []

    def __call__(self, query):
        if query.startswith("{ myself"):
            return {"myself": {"pods": self.running}}
        if "podFindAndDeployOnDemand" in query:
            self.asked.append(query)
            if not self.free:
                raise RuntimeError("There are no longer any instances available with the requested specifications")
            return {"podFindAndDeployOnDemand": {"id": "p%d" % len(self.asked), "costPerHr": 0.34,
                                                 "machine": {"gpuDisplayName": "RTX 4090"}}}
        if "podTerminate" in query:
            self.terminated.append(query.split('"')[1])
            return {"podTerminate": None}
        raise AssertionError(query)


@pytest.fixture
def account(tmp_path, monkeypatch):
    monkeypatch.setattr(pods, "LEDGER", tmp_path / "ledger.json")
    key = tmp_path / "id"
    (tmp_path / "id.pub").write_text("ssh-ed25519 AAAA test")
    monkeypatch.setattr(pods, "SSH_KEY", str(key))

    def install(fake):
        monkeypatch.setattr(pods, "gql", fake)
        return fake
    return install


def test_a_pod_is_rented_with_its_lifetime_and_only_under_the_cube_name(account):
    fake = account(FakeRunPod())
    pod = pods.rent("brooks", 1, 90)
    assert pod["name"] == "cube-brooks-1-life90"
    assert 'value: "90"' in fake.asked[0] and "ssh-ed25519 AAAA test" in fake.asked[0]


def test_the_daily_cap_refuses_a_pod_whose_whole_lifetime_would_pass_it(account, monkeypatch):
    monkeypatch.setattr(pods, "DAILY_CAP", 10.0)
    # A cube pod already running at $0.89/h for a 600-minute lifetime has committed $8.90.
    account(FakeRunPod(running=[{"id": "x", "name": "cube-other-1-life600", "costPerHr": 0.89,
                                 "runtime": {"uptimeInSeconds": 60}}]))
    with pytest.raises(SystemExit, match="daily cap"):
        pods.rent("brooks", 1, 240)          # 4 h at $0.34 = $1.36 more: $10.26


def test_pods_that_are_not_the_cubes_neither_count_nor_get_terminated(account, monkeypatch):
    monkeypatch.setattr(pods, "DAILY_CAP", 1.0)
    fake = account(FakeRunPod(running=[{"id": "n", "name": "narrate-voice", "costPerHr": 5.0,
                                        "runtime": {"uptimeInSeconds": 36000}}]))
    assert pods.guard() == 0
    assert fake.terminated == []


def test_reaching_the_cap_terminates_every_cube_pod(account, monkeypatch):
    monkeypatch.setattr(pods, "DAILY_CAP", 1.0)
    fake = account(FakeRunPod(running=[{"id": "a", "name": "cube-j-1-life90", "costPerHr": 0.89,
                                        "runtime": {"uptimeInSeconds": 7200}}]))
    with pytest.raises(SystemExit, match="DAILY CAP"):
        pods.guard()
    assert fake.terminated == ["a"]


def test_a_full_market_rents_nothing_and_says_so(account):
    account(FakeRunPod(free=False))
    assert pods.rent("brooks", 1, 90) is None


def test_booked_spend_counts_against_the_cap_the_same_day(account):
    account(FakeRunPod())
    pod = {"id": "p", "name": "cube-j-1-life90", "rate": 0.60, "t0": __import__("time").time() - 3600}
    cost = pods.book(pod, "j", "done")
    assert 0.59 < cost < 0.61
    assert pods.booked_today() == pytest.approx(cost)


def test_ccvideo_takes_every_core_only_inside_the_cube(monkeypatch):
    monkeypatch.setattr(budget, "available", lambda: 10)
    monkeypatch.delenv("CCVIDEO_WHOLE_MACHINE", raising=False)
    assert budget.cores() == 5
    monkeypatch.setenv("CCVIDEO_WHOLE_MACHINE", "1")
    assert budget.cores() == 10


def test_a_failing_step_on_the_pod_reports_its_own_failure(tmp_path):
    """The detached line is run by a login shell first (ssh), then by bash -c. Here a local shell
    plays the pod: the exit the log ends on must be the STEP's, not the shell's previous line's."""
    log = tmp_path / "step.log"
    line = pods.detached("false; echo CUBE-EXIT $?", str(log))
    subprocess.run(["bash", "-c", "true; " + line.replace("&", "") ], check=True)
    assert log.read_text().strip().splitlines()[-1] == "CUBE-EXIT 1"


def test_a_film_that_failed_the_gate_is_never_brought_home(tmp_path, monkeypatch):
    fetched, ended = [], []
    pod = {"id": "j", "name": "cube-t-1-life60", "rate": 0.3, "t0": 0, "status": "joining"}
    st = {"job": "t", "joiner": "j", "pods": [pod], "out": "t.mp4", "phase": "join"}
    monkeypatch.setattr(pods, "on_pod", lambda p, c, timeout=0: (0, "GATE FAIL\nCUBE-EXIT 1\n"))
    monkeypatch.setattr(pods, "scp", lambda p, src, dst, up: fetched.append(str(src)))
    monkeypatch.setattr(submit, "end_pod", lambda s, p, why: ended.append(why))
    submit.check_join(st, tmp_path)
    assert st["phase"] == "failed" and ended == ["failed"]
    assert not any(f.endswith("t.mp4") for f in fetched)
    assert any(f.endswith("qa.txt") for f in fetched)
