#!/usr/bin/env python3
"""Keep a copy of the Docker images this server uses on the backup disk.

    scripts/image-copies.py            copy what is new, and drop what is no longer used
    scripts/image-copies.py restore    load every copy into Docker; needs no internet

A project can close or delete its images, and then a pinned version can't be pulled again: not on a
new machine, nor after a disk breaks. With IMAGE_COPIES=yes in .env, scripts/docker-prune.py runs
this every Sunday before it cleans up.

The copy is BACKUP_DRIVE_DIR/images, an OCI layout (the format `docker save` writes) with every image
in it: a layer that several images share is there once, and a later run writes only new layers. Docker
alone can load it, without this script: tar -C images -c . | docker load

restic's own image is copied too, though no service uses it: with it the backups can be restored when
Backrest is gone (docs/runbook.md, "With restic alone").

An image stays KEEP days after the server stops using it, to go back to the version before. Each
image keeps its digest, so Compose starts the versions pinned in the compose files. That needs
Docker's containerd image store, the default of a new Docker 29: the older store changes digests when
it saves, and this says so instead of making a copy that Compose would refuse.
"""
import argparse
import hashlib
import json
import os
import re
import runpy
import shutil
import subprocess
import sys
import tarfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KEEP = 30 * 86400
SPARE = 10 * 10**9  # Left free on the disk, which is the backups' too.
NAME = "io.containerd.image.name"
USED = "homeserver.last-used"
TOOLS = ("restic/restic:0.19.1",)  # The version docs/runbook.md and scripts/vault-offsite.sh run.
INDEX = "application/vnd.oci.image.index.v1+json"
BLOB = re.compile(r"(?:\./)?blobs/sha256/([0-9a-f]{64})")


class Problem(Exception):
    pass


def full_name(image):
    """The name Docker's store gives an image: redis:8 is docker.io/library/redis:8."""
    name, at, digest = image.partition("@")
    first, slash, _rest = name.partition("/")
    if not slash:
        name = f"docker.io/library/{name}"
    elif not ("." in first or ":" in first or first == "localhost"):
        name = f"docker.io/{name}"
    if not at and ":" not in name.rsplit("/", 1)[1]:
        name += ":latest"
    return name + at + digest


def docker(*args):
    done = subprocess.run(["docker", *args], cwd=ROOT, capture_output=True, text=True)
    if done.returncode:
        raise Problem((done.stderr.strip().splitlines() or [f"docker {args[0]} failed"])[-1])
    return done.stdout


def blob(folder, digest):
    return folder / "blobs/sha256" / digest.removeprefix("sha256:")


def reachable(folder, digest):
    """(every blob of an image that is here, whether one platform of it is complete). An index names
    all platforms and Docker keeps only this machine's, so the others' blobs are missing."""
    path = blob(folder, digest)
    if not path.is_file():
        return set(), False
    content = json.loads(path.read_text())
    found = {digest}
    if "manifests" in content:
        complete = False
        for entry in content["manifests"]:
            blobs, whole = reachable(folder, entry["digest"])
            found |= blobs
            attached = (entry.get("annotations") or {}).get("vnd.docker.reference.type")
            complete |= whole and not attached  # an attestation is not something that runs
        return found, complete
    parts = [content["config"]["digest"], *(layer["digest"] for layer in content.get("layers", []))]
    here = {part for part in parts if blob(folder, part).is_file()}
    return found | here, len(here) == len(set(parts))


def write(path, chunks, digest=None):
    """Write a file whole or not at all; with a digest, only when the contents have it."""
    partial, seen = path.with_name(path.name + ".partial"), hashlib.sha256()
    try:
        with open(partial, "wb") as out:
            for chunk in chunks:
                seen.update(chunk)
                out.write(chunk)
            out.flush()
            os.fsync(out.fileno())
        if digest and seen.hexdigest() != digest:
            raise Problem(f"{digest[:12]} arrived damaged")
        partial.replace(path)
    finally:
        partial.unlink(missing_ok=True)


