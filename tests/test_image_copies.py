"""scripts/image-copies.py: the copy of the Docker images on the backup disk is complete, shares layers,
forgets images only once they have been unused for a month, and can be loaded back."""
import hashlib
import io
import json
import os
import re
import runpy
import shutil
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
DAY = 86400
# A docker of files: images/<name with / as _>.tar is what `save` prints, .json what `image inspect` does.
DOCKER = '''#!/bin/sh
cd "$FAKE"; echo "$@" >> calls
case "$1" in
  image) f=$(echo "$3" | tr / _).json; [ -f "$f" ] && cat "$f" || { echo "No such image: $3" >&2; exit 1; } ;;
  save) cat "$(echo "$2" | tr / _).tar" ;;
  load) cat > loaded.tar ;;
  pull) [ ! -f offline ] || { echo "pull access denied" >&2; exit 1; } ;;
esac
'''


def digest(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


class ImageCopies(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.fake, self.copies = Path(folder.name, "fake"), Path(folder.name, "disk/images")
        self.fake.mkdir()
        docker = Path(folder.name, "bin/docker")
        docker.parent.mkdir()
        docker.write_text(DOCKER)
        docker.chmod(0o755)
        env = mock.patch.dict(os.environ, {"FAKE": str(self.fake), "PATH": f"{docker.parent}:{os.environ['PATH']}"})
        env.start()
        self.addCleanup(env.stop)
        self.script = runpy.run_path(str(ROOT / "scripts/image-copies.py"))

    def image(self, name, *layers, damage=False, shown=None):
        """Give the fake docker an image: an index of two platforms, only the first one here."""
        blobs = {digest(data): data for data in (name.encode(), *layers)}
        manifest = json.dumps({"config": {"digest": digest(name.encode())},
                               "layers": [{"digest": digest(data)} for data in layers]}).encode()
        index = json.dumps({"manifests": [{"digest": digest(manifest)}, {"digest": digest(b"another platform")}]}).encode()
        blobs |= {digest(manifest): manifest, digest(index): index}
        file = str(self.fake / name.replace("/", "_"))
        with tarfile.open(file + ".tar", "w") as tar:
            def add(path, data):
                member = tarfile.TarInfo(path)
                member.size = len(data)
                tar.addfile(member, io.BytesIO(data))
            for key, data in blobs.items():
                add("blobs/sha256/" + key[7:], b"x" * len(data) if damage else data)
            add("index.json", json.dumps({"manifests": [{"mediaType": "index", "digest": digest(index), "size": len(index)}]}).encode())
        Path(file + ".json").write_text(json.dumps([{"Id": shown or digest(index), "Size": 1}]))
        return digest(index)

    def copy(self, *images, now=0, free=10**12, tools=()):
        with mock.patch("shutil.disk_usage", return_value=mock.Mock(free=free)):
            return self.script["copy"](self.copies, images, now, tools)

    def names(self):
        return [e["annotations"]["io.containerd.image.name"] for e in json.loads((self.copies / "index.json").read_text())["manifests"]]

    def blobs(self):
        return {path.name for path in (self.copies / "blobs/sha256").iterdir()}

    def saves(self):
        return (self.fake / "calls").read_text().count("save ")

    def test_names_as_dockers_store_writes_them(self):
        for image, name in {"redis:8": "docker.io/library/redis:8", "redis": "docker.io/library/redis:latest",
                            "a/b:1@sha256:0": "docker.io/a/b:1@sha256:0", "a/b@sha256:0": "docker.io/a/b@sha256:0",
                            "docker.io/a/b:1": "docker.io/a/b:1", "ghcr.io/a/b": "ghcr.io/a/b:latest",
                            "localhost:5000/a": "localhost:5000/a:latest"}.items():
            self.assertEqual(self.script["full_name"](image), name)

    def test_a_shared_layer_is_kept_once_and_a_second_run_saves_nothing(self):
        self.image("a:1", b"base", b"a")
        self.image("b:1", b"base", b"b")
        self.assertEqual(self.copy("a:1", "b:1"), (["a:1", "b:1"], {}))
        self.assertEqual(len(self.blobs()), 3 + 2 * 3)
        self.assertEqual(self.copy("a:1", "b:1"), ([], {}))
        self.assertEqual(self.saves(), 2)

    def test_a_lost_layer_is_copied_again(self):
        self.image("a:1", b"base")
        self.copy("a:1")
        (self.copies / "blobs/sha256" / digest(b"base")[7:]).unlink()
        self.assertEqual(self.copy("a:1"), (["a:1"], {}))
        self.assertIn(digest(b"base")[7:], self.blobs())

    def test_an_unused_image_goes_after_a_month_and_leaves_what_others_share(self):
        self.image("a:1@sha256:1", b"base", b"old")
        self.image("a:2@sha256:2", b"base", b"new")
        self.copy("a:1@sha256:1")
        self.copy("a:2@sha256:2", now=29 * DAY)
        self.assertEqual(len(self.names()), 2)
        self.copy("a:2@sha256:2", now=30 * DAY)
        self.assertEqual(self.names(), ["docker.io/library/a:2@sha256:2"])
        self.assertIn(digest(b"base")[7:], self.blobs())
        self.assertNotIn(digest(b"old")[7:], self.blobs())

    def test_a_rebuilt_image_replaces_the_one_of_the_same_name(self):
        self.image("mine:1", b"first")
        self.copy("mine:1")
        self.image("mine:1", b"second")
        self.copy("mine:1", now=DAY)
        self.assertEqual(len(self.names()), 1)
        self.assertNotIn(digest(b"first")[7:], self.blobs())

    def test_one_that_fails_is_named_and_the_others_and_older_copies_stay(self):
        self.image("a:1", b"a")
        self.copy("a:1")
        self.image("b:1", b"b")
        self.image("bad:1", b"c", damage=True)
        added, problems = self.copy("a:1", "b:1", "bad:1", "gone:1", now=DAY)
        self.assertEqual(added, ["b:1"])
        self.assertIn("damaged", problems["bad:1"])
        self.assertIn("No such image", problems["gone:1"])
        self.assertEqual(len(self.names()), 2)
        self.assertFalse([name for name in self.blobs() if name.endswith(".partial")])

    def test_a_tool_is_pulled_once_and_its_copy_outlives_the_image(self):
        self.image("tool:1", b"tool")
        self.assertEqual(self.copy(tools=["tool:1"]), (["tool:1"], {}))
        (self.fake / "tool:1.json").unlink()  # Docker's clean-up
        (self.fake / "offline").touch()       # and its project closed
        self.assertEqual(self.copy(now=40 * DAY, tools=["tool:1"]), ([], {}))
        self.assertEqual(self.copy(now=60 * DAY, tools=["tool:1"]), ([], {}))
        self.assertEqual(self.names(), ["docker.io/library/tool:1"])
        self.assertIn("denied", self.copy(tools=["other:1"])[1]["other:1"])

    def test_the_restic_copied_is_the_one_the_runbook_and_the_vault_copy_run(self):
        for path in ("docs/runbook.md", "scripts/vault-offsite.sh"):
            found = set(re.findall(r"restic/restic:[\w.-]+", (ROOT / path).read_text()))
            self.assertEqual(found, set(self.script["TOOLS"]), path)

    def test_the_older_image_store_is_refused(self):
        self.image("a:1", b"a", shown="sha256:" + "0" * 64)
        self.assertIn("containerd image store", self.copy("a:1")[1]["a:1"])
        self.assertEqual(self.names(), [])

    def test_a_full_disk_is_left_alone(self):
        self.image("a:1", b"a")
        self.assertIn("too full", self.copy("a:1", free=10**9)[1]["a:1"])
        self.assertEqual(self.saves() if "save" in (self.fake / "calls").read_text() else 0, 0)

    def test_restore_gives_docker_the_whole_copy(self):
        self.image("a:1", b"a")
        self.copy("a:1")
        self.assertEqual(self.script["restore"](self.copies), 0)
        with tarfile.open(self.fake / "loaded.tar") as tar:
            names = {name.removeprefix("./") for name in tar.getnames()}
        self.assertLessEqual({"index.json", "oci-layout", "blobs/sha256/" + digest(b"a")[7:]}, names)

    def test_nothing_is_written_when_the_backup_disk_is_not_mounted(self):
        repo = self.fake.parent / "repo"
        (repo / "scripts").mkdir(parents=True)
        for name in ("image-copies.py", "ntfy.py"):
            shutil.copy(ROOT / "scripts" / name, repo / "scripts")
        disk = self.fake.parent / "unplugged"
        disk.mkdir()
        (repo / ".env").write_text(f"BACKUP_DRIVE_DIR={disk}\n")
        done = subprocess.run([str(repo / "scripts/image-copies.py")], capture_output=True, text=True)
        self.assertEqual((done.returncode, list(disk.iterdir())), (1, []))
        self.assertIn("isn't mounted", done.stderr)


if __name__ == "__main__":
    unittest.main()
