#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios
#
# Checks an image of the auto-tagging edition on this computer's processor: the auto-tagging tests run inside it, where
# the real models are, and then the server's own hardware check times the models. CI runs it on amd64 and arm64.
#
#   tools/check_autotag_image.sh photobook-db:autotag
#
# Podman by default; CONTAINER_ENGINE=docker for an image that Docker built.

set -eu

[ $# -eq 1 ] || { echo "usage: $0 IMAGE" >&2; exit 2; }
image=$1
engine=${CONTAINER_ENGINE:-podman}
repository=$(cd "$(dirname "$0")/.." && pwd)
STARTUP_WAIT=300  # seconds; the check loads both models and times three pictures with each

echo "== Tests inside the image"
# The image's own user installs the test tools for itself; the server is installed already. The tests are mounted
# read-only and without :z, which would relabel the files for SELinux; label=disable lets the container read them.
# Four workers, as many as the CI machines have cores: each may load the real models.
"$engine" run --rm --security-opt label=disable -e HOME=/tmp \
    -v "$repository/tests:/opt/photobook-db/tests:ro" "$image" sh -ec '
        python3 -c "import tomllib
for requirement in tomllib.load(open(\"pyproject.toml\", \"rb\"))[\"project\"][\"optional-dependencies\"][\"dev\"]:
    print(requirement)" > /tmp/dev-requirements.txt
        pip install --quiet --user --no-warn-script-location -r /tmp/dev-requirements.txt
        python3 -m pytest -p no:cacheprovider -n 4 tests/services/auto_tagging'

echo "== The server's hardware check"
container=$("$engine" run -d "$image")
trap '"$engine" rm -f "$container" >/dev/null' EXIT

waited=0
until line=$("$engine" logs "$container" 2>&1 | grep -m 1 "Auto tagging:"); do
    if [ "$("$engine" inspect -f '{{.State.Running}}' "$container")" != true ]; then
        "$engine" logs "$container"
        echo "The server stopped before its hardware check." >&2
        exit 1
    fi
    if [ "$waited" -ge "$STARTUP_WAIT" ]; then
        "$engine" logs "$container"
        echo "No hardware check after $STARTUP_WAIT seconds." >&2
        exit 1
    fi
    sleep 5
    waited=$((waited + 5))
done

result="$(uname -m), $(nproc) cores: ${line#*Auto tagging: }"
echo "$result"
if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
    echo "Auto tagging on $result" >> "$GITHUB_STEP_SUMMARY"
fi
case $line in
    *"not possible"*) exit 1 ;;
esac
