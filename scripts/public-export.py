#!/usr/bin/env python3
"""Keeps private details out of this public repository, and says which key signs its releases.

Every file, its path and a pull request's title are checked against the regular expressions in
~/.config/homeserver/private-patterns (one per line; never in a repo). Paths in .public-exclude are
one server's own and are left out. CI runs the same check on every push and pull request, with the
patterns from the PRIVATE_PATTERNS secret: gh secret set PRIVATE_PATTERNS < ~/.config/homeserver/private-patterns
(again after each change to the file). CI's log is public, so check says where a match is and shows
its text only in a terminal; no message shows a pattern.

    scripts/public-export.py check [REF]          # the private details in REF (default HEAD)
    scripts/public-export.py check --notes TEXT   # and in TEXT (CI: a pull request's title)
    scripts/public-export.py export DIR [REF]     # REF's files minus .public-exclude into DIR, to test them (CI)
    scripts/public-export.py key [REF]            # the release key's path, if REF can be released with it
    scripts/public-export.py hook                 # make git run the check below before every push of this clone
    scripts/public-export.py pushed REMOTE        # what the hook runs: refuse a push that holds a private detail

The hook is for a clone whose pushes are public the moment they land: it checks what a push would
send (pushed) and refuses it on one match, before anything leaves the machine. Without a
private-patterns file it lets every push through, so it does nothing on a contributor's computer.

Releases are signed (scripts/release.sh) with an SSH key of their own in
~/.config/homeserver/release-key, never uploaded anywhere. A server installs a release only when a
key in config/release-signers of the version it runs signed the tag (scripts/deploy.py). Once:

    ssh-keygen -t ed25519 -C "homeserver releases" -f ~/.config/homeserver/release-key
    printf 'releases namespaces="git" %s\n' "$(cut -d' ' -f1,2 ~/.config/homeserver/release-key.pub)" >> config/release-signers

and merge that line before the first signed release. A new key: add its line in a release the old key
signs, move the new key to ~/.config/homeserver/release-key for the releases after it, and remove
the old line in a later one. `scripts/public-export.py key [REF]` says whether REF can be released.
"""
import argparse
import fnmatch
import io
import os
import re
import struct
import subprocess
import sys
import tarfile
import tempfile
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "homeserver"
SIGNERS = "config/release-signers"


def git(*args, cwd=ROOT, text=True):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=text, check=True).stdout


def load_patterns(path=CONFIG / "private-patterns"):
    if not path.exists():
        raise SystemExit(f"No {path}: list what must never be public there, one regular expression per line.")
    lines = [line.strip() for line in path.read_text().splitlines()]
    return [re.compile(line, re.I) for line in lines if line and not line.startswith("#")]


def excluded(path, rules):
    """Whether a path matches .public-exclude (shell globs; a rule ending in / is a folder)."""
    for rule in rules:
        if rule.endswith("/") and (path + "/").startswith(rule):
            return True
        if fnmatch.fnmatch(path, rule):
            return True
    return False


def exclude_rules(ref):
    """The rules in REF's .public-exclude: what a snapshot of REF leaves out, files and release notes alike."""
    try:
        listed = git("show", f"{ref}:.public-exclude")
    except subprocess.CalledProcessError:
        raise SystemExit(f"{ref} has no .public-exclude, so it is older than this check.")
    return [r.strip() for r in listed.splitlines() if r.strip() and not r.startswith("#")]


def snapshot(ref, dest):
    """REF's files in dest, minus .public-exclude. Returns the kept paths and the dropped ones."""
    rules = exclude_rules(ref)
    archive = subprocess.run(["git", "archive", ref], cwd=ROOT, capture_output=True, check=True).stdout
    kept, dropped = [], []
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        for member in tar.getmembers():
            if member.isdir():
                continue
            if excluded(member.name, rules):
                dropped.append(member.name)
                continue
            tar.extract(member, dest, filter="tar")
            kept.append(member.name)
    return sorted(kept), sorted(dropped)


def inflate(data):
    """What a zlib stream holds, up to a few megabytes; nothing when it is broken."""
    try:
        return zlib.decompressobj().decompress(data, 8 << 20)
    except zlib.error:
        return b""


