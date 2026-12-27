"""The first owner's server (MEDIA_LANGUAGE=es, TZ=Europe/Madrid, no MEDIA_COUNTRY) is set up exactly as it
was before the language and country settings grew: tests/fixtures/language-es.json is
tests/language_snapshot.py's output for the commit before them (75024a0), and it must not change.
A new language, country or audio choice may not move one score, tag, search term or instruction of his.

When a change to Spanish is meant, say so in the pull request and render the fixture again:
    python3 tests/language_snapshot.py > tests/fixtures/language-es.json
"""
import importlib.util
import json
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("language_snapshot", HERE / "language_snapshot.py")
snapshot = importlib.util.module_from_spec(spec)
spec.loader.exec_module(snapshot)


class SpanishStaysAsItWasTests(unittest.TestCase):
    maxDiff = 4000

    def test_every_output_for_the_first_owner_is_unchanged(self):
        before = json.loads((HERE / "fixtures/language-es.json").read_text())
        now = json.loads(snapshot.dumps(snapshot.render(HERE.parent)))
        for part in before:
            self.assertEqual(now[part], before[part], part)
        self.assertEqual(sorted(now), sorted(before))

    def test_answering_the_new_questions_with_what_he_has_changes_nothing(self):
        # MEDIA_COUNTRY=ES and MEDIA_AUDIO=dubbed are what an unset key means for es: they only quiet doctor.
        before = json.loads((HERE / "fixtures/language-es.json").read_text())
        now = json.loads(snapshot.dumps(snapshot.render(HERE.parent, {**snapshot.DEFAULT, "MEDIA_COUNTRY": "ES", "MEDIA_AUDIO": "dubbed"})))
        for part in before:
            if part != "settings":
                self.assertEqual(now[part], before[part], part)


if __name__ == "__main__":
    unittest.main()
