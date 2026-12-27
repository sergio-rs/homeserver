"""scripts/public-export.py on a throwaway repo: what blocks a check or a push, what an export leaves out,
and which key may sign a release (scripts/release.sh too, with a local bare repo as its origin)."""
import os
import pty
import shutil
import struct
import subprocess
import tempfile
import unittest
import zlib
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/public-export.py"
# Git as a new machine has it. The computer's own settings can change what these tests see: a
# pre-push hook for every repository (core.hooksPath) that refuses a force push refused the one below.
OWN_GIT_CONFIG = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


def png(*chunks):
    """A 1x1 PNG with these (kind, body) chunks between its header and its pixel."""
    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 0, 0, 0, 0))
            + b"".join(chunk(kind, body) for kind, body in chunks) + chunk(b"IDAT", zlib.compress(b"\0\0")) + chunk(b"IEND", b""))


def webp(*chunks):
    """A WebP file with these (kind, body) chunks after an empty image chunk."""
    body = b"".join(kind + struct.pack("<I", len(data)) + data + b"\0" * (len(data) % 2) for kind, data in ((b"VP8L", b"\x2f"), *chunks))
    return b"RIFF" + struct.pack("<I", 4 + len(body)) + b"WEBP" + body


def gif(*extensions):
    """A 1x1 GIF with these (label, pieces) extension blocks before its image."""
    blocks = b"".join(b"\x21" + bytes([label]) + b"".join(bytes([len(p)]) + p for p in pieces) + b"\0" for label, pieces in extensions)
    return (b"GIF89a" + struct.pack("<HHBBB", 1, 1, 0x80, 0, 0) + b"\0\0\0\xff\xff\xff" + blocks
            + b"\x2c" + struct.pack("<HHHHB", 0, 0, 1, 1, 0) + b"\x02\x02\x44\x01\0" + b"\x3b")


class PublicExportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.repo, config = self.tmp / "repo", self.tmp / "config"
        (self.repo / "scripts").mkdir(parents=True)
        shutil.copy(SCRIPT, self.repo / "scripts/public-export.py")
        shutil.copy(SCRIPT.parent / "version.py", self.repo / "scripts/version.py")
        (self.repo / "README.md").write_text("A home server.\n")
        (self.repo / "notes").mkdir()
        (self.repo / "notes/family.md").write_text("Grandma Rosa watches on the TV.\n")
        (self.repo / ".public-exclude").write_text("# the owner's own notes\nnotes/\n")
        (config / "homeserver").mkdir(parents=True)
        self.key = config / "homeserver/release-key"
        # A key is random letters, and the repo lists it: one that spells the private word would be a finding.
        while True:
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "releases", "-f", str(self.key)], check=True)
            self.signer = 'releases namespaces="git" ' + " ".join(Path(f"{self.key}.pub").read_text().split()[:2])
            if "rosa" not in self.signer.lower():
                break
            self.key.unlink()
        (self.repo / "config").mkdir()
        (self.repo / "config/release-signers").write_text(f"# who may sign a release\n{self.signer}\n")
        self.git("init", "-q", "-b", "main")
        self.commit("first release")
        self.git("tag", "v2026.11.1")
        (config / "homeserver/private-patterns").write_text("# private\nRosa\n")
        self.env = {**os.environ, **OWN_GIT_CONFIG, "XDG_CONFIG_HOME": str(config)}

    def git(self, *args, cwd=None):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd or self.repo,
                              env={**os.environ, **OWN_GIT_CONFIG}, capture_output=True, text=True, check=True).stdout.strip()

    def commit(self, message):
        self.git("add", "-A")
        self.git("commit", "-qm", message)

    def run_export(self, *args):
        return subprocess.run([str(self.repo / "scripts/public-export.py"), *args], cwd=self.repo, env=self.env,
                              capture_output=True, text=True)

    def check_in_a_terminal(self, *args):
        """(exit code, output) of check as a person sees it, where it may show the text it found."""
        ours, theirs = pty.openpty()
        r = subprocess.Popen([str(self.repo / "scripts/public-export.py"), "check", *args], cwd=self.repo, env=self.env,
                             stdout=theirs, stderr=theirs)
        os.close(theirs)
        shown = b""
        with open(ours, "rb", buffering=0) as screen:
            try:
                while part := screen.read(4096):
                    shown += part
            except OSError:  # how Linux says that the program closed the terminal
                pass
        return r.wait(), shown.decode().replace("\r\n", "\n")

    def test_a_private_detail_blocks_and_says_where(self):
        (self.repo / "README.md").write_text("Made for Rosa.\n")
        self.commit("oops")
        self.assertEqual(self.check_in_a_terminal(), (1, "README.md:1: Made for Rosa.\n"))

    def test_outside_a_terminal_the_check_says_where_and_never_what(self):
        (self.repo / "README.md").write_text("A home server.\nMade for Rosa.\n")
        (self.repo / "plain.png").write_bytes(png((b"tEXt", b"Author\0Rosa")))
        (self.repo / "wide.bin").write_bytes(b"\xff" + "for Rosa".encode("utf-16-be") + b"\xff\xff")
        self.commit("oops")
        r = self.run_export("check", "--notes", "feat(tv): Rosa's TV gets subtitles")
        self.assertEqual((r.returncode, r.stderr), (1, ""))
        self.assertEqual(r.stdout.splitlines(), ["README.md:2", "plain.png: byte 48, read as UTF-8",
                                                 "plain.png: PNG tEXt chunk, read as UTF-8", "wide.bin: byte 9, read as UTF-16", "release notes:1"])

    def test_a_private_path_blocks_without_showing_the_pattern(self):
        out = self.blocked({"rosa-tv.txt": b"A list.\n"}, "Rosa\\b\n")
        self.assertEqual(out, "rosa-tv.txt: the path itself\n", "CI's log is public, and the pattern is a secret")

    def blocked(self, files, patterns="Rosa\n"):
        """The check's output once these files are committed; it must have refused them."""
        (self.tmp / "config/homeserver/private-patterns").write_text(patterns)
        for name, data in files.items():
            (self.repo / name).write_bytes(data)
        self.commit("pictures")
        code, out = self.check_in_a_terminal()
        self.assertEqual(code, 1, out)
        return out

    def test_a_private_detail_in_a_png_s_text_or_exif_blocks_and_says_where(self):
        out = self.blocked({
            "plain.png": png((b"tEXt", b"Author\0Rosa")),
            "latin.png": png((b"tEXt", "Comment\0Mu\u00f1oz at home".encode("latin-1"))),
            "packed.png": png((b"zTXt", b"Comment\0\0" + zlib.compress(b"taken on Rosa's phone"))),
            "packed-utf8.png": png((b"iTXt", b"Title\0\x01\0es\0T\xc3\xadtulo\0" + zlib.compress(b"la tele de rosa"))),
            "exif.png": png((b"eXIf", b"MM\0\x2a\0\0\0\x08" + "Rosa".encode("utf-16-le"))),
        }, "Rosa\nMu\u00f1oz\n")
        self.assertIn("plain.png: PNG tEXt chunk, read as UTF-8: Author.Rosa", out)
        self.assertIn("latin.png: PNG tEXt chunk, read as Latin-1: Comment.Mu\u00f1oz at home", out)
        self.assertIn("packed.png: PNG zTXt chunk, read as UTF-8: Comment.taken on Rosa's phone", out)
        self.assertIn("packed-utf8.png: PNG iTXt chunk, read as UTF-8: s.T\u00edtulo.la tele de rosa", out)
        self.assertIn("exif.png: PNG eXIf chunk, read as UTF-16: ", out)
        # Compressed text is in no byte of the file as it is: only reading the chunk finds it.
        self.assertNotIn("packed.png: byte", out)

    def test_a_private_detail_in_a_webp_s_or_a_gif_s_metadata_blocks_and_says_where(self):
        out = self.blocked({
            "photo.webp": webp((b"EXIF", b"II\x2a\0\x08\0\0\0Rosa's camera\0"), (b"XMP ", b"<x:xmpmeta><dc:creator>rosa</dc:creator></x:xmpmeta>")),
            # A GIF stores a comment in pieces: here the name is cut in two.
            "demo.gif": gif((0xFE, [b"recorded by Ro", b"sa"]), (0xFF, [b"XMP DataXMP", b"<dc:creator>Rosa</dc:creator>"])),
        })
        self.assertIn("photo.webp: WebP EXIF chunk, read as UTF-8: ", out)
        self.assertIn("photo.webp: WebP XMP chunk, read as UTF-8: xmpmeta><dc:creator>rosa</dc:creator>", out)
        self.assertIn("demo.gif: GIF comment, read as UTF-8: recorded by Rosa", out)
        self.assertIn("demo.gif: GIF application block, read as UTF-8: ", out)

    def test_a_private_detail_in_an_svg_blocks_like_in_any_text_file(self):
        out = self.blocked({"logo.svg": b'<svg xmlns="http://www.w3.org/2000/svg">\n<title>Rosa\'s logo</title>\n</svg>\n'})
        self.assertIn("logo.svg:2: <title>Rosa's logo</title>", out)

    def test_any_other_binary_file_is_searched_byte_by_byte(self):
        out = self.blocked({
            "data.bin": b"\xff\xfe\x00\x01 made for ROSA \xff",
            "wide.bin": b"\xff" + "for Rosa".encode("utf-16-be") + b"\xff\xff",
            "wide.txt": "A note for Rosa.\n".encode("utf-16-le"),  # every byte of it is valid UTF-8 too
            "cut.png": png((b"tEXt", b"Author\0Rosa"))[:60],
        })
        self.assertIn("data.bin: byte 14, read as UTF-8: ", out)
        self.assertIn("wide.bin: byte 9, read as UTF-16: for Rosa", out)
        self.assertIn("wide.txt: byte 22, read as UTF-16: A note for Rosa.", out)
        self.assertIn("cut.png: byte 48, read as UTF-8: ", out)

    def test_what_the_pixels_hold_by_chance_is_no_private_detail(self):
        chance = b"\x9c\x01rOsA\x7f"  # compressed pixels are noise, and megabytes of noise spell any short word
        shot = png().replace(zlib.compress(b"\0\0"), chance)
        self.assertIn(b"IDAT" + chance, shot)
        (self.repo / "shot.png").write_bytes(shot)
        (self.repo / "photo.webp").write_bytes(webp((b"ALPH", chance + b"\0"), (b"VP8 ", chance + b"\0")))
        (self.repo / "demo.gif").write_bytes(gif().replace(b"\x02\x02\x44\x01\0", b"\x02\x06" + chance[:6] + b"\0"))
        self.commit("pictures")
        r = self.run_export("check")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        (self.repo / "shot.png").write_bytes(shot + b"rosa")  # after the image's end is no pixel
        self.commit("something after the picture")
        self.assertIn("shot.png: byte ", self.run_export("check").stdout)

    def test_images_without_a_private_detail_pass(self):
        (self.repo / "shot.png").write_bytes(png((b"tEXt", b"Software\0a screenshot tool"), (b"zTXt", b"Comment\0\0" + zlib.compress(b"the home page"))))
        (self.repo / "photo.webp").write_bytes(webp((b"EXIF", b"II\x2a\0\x08\0\0\0a camera\0")))
        (self.repo / "demo.gif").write_bytes(gif((0xFE, [b"a demo"]), (0xFF, [b"NETSCAPE2.0", b"\x01\0\0"])))
        (self.repo / "cut.gif").write_bytes(gif((0xFE, [b"a demo"]))[:20])
        self.commit("pictures")
        r = self.run_export("check")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("nothing private", r.stdout)

    def push(self, *files, message="a change"):
        """Commit these (name, text) files one commit each, then push main through the hook to a remote
        that already has the first release. Returns the push, and whether the remote took it."""
        remote = self.tmp / "origin.git"
        if not remote.exists():
            subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)
            self.git("remote", "add", "origin", str(remote))
            self.git("push", "-q", "origin", "main")
            self.assertEqual(self.run_export("hook").returncode, 0)
        for name, text in files:
            (self.repo / name).write_text(text)
            self.commit(message)
        r = subprocess.run(["git", "push", "origin", "main"], cwd=self.repo, env=self.env, capture_output=True, text=True)
        return r, self.git("rev-parse", "main", cwd=remote) == self.git("rev-parse", "main")

    def test_a_push_without_a_private_detail_goes_through_the_hook(self):
        r, landed = self.push(("README.md", "A home server for everyone.\n"))
        self.assertTrue(landed, r.stderr)

    def test_a_push_with_a_private_detail_is_refused_before_it_leaves(self):
        r, landed = self.push(("README.md", "Made for Rosa.\n"))
        self.assertFalse(landed)
        self.assertIn("README.md:1: Made for Rosa.", r.stderr)
        self.assertIn("Not pushed: 1 private detail", r.stderr)

    def test_a_detail_one_commit_adds_and_the_next_removes_is_refused_too(self):
        r, landed = self.push(("README.md", "Made for Rosa.\n"), ("README.md", "A home server.\n"))
        self.assertFalse(landed, "the first commit would be public for good")
        self.assertRegex(r.stderr, r"commit [0-9a-f]{7,}, README.md: Made for Rosa\.")

    def test_a_private_commit_message_is_refused(self):
        r, landed = self.push(("README.md", "A server.\n"), message="docs: what Rosa asked for")
        self.assertFalse(landed)
        self.assertRegex(r.stderr, r"commit [0-9a-f]{7,}, its message: docs: what Rosa asked for")

    def test_a_private_detail_in_a_left_out_file_is_refused(self):
        r, landed = self.push(("notes/family.md", "Rosa watches on the new TV.\n"))
        self.assertFalse(landed, "the file goes with the push")
        self.assertIn("notes/family.md:1: Rosa watches", r.stderr)

    def test_a_private_author_is_refused(self):
        self.push()
        self.git("-c", "user.name=Rosa Example", "commit", "-q", "--allow-empty", "-m", "a change")
        r, landed = self.push()
        self.assertFalse(landed)
        self.assertRegex(r.stderr, r"commit [0-9a-f]{7,}, its author: Rosa Example <")
        self.assertRegex(r.stderr, r"commit [0-9a-f]{7,}, its committer: Rosa Example <")

    def test_a_private_tag_message_is_refused_on_a_commit_the_remote_has(self):
        self.push()
        push = lambda tag: subprocess.run(["git", "push", "origin", tag], cwd=self.repo, env=self.env, capture_output=True, text=True)
        self.git("tag", "-a", "v9", "-m", "Rosa's release")
        r = push("v9")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("tag refs/tags/v9: Rosa's release", r.stderr)
        self.git("tag", "-a", "v10", "-m", "a release")
        self.assertEqual(push("v10").returncode, 0)

    def test_a_private_link_target_is_refused_and_blocks_the_check(self):
        (self.repo / "films").symlink_to("../rosa/films")
        r, landed = self.push(("README.md", "A server.\n"))
        self.assertFalse(landed)
        self.assertIn("films: what it links to", r.stderr)
        self.assertEqual((self.run_export("check").returncode, "rosa" in self.run_export("check").stdout), (1, False))

    def test_a_detail_that_only_a_merge_adds_is_refused(self):
        self.push()
        self.git("checkout", "-qb", "side", "HEAD~0")
        self.git("commit", "-q", "--allow-empty", "-m", "side")
        self.git("checkout", "-q", "main")
        self.git("commit", "-q", "--allow-empty", "-m", "a change")
        self.git("merge", "-q", "--no-ff", "--no-commit", "side")
        (self.repo / "README.md").write_text("Made for Rosa.\n")
        self.commit("merge side")
        r, landed = self.push(("README.md", "A server.\n"))
        self.assertFalse(landed)
        self.assertRegex(r.stderr, r"commit [0-9a-f]{7,}, README.md: Made for Rosa\.")

    def test_a_private_branch_name_is_refused(self):
        self.push()
        r = subprocess.run(["git", "push", "origin", "main:fix-rosa-tv"], cwd=self.repo, env=self.env, capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("refs/heads/fix-rosa-tv: the name itself", r.stderr)

    def test_a_file_with_control_characters_is_no_obstacle(self):
        r, landed = self.push(("keys.txt", "a\x01b\n\x01c\n"))
        self.assertTrue(landed, r.stderr)

    def test_a_computer_without_patterns_pushes_freely(self):
        self.push()
        (self.tmp / "config/homeserver/private-patterns").unlink()
        r, landed = self.push(("README.md", "Made for Rosa.\n"))
        self.assertTrue(landed, "a contributor has no list of the owner's private details")

    def test_private_notes_block_the_check(self):
        self.assertEqual(self.check_in_a_terminal("--notes", "feat(tv): Rosa's TV gets subtitles"),
                         (1, "release notes:1: feat(tv): Rosa's TV gets subtitles\n"))
        self.assertEqual(self.run_export("check", "--notes", "feat(tv): subtitles").returncode, 0)

    def test_a_mention_of_a_left_out_doc_blocks(self):
        (self.repo / "docs").mkdir()
        (self.repo / "docs/plan.md").write_text("The owner's plan.\n")
        (self.repo / ".public-exclude").write_text("notes/\ndocs/plan.md\n")
        (self.repo / "README.md").write_text("See docs/plan.md for why.\n")
        self.commit("plan")
        r = self.run_export("check")
        self.assertEqual(r.returncode, 1)
        self.assertIn("README.md:1: mentions docs/plan.md, which the public repo leaves out", r.stdout)

    def test_export_writes_the_public_files_without_the_private_patterns(self):
        (self.tmp / "config/homeserver/private-patterns").unlink()
        r = self.run_export("export", str(self.tmp / "mirror"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        files = sorted(str(f.relative_to(self.tmp / "mirror")) for f in (self.tmp / "mirror").rglob("*") if f.is_file())
        self.assertEqual(files, [".public-exclude", "README.md", "config/release-signers", "scripts/public-export.py",
                                 "scripts/version.py"])

    def signed_by_the_release_key(self, tag, cwd):
        return subprocess.run(["git", "-c", f"gpg.ssh.allowedSignersFile={self.repo / 'config/release-signers'}",
                               "verify-tag", tag], cwd=cwd, capture_output=True).returncode == 0

    def test_a_key_the_repo_does_not_list_cannot_release(self):
        self.assertEqual(self.run_export("key", "v2026.11.1").stdout.strip(), str(self.key))
        (self.repo / "config/release-signers").write_text("# who may sign a release\n")
        self.commit("no key listed")
        r = self.run_export("key")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("HEAD lists no key in config/release-signers", r.stderr)
        self.git("tag", "-d", "v2026.11.1")  # no release yet lists a key: the first one must list this one
        (self.repo / "config/release-signers").write_text('releases namespaces="git" ssh-ed25519 AAAAsomeoneelse\n')
        self.commit("someone else's key")
        r = self.run_export("key")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("this key isn't among them", r.stderr)

    def test_a_new_key_signs_only_after_the_release_that_adds_it(self):
        old = self.key.rename(self.tmp / "old-key")
        Path(f"{self.key}.pub").rename(self.tmp / "old-key.pub")
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(self.key)], check=True)
        new = 'releases namespaces="git" ' + " ".join(Path(f"{self.key}.pub").read_text().split()[:2])
        (self.repo / "config/release-signers").write_text(f"{self.signer}\n{new}\n")
        self.commit("the next release key")
        r = self.run_export("key")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("Servers would refuse a release of HEAD signed with this release key", r.stderr)
        self.git("tag", "v2026.11.2")  # released with the old key
        (self.repo / "config/release-signers").write_text(f"{new}\n")
        self.commit("the old release key goes")
        self.assertEqual(self.run_export("key").stdout.strip(), str(self.key))
        self.assertTrue(old.exists())

    def test_release_sh_signs_the_tag_and_stops_early_without_the_key(self):
        origin = self.tmp / "origin.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
        shutil.copy(SCRIPT.parent / "release.sh", self.repo / "scripts/release.sh")
        self.commit("the release script")
        self.git("remote", "add", "origin", str(origin))
        self.git("push", "-q", "origin", "main", "main:deployable", "v2026.11.1")
        env = {**self.env, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
               "GIT_COMMITTER_EMAIL": "t@t"}
        run = lambda *args, answers="": subprocess.run([str(self.repo / "scripts/release.sh"), *args], cwd=self.repo,
                                                       env=env, input=answers, capture_output=True, text=True)
        hidden = self.key.rename(self.tmp / "hidden")
        r = run("--yes")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("No release key", r.stderr)
        self.assertEqual(self.git("tag", "--list"), "v2026.11.1", "no tag without the key")
        hidden.rename(self.key)
        r = run(answers="\nn\n")  # only dated releases yet: Enter proposes the final version, never a beta
        self.assertIn("The release after v2026.11.1 can be:\n  final  v1.0.0   (Enter)\n"
                      "  beta   v1.0.0-beta.1\n  rc     v1.0.0-rc.1\n", r.stdout)
        self.assertIn("v1.0.0, on ", r.stdout)
        self.assertEqual(self.git("tag", "--list"), "v2026.11.1", "and \"n\" publishes nothing")
        r = run("beta", "--yes")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        new = [t for t in self.git("tag", "--list", cwd=origin).split() if t != "v2026.11.1"]
        self.assertEqual(new, ["v1.0.0-beta.1"], "a beta of the first version, because it was asked for")
        self.assertIn("Only servers on the beta channel update to it", r.stdout)
        self.assertTrue(self.signed_by_the_release_key(new[0], origin))

        def release(*args, answers=""):
            (self.repo / "README.md").write_text(f"{args} {answers}\n")
            self.commit(f"a change before {args} {answers!r}")
            self.git("push", "-q", "origin", "main", "main:deployable")
            before = set(self.git("tag", "--list", cwd=origin).split())
            r = run(*args, answers=answers)
            made = sorted(set(self.git("tag", "--list", cwd=origin).split()) - before)
            for tag in made:
                self.assertTrue(self.signed_by_the_release_key(tag, origin), tag)
            return r, made

        r, made = release("--yes")  # the usual next one
        self.assertEqual(made, ["v1.0.0-beta.2"], r.stderr)
        r, made = release(answers="rc\ny\n")  # asked: the kind, then whether to publish
        self.assertEqual(made, ["v1.0.0-rc.1"], r.stderr)
        self.assertIn("The release after v1.0.0-beta.2 can be:\n  beta   v1.0.0-beta.3   (Enter)\n"
                      "  rc     v1.0.0-rc.1\n  final  v1.0.0\n", r.stdout)
        self.assertIn("Only servers on the beta channel update to it", r.stdout)
        r, made = release("beta", "--yes")  # a beta after a release candidate would go backwards
        self.assertEqual((r.returncode, made), (1, []))
        self.assertIn("Not beta", r.stderr)
        r, made = release(answers="\nn\n")  # Enter takes the first kind; "n" publishes nothing
        self.assertEqual((r.returncode, made), (1, []))
        self.assertIn("v1.0.0-rc.2, on ", r.stdout)
        r, made = release("rc", "--yes")
        self.assertEqual(made, ["v1.0.0-rc.2"], r.stderr)
        r = run("final", "--yes")  # no commit since: the release candidate becomes the final version as it is
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("No commit since v1.0.0-rc.2", r.stdout)
        self.assertIn("Every server on the releases channel updates to it", r.stdout)
        self.assertTrue(self.signed_by_the_release_key("v1.0.0", origin))
        self.assertEqual(self.git("rev-parse", "v1.0.0^{commit}", cwd=origin), self.git("rev-parse", "v1.0.0-rc.2^{commit}", cwd=origin))
        r = run("--yes")
        self.assertIn("Nothing new: v1.0.0 already has every commit CI passed.", r.stdout)
        self.assertEqual(self.git("tag", "--list", "v1.0.1", cwd=origin), "")
        r, made = release("--yes")
        self.assertEqual(made, ["v1.0.1"], r.stderr)
        r, made = release("beta", answers="y\n")
        self.assertEqual(made, ["v1.1.0-beta.1"], r.stderr)
        self.assertIn("Only servers on the beta channel update to it", r.stdout)
        self.assertEqual(run("major").returncode, 2)


if __name__ == "__main__":
    unittest.main()
