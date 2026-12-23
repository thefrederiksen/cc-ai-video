"""The front door: `ccvideo cube submit <job folder>`, run again until it says DONE.

Every call is short (about eight minutes at most) and in the foreground: it moves the job on as far as it
can, saves where it got to in <job>/cube/state.json and exits 3 (PARTIAL) while the pods keep working on
their own. Run the same command again to carry on. Exit 0: the film passed the gate and is in the job
folder. Exit 1: it did not - the gate's report (qa.txt, qa.json) is in the job folder and the film is not.

NO FREE GPU IS A WAIT, NOT A FAILURE. RunPod often has none for a few minutes. The job then keeps
asking, says how long it has waited and how long it will, and after gpu_wait_minutes (job.json, 30 by
default) of asking stops with exit 4: nothing is running and nothing failed, and the same command waits
again. Until 22 Dec 2026 three answers of "none free", 45 seconds in all, marked the job failed for good.

TRYING AGAIN needs no hand on state.json. A job whose files changed since its last try starts afresh by
itself, so an old film is never given for new inputs. A job that failed with the same files is tried again
with `ccvideo cube submit <job folder> --retry`; the pieces already home are kept.

A CAP OF ITS OWN: `--cap DOLLARS` is what the job's pods may cost from this call on, pods already running
counted by their whole lifetime. A pod that does not fit is not rented, or ended at once when RunPod's real rate
turns out not to fit. Without --cap only the daily cap holds.

How a job goes:
  1. the job folder is checked here, before anything is rented (job.py);
  2. pods are rented (pods.py: the $10 daily cap, a lifetime on every pod, only cube-* pods);
  3. each pod that comes up gets the job folder and takes the next CHUNK of pieces to capture; a pod
     that finishes takes another, so fewer pods than planned only makes the job slower;
  4. finished pieces come home to <job>/cube/pieces as they finish;
  5. when every piece exists, one pod joins them, levels the narration once and runs the full gate;
  6. the film comes home only if the gate passed. Every pod is terminated and booked.

`ccvideo cube stop <job folder>` terminates every pod of a job at once.
"""
import hashlib
import json
import shutil
import time

from . import pods
from .job import bounds, load
from ..shell import probe

PARTIAL = 3
NO_GPU = 4
CALL_SECONDS = 480
POLL_SECONDS = 20
GPU_WAIT_MINUTES = 30
DUD_PODS = 3             # this many pods rented that never started, and the job stops
BOOT_MINUTES = 7         # the slowest good pod on record took 4:40, on a community host (Dec 2026), the image's download included
CHUNK_ATTEMPTS = 2
EXCLUDE = ("./cube", "./pieces", "./qa.txt", "./qa.json")


def state_path(folder):
    return folder / "cube" / "state.json"


def save(folder, st):
    p = state_path(folder)
    p.parent.mkdir(exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=1))
    tmp.replace(p)


def fingerprint(folder, job):
    """The SHA-256 of every file the pods are sent, names included: what a try was made FROM."""
    skip = {e[2:] for e in EXCLUDE} | {job["out"]}
    total = hashlib.sha256()
    for f in sorted(folder.rglob("*"), key=lambda p: p.relative_to(folder).as_posix()):
        name = f.relative_to(folder)
        if not f.is_file() or name.parts[0] in skip:
            continue
        one = hashlib.sha256()
        with open(f, "rb") as fh:
            for block in iter(lambda: fh.read(1 << 20), b""):
                one.update(block)
        total.update(("%s %s\n" % (one.hexdigest(), name.as_posix())).encode("utf-8"))
    return total.hexdigest()


def plan(folder, job):
    total = probe(folder / job["narration"])["duration"]
    pieces = bounds(total, float(job["piece_seconds"]))
    per = int(job.get("pieces_per_chunk", 2))
    chunks = [{"first": a, "last": min(a + per, len(pieces)) - 1, "status": "waiting", "attempts": 0}
              for a in range(0, len(pieces), per)]
    want = int(job.get("pods", min(6, len(chunks))))
    return {"job": job["job"], "pieces": len(pieces), "seconds": total, "chunks": chunks, "pods": [],
            "want_pods": max(1, want), "rents": 0, "duds": 0, "phase": "capture", "t0": time.time(),
            "pod_minutes": int(job.get("pod_minutes", 90)), "out": job["out"], "gpu_waited": 0.0,
            "gpu_wait_minutes": float(job.get("gpu_wait_minutes", GPU_WAIT_MINUTES)),
            "inputs": fingerprint(folder, job)}


