"""The Release workflow's checks on a pushed tag, run as GitHub runs them (bash -e) on real repositories: it
publishes nothing and moves no branch unless the servers that follow the branch would accept the signature."""
import os
import re
import shutil
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = (ROOT / ".github/workflows/release.yml").read_text()
SIGNERS = "config/release-signers"


def step(name):
    """The shell of the workflow's step whose name starts with NAME."""
    block = re.search(rf"^      - name: {name}.*?(?=^      - |\Z)", WORKFLOW, re.S | re.M).group(0)
    return textwrap.dedent(block.split("run: |\n", 1)[1])


class Repositories(unittest.TestCase):
    """An origin, the maintainer's clone of it, and the job a pushed tag starts."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.origin, self.work = self.tmp / "origin.git", self.tmp / "work"
        self.git(self.tmp, "init", "-q", "--bare", "-b", "main", str(self.origin))
        self.git(self.tmp, "clone", "-q", str(self.origin), str(self.work))
        (self.work / "scripts").mkdir()
        (self.work / "config").mkdir()
        shutil.copy2(ROOT / "scripts/version.py", self.work / "scripts/version.py")
        self.old, self.new = self.key("old"), self.key("new")

    def git(self, cwd, *args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, capture_output=True,
                              text=True, check=True).stdout.strip()

    def key(self, name):
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", name, "-f", str(self.tmp / name)], check=True)
        return 'releases namespaces="git" ' + " ".join((self.tmp / f"{name}.pub").read_text().split()[:2]) + "\n"

    def tag(self, tag, key, signers=None):
        """One more commit CI passed on main, tagged with KEY's signature (None: without one) and pushed."""
        if signers is not None:
            (self.work / SIGNERS).write_text(signers)
        (self.work / "README.md").write_text(tag)
        self.git(self.work, "add", "-A")
        self.git(self.work, "commit", "-q", "--allow-empty", "-m", tag)
        if key:
            self.git(self.work, "-c", "gpg.format=ssh", "-c", f"user.signingkey={self.tmp / key}", "tag", "-s", tag, "-m", tag)
        else:
            self.git(self.work, "tag", "-a", tag, "-m", tag)
        self.git(self.work, "push", "-q", "origin", "HEAD:main", "HEAD:deployable", tag)

    def run_workflow(self, tag):
        """(whether the tag passed the checks, what they said); the branches move when it did."""
        job = Path(tempfile.mkdtemp(dir=self.tmp))
        self.git(self.tmp, "clone", "-q", str(self.origin), str(job))
        self.git(job, "checkout", "-q", "--detach", tag)
        commit = self.git(job, "rev-parse", "HEAD")
        self.git(job, "update-ref", f"refs/tags/{tag}", commit)  # what a checkout of a pushed tag has left behind
        env = {**os.environ, "GITHUB_REF_NAME": tag, "RUNNER_TEMP": str(self.tmp)}
        ran = subprocess.run(["bash", "-e", "-c", step("The tag is")], cwd=job, env=env, capture_output=True, text=True)
        if ran.returncode == 0:
            subprocess.run(["bash", "-e", "-c", step("Move the channels")], cwd=job, env=env, check=True, capture_output=True)
        return ran.returncode == 0, ran.stdout + ran.stderr

    def passes(self, tag):
        passed, said = self.run_workflow(tag)
        self.assertTrue(passed, said)

    def refused(self, tag):
        before = self.git(self.origin, "for-each-ref", "refs/heads")
        passed, said = self.run_workflow(tag)
        self.assertFalse(passed, "it was published")
        self.assertIn(f"{tag} isn't signed by a key that", said)
        self.assertEqual(self.git(self.origin, "for-each-ref", "refs/heads"), before)


