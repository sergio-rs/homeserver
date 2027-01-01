"""scripts/database-copies.sh on real SQLite databases: a copy made while the app writes opens, and one
that can't be made is told, never fails the backup and never takes the last good copy away."""
import contextlib
import os
import random
import runpy
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
watch = runpy.run_path(str(ROOT / "scripts/backup-watch.py"))
# An app that never stops writing: small transactions that move pages about, with checkpoints.
WRITER = """
import random, sqlite3, sys
db = sqlite3.connect(sys.argv[1], timeout=60, isolation_level=None)
db.execute("PRAGMA wal_autocheckpoint=50")
n = 0
while True:
    db.execute("BEGIN IMMEDIATE")
    for _ in range(20):
        n += 1
        db.execute("INSERT INTO t (k, v) VALUES (?, ?)", (random.random(), "x" * random.randint(10, 3000)))
    db.execute("DELETE FROM t WHERE id IN (SELECT id FROM t ORDER BY k LIMIT 19)")
    db.execute("COMMIT")
    if n == 20:
        print("writing", flush=True)
"""


def ok(path):
    with contextlib.closing(sqlite3.connect(path)) as db:
        return db.execute("PRAGMA integrity_check").fetchone()[0]


@unittest.skipUnless(shutil.which("sqlite3") and shutil.which("flock"), "needs sqlite3 and flock, as Backrest's image has")
class DatabaseCopiesTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.live, self.copies = Path(folder.name) / "app data", Path(folder.name) / "copies"
        self.copies.mkdir()

    def database(self, name, rows=200, journal="wal"):
        path = self.live / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.closing(sqlite3.connect(path)) as db:
            db.execute(f"PRAGMA journal_mode={journal}")
            db.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, k REAL, v TEXT)")
            db.execute("CREATE INDEX i ON t (k)")
            db.executemany("INSERT INTO t (k, v) VALUES (?, ?)", [(random.random(), "y" * 500) for _ in range(rows)])
            db.commit()
        return path

    def run_script(self, **env):
        r = subprocess.run(["sh", str(ROOT / "scripts/database-copies.sh")], capture_output=True, text=True, timeout=120,
                           env={**os.environ, "SOURCES": str(self.live), "COPIES": str(self.copies), "LOCK_WAIT": "1",
                                "KEEP_FREE_KB": "0", **env})
        self.assertEqual(r.returncode, 0, "it never fails the backup: " + r.stdout + r.stderr)
        return (self.copies / "failed.txt").read_text()

    def rows(self, name):
        with contextlib.closing(sqlite3.connect(self.copies / name)) as db:
            return db.execute("SELECT count(*) FROM t").fetchone()[0]

    def test_a_copy_made_while_the_app_writes_opens_whole(self):
        live = self.database("app/data.db", rows=20000)
        writer = subprocess.Popen([sys.executable, "-c", WRITER, str(live)], stdout=subprocess.PIPE, text=True)
        self.addCleanup(writer.stdout.close)
        self.addCleanup(writer.wait)
        self.addCleanup(writer.kill)
        self.assertEqual(writer.stdout.readline(), "writing\n")
        for _ in range(5):
            self.assertEqual(self.run_script(), "")
            self.assertEqual(ok(self.copies / "app/data.db"), "ok")
            self.assertGreater(self.rows("app/data.db"), 20000)
        self.assertIsNone(writer.poll(), "the app went on writing")

    def test_a_locked_database_is_told_and_the_others_are_copied(self):
        held = self.database("held/data.sqlite", journal="delete")
        self.database("other/data.sqlite3")
        self.assertEqual(self.run_script(), "")
        with contextlib.closing(sqlite3.connect(held, isolation_level=None)) as app:
            app.execute("INSERT INTO t (k, v) VALUES (1, 'new')")
            os.utime(held, (time.time() + 5, time.time() + 5))
            app.execute("BEGIN EXCLUSIVE")
            (self.copies / "other/data.sqlite3").unlink()
            failed = self.run_script()
        self.assertRegex(failed, r"^held/data\.sqlite: .*locked.*\n$")
        self.assertEqual((self.rows("held/data.sqlite.old"), self.rows("other/data.sqlite3")), (200, 200))
        self.assertEqual(self.run_script(), "", "told only while it lasts")
        self.assertFalse((self.copies / "held/data.sqlite.old").exists())
        self.assertEqual(self.rows("held/data.sqlite"), 201)

    def test_a_database_removed_during_the_run_does_not_stop_the_others(self):
        for app in ("a", "b", "c"):
            self.database(f"{app}/data.db")
        with tempfile.TemporaryDirectory() as tools:
            sqlite = Path(tools) / "sqlite3"  # the first copy also removes the second app's database
            sqlite.write_text('#!/bin/sh\n[ -e "$0.ran" ] || rm "$SOURCES/$(sed -n 2p .changed)"\n: > "$0.ran"\n'
                              f'exec {shutil.which("sqlite3")} "$@"\n')
            sqlite.chmod(0o755)
            self.assertEqual(self.run_script(PATH=f"{tools}:{os.environ['PATH']}"), "")
        self.assertEqual(len([*self.copies.rglob("data.db")]), 2)

    def test_a_damaged_database_is_told_and_keeps_its_last_good_copy(self):
        live = self.database("app/data.db", rows=2000)
        self.database("other/data.db")
        self.run_script()
        with open(live, "r+b") as file:
            file.seek(4096 * 20)
            file.write(os.urandom(4096 * 5))
        os.utime(live, (time.time() + 5, time.time() + 5))
        self.assertRegex(self.run_script(), r"^app/data\.db: damaged: .+\n$")
        self.assertEqual((ok(self.copies / "app/data.db.old"), self.rows("app/data.db.old")), ("ok", 2000))
        self.assertFalse((self.copies / "app/data.db").exists())
        self.run_script()
        self.assertEqual(self.rows("app/data.db.old"), 2000, "kept for as long as it fails")

    def test_a_database_that_lost_its_header_is_told_and_keeps_its_last_good_copy(self):
        live = self.database("app/data.db")
        self.run_script()
        for lost in (b"\0" * 20000, b""):
            live.write_bytes(lost)
            self.assertRegex(self.run_script(), r"^app/data\.db: damaged: .+\n$")
            self.assertEqual(self.rows("app/data.db.old"), 200)

    def test_an_older_file_put_back_with_its_own_date_is_copied_again(self):
        live = self.database("app/data.db", rows=5)
        shutil.copy2(live, live.with_suffix(".kept"))
        os.utime(live.with_suffix(".kept"), (time.time() - 90 * 86400,) * 2)
        with contextlib.closing(sqlite3.connect(live)) as db:
            db.execute("INSERT INTO t (k, v) VALUES (1, 'new')")
            db.commit()
        self.run_script()
        self.assertEqual(self.rows("app/data.db"), 6)
        shutil.copy2(live.with_suffix(".kept"), live)
        self.run_script()
        self.assertEqual(self.rows("app/data.db"), 5)

    def test_a_copy_that_cannot_be_checked_keeps_the_one_before(self):
        live = self.live / "app/data.db"
        live.parent.mkdir(parents=True)

        def write(row):
            with contextlib.closing(sqlite3.connect(live)) as db:
                db.create_collation("app_order", lambda a, b: (a > b) - (a < b))
                db.execute("CREATE TABLE IF NOT EXISTS t (v TEXT COLLATE app_order)")
                db.execute("CREATE INDEX IF NOT EXISTS i ON t (v)")
                db.execute("INSERT INTO t VALUES (?)", (row,))
                db.commit()
            os.utime(live, (time.time() + row, time.time() + row))
        write(1)
        self.assertEqual(self.run_script(), "")
        self.assertFalse((self.copies / "app/data.db.old").exists(), "there was none before it")
        write(2)
        for _ in range(2):  # the second run finds nothing new
            self.assertEqual(self.run_script(), "")
            self.assertEqual((self.rows("app/data.db"), self.rows("app/data.db.old")), (2, 1))
        restored = Path(shutil.copytree(self.live, self.live.parent / "restored"))
        said = self.restore(restored)
        self.assertIn(f"Put back: {restored}/app/data.db\n", said)
        self.assertIn("the one before is in ./app/data.db.old", said)
        self.assertNotIn("Not put back", said)

    def test_no_room_is_told_and_nothing_is_written(self):
        self.database("app/data.db")
        self.assertIn("app/data.db: no room for a copy", self.run_script(KEEP_FREE_KB=str(2**50)))
        self.assertFalse((self.copies / "app/data.db").exists())

    def test_only_what_changed_is_copied_again_and_a_removed_one_goes(self):
        first, second = self.database("a/one.db"), self.database("b/two.db")
        self.run_script()
        made = {name: (self.copies / name).stat().st_mtime_ns for name in ("a/one.db", "b/two.db")}
        with contextlib.closing(sqlite3.connect(first)) as db:
            db.execute("INSERT INTO t (k, v) VALUES (1, 'new')")
            db.commit()
            os.utime(self.live / "a/one.db-wal", (time.time() + 5, time.time() + 5))
            self.run_script()  # still open: the new row is only in the -wal file
        self.assertEqual(self.rows("a/one.db"), 201)
        self.assertNotEqual((self.copies / "a/one.db").stat().st_mtime_ns, made["a/one.db"])
        self.assertEqual((self.copies / "b/two.db").stat().st_mtime_ns, made["b/two.db"], "written once, not every day")
        second.unlink()
        self.run_script()
        self.assertFalse((self.copies / "b/two.db").exists())

    def test_other_files_and_the_apps_with_their_own_dump_are_left_alone(self):
        for name in ("vaultwarden/data/db.sqlite3", "immich/x.db", "sure/x.db", "backrest/databases/a.db", "jellyfin/cache/x.db"):
            self.database(name)
        (self.live / "decypharr").mkdir()
        (self.live / "decypharr/bolt.db").write_bytes(b"\0" * 5000)
        (self.live / "decypharr/empty.db").touch()
        self.assertEqual(self.run_script(), "")
        self.assertEqual([*self.copies.rglob("*.db"), *self.copies.rglob("*.sqlite3")], [])

    def test_without_sqlite_in_the_image_it_says_so_and_keeps_the_copies(self):
        self.database("app/data.db")
        self.run_script()
        self.run_script_without_sqlite()
        self.assertTrue((self.copies / "app/data.db").exists())

    def run_script_without_sqlite(self):
        with tempfile.TemporaryDirectory() as tools:
            for tool in ("sh", "flock", "rm", "find", "chmod", "mv", "wc", "head", "stat", "sort", "tail", "cut"):
                os.symlink(shutil.which(tool), Path(tools) / tool)
            self.assertIn("sqlite3 isn't in Backrest's image", self.run_script(PATH=tools))

    def restore(self, target, copies=None, status=0):
        r = subprocess.run(["sh", str(ROOT / "scripts/database-restore.sh"), str(copies or self.copies), str(target)],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, status, r.stdout + r.stderr)
        return r.stdout

    def test_a_restore_leaves_the_newer_file_of_a_database_that_could_not_be_copied(self):
        held = self.database("app/held.db", journal="delete")
        self.database("app/other.db")
        self.run_script()
        with contextlib.closing(sqlite3.connect(held, isolation_level=None)) as app:
            app.execute("INSERT INTO t (k, v) VALUES (1, 'new')")
            os.utime(held, (time.time() + 5,) * 2)
            app.execute("BEGIN EXCLUSIVE")
            self.run_script()
        restored = Path(shutil.copytree(self.live, self.live.parent / "restored"))
        (restored / "app/held.db-wal").write_bytes(b"its log")
        for copies, target in ((self.copies, restored), (self.copies / "app", restored / "app")):  # the server, one app
            said = self.restore(target, copies)
            self.assertIn(f"Not put back, its copy is from an earlier day: {restored}/app/held.db\n", said)
            self.assertIn(f"Put back: {restored}/app/other.db\n", said)
            self.assertEqual((restored / "app/held.db").read_bytes(), held.read_bytes())
            self.assertTrue((restored / "app/held.db-wal").exists())

    def test_without_sqlite_no_copy_of_a_changed_database_is_restored(self):
        live = self.database("app/data.db")
        self.run_script()
        os.utime(live, (time.time() + 5,) * 2)
        self.run_script_without_sqlite()
        self.assertEqual([p.name for p in (self.copies / "app").iterdir()], ["data.db.old"])

    def test_a_restore_takes_the_folders_with_or_without_a_slash(self):
        self.database("app/data.db")
        self.run_script()
        for first, second in (("", ""), ("/", ""), ("", "/"), ("//", "//")):  # a shell's completion adds one
            with self.subTest(first=first, second=second):
                restored = self.live.parent / "restored"
                restored.mkdir()
                self.restore(f"{restored}{second}", f"{self.copies}/app{first}")
                self.assertEqual([p.name for p in restored.iterdir()], ["data.db"])
                self.assertEqual(ok(restored / "data.db"), "ok")
                self.assertEqual(sorted(p.name for p in self.live.parent.iterdir()), ["app data", "copies", "restored"])
                shutil.rmtree(restored)

    def test_a_restore_takes_only_the_copies(self):
        self.database("app/data.db")
        self.run_script()
        for left_over in (".copy.tmp", ".copy.tmp.said", ".copy.tmp-journal", ".found", ".changed"):
            (self.copies / left_over).touch()
        restored = Path(shutil.copytree(self.live, self.live.parent / "restored"))
        self.restore(restored)
        self.assertEqual([p.name for p in restored.iterdir()], ["app"])

    def test_a_restore_puts_the_copy_over_the_file_that_does_not_open(self):
        self.database("app/data.db", rows=2000).chmod(0o640)
        self.database("app/deep/missing.db")
        self.run_script()
        restored = Path(shutil.copytree(self.live, self.live.parent / "restored"))
        (restored / "app/data.db").write_bytes((restored / "app/data.db").read_bytes()[:4096 * 50] + os.urandom(4096 * 50))
        for left_over in ("-wal", "-shm"):
            (restored / f"app/data.db{left_over}").write_bytes(os.urandom(9000))
        (restored / "app/deep/missing.db").unlink()
        self.restore(restored)
        for name in ("app/data.db", "app/deep/missing.db"):
            self.assertEqual((restored / name).read_bytes(), (self.copies / name).read_bytes())
            self.assertEqual(ok(restored / name), "ok")
        self.assertEqual((restored / "app/data.db").stat().st_mode & 0o777, 0o640, "the app can still open it")
        self.assertFalse((restored / "failed.txt").exists())

    def test_a_restore_on_a_full_disk_leaves_the_file_and_its_log_as_they_were(self):
        self.database("app/data.db")
        self.run_script()
        restored = Path(shutil.copytree(self.live, self.live.parent / "restored"))
        (restored / "app/data.db").write_bytes(b"the restored file")
        (restored / "app/data.db-wal").write_bytes(b"its log")
        with tempfile.TemporaryDirectory() as tools:
            cat = Path(tools) / "cat"
            cat.write_text("#!/bin/sh\nhead -c 100 \"$1\"\necho 'No space left on device' >&2\nexit 1\n")
            cat.chmod(0o755)
            r = subprocess.run(["sh", str(ROOT / "scripts/database-restore.sh"), str(self.copies), str(restored)], capture_output=True,
                               text=True, env={**os.environ, "PATH": f"{tools}:{os.environ['PATH']}"})
        self.assertEqual(r.returncode, 1)
        self.assertIn(f"Not put back, and left as it was: {restored}/app/data.db\n", r.stderr)
        self.assertEqual({p.name: p.read_bytes() for p in (restored / "app").iterdir() if p.suffix != ".db-shm"},
                         {"data.db": b"the restored file", "data.db-wal": b"its log"})

    def test_a_restore_follows_no_link_out_of_the_folder(self):
        self.database("file/data.db")
        self.database("folder/in/data.db")
        self.run_script()
        outside = self.live.parent / "outside"
        outside.mkdir()
        (outside / "data.db").write_bytes(b"somebody else's")
        restored = Path(shutil.copytree(self.live, self.live.parent / "restored"))
        (restored / "file/data.db").unlink()
        (restored / "file/data.db").symlink_to(outside / "data.db")
        shutil.rmtree(restored / "folder/in")
        (restored / "folder/in").symlink_to(outside)
        self.assertIn("Skipped, its folder is a link", self.restore(restored))
        self.assertEqual({p.name: p.read_bytes() for p in outside.iterdir()}, {"data.db": b"somebody else's"})
        self.assertFalse((restored / "file/data.db").is_symlink())
        self.assertEqual(ok(restored / "file/data.db"), "ok")

    def test_a_missing_file_comes_back_closed_to_others(self):
        self.database("app/data.db")
        self.run_script()
        restored = Path(shutil.copytree(self.live, self.live.parent / "restored"))
        (restored / "app/data.db").unlink()
        self.restore(restored)
        self.assertEqual((restored / "app/data.db").stat().st_mode & 0o777, 0o600)

    def test_a_restore_that_put_nothing_back_fails_and_leaves_the_folder_alone(self):
        self.database("gone/data.db")
        self.run_script()
        empty = self.live.parent / "restored"
        empty.mkdir()
        self.assertIn("Skipped", self.restore(empty, status=1))
        self.assertEqual(list(empty.iterdir()), [])

    def test_the_hook_every_installed_backrest_names_runs_it_before_immich(self):
        hook = (ROOT / "scripts/immich-dump.sh").read_text()
        self.assertLess(hook.index("/hooks/database-copies.sh || true"), hook.index("psql"),
                        "with Immich off the script ends early")


