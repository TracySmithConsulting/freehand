# FreeHand's workbench: a sealed box where FreeHand writes and runs programs
# (docs/design/coding.md). The same Python image as FreeHand, so most of it
# is already on the computer.
FROM python:3.11-slim@sha256:7032841967d07aa3353905945dc186901c89b6b319c61425f4439f677a4a8a34

# git keeps the snapshots (undo); bash runs commands.
RUN apt-get update \
    && apt-get install -y --no-install-recommends git bash ca-certificates procps \
    && rm -rf /var/lib/apt/lists/*

COPY service.py ops.py gate.py /srv/workbench/
RUN chmod 0755 /srv/workbench && chmod 0644 /srv/workbench/*.py

WORKDIR /projects
EXPOSE 8080

# Starts as root only to make each person's own Linux user and folder, with
# just the powers listed in compose.yml; everything people's programs do
# runs as their own user (service.py, ops.py).
CMD ["python3", "-I", "/srv/workbench/service.py"]
