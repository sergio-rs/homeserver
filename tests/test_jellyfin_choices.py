import contextlib
import io
import runpy
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
choices = runpy.run_path(str(ROOT / "scripts/jellyfin_choices.py"))
watch = runpy.run_path(str(ROOT / "scripts/mount-watch.py"))

SCHEMA = """
create table BaseItems (Id text primary key, Type text, SeriesId text, DateCreated text);
create table UserData (ItemId text, UserId text, CustomDataKey text, AudioStreamIndex integer,
  SubtitleStreamIndex integer, LastPlayedDate text, primary key (ItemId, UserId, CustomDataKey));
create table MediaStreamInfos (ItemId text, StreamIndex integer, StreamType integer, Language text,
  IsForced integer, Title text);
"""
AUDIO, SUB = 0, 2


class Library:
    def __init__(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "jellyfin.db"
        self.c = sqlite3.connect(self.db)
        self.c.executescript(SCHEMA)

    def item(self, id, added, series=None, streams=()):
        self.c.execute("insert into BaseItems values (?, ?, ?, ?)", (id, "Episode" if series else "Movie", series, added))
        self.c.executemany("insert into MediaStreamInfos values (?, ?, ?, ?, ?, ?)",
                           [(id, n, kind, lang, forced, *(title or [None]))
                            for n, (kind, lang, forced, *title) in enumerate(streams)])

    def pick(self, item, audio, subs, played, user="u1", key=None):
        self.c.execute("insert into UserData values (?, ?, ?, ?, ?, ?)", (item, user, key or item, audio, subs, played))
        self.c.commit()

    def row(self, item, user="u1"):
        return self.c.execute("select AudioStreamIndex, SubtitleStreamIndex from UserData where ItemId = ? and UserId = ?",
                              (item, user)).fetchone()


VIDEO = (1, None, 0)
ANIME = (VIDEO, (AUDIO, "jpn", 0), (AUDIO, "spa", 0), (SUB, "spa", 1), (SUB, "spa", 0))
SWAPPED = (VIDEO, (AUDIO, "spa", 0), (AUDIO, "eng", 0), (AUDIO, "jpn", 0), (SUB, "eng", 0), (SUB, "spa", 0))


class ChoicesTests(unittest.TestCase):
    def setUp(self):
        self.lib = Library()
        self.addCleanup(self.lib.tmp.cleanup)

    def fix(self, noted=None):
        fixes = choices["stale"](self.lib.db, noted)
        choices["write"](self.lib.db, fixes)
        return fixes

    def test_a_swapped_film_moves_to_the_noted_languages(self):
        """A film whose "audio 1, subtitles 5" were Spanish in the old file, English and
        German in the remux."""
        self.lib.item("film", "2026-11-20 22:20:31", streams=SWAPPED)
        self.lib.pick("film", 2, 4, "2026-11-20 21:45:58.0013766", key="383498")
        self.fix({"u1|383498": ["spa", -1]})
        self.assertEqual(self.lib.row("film"), (1, -1))

    def test_with_no_clue_the_pick_is_left_alone(self):
        """A stale pick can still land on the right language, by the luck of the numbering."""
        self.lib.item("film", "2026-11-20 22:20:31", streams=SWAPPED)
        self.lib.pick("film", 2, 4, "2026-11-20 21:45:58")
        self.assertEqual(self.fix(), [])
        self.assertEqual(self.lib.row("film"), (2, 4))

    def test_a_pick_already_on_its_language_stays(self):
        self.lib.item("film", "2026-11-20 22:20:31", streams=SWAPPED)
        self.lib.pick("film", 1, 5, "2026-11-20 21:45:58", key="k")
        self.assertEqual(self.fix({"u1|k": ["spa", "spa"]}), [])

    def test_a_pick_made_on_the_current_file_isnt_stale(self):
        self.lib.item("film", "2026-11-20 22:20:31", streams=SWAPPED)
        self.lib.pick("film", 2, -1, "2026-11-20 23:00:00", key="k")
        self.assertEqual(self.fix({"u1|k": ["spa", -1]}), [])
        self.assertEqual(self.lib.row("film"), (2, -1))

    def test_an_episode_follows_the_shows_languages(self):
        """The person watches the anime in Japanese with Spanish subtitles: in the new file those
        are tracks 3 and 5 (the full Spanish subtitles, not the forced ones)."""
        self.lib.item("e1", "2026-10-01 10:00:00", "show", ANIME)
        self.lib.item("e2", "2026-10-01 10:00:00", "show", ANIME)
        self.lib.item("e3", "2026-10-18 14:50:11", "show", SWAPPED)
        self.lib.pick("e1", 1, 4, "2026-10-02 10:00:00")
        self.lib.pick("e2", 1, 4, "2026-10-03 10:00:00")
        self.lib.pick("e3", 1, 4, "2026-10-04 10:00:00")
        self.fix()
        self.assertEqual(self.lib.row("e3"), (3, 5))
        self.assertEqual(self.lib.row("e1"), (1, 4))

    def test_subtitles_kept_off(self):
        self.lib.item("e1", "2026-10-01 10:00:00", "show", ANIME)
        self.lib.item("e2", "2026-10-18 14:50:11", "show", SWAPPED)
        self.lib.pick("e1", 2, -1, "2026-10-02 10:00:00")
        self.lib.pick("e2", 3, 4, "2026-10-04 10:00:00")
        self.fix()
        self.assertEqual(self.lib.row("e2"), (1, -1))

    def test_a_language_the_new_file_lacks_is_forgotten(self):
        self.lib.item("film", "2026-10-18 14:50:11", streams=SWAPPED)
        self.lib.pick("film", 1, None, "2026-10-04 10:00:00", key="k")
        self.fix({"u1|k": ["ger", None]})
        self.assertEqual(self.lib.row("film"), (None, None))

    def test_each_person_their_own(self):
        self.lib.item("e1", "2026-10-01 10:00:00", "show", ANIME)
        self.lib.item("e2", "2026-10-18 14:50:11", "show", SWAPPED)
        self.lib.pick("e1", 1, 4, "2026-10-02 10:00:00", user="me")
        self.lib.pick("e1", 2, -1, "2026-10-02 10:00:00", user="guest")
        self.lib.pick("e2", 2, 4, "2026-10-04 10:00:00", user="me")
        self.lib.pick("e2", 2, 4, "2026-10-04 10:00:00", user="guest")
        self.fix()
        self.assertEqual(self.lib.row("e2", "me"), (3, 5))
        self.assertEqual(self.lib.row("e2", "guest"), (1, -1))

    def test_notes_are_the_up_to_date_picks_languages(self):
        self.lib.item("e1", "2026-10-01 10:00:00", "show", ANIME)
        self.lib.item("e2", "2026-10-18 14:50:11", "show", SWAPPED)
        self.lib.pick("e1", 1, 4, "2026-10-02 10:00:00", key="a")
        self.lib.pick("e2", 1, -1, "2026-10-04 10:00:00", key="b")  # stale: not noted
        self.assertEqual(choices["notes"](self.lib.db), {"u1|a": ["jpn", "spa"]})


class VariantTests(unittest.TestCase):
    """A file with both Spanishes, each only "spa": the household's must be the only match."""
    def setUp(self):
        self.lib = Library()
        self.addCleanup(self.lib.tmp.cleanup)

    def film(self, *titles, lang="spa", id="film"):
        self.lib.item(id, "2026-10-18 15:19:43", streams=(VIDEO, *((AUDIO, lang, 0, t) for t in titles)))
        self.lib.c.commit()

    def mark(self, **env):
        return choices["mark"](self.lib.db, watch["language"](env or {"MEDIA_LANGUAGE": "es"}))

    def audio(self, id="film"):
        return [r[0] for r in self.lib.c.execute("select Language from MediaStreamInfos where ItemId = ? and "
                                                 "StreamType = 0 order by StreamIndex", (id,))]

    def test_latino_gets_its_own_code_beside_castilian(self):
        for n, titles in enumerate((("Spanish 2.0 (Latin American)", "Spanish 2.0 (Spain)"), ("Latin American", "European"),
                                    ("Español (Latinoamericano)", "Español"), ("[Español (Latam)] [Funimation]", None),
                                    ("American Spanish 2.0", "Castilian Spanish 2.0"), ("BTM DD 5.1 LA", "BTM DD 1CH EU"),
                                    ("Español LA [DTS 5.1] [Redoblaje]", "Castellano"),
                                    ("Spagnolo (America Latina)", "Spagnolo (Spagna)"),
                                    ("Espanol LA", "Español (Europa)"), ("Spanish (es-419)", "Spanish (es_ES)"))):
            with self.subTest(titles):
                self.film(*titles, id=f"f{n}")
                self.mark()
                self.assertEqual(self.audio(f"f{n}"), ["es-419", "spa"])
                if titles[1] not in (None, "Español"):  # Said in the title, so Latin America's home marks it too.
                    self.mark(MEDIA_LANGUAGE="es-419")
                    self.assertEqual(self.audio(f"f{n}"), ["spa", "es-ES"])

    def test_a_file_without_the_households_keeps_its_language(self):
        for n, titles in enumerate((("Latino", "Latino (Alt)"), ("Latino", "Comentarios"), ("Castellano", "Español"),
                                    ("Viva.LA.Vida.1080p", "Español"), ("Temporada 1 LA CASA", "Español"),
                                    ("Show 2024 LA [1080p]", "Español"), ("Show [HDTV][Cap.419]", "Español"),
                                    ("Español (Edición Platino)", "Español"), ("Castellano / Latino", "Castellano"),
                                    ("Spanish (Latin America)", "Spanish - Audio Description"),
                                    ("Español (Latinoamérica)", "Español (Audiodescripción)"),
                                    (None, None))):
            with self.subTest(titles):
                self.film(*titles, id=f"f{n}")
                self.assertEqual(self.mark(), 0)

    def test_a_second_night_finds_nothing(self):
        self.film("Latino", "Castellano")
        self.assertEqual(self.mark(), 1)
        self.assertEqual(self.mark(), 0)

    def test_other_homes(self):
        self.film("Castellano", "Latino")
        self.film("Brazilian Portuguese", "Portuguese", lang="por", id="pt")
        self.assertEqual(self.mark(MEDIA_LANGUAGE="en"), 0)
        self.assertEqual(self.mark(MEDIA_LANGUAGE="es", MEDIA_AUDIO="original"), 0)
        self.mark(MEDIA_LANGUAGE="es-419")
        self.assertEqual(self.audio(), ["es-ES", "spa"])
        self.mark(MEDIA_LANGUAGE="pt")
        self.assertEqual(self.audio("pt"), ["pt-BR", "por"])
        self.mark(MEDIA_LANGUAGE="pt-BR")
        self.assertEqual(self.audio("pt"), ["por", "por"])  # "Portuguese" alone may be either.

    def test_brazils_home(self):
        self.film("Portuguese (Portugal)", "Portuguese (Brazil)", lang="por")
        self.mark(MEDIA_LANGUAGE="pt-BR")
        self.assertEqual(self.audio(), ["pt-PT", "por"])

    def test_a_home_that_changes_variant(self):
        self.film("Latino", "Castellano")
        self.mark()
        self.mark(MEDIA_LANGUAGE="es-419")
        self.assertEqual(self.audio(), ["spa", "es-ES"])
        for env in ({"MEDIA_LANGUAGE": "es", "MEDIA_AUDIO": "original"}, {"MEDIA_LANGUAGE": "en"}, {"MEDIA_LANGUAGE": "pt"}):
            with self.subTest(env):
                self.mark()
                self.assertEqual(self.audio(), ["es-419", "spa"])
                self.mark(**env)
                self.assertEqual(self.audio(), ["spa", "spa"])

    def test_a_swapped_files_pick_lands_on_the_households(self):
        """The pick was Spanish; the new file's first Spanish track is the Latin American one."""
        self.film("Latino", "Castellano")
        self.lib.pick("film", 1, None, "2026-10-01 10:00:00", key="k")
        self.mark()
        self.assertEqual(choices["stale"](self.lib.db, {"u1|k": ["spa", None]}), [("film", "u1", "k", 2, None)])

    def test_the_watch_says_what_it_marked_and_outlives_a_busy_database(self):
        self.film("Latino", "Castellano")
        with contextlib.redirect_stdout(io.StringIO()) as out:
            watch["mark_variants"](self.lib.db, {"MEDIA_LANGUAGE": "es"})
            watch["mark_variants"](self.lib.db, {"MEDIA_LANGUAGE": "es"})
        self.assertEqual(out.getvalue(), "jellyfin: 1 audio tracks marked as the other variant of the language\n")
        def busy(db, lang):
            raise sqlite3.OperationalError("database is locked")
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertFalse(watch["mark_variants"](self.lib.db, {}, mark=busy))
            self.assertTrue(watch["mark_variants"](Path(self.lib.tmp.name) / "none.db", {}))
        self.assertEqual(out.getvalue(), "jellyfin: audio variants not marked (database is locked)\n")


class NightlyFixTests(unittest.TestCase):
    """The mount watch's part: Jellyfin stopped while the picks are written, at night, nobody watching."""
    FIX = ("film", "u1", "293660", None, None)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "jellyfin.db"
        self.db.touch()
        self.calls, self.written, self.state = [], [], "running"

    def run_(self, cmd, **kwargs):
        self.calls.append(cmd[1])
        if cmd[1] == "stop":
            self.state = "exited"
        elif cmd[1] == "start" and self.start_works:
            self.state = "running"
        return subprocess.CompletedProcess(cmd, 0, self.state + "\n", "")

    def fix(self, done=(), noted=None, hour=5, watching=False, fixes=(FIX,), start_works=True):
        self.start_works = start_works
        return watch["fix_choices"](self.db, list(done), noted or {}, 0, watching=lambda: watching, run=self.run_,
                                    find=lambda db, noted: list(fixes),
                                    write=lambda db, f: self.written.extend(f) or len(f),
                                    read=lambda db: {"u1|new": ["spa", -1]}, hour=lambda now: hour)

    def test_stops_writes_and_starts_jellyfin(self):
        alerts, done, _noted = self.fix()
        self.assertEqual([c for c in self.calls if c != "inspect"], ["stop", "start"])
        self.assertEqual(self.written, [self.FIX])
        self.assertEqual((alerts, done), ([], ["film|u1|293660"]))

    def test_notes_keep_the_old_ones(self):
        """A swapped pick isn't noted any more; its note from before the swap is what it meant."""
        self.assertEqual(self.fix(noted={"u1|old": ["jpn", "spa"]}, fixes=())[2],
                         {"u1|old": ["jpn", "spa"], "u1|new": ["spa", -1]})

    def test_only_in_the_nightly_hour(self):
        self.assertEqual(self.fix(hour=14), ([], [], {}))
        self.assertEqual(self.calls, [])

    def test_not_while_someone_watches(self):
        self.fix(watching=True)
        self.assertEqual(self.calls, [])

    def test_rows_already_written_are_left_alone(self):
        self.fix(done=["film|u1|293660"])
        self.assertEqual(self.calls, [])

    def test_done_forgets_rows_no_longer_stale(self):
        self.assertEqual(self.fix(done=["old|u1|1"], fixes=())[1], [])

    def test_a_jellyfin_that_wont_start_is_a_problem(self):
        alerts = self.fix(start_works=False)[0]
        self.assertEqual(alerts[0]["title"], "Jellyfin didn't start again")


if __name__ == "__main__":
    unittest.main()
