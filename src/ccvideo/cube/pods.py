"""Renting, reaching and terminating the cube's pods on RunPod, and the daily spending cap.

THE CAP: $10 a day of cube pods (owner, 2 Dec 2026). Before a pod is rented, the day's booked spend
plus the WHOLE LIFETIME of every cube pod running in the account plus the whole lifetime of the new pod
must fit under it; otherwise nothing is rented. RunPod names a pod's real rate only when it is rented: a
pod whose lifetime at THAT rate does not fit is terminated at once, booked, and the step refused. Every step checks again and terminates every cube pod
if the day's real spend reaches the cap.

A JOB'S OWN CAP: a caller with less to spend than the day's cap gives `submit --cap DOLLARS`: what this
job's pods may still cost, by the same rules. Without it only the daily cap holds.

THE LIFETIME: every pod is rented with CUBE_LIFETIME_MIN. The container exits itself at that minute and
the pod stops billing for compute, even if the machine that rented it is switched off.

ONLY PODS NAMED cube-* are ever terminated here. Other work in the account (narration pods, other
missions' pods) is never touched, and is not counted against the cube's cap.

Booked spend lives in ~/.ccvideo/cube-ledger.json on the submitting machine. Running pods are read from
the account, so pods rented from another machine count against the cap while they run; what another
machine already BOOKED does not. One submitting machine at a time is the supported setup.

The RunPod key arrives as RUNPOD_API_KEY: run under `cc-secrets run runpod-api-key -- ...`.
"""
import json
import os
import shlex
import subprocess
import time
import urllib.request
from pathlib import Path

DAILY_CAP = float(os.environ.get("CCVIDEO_CUBE_DAILY_CAP", "10.00"))
PREFIX = "cube-"
# main's latest build (.github/workflows/cube-image.yml). The image is public: everything in it is public
# already (this repository, ffmpeg, Chromium, the open whisper models) and keys arrive only at rent time.
IMAGE = os.environ.get("CCVIDEO_CUBE_IMAGE", "ghcr.io/thefrederiksen/ccvideo-cube:latest-runpod")
REGISTRY_AUTH = os.environ.get("CCVIDEO_CUBE_REGISTRY_AUTH", "")
SSH_KEY = os.environ.get("CCVIDEO_CUBE_SSH_KEY", str(Path.home() / ".ssh" / "runpod_ed25519"))
LEDGER = Path(os.environ.get("CCVIDEO_CUBE_LEDGER", str(Path.home() / ".ccvideo" / "cube-ledger.json")))
# Tried in order until one rents. Capture is processor work, so cores matter more than the GPU; the
# GPU serves the gate's hear-back. Rates are what the cap assumes until RunPod states the real one.
OFFERS = [
    ("COMMUNITY", "NVIDIA GeForce RTX 4090", 0.34),
    ("COMMUNITY", "NVIDIA RTX A5000", 0.27),
    ("SECURE", "NVIDIA GeForce RTX 4090", 0.89),
    ("SECURE", "NVIDIA RTX A5000", 0.40),
]
# How RunPod says it has none of an offer free, in lower case. Any other error is a real one.
NO_STOCK = ("no longer any instances available", "not available", "no instances", "supply_constraint",
            "does not have the resources to deploy")
MIN_VCPU = int(os.environ.get("CCVIDEO_CUBE_MIN_VCPU", "8"))
SSH_OPTS = ["-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null", "-o", "LogLevel=ERROR",
            "-o", "ConnectTimeout=20", "-o", "ServerAliveInterval=30"]


def say(msg):
    print("[%s] %s" % (time.strftime("%H:%M:%S"), msg), flush=True)


def gql(query):
    key = os.environ.get("RUNPOD_API_KEY", "")
    if not key:
        raise SystemExit("no RUNPOD_API_KEY: run under `cc-secrets run runpod-api-key -- ccvideo cube ...`")
    req = urllib.request.Request("https://api.runpod.io/graphql", data=json.dumps({"query": query}).encode(),
                                 headers={"Authorization": "Bearer " + key, "Content-Type": "application/json",
                                          "User-Agent": "ccvideo-cube/1.0"})
    with urllib.request.urlopen(req, timeout=60) as r:
        body = json.load(r)
    if body.get("errors"):
        raise RuntimeError("RunPod API error: %s" % json.dumps(body["errors"])[:500])
    return body["data"]


