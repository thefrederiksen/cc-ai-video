"""The front door: `ccvideo cube submit <job folder>`, run again until it says DONE.

Every call is short (about eight minutes at most) and in the foreground: it moves the job on as far as it
can, saves where it got to in <job>/cube/state.json and exits 3 (PARTIAL) while the pods keep working on
their own. Run the same command again to carry on. Exit 0: the film passed the gate and is in the job
folder. Exit 1: it did not - the gate's report (qa.txt, qa.json) is in the job folder and the film is not.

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
import json
import time

from . import pods
from .job import bounds, load
from ..shell import probe

PARTIAL = 3
CALL_SECONDS = 480
BOOT_MINUTES = 15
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


def plan(folder, job):
    total = probe(folder / job["narration"])["duration"]
    pieces = bounds(total, float(job["piece_seconds"]))
    per = int(job.get("pieces_per_chunk", 2))
    chunks = [{"first": a, "last": min(a + per, len(pieces)) - 1, "status": "waiting", "attempts": 0}
              for a in range(0, len(pieces), per)]
    want = int(job.get("pods", min(6, len(chunks))))
    return {"job": job["job"], "pieces": len(pieces), "seconds": total, "chunks": chunks, "pods": [],
            "want_pods": max(1, want), "rents": 0, "phase": "capture", "t0": time.time(),
            "pod_minutes": int(job.get("pod_minutes", 90)), "out": job["out"]}


def remote_dir(st):
    return "/job/" + st["job"]


def live(st):
    return [p for p in st["pods"] if p["status"] != "gone"]


def end_pod(st, pod, why):
    try:
        pods.terminate(pod["id"])
    finally:
        cost = pods.book(pod, st["job"], why)
        pod["status"], pod["cost"] = "gone", cost
        pods.say("terminated %s (%s): $%.3f" % (pod["name"], why, cost))


def rent_more(st):
    while len(live(st)) < st["want_pods"] and st["rents"] < st["want_pods"] + 2:
        if st["phase"] == "capture" and not any(c["status"] == "waiting" for c in st["chunks"]):
            return
        st["rents"] += 1
        pod = pods.rent(st["job"], st["rents"], st["pod_minutes"])
        if not pod:
            pods.say("no pod free right now; carrying on with %d" % len(live(st)))
            return
        pod["status"] = "booting"
        st["pods"].append(pod)


def boot(st, folder, pod):
    if pods.reach(pod):
        pods.say("%s ready %ds after rent; sending the job" % (pod["name"], pod["ready_s"]))
        pods.send_folder(pod, folder, remote_dir(st), EXCLUDE)
        pod["status"] = "idle"
    elif time.time() - pod["t0"] > BOOT_MINUTES * 60:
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
        st["phase"] = "failed"
    end_pod(st, pod, st["phase"])


def finish(st, folder):
    cost = sum(p.get("cost", 0) for p in st["pods"])
    minutes = (time.time() - st["t0"]) / 60
    qa = folder / "qa.txt"
    if qa.exists():
        print(qa.read_text().rstrip())
    if st["phase"] == "passed":
        print("DONE: %s passed the gate - %s, %.0f min, $%.2f" % (st["out"], folder / st["out"], minutes, cost))
        return 0
    print("NOT DONE: %s did not pass (%s) - no film was brought home. %.0f min, $%.2f"
          % (st["out"], st["phase"], minutes, cost))
    return 1


def submit(folder):
    folder, job = load(folder)
    p = state_path(folder)
    st = json.loads(p.read_text()) if p.exists() else plan(folder, job)
    if st["phase"] in ("passed", "failed"):
        return finish(st, folder)
    deadline = time.time() + CALL_SECONDS
    try:
        while True:
            pods.say("spent today $%.2f of $%.2f" % (pods.guard(), pods.DAILY_CAP))
            if st["phase"] == "capture":
                rent_more(st)
                for pod in live(st):
                    if pod["status"] == "booting":
                        boot(st, folder, pod)
                    elif pod["status"] == "capturing":
                        check_capture(st, folder, pod)
                    if pod["status"] == "idle":
                        give_work(st, pod)
                if any(c["status"] == "failed" for c in st["chunks"]):
                    st["phase"] = "failed"
                    for pod in live(st):
                        end_pod(st, pod, "a chunk failed twice")
                elif all(c["status"] == "done" for c in st["chunks"]):
                    start_join(st, folder)
                    if st["phase"] == "capture" and not live(st):
                        st["want_pods"] = 1
                        rent_more(st)
                for pod in live(st):          # nothing left for an idle pod to capture
                    if st["phase"] == "capture" and pod["status"] == "idle" and \
                            not any(c["status"] == "waiting" for c in st["chunks"]) and \
                            sum(1 for x in live(st) if x["status"] == "idle") > 1:
                        end_pod(st, pod, "no work left")
                if st["phase"] == "capture" and not live(st) and st["rents"] >= st["want_pods"] + 2:
                    st["phase"] = "failed"
                    pods.say("no pod could be rented or started")
            elif st["phase"] == "join":
                check_join(st, folder)
            save(folder, st)
            if st["phase"] in ("passed", "failed"):
                return finish(st, folder)
            if time.time() > deadline:
                done = sum(1 for c in st["chunks"] if c["status"] == "done")
                print("PARTIAL: %s - %d of %d chunks home, %d pod(s) working. Run the same command again "
                      "to carry on." % (st["phase"], done, len(st["chunks"]), len(live(st))), flush=True)
                return PARTIAL
            time.sleep(20)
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
        st["phase"] = "failed"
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
