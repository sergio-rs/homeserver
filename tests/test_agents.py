"""The agents module (cli/agents.py): the shared memory folder, Syncthing pairing and Claude Code's settings."""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "cli"))
import agents  # noqa: E402


class FakeSyncthing:
    """Syncthing's config API in memory: devices and folders."""

    def __init__(self, my_id="SERVER"):
        self.id, self.devices, self.folders, self.calls = my_id, [], [], []

    def call(self, method, path, body=None):
        self.calls.append((method, path))
        if (method, path) == ("GET", "/rest/config/devices"):
            return self.devices
        if (method, path) == ("POST", "/rest/config/devices"):
            self.devices.append(body)
        elif (method, path) == ("GET", "/rest/config/folders"):
            return self.folders
        elif (method, path) == ("POST", "/rest/config/folders"):
            self.folders.append(body)
        elif method == "PATCH" and path.startswith("/rest/config/folders/"):
            next(f for f in self.folders if f["id"] == path.rsplit("/", 1)[1]).update(body)
        elif (method, path) == ("GET", "/rest/system/status"):
            return {"myID": self.id}
        return None

    def my_id(self):
        return self.id


class SyncthingTests(unittest.TestCase):
    def test_a_folder_is_made_once_then_shared_with_new_devices_only(self):
        st = FakeSyncthing()
        self.assertEqual(agents.ensure_folder(st, "/data/agents", [], agents.VERSIONING), ["shared folder /data/agents"])
        folder = st.folders[0]
        self.assertEqual((folder["id"], folder["ignorePerms"], folder["versioning"]["type"]), ("agents", True, "staggered"))
        self.assertEqual(agents.ensure_folder(st, "/data/agents", ["PC"]), ["shared the folder with 1 more device(s)"])
        self.assertEqual(agents.ensure_folder(st, "/data/agents", ["PC"]), [])
        self.assertEqual(folder["devices"], [{"deviceID": "PC"}])

    def test_a_known_device_is_left_as_it_is(self):
        st = FakeSyncthing()
        st.devices.append({"deviceID": "PC", "name": "mine", "addresses": ["tcp://pc:22000"]})
        self.assertFalse(agents.ensure_device(st, "PC", "pc", ["dynamic"]))
        self.assertEqual(st.devices[0]["name"], "mine")
        self.assertTrue(agents.ensure_device(st, "LAPTOP", "laptop", ["tcp://100.1.2.3:22000"]))

    def test_api_key_and_address_come_from_config_xml(self):
        xml = '<configuration><gui enabled="true" tls="false"><address>127.0.0.1:8385</address><apikey>abc</apikey></gui></configuration>'
        self.assertEqual(agents.config_key(xml), "abc")
        self.assertEqual(agents.gui_base(xml), "http://127.0.0.1:8385")
        self.assertEqual(agents.gui_base('<gui tls="true"><address>0.0.0.0:8384</address></gui>'), "https://127.0.0.1:8384")
        with self.assertRaises(RuntimeError):
            agents.config_key("<configuration/>")

    def test_pair_seeds_shares_and_lets_the_computer_in(self):
        with tempfile.TemporaryDirectory() as tmp:
            st = FakeSyncthing("SRV")
            env = {"APPDATA_DIR": tmp, "TS_TAILNET": "example.ts.net"}
            original = agents.server_syncthing
            agents.server_syncthing = lambda env, opener=None: st
            try:
                answer = agents.pair(env, "PC", "pc", "tcp://100.1.2.3:22000")
            finally:
                agents.server_syncthing = original
            self.assertEqual((answer["device_id"], answer["tailnet"]), ("SRV", "example.ts.net"))
            self.assertEqual(st.devices[0]["addresses"], ["tcp://100.1.2.3:22000"])
            self.assertEqual(st.folders[0]["devices"], [{"deviceID": "PC"}])
            self.assertTrue((Path(tmp) / "syncthing/data/agents/rules").is_dir())
            self.assertTrue((Path(tmp) / "syncthing/data/agents/memory/MEMORY.md").exists())