def begin(folder, job, retry=False):
    """The state to work from: a new one, the one in progress, or a new try of one that ended."""
    p = state_path(folder)
    if not p.exists():
        return plan(folder, job)
    st = json.loads(p.read_text())
    st.setdefault("gpu_waited", 0.0)             # a state begun before 22 Dec 2026 has none of these
    st.setdefault("duds", 0)
    st.setdefault("gpu_wait_minutes", float(job.get("gpu_wait_minutes", GPU_WAIT_MINUTES)))
    # Such a state does not say which files it was made from either, and that has no default: taking today's files
    # for them handed an old film back for new ones. Unknown is treated as changed.
    known = "inputs" in st
    if not known or st["inputs"] != fingerprint(folder, job):
        if live(st):
            raise SystemExit(("the files of %s changed while its pods are working on the old ones: " if known else
                              "%s does not say which files its pods are working on (begun by an older ccvideo): ")
                             % st["job"] + "`ccvideo cube stop %s`, then submit again" % folder)
        pods.say(("the job's files changed since its last try (%s): starting afresh" if known else
                  "the job's last try (%s) does not say which files it was made from: starting afresh") % st["phase"])
        set_aside(folder, st)
        return plan(folder, job)
    if st["phase"] == "failed" and retry:
        pods.say("trying the failed job again; %d of %d chunks are already home"
                 % (sum(1 for c in st["chunks"] if c["status"] == "done"), len(st["chunks"])))
        fresh = plan(folder, job)
        for new, old in zip(fresh["chunks"], st["chunks"]):
            if old["status"] == "done":
                new["status"] = "done"
        fresh["earlier_cost"] = st.get("earlier_cost", 0) + sum(x.get("cost", 0) for x in st["pods"])
        for name in ("qa.txt", "qa.json"):          # the last try's verdict is not this one's
            (folder / name).unlink(missing_ok=True)
        return fresh
    return st


def set_aside(folder, st):
    """Drop what a try made from other files: its pieces, its film and its gate report. Its state is
    kept beside, as cube/state-<when it began>.json."""
    shutil.rmtree(folder / "cube" / "pieces", ignore_errors=True)
    for name in (st["out"], "qa.txt", "qa.json"):
        (folder / name).unlink(missing_ok=True)
    state_path(folder).replace(folder / "cube" / ("state-%d.json" % st["t0"]))


def remote_dir(st):
    return "/job/" + st["job"]


def live(st):
    return [p for p in st["pods"] if p["status"] != "gone"]


def gone_cost(st):
    return sum(p.get("cost", 0) for p in st["pods"])


def end_pod(st, pod, why):
    try:
        pods.terminate(pod["id"])
    finally:
        cost = pods.book(pod, st["job"], why)
        pod["status"], pod["cost"] = "gone", cost
        pods.say("terminated %s (%s): $%.3f" % (pod["name"], why, cost))


def pods_wanted(st):
    """How many pods there is work for: want_pods while a chunk waits, one for the join once every
    piece is home, and none to add while other pods finish the last chunks."""
    states = [c["status"] for c in st["chunks"]]
    if "waiting" in states:
        return st["want_pods"]
    return 1 if all(s == "done" for s in states) else 0


def rent_more(st, cap=None):
    """Rent the pods there is work for. False when RunPod had none free, True otherwise. `cap`: what every pod of the
    job, gone or live, may cost together."""
    while len(live(st)) < pods_wanted(st) and st["duds"] < DUD_PODS:
        left = None if cap is None else cap - gone_cost(st) - sum(x["rate"] * x["life_min"] / 60 for x in live(st))
        pod = pods.rent(st["job"], st["rents"] + 1, st["pod_minutes"], left)
        if not pod:
            return False
        st["rents"] += 1
        st["gpu_waited"] = 0.0
        pod["status"] = "booting"
        st["pods"].append(pod)
    return True