def today():
    return time.strftime("%Y-%m-%d")


def ledger():
    return json.loads(LEDGER.read_text()) if LEDGER.exists() else {"days": {}}


def booked_today():
    return sum(p["cost"] for p in ledger()["days"].get(today(), []))


def book(pod, job, why):
    lg = ledger()
    minutes = (time.time() - pod["t0"]) / 60
    cost = round(minutes / 60 * pod["rate"], 4)
    lg["days"].setdefault(today(), []).append({"pod": pod["id"], "name": pod["name"], "job": job, "rate": pod["rate"],
                                               "minutes": round(minutes, 1), "cost": cost, "why": why})
    LEDGER.parent.mkdir(parents=True, exist_ok=True)
    LEDGER.write_text(json.dumps(lg, indent=1))
    return cost


def running():
    """Every cube pod in the account, from any machine: [{id, name, costPerHr, uptime}]."""
    pods = gql("{ myself { pods { id name desiredStatus costPerHr runtime { uptimeInSeconds } } } }")["myself"]["pods"]
    return [p for p in pods if p["name"].startswith(PREFIX)]


def lifetime_of(name):
    """The lifetime a cube pod was rented with, from its name (cube-<job>-<n>-life<minutes>)."""
    try:
        return int(name.rsplit("-life", 1)[1])
    except (IndexError, ValueError):
        return 120


def guard():
    """Terminate every cube pod if today's real spend has reached the cap. Called before every step."""
    live = running()
    spent = booked_today() + sum(float(p["costPerHr"] or 0) * ((p.get("runtime") or {}).get("uptimeInSeconds") or 0)
                                 / 3600 for p in live)
    if spent >= DAILY_CAP:
        for p in live:
            terminate(p["id"])
        raise SystemExit("DAILY CAP: $%.2f of $%.2f spent today - every cube pod terminated" % (spent, DAILY_CAP))
    return spent


def rent(job, n, lifetime_min, left=None):
    """Rent one cube pod for `job`, or None when none is free. SystemExit when a cap forbids it. `left`: the
    dollars this job may still cost, None when it has no cap of its own."""
    committed = sum(float(p["costPerHr"] or 0) * lifetime_of(p["name"]) / 60 for p in running())
    pub = Path(SSH_KEY + ".pub").read_text().strip()
    name = "%s%s-%d-life%d" % (PREFIX, job, n, lifetime_min)
    offers = [o for o in OFFERS if left is None or o[2] * lifetime_min / 60 <= left]
    if not offers:
        raise SystemExit("refused by the job's own cap: $%.2f is left of it and the cheapest pod's lifetime of %d min "
                         "costs $%.2f" % (left, lifetime_min, min(o[2] for o in OFFERS) * lifetime_min / 60))
    for cloud, gpu, rate in offers:
        worst = booked_today() + committed + rate * lifetime_min / 60
        if worst > DAILY_CAP:
            raise SystemExit("refused by the $%.2f daily cap: booked $%.2f + running pods' lifetimes $%.2f + this "
                             "pod's lifetime $%.2f" % (DAILY_CAP, booked_today(), committed, rate * lifetime_min / 60))
        # PUBLIC_KEY explicitly: once we pass our own env list, RunPod does not add the account's key
        # (1 Dec 2026: a pod refused every ssh login for 15 minutes).
        q = ('mutation { podFindAndDeployOnDemand(input:{ cloudType: %s, gpuCount: 1, gpuTypeId: "%s", '
             'minVcpuCount: %d, name: "%s", imageName: "%s", %s'
             'env: [{key: "BENCH_LIFETIME_MIN", value: "%d"}, {key: "PUBLIC_KEY", value: "%s"}], '
             'containerDiskInGb: 60, volumeInGb: 0, ports: "22/tcp", supportPublicIp: true }) '
             '{ id costPerHr machine { gpuDisplayName location } } }'
             % (cloud, gpu, MIN_VCPU, name, IMAGE,
                ('containerRegistryAuthId: "%s", ' % REGISTRY_AUTH) if REGISTRY_AUTH else "", lifetime_min, pub))
        try:
            pod = gql(q)["podFindAndDeployOnDemand"]
        except RuntimeError as e:
            if any(w in str(e).lower() for w in NO_STOCK):
                continue
            raise
        if pod:
            rec = {"id": pod["id"], "name": name, "rate": float(pod.get("costPerHr") or rate), "t0": time.time(),
                   "where": "%s %s" % (cloud.lower(), (pod.get("machine") or {}).get("gpuDisplayName", gpu)),
                   "life_min": lifetime_min}
            say("rented %s: %s at $%.2f/h" % (name, rec["where"], rec["rate"]))
            life = rec["rate"] * lifetime_min / 60
            over = ["the $%.2f daily cap" % DAILY_CAP] if booked_today() + committed + life > DAILY_CAP else []
            over += ["the $%.2f left of the job's own cap" % left] if left is not None and life > left else []
            if over:
                try:
                    terminate(rec["id"])
                except Exception as e:
                    raise SystemExit("%s (%s) costs more than the cap allows and COULD NOT BE TERMINATED (%s): "
                                     "terminate it by hand at RunPod now" % (rec["id"], name, e))
                book(rec, job, "refused at its real rate")
                raise SystemExit("refused: at its real rate of $%.2f/h this pod's lifetime costs $%.2f, over %s; "
                                 "terminated at once" % (rec["rate"], life, " and ".join(over)))
            return rec
    return None


