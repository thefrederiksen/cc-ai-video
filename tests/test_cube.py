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
    def __init__(self, running=(), free=True, real=0.34):
        self.running, self.free, self.asked, self.terminated, self.real = list(running), free, [], [], real

    def __call__(self, query):
        if query.startswith("{ myself"):
            return {"myself": {"pods": self.running}}
        if "podFindAndDeployOnDemand" in query:
            self.asked.append(query)
            if not self.free:
                raise RuntimeError("There are no longer any instances available with the requested specifications")
            return {"podFindAndDeployOnDemand": {"id": "p%d" % len(self.asked), "costPerHr": self.real,
                                                 "machine": {"gpuDisplayName": "RTX 4090"}}}
        if "podTerminate" in query:
            self.terminated.append(query.split('"')[1])
            return {"podTerminate": None}
        raise AssertionError(query)


@pytest.fixture
def account(tmp_path_factory, monkeypatch):
    tmp_path = tmp_path_factory.mktemp("account")     # beside the job folder, never in it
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


def test_a_pod_whose_real_rate_passes_the_daily_cap_is_ended_at_once_and_booked(account, monkeypatch):
    """RunPod offered $0.34/h and answered $3.00/h: the pod was kept after a check that had used $0.34."""
    monkeypatch.setattr(pods, "DAILY_CAP", 2.0)
    fake = account(FakeRunPod(real=3.0))
    with pytest.raises(SystemExit, match=r"real rate of \$3.00/h .* over the \$2.00 daily cap; terminated at once"):
        pods.rent("brooks", 1, 60)
    assert fake.terminated == ["p1"] and len(fake.asked) == 1
    row, = pods.ledger()["days"][pods.today()]
    assert row["pod"] == "p1" and row["rate"] == 3.0 and row["why"] == "refused at its real rate"


def test_a_job_with_a_cap_of_its_own_never_keeps_a_pod_that_does_not_fit_it(account):
    fake = account(FakeRunPod(real=3.0))
    with pytest.raises(SystemExit, match=r"over the \$1.90 left of the job's own cap"):
        pods.rent("film", 1, 60, left=1.90)
    assert fake.terminated == ["p1"]
    fake = account(FakeRunPod(real=3.0))
    assert pods.rent("film", 1, 60)["rate"] == 3.0 and fake.terminated == [], "without one the $10 a day still holds alone"


def test_a_job_with_little_left_is_never_offered_the_dear_pods_and_with_less_nothing_is_asked(account):
    fake = account(FakeRunPod(free=False))
    assert pods.rent("film", 1, 60, left=0.40) is None
    assert len(fake.asked) == 3 and not any("SECURE" in q and "4090" in q for q in fake.asked), "$0.89 does not fit $0.40"
    fake.asked.clear()
    with pytest.raises(SystemExit, match="refused by the job's own cap: \\$0.20 is left"):
        pods.rent("film", 1, 60, left=0.20)
    assert fake.asked == []


def test_a_pod_that_cannot_be_ended_is_named_for_a_person_to_end(account, monkeypatch):
    account(FakeRunPod(real=3.0))
    monkeypatch.setattr(pods, "terminate", lambda i: (_ for _ in ()).throw(RuntimeError("no answer")))
    with pytest.raises(SystemExit, match="p1 .* COULD NOT BE TERMINATED"):
        pods.rent("film", 1, 60, left=1.0)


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
    subprocess.run(["bash", "-c", "true; " + line.rstrip("& ")], check=True)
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


# ---- no free GPU, and trying again ----------------------------------------------------------------

@pytest.fixture
def clock(monkeypatch):
    """time.time and time.sleep of the front door, with no real waiting."""
    class Clock:
        t = 1_000_000.0
        slept = []

        def time(self):
            return self.t

        def sleep(self, s):
            self.slept.append(s)
            self.t += s
    c = Clock()
    c.slept = []
    monkeypatch.setattr(submit.time, "time", c.time)
    monkeypatch.setattr(submit.time, "sleep", c.sleep)
    return c


@pytest.fixture
def working(account, monkeypatch, folder):
    """RunPod and its pods played by stand-ins: a rented pod is ready at once and captures at once."""
    def install(fake, gate=0):
        account(fake)
        monkeypatch.setattr(pods, "reach", lambda pod: pod.setdefault("ready_s", 1) == 1)
        monkeypatch.setattr(pods, "send_folder", lambda *a, **k: None)
        monkeypatch.setattr(pods, "start_on_pod", lambda *a, **k: None)
        monkeypatch.setattr(pods, "on_pod", lambda pod, c, timeout=0: (
            0, "" if c.startswith(("ls", "mkdir")) else "CUBE-EXIT %d" % (gate if "join.log" in c else 0)))
        monkeypatch.setattr(pods, "scp", lambda pod, src, dst, up: None if up else dst.write_text("x"))
        return fake
    return install


def state(folder):
    return json.loads(submit.state_path(folder).read_text())