def save(folder, image, digest):
    """Add an image's missing blobs from `docker save`."""
    process = subprocess.Popen(["docker", "save", image], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    saved = None
    try:
        with tarfile.open(fileobj=process.stdout, mode="r|") as tar:
            for member in tar:
                match = BLOB.fullmatch(member.name)
                if match and not blob(folder, match[1]).is_file():
                    data = tar.extractfile(member)
                    write(blob(folder, match[1]), iter(lambda: data.read(1 << 20), b""), match[1])
                elif member.name.removeprefix("./") == "index.json":
                    saved = json.load(tar.extractfile(member))["manifests"][0]
    except tarfile.TarError:
        pass  # Docker's own words, below, say more.
    finally:
        process.stdout.close()
        said = process.stderr.read().decode().strip()
        process.stderr.close()
        failed = process.wait()
    if failed or not saved:
        raise Problem(said or "docker save wrote nothing")
    if saved["digest"] != digest or not reachable(folder, digest)[1]:
        raise Problem("Docker saved it with another digest: this needs Docker's containerd image store "
                      "(docs/runbook.md, \"A copy of the images\")")
    return {key: saved[key] for key in ("mediaType", "digest", "size")}


def read_index(folder):
    path = folder / "index.json"
    return json.loads(path.read_text())["manifests"] if path.is_file() else []


def copy(folder, images, now, tools=()):
    """Bring the copy up to date with these images; returns ([new ones], {image: what went wrong}). Tools
    are not in Docker, as the clean-up removes them: one is pulled once, and its copy never asks again."""
    (folder / "blobs/sha256").mkdir(parents=True, exist_ok=True)
    write(folder / "oci-layout", [b'{"imageLayoutVersion":"1.0.0"}'])
    entries = {(e["annotations"][NAME], e["digest"]): e for e in read_index(folder)}
    added, problems = [], {}

    def write_index():
        listed = [entries[key] for key in sorted(entries)]
        write(folder / "index.json", [json.dumps({"schemaVersion": 2, "mediaType": INDEX, "manifests": listed},
                                                 indent=1).encode()])

    for image in sorted({*images, *tools}):
        try:
            if image in tools:
                held = next((e for (name, digest), e in entries.items()
                             if name == full_name(image) and reachable(folder, digest)[1]), None)
                if held:
                    held["annotations"][USED] = str(int(now))
                    continue
                docker("pull", "--quiet", image)
            found = json.loads(docker("image", "inspect", image))[0]
            key = (full_name(image), found["Id"])
            entry = entries.get(key)
            if not entry or not reachable(folder, found["Id"])[1]:
                if shutil.disk_usage(folder).free < found["Size"] + SPARE:
                    raise Problem("the backup disk is too full")
                entry = save(folder, image, found["Id"])
                added.append(image)
            if "@" not in image:  # A moved tag or a rebuilt image: two under one name would load in any order.
                entries = {k: e for k, e in entries.items() if k[0] != key[0]}
            entries[key] = {**entry, "annotations": {NAME: key[0], USED: str(int(now))}}
            write_index()
        except (Problem, OSError) as error:
            problems[image] = str(error)
    entries = {key: e for key, e in entries.items() if now - int(e["annotations"][USED]) < KEEP}
    write_index()
    kept = set().union(*(reachable(folder, digest)[0] for _name, digest in entries)) if entries else set()
    for path in (folder / "blobs/sha256").iterdir():
        if f"sha256:{path.name}" not in kept:
            path.unlink()
    return added, problems


def restore(folder):
    if not read_index(folder):
        raise Problem(f"no copies in {folder}")
    tar = subprocess.Popen(["tar", "-C", str(folder), "-c", "."], stdout=subprocess.PIPE)
    load = subprocess.run(["docker", "load"], stdin=tar.stdout)
    tar.stdout.close()
    return tar.wait() or load.returncode


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("command", nargs="?", choices=["copy", "restore"], default="copy")
    args = ap.parse_args()
    env = runpy.run_path(str(ROOT / "scripts/ntfy.py"))["load_env"]()
    drive = env.get("BACKUP_DRIVE_DIR") or "/srv/backup-drive"
    folder = Path(drive) / "images"
    try:
        if args.command == "restore":
            return restore(folder)
        if not os.path.ismount(drive):
            raise Problem(f"the backup disk isn't mounted at {drive}: nothing copied")
        added, problems = copy(folder, docker("compose", "config", "--images").split(), time.time(), TOOLS)
    except Problem as error:
        print(f"Image copies: {error}", file=sys.stderr)
        return 1
    size = sum(p.stat().st_size for p in (folder / "blobs/sha256").iterdir())
    print(f"Image copies: {len(added)} new, {len(read_index(folder))} in all, {size / 1e9:.1f} GB in {folder}")
    for image, why in problems.items():
        print(f"Not copied: {image}: {why}", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