class FirstSyncTests(unittest.TestCase):
    def fake(self, states):
        class St:
            def call(self, method, path):
                if path == "/rest/system/connections":
                    return {"connections": {"SRV": {"connected": states[0][0]}}}
                return states.pop(0)[1]
        return St()

    def test_it_waits_until_the_servers_files_are_here(self):
        busy = (True, {"state": "syncing", "needTotalItems": 3, "globalTotalItems": 3})
        done = (True, {"state": "idle", "needTotalItems": 0, "globalTotalItems": 3})
        self.assertTrue(agents.wait_for_sync(self.fake([busy, busy, done]), "SRV", sleep=lambda s: None))

    def test_an_empty_view_or_no_connection_is_not_synced(self):
        empty = (True, {"state": "idle", "needTotalItems": 0, "globalTotalItems": 0})
        apart = (False, {"state": "idle", "needTotalItems": 0, "globalTotalItems": 3})
        self.assertFalse(agents.wait_for_sync(self.fake([empty] * 5), "SRV", timeout=8, sleep=lambda s: None))
        self.assertFalse(agents.wait_for_sync(self.fake([apart] * 5), "SRV", timeout=8, sleep=lambda s: None))


class ClaudeLinkTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.claude, self.shared = base / ".claude", base / "shared"
        self.claude.mkdir()
        (self.shared / "rules").mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def test_first_computer_moves_its_instructions_into_the_shared_folder(self):
        (self.claude / "settings.json").write_text(json.dumps({"theme": "dark"}))
        (self.claude / "CLAUDE.md").write_text("# How I work\n")
        (self.claude / "rules").mkdir()
        (self.claude / "rules/models.md").write_text("models\n")
        done, aside = agents.link_claude(self.shared, self.claude)
        settings = json.loads((self.claude / "settings.json").read_text())
        self.assertEqual(settings, {"theme": "dark", "autoMemoryDirectory": str(self.shared / "memory")})
        self.assertEqual((self.claude / "CLAUDE.md").read_text(), "# How I work\n")
        self.assertTrue((self.claude / "CLAUDE.md").is_symlink() and (self.claude / "rules").is_symlink())
        self.assertEqual((self.shared / "rules/models.md").read_text(), "models\n")
        self.assertEqual(aside, [])
        self.assertEqual(agents.link_claude(self.shared, self.claude), ([], []))  # again: nothing to do

    def test_a_different_local_copy_is_kept_aside_not_lost(self):
        (self.shared / "CLAUDE.md").write_text("# shared\n")
        (self.shared / "rules/a.md").write_text("shared a\n")
        (self.claude / "CLAUDE.md").write_text("# mine\n")
        (self.claude / "rules").mkdir()
        (self.claude / "rules/a.md").write_text("my a\n")
        (self.claude / "rules/b.md").write_text("b\n")
        _, aside = agents.link_claude(self.shared, self.claude)
        self.assertEqual((self.claude / "CLAUDE.md").read_text(), "# shared\n")
        self.assertEqual((self.claude / "CLAUDE.md.before-shared").read_text(), "# mine\n")
        self.assertEqual((self.shared / "rules/b.md").read_text(), "b\n")  # new files still join
        self.assertEqual((self.claude / "rules.before-shared/a.md.before-shared").read_text(), "my a\n")
        self.assertEqual(sorted(aside), sorted([str(self.claude / "CLAUDE.md.before-shared"),
                                                str(self.claude / "rules.before-shared")]))

    def test_a_shared_claude_md_with_only_the_block_gives_way_to_mine(self):
        (self.shared / "CLAUDE.md").write_text(agents.BLOCK)
        (self.claude / "CLAUDE.md").write_text("# mine\n")
        _, aside = agents.link_claude(self.shared, self.claude)
        self.assertEqual((aside, (self.shared / "CLAUDE.md").read_text()), ([], "# mine\n"))

    def test_old_per_folder_notes_are_counted(self):
        old = self.claude / "projects/-home-me-repo/memory"
        old.mkdir(parents=True)
        (old / "MEMORY.md").write_text("- index\n")
        (old / "fact.md").write_text("a fact\n")
        self.assertEqual(agents.old_memories(self.claude, self.shared), [str(old / "fact.md")])


class OtherAgentsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.shared = self.home / "server-folder"
        self.shared.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def test_the_block_is_added_once_and_kept_current(self):
        md = self.shared / "CLAUDE.md"
        md.write_text("# How I work\n")
        self.assertTrue(agents.ensure_block(md))
        self.assertEqual(agents.ensure_block(md), [])
        text = md.read_text()
        self.assertTrue(text.startswith("# How I work\n\n<!-- homeserver agents"))
        self.assertIn("~/.local/share/homeserver/agents/memory", text)
        md.write_text(text.replace("Ideas", "Old") + "\nmy own line\n")
        agents.ensure_block(md)
        self.assertEqual(md.read_text().count(agents.BEGIN), 1)
        self.assertIn('"Ideas"', md.read_text())
        self.assertTrue(md.read_text().endswith("my own line\n"))

    def test_an_older_wording_of_the_block_is_brought_up_to_date(self):
        md = self.shared / "CLAUDE.md"
        md.write_text(f"# How I work\n\n{agents.BEGIN}\n## Shared memory and to-do lists\n\nAn older wording.\n{agents.END}\n")
        self.assertTrue(agents.ensure_block(md))
        self.assertNotIn("An older wording.", md.read_text())
        self.assertIn("~/.local/share/homeserver/agents/memory", md.read_text())

    def test_a_section_someone_else_wrote_between_the_markers_is_left_alone(self):
        md = self.shared / "CLAUDE.md"
        own = f"# How I work\n\n{agents.BEGIN}\n## Memory and to-do lists\n\nMy own words.\n{agents.END}\n"
        md.write_text(own)
        self.assertEqual(agents.ensure_block(md), [])
        self.assertEqual(md.read_text(), own)

    def test_the_stable_path_leads_to_the_folder(self):
        self.assertTrue(agents.stable_link(self.shared, self.home))
        self.assertEqual((self.home / agents.STABLE).resolve(), self.shared.resolve())
        self.assertEqual(agents.stable_link(self.shared, self.home), [])
        own = self.home / "own"
        own.mkdir()
        self.assertEqual(agents.stable_link(self.home / agents.STABLE, self.home), [])  # the folder itself

    def test_codex_and_opencode_read_the_shared_claude_md(self):
        (self.shared / "CLAUDE.md").write_text("# shared\n")
        (self.home / ".codex").mkdir()
        (self.home / ".codex/AGENTS.md").write_text("# shared\n")  # same text: replaced by the link
        (self.home / ".config/opencode").mkdir(parents=True)
        (self.home / ".config/opencode/AGENTS.md").write_text("# mine\n")  # differs: kept aside
        done, aside = agents.link_other_agents(self.shared, self.home, {})
        self.assertEqual(len(done), 2)
        for rel in (".codex/AGENTS.md", ".config/opencode/AGENTS.md"):
            self.assertEqual((self.home / rel).read_text(), "# shared\n")
        self.assertEqual(aside, [str(self.home / ".config/opencode/AGENTS.md.before-shared")])
        self.assertEqual(agents.link_other_agents(self.shared, self.home, {}), ([], []))

    def test_antigravity_reads_the_shared_claude_md(self):
        (self.shared / "CLAUDE.md").write_text("# shared\n")
        (self.home / ".gemini").mkdir()  # Gemini CLI's folder too: Antigravity hasn't run yet
        self.assertEqual((agents.installed(self.home, {}), agents.link_other_agents(self.shared, self.home, {})), ([], ([], [])))
        (self.home / ".gemini/antigravity-cli").mkdir()
        (self.home / ".gemini/AGENTS.md").write_text("# mine\n")
        self.assertEqual(agents.installed(self.home, {}), ["Antigravity"])
        done, aside = agents.link_other_agents(self.shared, self.home, {})
        self.assertEqual(done, [f"~/.gemini/AGENTS.md → {self.shared / 'CLAUDE.md'}"])
        self.assertEqual(aside, [str(self.home / ".gemini/AGENTS.md.before-shared")])
        self.assertEqual((self.home / ".gemini/AGENTS.md").read_text(), "# shared\n")
        (self.home / ".gemini/AGENTS.md").unlink()
        (self.home / ".gemini/AGENTS.md").symlink_to(os.path.relpath(self.shared / "CLAUDE.md", self.home / ".gemini"))
        self.assertEqual(agents.link_other_agents(self.shared, self.home, {}), ([], []))  # made by hand: left as it is

    def test_a_first_connect_keeps_your_own_rules_and_the_memory_block(self):
        (self.home / ".gemini/antigravity-cli").mkdir(parents=True)
        (self.home / ".gemini/AGENTS.md").write_text("# mine\n")
        cli = Path(__file__).resolve().parent.parent / "homeserver"
        subprocess.run([sys.executable, str(cli), "agents", "connect", "--folder", str(self.shared), "--yes"], check=True,
                       capture_output=True, stdin=subprocess.DEVNULL, env={"PATH": os.environ["PATH"], "HOME": str(self.home)})
        text = (self.home / ".gemini/AGENTS.md").read_text()
        self.assertTrue(text.startswith("# mine\n") and agents.BLOCK.strip() in text, text)

    def test_an_earlier_file_kept_aside_is_never_overwritten(self):
        (self.shared / "CLAUDE.md").write_text("# shared\n")
        (self.home / ".codex").mkdir()
        (self.home / ".codex/AGENTS.md").write_text("# newer\n")
        (self.home / ".codex/AGENTS.md.before-shared").write_text("# older\n")
        _, aside = agents.link_other_agents(self.shared, self.home, {})
        self.assertEqual(aside, [str(self.home / ".codex/AGENTS.md.before-shared-2")])
        self.assertEqual([(self.home / ".codex" / f"AGENTS.md.before-shared{n}").read_text() for n in ("", "-2")], ["# older\n", "# newer\n"])

    def test_an_assistant_that_isnt_installed_is_left_alone(self):
        (self.shared / "CLAUDE.md").write_text("x")
        self.assertEqual(agents.link_other_agents(self.shared, self.home, {}), ([], []))
        self.assertEqual(agents.add_mcp_everywhere(self.home, "t", "https://tasks", {}), ([], []))
        self.assertEqual((agents.installed(self.home, {}), agents.known_vikunja_token(self.home, {}, "https://tasks")), ([], ""))
        for folder in (".claude", ".claude.json", ".codex", ".config"):
            self.assertFalse((self.home / folder).exists(), folder)

    def test_codex_alone_in_a_folder_of_its_own_choice(self):
        (self.shared / "CLAUDE.md").write_text("# shared\n")
        (self.shared / "skills/verify").mkdir(parents=True)
        (self.shared / "skills/verify/SKILL.md").write_text("x")
        where = {"CODEX_HOME": str(self.home / "elsewhere/codex"), "XDG_CONFIG_HOME": str(self.home / "xdg")}
        Path(where["CODEX_HOME"]).mkdir(parents=True)
        self.assertEqual(agents.installed(self.home, where), ["Codex"])
        done, _ = agents.link_other_agents(self.shared, self.home, where)
        self.assertEqual(done, [f"~/elsewhere/codex/AGENTS.md → {self.shared / 'CLAUDE.md'}"])
        agents.link_skills(self.shared, self.home, where)
        self.assertTrue((self.home / ".agents/skills/verify").is_symlink())
        self.assertEqual(agents.add_mcp_everywhere(self.home, "tk", "https://tasks", where)[0], ["to-do lists in Codex"])
        self.assertEqual(agents.known_vikunja_token(self.home, where, "https://tasks"), "tk")  # asked for once, not at every run
        for other in ("https://tasks.other", "https://task", ""):  # never sent to a server it isn't for
            self.assertEqual(agents.known_vikunja_token(self.home, where, other), "")
        self.assertFalse((self.home / ".claude").exists() or (self.home / ".codex").exists())
        (self.home / "xdg/opencode").mkdir(parents=True)
        self.assertEqual(agents.installed(self.home, where), ["Codex", "OpenCode"])


class SkillLinkTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.home, self.shared = base / "home", base / "shared"
        for name in ("verify", "grilling"):
            (self.shared / "skills" / name).mkdir(parents=True)
            (self.shared / "skills" / name / "SKILL.md").write_text(f"name: {name}\n")
        (self.shared / "skills/notes").mkdir()  # no SKILL.md: not a skill
        (self.home / ".claude").mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def skill(self, rel):
        return (self.home / rel / "SKILL.md").read_text()

    def test_claude_and_the_other_assistants_get_the_same_skills(self):
        (self.home / ".codex").mkdir()
        done, kept = agents.link_skills(self.shared, self.home, {})
        self.assertEqual((len(done), kept), (4, []))
        for d in (".claude/skills", ".agents/skills"):
            self.assertEqual(self.skill(f"{d}/verify"), "name: verify\n")
            self.assertFalse((self.home / d / "notes").exists())
        self.assertEqual(agents.link_skills(self.shared, self.home, {}), ([], []))  # again: nothing to do

    def test_every_claude_account_gets_the_same_skills_links_and_to_do_lists(self):
        second = self.home / ".claude-work"  # another account, run with CLAUDE_CONFIG_DIR
        second.mkdir()
        (second / ".claude.json").write_text("{}")
        (self.home / ".claude-notes").mkdir()  # no .claude.json: not a Claude Code folder
        self.assertEqual([d.name for d, _ in agents.claude_homes(self.home)], [".claude", ".claude-work"])
        agents.link_skills(self.shared, self.home, {})
        self.assertEqual(self.skill(".claude-work/skills/verify"), "name: verify\n")
        self.assertFalse((self.home / ".claude-notes/skills").exists())
        (self.shared / "CLAUDE.md").write_text("# shared\n")
        self.assertIn("~/.claude-work/CLAUDE.md → " + str(self.shared / "CLAUDE.md"),
                      agents.link_claude(self.shared, second)[0])
        agents.add_mcp_everywhere(self.home, "t", "https://tasks", {})
        self.assertIn("vikunja", json.loads((second / ".claude.json").read_text())["mcpServers"])

    def test_without_another_assistant_only_claude_gets_them(self):
        agents.link_skills(self.shared, self.home, {})
        self.assertTrue((self.home / ".claude/skills/verify").is_symlink())
        self.assertFalse((self.home / ".agents").exists())
        (self.home / ".gemini/antigravity-cli").mkdir(parents=True)
        agents.link_skills(self.shared, self.home, {})
        self.assertTrue((self.home / ".agents/skills/verify").is_symlink())

    def test_an_own_skill_with_the_same_name_is_kept(self):
        (self.home / ".claude/skills/verify").mkdir(parents=True)
        (self.home / ".claude/skills/verify/SKILL.md").write_text("mine\n")
        (self.home / ".claude/skills/synced").mkdir()  # an unrelated folder of its own: untouched
        _, kept = agents.link_skills(self.shared, self.home, {})
        self.assertEqual(kept, [str(self.home / ".claude/skills/verify")])
        self.assertEqual(self.skill(".claude/skills/verify"), "mine\n")
        self.assertTrue((self.home / ".claude/skills/synced").is_dir())

    def test_a_skill_removed_from_the_shared_folder_loses_its_link(self):
        agents.link_skills(self.shared, self.home, {})
        shutil.rmtree(self.shared / "skills/grilling")
        done, _ = agents.link_skills(self.shared, self.home, {})
        self.assertEqual(done, ["~/.claude/skills/grilling: gone from the shared skills"])
        self.assertFalse((self.home / ".claude/skills/grilling").is_symlink())

    def test_a_skills_folder_that_is_the_shared_one_is_left_alone(self):
        (self.home / ".config/opencode").mkdir(parents=True)
        (self.home / ".agents").mkdir()
        (self.home / ".agents/skills").symlink_to(self.shared / "skills", target_is_directory=True)
        agents.link_skills(self.shared, self.home, {})
        self.assertEqual(sorted(p.name for p in (self.shared / "skills").iterdir()), ["grilling", "notes", "verify"])


class SharedClaudeSettingsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.shared, self.claude_dir, self.claude_json = base / "shared", base / ".claude", base / ".claude.json"
        (self.shared / "claude").mkdir(parents=True)
        self.claude_dir.mkdir()
        (self.shared / "claude/settings.json").write_text(json.dumps({"attribution": {"commit": "", "pr": ""}}))
        (self.shared / "claude/mcp.json").write_text(json.dumps({"mcpServers": {
            "context7": {"type": "http", "url": "https://mcp.context7.com/mcp"},
            "vikunja": {"type": "http", "url": "https://tasks.other"}}}))

    def tearDown(self):
        self.tmp.cleanup()

    def apply(self):
        return agents.apply_claude_settings(self.shared, self.claude_dir, self.claude_json)

    def test_shared_keys_win_and_the_machines_own_stay(self):
        (self.claude_dir / "settings.json").write_text(json.dumps(
            {"attribution": {"commit": "Co-Authored-By: an assistant"}, "autoMemoryDirectory": "/m"}))
        self.apply()
        settings = json.loads((self.claude_dir / "settings.json").read_text())
        self.assertEqual(settings, {"attribution": {"commit": "", "pr": ""}, "autoMemoryDirectory": "/m"})

    def test_a_server_is_added_but_one_already_there_keeps_its_token(self):
        self.claude_json.write_text(json.dumps({"mcpServers": {"vikunja": {"headers": {"Authorization": "Bearer mine"}}},
                                                "numStartups": 3}))
        self.claude_json.chmod(0o600)
        self.apply()
        data = json.loads(self.claude_json.read_text())
        self.assertEqual(data["mcpServers"]["context7"]["url"], "https://mcp.context7.com/mcp")
        self.assertEqual(data["mcpServers"]["vikunja"], {"headers": {"Authorization": "Bearer mine"}})
        self.assertEqual((data["numStartups"], self.claude_json.stat().st_mode & 0o777), (3, 0o600))

    def test_a_second_run_changes_nothing(self):
        self.assertEqual(len(self.apply()), 2)
        self.assertEqual(self.apply(), [])

    def test_a_folder_without_claude_settings_changes_nothing(self):
        shutil.rmtree(self.shared / "claude")
        self.assertEqual(self.apply(), [])
        self.assertFalse((self.claude_dir / "settings.json").exists())


