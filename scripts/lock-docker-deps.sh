#!/bin/sh
# Remakes requirements-docker.txt: the exact libraries (with their
# fingerprints) that FreeHand's Docker image installs. Run it after
# changing the dependencies in pyproject.toml, or to take new versions:
#   sh scripts/lock-docker-deps.sh
# It runs in a throwaway container with the image's Python, so the
# result fits the image whatever computer it's run on. Then build the
# image and run the tests before committing the new file.
set -e
cd "$(dirname "$0")/.."
docker run --rm -v "$PWD:/src" -w /src python:3.11-slim sh -c '
    pip install --quiet --root-user-action=ignore pip-tools &&
    pip-compile --quiet --upgrade --generate-hashes --allow-unsafe --strip-extras \
        --extra voice --extra browser --output-file requirements-docker.txt pyproject.toml'
echo "requirements-docker.txt is up to date."
