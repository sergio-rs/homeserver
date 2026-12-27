"""The viewer policy that scripts/jellyfin-user.py gives people you share Jellyfin with."""
import re
import runpy
import unittest
from pathlib import Path

script = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/jellyfin-user.py"))


class ViewerPolicyTests(unittest.TestCase):
    def test_only_watching_the_chosen_libraries(self):
        fetched = {"IsAdministrator": True, "EnableAllFolders": True, "EnabledFolders": [],
                   "EnableContentDeletion": True, "EnableRemoteControlOfOtherUsers": True,
                   "MaxActiveSessions": 0, "AuthenticationProviderId": "default"}
        policy = script["viewer_policy"](fetched, ["movies-id"], 2)
        self.assertFalse(policy["IsAdministrator"])
        self.assertFalse(policy["EnableAllFolders"])
        self.assertEqual(policy["EnabledFolders"], ["movies-id"])
        self.assertFalse(policy["EnableContentDeletion"])
        self.assertFalse(policy["EnableContentDownloading"])
        self.assertFalse(policy["EnableRemoteControlOfOtherUsers"])
        self.assertEqual(policy["MaxActiveSessions"], 2)
        self.assertTrue(policy["EnableVideoPlaybackTranscoding"])
        self.assertEqual(policy["AuthenticationProviderId"], "default")  # the rest is kept
        self.assertTrue(fetched["IsAdministrator"])  # the fetched policy isn't modified

    def test_spanish_playback_like_the_admin(self):
        media = script["media_init"]
        prefs = media["playback_prefs"](media["language"]({"MEDIA_LANGUAGE": "es"}))
        self.assertEqual(prefs["AudioLanguagePreference"], "spa")
        self.assertEqual(prefs["SubtitleMode"], "Smart")

    def test_password_is_easy_to_type(self):
        pw = script["password"]()
        self.assertRegex(pw, r"^[a-z2-9]{4}-[a-z2-9]{4}-[a-z2-9]{4}$")
        self.assertIsNone(re.search(r"[01oil]", pw))


if __name__ == "__main__":
    unittest.main()
