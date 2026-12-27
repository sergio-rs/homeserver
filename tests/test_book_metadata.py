"""scripts/book-metadata.py: a downloaded EPUB gets the synopsis and genres it lacks, and nothing else changes."""
import io
import json
import runpy
import tempfile
import unittest
import urllib.error
import zipfile
from pathlib import Path

script = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/book-metadata.py"))

CONTAINER = '<container><rootfiles><rootfile full-path="OEBPS/content.opf"/></rootfiles></container>'
OPF = """<?xml version="1.0"?>
<package xmlns="http://www.idpf.org/2007/opf" version="2.0">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:title>Los pazos de Ulloa</dc:title>
    <dc:creator>Emilia Pardo Bazán</dc:creator>
    <dc:language>{language}</dc:language>{extra}
  </metadata>
  <manifest/>
</package>"""
OWN = "The copy's own synopsis, long enough to be one."
SUBJECTS = ["Fiction", "Spain, fiction", "Novela española", "Historical fiction", "Accessible book"]


def epub(folder, language="es", extra="", name="book.epub"):
    path = Path(folder) / name
    with zipfile.ZipFile(path, "w") as book:
        book.writestr(zipfile.ZipInfo("mimetype"), "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        book.writestr("META-INF/container.xml", CONTAINER, compress_type=zipfile.ZIP_DEFLATED)
        book.writestr("OEBPS/content.opf", OPF.format(language=language, extra=extra), compress_type=zipfile.ZIP_DEFLATED)
        book.writestr("OEBPS/chapter.xhtml", "<html>text</html>", compress_type=zipfile.ZIP_DEFLATED)
    return path


def opf(path):
    with zipfile.ZipFile(path) as book:
        return book.read("OEBPS/content.opf").decode()


class GenreTests(unittest.TestCase):
    genres = staticmethod(script["genres"])

    def test_a_spanish_book_gets_the_library_s_spanish_names_fiction_first(self):
        subjects = ["Fantasy fiction", "Princes", "FICTION / Fantasy / Epic", "Bénédiction et malédiction"]
        self.assertEqual(self.genres(subjects, "es"), ["Novela", "Fantástico"])
        self.assertEqual(self.genres(subjects, "spa"), ["Novela", "Fantástico"])

    def test_another_language_gets_english_names(self):
        self.assertEqual(self.genres(["Science fiction", "Detective and mystery stories"], "en-GB"),
                         ["Fiction", "Science fiction", "Crime"])

    def test_subjects_that_name_no_genre_give_none(self):
        self.assertEqual(self.genres(["Aristocracy (Social class)", "Clergy", "Spain", None], "es"), [])

    def test_no_more_than_four(self):
        subjects = ["Science fiction", "Fantasy", "Horror", "Adventure stories", "Humorous stories", "Poetry"]
        self.assertEqual(len(self.genres(subjects, "en")), 4)


class SynopsisTextTests(unittest.TestCase):
    plain = staticmethod(script["plain"])

    def test_open_library_s_two_shapes_and_its_markdown(self):
        self.assertEqual(self.plain({"type": "/type/text", "value": "A [novel](https://example.org) of Galicia."}),
                         "A novel of Galicia.")
        self.assertEqual(self.plain("First.\r\n\r\nSecond.\n\n----------\nAlso contained in: [X](y)"), "First.\nSecond.")
        self.assertEqual(self.plain(None), "")


class LookupTests(unittest.TestCase):
    def pages(self, editions, docs=({"key": "/works/OL1W"},)):
        asked = []

        def fetch(path, params=None):
            asked.append((path, params))
            if path == "/search.json":
                return {"docs": list(docs)}
            if path == "/works/OL1W.json":
                return {"description": "In English.", "subjects": SUBJECTS}
            return {"entries": editions}
        return fetch, asked

    def test_the_synopsis_of_an_edition_in_the_book_s_language_wins(self):
        fetch, asked = self.pages([{"languages": [{"key": "/languages/eng"}], "description": "English edition."},
                                   {"languages": [{"key": "/languages/spa"}], "description": {"value": "En español."}}])
        self.assertEqual(script["lookup"]("Los pazos de Ulloa", "Emilia Pardo Bazán", "es-ES", fetch),
                         ("En español.", SUBJECTS))
        self.assertEqual(asked[0][1]["title"], "Los pazos de Ulloa")

    def test_without_one_the_work_s_own_synopsis(self):
        fetch, _ = self.pages([{"languages": [{"key": "/languages/spa"}]}])
        self.assertEqual(script["lookup"]("T", "A", "es", fetch)[0], "In English.")

    def test_a_book_open_library_doesn_t_know(self):
        fetch, asked = self.pages([], docs=())
        self.assertEqual(script["lookup"]("T", "A", "es", fetch), ("", []))
        self.assertEqual([path for path, _ in asked], ["/search.json", "/search.json"])


class EnrichTests(unittest.TestCase):
    enrich = staticmethod(script["enrich"])

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name

    def test_adds_both_and_keeps_the_rest_of_the_file(self):
        path = epub(self.folder)
        added = self.enrich(path, lookup=lambda *_: ("Marqueses & curas <en> Galicia.", SUBJECTS))
        self.assertEqual(added, ["synopsis", "genres"])
        text = opf(path)
        self.assertIn("<dc:description>Marqueses &amp; curas &lt;en&gt; Galicia.</dc:description>", text)
        self.assertIn("<dc:subject>Novela</dc:subject>", text)
        self.assertIn("<dc:subject>Histórico</dc:subject>", text)
        self.assertLess(text.index("<dc:subject>"), text.index("</metadata>"))
        with zipfile.ZipFile(path) as book:
            first = book.infolist()[0]
            self.assertEqual((first.filename, first.compress_type), ("mimetype", zipfile.ZIP_STORED))
            self.assertEqual(book.read("OEBPS/chapter.xhtml"), b"<html>text</html>")
            self.assertIsNone(book.testzip())
        self.assertEqual([p.name for p in Path(self.folder).iterdir()], ["book.epub"])

    def test_adds_only_what_is_missing(self):
        path = epub(self.folder, extra=f"\n    <dc:description>{OWN}</dc:description>")
        self.assertEqual(self.enrich(path, lookup=lambda *_: ("Another.", SUBJECTS)), ["genres"])
        self.assertEqual(opf(path).count("<dc:description>"), 1)
        self.assertIn(OWN, opf(path))

    def test_a_catalogue_code_is_not_a_synopsis_and_is_replaced(self):
        code = '\n    <description xmlns="http://purl.org/dc/elements/1.1/">LIBR8796060</description>'
        path = epub(self.folder, extra=code)
        self.assertEqual(self.enrich(path, lookup=lambda *_: ("A real synopsis.", [])), ["synopsis"])
        self.assertNotIn("LIBR8796060", opf(path))
        self.assertIn("<dc:description>A real synopsis.</dc:description>", opf(path))
        self.assertIn("<dc:language>es</dc:language>\n", opf(path))

    def test_a_catalogue_code_stays_when_nothing_better_is_found(self):
        path = epub(self.folder, extra="\n    <dc:description>LIBR8796060</dc:description>")
        self.assertEqual(self.enrich(path, lookup=lambda *_: ("", SUBJECTS)), ["genres"])
        self.assertIn("LIBR8796060", opf(path))

    def test_a_complete_file_is_not_looked_up_or_rewritten(self):
        path = epub(self.folder, extra=f"\n    <dc:description>{OWN}</dc:description>\n    <dc:subject>Novela</dc:subject>")
        before = path.read_bytes()
        self.assertEqual(self.enrich(path, lookup=lambda *_: self.fail("looked up")), [])
        self.assertEqual(path.read_bytes(), before)

    def test_nothing_found_leaves_the_file_alone(self):
        path = epub(self.folder)
        before = path.read_bytes()
        self.assertEqual(self.enrich(path, lookup=lambda *_: ("", ["Clergy"])), [])
        self.assertEqual(path.read_bytes(), before)

    def test_a_publisher_s_collection_is_not_a_series_and_goes_even_offline(self):
        series = ('\n    <meta content="Penguin Clásicos" name="calibre:series"/>'
                  '\n    <meta name="calibre:series_index" content="1"/>')
        complete = f"\n    <dc:description>{OWN}</dc:description>\n    <dc:subject>Novela</dc:subject>"
        path = epub(self.folder, extra=complete + series)
        self.assertEqual(self.enrich(path, lookup=lambda *_: self.fail("looked up")), ["collection"])
        self.assertNotIn("calibre:series", opf(path))
        self.assertIn("<dc:subject>Novela</dc:subject>\n  </metadata>", opf(path))

        def offline(*_):
            raise urllib.error.URLError("no route")
        other = epub(self.folder, extra='\n    <meta name="calibre:series" content="Tus libros" />', name="other.epub")
        self.assertEqual(self.enrich(other, lookup=offline), ["collection"])
        self.assertNotIn("calibre:series", opf(other))

    def test_a_real_series_stays(self):
        series = ('\n    <meta name="calibre:series" content="Episodios nacionales"/>'
                  '\n    <meta name="calibre:series_index" content="1"/>')
        path = epub(self.folder, extra=f"\n    <dc:description>{OWN}</dc:description>\n    <dc:subject>Novela</dc:subject>" + series)
        before = path.read_bytes()
        self.assertEqual(self.enrich(path, lookup=lambda *_: self.fail("looked up")), [])
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(self.enrich(epub(self.folder, extra=series, name="bare.epub"), lookup=lambda *_: ("", SUBJECTS)), ["genres"])
        self.assertIn('content="Episodios nacionales"', opf(Path(self.folder) / "bare.epub"))

    def test_shelfmark_s_title_and_author_beat_the_copy_s_own(self):
        asked = []
        self.enrich(epub(self.folder), {"title": "Los Pazos de Ulloa", "author": "Emilia Pardo Bazán"},
                    lookup=lambda *a: asked.append(a) or ("", []))
        self.assertEqual(asked, [("Los Pazos de Ulloa", "Emilia Pardo Bazán", "es")])

    def test_an_opf_without_the_dc_prefix_declares_it(self):
        bare = OPF.format(language="en", extra="").replace(' xmlns:dc="http://purl.org/dc/elements/1.1/"', "")
        self.assertIn('<dc:subject xmlns:dc="http://purl.org/dc/elements/1.1/">Fiction</dc:subject>',
                      script["with_metadata"](bare, "", ["Fiction"]))


class MainTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def run_main(self, target, payload, lookup):
        main = script["main"]
        main.__globals__["enrich"].__defaults__ = (None, lookup)
        self.addCleanup(lambda: setattr(main.__globals__["enrich"], "__defaults__", (None, script["lookup"])))
        return main(["book-metadata.py", str(target)], io.StringIO(json.dumps(payload) if payload else ""))

    def test_no_network_never_fails_the_download(self):
        path = epub(self.folder)
        before = path.read_bytes()

        def offline(*_):
            raise urllib.error.URLError("no route")
        self.assertEqual(self.run_main(path, {}, offline), 0)
        self.assertEqual(path.read_bytes(), before)

    def test_the_payload_s_files_and_a_folder_argument(self):
        one, two = epub(self.folder, name="one.epub"), epub(self.folder, name="two.epub")
        (self.folder / "notes.pdf").write_text("not a book")
        found = lambda *_: ("Synopsis.", SUBJECTS)
        self.assertEqual(self.run_main(self.folder, {"paths": {"final_paths": [str(one)]}}, found), 0)
        self.assertIn("Synopsis.", opf(one))
        self.assertNotIn("Synopsis.", opf(two))
        self.assertEqual(self.run_main(self.folder, {}, found), 0)
        self.assertIn("Synopsis.", opf(two))

    def test_something_that_isn_t_an_epub_is_left_alone(self):
        broken = self.folder / "broken.epub"
        broken.write_text("not a zip")
        self.assertEqual(self.run_main(broken, {}, lambda *_: ("S", SUBJECTS)), 0)
        self.assertEqual(broken.read_text(), "not a zip")


if __name__ == "__main__":
    unittest.main()