def test_no_free_gpu_is_a_visible_bounded_wait_and_never_a_failed_job(working, clock, folder, capsys):
    """22 Dec 2026: three answers of "none free" in 45 seconds marked the job failed for good."""
    fake = working(FakeRunPod(free=False))
    rewrite(folder, gpu_wait_minutes=20)
    codes = [submit.submit(folder) for _ in range(3)]
    assert codes == [submit.PARTIAL, submit.PARTIAL, submit.NO_GPU]
    said = capsys.readouterr().out
    assert "NO FREE GPU at RunPod: waited 0:00 of at most 20 min" in said
    assert "has not failed; run the same command again" in said
    assert 19 * 60 <= sum(clock.slept) <= 21 * 60
    assert state(folder)["phase"] == "capture" and fake.terminated == []


def test_the_same_command_after_a_wait_ran_out_waits_again_and_renders_when_a_gpu_is_free(working, clock, folder):
    fake = working(FakeRunPod(free=False))
    rewrite(folder, gpu_wait_minutes=1)
    assert submit.submit(folder) == submit.NO_GPU
    fake.free = True
    assert submit.submit(folder) == 0
    assert (folder / "t.mp4").exists() and state(folder)["phase"] == "passed"


def test_a_gpu_that_comes_free_during_the_wait_is_taken_and_the_wait_starts_at_zero_again(working, clock, folder):
    fake = working(FakeRunPod(free=False))
    real = clock.sleep

    def sleep(s):
        real(s)
        fake.free = len(clock.slept) >= 5
    submit.time.sleep = sleep
    assert submit.submit(folder) == 0
    assert state(folder)["gpu_waited"] == 0


def test_the_cap_counts_the_pods_that_run_by_their_lifetime_and_not_those_already_paid(working, clock, folder):
    fake = working(FakeRunPod())
    rewrite(folder, pod_minutes=60)                       # two chunks: two pods of $0.34 are wanted
    with pytest.raises(SystemExit, match="refused by the job's own cap: \\$0.16 is left"):
        submit.submit(folder, cap=0.50)
    assert len(fake.asked) == 1 and [p["status"] for p in state(folder)["pods"]] == ["booting"]
    st = {"job": "t", "chunks": [{"status": "waiting"}], "want_pods": 1, "duds": 0, "rents": 1, "gpu_waited": 0, "pod_minutes": 60,
          "pods": [{"status": "gone", "cost": 0.3}]}
    assert submit.rent_more(st, 0.35 + submit.gone_cost(st)), "a new cap is for what comes"
    st["pods"][-1].update(status="gone", cost=0.2)
    with pytest.raises(SystemExit, match="own cap"):
        submit.rent_more(st, 0.35 + 0.3)


def test_an_error_that_is_not_about_stock_is_raised_not_waited_for(working, clock, folder, monkeypatch):
    working(FakeRunPod())

    def broken(query):
        if query.startswith("{ myself"):
            return {"myself": {"pods": []}}
        raise RuntimeError("RunPod API error: Unauthorized")
    monkeypatch.setattr(pods, "gql", broken)
    with pytest.raises(RuntimeError, match="Unauthorized"):
        submit.submit(folder)
    assert clock.slept == []


def test_pods_that_never_start_stop_the_job_after_three_and_a_retry_needs_no_hand_on_the_state(
        working, clock, folder, monkeypatch, capsys):
    working(FakeRunPod())
    rewrite(folder, pods=1)
    monkeypatch.setattr(pods, "reach", lambda pod: False)
    codes = []
    while not codes or codes[-1] == submit.PARTIAL:
        codes.append(submit.submit(folder))
        assert len(codes) < 20
    assert codes[-1] == 1 and state(folder)["duds"] == 3
    assert "3 pods were rented and never started" in capsys.readouterr().out
    assert submit.submit(folder) == 1, "without --retry a failed job stays failed: it never spends by itself"
    monkeypatch.setattr(pods, "reach", lambda pod: pod.setdefault("ready_s", 1) == 1)
    assert submit.submit(folder, retry=True) == 0


def test_a_pod_that_never_starts_costs_no_more_than_its_lifetime(working, clock, folder, monkeypatch):
    """Its lifetime is held inside a container that never came up: a pod with 9 minutes to live was paid for 13."""
    working(FakeRunPod())
    rewrite(folder, pods=1, pod_minutes=4)
    monkeypatch.setattr(pods, "reach", lambda pod: False)
    while submit.submit(folder) == submit.PARTIAL:
        pass
    ended = pods.ledger()["days"][pods.today()]
    assert len(ended) == 3 and all(4 <= row["minutes"] < 5 for row in ended), [row["minutes"] for row in ended]


