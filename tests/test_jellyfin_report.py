"""The daily summary that scripts/jellyfin-report.py sends about a shared Jellyfin user."""
import runpy
import unittest
from pathlib import Path

script = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/jellyfin-report.py"))
USER = "5f1c2d3e-0000-4000-8000-000000000001"


def entry(kind, name, date, user=USER.replace("-", "")):
    return {"Type": kind, "Name": name, "Date": date, "UserId": user}


class SummaryTests(unittest.TestCase):
    def test_adds_up_each_title_across_plays(self):
        got = "Rosa is playing La ciudad dormida - El primer tren on Nova 5 Pro"
        stop = "Rosa has finished playing La ciudad dormida - El primer tren on Nova 5 Pro"
        entries = [  # newest first, as Jellyfin returns them
            entry("VideoPlaybackStopped", stop, "2026-10-19T20:40:00.1234567Z"),
            entry("VideoPlayback", got, "2026-10-19T20:00:00.1234567Z"),
            entry("SessionStarted", "Rosa is online from Nova 5 Pro", "2026-10-19T19:59:00Z"),
            entry("VideoPlaybackStopped", stop, "2026-10-19T19:30:00Z"),
            entry("VideoPlayback", got, "2026-10-19T19:00:00Z"),
            entry("VideoPlayback", "admin is playing Duelo on Firefox", "2026-10-19T19:00:00Z",
                  user="someoneelse"),
        ]
        self.assertEqual(script["summary"](entries, USER),
                         "- La ciudad dormida - El primer tren: 1 h 10 min\nOn Nova 5 Pro.")

    def test_short_and_unfinished_plays_still_show(self):
        entries = [
            entry("VideoPlayback", "Rosa is playing Kaze - Episodio 1 on Nova", "2026-10-19T20:13:08Z"),
            entry("VideoPlaybackStopped", "Rosa has finished playing Kaze - Episodio 1 on Nova",
                  "2026-10-19T20:13:17Z"),
            entry("VideoPlayback", "Rosa is playing Tres amigos on TV", "2026-10-19T21:00:00Z"),
        ]
        self.assertEqual(script["summary"](entries, USER),
                         "- Kaze - Episodio 1: under 1 min\n- Tres amigos: under 1 min\nOn Nova and TV.")

    def test_episodes_of_a_show_are_one_line(self):
        def play(title, start, stop):
            return [entry("VideoPlaybackStopped", f"Rosa has finished playing {title} on TV", stop),
                    entry("VideoPlayback", f"Rosa is playing {title} on TV", start)]
        entries = (play("La ciudad dormida - La carta", "2026-10-19T20:00:00Z", "2026-10-19T20:55:00Z")
                   + play("La ciudad dormida - El puente", "2026-10-19T21:00:00Z", "2026-10-19T21:56:00Z")
                   + play("Tres amigos", "2026-10-19T22:00:00Z", "2026-10-19T22:30:00Z"))
        self.assertEqual(script["summary"](entries, USER),
                         "- La ciudad dormida (2 episodes): 1 h 51 min\n- Tres amigos: 30 min\n2 h 21 min in all.\nOn TV.")

    def test_signed_in_without_watching_and_no_activity(self):
        online = [entry("SessionStarted", "Rosa is online from Nova", "2026-10-19T20:00:00Z")]
        self.assertEqual(script["summary"](online, USER), "Opened Jellyfin but watched nothing.\nOn Nova.")
        self.assertIsNone(script["summary"]([], USER))

    def test_one_message_a_day_and_none_when_nobody_opened_it(self):
        self.assertIsNone(script["report_message"]({"Rosa": None}))
        alert = script["report_message"]({"Rosa": "- Tres amigos: 2 h 41 min"})
        self.assertEqual((alert["title"], alert["group"], alert["priority"]),
                         ("What Rosa watched on Jellyfin", "family", 2))
        both = script["report_message"]({"Rosa": "- Tres amigos: 2 h 41 min", "Ana": None})
        self.assertEqual(both["message"], "Rosa:\n- Tres amigos: 2 h 41 min\n\nAna:\nNothing watched.")


if __name__ == "__main__":
    unittest.main()


class FreshMachineTests(unittest.TestCase):
    def test_the_timer_firing_before_init_made_env_is_no_failed_unit(self):
        import shutil, subprocess, sys, tempfile
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as folder:
            shutil.copytree(root / "scripts", Path(folder) / "scripts", ignore=shutil.ignore_patterns("__pycache__"))
            r = subprocess.run([sys.executable, str(Path(folder) / "scripts/jellyfin-report.py")], capture_output=True, text=True)
            self.assertEqual((r.returncode, r.stderr), (0, ""))
