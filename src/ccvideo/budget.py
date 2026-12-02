"""How much of the machine this library may use: never more than HALF the cores, always at a
lower priority than whatever else is running.

This runs on the owner's own workstation, next to his work and a fleet of other sessions.
On 2026-09-21 a render with 22 workers - each drawing frames and each running an x264 encoder -
took every core and ~30 GB, and halted the machine until it was killed. Two limits, enforced
here so no caller has to remember them:

  HALF THE CORES. Worker processes are capped at half the logical cores, and every encoder's
      threads come out of that same half. Asking for more is not an error; it is capped, and
      the cap is printed so nobody wonders why.
  LOWER PRIORITY. The process lowers its own priority once, before it starts anything. Worker
      processes and every ffmpeg it launches inherit it (Windows: BELOW_NORMAL passes to
      children; POSIX: niceness is inherited), so anything interactive wins the CPU first.
"""

import os
import sys

BELOW_NORMAL = 0x00004000   # Windows priority class
NICENESS = 10               # POSIX

_lowered = False


def available():
    """The logical cores this process may actually run on.

    NOT os.cpu_count(): that is the HOST's count, and inside a container or under taskset it
    is wrong. On a RunPod pod (1 Dec 2026) it said 64 while the pod was allotted a share of
    them, so remove-range gave x264 32 threads and its peak memory went from under 1 GB to
    1.2 GB (test_ten_minutes_of_1080p_stays_under_one_gigabyte). The answer is the CPUs this
    process is allowed on (its affinity) and, if the container caps CPU time (cgroup v2
    cpu.max, or v1 cfs quota), no more than that cap rounded up.
    """
    n = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else (os.cpu_count() or 2)
    quota = _cgroup_cpus()
    if quota is not None:
        n = min(n, quota)
    return max(1, n)


def _cgroup_cpus(root="/sys/fs/cgroup"):
    """The container's CPU cap in whole CPUs (rounded up), or None when it has none.

    A cap file that cannot be read or does not parse means no cap is KNOWN, so None: the
    affinity still limits, and no ccvideo command is stopped by a sysfs oddity."""
    import math
    try:
        with open(os.path.join(root, "cpu.max")) as f:           # cgroup v2: "<quota> <period>"
            quota, period = f.read().split()[:2]
        if quota == "max":
            return None
        return max(1, math.ceil(int(quota) / int(period)))
    except FileNotFoundError:
        pass                                                      # not v2: try v1
    except (OSError, ValueError, ZeroDivisionError):
        return None
    try:                                                          # cgroup v1
        with open(os.path.join(root, "cpu", "cpu.cfs_quota_us")) as f:
            quota = int(f.read())
        with open(os.path.join(root, "cpu", "cpu.cfs_period_us")) as f:
            period = int(f.read())
        if quota <= 0:
            return None
        return max(1, math.ceil(quota / period))
    except (OSError, ValueError, ZeroDivisionError):
        return None


def cores():
    """The cores this library may use: half the cores it may run on, at least one.

    Inside the video cube (CCVIDEO_WHOLE_MACHINE=1, set ONLY by the cube's image) it is every core:
    a rented pod runs one job and nothing else, so half of it would be half the money for nothing.
    The half-the-cores rule protects the owner's workstation; the variable is never set there."""
    if os.environ.get("CCVIDEO_WHOLE_MACHINE") == "1":
        return available()
    return max(1, available() // 2)


def workers(requested):
    """`requested` worker processes, capped at cores()."""
    allowed = cores()
    wanted = max(1, int(requested or 1))
    if wanted > allowed:
        print("  --workers %d capped at %d: this library never uses more than half the %d "
              "cores" % (wanted, allowed, available()), flush=True)
    return min(wanted, allowed)


def encoder_threads(worker_count=1):
    """Threads for each encoder when `worker_count` encoders run side by side."""
    return max(1, cores() // max(1, worker_count))


def lower_priority():
    """Drop this process (and so everything it starts) below normal priority. Once."""
    global _lowered
    if _lowered:
        return
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.windll.kernel32
        # The process handle is pointer-sized; left to ctypes' default int it is cut to 32
        # bits and the call fails with "invalid handle".
        kernel.GetCurrentProcess.restype = wintypes.HANDLE
        kernel.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel.SetPriorityClass.restype = wintypes.BOOL
        if not kernel.SetPriorityClass(kernel.GetCurrentProcess(), BELOW_NORMAL):
            raise OSError("could not lower the process priority (SetPriorityClass failed, "
                          "error %d)" % kernel.GetLastError())
    else:
        current = os.nice(0)
        if current < NICENESS:
            os.nice(NICENESS - current)
    _lowered = True


def ffmpeg(cmd):
    """An ffmpeg command limited to cores() threads. The limit goes just before the output
    file, where ffmpeg applies it to the encoders; a command that already names its own
    -threads keeps them."""
    cmd = [str(c) for c in cmd]
    if not cmd or os.path.basename(cmd[0]).lower() not in ("ffmpeg", "ffmpeg.exe"):
        return cmd
    if "-threads" in cmd:
        return cmd
    return cmd[:-1] + ["-threads", str(cores()), cmd[-1]]
