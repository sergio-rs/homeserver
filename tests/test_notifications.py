"""Phone notifications go to their group's topic, open the right page on a tap, and say what
happened in words (scripts/ntfy.py, arr-recovery's gateway, the deploy messages)."""
import json
import os
import runpy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
ntfy = runpy.run_path(str(ROOT / "scripts/ntfy.py"))
deploy = runpy.run_path(str(ROOT / "scripts/deploy.py"))
agent = runpy.run_path(str(ROOT / "services/arr-recovery/agent.py"))
ENV = {"TS_TAILNET": "tail1234.ts.net", "NTFY_TOPIC": "homeserver"}


class HelperTests(unittest.TestCase):
    def test_each_group_has_its_topic_and_the_defaults_hold(self):
        m = ntfy["message"]("Restarted Seerr", "…", 2, group="log", sequence="hung-seerr")
        body = ntfy["payload"](m, ENV)
        self.assertEqual((body["topic"], body["sequence_id"]), ("homeserver-log", "hung-seerr"))
        self.assertNotIn("group", body)
        self.assertNotIn("click", body)
        self.assertEqual(ntfy["payload"](ntfy["message"]("x", "y"), {})["topic"], "homeserver")
        self.assertEqual(ntfy["payload"](ntfy["message"]("x", "y", group="family"), {})["topic"], "homeserver-jellyfin")

    def test_a_group_of_the_servers_own_has_a_topic_named_after_it(self):
        def topic(group, env):
            return ntfy["payload"](ntfy["message"]("x", "y", group=group), env)["topic"]
        self.assertEqual(topic("garden", {}), "homeserver-garden")
        self.assertEqual(topic("garden", {"NTFY_GARDEN_TOPIC": "plants", "NTFY_TOPIC": "home"}), "plants")
        self.assertEqual(topic("garden", {"NTFY_GARDEN_TOPIC": ""}), "homeserver-garden")
        self.assertEqual(topic("pet-door", {"NTFY_PET_DOOR_TOPIC": "door"}), "door")
        self.assertEqual(topic("pet-door", {}), "homeserver-pet-door")

    def test_names_links_and_durations_read_as_words(self):
        self.assertEqual(ntfy["names"](["sonarr", "radarr", "arr-agent"]), "Sonarr, Radarr and the download agent")
        self.assertEqual(ntfy["names"](["jellyfin"]), "Jellyfin")
        self.assertEqual(ntfy["link"]("sonarr", "/activity/queue", ENV), "https://sonarr.tail1234.ts.net/activity/queue")
        self.assertIsNone(ntfy["link"]("sonarr", "", {}))
        self.assertEqual([ntfy["duration"](s) for s in (20, 125, 3600, 12000, 3 * 86400)],
                         ["1 min", "2 min", "1 h", "3 h 20 min", "3 days"])

    def test_env_values_are_read_without_the_quotes_env_set_writes(self):
        with tempfile.NamedTemporaryFile("w", suffix=".env") as file:
            file.write("A=plain\nB=\"two words\"\nC='two words'\nD=it's\nE='\n# F=no\nG=\n")
            file.flush()
            self.assertEqual(ntfy["load_env"](file.name),
                             {"A": "plain", "B": "two words", "C": "two words", "D": "it's", "E": "'", "G": ""})


class GatewayTests(unittest.TestCase):
    def sent(self, body, env=ENV):
        captured = []
        class Response:
            def close(self):
                pass
        def urlopen(request, timeout):
            captured.append(json.loads(request.data))
            return Response()
        with patch.dict(os.environ, {**env, "NTFY_URL": "http://ntfy:8080"}, clear=True), \
                patch.object(agent["urllib"].request, "urlopen", urlopen):
            agent["notify"](body)
        return captured[0]

    def test_groups_links_and_replace_ids_pass_through_when_safe(self):
        sent = self.sent({"title": "TorBox is down", "message": "…", "priority": 5, "group": "log",
                          "click": "https://status.torbox.app", "sequence_id": "debrid-TorBox"})
        self.assertEqual((sent["topic"], sent["click"], sent["sequence_id"]),
                         ("homeserver-log", "https://status.torbox.app", "debrid-TorBox"))
        sent = self.sent({"title": "x", "click": "https://evil.example/x", "sequence_id": "no spaces allowed"})
        self.assertEqual(sent["topic"], "homeserver")
        self.assertNotIn("click", sent)
        self.assertNotIn("sequence_id", sent)
        self.assertNotIn("click", self.sent({"title": "x", "click": "http://sonarr.tail1234.ts.net/"}))

    def test_the_agents_group_reaches_the_agents_topic(self):
        self.assertEqual(self.sent({"title": "5 episodes need you", "group": "agents"})["topic"], "homeserver-agents")

    def test_the_runner_asks_for_a_queue_by_app(self):
        sent = self.sent({"title": "Alien: nothing usable found", "link": ["radarr", "/activity/queue"]})
        self.assertEqual(sent["click"], "https://radarr.tail1234.ts.net/activity/queue")
        self.assertNotIn("click", self.sent({"title": "x", "link": ["immich", "/"]}))
        self.assertNotIn("click", self.sent({"title": "x", "link": ["radarr", "/activity/queue"]}, env={}))


class DeployMessageTests(unittest.TestCase):
    def test_a_docs_only_deploy_is_quiet_and_a_restart_goes_to_the_log(self):
        log = ["84309ca README: the media disk and the RAM stick, for later"]
        self.assertIsNone(deploy["deployed_message"](log, [], []))
        m = deploy["deployed_message"](["9d51d22 Jellyfin: 3 GB memory"], ["jellyfin"], [], "https://github.com/x")
        self.assertEqual((m["title"], m["group"], m["priority"], m["click"]),
                         ("Deployed: Jellyfin: 3 GB memory", "log", 2, "https://github.com/x"))
        self.assertIn("Restarted Jellyfin.", m["message"])

    def test_a_release_lists_its_notes_under_its_name(self):
        m = deploy["deployed_message"](["9d51d22 v1.0.1"], ["jellyfin"], [], notes=["Films start faster", "Backups say when"])
        self.assertEqual(m["title"], "Deployed: v1.0.1")
        self.assertTrue(m["message"].startswith("- Films start faster\n- Backups say when\nRestarted Jellyfin."))
        many = deploy["deployed_message"](["9d51d22 v1.0.1"], ["jellyfin"], [], notes=[f"Change {n}" for n in range(11)])
        self.assertIn("- Change 7\n- and 3 more\n", many["message"])

    def test_a_step_left_for_a_person_is_a_to_do(self):
        log = ["a1 One", "b2 Two"]
        m = deploy["deployed_message"](log, [], ["sudo scripts/bootstrap-host.sh"])
        self.assertEqual((m["title"], m["group"], m["priority"]), ("Deployed, one step left for you: 2 changes",
                                                                    "todo", 3))
        self.assertTrue(m["message"].startswith("**Run on the server:**\n- `sudo scripts/bootstrap-host.sh`\n\n**Changes:**\n- One\n- Two"))

    def test_bodies_are_markdown_with_each_line_break_kept(self):
        body = ntfy["payload"](ntfy["message"]("T", "**New** (2)\n- a\n- b\n3 min in all.\nOn TV."), {})
        self.assertTrue(body["markdown"])
        self.assertEqual(body["message"], "**New** (2)  \n- a  \n- b  \n\n3 min in all.  \nOn TV.")


if __name__ == "__main__":
    unittest.main()
