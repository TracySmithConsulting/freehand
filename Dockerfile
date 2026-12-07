# FreeHand — multi-stage Python 3.11 build
#
# Stage 1 (builder): install Python deps into a venv we can copy.
# Stage 2 (runtime): copy the venv + source, run as a non-root user
#                    (UID/GID configurable via build-args), expose :8000.
#
# Round 10 (PR 1): agent.db moved from project root into vault/.
# Single persistent host path the container needs at runtime:
#   1. vault/   — encryption key, connections DB, broker config,
#                 credential store, AND agent.db (SQLite FTS5).
#                 Mount as a volume; permissions are managed by the
#                 container's `chown -R freehand:freehand /app/vault`.
#
# Why one mount: Round 9 had two mounts (./vault + ./agent.db) which
# couldn't both honour the on-disk file's host owner on Docker Desktop
# Windows (gRPC-FUSE doesn't propagate host UID mappings cleanly).
# Round 10 puts agent.db inside vault/ — one mount, container owns
# the whole thing, Linux hosts work with FREEHAND_USER=${UID}:${GID}.
#
# Standalone usage (single container, no OpenConnector):
#   docker build --build-arg UID=$(id -u) --build-arg GID=$(id -g) \
#     -t freehand:dev .
#   docker run --rm -p 8000:8000 \
#     -v "$(pwd)/vault:/app/vault" \
#     freehand:dev
#
# Joint FreeHand + OpenConnector:
#   docker compose up -d

# ── Stage 1: builder ────────────────────────────────────────────────────
# Base images pinned by digest, so every build starts from the same
# tested image; Dependabot proposes updates (.github/dependabot.yml).
FROM python:3.15-slim@sha256:08a4c22c92b79ec821a7ad49768480039ee5b7accac3955228e75366e30abc8e AS builder

WORKDIR /build

# Install build deps. fastapi/uvicorn/typer/aiohttp/apscheduler don't
# need compilation, but `cryptography` (Fernet) does on some platforms.
# Add `gcc` + `libffi-dev` defensively so the build is portable.
RUN apt-get update && apt-get install -y --no-install-recommends \
        gcc \
        libffi-dev \
    && rm -rf /var/lib/apt/lists/*

# Copy ONLY the project metadata first — this layer caches when only
# source files change.
COPY pyproject.toml requirements-docker.txt ./

# Every library at the exact version that was tested, each checked
# against its fingerprint (--require-hashes), so a bad new release of a
# library can't slip into the next image. requirements-docker.txt is
# made from pyproject.toml with [voice] (local speech to text) and
# [browser] (Playwright; its Chromium is installed in the runtime
# stage). To update it: sh scripts/lock-docker-deps.sh
RUN pip install --no-cache-dir --require-hashes -r requirements-docker.txt
# Then FreeHand itself, with nothing more downloaded: its libraries are
# all there, and the build tools come with the base image.
RUN pip install --no-cache-dir --no-deps --no-build-isolation .

# ── Stage 2: runtime ───────────────────────────────────────────────────
FROM python:3.15-slim@sha256:08a4c22c92b79ec821a7ad49768480039ee5b7accac3955228e75366e30abc8e AS runtime

# Build-args let the host's UID/GID match the in-container freehand
# user. Linux hosts override at build time with
# --build-arg UID=$(id -u) --build-arg GID=$(id -g).
# Default 1000 (Nov 2026): 0 clashed with the root group, so a build
# without build-args (the published image) failed. Which user FreeHand
# runs as is decided when it starts (scripts/container-start.sh): the
# vault folder's owner, or this freehand user. Never root.
ARG UID=1000
ARG GID=1000

WORKDIR /app

# Create the freehand user with the host's UID/GID. `--system` keeps
# the user out of login tables. uvicorn doesn't need root, and a
# FastAPI app running as root is a security smell.
RUN groupadd --system --gid ${GID} freehand \
    && useradd --system --uid ${UID} --gid freehand --home /app freehand

# Copy the installed Python environment from the builder stage.
COPY --from=builder /usr/local/lib/python3.11/site-packages /usr/local/lib/python3.11/site-packages
COPY --from=builder /usr/local/bin /usr/local/bin

# Chromium for the browser tools, with the system libraries it needs,
# in a shared folder so the freehand user can run it. This is a browser
# inside the container (no logins of yours); using your own Chrome is
# the FreeHand Helper's job (docs/design/computer-helper.md).
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
RUN apt-get update && apt-get install -y --no-install-recommends libatomic1 \
    && playwright install --with-deps --only-shell chromium \
    && rm -rf /var/lib/apt/lists/* \
    && chmod -R a+rX /ms-playwright

# LibreOffice without a screen, for documents (core/doc_render.py): saving
# accessible (tagged) PDFs, and turning pages and slides into pictures for
# the look check (with poppler's pdftoppm). Fonts that match Office's
# (Carlito for Calibri, Caladea for Cambria, Liberation for Arial, Times
# and Courier), so pages come out as they would in Word and PowerPoint.
RUN apt-get update && apt-get install -y --no-install-recommends         libreoffice-writer-nogui libreoffice-impress-nogui poppler-utils         fonts-crosextra-carlito fonts-crosextra-caladea fonts-liberation2 fonts-dejavu-core     && rm -rf /var/lib/apt/lists/*

# Copy the FreeHand source. The vault/ directory is intentionally NOT
# copied — it's mounted as a volume at runtime so encryption.key,
# connections.db, broker_config.json, credential_store.json, AND
# agent.db all persist across container restarts.
COPY --chown=freehand:freehand . /app/

# Ensure the vault dir exists with the right ownership. The host mount
# overrides this at runtime, but it makes `docker run` without `-v`
# produce a sensible (if empty) vault state instead of a crash.
RUN mkdir -p /app/vault && chown -R freehand:freehand /app/vault

# How the container starts: as root only to hand FreeHand's own folders
# to a normal user, then FreeHand runs as that user (scripts/
# container-start.sh). Kept apart from /app and owned by root, so
# FreeHand itself can't change what runs as root at the next start.
COPY --chown=root:root --chmod=755 scripts/container-start.sh /usr/local/bin/freehand-start
ENTRYPOINT ["/usr/local/bin/freehand-start"]

USER freehand

EXPOSE 8000

# uvicorn config — bind to all interfaces inside the container so
# `docker run -p 8000:8000` exposes it. --no-access-log keeps the
# container logs quieter (compose logs only show app prints + uvicorn
# errors); turn it off if you want request-level visibility.
#
# `--workers 1` because FreeHand uses SQLite (no shared-state across
# processes) and writes `vault/api_key` on first boot (single-writer).
CMD ["uvicorn", "server:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log", "--workers", "1"]
