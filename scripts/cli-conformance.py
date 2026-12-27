#!/usr/bin/env python3
"""Check a CLI's --json output against docs/cli-standard.md.

    scripts/cli-conformance.py CLI [COMMAND ...]

Runs `CLI --json COMMAND` for each COMMAND (one argument, split as a shell would: "env get NAME"),
then `CLI --json --version` and two usage errors, and checks each answer. Run it where the CLI can't
change anything real, as tests/test_cli_conformance.py and scripts/cli-demo.sh do. Exit code 0 when
every answer conforms, 1 when one doesn't, 2 for bad usage.
"""
import json
import shlex
import subprocess
import sys

EXIT_CODES = {0: "ok", 1: "a check or step failed", 2: "bad usage", 130: "cancelled"}
USAGE_ERRORS = (["--no-such-flag"], ["no-such-command"])
TIMEOUT = 300  # seconds: a command that waits for an answer fails the check instead of holding CI


def problems(code, stdout, usage=False):
    """What breaks the standard in one run's exit code and stdout: [] when nothing does."""
    if code not in EXIT_CODES:
        return [f"exit code {code}: only {', '.join(map(str, EXIT_CODES))} are allowed"]
    try:
        doc = json.loads(stdout)
    except json.JSONDecodeError as error:
        return [f"stdout is not one JSON document ({error.msg} at line {error.lineno})"]
    if not isinstance(doc, dict):
        return [f"stdout is a JSON {type(doc).__name__}, not an object"]
    found = []
    if not isinstance(doc.get("ok"), bool):
        found.append("no boolean `ok`")
    elif doc["ok"] != (code == 0):
        found.append(f"`ok` is {str(doc['ok']).lower()} with exit code {code}")
    if "next" in doc and not (isinstance(doc["next"], list) and all(isinstance(n, str) for n in doc["next"])):
        found.append("`next` is not a list of strings")
    if "manual" in doc and not isinstance(doc["manual"], list):
        found.append("`manual` is not a list")
    if code == 2 and not (isinstance(doc.get("error"), str) and doc["error"]):
        found.append("a usage error has no `error` message")
    if usage and code != 2:
        found.append(f"a usage error exits {code}, not 2")
    return found


def main(argv):
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__.strip(), file=sys.stderr if not argv else sys.stdout)
        return 2 if not argv else 0
    cli, commands = argv[0], [shlex.split(c) for c in argv[1:]]
    runs = [(c, False) for c in commands] + [(["--version"], False)] + [(c, True) for c in USAGE_ERRORS]
    failed = 0
    for args, usage in runs:
        label = shlex.join(["--json", *args])
        try:
            ran = subprocess.run([cli, "--json", *args], capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=TIMEOUT)
            code, found = ran.returncode, problems(ran.returncode, ran.stdout, usage)
        except subprocess.TimeoutExpired:
            code, found = None, [f"no answer after {TIMEOUT} s"]
        print(f"{'✖' if found else '✔'} {label}  (exit {code})")
        for problem in found:
            print(f"    {problem}")
        failed |= bool(found)
    return int(failed)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
