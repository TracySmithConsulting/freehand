# FreeHand's workbench: a sealed box where FreeHand writes and runs programs
# (docs/design/coding.md). The same Python image as FreeHand, so most of it
# is already on the computer.
# Node.js comes from its official image: just node and npm (Debian's npm
# brought hundreds of extra packages and doubled the workbench's size).
FROM node:22-trixie-slim@sha256:8aab0e10f343ab58893adc2250a47ec2bd1d3bf0d255e2d971a3045abbaea4e1 AS node

FROM python:3.11-slim@sha256:7032841967d07aa3353905945dc186901c89b6b319c61425f4439f677a4a8a34

# git keeps the snapshots (undo); bash runs commands. Node.js and npm, so a
# web page's own JavaScript can be run and tested, not a copy of it
# rewritten in Python (Dec 2026, Tracy's music bingo generator). iptables
# gives each person their own ports (service.py), so one person's programs
# can't visit another's running server.
RUN apt-get update \
    && apt-get install -y --no-install-recommends git bash ca-certificates procps iptables \
    && rm -rf /var/lib/apt/lists/*

COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules/npm /usr/local/lib/node_modules/npm
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx \
    && node --version && npm --version

COPY service.py ops.py gate.py /srv/workbench/
RUN chmod 0755 /srv/workbench && chmod 0644 /srv/workbench/*.py

WORKDIR /projects
EXPOSE 8080

# Starts as root only to make each person's own Linux user and folder, with
# just the powers listed in compose.yml; everything people's programs do
# runs as their own user (service.py, ops.py).
CMD ["python3", "-I", "/srv/workbench/service.py"]
