#!/usr/bin/env bash
# Build the video cube's two images from ONE commit of this repository and push them.
#   container/build.sh <commit> [registry] [moving-tag]     e.g. container/build.sh 3f2a1bc
# Tags: <registry>/ccvideo-cube:<commit> (base, any machine) and :<commit>-runpod (what `ccvideo cube`
# rents); with a moving tag (main's build passes "latest") also :latest and :latest-runpod.
# It runs on a GitHub runner (.github/workflows/cube-image.yml), never on our own machines: the image is
# 13 GB and a build on devlinux filled its disk on 2 Dec 2026. The whisper models come from the Hugging
# Face cache at HF_HUB_CACHE, so every build carries the same model files.
set -euo pipefail
C=${1:?commit}; REG=${2:-ghcr.io/thefrederiksen}; MOVE=${3:-}; IMG=$REG/ccvideo-cube
HERE=$(cd "$(dirname "$0")" && pwd); REPO=$(cd "$HERE/.." && pwd)
CTX=$(mktemp -d "${TMPDIR:-/tmp}/video-cube-XXXX"); trap 'rm -rf "$CTX"' EXIT
cp "$HERE/Dockerfile" "$HERE/Dockerfile.runpod" "$HERE/start.sh" "$CTX/"
mkdir -p "$CTX/cc-ai-video" && git -C "$REPO" archive "$C" | tar -x -C "$CTX/cc-ai-video"
H=${HF_HUB_CACHE:-$HOME/.cache/huggingface/hub}
for m in models--Systran--faster-whisper-base.en models--Systran--faster-whisper-large-v3; do
  mkdir -p "$CTX/models/hub/$m"; cp -r "$H/$m/refs" "$CTX/models/hub/$m/"; cp -rL "$H/$m/snapshots" "$CTX/models/hub/$m/"
done
docker build --build-arg CCVIDEO_COMMIT="$C" -t "$IMG:$C" "$CTX"
docker build --build-arg BASE="$IMG:$C" -f "$CTX/Dockerfile.runpod" -t "$IMG:$C-runpod" "$CTX"
docker run --rm --entrypoint ccvideo "$IMG:$C-runpod" cube --help >/dev/null
docker push "$IMG:$C" && docker push "$IMG:$C-runpod"
if [ -n "$MOVE" ]; then
  docker tag "$IMG:$C" "$IMG:$MOVE" && docker tag "$IMG:$C-runpod" "$IMG:$MOVE-runpod"
  docker push "$IMG:$MOVE" && docker push "$IMG:$MOVE-runpod"
fi
echo "PUSHED $IMG:$C and $IMG:$C-runpod${MOVE:+ (and $MOVE)}"
