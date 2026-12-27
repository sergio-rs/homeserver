#!/usr/bin/env python3
"""Release version numbers: their order, the next one, which channels a release reaches, and who signed it.

A release is tagged vMAJOR.MINOR.PATCH, and one that isn't final yet carries -beta.N or -rc.N:

    v1.0.0-beta.1 < v1.0.0-beta.2 < v1.0.0-beta.10 < v1.0.0-rc.1 < v1.0.0 < v1.0.1 < v1.1.0-beta.1 < v1.1.0

The first releases were named by date, vYEAR.MONTH.N (v2026.11.1 to v2026.11.5). A tag whose first
number is 2000 or more is one of those, and every one of them is older than any vMAJOR.MINOR.PATCH,
whatever its numbers say. Any other tag name is no release and is left out.

Everything that orders release tags asks this file: scripts/release.sh (the next version),
scripts/deploy.py and ./homeserver (a version's name) and
.github/workflows/release.yml (the checks, the notes' span, and the branches to move).

    scripts/version.py newest           # the newest release tag of this repo
    scripts/version.py choices          # "KIND TAG" per kind the next release can be, the usual one first
    scripts/version.py next [KIND]      # the next release's tag: beta, rc, final, patch or minor
    scripts/version.py previous TAG     # the release TAG's notes start after
    scripts/version.py check TAG        # fails unless TAG is a version, and newer than every other tag
    scripts/version.py channels TAG     # the branches a release of TAG moves: "beta stable", or "beta" for a pre-release
    scripts/version.py prerelease TAG   # exit 0 for a beta or a release candidate
    scripts/version.py signed TAG [COMMIT...]  # fails unless servers on each COMMIT accept TAG's signature

Channels: `beta` moves to every release. `stable` moves to final releases only, so a server on the
default channel never gets a beta or a release candidate, of v1.0.0 or of any later version.

Signatures: a release counts only when its tag is signed by a key in config/release-signers of a version
that is trusted already, never of the release itself (keys_at). The server's updater and the Release
workflow both ask this file, so what one publishes the other installs.

The usual next release, the one `next` names without a kind: the final v1.0.0 while no version
exists yet, the next beta or release candidate while a version is in pre-release, and the next
patch after a final one.
"""
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VERSION = re.compile(r"v(\d+)\.(\d+)\.(\d+)(?:-(beta|rc)\.(\d+))?")
STAGES = {"beta": 0, "rc": 1, None: 2}
FIRST = (1, 0, 0)
DATED = 2000  # a first number from here on is a year: the releases before version numbers
SIGNERS = "config/release-signers"  # the keys that may sign a release (ssh-keygen's allowed-signers format)


def key(tag):
    """What release tags sort by, oldest first; None for a name that is no release."""
    match = VERSION.fullmatch(tag)
    if not match:
        return None
    numbers = tuple(int(n) for n in match.groups()[:3])
    if numbers[0] >= DATED:
        return None if match[4] else (0, numbers, 0, 0)
    return (1, numbers, STAGES[match[4]], int(match[5] or 0))


def dated(tag):
    return (key(tag) or (1,))[0] == 0


def prerelease(tag):
    found = key(tag)
    return bool(found) and found[0] == 1 and found[2] < STAGES[None]


def ordered(tags):
    """The release tags among TAGS, oldest first."""
    return sorted((t for t in tags if key(t)), key=key)


def newest(tags):
    return (ordered(tags) or [None])[-1]


def previous(tag, tags):
    """The release TAG's notes start after: for a beta or a release candidate the release before it,
    for a final one the final (or dated) release before it, so its notes hold all its betas brought."""
    older = [t for t in ordered(tags) if key(t) < key(tag) and (prerelease(tag) or not prerelease(t))]
    return older[-1] if older else None


def choices(tags):
    """{kind: tag} for each kind the release after TAGS can be, the usual one first."""
    last = newest([t for t in tags if not dated(t)])
    name = lambda numbers, suffix="": "v" + ".".join(map(str, numbers)) + suffix
    if last is None:
        return {"final": name(FIRST), "beta": name(FIRST, "-beta.1"), "rc": name(FIRST, "-rc.1")}
    _, (major, minor, patch), stage, n = key(last)
    if stage == STAGES["beta"]:
        return {"beta": name((major, minor, patch), f"-beta.{n + 1}"), "rc": name((major, minor, patch), "-rc.1"),
                "final": name((major, minor, patch))}
    if stage == STAGES["rc"]:
        return {"rc": name((major, minor, patch), f"-rc.{n + 1}"), "final": name((major, minor, patch))}
    return {"patch": name((major, minor, patch + 1)), "minor": name((major, minor + 1, 0)),
            "beta": name((major, minor + 1, 0), "-beta.1"), "rc": name((major, minor + 1, 0), "-rc.1")}