class VikunjaTests(unittest.TestCase):
    def test_mcp_server_is_added_and_the_file_stays_private(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".claude.json"
            path.write_text(json.dumps({"mcpServers": {"other": {}}, "numStartups": 3}))
            path.chmod(0o600)
            agents.add_vikunja(path, "tk_1", "https://tasks.example.ts.net")
            data = json.loads(path.read_text())
            self.assertEqual(data["mcpServers"]["vikunja"]["url"], "https://tasks.example.ts.net/api/v2/mcp")
            self.assertEqual(data["mcpServers"]["vikunja"]["headers"]["Authorization"], "Bearer tk_1")
            self.assertEqual((data["numStartups"], path.stat().st_mode & 0o777), (3, 0o600))
            self.assertTrue(agents.has_vikunja(path))

    def test_codex_and_opencode_get_the_same_server(self):
        import tomllib
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / ".codex").mkdir()
            (home / ".codex/config.toml").write_text('model = "x"\n')
            (home / ".config/opencode").mkdir(parents=True)
            (home / ".config/opencode/opencode.jsonc").write_text('{"$schema": "https://opencode.ai/config.json"}')
            (home / ".claude.json").write_text(json.dumps({"mcpServers": {"vikunja": agents.vikunja_server("tk", "https://t")}}))
            self.assertEqual(agents.known_vikunja_token(home, {}, "https://t"), "tk")
            done, manual = agents.add_mcp_everywhere(home, "tk", "https://t", {})
            self.assertEqual((done, manual), (["to-do lists in Codex", "to-do lists in OpenCode"], []))
            codex = tomllib.loads((home / ".codex/config.toml").read_text())
            self.assertEqual((codex["model"], codex["mcp_servers"]["vikunja"]["url"]), ("x", "https://t/api/v2/mcp"))
            self.assertEqual(codex["mcp_servers"]["vikunja"]["http_headers"], {"Authorization": "Bearer tk"})
            self.assertEqual((home / ".codex/config.toml").stat().st_mode & 0o777, 0o600)
            opencode = json.loads((home / ".config/opencode/opencode.jsonc").read_text())
            self.assertEqual(opencode["mcp"]["vikunja"]["type"], "remote")
            self.assertEqual(agents.add_mcp_everywhere(home, "tk", "https://t", {}), ([], []))

    def test_opencode_config_with_comments_is_left_for_a_person(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "opencode.jsonc"
            path.write_text('{\n  // mine\n  "autoupdate": false\n}\n')
            self.assertIsNone(agents.add_vikunja_opencode(Path(tmp), "t", "https://t"))
            self.assertIn("// mine", path.read_text())

    def test_an_opencode_config_with_comments_is_still_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / ".config/opencode"
            folder.mkdir(parents=True)
            (folder / "opencode.jsonc").write_text('''{
  // mine, "quoted" too
  "note": "a // b, }", /* and
  this */
  "mcp": {"vikunja": {"url": "https://t/api/v2/mcp", "headers": {"Authorization": "Bearer tk"},},},
}''')
            self.assertEqual(agents.read_jsonc(folder / "opencode.jsonc")["note"], "a // b, }")
            self.assertEqual(agents.known_vikunja_token(Path(tmp), {}, "https://t"), "tk")
            (folder / "opencode.json").write_text("{}")  # OpenCode reads both, so one entry is enough
            self.assertEqual(agents.add_mcp_everywhere(Path(tmp), "tk", "https://t", {}), ([], []))

    def test_the_ideas_list_is_made_only_when_missing(self):
        calls = []

        def opener(projects):
            def open_(req, timeout):
                calls.append((req.get_method(), req.full_url))
                return io.BytesIO(json.dumps(projects if req.get_method() == "GET" else {}).encode())
            return open_
        self.assertFalse(agents.ensure_ideas("t", "https://tasks", opener([{"title": "ideas"}])))
        self.assertTrue(agents.ensure_ideas("t", "https://tasks", opener([])))
        self.assertEqual(calls[-1], ("PUT", "https://tasks/api/v1/projects"))


if __name__ == "__main__":
    unittest.main()
