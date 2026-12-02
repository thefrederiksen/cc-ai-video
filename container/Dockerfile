# The video cube (owner, 1-2 Dec 2026): ccvideo, ffmpeg, Chromium and the whisper models in ONE Linux image,
# the same on any machine. No AI model inside: it does what a job folder says (ccvideo cube).
#
# Build with container/build.sh, which stages the context: ./cc-ai-video = `git archive` of this
# repository at CCVIDEO_COMMIT, and ./models = the whisper models.
FROM ubuntu:24.04

ARG CCVIDEO_COMMIT=unknown
ENV DEBIAN_FRONTEND=noninteractive \
    PATH=/opt/venv/bin:$PATH \
    HF_HOME=/models \
    PLAYWRIGHT_BROWSERS_PATH=/opt/pw-browsers \
    PYTHONUNBUFFERED=1

# ffmpeg 6.1.1 from Ubuntu 24.04 = the same build devlinux uses.
RUN apt-get update && apt-get install -y --no-install-recommends \
        python3.12 python3.12-venv ffmpeg ca-certificates fonts-dejavu-core fonts-liberation time libatomic1 \
    && rm -rf /var/lib/apt/lists/*

COPY cc-ai-video /src/cc-ai-video
RUN python3.12 -m venv /opt/venv \
    && pip install --no-cache-dir /src/cc-ai-video \
    && python -m playwright install --with-deps chromium \
    && rm -rf /var/lib/apt/lists/*

# Whisper models inside the image, so a fresh machine downloads nothing at job time: base.en
# (ccvideo's default) and large-v3 (the accurate transcripts). Copied from devlinux's own cache
# (refs + dereferenced snapshots) so every machine uses the same model files.
COPY models /models
RUN HF_HUB_OFFLINE=1 python -c "from faster_whisper import WhisperModel as W; W('base.en', device='cpu', compute_type='int8'); W('large-v3', device='cpu', compute_type='int8'); print('models load')"
ENV HF_HUB_OFFLINE=1

LABEL org.opencontainers.image.title="ccvideo-cube" org.opencontainers.image.source="https://github.com/thefrederiksen/cc-ai-video" ccvideo.commit="$CCVIDEO_COMMIT"
WORKDIR /job
ENTRYPOINT ["ccvideo"]