def terminate(pod_id):
    gql('mutation { podTerminate(input:{podId:"%s"}) }' % pod_id)


def reach(pod):
    """Fill in host/port once ssh answers. True when the pod is ready for work."""
    if not pod.get("host"):
        p = gql('{ pod(input:{podId:"%s"}) { runtime { ports { ip isIpPublic privatePort publicPort } } } }'
                % pod["id"])["pod"]
        for prt in (((p or {}).get("runtime") or {}).get("ports") or []):
            if prt["privatePort"] == 22 and prt["isIpPublic"]:
                pod["host"], pod["port"] = prt["ip"], prt["publicPort"]
        if not pod.get("host"):
            return False
    ok = subprocess.run(ssh(pod) + ["-o", "BatchMode=yes", "true"], stdin=subprocess.DEVNULL,
                        capture_output=True, timeout=90).returncode == 0
    if ok:
        pod.setdefault("ready_s", round(time.time() - pod["t0"]))
    return ok


def ssh(pod):
    return ["ssh", "-i", SSH_KEY, "-p", str(pod["port"])] + SSH_OPTS + ["root@" + pod["host"]]


def on_pod(pod, command, timeout=300):
    """Run a short command on the pod with the image's environment. (exit code, output)."""
    r = subprocess.run(ssh(pod) + [". /etc/profile.d/bench.sh 2>/dev/null; " + command], capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=timeout)
    return r.returncode, (r.stdout + r.stderr)


def detached(command, log):
    """The shell line that runs `command` in the background on the pod, logging to `log`.

    SINGLE quotes (shlex), never double. Inside double quotes the pod's login shell expands `$?`
    before `bash -c` ever runs, so "...; echo CUBE-EXIT $?" printed the exit of the line BEFORE it -
    always 0. On 2 Dec 2026 that read a FAILED gate as a pass and brought the film home."""
    return "nohup bash -c %s > %s 2>&1 < /dev/null &" % (shlex.quote(command), shlex.quote(log))


def start_on_pod(pod, command, log):
    """Start a long command ON the pod and return at once. The pod's lifetime still bounds it."""
    code, out = on_pod(pod, detached(command, log), timeout=60)
    if code:
        raise RuntimeError("could not start on %s: %s" % (pod["name"], out[-300:]))


def send_folder(pod, local, remote, exclude=()):
    """Copy a folder onto the pod (tar over ssh)."""
    ex = []
    for e in exclude:
        ex += ["--exclude", e]
    tar = subprocess.Popen(["tar", "-cf", "-"] + ex + ["-C", str(local), "."], stdout=subprocess.PIPE)
    r = subprocess.run(ssh(pod) + ["mkdir -p %s && tar -xf - -C %s" % (remote, remote)], stdin=tar.stdout,
                       capture_output=True, text=True)
    tar.stdout.close()
    if tar.wait() or r.returncode:
        raise RuntimeError("copying %s to %s failed: %s" % (local, pod["name"], r.stderr[-300:]))


def scp(pod, src, dst, up):
    remote = "root@%s:%s" % (pod["host"], dst if up else src)
    args = [str(src), remote] if up else [remote, str(dst)]
    subprocess.run(["scp", "-q", "-i", SSH_KEY, "-P", str(pod["port"])] + SSH_OPTS + args, check=True)