def following(tags, kind=None):
    """The next release's tag, of KIND or of the usual kind."""
    offered = choices(tags)
    if kind and kind not in offered:
        raise SystemExit(f"After {newest(tags) or 'no release'} the next release is one of: "
                         + ", ".join(f"{k} ({t})" for k, t in offered.items()) + f". Not {kind}.")
    return offered[kind] if kind else next(iter(offered.values()))


def problem(tag, tags):
    """Why TAG can't be the next release, or None."""
    if not key(tag) or dated(tag):
        return f"{tag}: release tags are vMAJOR.MINOR.PATCH, with -beta.N or -rc.N before a final one (v1.0.0-beta.1)"
    newer = [t for t in ordered(tags) if key(t) >= key(tag) and t != tag]
    if newer:
        return f"{tag} isn't newer than {newer[-1]}, which is already a release"
    return None


def channels(tag):
    """The branches a release of TAG moves, for the servers that follow them: a pre-release never moves
    stable, and a name that is no release moves none."""
    if not key(tag):
        return []
    return ["beta"] if prerelease(tag) else ["beta", "stable"]


def git(*args):
    return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True, check=True).stdout.strip()


def repo_tags():
    return git("tag", "--list", "v*").split()


def signers_at(commit):
    """The text of COMMIT's SIGNERS file, empty when it has none."""
    try:
        return git("show", f"{commit}:{SIGNERS}")
    except subprocess.CalledProcessError:
        return ""


def signed(tag, signers):
    """Whether TAG carries an SSH signature by a key in SIGNERS (the text of an allowed-signers file), made
    for a tag of that name: whoever can push can give a signed beta's tag a final version's name, but the
    name inside it is part of what was signed. A GPG or X.509 signature never counts: this machine's
    keyrings say nothing about releases."""
    with tempfile.NamedTemporaryFile("w", suffix=".signers") as file:
        file.write(signers + "\n")
        file.flush()
        ran = subprocess.run(["git", "-C", str(ROOT), "-c", f"gpg.ssh.allowedSignersFile={file.name}",
                              "-c", "gpg.program=false", "-c", "gpg.openpgp.program=false", "-c", "gpg.x509.program=false",
                              "verify-tag", "--format=%(tag)", f"refs/tags/{tag}"], capture_output=True, text=True)
    return ran.returncode == 0 and ran.stdout.strip() == tag


def keys_at(head, target, signers):
    """The SIGNERS text a release on TARGET is checked against by a server on HEAD, which trusts SIGNERS.
    Trust moves only through signed releases: each signed tag between the two, oldest first, hands over
    the SIGNERS file of its own commit. That is how a new key arrives: in a release the old key signed."""
    commits = {tag: git("rev-parse", f"refs/tags/{tag}^{{commit}}")
               for tag in git("tag", "--list", "v*", "--merged", target, "--no-merged", head).split()}
    between = [tag for tag in commits if commits[tag] != target]
    for tag in sorted(between, key=lambda t: int(git("rev-list", "--count", f"{head}..{commits[t]}"))):
        if signed(tag, signers):
            signers = signers_at(commits[tag])
    return signers


def unsigned(tag, trusted):
    """Why servers on the TRUSTED commits would refuse TAG, or None. With none, before the first release,
    only the release's own SIGNERS file can say who signs."""
    target = git("rev-parse", f"refs/tags/{tag}^{{commit}}")
    for commit in trusted or [target]:
        if not signed(tag, keys_at(commit, target, signers_at(commit))):
            return f"{tag} isn't signed by a key that {commit[:7]} trusts ({SIGNERS}), so its servers would refuse it"
    return None


def main(argv):
    usage = SystemExit("\n".join(line[4:] for line in __doc__.splitlines() if line.startswith("    scripts/version.py")))
    if not argv:
        raise usage
    command, args, tags = argv[0], argv[1:], repo_tags()
    if command == "newest" and not args:
        print(newest(tags) or "")
    elif command == "choices" and not args:
        print("\n".join(f"{kind} {tag}" for kind, tag in choices(tags).items()))
    elif command == "next" and len(args) <= 1:
        print(following(tags, *args))
    elif command == "previous" and len(args) == 1 and key(args[0]):
        print(previous(args[0], tags) or "")
    elif command == "check" and len(args) == 1:
        found = problem(args[0], tags)
        if found:
            raise SystemExit(found)
    elif command == "channels" and len(args) == 1 and key(args[0]):
        print(" ".join(channels(args[0])))
    elif command == "signed" and args and key(args[0]):
        found = unsigned(args[0], args[1:])
        if found:
            raise SystemExit(found)
    elif command == "prerelease" and len(args) == 1:
        return 0 if prerelease(args[0]) else 1
    else:
        raise usage
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