def wait_for_gpu(st):
    """Say how long the job has been without any GPU. True when it has waited as long as it may."""
    most = st["gpu_wait_minutes"] * 60
    if st["gpu_waited"] >= most:
        return True
    pods.say("NO FREE GPU at RunPod: waited %d:%02d of at most %g min, asking again in %d s"
             % (st["gpu_waited"] // 60, st["gpu_waited"] % 60, st["gpu_wait_minutes"], POLL_SECONDS))
    return False


def boot(st, folder, pod):
    if pods.reach(pod):
        pods.say("%s ready %ds after rent; sending the job" % (pod["name"], pod["ready_s"]))
        pods.send_folder(pod, folder, remote_dir(st), EXCLUDE)
        pod["status"] = "idle"
    elif time.time() - pod["t0"] > min(BOOT_MINUTES, pod["life_min"]) * 60:
        # The lifetime is held by the container itself, and this one never came up: nothing else would end the pod.
        st["duds"] += 1
        end_pod(st, pod, "never started")


def log_of(chunk):
    return "/job/cap-%03d-%03d.log" % (chunk["first"], chunk["last"])


def give_work(st, pod):
    chunk = next((c for c in st["chunks"] if c["status"] == "waiting"), None)
    if not chunk:
        return
    cmd = ("export CCVIDEO_WHOLE_MACHINE=1; ccvideo cube capture %s %d %d; echo CUBE-EXIT $?"
           % (remote_dir(st), chunk["first"], chunk["last"]))
    pods.start_on_pod(pod, cmd, log_of(chunk))
    chunk.update(status="capturing", pod=pod["id"], attempts=chunk["attempts"] + 1)
    pod["status"] = "capturing"
    pods.say("%s captures pieces %d-%d" % (pod["name"], chunk["first"], chunk["last"]))


def exit_code(pod, log):
    """The CUBE-EXIT code at the end of a log on the pod, or None while it is still running."""
    code, out = pods.on_pod(pod, "tail -n 40 %s 2>/dev/null" % log, timeout=60)
    for line in reversed(out.splitlines()):
        if line.startswith("CUBE-EXIT "):
            return int(line.split()[1]), out
    return None, out


def check_capture(st, folder, pod):
    chunk = next(c for c in st["chunks"] if c.get("pod") == pod["id"] and c["status"] == "capturing")
    code, out = exit_code(pod, log_of(chunk))
    if code is None:
        return
    pod["status"] = "idle"
    if code != 0:
        pods.say("pieces %d-%d FAILED on %s:\n%s" % (chunk["first"], chunk["last"], pod["name"], out[-800:]))
        chunk["status"] = "waiting" if chunk["attempts"] < CHUNK_ATTEMPTS else "failed"
        return
    home = folder / "cube" / "pieces"
    home.mkdir(parents=True, exist_ok=True)
    for i in range(chunk["first"], chunk["last"] + 1):
        name = "p%03d.mp4" % i
        pods.scp(pod, "%s/pieces/%s" % (remote_dir(st), name), home / name, up=False)
    chunk["status"] = "done"
    pods.say("pieces %d-%d home from %s" % (chunk["first"], chunk["last"], pod["name"]))


def start_join(st, folder):
    pod = next((p for p in live(st) if p["status"] == "idle"), None)
    if not pod:
        return
    _, listing = pods.on_pod(pod, "ls %s/pieces 2>/dev/null" % remote_dir(st))
    there = set(listing.split())
    pods.on_pod(pod, "mkdir -p %s/pieces" % remote_dir(st))
    for i in range(st["pieces"]):
        name = "p%03d.mp4" % i
        if name not in there:
            pods.scp(pod, folder / "cube" / "pieces" / name, "%s/pieces/%s" % (remote_dir(st), name), up=True)
    pods.start_on_pod(pod, "export CCVIDEO_WHOLE_MACHINE=1; ccvideo cube join %s; echo CUBE-EXIT $?"
                      % remote_dir(st), "/job/join.log")
    pod["status"], st["phase"], st["joiner"] = "joining", "join", pod["id"]
    for other in live(st):
        if other["id"] != pod["id"]:
            end_pod(st, other, "capture done")
    pods.say("%s joins the film and runs the gate" % pod["name"])


def check_join(st, folder):
    pod = next(p for p in live(st) if p["id"] == st["joiner"])
    code, out = exit_code(pod, "/job/join.log")
    if code is None:
        return
    for name in ("qa.txt", "qa.json"):
        try:
            pods.scp(pod, "%s/%s" % (remote_dir(st), name), folder / name, up=False)
        except Exception:
            pass
    if code == 0:
        pods.scp(pod, "%s/%s" % (remote_dir(st), st["out"]), folder / st["out"], up=False)
        st["phase"] = "passed"
    else:
        pods.say("the join or the gate failed:\n%s" % out[-1500:])
        st["phase"], st["why"] = "failed", "the join or the gate failed"
    end_pod(st, pod, st["phase"])


def finish(st, folder):
    cost = st.get("earlier_cost", 0) + sum(p.get("cost", 0) for p in st["pods"])
    minutes = (time.time() - st["t0"]) / 60
    qa = folder / "qa.txt"
    if qa.exists():
        print(qa.read_text().rstrip())
    if st["phase"] == "passed":
        print("DONE: %s passed the gate - %s, %.0f min, $%.2f" % (st["out"], folder / st["out"], minutes, cost))
        return 0
    print("NOT DONE: %s did not pass (%s) - no film was brought home. %.0f min, $%.2f"
          % (st["out"], st.get("why", st["phase"]), minutes, cost))
    print("Change the job's files and submit again, or try the same files again: "
          "ccvideo cube submit %s --retry" % folder)
    return 1


def submit(folder, retry=False, cap=None):
    folder, job = load(folder)
    st = begin(folder, job, retry)
    if st["phase"] in ("passed", "failed"):
        return finish(st, folder)
    cap = None if cap is None else cap + gone_cost(st)       # the cap is for what comes; those pods are paid
    deadline = time.time() + CALL_SECONDS
    try:
        while True:
            pods.say("spent today $%.2f of $%.2f" % (pods.guard(), pods.DAILY_CAP))
            no_gpu = False
            if st["phase"] == "capture":
                no_gpu = not rent_more(st, cap)
                for pod in live(st):
                    if pod["status"] == "booting":
                        boot(st, folder, pod)
                    elif pod["status"] == "capturing":
                        check_capture(st, folder, pod)
                    if pod["status"] == "idle":
                        give_work(st, pod)
                if any(c["status"] == "failed" for c in st["chunks"]):
                    st["phase"], st["why"] = "failed", "a chunk of the film failed twice"
                    for pod in live(st):
                        end_pod(st, pod, "a chunk failed twice")
                elif all(c["status"] == "done" for c in st["chunks"]):
                    start_join(st, folder)
                for pod in live(st):          # nothing left for an idle pod to capture
                    if st["phase"] == "capture" and pod["status"] == "idle" and \
                            not any(c["status"] == "waiting" for c in st["chunks"]) and \
                            sum(1 for x in live(st) if x["status"] == "idle") > 1:
                        end_pod(st, pod, "no work left")
                if st["phase"] == "capture" and not live(st) and st["duds"] >= DUD_PODS:
                    st["phase"], st["why"] = "failed", "%d pods were rented and never started" % st["duds"]
            elif st["phase"] == "join":
                check_join(st, folder)
            save(folder, st)
            if st["phase"] in ("passed", "failed"):
                return finish(st, folder)
            alone = no_gpu and not live(st)
            if alone and wait_for_gpu(st):
                print("NO GPU: RunPod had none free in %g minutes of asking. Nothing is running and the job has "
                      "not failed; run the same command again to go on waiting." % st["gpu_wait_minutes"], flush=True)
                st["gpu_waited"] = 0.0
                return NO_GPU
            if time.time() > deadline:
                done = sum(1 for c in st["chunks"] if c["status"] == "done")
                print("PARTIAL: %s - %d of %d chunks home, %d pod(s) working. Run the same command again "
                      "to carry on." % (st["phase"], done, len(st["chunks"]), len(live(st))), flush=True)
                return PARTIAL
            asleep = time.time()
            time.sleep(POLL_SECONDS)
            if alone:
                st["gpu_waited"] += time.time() - asleep
    finally:
        save(folder, st)


def stop(folder):
    folder, job = load(folder)
    p = state_path(folder)
    if not p.exists():
        print("no cube state for %s - nothing rented" % folder)
        return 0
    st = json.loads(p.read_text())
    for pod in live(st):
        end_pod(st, pod, "stopped by hand")
    if st["phase"] not in ("passed", "failed"):
        st["phase"], st["why"] = "failed", "stopped by hand"
    save(folder, st)
    print("every pod of %s terminated" % st["job"])
    return 0


def status(folder):
    folder, job = load(folder)
    p = state_path(folder)
    if not p.exists():
        print("not submitted")
        return 0
    st = json.loads(p.read_text())
    print("%s: %s, %d pieces in %d chunks (%s)" % (st["job"], st["phase"], st["pieces"], len(st["chunks"]),
          ", ".join("%d-%d %s" % (c["first"], c["last"], c["status"]) for c in st["chunks"])))
    for pod in st["pods"]:
        print("  %s %s %s $%.2f/h" % (pod["name"], pod["status"], pod.get("where", ""), pod["rate"]))
    return 0