def image_metadata(data):
    """([(where, bytes)], the file's bytes with its pixels blanked): what an image carries beside
    its pixels, where a search of the file's bytes would miss it or couldn't name it. PNG: the text
    chunks (zTXt and iTXt can be compressed), EXIF and the color profile. WebP: EXIF, XMP and the
    color profile. GIF: comments, application blocks and plain text, which are stored in pieces of
    up to 255 bytes. A file cut short gives what came before the cut.

    The pixels are compressed, so they hold no text, and megabytes of them match a short pattern by
    chance: they are zeros in the second value, each byte still at its place in the file. A file
    that is no such image, or one that can't be read to its end, comes back whole."""
    parts, blanked = [], bytearray(data)
    try:
        if data.startswith(b"\x89PNG\r\n\x1a\n"):
            at = 8
            while at + 8 <= len(data):
                size, kind = struct.unpack(">I4s", data[at:at + 8])
                body = data[at + 8:at + 8 + size]
                if kind in (b"IDAT", b"fdAT"):
                    blanked[at + 8:at + 8 + len(body)] = bytes(len(body))
                at += 12 + size
                if kind in (b"zTXt", b"iCCP"):  # keyword, 0, method, compressed
                    key, _, rest = body.partition(b"\0")
                    body = key + b"\0" + inflate(rest[1:])
                elif kind == b"iTXt":  # keyword, 0, compressed?, method, language, 0, translated keyword, 0, text
                    key, _, rest = body.partition(b"\0")
                    fields = rest[2:].split(b"\0", 2)
                    if rest[:1] == b"\x01" and len(fields) == 3:
                        body = b"\0".join((key, *fields[:2], inflate(fields[2])))
                if kind in (b"tEXt", b"zTXt", b"iTXt", b"eXIf", b"iCCP"):
                    parts.append((f"PNG {kind.decode()} chunk", body))
        elif data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            at = 12
            while at + 8 <= len(data):
                kind, size = struct.unpack("<4sI", data[at:at + 8])
                if kind in (b"EXIF", b"XMP ", b"ICCP"):
                    parts.append((f"WebP {kind.decode().strip()} chunk", data[at + 8:at + 8 + size]))
                if kind in (b"VP8 ", b"VP8L", b"ALPH", b"ANMF"):
                    blanked[at + 8:at + 8 + size] = bytes(len(data[at + 8:at + 8 + size]))
                at += 8 + size + size % 2
        elif data[:6] in (b"GIF87a", b"GIF89a"):
            def pieces(at):  # a run of pieces, each after its length, ended by a 0: (joined, where the next block starts)
                joined = []
                while data[at]:
                    joined.append(data[at + 1:at + 1 + data[at]])
                    at += 1 + data[at]
                return b"".join(joined), at + 1

            def colors(flags):  # the size of the color table these flags announce
                return 3 << (flags & 7) + 1 if flags & 0x80 else 0

            at = 13 + colors(data[10])
            while data[at] in (0x21, 0x2C):
                if data[at] == 0x2C:  # an image: 10 bytes, its colors, a byte, its pixels
                    start = at + 10
                    _, at = pieces(at + 11 + colors(data[at + 9]))
                    blanked[start:at] = bytes(at - start)
                    continue
                kind = {0x01: "plain text", 0xFE: "comment", 0xFF: "application block"}.get(data[at + 1])
                body, at = pieces(at + 2)
                if kind:
                    parts.append((f"GIF {kind}", body))
    except (IndexError, ValueError, struct.error):
        return parts, data
    return parts, bytes(blanked)