def test_a_pod_that_does_not_start_is_given_up_a_little_after_the_slowest_good_one(working, clock, folder, monkeypatch):
    """Good pods were ready after 148 to 280 s, the slowest on community hosts. One that never started was paid for its whole lifetime."""
    working(FakeRunPod())
    rewrite(folder, pods=1, pod_minutes=60)
    monkeypatch.setattr(pods, "reach", lambda pod: clock.t - pod["t0"] >= 280 and pod.setdefault("ready_s", 280) > 0)
    assert submit.submit(folder) == 0 and state(folder)["duds"] == 0, "the slowest good one is waited for"
    submit.state_path(folder).unlink()
    pods.LEDGER.unlink()
    monkeypatch.setattr(pods, "reach", lambda pod: False)
    while submit.submit(folder) == submit.PARTIAL:
        pass
    ended = pods.ledger()["days"][pods.today()]
    assert len(ended) == 3 and all(7 <= row["minutes"] < 8 for row in ended), [row["minutes"] for row in ended]


def test_a_machine_without_the_resources_is_no_stock_and_the_next_offer_is_tried(account):
    fake = account(FakeRunPod())
    real = fake.__call__
    asked = []

    def first_refused(query):
        if "podFindAndDeployOnDemand" in query:
            asked.append(query)
            if len(asked) == 1:
                raise RuntimeError('RunPod API error: [{"message": "This machine does not have the resources to deploy your pod. '
                                   'Please try a different machine", "path": ["podFindAndDeployOnDemand"]}]')
        return real(query)
    account(first_refused)
    assert pods.rent("t", 1, 60)["id"] == "p1"
    assert len(asked) == 2 and pods.OFFERS[1][1] in asked[1]


def test_a_retry_keeps_the_pieces_already_home(working, clock, folder):
    fake = working(FakeRunPod(), gate=1)
    assert submit.submit(folder) == 1
    first = len(fake.asked)
    assert not (folder / "t.mp4").exists()
    working(fake, gate=0)
    assert submit.submit(folder, retry=True) == 0
    assert len(fake.asked) == first + 1, "only the join was left: one pod"
    assert state(folder)["earlier_cost"] >= 0


def test_new_files_start_the_job_afresh_so_an_old_film_is_never_given_for_them(working, clock, folder):
    working(FakeRunPod())
    assert submit.submit(folder) == 0
    assert submit.submit(folder) == 0, "nothing changed: the film is there already"
    (folder / "t.mp4").write_text("the old film")
    (folder / "page.html").write_text("<html>new</html>")
    assert submit.submit(folder) == 0
    assert (folder / "t.mp4").read_text() == "x"
    assert len(list((folder / "cube").glob("state-*.json"))) == 1


def test_files_changed_while_pods_work_are_refused(working, clock, folder, monkeypatch):
    working(FakeRunPod())
    monkeypatch.setattr(pods, "reach", lambda pod: False)
    monkeypatch.setattr(submit, "CALL_SECONDS", 1)
    assert submit.submit(folder) == submit.PARTIAL
    (folder / "page.html").write_text("<html>new</html>")
    with pytest.raises(SystemExit, match="cube stop"):
        submit.submit(folder)


@pytest.fixture
def older(working, clock, folder):
    """A job an older ccvideo tried: its state has none of the fields added on 22 Dec 2026, `inputs` among them."""
    def make(gate):
        fake = working(FakeRunPod(), gate=gate)
        submit.submit(folder)
        st = state(folder)
        for k in ("inputs", "gpu_waited", "duds", "gpu_wait_minutes"):
            st.pop(k)
        submit.state_path(folder).write_text(json.dumps(st))
        working(fake, gate=0)
        fake.asked.clear()
        return fake
    return make


def test_a_passed_job_that_does_not_say_what_it_was_made_from_never_hands_back_its_old_film(older, folder, capsys):
    fake = older(gate=0)
    (folder / "t.mp4").write_text("the old film")
    (folder / "page.html").write_text("<html>new</html>")
    assert submit.submit(folder) == 0
    assert (folder / "t.mp4").read_text() == "x" and fake.asked, "it was made again, not handed back"
    assert "does not say which files it was made from: starting afresh" in capsys.readouterr().out
    assert "inputs" in state(folder) and len(list((folder / "cube").glob("state-*.json"))) == 1


def test_a_failed_job_that_does_not_say_what_it_was_made_from_keeps_no_piece_on_a_retry(older, folder, monkeypatch):
    older(gate=1)
    piece = folder / "cube" / "pieces" / "p000.mp4"
    piece.write_text("the old piece")
    (folder / "page.html").write_text("<html>new</html>")
    assert submit.submit(folder, retry=True) == 0
    assert piece.read_text() == "x"


def test_a_job_that_does_not_say_what_its_live_pods_are_working_on_is_refused_and_can_be_stopped(older, folder):
    fake = older(gate=0)
    st = state(folder)
    st["phase"], st["pods"][0]["status"] = "capture", "capturing"
    submit.state_path(folder).write_text(json.dumps(st))
    with pytest.raises(SystemExit, match="does not say which files .* cube stop"):
        submit.submit(folder)
    assert fake.asked == [] and "inputs" not in state(folder)
    assert submit.stop(folder) == 0 and submit.submit(folder) == 0
