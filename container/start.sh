#!/bin/bash
# No arguments (how RunPod starts a pod): run sshd with RunPod's PUBLIC_KEY and wait.
# With arguments: behave like the base image and run ccvideo.
if [ $# -gt 0 ]; then exec ccvideo "$@"; fi
mkdir -p /root/.ssh && chmod 700 /root/.ssh
[ -n "$PUBLIC_KEY" ] && echo "$PUBLIC_KEY" > /root/.ssh/authorized_keys && chmod 600 /root/.ssh/authorized_keys
ssh-keygen -A >/dev/null 2>&1
/usr/sbin/sshd -o PasswordAuthentication=no -o PermitRootLogin=prohibit-password
# Pass the pod's environment (LD_LIBRARY_PATH, HF_HOME, PATH) to ssh logins.
env | grep -E '^(PATH|LD_LIBRARY_PATH|HF_HOME|HF_HUB_OFFLINE|PLAYWRIGHT_BROWSERS_PATH|CCVIDEO_WHOLE_MACHINE)=' | sed 's/^/export /' > /etc/profile.d/bench.sh
# Hard lifetime the pod enforces on itself: when it ends the container exits and the pod STOPS,
# so a crash on our side cannot leave a GPU billing. BENCH_LIFETIME_MIN is set at rent time.
exec sleep $(( ${BENCH_LIFETIME_MIN:-60} * 60 ))