class PhoneTests(unittest.TestCase):
    def report(self, failed):
        with tempfile.TemporaryDirectory() as appdata:
            if failed is not None:
                (Path(appdata) / "backrest/databases").mkdir(parents=True)
                (Path(appdata) / "backrest/databases/failed.txt").write_text(failed)
            return watch["report"]({"APPDATA_DIR": appdata}, lambda method, payload, env: {"plans": [], "repos": []})

    def test_a_database_that_was_not_copied_reaches_the_phone_once(self):
        found = self.report("sonarr/sonarr.db: database is locked\n")
        self.assertEqual(found["failed"], {"the copy of sonarr/sonarr.db": "database is locked"})
        alerts, state = watch["watch_plans"](found, {}, 1000, 86400, {})
        self.assertEqual([(a["title"], a["priority"]) for a in alerts], [("A backup failed", 4)])
        self.assertIn("the copy of sonarr/sonarr.db failed: database is locked", alerts[0]["message"])
        self.assertEqual(watch["watch_plans"](found, state, 2000, 86400, {})[0], [])
        self.assertEqual(watch["watch_plans"](self.report(""), state, 3000, 86400, {})[0][0]["title"], "The backups work again")

    def test_a_server_whose_backups_have_not_run_since_the_update_says_nothing(self):
        self.assertEqual(self.report(None)["failed"], {})


if __name__ == "__main__":
    unittest.main()
