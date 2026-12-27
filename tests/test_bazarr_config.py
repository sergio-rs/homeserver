"""Bazarr's providers and Spanish subtitle profiles, and Sonarr's anime tag that picks between them."""
import runpy
import unittest
from pathlib import Path


setup = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/arr-init.py"))
ES = setup["language"]({"MEDIA_LANGUAGE": "es"})


class TagArr:
    name = "sonarr"

    def __init__(self, existing=None):
        self.items = existing or {"tag": [], "autotagging": []}

    def get(self, path):
        return self.items[path]

    def post(self, path, body):
        body = dict(body, id=len(self.items[path]) + 1)
        self.items[path].append(body)
        return body

    def ensure(self, path, name, build, key="name"):
        return setup["Arr"].ensure(self, path, name, build, key)


class BazarrProviderTests(unittest.TestCase):
    def test_keeps_providers_added_in_the_ui(self):
        providers = setup["bazarr_providers"](["opensubtitlescom", "gestdown"], "", ES)
        self.assertEqual(providers[:2], ["opensubtitlescom", "gestdown"])
        self.assertIn("subtitulamostv", providers)
        self.assertEqual(len(providers), len(set(providers)))
        self.assertNotIn("subx", providers)

    def test_subx_only_with_a_key(self):
        self.assertIn("subx", setup["bazarr_providers"]([], "key", ES))

    def test_nothing_to_add_leaves_the_list_alone(self):
        providers = setup["bazarr_providers"]([], "key", ES)
        self.assertEqual(setup["bazarr_providers"](providers, "key", ES), providers)


class BazarrProfileTests(unittest.TestCase):
    def test_fresh_bazarr_gets_both_profiles(self):
        profiles = setup["bazarr_profiles"]([], ES)
        spanish, anime = profiles
        self.assertEqual((spanish["profileId"], spanish["items"][0]["audio_exclude"], spanish["tag"]),
                         (1, "True", None))
        self.assertEqual((anime["profileId"], anime["items"][0]["audio_exclude"], anime["tag"]),
                         (2, "False", "anime"))

    def test_existing_anime_profile_gets_the_tag(self):
        spanish = setup["subtitle_profile"](1, "Español", "es", "True")
        anime = setup["subtitle_profile"](2, "Español (anime)", "es", "False")
        profiles = setup["bazarr_profiles"]([spanish, anime], ES)
        self.assertEqual([p["profileId"] for p in profiles], [1, 2])
        self.assertEqual(profiles[1]["tag"], "anime")

    def test_anime_profile_never_skips_spanish_audio(self):
        spanish = setup["subtitle_profile"](1, "Español", "es", "True")
        anime = setup["subtitle_profile"](4, "Español (anime)", "es", "True", "anime")
        profiles = setup["bazarr_profiles"]([spanish, anime], ES)
        self.assertEqual(profiles[1]["items"][0]["audio_exclude"], "False")
        self.assertEqual(profiles[1]["profileId"], 4)

    def test_profiles_in_place_need_no_change(self):
        profiles = setup["bazarr_profiles"]([], ES)
        self.assertIsNone(setup["bazarr_profiles"](profiles, ES))


class BazarrScoreTests(unittest.TestCase):
    def test_title_only_matches_are_not_taken_automatically(self):
        settings = setup["BAZARR_SETTINGS"]
        self.assertGreaterEqual(settings[("general", "minimum_score")], 90)
        self.assertFalse(settings[("subsync", "use_subsync")])


class AnimeTagTests(unittest.TestCase):
    def test_anime_series_are_tagged(self):
        arr = TagArr()
        setup["anime_auto_tag"](arr)
        rule, = arr.items["autotagging"]
        self.assertEqual(rule["tags"], [arr.items["tag"][0]["id"]])
        self.assertEqual(arr.items["tag"][0]["label"], "anime")
        spec, = rule["specifications"]
        self.assertEqual((spec["implementation"], spec["fields"][0]["value"]), ("SeriesTypeSpecification", 2))

    def test_anime_films_are_japanese_animation(self):
        arr = TagArr()
        arr.name = "radarr"
        setup["anime_auto_tag"](arr)
        rule, = arr.items["autotagging"]
        self.assertEqual({(s["implementation"], s["required"], str(s["fields"][0]["value"]))
                          for s in rule["specifications"]},
                         {("OriginalLanguageSpecification", True, "8"), ("GenreSpecification", True, "['Animation']")})

    def test_rerun_adds_nothing(self):
        arr = TagArr()
        setup["anime_auto_tag"](arr)
        setup["anime_auto_tag"](arr)
        self.assertEqual((len(arr.items["tag"]), len(arr.items["autotagging"])), (1, 1))


if __name__ == "__main__":
    unittest.main()