class ReleaseWorkflowTests(Repositories):
    def test_the_first_release_is_checked_against_its_own_keys(self):
        self.tag("v1.0.0", "new", signers=self.old)
        self.refused("v1.0.0")
        self.git(self.work, "push", "-q", "origin", ":v1.0.0")
        self.git(self.work, "tag", "-d", "v1.0.0")
        self.tag("v1.0.0", "old")
        self.passes("v1.0.0")
        self.assertEqual(self.git(self.origin, "rev-parse", "stable"), self.git(self.work, "rev-parse", "HEAD"))

    def test_a_tag_without_a_signature_is_refused(self):
        self.tag("v1.0.0", "old", signers=self.old)
        self.passes("v1.0.0")
        self.tag("v1.0.1", None)
        self.refused("v1.0.1")

    def test_a_tag_that_brings_its_own_key_is_refused(self):
        self.tag("v1.0.0", "old", signers=self.old)
        self.passes("v1.0.0")
        self.tag("v1.0.1", "new", signers=self.old + self.new)
        self.refused("v1.0.1")

    def test_a_key_rotates_through_a_release_the_old_one_signed(self):
        self.tag("v1.0.0", "old", signers=self.old)
        self.passes("v1.0.0")
        self.tag("v1.1.0-beta.1", "old", signers=self.old + self.new)  # reaches the beta branch alone
        self.passes("v1.1.0-beta.1")
        self.tag("v1.1.0", "new", signers=self.new)  # stable is still on v1.0.0, which only knows the old key
        self.passes("v1.1.0")
        self.tag("v1.1.1", "old")
        self.refused("v1.1.1")

    def test_a_candidate_that_becomes_the_final_version_as_it_is_passes(self):
        self.tag("v1.0.0-rc.1", "old", signers=self.old)
        self.passes("v1.0.0-rc.1")
        self.git(self.work, "-c", "gpg.format=ssh", "-c", f"user.signingkey={self.tmp / 'old'}", "tag", "-s", "v1.0.0", "-m", "v1.0.0")
        self.git(self.work, "push", "-q", "origin", "v1.0.0")
        self.passes("v1.0.0")


class FirstInstallTests(Repositories):
    """What SECURITY.md tells a person to run on a fresh clone."""
    SECURITY = (ROOT / "SECURITY.md").read_text()
    CHECK = re.search(r"\*\*Before the first install\*\*.*?```console\n(.*?)```", SECURITY, re.S)

    def check_clone(self):
        clone = Path(tempfile.mkdtemp(dir=self.tmp))
        self.git(self.tmp, "clone", "-q", str(self.origin), str(clone))
        script = self.CHECK.group(1).replace("$ git", "git")
        ran = subprocess.run(["bash", "-e", "-c", script], cwd=clone, capture_output=True, text=True)
        return ran, self.git(clone, "rev-parse", "HEAD"), self.git(clone, "branch", "--show-current")

    def test_the_commands_put_the_clone_on_the_signed_release(self):
        self.tag("v1.0.0", "old", signers=self.old)
        self.passes("v1.0.0")
        (self.work / "README.md").write_text("not released yet")
        self.git(self.work, "commit", "-qam", "unreleased")
        self.git(self.work, "push", "-q", "origin", "HEAD:main")
        ran, head, branch = self.check_clone()
        self.assertEqual((ran.returncode, head, branch), (0, self.git(self.work, "rev-parse", "v1.0.0^{commit}"), "main"), ran.stderr)
        self.assertRegex(ran.stderr, r'Good "git" signature for releases with ED25519 key SHA256:')
        self.assertIn("tag v1.0.0", (ran.stdout + ran.stderr).splitlines(), "the version that was signed, for the reader to see")

    def test_a_tag_named_as_the_branch_does_not_put_the_clone_on_a_beta(self):
        self.tag("v1.0.0", "old", signers=self.old)
        self.passes("v1.0.0")
        final = self.git(self.work, "rev-parse", "HEAD")
        self.tag("v1.1.0-beta.1", "old")
        self.git(self.work, "tag", "origin/stable", "v1.1.0-beta.1^{commit}")
        self.git(self.work, "push", "-q", "origin", "refs/tags/origin/stable")
        self.assertEqual(self.check_clone()[1], final)

    def test_the_commands_fail_on_an_unsigned_release(self):
        self.tag("v1.0.0", None, signers=self.old)
        self.git(self.work, "push", "-q", "origin", "HEAD:stable")
        self.assertNotEqual(self.check_clone()[0].returncode, 0)

    def test_the_key_named_there_is_the_one_that_signs(self):
        for line in (ROOT / SIGNERS).read_text().splitlines():
            if line and not line.startswith("#"):
                key = subprocess.run(["ssh-keygen", "-lf", "-"], input=" ".join(line.split()[-2:]), capture_output=True, text=True, check=True)
                self.assertIn(f"`{key.stdout.split()[1]}`", self.SECURITY)


if __name__ == "__main__":
    unittest.main()
