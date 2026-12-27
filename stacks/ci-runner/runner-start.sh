#!/bin/bash
# The runner's entrypoint. The GitHub token is never in this container, where jobs run as a user
# with sudo: it asks ci-runner-register (register.sh) for a registration token through the folder
# they share, then hands over to the image's own entrypoint, which registers with it.
rm -f /registration/token
touch /registration/wanted
echo "Waiting for a registration token. If this stays, docker logs ci-runner-register says why."
until [[ -s /registration/token ]]; do sleep 1; done
RUNNER_TOKEN=$(</registration/token)
rm -f /registration/token
export RUNNER_TOKEN
exec /entrypoint.sh "$@"