def binary_findings(path, data, patterns, show):
    """["file: where", and ": text" with SHOW] for every private match in a file that isn't text: in its bytes as they
    are (an image's without its pixels), and in an image's metadata. Text in a binary file can be
    UTF-8, Latin-1 (PNG text) or UTF-16 in either byte order (EXIF, Windows), starting at an even or
    an odd byte."""
    found = []
    parts, rest = image_metadata(data)
    for where, part in [("", rest)] + parts:
        texts = [("UTF-8", "utf-8", "surrogateescape", 0, part), ("Latin-1", "latin-1", "strict", 0, part)]
        texts += [("UTF-16", codec, "surrogatepass", skip, part[skip:][:(len(part) - skip) // 2 * 2])
                  for codec in ("utf-16-le", "utf-16-be") for skip in (0, 1)]
        texts = [(name, codec, errors, skip, raw.decode(codec, errors)) for name, codec, errors, skip, raw in texts]
        for p in patterns:
            for name, codec, errors, skip, text in texts:
                match = p.search(text)
                if match:
                    near = text[max(0, match.start() - 20):match.end() + 20]
                    near = "".join(c if c.isprintable() else "." for c in near)
                    at = where or f"byte {skip + len(text[:match.start()].encode(codec, errors))}"
                    found.append(f"{path}: {at}, read as {name}" + (f": {near}" if show else ""))
                    break
    return found


def findings(root, paths, patterns, notes="", dropped=(), show=False):
    """["file:line", and ": text" with SHOW] for every private match in the files, their paths and the notes, and for
    every mention of a doc or script the public repo leaves out (a reader would find nothing). A
    file that isn't text (an image, say) is searched as bytes and in its metadata."""
    found = []
    missing = [d for d in dropped if d.startswith(("docs/", "scripts/"))]
    for path in paths:
        for p in patterns:
            if p.search(path):
                found.append(f"{path}: the path itself")
        file = Path(root) / path
        if file.is_symlink():  # its target is what git stores, and is never followed
            if any(p.search(os.readlink(file)) for p in patterns):
                found.append(f"{path}: what it links to")
            continue
        try:
            text = file.read_text()
        except OSError:
            continue
        except UnicodeDecodeError:
            text = "\0"
        if "\0" in text:  # no text file holds a 0 byte; UTF-16 without accents would pass for UTF-8
            found += binary_findings(path, file.read_bytes(), patterns, show)
            continue
        for n, line in enumerate(text.splitlines(), 1):
            for p in patterns:
                if p.search(line):
                    found.append(f"{path}:{n}" + (f": {line.strip()[:120]}" if show else ""))
            found += [f"{path}:{n}: mentions {d}, which the public repo leaves out" for d in missing
                      if d in line and path != ".public-exclude"]
    for n, line in enumerate(notes.splitlines(), 1):
        for p in patterns:
            if p.search(line):
                found.append(f"release notes:{n}" + (f": {line.strip()[:120]}" if show else ""))
    return found


def signers_at(ref):
    """The keys ("ssh-ed25519 AAAA…") REF's config/release-signers lists; none when it has no such file."""
    try:
        lines = git("show", f"{ref}:{SIGNERS}").splitlines()
    except subprocess.CalledProcessError:
        return []
    found = (re.search(r"(?:^|\s)((?:ssh|sk|ecdsa)-\S+ \S+)", line) for line in lines if not line.startswith("#"))
    return [match[1] for match in found if match]


def accepted_keys(ref):
    """The keys servers accept on a release of REF. They check its tag against the keys of the release
    they run: the ones the release before REF lists, or REF's own while no release lists a key yet."""
    try:
        before = git("describe", "--tags", "--abbrev=0", "--match", "v*", f"{ref}^").strip()
    except subprocess.CalledProcessError:
        before = None
    return (before and signers_at(before)) or signers_at(ref)


def signing_key(ref):
    """The release key's path, once it is sure that servers will accept a release of REF signed with it."""
    key = CONFIG / "release-key"
    public = Path(f"{key}.pub")
    if not key.exists() or not public.exists():
        raise SystemExit(f"No release key ({key}), and releases are signed. Make one, with a passphrase:\n"
                         f"  ssh-keygen -t ed25519 -C 'homeserver releases' -f {key}\n"
                         f"then add its public half to {SIGNERS} and merge that before releasing:\n"
                         f"  printf 'releases namespaces=\"git\" %s\\n' \"$(cut -d' ' -f1,2 {public})\" >> {SIGNERS}")
    mine = " ".join(public.read_text().split()[:2])
    if not signers_at(ref):
        raise SystemExit(f"{ref} lists no key in {SIGNERS}, so a server on it could never check another release. "
                         f"Add the release key and merge that first:\n"
                         f"  printf 'releases namespaces=\"git\" %s\\n' \"$(cut -d' ' -f1,2 {public})\" >> {SIGNERS}")
    if mine not in accepted_keys(ref):
        raise SystemExit(f"Servers would refuse a release of {ref} signed with this release key ({public}): they check "
                         f"it against the keys the release before lists in {SIGNERS} (its own, while no release lists "
                         "one), and this key isn't among them.\nSign with a key that is; a new key signs from the "
                         "release after the one that adds its line.")
    return key


def check(ref, notes="", show=False):
    with tempfile.TemporaryDirectory() as tmp:
        paths, dropped = snapshot(ref, tmp)
        return paths, findings(tmp, paths, load_patterns(), notes, dropped, show)


HOOK = """#!/bin/sh
# Written by scripts/public-export.py hook: a push that holds a private detail is refused (pushed).
# The checkout's own script, or the main checkout's for a branch from before the check existed.
for dir in "$(git rev-parse --show-toplevel)" "$(dirname "$(git rev-parse --path-format=absolute --git-common-dir)")"; do
  grep -q '"pushed"' "$dir/scripts/public-export.py" 2>/dev/null && exec "$dir/scripts/public-export.py" pushed "$1"
done
exit 0
"""


def pushed(remote, lines, patterns):
    """The private matches in what a push to REMOTE would send, from a pre-push hook's lines
    ("<local ref> <local commit> <remote ref> <remote commit>"). An annotated tag's own text and
    author, then the commits the remote doesn't have yet: the files they change, as check reads them
    in the newest one (an image's metadata too), then each commit's authors, message and the lines it
    adds. The second is what a later commit can't take back: a detail added in one commit and removed
    in the next is public all the same. Files in .public-exclude count too: a push sends them."""
    found = []
    for line in lines:
        _, new, there_name, there = line.split()
        if not new.strip("0"):  # the branch is deleted
            continue
        if any(p.search(there_name) for p in patterns):
            found.append(f"{there_name}: the name itself")
        if git("cat-file", "-t", new).strip() == "tag":
            found += [f"tag {line.split()[0]}: {text.strip()[:120]}" for text in git("cat-file", "tag", new).splitlines()
                      if any(p.search(text) for p in patterns)]
        fresh = [new, "--not", f"--remotes={remote}"]
        if there.strip("0") and subprocess.run(["git", "cat-file", "-e", there], cwd=ROOT, capture_output=True).returncode == 0:
            fresh.append(there)
        if not git("rev-list", "--max-count=1", *fresh).strip():
            continue
        with tempfile.TemporaryDirectory() as tmp:
            archive = subprocess.run(["git", "archive", new], cwd=ROOT, capture_output=True, check=True).stdout
            with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
                changed = set(git("log", "--remerge-diff", "--name-only", "--format=", *fresh).splitlines())
                paths = [m.name for m in tar.getmembers() if m.name in changed and not m.isdir()]
                tar.extractall(tmp, [m for m in tar.getmembers() if m.name in set(paths)], filter="tar")
            now = findings(tmp, sorted(paths), patterns, show=True)  # on the computer that pushes, never in CI
        found += now
        said = {entry.split(": ", 1)[-1] for entry in now}
        log = subprocess.run(["git", "log", "-p", "-U0", "--remerge-diff", "--no-color", "--format=%x01%H%n%an <%ae>%n%cn <%ce>%n%B%x02", *fresh],
                             cwd=ROOT, capture_output=True, check=True).stdout
        for entry in re.split(r"\x01(?=[0-9a-f]{40,64}\n)", log.decode(errors="replace"))[1:]:  # a file can hold \x01 too
            head, _, diff = entry.partition("\x02")
            commit, _, message = head.partition("\n")
            author, committer, *message = message.splitlines()
            added = [("its author", author), ("its committer", committer), *(("its message", text) for text in message)]
            file = ""
            for text in diff.splitlines():
                if text.startswith("+++ "):
                    file = text[6:]
                elif text.startswith("+"):
                    added.append((file, text[1:]))
            found += [f"commit {commit[:9]}, {file}: {text.strip()[:120]}" for file, text in added
                      if text.strip()[:120] not in said and any(p.search(text) for p in patterns)]
    return found


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="command", required=True)
    checker = sub.add_parser("check")
    checker.add_argument("ref", nargs="?", default="HEAD")
    checker.add_argument("--notes", default="", help="text checked as the release notes, such as a pull request's title")
    export = sub.add_parser("export")
    export.add_argument("dest")
    export.add_argument("ref", nargs="?", default="HEAD")
    sub.add_parser("key", help="the release key's path, if REF can be released with it").add_argument(
        "ref", nargs="?", default="HEAD")
    sub.add_parser("hook", help="install the pre-push hook that runs pushed")
    sub.add_parser("pushed", help="a pre-push hook's check: its lines on stdin").add_argument("remote")
    args = ap.parse_args()

    if args.command == "check":
        paths, found = check(args.ref, args.notes, show=sys.stdout.isatty())
        print("\n".join(found) if found else f"{len(paths)} files, nothing private.")
        return 1 if found else 0
    if args.command == "export":
        # No private patterns (CI has none): only the mentions of files the public repo leaves out.
        paths, dropped = snapshot(args.ref, args.dest)
        found = findings(args.dest, paths, [], dropped=dropped)
        print("\n".join(found) if found else f"{len(paths)} files in {args.dest}.")
        return 1 if found else 0
    if args.command == "hook":
        path = Path(git("rev-parse", "--path-format=absolute", "--git-common-dir").strip()) / "hooks/pre-push"
        if path.exists() and path.read_text() != HOOK:
            raise SystemExit(f"{path} is another hook: add this line to it, or move it away.\n"
                             '  "$(git rev-parse --show-toplevel)/scripts/public-export.py" pushed "$1" || exit 1')
        path.parent.mkdir(exist_ok=True)
        path.write_text(HOOK)
        path.chmod(0o755)
        print(f"{path}: every push of this clone is checked first.")
        return 0
    if args.command == "pushed":
        if not (CONFIG / "private-patterns").exists():
            return 0
        found = pushed(args.remote, [line for line in sys.stdin.read().splitlines() if line.strip()], load_patterns())
        if found:
            print("\n".join(found) + f"\nNot pushed: {len(found)} private detail{'s' * (len(found) != 1)} in it "
                  f"({CONFIG / 'private-patterns'}). Take it out of the commits, then push again.", file=sys.stderr)
        return 1 if found else 0
    print(signing_key(args.ref))
    return 0


if __name__ == "__main__":
    sys.exit(main())
