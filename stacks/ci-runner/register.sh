#!/bin/bash
# ci-runner-register: the only container that holds the module's GitHub token (ACCESS_TOKEN). No job
# runs here. When a runner asks (a file named "wanted" in the folder it shares with this container),
# it checks that the runner's repository is private and leaves a registration token in that folder:
# good for one hour, and only for adding a runner to that repository.

# The token goes to curl on its standard input: a command's arguments are readable by every user of
# the server while it runs, and a container's processes are the server's.
api() {
  printf 'Authorization: Bearer %s\n' "${ACCESS_TOKEN}" | curl -fsS -m 20 -H @- -H "Accept: application/vnd.github+json" "$@"
}

serve() {  # serve <folder> <owner/name>
  local token
  [[ -e $1/wanted ]] || return 0
  if [[ $(api "https://api.github.com/repos/$2" | jq -r .private) != true ]]; then
    echo "No runner for '$2': GitHub didn't confirm it is a private repository. ./homeserver doctor says why."
    sleep 30
    return 0
  fi
  token=$(api -X POST "https://api.github.com/repos/$2/actions/runners/registration-token" | jq -r .token)
  if [[ -z $token || $token == null ]]; then
    echo "No runner for '$2': GitHub gave no registration token (the token needs Administration: Read and write)."
    sleep 30
    return 0
  fi
  printf %s "$token" > "$1/token"
  rm -f "$1/wanted"
  echo "Gave the runner of $2 a registration token."
}

while sleep 2; do
  serve /registration/1 "${CI_RUNNER_REPO}"
  serve /registration/2 "${CI_RUNNER_2_REPO}"
done
