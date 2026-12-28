"""./homeserver: modules, COMPOSE_PROFILES, generated secrets, checks and the JSON interface."""
import contextlib
import io
import json
import os
import re
import runpy
import shutil
import subprocess
import sys
import tempfile
import unicodedata
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
hs = runpy.run_path(str(ROOT / "homeserver"))
# These tests are about what ships: the modules a developer keeps in this checkout's local/stacks/ stay out.
hs["main"].__globals__["local_stacks"] = lambda root=ROOT, own=hs["local_stacks"]: [] if root == ROOT else own(root)
hs["main"].__globals__["as_root"] = lambda: False  # the tests run the CLI wherever they are, a root container included
# Nor what a developer has changed in this checkout: that is for doctor on a server.
hs["main"].__globals__["shipped_files_changed"] = lambda root, own=hs["shipped_files_changed"]: [] if root == ROOT else own(root)
# Nor what the update timer last did on the machine that runs them: a path that never exists.
hs["main"].__globals__["DEPLOY_STATE"] = Path(os.devnull) / "state.json"
MODULES = hs["load_modules"]()


class Quiet:
    """A Runner that records what it does without printing."""

    def __init__(self, dry_run=False):
        self.dry_run, self.done, self.skipped = dry_run, [], []

    def say(self, text):
        pass

    def skip(self, text, reason):
        self.skipped.append(text)

    def act(self, description, fn=None, kind=None):
        self.done.append(description)
        if fn and not self.dry_run:
            fn()


def ctx_for(env_path):
    return {"modules": MODULES, "env": hs["read_env"](env_path), "env_path": env_path, "runner": Quiet(), "exit": 0}


def stack_services(module):
    """{service: profiles text} for one stack, read as text (no YAML parser in the standard library)."""
    text = (ROOT / "stacks" / module / "compose.yaml").read_text()
    if "\nservices:\n" not in text:  # a module without containers of its own (services: {})
        return {}
    body = text.split("\nservices:\n", 1)[1]
    body = re.split(r"\n(?=[a-z])", body, maxsplit=1)[0]
    found = {}
    for block in re.split(r"\n  (?=[a-z0-9-]+:\n)", "\n" + body):
        name = re.match(r"\s*([a-z0-9-]+):", block)
        if name:
            profile = re.search(r"^    profiles: \[([a-z0-9, -]+)\]", block, re.M)
            found[name.group(1)] = [p.strip() for p in profile.group(1).split(",")] if profile else []
    return found


class ModuleLayoutTests(unittest.TestCase):
    def test_every_stack_is_a_module(self):
        stacks = {p.parent.name for p in ROOT.glob("stacks/*/compose.yaml")}
        self.assertEqual(set(MODULES), stacks, "every folder in stacks/ is a line under include: in the root compose.yaml")
        for name, m in MODULES.items():
            with self.subTest(name):
                self.assertTrue(m["title"] and m["summary"])
                for req in m.get("requires", []) + m.get("recommends", []):
                    self.assertIn(req, MODULES)
                for step in m.get("setup", []):
                    self.assertIn(step["when"], ("prepare", "configure"))
                    target = step["run"].split()[1]
                    self.assertRegex((ROOT / "Makefile").read_text(), rf"(?m)^{re.escape(target)}:")

    def test_every_service_runs_only_with_its_module_or_an_extra(self):
        for name, m in MODULES.items():
            allowed = set() if m.get("always") else {name} | set(m.get("extras", {}))
            for service, profiles in stack_services(name).items():
                with self.subTest(service):
                    if m.get("always"):
                        self.assertEqual(profiles, [], f"{service} is core: no profile")
                    else:
                        self.assertTrue(profiles and set(profiles) <= allowed, f"{service}: {profiles}")

    def test_a_module_comes_right_after_the_one_it_requires(self):
        # The checklist draws it as that module's branch.
        order = list(MODULES)
        for name, m in MODULES.items():
            for req in m.get("requires", []):
                with self.subTest(name):
                    self.assertEqual(order.index(req), order.index(name) - 1)

    def test_only_core_is_always_on(self):
        self.assertEqual([n for n, m in MODULES.items() if m.get("always")], ["core"])


class OwnModuleCheckoutTests(unittest.TestCase):
    """The real CLI in a checkout of its own, with a docker that does nothing."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        for path in ROOT.iterdir():  # the CLI and the tests find the repo from their own path: those are copies
            if path.name in ("homeserver", "cli"):
                (shutil.copytree if path.is_dir() else shutil.copy2)(path, self.root / path.name)
            elif path.name not in ("local", "tests", ".env", ".git"):
                (self.root / path.name).symlink_to(path)
        (self.root / "bin").mkdir()
        (self.root / "bin/docker").write_text("#!/bin/sh\n")
        (self.root / "bin/docker").chmod(0o755)
        # Its folders under this temp root: on a server, /srv/appdata is the live install.
        (self.root / ".env").write_text((ROOT / ".env.example").read_text().replace("=/srv/", f"={self.root}/srv/"))

    def cli(self, *argv):
        ran = subprocess.run([str(self.root / "homeserver"), "--json", *argv], capture_output=True, text=True,
                             env={**os.environ, "PATH": f"{self.root / 'bin'}:{os.environ['PATH']}"})
        self.assertEqual(ran.returncode, 0, ran.stderr + ran.stdout)

    def test_the_tests_about_what_ships_pass_beside_a_module_of_your_own(self):
        (self.root / "tests").mkdir()
        for name in ("test_cli.py", "test_cli_ui.py"):
            shutil.copy2(ROOT / "tests" / name, self.root / "tests")
        self.cli("new", "mine")
        (self.root / "local/stacks/bare").mkdir()  # a module.toml is optional
        (self.root / "local/stacks/bare/compose.yaml").write_text("services: {}\n")
        ran = subprocess.run([sys.executable, "-m", "unittest", "test_cli.ModuleLayoutTests", "test_cli.CheckTests",
                              "test_cli.InterfaceTests", "test_cli_ui"], cwd=self.root / "tests", capture_output=True, text=True)
        self.assertEqual(ran.returncode, 0, ran.stderr)

    def test_new_before_init_leaves_env_for_init_to_make(self):
        example = self.root / ".env.example"
        text = example.read_text().replace("APPDATA_DIR=/srv/appdata", f"APPDATA_DIR={self.root}/appdata")
        example.unlink()
        example.write_text(text)
        (self.root / ".env").unlink()
        self.cli("new", "mine")
        self.cli("init", "--modules", "core", "--no-setup")
        env = hs["read_env"](self.root / ".env")
        self.assertEqual(env["APPDATA_DIR"], f"{self.root}/appdata", "init made .env from .env.example")
        self.assertIn("local/compose.yaml", env["COMPOSE_FILE"])
        self.assertEqual((self.root / ".env").stat().st_mode & 0o777, 0o600)

    def test_a_module_folder_deleted_by_hand_leaves_compose_with_the_next_change(self):
        for command in (["disable", "mine"], ["enable", "photos"], ["down"]):
            with self.subTest(command[0]):
                self.cli("new", "mine")
                self.cli("enable", "mine")
                self.assertIn("local/compose.yaml", hs["read_env"](self.root / ".env")["COMPOSE_FILE"])
                shutil.rmtree(self.root / "local/stacks/mine")
                self.cli(*command)
                self.assertNotIn("local/compose.yaml", hs["read_env"](self.root / ".env")["COMPOSE_FILE"])


class SelectionTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.env = Path(self.dir.name) / ".env"
        self.env.write_text("# keep me\nTZ=Europe/Madrid\nCOMPOSE_PROFILES=photos,custom\n")

    def tearDown(self):
        self.dir.cleanup()

    def test_enable_adds_requirements_and_keeps_other_profiles(self):
        ctx = ctx_for(self.env)
        result = hs["change_modules"](ctx, add=["automation+agent"])
        self.assertEqual(result["added_as_requirement"], ["media"])
        self.assertEqual(hs["read_env"](self.env)["COMPOSE_PROFILES"], "media,automation,photos,subtitles,flaresolverr,agent,custom")
        self.assertIn("# keep me", self.env.read_text())

    def test_enable_names_the_questions_the_new_modules_still_have_open(self):
        ctx = ctx_for(self.env)
        args = mock.Mock(modules=["automation"], dry_run=False, json=False)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            result = hs["cmd_enable"](args, ctx)
        self.assertEqual([(q["module"], q["label"]) for q in result["questions"]], [
            ("media", "The language you watch in"), ("media", "Your country"), ("media", "Dubbed or original audio"),
            ("automation", "Your TorBox or Real-Debrid account"), ("automation", "The indexers you use")])
        self.assertEqual(result["questions"][-2]["fix"], "./homeserver init asks for it (or ./homeserver env set TORBOX_API_KEY -, or REAL_DEBRID_API_KEY)")
        self.assertIn("https://torbox.app/settings", result["questions"][-2]["help"])
        self.assertIn("Still to answer for Requests: Your TorBox or Real-Debrid account\n", out.getvalue())
        self.assertTrue(out.getvalue().endswith("Next: ./homeserver init asks them, then ./homeserver up, then ./homeserver setup\n"))
        hs["write_env"](self.env, "TORBOX_API_KEY", "demo-key")
        ctx = ctx_for(self.env)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            result = hs["cmd_enable"](mock.Mock(modules=["automation+agent"], dry_run=False, json=False), ctx)
        self.assertEqual(result["questions"], [])  # nothing new was turned on
        self.assertTrue(out.getvalue().endswith("Next: ./homeserver up, then ./homeserver setup\n"))

    def test_an_extra_alone_turns_its_module_on(self):
        hs["change_modules"](ctx_for(self.env), add=["emule"])
        self.assertEqual(hs["read_env"](self.env)["COMPOSE_PROFILES"], "media,automation,photos,subtitles,flaresolverr,emule,custom")

    def test_disable_refuses_a_module_others_need(self):
        hs["change_modules"](ctx_for(self.env), add=["automation"])
        with self.assertRaisesRegex(hs["UsageError"], "automation needs media"):
            hs["change_modules"](ctx_for(self.env), remove=["media"])
        hs["change_modules"](ctx_for(self.env), remove=["automation", "media", "custom"])
        self.assertEqual(hs["read_env"](self.env)["COMPOSE_PROFILES"], "photos")

    def test_disable_drops_the_modules_extras(self):
        hs["change_modules"](ctx_for(self.env), add=["automation+agent"])
        hs["change_modules"](ctx_for(self.env), remove=["automation"])
        self.assertEqual(hs["read_env"](self.env)["COMPOSE_PROFILES"], "media,photos,custom")

    def test_a_module_brings_its_apps_and_each_turns_off_alone(self):
        hs["change_modules"](ctx_for(self.env), add=["ops"])
        env = hs["read_env"](self.env)
        self.assertEqual(env["COMPOSE_PROFILES"], "photos,ops,uptime,metrics,custom")
        self.assertEqual(env["OFFERED_APPS"], "metrics,uptime")
        hs["change_modules"](ctx_for(self.env), remove=["metrics"])
        hs["change_modules"](ctx_for(self.env), add=["ops"])  # already on: metrics stays off
        self.assertEqual(hs["read_env"](self.env)["COMPOSE_PROFILES"], "photos,ops,uptime,custom")

    def test_an_app_split_out_of_a_module_that_is_on_stays_on_once(self):
        self.env.write_text("COMPOSE_PROFILES=media,automation,ops\n")  # from before the split
        self.assertEqual(hs["new_default_apps"](MODULES, hs["read_env"](self.env)), ["flaresolverr", "metrics", "subtitles", "uptime"])
        hs["change_modules"](ctx_for(self.env), add=hs["new_default_apps"](MODULES, hs["read_env"](self.env)))
        hs["change_modules"](ctx_for(self.env), remove=["uptime"])
        env = hs["read_env"](self.env)
        self.assertEqual(env["COMPOSE_PROFILES"], "media,automation,ops,subtitles,flaresolverr,metrics")
        self.assertEqual(hs["new_default_apps"](MODULES, env), [], "turned off stays off")

    def test_init_after_an_update_turns_the_split_apps_on(self):
        self.env.write_text("COMPOSE_PROFILES=ops\nTS_TAILNET=tail1.ts.net\n")
        ctx = {**ctx_for(self.env), "presets": hs["load_presets"](),
               "ui": hs["ui"].Term(hs["ui"].Style(), io.StringIO())}
        args = mock.Mock(json=True, dry_run=False, preset=None, modules=None, no_setup=True, data=None)
        with mock.patch.object(hs["shutil"], "which", return_value=None), mock.patch.object(hs["Path"], "home", return_value=Path(self.dir.name)):
            result = hs["cmd_init"](args, ctx)
        self.assertEqual(result["selection"]["COMPOSE_PROFILES"], "ops,uptime,metrics")

    def init_without_docker(self, json_output):
        self.env.write_text("COMPOSE_PROFILES=vault\nTS_TAILNET=tail1.ts.net\n")
        err, ran = io.StringIO(), []
        ctx = {**ctx_for(self.env), "presets": hs["load_presets"](), "ui": hs["ui"].Term(hs["ui"].Style(), err)}
        ctx["runner"].summary = lambda nothing: None
        args = mock.Mock(json=json_output, dry_run=False, preset=None, modules=None, no_setup=True, data=None)
        stopped = [("error", "Docker is installed but not running", "sudo systemctl start docker")]
        with mock.patch.dict(hs["cmd_init"].__globals__, docker_problems=lambda: stopped, network=lambda runner: ran.append("network"),
                             prepare_files=lambda *a: None):
            return hs["cmd_init"](args, ctx), ctx["exit"], ran, err.getvalue()

    def test_init_without_a_docker_it_can_use_fails_and_says_which_fix(self):
        result, code, ran, _ = self.init_without_docker(json_output=True)
        self.assertEqual((result["ok"], code, ran), (False, 1, []), "and it doesn't try the network step")
        self.assertEqual(result["problems"][0], {"level": "error", "module": "core", "message": "Docker is installed but not running",
                                                 "fix": "sudo systemctl start docker"})
        _, _, _, text = self.init_without_docker(json_output=False)
        self.assertIn("Not ready: Docker is installed but not running.", text)
        self.assertIn("sudo systemctl start docker", text)
        self.assertNotIn("Almost there", text)
        self.assertNotIn("All set", text)

    def first_init(self, **args):
        ctx = {**ctx_for(self.env), "presets": hs["load_presets"](), "ui": hs["ui"].Term(hs["ui"].Style(), io.StringIO())}
        args = mock.Mock(**{"json": True, "dry_run": False, "preset": None, "modules": None, "no_setup": True, "data": None, **args})
        home = Path(self.dir.name) / "home"
        with mock.patch.object(hs["shutil"], "which", return_value=None), mock.patch.object(hs["Path"], "home", return_value=home), \
                mock.patch.dict(hs["cmd_init"].__globals__, default_data_dir=lambda: f"{home}/homeserver-data"):
            hs["cmd_init"](args, ctx)
        return hs["read_env"](self.env), home

    def test_a_first_init_keeps_every_folder_where_this_user_can_write(self):
        self.env.unlink()
        env, home = self.first_init()
        data = f"{home}/homeserver-data"
        self.assertEqual([env[k] for k in ("DATA_DIR", "APPDATA_DIR", "MEDIA_DRIVE", "MOVIES_DIR", "LIBRARY_DIR", "DEBRID_MOUNT")],
                         [data, f"{data}/appdata", f"{data}/media", f"{data}/media/library/movies", f"{data}/library", f"{data}/debrid"])
        self.assertEqual([v for v in env.values() if v.startswith("/srv")], [])
        self.assertEqual(self.first_init()[0], env, "a second init changes none of it")

    @unittest.skipUnless(os.geteuid(), "root writes anywhere")
    def test_the_default_is_srv_only_when_every_folder_bootstrap_makes_there_is_writable(self):
        srv = Path(self.dir.name) / "srv"
        for name in ("appdata", "media", "library"):
            (srv / name).mkdir(parents=True)
        (srv / "media").chmod(0o555)  # as bootstrap once left it: made by root, never handed over
        with mock.patch.object(hs["Path"], "home", return_value=Path("/home/you")):
            self.assertEqual(hs["default_data_dir"](srv), "/home/you/homeserver-data")
            (srv / "media").chmod(0o755)
            self.assertEqual(hs["default_data_dir"](srv), str(srv))

    def test_a_first_init_takes_the_folder_it_is_given(self):
        self.env.unlink()
        disk = f"{self.dir.name}/disk"
        self.assertEqual(self.first_init(data=f"{disk}/")[0]["PHOTOS_DIR"], f"{disk}/media/photos")
        with self.assertRaises(hs["UsageError"]):
            self.first_init(data="/somewhere/else")

    def test_a_first_init_refuses_a_data_folder_that_is_no_whole_path(self):
        self.env.unlink()
        for folder in ("mydata", "./mydata", "data/here"):
            with self.assertRaises(hs["UsageError"]) as refused:
                self.first_init(data=folder)
            self.assertIn("--data takes a whole path", str(refused.exception))
        self.assertFalse(self.env.exists() and "mydata" in self.env.read_text())

    def test_a_refused_init_writes_nothing(self):
        self.env.unlink()
        for refused in ({"data": "mydata"}, {"preset": "all-in-one", "data": "mydata"}, {"modules": "no-such-module"}):
            with self.subTest(refused), self.assertRaises(hs["UsageError"]):
                self.first_init(**refused)
            self.assertFalse(self.env.exists(), f"{refused} left a .env behind")
        old = f"{self.dir.name}/old"
        self.env.write_text(f"APPDATA_DIR={old}/appdata\nMOVIES_DIR={old}/disk/movies\nCOMPOSE_PROFILES=media\n")
        before = self.env.read_text()
        for refused in ({"preset": "all-in-one", "data": "mydata"}, {"modules": "vault", "data": f"{self.dir.name}/elsewhere"}):
            with self.subTest(refused), self.assertRaises(hs["UsageError"]):
                self.first_init(**refused)
            self.assertEqual(self.env.read_text(), before, f"{refused} changed a server that is set up")

    def test_an_env_made_by_hand_keeps_its_folders_when_they_are_there_already(self):
        example = (ROOT / ".env.example").read_text().replace("APPDATA_DIR=/srv/appdata", f"APPDATA_DIR={self.dir.name}/appdata")
        self.assertIn("\nDATA_DIR=\n", example)
        real = Path.exists
        for there, moved in ((True, False), (False, True)):
            self.env.write_text(example)
            with mock.patch.object(hs["Path"], "exists", autospec=True,
                                   side_effect=lambda p: there if str(p) == "/srv/media/library/movies" else not str(p).startswith("/srv/") and real(p)):
                env, home = self.first_init()
                self.assertEqual(env["MOVIES_DIR"], f"{home}/homeserver-data/media/library/movies" if moved else "/srv/media/library/movies")
                self.assertEqual(env["DATA_DIR"], f"{home}/homeserver-data" if moved else "")
                if not moved:
                    with self.assertRaises(hs["UsageError"]):
                        self.first_init(data=f"{self.dir.name}/elsewhere")

    def test_a_server_from_before_the_question_keeps_its_folders(self):
        old = f"{self.dir.name}/old"
        self.env.write_text(f"APPDATA_DIR={old}/appdata\nMOVIES_DIR={old}/disk/movies\nCOMPOSE_PROFILES=media\n")
        before = self.env.read_text()
        self.first_init()
        self.assertEqual(self.env.read_text(), before)
        self.assertFalse(Path(f"{old}/disk").exists())
        self.assertEqual(hs["data_folders"](hs["read_env"](self.env)), [], "and nothing is made on a disk that may be unplugged")

    @unittest.skipUnless(os.geteuid(), "root writes anywhere")
    def test_doctor_names_a_folder_in_the_data_folder_that_up_cannot_make(self):
        # The empty, locked mount point of a disk that isn't plugged in: up skips the folder, so doctor mustn't call it up's to make.
        data = Path(self.dir.name) / "data"
        (data / "media").mkdir(parents=True)
        (data / "appdata").mkdir()
        films = f"{data}/media/library/movies"
        config = json.dumps({"services": {"jellyfin": {"profiles": ["media"], "volumes": [
            {"type": "bind", "source": films, "bind": {"create_host_path": False}}]}}})
        self.env.write_text(f"TZ=UTC\nPUID=1\nPGID=1\nDATA_DIR={data}\nAPPDATA_DIR={data}/appdata\nMEDIA_DRIVE={data}/media\n"
                            "TS_TAILNET=tail1.ts.net\nCOMPOSE_PROFILES=media\n")
        self.env.chmod(0o600)

        def about_films():
            with mock.patch.object(hs["shutil"], "which", return_value="/usr/bin/docker"), \
                    mock.patch.object(hs["subprocess"], "run", return_value=mock.Mock(returncode=0, stdout=config, stderr="")), \
                    mock.patch.dict(hs["check"].__globals__, docker_api_problems=lambda: [], docker_problems=lambda: [], key_refused=lambda key: False):
                return [(p["level"], p["message"]) for p in hs["check"](MODULES, hs["read_env"](self.env), self.env) if films in p["message"]]
        self.assertEqual(about_films(), [], "a folder up makes is no problem: enable, then up, with nothing between")
        (data / "media").chmod(0o555)
        try:
            self.assertEqual(about_films(), [("error", f"The folder {films} doesn't exist")])
        finally:
            (data / "media").chmod(0o755)

    def test_the_server_makes_the_missing_folders_inside_its_data_folder_and_no_other(self):
        data = Path(self.dir.name) / "data"
        mounts = [(f"{data}/media/library/movies", False), (f"{data}/appdata/jellyfin", True), ("/mnt/disk/series", False),
                  (f"{data}/appdata/homepage/services.yaml", False), (f"{data}/backup-drive/restic", False)]
        config = {"services": {"jellyfin": {"volumes": [{"type": "bind", "source": s, "bind": {"create_host_path": c}} for s, c in mounts]}}}
        with mock.patch.object(hs["shutil"], "which", return_value="/usr/bin/docker"), \
                mock.patch.object(hs["subprocess"], "run", return_value=mock.Mock(returncode=0, stdout=json.dumps(config))):
            env = {"DATA_DIR": str(data), "APPDATA_DIR": f"{data}/appdata", "BACKUP_DRIVE_DIR": f"{data}/backup-drive"}
            self.assertEqual(hs["data_folders"](env), [f"{data}/media/library/movies"])
            self.env.write_text(f"DATA_DIR={data}\nAPPDATA_DIR={data}/appdata\nCOMPOSE_PROFILES=media\n")
            with mock.patch.dict(hs["prepare_files"].__globals__, homepage_config=lambda env, runner: None):
                hs["prepare_files"](MODULES, hs["read_env"](self.env), self.env, Quiet())
        self.assertTrue((data / "media/library/movies").is_dir())

    def test_a_module_folder_with_a_default_is_made_on_a_server_whose_env_is_older_than_its_key(self):
        data = Path(self.dir.name) / "data"
        modules = {"music": {"dirs": [f"${{NEW_DIR:-{data}/default}}/Library", "${OTHER_NEW_DIR}/x"]}}
        for env, made in (({}, data / "default/Library"), ({"NEW_DIR": f"{data}/own"}, data / "own/Library")):
            with self.subTest(env=env), mock.patch.dict(hs["prepare_files"].__globals__, sync_compose=lambda *a: None,
                                                        homepage_config=lambda env, runner: None, data_folders=lambda env: []):
                hs["prepare_files"](modules, {"COMPOSE_PROFILES": "music", **env}, self.env, Quiet())
                self.assertTrue(made.is_dir())
        self.assertEqual(sorted(p.name for p in data.iterdir()), ["default", "own"], "a path with an unset key and no default is skipped")

    @unittest.skipUnless(os.geteuid(), "root writes anywhere")
    def test_a_folder_it_cannot_make_is_skipped_and_doctor_names_it(self):
        data = Path(self.dir.name) / "data"
        (data / "media").mkdir(parents=True)
        (data / "media").chmod(0o555)  # as the mount point of a disk that isn't plugged in
        mounts = [f"{data}/media/library/movies", f"{data}/library/series"]
        config = {"services": {"jellyfin": {"profiles": ["media"], "volumes": [
            {"type": "bind", "source": s, "bind": {"create_host_path": False}} for s in mounts]}}}
        self.env.write_text(f"DATA_DIR={data}\nAPPDATA_DIR={data}/appdata\nCOMPOSE_PROFILES=media\n")
        quiet = Quiet()
        with mock.patch.object(hs["shutil"], "which", return_value="/usr/bin/docker"), \
                mock.patch.object(hs["subprocess"], "run", return_value=mock.Mock(returncode=0, stdout=json.dumps(config))), \
                mock.patch.dict(hs["prepare_files"].__globals__, homepage_config=lambda env, runner: None):
            hs["prepare_files"](MODULES, hs["read_env"](self.env), self.env, quiet)
        self.assertTrue((data / "library/series").is_dir(), "the folders it can make are made")
        self.assertFalse((data / "media/library").exists())
        self.assertEqual((quiet.skipped, [d for d in quiet.done if "media/library" in d]), ([f"create {data}/media/library/movies"], []))
        found = []
        hs["missing_mounts"](config, MODULES, hs["read_env"](self.env), lambda level, module, message, fix="", **extra: found.append((level, module, message)))
        self.assertEqual(found, [("error", "media", f"The folder {data}/media/library/movies doesn't exist")])

    def test_unknown_names_are_usage_errors(self):
        for bad in (["nope"], ["media+nope"]):
            with self.subTest(bad), self.assertRaises(hs["UsageError"]):
                hs["change_modules"](ctx_for(self.env), add=bad)

    def test_init_with_modules_sets_exactly_those(self):
        ctx = ctx_for(self.env)
        chosen, extras = hs["parse_selection"](["finance"], MODULES)
        hs["change_modules"](ctx, exact=(chosen, extras))
        self.assertEqual(hs["read_env"](self.env)["COMPOSE_PROFILES"], "finance,custom")
        self.assertEqual(hs["enabled"](MODULES, hs["read_env"](self.env))[0], ["core", "finance"])


class PrepareTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.root = Path(self.dir.name)
        self.env = self.root / ".env"
        self.env.write_text(f"APPDATA_DIR={self.root}/appdata\nCOMPOSE_PROFILES=finance,tasks,vault\nVIKUNJA_SECRET=\n")

    def tearDown(self):
        self.dir.cleanup()

    def prepare(self):
        runner = Quiet()
        hs["prepare_files"](MODULES, hs["read_env"](self.env), self.env, runner)
        return runner.done

    def test_makes_folders_and_secrets_once(self):
        first = self.prepare()
        self.assertIn("generate VIKUNJA_SECRET in .env", first)
        secret = hs["read_env"](self.env)["VIKUNJA_SECRET"]
        self.assertRegex(secret, r"^[0-9a-f]{64}$")
        sure = self.root / "appdata/sure/config/.env"
        self.assertEqual(sure.stat().st_mode & 0o777, 0o600)
        self.assertEqual(set(hs["read_env"](sure)), {"SECRET_KEY_BASE", "POSTGRES_PASSWORD", *self.ENCRYPTION})
        self.assertRegex(hs["read_env"](sure)["ACTIVE_RECORD_ENCRYPTION_PRIMARY_KEY"], r"^[0-9a-f]{64}$")
        database = sure.with_name("postgres.env")
        self.assertEqual(database.stat().st_mode & 0o777, 0o600)
        self.assertEqual(hs["read_env"](database), {"POSTGRES_PASSWORD": hs["read_env"](sure)["POSTGRES_PASSWORD"]})
        self.assertTrue((self.root / "appdata/vikunja/db").is_dir())
        self.assertEqual((self.root / "appdata/vaultwarden").stat().st_mode & 0o777, 0o700)
        self.assertEqual(self.prepare(), [])
        self.assertEqual(hs["read_env"](self.env)["VIKUNJA_SECRET"], secret)

    def test_the_folders_with_the_apps_files_are_closed_to_other_users_wherever_env_puts_them(self):
        # As after a copy from a server that had them open, or a restores folder made before this.
        apps, restores = self.root / "elsewhere/apps", self.root / "copies/restores"
        for folder in (apps, restores):
            folder.mkdir(parents=True)
            folder.chmod(0o755)
        self.env.write_text(f"APPDATA_DIR={apps}\nBACKUP_DIR={self.root}/copies\nCOMPOSE_PROFILES=backups\n")
        self.assertLessEqual({f"chmod 700 {apps}", f"chmod 700 {restores}"}, set(self.prepare()))
        self.assertEqual([oct(f.stat().st_mode & 0o777) for f in (apps, restores)], ["0o700", "0o700"])
        self.assertEqual(self.prepare(), [])

    def test_a_new_server_makes_them_closed(self):
        self.env.write_text(f"APPDATA_DIR={self.root}/appdata\nBACKUP_DIR={self.root}/backups\nCOMPOSE_PROFILES=backups\n")
        self.prepare()
        for folder in ("appdata", "backups/restores"):
            self.assertEqual(oct((self.root / folder).stat().st_mode & 0o777), "0o700", folder)

    @unittest.skipUnless(os.geteuid(), "root may close any folder")
    def test_an_open_folder_that_is_someone_elses_is_skipped_with_the_fix_and_stops_nothing(self):
        runner = Quiet()
        stat = os.stat(self.root)
        theirs = os.stat_result((stat.st_mode | 0o755, *stat[1:4], os.geteuid() + 1, *stat[5:]))
        (self.root / "appdata").mkdir()
        (self.root / "appdata").chmod(0o755)
        with mock.patch.object(Path, "stat", lambda self, **kw: theirs if self.name == "appdata" else os.stat(self, **kw)):
            hs["prepare_files"](MODULES, hs["read_env"](self.env), self.env, runner)
        self.assertEqual(runner.skipped, [f"chmod 700 {self.root}/appdata"])
        self.assertNotIn(f"chmod 700 {self.root}/appdata", runner.done)

    def test_keeps_a_secret_that_is_set(self):
        sure = self.root / "appdata/sure/config/.env"
        sure.parent.mkdir(parents=True)
        sure.write_text("SECRET_KEY_BASE=mine\nOTHER=x\n")
        self.prepare()
        values = hs["read_env"](sure)
        self.assertEqual(values["SECRET_KEY_BASE"], "mine")
        self.assertEqual(values["OTHER"], "x")
        self.assertTrue(values["POSTGRES_PASSWORD"])

    ENCRYPTION = ("ACTIVE_RECORD_ENCRYPTION_PRIMARY_KEY", "ACTIVE_RECORD_ENCRYPTION_DETERMINISTIC_KEY",
                  "ACTIVE_RECORD_ENCRYPTION_KEY_DERIVATION_SALT")

    def money_tips(self):
        found = hs["check"](MODULES, hs["read_env"](self.env), self.env, docker=False)
        return [p for p in found if p["module"] == "finance" and p["level"] == "info"]

    def test_the_money_database_gets_the_password_the_secrets_file_brings(self):
        # As after restoring an older install, whose secrets file comes back alone.
        sure = self.root / "appdata/sure/config/.env"
        sure.parent.mkdir(parents=True)
        sure.write_text("SECRET_KEY_BASE=mine\nPOSTGRES_PASSWORD='mine too'\n")
        sure.with_name("postgres.env").write_text("POSTGRES_PASSWORD=stale\n")
        self.prepare()
        self.assertEqual(hs["read_env"](sure.with_name("postgres.env")), {"POSTGRES_PASSWORD": "mine too"})

    def test_the_money_password_is_copied_as_written_so_compose_reads_both_files_alike(self):
        sure = self.root / "appdata/sure/config/.env"
        sure.parent.mkdir(parents=True)
        for written in ("'sample!' # password", '"a$$b"', "plain # note", "'it''s'", '"with \\"quotes\\""'):
            with self.subTest(written):
                sure.write_text(f"SECRET_KEY_BASE=mine\nPOSTGRES_PASSWORD={written}\n")
                self.prepare()
                self.assertEqual(sure.with_name("postgres.env").read_text(), f"POSTGRES_PASSWORD={written}\n")
                self.assertFalse([a for a in self.prepare() if "postgres.env" in a], "a second run changes nothing")

    def test_restoring_a_money_install_without_encryption_keys_makes_none(self):
        # The snapshot has no live database, only the bundles with rows written without the keys.
        sure = self.root / "appdata/sure/config/.env"
        sure.parent.mkdir(parents=True)
        sure.write_text("SECRET_KEY_BASE=mine\nPOSTGRES_PASSWORD=mine\n")
        (self.root / "appdata/sure/backups/2026.12.9/2026-12-23").mkdir(parents=True)
        self.prepare()
        self.assertEqual(set(hs["read_env"](sure)), {"SECRET_KEY_BASE", "POSTGRES_PASSWORD"})
        self.assertEqual(hs["read_env"](sure.with_name("postgres.env")), {"POSTGRES_PASSWORD": "mine"})
        self.assertEqual(len(self.money_tips()), 1, "doctor says what the missing keys mean")

    def test_an_install_whose_money_app_has_data_and_no_encryption_keys_is_left_as_it_is(self):
        sure = self.root / "appdata/sure/config/.env"
        sure.parent.mkdir(parents=True)
        sure.write_text("SECRET_KEY_BASE=mine\nPOSTGRES_PASSWORD=mine too\n")
        (self.root / "appdata/sure/postgres").mkdir()
        (self.root / "appdata/sure/postgres/PG_VERSION").write_text("16\n")
        (self.root / "appdata/sure/statements/inbox").mkdir(parents=True)
        before = sure.read_text()
        self.assertEqual([a for a in self.prepare() if "sure" in a], [f"copy POSTGRES_PASSWORD to {sure.with_name('postgres.env')}"])
        self.assertEqual(sure.read_text(), before, "keys over rows written without them would lock the app out of its own data")
        tips = self.money_tips()
        self.assertEqual(len(tips), 1, tips)
        self.assertIn("unencrypted", tips[0]["message"])
        self.assertIn("security:backfill_encryption", tips[0]["fix"])

    def test_the_encryption_keys_are_made_while_the_money_app_has_no_data_and_then_nothing_is_said(self):
        (self.root / "appdata/sure/postgres").mkdir(parents=True)  # up made the folder; the database never started
        self.prepare()
        sure = hs["read_env"](self.root / "appdata/sure/config/.env")
        self.assertTrue(all(sure.get(key) for key in self.ENCRYPTION))
        (self.root / "appdata/sure/postgres/PG_VERSION").write_text("16\n")
        self.assertEqual(self.money_tips(), [])
        self.assertEqual(self.prepare(), [], "and with data, the keys it has stay")

    @unittest.skipUnless(os.geteuid(), "root reads any folder")
    def test_a_database_folder_only_its_own_user_can_read_counts_as_data(self):
        folder = self.root / "appdata/sure/postgres"
        folder.mkdir(parents=True)
        folder.chmod(0o000)
        try:
            self.assertTrue(hs["has_data"](str(folder)))
        finally:
            folder.chmod(0o700)
        self.assertFalse(hs["has_data"](str(self.root / "nothing")))

    def test_dry_run_changes_nothing(self):
        runner = Quiet(dry_run=True)
        hs["prepare_files"](MODULES, hs["read_env"](self.env), self.env, runner)
        self.assertTrue(runner.done)
        self.assertFalse((self.root / "appdata").exists())
        self.assertEqual(hs["read_env"](self.env)["VIKUNJA_SECRET"], "")


class UpTests(unittest.TestCase):
    def test_force_without_the_tailscale_key_leaves_an_empty_file_to_save_it_in(self):
        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / ".env"
            env_path.write_text(f"APPDATA_DIR={tmp}\n")
            runner = Quiet()
            runner.run = lambda cmd, **kwargs: 0
            ctx = {**ctx_for(env_path), "runner": runner}
            args = mock.Mock(force=True, json=True, dry_run=False, remove_disabled=False, services=[])
            mounts = [f"{tmp}/tsdproxy/authkey", f"{tmp}/jellyfin/config"]
            with mock.patch.dict(hs["cmd_up"].__globals__, app_folders=lambda env: mounts, network=lambda runner: None,
                                 prepare_files=lambda *a: None, check=lambda *a, **k: [], answering=lambda *a, **k: []):
                hs["cmd_up"](args, ctx)
            key = Path(tmp) / "tsdproxy/authkey"
            self.assertTrue(key.is_file(), "a folder there can't hold the key, and the container then never starts")
            self.assertEqual((key.stat().st_size, key.stat().st_mode & 0o777), (0, 0o600))
            self.assertTrue((Path(tmp) / "jellyfin/config").is_dir())

    def test_up_makes_the_folders_docker_would_make_as_root_in_the_data_folder_too(self):
        # Backups mounts the library: made by Docker it is root's, and Movies & series can't make its folders in it later.
        env = {"DATA_DIR": "/d", "APPDATA_DIR": "/d/appdata", "LIBRARY_DIR": "/d/library"}
        mount = lambda source, **bind: {"type": "bind", "source": source, **({"bind": bind} if bind else {})}
        config = json.dumps({"services": {"backrest": {"volumes": [
            mount("/d/appdata/backrest/data"), mount("/d/library"), mount("/elsewhere/pictures"),
            mount("/d/media/photos", create_host_path=False)]}}})
        with mock.patch.object(hs["shutil"], "which", return_value="/usr/bin/docker"), \
                mock.patch.object(hs["subprocess"], "run", return_value=mock.Mock(returncode=0, stdout=config, stderr="")):
            self.assertEqual(hs["app_folders"](env), ["/d/appdata/backrest/data", "/d/library"])
            self.assertEqual(hs["app_folders"]({"APPDATA_DIR": "/d/appdata"}), ["/d/appdata/backrest/data"], "a server from before init asked")

    UNPLUGGED = {"services": {
        "jellyfin": {"volumes": [{"type": "bind", "source": "/nowhere/media/films", "bind": {"create_host_path": False}}]},
        "amule": {"volumes": [{"type": "bind", "source": "/nowhere/media/emule"}]},
        "subtitles": {"depends_on": {"jellyfin": {"condition": "service_started"}}},
        "vaultwarden": {"volumes": [{"type": "bind", "source": "/nowhere/made-by-docker"}]},
        "vaultwarden-backup": {"depends_on": {"vaultwarden": {}}}}}

    def test_the_services_a_missing_folder_holds_back_are_those_that_mount_it_and_those_that_need_them(self):
        with mock.patch.object(hs["subprocess"], "run", return_value=mock.Mock(returncode=0, stdout=json.dumps(self.UNPLUGGED))):
            held, rest = hs["held_back"](["/nowhere/media/emule"])
        self.assertEqual(held, {"jellyfin": "/nowhere/media/films", "amule": "/nowhere/media/emule", "subtitles": "/nowhere/media/films"})
        self.assertEqual(rest, ["vaultwarden", "vaultwarden-backup"])

    def test_a_forced_up_past_a_disk_that_is_not_plugged_in_starts_the_apps_that_do_not_use_it(self):
        # Docker Compose starts nothing while one service it is asked for mounts a folder that isn't there.
        gone = [{"level": "error", "module": "media", "message": "The folder /nowhere/media/films doesn't exist", "fix": "", "path": "/nowhere/media/films"}]
        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / ".env"
            env_path.write_text(f"APPDATA_DIR={tmp}\nCOMPOSE_PROFILES=media,vault\n")
            ran, runner = [], Quiet()
            runner.run, runner.summary = lambda cmd, **kwargs: ran.append(" ".join(cmd)) or 0, lambda nothing: None
            ctx = {**ctx_for(env_path), "runner": runner, "ui": hs["ui"].Term(hs["ui"].Style(), io.StringIO())}
            for services, expected in (([], "docker compose up -d --remove-orphans amule vaultwarden vaultwarden-backup"),
                                       (["jellyfin"], "docker compose up -d --remove-orphans jellyfin")):
                args = mock.Mock(force=True, json=True, dry_run=False, remove_disabled=False, services=services)
                with mock.patch.dict(hs["cmd_up"].__globals__, app_folders=lambda env: [], network=lambda runner: None, late_answers=lambda *a: [],
                                     prepare_files=lambda *a: None, check=lambda *a, **k: gone, answering=lambda *a, **k: []), \
                        mock.patch.object(hs["shutil"], "which", return_value=None), \
                        mock.patch.object(hs["subprocess"], "run", return_value=mock.Mock(returncode=0, stdout=json.dumps(self.UNPLUGGED))):
                    result = hs["cmd_up"](args, ctx)
                self.assertEqual(ran[-1], expected)
            self.assertNotIn("not_started", result, "a service asked for by name is tried as it was")
            args.services = []
            with mock.patch.dict(hs["cmd_up"].__globals__, app_folders=lambda env: [], network=lambda runner: None, late_answers=lambda *a: [],
                                 prepare_files=lambda *a: None, check=lambda *a, **k: gone, answering=lambda *a, **k: []), \
                    mock.patch.object(hs["shutil"], "which", return_value=None), \
                    mock.patch.object(hs["subprocess"], "run", return_value=mock.Mock(returncode=0, stdout=json.dumps(self.UNPLUGGED))):
                result = hs["cmd_up"](args, ctx)
            self.assertEqual(result["not_started"], {"jellyfin": "/nowhere/media/films", "subtitles": "/nowhere/media/films"})
            self.assertIn("Not started: jellyfin, subtitles.", result["next"][0])
            self.assertIn("start jellyfin", runner.skipped)

    def late(self, key_text, started, running="true"):
        with tempfile.TemporaryDirectory() as tmp:
            key = Path(tmp) / "tsdproxy/authkey"
            key.parent.mkdir()
            key.write_text(key_text)
            os.utime(key, (1_800_000_000, 1_800_000_000))  # saved at 2027-01-15T08:00:00Z
            inspect = mock.Mock(returncode=0, stdout=f"{running} {started}\n")
            with mock.patch.object(subprocess, "run", return_value=inspect):
                return hs["late_answers"](MODULES, {"APPDATA_DIR": tmp, "COMPOSE_PROFILES": "vault"})

    def test_a_key_saved_after_the_proxy_started_restarts_it(self):
        self.assertEqual(self.late("tskey-auth-x", "2027-01-15T07:59:00.123456789Z"), ["tsdproxy"])

    def test_a_proxy_that_started_after_the_key_was_saved_is_left_alone(self):
        self.assertEqual(self.late("tskey-auth-x", "2027-01-15T08:00:01.123456789Z"), [])

    def test_an_empty_key_file_or_a_stopped_proxy_restarts_nothing(self):
        self.assertEqual(self.late("", "2027-01-15T07:59:00.123456789Z"), [])
        self.assertEqual(self.late("tskey-auth-x", "2027-01-15T07:59:00.123456789Z", running="false"), [])

    def test_urls_without_a_tailnet_name_says_how_to_set_it_and_still_how_to_sign_in(self):
        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / ".env"
            env_path.write_text("TS_TAILNET=tailXXXX.ts.net\nCOMPOSE_PROFILES=vault,media\n")
            ctx = {**ctx_for(env_path), "presets": {}, "out": hs["ui"].Term(hs["ui"].Style(), io.StringIO())}
            result = hs["cmd_urls"](mock.Mock(json=True), ctx)
            self.assertEqual((result["urls"]["vault"], result["urls"]["media"]), ([], []))
            self.assertEqual(result["signin"], hs["signins"](MODULES, ctx["env"]))
            self.assertIn("./homeserver env set TS_TAILNET -", result["addresses"])
            hs["cmd_urls"](mock.Mock(json=False), ctx)
            text = ctx["out"].stream.getvalue()
            self.assertIn("Passwords        no address yet\n", text)
            self.assertIn(f"\n   !  {result['addresses']}\n\n   Signing in the first time\n   Movies & series  The user and password", text)
            self.assertNotIn("https://", text)
            env_path.write_text("TS_TAILNET=cat-dog.ts.net\nCOMPOSE_PROFILES=vault\n")
            self.assertNotIn("addresses", hs["cmd_urls"](mock.Mock(json=True), {**ctx_for(env_path), "presets": {}}))

    PS = [{"Service": "tsdproxy", "State": "running", "Health": "healthy"},
          {"Service": "monitoring-docker-proxy", "State": "running", "Health": ""},
          {"Service": "vaultwarden", "State": "running", "Health": "starting"},
          {"Service": "ntfy", "State": "running", "Health": ""},
          {"Service": "jellyfin", "State": "exited", "Health": ""}]
    CONFIG = {"services": {"tsdproxy": {}, "monitoring-docker-proxy": {}, "vaultwarden": {"profiles": ["vault"]},
                           "ntfy": {"profiles": ["ops"]}, "jellyfin": {"profiles": ["media"]}}}

    def docker(self, ps):
        """A docker whose `compose ps` answers with each of PS in turn, the last one from then on."""
        answers = iter(ps)
        last = []

        def run(cmd, **kwargs):
            if "ps" in cmd:
                last[:] = [next(answers, last[0] if last else self.PS)]
                return subprocess.CompletedProcess(cmd, 0, json.dumps(last[0]), "")
            return subprocess.CompletedProcess(cmd, 0, json.dumps(self.CONFIG), "")
        return mock.patch.object(hs["subprocess"], "run", run)

    def setUp(self):  # no container's own check passes when run by hand, unless a test says so
        patch = mock.patch.dict(hs["answering"].__globals__, passes_now=lambda service, root=None: False)
        patch.start()
        self.addCleanup(patch.stop)

    def test_a_container_docker_has_not_checked_yet_is_checked_with_its_own_health_check(self):
        ran = []

        def run(cmd, **kwargs):
            ran.append(cmd)
            out = "abc123\n" if "ps" in cmd else '["CMD-SHELL","wget -q http://127.0.0.1/health"]\n' if "inspect" in cmd else ""
            return subprocess.CompletedProcess(cmd, 0, out, "")
        with mock.patch.object(hs["subprocess"], "run", run):
            self.assertTrue(hs["passes_now"]("homepage"))
        self.assertEqual(ran[-1], ("docker", "exec", "abc123", "sh", "-c", "wget -q http://127.0.0.1/health"))
        with self.docker([self.PS]), mock.patch.dict(hs["answering"].__globals__, passes_now=lambda service, root=None: service == "vaultwarden"):
            rows = hs["answering"](MODULES, {"COMPOSE_PROFILES": "vault"})
        self.assertEqual([(r["module"], r["state"]) for r in rows], [("core", "answering"), ("vault", "answering")])
        self.assertEqual(rows[1]["containers"][0]["health"], "starting", "what Docker reports stays as it is")

    def test_each_app_is_said_to_answer_from_the_health_docker_reports(self):
        with self.docker([self.PS]):
            rows = hs["answering"](MODULES, {"COMPOSE_PROFILES": "vault,ops,media,finance"})
        self.assertEqual([(r["module"], r["state"]) for r in rows],
                         [("core", "answering"), ("media", "down"), ("vault", "starting"), ("ops", "running")],
                         "finance is on with no container yet: nothing to say")
        self.assertEqual(rows[0]["containers"], [{"service": "monitoring-docker-proxy", "state": "running", "health": ""},
                                                 {"service": "tsdproxy", "state": "running", "health": "healthy"}])

    def test_up_waits_for_a_first_health_check_and_not_for_ever(self):
        healthy = [{**c, "Health": "healthy"} if c["Service"] == "vaultwarden" else c for c in self.PS]
        slept = []
        with self.docker([self.PS, self.PS, healthy]):
            rows = hs["answering"](MODULES, {"COMPOSE_PROFILES": "vault"}, wait=30, sleep=slept.append)
        self.assertEqual(([r["state"] for r in rows], slept), (["answering", "answering"], [1, 1]))
        with self.docker([self.PS]), mock.patch.object(hs["time"], "monotonic", iter(range(0, 1000, 10)).__next__):
            rows = hs["answering"](MODULES, {"COMPOSE_PROFILES": "vault"}, wait=20, sleep=slept.append)
        self.assertEqual(([r["state"] for r in rows], len(slept)), (["answering", "starting"], 3), "20 seconds, then it says so")

    def started(self, problems, json_output=True):
        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / ".env"
            env_path.write_text(f"APPDATA_DIR={tmp}\nCOMPOSE_PROFILES=vault\n")
            runner, err = Quiet(), io.StringIO()
            runner.run = lambda cmd, **kwargs: 0
            runner.summary = lambda nothing: None
            ctx = {**ctx_for(env_path), "runner": runner, "ui": hs["ui"].Term(hs["ui"].Style(), err)}
            args = mock.Mock(force=True, json=json_output, dry_run=False, remove_disabled=False, services=[])
            apps = [{"module": "core", "title": "Home dashboard", "icon": "🏠", "state": "answering", "containers": []},
                    {"module": "vault", "title": "Passwords", "icon": "🔑", "state": "down",
                     "containers": [{"service": "vaultwarden", "state": "exited", "health": ""}]}]
            with mock.patch.dict(hs["cmd_up"].__globals__, app_folders=lambda env: [], network=lambda runner: None, late_answers=lambda *a: [],
                                 prepare_files=lambda *a: None, check=lambda *a, **k: problems, answering=lambda *a, **k: apps):
                return hs["cmd_up"](args, ctx), err.getvalue()

    NO_KEY = [{"level": "error", "module": "core", "message": "A Tailscale key, so your apps can join your network: not set yet",
               "fix": "./homeserver init asks for it (or (umask 077; printf %s \"$VALUE\" > /x/authkey))", "ask": True, "help": "At https://login.tailscale.com"},
              {"level": "error", "module": "automation", "message": "A debrid account: not set yet", "fix": "x", "ask": True},
              {"level": "warn", "module": "core", "message": "Automatic updates: not set yet", "fix": "x", "ask": True}]

    def test_up_without_the_key_says_the_apps_answer_and_what_is_missing_to_open_them(self):
        result, _ = self.started(self.NO_KEY)
        self.assertEqual([(a["module"], a["state"]) for a in result["apps"]], [("core", "answering"), ("vault", "down")])
        self.assertEqual(result["missing"], [{k: self.NO_KEY[0][k] for k in ("message", "fix", "help")}],
                         "only what gives the apps their address")
        self.assertIn("none has an address yet", result["next"][0])
        self.assertIn("free account", result["next"][0])
        _, text = self.started(self.NO_KEY, json_output=False)
        self.assertIn("Home dashboard  up and answering\n", text)
        self.assertIn("Passwords       not well: vaultwarden\n", text)
        self.assertIn("You can't open them yet. Tailscale gives each app its address (a free account)", text)
        self.assertIn('A Tailscale key, so your apps can join your network: ./homeserver init asks for it (or (umask 077; printf %s "$VALUE" > /x/authkey))', text)

    def test_up_with_everything_set_names_nothing_missing(self):
        result, text = self.started([], json_output=False)
        self.assertEqual((result["missing"], result["next"]), ([], ["./homeserver setup", "./homeserver urls"]))
        self.assertIn("up and answering", text)
        self.assertNotIn("can't open", text)

    def with_prepare_steps(self, force, failing=()):
        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / ".env"
            env_path.write_text(f"APPDATA_DIR={tmp}\nCOMPOSE_PROFILES=photos,home\n")
            ran, seen = [], {}

            def run(cmd, **kwargs):
                ran.append(" ".join(cmd))
                if cmd == ["make", "photos-prepare"]:
                    hs["write_env"](env_path, "IMMICH_DB_PASSWORD", "made")
                return 2 if " ".join(cmd) in failing else 0
            runner = Quiet()
            runner.run, runner.summary = run, lambda nothing: None
            runner.ui = hs["ui"].Term(hs["ui"].Style(), io.StringIO())
            ctx = {**ctx_for(env_path), "runner": runner, "ui": runner.ui}
            args = mock.Mock(force=force, json=True, dry_run=False, remove_disabled=False, services=[])
            with mock.patch.dict(hs["cmd_up"].__globals__, app_folders=lambda env: [], network=lambda runner: None, late_answers=lambda *a: [],
                                 prepare_files=lambda *a: None, check=lambda modules, env, *a, **k: seen.update(env) or [],
                                 answering=lambda *a, **k: []), mock.patch.object(hs["shutil"], "which", return_value="/usr/bin/make"):
                return hs["cmd_up"](args, ctx), ran, seen, ctx["exit"]

    def test_up_runs_the_prepare_steps_of_the_modules_that_are_on_before_it_starts_them(self):
        # enable photos, then up: without its prepare step Immich's database has no password and restarts for ever.
        result, ran, seen, code = self.with_prepare_steps(force=False)
        self.assertEqual(ran, ["make photos-prepare", "make home-prepare", "docker compose up -d --remove-orphans"])
        self.assertEqual(seen["IMMICH_DB_PASSWORD"], "made", "doctor's checks see what the steps saved in .env")
        self.assertEqual(([s["status"] for s in result["steps"]], result["ok"], code), (["ok", "ok"], True, 0))

    def test_a_prepare_step_that_fails_stops_up_unless_forced(self):
        result, ran, _, code = self.with_prepare_steps(force=False, failing=["make photos-prepare"])
        self.assertEqual((ran, result["ok"], code), (["make photos-prepare"], False, 1))
        self.assertEqual(result["next"], ['"Prepare the photo library" failed, and the lines above say why. ./homeserver up tries again.'])
        result, ran, _, code = self.with_prepare_steps(force=True, failing=["make photos-prepare"])
        self.assertEqual((ran[-1], result["ok"], result["steps"][0]["status"]), ("docker compose up -d --remove-orphans", False, "failed (exit 2)"))

    def test_a_forced_up_runs_the_steps_after_one_that_fails_and_says_which_failed(self):
        # Photos' folder is on a disk that isn't there: Home Assistant still gets its step, or it refuses the proxy.
        result, ran, _, code = self.with_prepare_steps(force=True, failing=["make photos-prepare"])
        self.assertEqual(ran, ["make photos-prepare", "make home-prepare", "docker compose up -d --remove-orphans"])
        self.assertEqual([(s["run"], s["status"]) for s in result["steps"]],
                         [("make photos-prepare", "failed (exit 2)"), ("make home-prepare", "ok")])
        self.assertEqual((result["ok"], code), (False, 1), "the apps are started, and the command doesn't call that ok")
        self.assertEqual(result["next"], ['The apps are started, but "Prepare the photo library" failed, and the lines above say why. '
                                          "The apps it prepares may not work until it passes: ./homeserver up tries again."])
        result, _, _, code = self.with_prepare_steps(force=True)
        self.assertEqual((result["ok"], code, result["next"]), (True, 0, ["./homeserver setup", "./homeserver urls"]))

    def refused(self, problems):
        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / ".env"
            env_path.write_text(f"APPDATA_DIR={tmp}\n")
            ctx = ctx_for(env_path)
            args = mock.Mock(force=False, json=True, dry_run=False, remove_disabled=False, services=[])
            with mock.patch.dict(hs["cmd_up"].__globals__, prepare_files=lambda *a: None, check=lambda *a, **k: problems):
                return hs["cmd_up"](args, ctx), ctx["exit"]

    def test_a_refusal_for_missing_answers_says_how_to_start_without_them(self):
        result, code = self.refused([{"level": "error", "module": "core", "message": "A Tailscale key: not set yet", "fix": "", "ask": True}])
        self.assertEqual((result["ok"], code), (False, 1))
        self.assertIn("./homeserver up --force", " ".join(result["next"]))
        self.assertIn("no address", " ".join(result["next"]))


    def test_every_pulled_image_carries_a_digest(self):
        """A tag can be moved to other contents; a digest can't. Images built here (homeserver-*) have none."""
        loose = [f"{p.parent.name}: {image}" for p in sorted(ROOT.glob("stacks/*/compose.yaml"))
                 for image in re.findall(r"^\s+image: (\S+)$", p.read_text(), re.M)
                 if "@sha256:" not in image and not image.startswith("homeserver-")]
        self.assertEqual(loose, [], "add the digest after the tag: docker buildx imagetools inspect IMAGE prints it")

    def test_navidrome_main_library_holds_none_of_soulbeets_user_folders(self):
        """Soulbeet makes a Navidrome library per user under its music path: a main library at or above that
        path shows every requested song twice."""
        main = re.search(r"ND_MUSICFOLDER: (\S+)", (ROOT / "stacks/music/compose.yaml").read_text()).group(1)
        users = re.search(r"NAVIDROME_MUSIC_PATH: (\S+)", (ROOT / "stacks/music-requests/compose.yaml").read_text()).group(1)
        self.assertFalse((users + "/").startswith(main.rstrip("/") + "/"), f"{main} holds {users}/<user>")
    def test_a_refusal_for_a_broken_host_does_not_promise_that_force_works(self):
        result, _ = self.refused([{"level": "error", "module": "core", "message": "Docker isn't running", "fix": "sudo systemctl start docker"}])
        self.assertIn("won't work", " ".join(result["next"]))


class VaultHealthTests(unittest.TestCase):
    """The copy container waits for the vault to be healthy, so `up` takes as long as the vault's first check."""

    def check(self, service):
        block = re.search(rf"\n  {service}:\n[\s\S]*?\n    healthcheck:\n((?:      .*\n)+)", (ROOT / "stacks/vault/compose.yaml").read_text()).group(1)
        seconds = lambda text: int(text[:-1]) * {"s": 1, "m": 60}[text[-1]]
        found = dict(re.findall(r"^      (interval|timeout|start_period|retries): (\w+)", block, re.M))
        return {key: int(value) if key == "retries" else seconds(value) for key, value in found.items()}

    def test_the_vault_is_checked_within_seconds_and_a_slow_one_still_has_three_minutes(self):
        check = self.check("vaultwarden")
        self.assertLessEqual(check["interval"], 5)
        self.assertGreaterEqual(check["interval"] * check["retries"], 180)

    def test_the_copy_is_seen_within_seconds_and_a_slow_disk_has_ten_minutes_for_the_first(self):
        check = self.check("vaultwarden-backup")
        self.assertLessEqual(check["interval"], 10)
        self.assertGreaterEqual(check["start_period"], 600)


class HomepageTilesTests(unittest.TestCase):
    TEXT = (ROOT / "config/homepage/services.yaml").read_text()

    def test_every_tile_names_a_service_compose_has(self):
        import re
        services = set(re.findall(r"^  ([a-z0-9-]+):$", "".join(
            p.read_text() for p in ROOT.glob("stacks/*/compose.yaml")), re.M))
        tiles = re.findall(r"^    - .*:(.*)$", self.TEXT, re.M)
        self.assertEqual([t for t in tiles if t.partition("#")[2].strip() not in services], [])

    def test_a_service_that_is_off_loses_its_tile_and_an_empty_group_goes(self):
        out = hs["homepage_tiles"](self.TEXT, {"jellyfin", "backrest"})
        self.assertIn("- Media:", out)
        self.assertIn("    - Backups:", out)
        self.assertNotIn("Radarr", out)
        self.assertNotIn("- Automation:", out)
        self.assertNotIn("- Finances:", out)

    def test_photos_and_music_get_a_tile_when_their_module_is_on(self):
        on = hs["homepage_tiles"](self.TEXT, {"jellyfin", "immich-server", "navidrome"})
        self.assertIn("href: https://photos.{{HOMEPAGE_VAR_TAILNET}}", on)
        self.assertIn("href: https://music.{{HOMEPAGE_VAR_TAILNET}}", on)
        off = hs["homepage_tiles"](self.TEXT, {"jellyfin"})
        self.assertNotIn("Photos", off)
        self.assertNotIn("Music", off)

    def test_a_bookmark_of_a_service_that_is_off_goes(self):
        text = (ROOT / "config/homepage/bookmarks.yaml").read_text()
        off = hs["homepage_tiles"](text, {"jellyfin"})
        self.assertIn("Tailscale", off)
        self.assertNotIn("Real-Debrid", off)
        self.assertNotIn("TorBox", off)
        self.assertEqual(hs["homepage_tiles"](text, {"decypharr"}), text)

    def test_the_agenda_shows_the_app_that_is_on_and_goes_when_both_are_off(self):
        import re
        services = set(re.findall(r"^    - .*# ([a-z0-9-]+)$", self.TEXT, re.M))
        for off, kept in (((), ["sonarr", "radarr"]), (("radarr",), ["sonarr"]), (("sonarr",), ["radarr"]), (("sonarr", "radarr"), [])):
            with self.subTest(off=off):
                out = hs["homepage_tiles"](self.TEXT, services - set(off))
                self.assertEqual("- Coming up:\n" in out, bool(kept))
                self.assertEqual(re.findall(r"^            - type: (.*)$", out, re.M), kept)
                # Homepage asks the tile named here for the app's address and key: without it the agenda is an error.
                for group, name in re.findall(r"^              service_group: (.*)\n              service_name: (.*)$", out, re.M):
                    self.assertIn(f"    - {name}:  # ", out.split(f"\n- {group}:\n")[1].split("\n- ")[0])

    def test_the_page_starts_with_what_is_coming_and_ends_with_the_folded_groups(self):
        import re
        layout = (ROOT / "config/homepage/settings.yaml").read_text().split("\nlayout:\n")[1]
        groups = re.findall(r"^  (\S.*):\n((?:    .*\n)*)", layout, re.M)
        written = re.findall(r"^- (.*):$", self.TEXT + (ROOT / "config/homepage/bookmarks.yaml").read_text(), re.M)
        self.assertEqual([name for name, _ in groups], written, "settings.yaml lists every group, in the order of the page")
        self.assertEqual(written[0], "Coming up")
        self.assertEqual([name for name, body in groups if "initiallyCollapsed: true" in body], ["Automation", "System", "Admin"])
        self.assertEqual(written[-3:], ["Automation", "System", "Admin"])

    def test_everything_on_is_the_file_as_written(self):
        import re
        services = set(re.findall(r"# ([a-z0-9-]+)$", self.TEXT, re.M))
        self.assertEqual(hs["homepage_tiles"](self.TEXT, services), self.TEXT)


class NoTailnetTests(unittest.TestCase):
    """Until the tailnet has a name, .env holds .env.example's tailXXXX.ts.net: no command shows that as an address."""
    UNSET = {"TS_TAILNET": "tailXXXX.ts.net", "COMPOSE_PROFILES": "vault,media"}
    COMMAND = "./homeserver env set TS_TAILNET -"

    def modules(self, env):
        return hs["cmd_modules"](mock.Mock(json=True), {"modules": MODULES, "presets": {}, "env": env})

    def test_modules_lists_no_address_and_says_how_to_set_the_name(self):
        listed = self.modules(self.UNSET)
        self.assertEqual([r["urls"] for r in listed["modules"]], [[]] * len(MODULES))
        self.assertIn("not set yet", listed["addresses"])
        self.assertIn(self.COMMAND, listed["addresses"])
        named = self.modules({**self.UNSET, "TS_TAILNET": "cat-dog.ts.net"})
        self.assertNotIn("addresses", named)
        self.assertEqual({r["name"]: r["urls"] for r in named["modules"]}["vault"], ["https://vault.cat-dog.ts.net"])

    def test_the_overview_has_no_address_and_names_the_command_under_what_needs_a_look(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(hs["subprocess"], "run", lambda cmd, **k: subprocess.CompletedProcess(cmd, 0, "{}", "")):
            env_path = Path(tmp) / ".env"
            env_path.write_text("TS_TAILNET=tailXXXX.ts.net\n")
            data = hs["overview_data"](MODULES, {**self.UNSET, "APPDATA_DIR": tmp}, env_path)
        self.assertEqual([m["urls"] for m in data["modules"]], [[]] * len(MODULES))
        fix, = [p["fix"] for p in data["attention"] if p["message"] == "Your Tailscale network name: not set yet"]
        self.assertIn(self.COMMAND, fix)
        self.assertNotIn("XXXX", "\n".join(hs["overview_lines"](data, hs["ui"].Style(), 200, NOW)))

    def test_the_phone_steps_say_the_name_is_not_set_yet(self):
        steps = [a["then"] for a in hs["phone_apps"](MODULES, self.UNSET)]
        self.assertTrue(any("Self-hosted, enter the address it gets once your Tailscale network name is set, then sign in." in s for s in steps), steps)
        self.assertNotIn("XXXX", " ".join(steps))
        self.assertNotIn("https://", " ".join(steps), "no stand-in inside something that looks like an address")
        with mock.patch.dict(hs["cmd_phone"].__globals__, phone_state=lambda: (None, set(), "No phone found.")):
            ctx = {"modules": MODULES, "env": dict(self.UNSET)}
            self.assertIn(self.COMMAND, hs["cmd_phone"](mock.Mock(json=True, action="list"), ctx)["addresses"])
            ctx["env"]["TS_TAILNET"] = "cat-dog.ts.net"
            self.assertNotIn("addresses", hs["cmd_phone"](mock.Mock(json=True, action="list"), ctx))

    def test_env_get_does_not_call_the_example_name_set(self):
        ctx = {"env": {"TS_TAILNET": "tailXXXX.ts.net", "TZ": "Etc/UTC", "MEDIA_COUNTRY": ""}, "env_path": Path("/nonexistent/.env"), "exit": 0}
        self.assertEqual(hs["cmd_env"](mock.Mock(json=True, action="get", key=None), ctx)["keys"],
                         {"TS_TAILNET": False, "TZ": True, "MEDIA_COUNTRY": False})
        self.assertEqual(hs["cmd_env"](mock.Mock(json=True, action="get", key="TS_TAILNET"), ctx)["set"], False)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            hs["cmd_env"](mock.Mock(json=False, action="get", key=None), ctx)
        self.assertEqual(out.getvalue(), "TS_TAILNET=\nTZ=(set)\nMEDIA_COUNTRY=\n")

    def test_an_address_off_the_tailnet_is_always_listed(self):
        self.assertEqual(hs["addresses"](["https://x.${TS_TAILNET}", "http://localhost:8080"], self.UNSET), ["http://localhost:8080"])


class CheckTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.root = Path(self.dir.name)
        self.env = self.root / ".env"

    def tearDown(self):
        self.dir.cleanup()

    def problems(self, text):
        self.env.write_text(text)
        self.env.chmod(0o600)
        return hs["check"](MODULES, hs["read_env"](self.env), self.env, docker=False)

    def test_an_answer_saved_past_its_question_must_look_like_what_the_question_takes(self):
        self.env.write_text("TS_TAILNET=\n")
        ctx = ctx_for(self.env)
        for wrong in ("https://tailabcd.ts.net", "tailabcd.ts.net.", "My Tailnet", "tailabcd"):
            with self.subTest(wrong), self.assertRaises(hs["UsageError"]) as refused:
                hs["cmd_env"](mock.Mock(json=True, action="set", key="TS_TAILNET", value=wrong), ctx)
            self.assertIn("it looks like tail1234.ts.net", str(refused.exception))
            self.assertEqual(self.env.read_text(), "TS_TAILNET=\n")
        for key, value in (("TS_TAILNET", "tailabcd.ts.net"), ("TS_TAILNET", ""), ("SOME_KEY", "any text")):
            hs["cmd_env"](mock.Mock(json=True, action="set", key=key, value=value), ctx)
            self.assertEqual(hs["read_env"](self.env)[key], value)

    def test_doctor_names_a_saved_answer_that_does_not_look_right(self):
        base = f"TZ=UTC\nPUID=1\nPGID=1\nAPPDATA_DIR={self.root}\nCOMPOSE_PROFILES=media\n"
        about = lambda text: [p for p in self.problems(base + text) if "network name" in p["message"] or "MEDIA_COUNTRY" in p["message"]]
        found = about("TS_TAILNET=My Tailnet\n")
        self.assertEqual([(p["level"], p["message"], p["fix"]) for p in found], [
            ("error", "Your Tailscale network name: 'My Tailnet' doesn't look right (it looks like tail1234.ts.net)",
             "./homeserver env set TS_TAILNET <value>")])
        self.assertIn("https://login.tailscale.com/admin/dns", found[0]["help"])
        self.assertEqual(about("TS_TAILNET=tailabcd.ts.net\n"), [])
        self.assertEqual([p["message"] for p in about("TS_TAILNET=tailXXXX.ts.net\n")], ["Your Tailscale network name: not set yet"])
        self.assertEqual(len(about("TS_TAILNET=tailabcd.ts.net\nMEDIA_COUNTRY=Spain\n")), 1, "said once, by the media check")

    def test_missing_folders_are_listed_beside_what_else_is_missing(self):
        self.env.write_text(f"TZ=UTC\nPUID=1\nPGID=1\nAPPDATA_DIR={self.root}\nTS_TAILNET=\nAUTO_UPDATE=no\nUPDATE_CHANNEL=main\n")
        self.env.chmod(0o600)
        mount = {"type": "bind", "source": f"{self.root}/films", "bind": {"create_host_path": False}}
        config = json.dumps({"services": {"jellyfin": {"profiles": ["media"], "volumes": [mount]}}})
        with mock.patch.object(hs["shutil"], "which", return_value="/usr/bin/docker"), \
                mock.patch.object(hs["subprocess"], "run", return_value=mock.Mock(returncode=0, stdout=config, stderr="")), \
                mock.patch.dict(hs["check"].__globals__, docker_api_problems=lambda: []):
            messages = [p["message"] for p in hs["check"](MODULES, hs["read_env"](self.env), self.env) if p["level"] == "error"]
        self.assertIn("Your Tailscale network name: not set yet", messages)
        self.assertIn(f"The folder {self.root}/films doesn't exist", messages, "in the same run, not after the first are fixed")

    def test_a_folder_the_server_makes_itself_is_no_problem_and_a_disk_that_is_not_there_is(self):
        # enable backups, then doctor: it asked for the photos and documents folders, which up makes in the data folder.
        data = self.root / "data"
        self.env.write_text(f"TZ=UTC\nPUID=1\nPGID=1\nDATA_DIR={data}\nAPPDATA_DIR={data}/appdata\nPHOTOS_DIR={data}/media/photos\n"
                            f"BACKUP_DIR={data}/backups\nBACKUP_DRIVE_DIR={self.root}/disk\nCOMPOSE_PROFILES=backups\n")
        self.env.chmod(0o600)
        mounts = [{"type": "bind", "source": source, "bind": {"create_host_path": False}}
                  for source in (f"{data}/media/photos", f"{data}/media/documents", f"{self.root}/disk/restic")]
        config = json.dumps({"services": {"backrest": {"profiles": ["backups"], "volumes": mounts}}})
        with mock.patch.object(hs["shutil"], "which", return_value="/usr/bin/docker"), \
                mock.patch.object(hs["subprocess"], "run", return_value=mock.Mock(returncode=0, stdout=config, stderr="")), \
                mock.patch.dict(hs["check"].__globals__, docker_problems=lambda: [], docker_api_problems=lambda: []):
            messages = [p["message"] for p in hs["check"](MODULES, hs["read_env"](self.env), self.env) if p["module"] == "backups"]
        self.assertEqual(messages, [f"{self.root}/disk/restic is missing", f"The folder {self.root}/disk/restic doesn't exist"],
                         "the backup disk is the person's to plug in; photos and documents are not asked for")

    def base(self):
        (self.root / "tsdproxy").mkdir(exist_ok=True)
        (self.root / "tsdproxy/authkey").write_text("tskey")
        return f"TZ=UTC\nPUID=1000\nPGID=1000\nAPPDATA_DIR={self.root}\nTS_TAILNET=tail1.ts.net\nAUTO_UPDATE=yes\nUPDATE_CHANNEL=releases\n"

    def test_a_complete_core_passes(self):
        self.assertEqual(self.problems(self.base()), [])

    def test_a_docker_compose_older_than_the_files_need_is_an_error_with_its_fix(self):
        self.env.write_text(self.base())
        self.env.chmod(0o600)

        def found(version):
            def run(cmd, **kwargs):
                out = f"Docker Compose version {version}\n" if cmd == ["docker", "compose", "version"] else "{}"
                return subprocess.CompletedProcess(cmd, 0, out, "")
            with mock.patch.object(hs["shutil"], "which", return_value="/usr/bin/docker"), \
                    mock.patch.object(hs["subprocess"], "run", run), \
                    mock.patch.dict(hs["check"].__globals__, docker_api_problems=lambda: []):
                return [(p["level"], p["message"], p["fix"]) for p in hs["check"](MODULES, hs["read_env"](self.env), self.env)]

        for old in ("v2.23.3", "2.20.2-desktop.1", "v1.29.2"):
            with self.subTest(old):
                (level, message, fix), = found(old)
                self.assertEqual(level, "error")
                self.assertIn("is too old: the server's files need 2.24 or newer", message)
                self.assertIn("docker-compose-plugin", fix)
        for new in ("v2.24.0", "v2.40.3", "v5.8.0", "dev"):
            with self.subTest(new):
                self.assertEqual(found(new), [])

    CONFIG = {"name": "homeserver", "services": {
        "vaultwarden": {"container_name": "vaultwarden", "profiles": ["vault"], "mem_limit": str(256 * 2**20)},
        "syncthing": {"container_name": "syncthing", "profiles": ["sync"], "mem_limit": str(2**30), "ports": [
            {"published": "22000", "target": 22000, "protocol": "tcp"}, {"published": "8384", "target": 8384, "protocol": "tcp", "host_ip": "127.0.0.1"}]},
        "monitoring-docker-proxy": {"container_name": "monitoring-docker-proxy", "mem_limit": str(11 * 2**30),
                                    "ports": [{"published": "2375", "target": 2375, "protocol": "tcp", "host_ip": "127.0.0.1"}]}}}

    def test_a_container_name_someone_else_has_is_an_error_with_both_ways_out(self):
        containers = [["vaultwarden", "", "running"], ["syncthing", "homeserver", "exited"], ["whoami", "other", "running"]]
        (module, message, fix), = hs["taken"](self.CONFIG, MODULES, containers, port_taken=lambda *a: False)
        self.assertEqual(module, "vault")
        self.assertIn("A container called vaultwarden already exists on this machine and isn't this server's", message)
        self.assertIn("docker rm -f vaultwarden", fix)
        self.assertIn("docker rename vaultwarden vaultwarden-old", fix)

    def test_a_port_another_program_listens_on_is_an_error_and_this_servers_own_container_is_not(self):
        asked = []
        busy = lambda host, port, protocol: asked.append((host, port, protocol)) or port in (22000, 2375)
        found = hs["taken"](self.CONFIG, MODULES, [["monitoring-docker-proxy", "homeserver", "running"]], busy)
        self.assertEqual([(module, message) for module, message, _ in found],
                         [("sync", "Port 22000 on this machine is taken by another program, and syncthing needs it")])
        self.assertIn("sudo ss -lntup 'sport = :22000'", found[0][2])
        self.assertEqual(asked, [("0.0.0.0", 22000, "tcp"), ("127.0.0.1", 8384, "tcp")], "its own running container's port isn't asked about")

    def test_a_range_of_ports_or_one_docker_picks_is_left_to_docker(self):
        config = {"name": "homeserver", "services": {"own": {"ports": [{"published": "8000-8010", "target": 80}, {"target": 81}]}}}
        self.assertEqual(hs["taken"](config, MODULES, [], port_taken=lambda *a: True), [])

    def test_a_port_is_taken_only_while_something_listens_on_it(self):
        import socket
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            port = listener.getsockname()[1]
            self.assertTrue(hs["port_taken"]("127.0.0.1", port, "tcp"))
            self.assertTrue(hs["port_taken"]("0.0.0.0", port, "tcp"))
        self.assertFalse(hs["port_taken"]("127.0.0.1", port, "tcp"))
        self.assertFalse(hs["port_taken"]("127.0.0.1", port, "udp"))

    def test_a_machine_clearly_too_small_gets_a_warning_and_one_the_readme_allows_does_not(self):
        env = {"APPDATA_DIR": str(self.root / "appdata")}  # the limits above add up to 12.25 GB
        self.assertEqual(hs["too_small"](self.CONFIG, env, memory=8 * 2**30, free=100 * 2**30), [])
        (message, fix), = hs["too_small"](self.CONFIG, env, memory=4 * 2**30, free=100 * 2**30)
        self.assertEqual(message, "This machine has 4.0 GB of memory, and the apps that are on may use up to 12 GB between them: "
                                  "it will run short when several are busy")
        self.assertIn("./homeserver disable <module>", fix)
        (message, fix), = hs["too_small"](self.CONFIG, env, memory=8 * 2**30, free=2**20)
        self.assertEqual(message, f"Only 0.0 GB free on the disk that holds {self.root}/appdata, where the apps keep their data")
        self.assertIn("./homeserver env set APPDATA_DIR <folder>", fix)
        self.assertEqual(hs["too_small"](self.CONFIG, env, memory=0, free=6 * 2**30), [], "a machine whose memory can't be read")
        self.assertEqual(hs["too_small"](self.CONFIG, env), hs["too_small"](self.CONFIG, env), "and it reads this machine's own without failing")

    def test_downloads_warn_when_their_disk_has_under_50_gb_free(self):
        env = {"BOOKS_DIR": str(self.root / "books"), "MANGA_DOWNLOADS_DIR": str(self.root / "manga-downloads")}
        suwayomi = {"volumes": [{"type": "bind", "source": str(self.root / "manga-downloads"), "target": "/home/suwayomi/.local/share/Tachidesk/downloads"}]}
        reading = {"services": {"kavita": {}, "shelfmark": {}, "suwayomi": suwayomi}}
        self.assertEqual(hs["downloads_room"](reading, env, free=60 * 2**30), [])
        (message, fix), = hs["downloads_room"](reading, env, free=49 * 2**30)
        self.assertEqual(message, f"Only 49 GB free on the disk that holds {self.root}/books, where Shelfmark and Suwayomi download")
        self.assertIn("docker stop shelfmark suwayomi", fix)
        self.assertEqual(hs["downloads_room"]({"services": {"kavita": {}}}, env, free=0), [], "Kavita alone downloads nothing")
        self.assertEqual(hs["downloads_room"](self.CONFIG, env, free=0), [], "nor a server without the module")

    def test_the_manga_downloads_folder_is_not_asked_for_because_compose_has_a_default(self):
        found = self.problems(self.base() + "COMPOSE_PROFILES=reading\nBOOKS_DIR=/srv/books\nMANGA_DIR=/srv/manga\n")
        self.assertEqual([p["message"] for p in found if p["module"] == "reading" and "MANGA_DOWNLOADS_DIR" in p["message"]], [])

    def test_doctor_lists_them_among_the_rest(self):
        self.env.write_text(self.base())
        self.env.chmod(0o600)
        config = subprocess.CompletedProcess([], 0, json.dumps(self.CONFIG), "")
        with mock.patch.object(hs["subprocess"], "run", lambda cmd, **k: config), mock.patch.object(hs["shutil"], "which", lambda name, **k: f"/usr/bin/{name}"), \
                mock.patch.dict(hs["check"].__globals__, docker_problems=lambda: [], docker_api_problems=lambda: [], missing_mounts=lambda *a: None,
                                taken=lambda config, modules: [("vault", "A container called vaultwarden already exists", "docker rm -f vaultwarden")],
                                too_small=lambda config, env: [("This machine has 4.0 GB of memory", "turn off")]):
            found = hs["check"](MODULES, hs["read_env"](self.env), self.env)
        self.assertEqual([(p["level"], p["module"], p["message"]) for p in found],
                         [("error", "vault", "A container called vaultwarden already exists"), ("warn", "core", "This machine has 4.0 GB of memory")])

    def test_a_refused_update_is_an_error_until_the_channel_is_signed_again(self):
        state = self.root / "state.json"
        with mock.patch.dict(hs["check"].__globals__, DEPLOY_STATE=state):
            state.write_text(json.dumps({"deployed": "a" * 40, "unverified": "0123456789abcdef"}))
            found = self.problems(self.base())
            self.assertEqual([(p["level"], p["module"]) for p in found], [("error", "core")])
            self.assertIn("An update was refused: 0123456 on the releases channel isn't a release for it signed", found[0]["message"])
            state.write_text(json.dumps({"deployed": "a" * 40}))
            self.assertEqual(self.problems(self.base()), [])

    def test_the_releases_channel_needs_ssh_keygen_to_check_signatures(self):
        with mock.patch.dict(hs["check"].__globals__["shutil"].__dict__, which=lambda name: None if name == "ssh-keygen" else "/usr/bin/" + name):
            fixes = [p["fix"] for p in self.problems(self.base())]
        self.assertEqual(fixes, ["sudo apt install openssh-client"])

    def test_automatic_updates_nobody_chose_are_listed_with_the_command_that_sets_them(self):
        for text in (self.base().replace("AUTO_UPDATE=yes\n", ""), self.base().replace("AUTO_UPDATE=yes", "AUTO_UPDATE=")):
            found = self.problems(text)
            self.assertEqual([(p["level"], p["message"], p.get("ask")) for p in found],
                             [("warn", "Automatic updates: not set yet", True)])
            self.assertEqual((found[0]["save"], found[0]["values"]), (["./homeserver env set AUTO_UPDATE -"], ["yes", "no"]))
            self.assertIn("./homeserver update", found[0]["help"])
        self.assertEqual(self.problems(self.base().replace("AUTO_UPDATE=yes", "AUTO_UPDATE=no")), [])

    def test_no_update_channel_means_releases_and_doctor_says_so(self):
        found = self.problems(self.base().replace("UPDATE_CHANNEL=releases\n", ""))
        self.assertEqual([(p["level"], p["message"]) for p in found],
                         [("warn", "UPDATE_CHANNEL isn't set, so updates follow the releases")])
        self.assertIn("./homeserver env set UPDATE_CHANNEL releases", found[0]["fix"])
        found = self.problems(self.base().replace("UPDATE_CHANNEL=releases", "UPDATE_CHANNEL=stable"))
        self.assertEqual([p["message"] for p in found], ["UPDATE_CHANNEL is 'stable', which is no channel, so updates follow the releases"])
        self.assertEqual(self.problems(self.base().replace("UPDATE_CHANNEL=releases", "UPDATE_CHANNEL=main")), [])
        self.assertEqual(self.problems(self.base().replace("UPDATE_CHANNEL=releases", "UPDATE_CHANNEL=beta")), [])
        for env, channel in (({}, "releases"), ({"UPDATE_CHANNEL": "main"}, "main"), ({"UPDATE_CHANNEL": "Main "}, "releases"),
                             ({"UPDATE_CHANNEL": "beta"}, "beta")):
            with mock.patch.object(hs["subprocess"], "run", lambda cmd, **k: subprocess.CompletedProcess(cmd, 0, "{}", "")):
                self.assertEqual(hs["overview_data"](MODULES, env, Path("/nonexistent/.env"))["channel"], channel)

    def test_an_unanswered_question_comes_with_a_command_and_where_to_find_the_answer(self):
        found = hs["check"](MODULES, {"APPDATA_DIR": str(self.root), "TS_TAILNET": "tailXXXX.ts.net"}, self.env, docker=False)
        asked = {p["message"].split(":")[0]: p for p in found if p.get("ask")}
        key = asked["A Tailscale key, so your apps can join your network"]
        self.assertEqual(key["fix"], "./homeserver init asks for it (or ./homeserver env set TS_AUTHKEY -)")
        self.assertEqual(key["save"], ["./homeserver env set TS_AUTHKEY -"])
        self.assertIn("https://login.tailscale.com/admin/settings/keys", key["help"])
        self.assertIn("https://login.tailscale.com/admin/dns", asked["Your Tailscale network name"]["help"])
        self.assertIn("installs new versions by itself", asked["Automatic updates"]["help"])

    def test_a_key_tailscale_refused_is_an_error_until_a_new_one_is_saved(self):
        key = self.root / "authkey"
        key.write_text("tskey-auth-wrong")
        os.utime(key, (1_000_000_000, 1_000_000_000))  # saved in 2001, long before the proxy started
        refused = 'ERR Error adding listener error="tsnet.Up: backend: invalid key: API key does not exist" proxyname=home\n'

        def refuses(path=key, state="true 2026-11-27T12:11:02.123456789Z", log=refused, code=0):
            def run(cmd, **_):
                if cmd[1] == "inspect":
                    return subprocess.CompletedProcess(cmd, code, state + "\n", "")
                self.assertEqual(cmd[:4], ["docker", "logs", "--since", "2026-11-27T12:11:02.123456789Z"], "only what it logged since it read the key")
                return subprocess.CompletedProcess(cmd, 0, "", log)
            with mock.patch.object(hs["subprocess"], "run", run):
                return hs["key_refused"](path)

        self.assertTrue(refuses())
        self.assertFalse(refuses(log="INF TLS certificate generated Hostname=home\n"))
        self.assertFalse(refuses(code=1, state=""), "no proxy yet: nothing to say")
        self.assertFalse(refuses(state="false 2026-11-27T12:11:02Z"), "a stopped proxy")
        self.assertFalse(refuses(path=self.root / "none"))
        key.write_text("tskey-auth-new")  # saved now, after the proxy started: up must run, since it restarts the proxy
        self.assertFalse(refuses())

    def test_an_uptime_check_the_app_answers_with_an_error_is_reported(self):
        (self.root / "config/monitoring").mkdir(parents=True)
        (self.root / "config/monitoring/monitors.json").write_text(json.dumps([
            {"name": "Paperless", "url": "http://paperless:8000/accounts/login/"},
            {"name": "Home Assistant", "url": "http://homeassistant:8123/manifest.json", "headers": '{"X-Forwarded-For": "100.64.0.1"}'},
            {"name": "Vikunja", "url": "http://vikunja:3456/api/v1/info"},   # its module is off: no container
            {"name": "Jellyfin", "url": "http://jellyfin:8096/health"},        # starting: nothing answers yet
            {"name": "TV relay", "url": "${TV_RELAY_URL}/health"}, {"name": "Deploy", "push": True}]))
        asked = []

        def problems(running="uptime-kuma paperless homeassistant jellyfin", status={"paperless": 400, "homeassistant": 200}):
            def run(cmd, **_):
                if cmd[:2] == ["docker", "ps"]:
                    return subprocess.CompletedProcess(cmd, 0, running.replace(" ", "\n"), "")
                self.assertEqual(cmd[4:], ["homeassistant", "jellyfin", "paperless"], "one inspect, for the running apps that have a check")
                return subprocess.CompletedProcess(cmd, 0, "/homeassistant 172.18.0.5 \n/jellyfin 172.18.0.6 172.19.0.2 \n/paperless 172.18.0.7 \n", "")

            def get(url, headers):
                asked.append((url, headers))
                return status.get(headers["Host"].split(":")[0])
            with mock.patch.object(hs["subprocess"], "run", run):
                return hs["uptime_check_problems"](self.root, get)

        (level, message, fix), = problems()
        self.assertEqual((level, message), ("warn", "The uptime check for Paperless gets a 400 from the app, so it is reported down while it works"))
        self.assertIn("docker exec uptime-kuma curl -si http://paperless:8000/accounts/login/", fix)
        self.assertEqual(asked, [("http://172.18.0.7:8000/accounts/login/", {"Host": "paperless:8000"}),
                                 ("http://172.18.0.5:8123/manifest.json", {"X-Forwarded-For": "100.64.0.1", "Host": "homeassistant:8123"}),
                                 ("http://172.18.0.6:8096/health", {"Host": "jellyfin:8096"})], "asked as Kuma asks: by name, with the check's headers")
        self.assertEqual(problems(status={"paperless": 200, "homeassistant": 200}), [])
        self.assertEqual(problems(running="paperless homeassistant"), [], "no Uptime Kuma, no checks to speak of")

    def test_a_network_without_https_certificates_is_reported_with_where_to_turn_them_on(self):
        self.env.write_text(self.base())
        self.env.chmod(0o600)
        (self.root / "appdata/tsdproxy").mkdir(parents=True)
        key = self.root / "appdata/tsdproxy/authkey"
        key.write_text("tskey-auth-good")
        os.utime(key, (1_000_000_000, 1_000_000_000))
        log = 'ERR Error adding listener error="tsnet: you must enable HTTPS in the admin panel to proceed. See https://tailscale.com/s/https"\n'

        def run(cmd, **_):
            if cmd[:2] == ["docker", "inspect"]:
                return subprocess.CompletedProcess(cmd, 0, "true 2026-11-27T12:11:02.123456789Z\n", "")
            return subprocess.CompletedProcess(cmd, 0, "{}", log if cmd[:2] == ["docker", "logs"] else "")
        env = {**hs["read_env"](self.env), "APPDATA_DIR": str(self.root / "appdata")}
        with mock.patch.object(hs["shutil"], "which", return_value="/usr/bin/docker"), mock.patch.object(hs["subprocess"], "run", run), \
                mock.patch.dict(hs["check"].__globals__, docker_api_problems=lambda: []):
            problems = hs["check"](MODULES, env, self.env)
        (problem,) = [p for p in problems if "HTTPS certificates" in p["message"]]
        self.assertEqual(problem["level"], "error")
        self.assertIn("https://login.tailscale.com/admin/dns", problem["fix"])
        self.assertNotIn("Tailscale refused the key", " ".join(p["message"] for p in problems))

    def test_addresses_whose_certificate_has_not_come_are_the_ones_whose_newest_word_is_a_timeout(self):
        late = lambda name: (f'2026/12/19 00:46:08 http: TLS handshake error from 192.0.2.7:46114: Get "http://local-tailscaled.sock'
                             f'/localapi/v0/cert/{name}.example.ts.net?type=pair&min_validity=0s": context deadline exceeded\n')
        got = lambda name: f"\x1b[90m12:34AM\x1b[0m \x1b[32mINF\x1b[0m TLS certificate generated \x1b[36mHostname=\x1b[0m{name} module=proxymanager\n"
        served = lambda name: (f"2:34AM INF request client=192.0.2.7:37546 elapsed=2.15 host={name}.example.ts.net method=GET "
                               f"module=proxymanager port=443/https:3001/http proxyname={name} status=302 url=/\n")
        log = late("jellyfin") + late("finance-import") + got("jellyfin") + late("sonarr") + got("backup") + late("uptime") + served("uptime")
        self.assertEqual(hs["certificates_waiting"](log), ["finance-import", "sonarr"])
        self.assertEqual(hs["certificates_waiting"](""), [])

    def test_apps_that_tailscale_numbered_are_named_and_other_machines_are_left_alone(self):
        peer = lambda host, dns, online: {"HostName": host, "DNSName": f"{dns}.example.ts.net.", "Online": online}
        status = {"Peer": {"a": peer("backup", "backup-1", True), "b": peer("backup", "backup", False),  # the old machine
                           "c": peer("finance", "finance", True),            # got its own name
                           "d": peer("pixel", "pixel-1", True),              # a phone, not this server's
                           "e": peer("vault", "vault-2", False)}}            # another server's, off
        self.assertEqual(hs["renamed_addresses"](["backup", "finance", "vault"], status), [("backup", "backup-1")])
        self.assertEqual(hs["renamed_addresses"]([], {}), [])

    def test_a_refused_key_is_reported_with_how_to_save_a_new_one(self):
        self.env.write_text(self.base())
        self.env.chmod(0o600)
        run = lambda cmd, **_: subprocess.CompletedProcess(cmd, 0, "{}", "")
        with mock.patch.object(hs["shutil"], "which", return_value="/usr/bin/docker"), mock.patch.object(hs["subprocess"], "run", run), \
                mock.patch.dict(hs["check"].__globals__, docker_api_problems=lambda: [], key_refused=lambda key: True):
            (problem,) = hs["check"](MODULES, hs["read_env"](self.env), self.env)
        self.assertEqual(problem["level"], "error")
        self.assertIn("Tailscale refused the key", problem["message"])
        self.assertIn("./homeserver env set TS_AUTHKEY -, then ./homeserver up", problem["fix"])

    def test_the_docker_api_warning_names_no_step_that_is_not_a_command(self):
        (_, _, fix), = hs["docker_api_problems"](firewall=self.root / "none.nft", own=self.root / "none.nft", nft="/usr/sbin/nft")
        self.assertEqual(fix, "sudo scripts/docker-api-firewall.sh")

    def test_an_env_others_can_read_is_reported_with_its_chmod(self):
        self.problems(self.base())
        for mode in (0o644, 0o640, 0o604):
            self.env.chmod(mode)
            found = hs["check"](MODULES, hs["read_env"](self.env), self.env, docker=False)
            with self.subTest(oct(mode)):
                self.assertEqual([(p["level"], p["fix"]) for p in found], [("warn", "chmod 600 .env")])

    def test_missing_env_file(self):
        found = hs["check"](MODULES, {}, self.env, docker=False)
        self.assertEqual([(p["level"], p["fix"]) for p in found], [("error", "./homeserver init")])

    def test_example_values_and_missing_keys_are_errors(self):
        found = self.problems(self.base().replace("tail1.ts.net", "tailXXXX.ts.net") + "COMPOSE_PROFILES=automation\n")
        messages = [p["message"] for p in found if p["level"] == "error"]
        self.assertIn("Your Tailscale network name: not set yet", messages)
        self.assertIn("needs the media module", messages)
        self.assertIn("Your TorBox or Real-Debrid account: not set yet", messages)
        fixes = " ".join(p["fix"] for p in found)
        self.assertIn("./homeserver env set TS_TAILNET -", fixes)
        self.assertIn("./homeserver env set TORBOX_API_KEY -", fixes)
        self.assertIn("LIBRARY_DIR is empty in .env", messages)

    def test_ungenerated_secrets_and_recommendations_do_not_fail(self):
        found = self.problems(self.base() + "COMPOSE_PROFILES=tasks,vault,typo\n")
        self.assertEqual({p["level"] for p in found}, {"warn", "info"})
        self.assertIn("COMPOSE_PROFILES has 'typo', which is no module or extra", [p["message"] for p in found])

    def test_alerts_alone_ask_for_no_backup_disk(self):
        alerts = [p["message"] for p in self.problems(self.base() + "COMPOSE_PROFILES=ops\n") if p["level"] == "error"]
        self.assertEqual(alerts, [])
        backups = [p["message"] for p in self.problems(self.base() + "COMPOSE_PROFILES=ops,backups\n") if p["level"] == "error"]
        self.assertIn("BACKUP_DRIVE_DIR is empty in .env", backups)


class UpdateTests(unittest.TestCase):
    def said(self, found):
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".env").write_text("")
            ctx = {**ctx_for(Path(tmp) / ".env"), "ui": hs["ui"].Term(hs["ui"].Style(), out)}
            with mock.patch.dict(hs["cmd_update"].__globals__, deploy=lambda *flags, **kwargs: found):
                hs["cmd_update"](mock.Mock(auto=None, check=True, dry_run=False, json=False), ctx)
        return out.getvalue()

    def test_changes_lists_each_version_with_what_it_brought(self):
        notes = [f"Change {n}" for n in range(17)]
        past = [{"version": "v1.0.1", "released": 0, "notes": notes}, {"version": "v1.0.0", "released": 0, "notes": ["The first one"]}]
        out = io.StringIO()
        ctx = {"out": hs["ui"].Term(hs["ui"].Style(), out)}
        with mock.patch.dict(hs["cmd_changes"].__globals__, past_changes=lambda last: past[:last], installed_version=lambda: "v1.0.1"):
            self.assertEqual(hs["cmd_changes"](mock.Mock(last=5, json=False), ctx), {"version": "v1.0.1", "releases": past})
            text = out.getvalue()
            self.assertEqual(hs["cmd_changes"](mock.Mock(last=1, json=True), ctx)["releases"], past[:1])
            self.assertEqual(out.getvalue(), text, "--json prints nothing of its own")
            with self.assertRaises(hs["UsageError"]):
                hs["cmd_changes"](mock.Mock(last=0, json=True), ctx)
        self.assertRegex(text, r"v1\.0\.1 .*ago\n")
        self.assertIn("Change 14\n", text)
        self.assertNotIn("Change 15\n", text)
        self.assertIn("and 2 more (./homeserver --json changes has them all)", text)
        self.assertLess(text.index("and 2 more"), text.index("v1.0.0"))
        self.assertIn("The first one", text)

    def test_a_folder_that_is_no_git_checkout_has_no_changes_to_list(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(hs["past_changes"](5, root=d), [])

    def test_only_a_compared_version_is_called_the_newest(self):
        self.assertIn("You're on the newest version", self.said({"status": "up to date", "version": "v1"}))
        for found in ({"status": "offline", "message": "can't fetch the releases channel"},
                      {"status": "waiting", "message": "the checkout has local changes"}, {"status": "off"}):
            self.assertNotIn("newest version", self.said(found))
            self.assertIn(f"Not updated: {found.get('message', 'off')}", self.said(found))


class PresetTests(unittest.TestCase):
    PRESETS = hs["load_presets"]()

    def test_every_preset_names_real_modules(self):
        for name, preset in self.PRESETS.items():
            with self.subTest(name):
                self.assertTrue(preset["icon"] and preset["title"] and preset["tagline"])
                self.assertNotIn(name, MODULES)
                hs["parse_selection"](preset["modules"], MODULES)

    def test_a_preset_name_stands_for_its_modules(self):
        chosen, extras = hs["parse_selection"](["jellyfin", "finance"], MODULES, self.PRESETS)
        self.assertEqual(chosen, {"media", "finance"})
        self.assertEqual(hs["parse_selection"](["everything"], MODULES, self.PRESETS)[0], set(MODULES) - {"ci-runner", "dns", "friends", "music-requests"})
        self.assertEqual(hs["parse_selection"](["ci-runner"], MODULES, self.PRESETS)[0], {"ci-runner"})
        self.assertEqual(hs["parse_selection"](["custom"], MODULES, self.PRESETS)[0], set())


class ChooseTests(unittest.TestCase):
    PRESETS = hs["load_presets"]()

    def choose(self, preset, picked=(), env=None, typed=(), change=False, backups="no"):
        term = hs["ui"].Term(hs["ui"].Style(unicode=True, animate=True), io.StringIO())
        with mock.patch.object(hs["ui"], "choose", side_effect=[(preset, change), backups]), \
                mock.patch.object(hs["ui"], "multiselect", return_value=list(picked)) as checklist, \
                mock.patch.dict("os.environ", env or {}), mock.patch("builtins.input", side_effect=typed):
            names = hs["choose_interactively"](MODULES, self.PRESETS, set(), term)
        return hs["parse_selection"](names, MODULES, self.PRESETS), checklist.called

    def screens(self, answers, checklists=()):
        term = hs["ui"].Term(hs["ui"].Style(unicode=True, animate=True), io.StringIO())
        with mock.patch.object(hs["ui"], "choose", side_effect=answers) as choose, \
                mock.patch.object(hs["ui"], "multiselect", side_effect=list(checklists)):
            names = hs["choose_interactively"](MODULES, self.PRESETS, set(), term)
        starts = [c.kwargs.get("start") for c in choose.call_args_list if "change" in c.kwargs]
        return hs["parse_selection"](names, MODULES, self.PRESETS)[0], starts

    def test_back_from_the_checklist_returns_to_the_presets_at_the_same_one(self):
        chosen, starts = self.screens([("passwords", True), ("money", False), "no"], [None])
        self.assertEqual(chosen, {"finance"})
        self.assertEqual(starts, [None, "passwords"])

    def test_back_from_the_backups_question_returns_to_the_presets(self):
        chosen, starts = self.screens([("money", False), None, ("jellyfin", False), "yes"])
        self.assertEqual(chosen, {"media", "backups"})
        self.assertEqual(starts, [None, "money"])

    def test_each_preset_says_what_it_includes(self):
        contents = hs["preset_contents"](self.PRESETS["all-in-one"], MODULES)
        for title in ("Movies & series", "Passwords", "Money", "To-do lists", "Documents", "Phone alerts"):
            self.assertIn(title, contents)
        self.assertNotIn("Backups", contents)
        self.assertEqual(hs["preset_contents"](self.PRESETS["custom"], MODULES), "")

    def test_a_ready_made_preset_goes_straight_on(self):
        self.assertEqual(self.choose("jellyfin"), (({"media"}, set()), False))
        self.assertEqual(self.choose("all-in-one")[0][1], {"uptime", "metrics"}, "with the module's apps")
        self.assertEqual(self.choose("all-in-one")[0][0], {"media", "vault", "finance", "tasks", "documents", "ops"})

    def test_backups_join_a_preset_only_with_a_second_disk(self):
        self.assertEqual(self.choose("money", backups="yes")[0][0], {"finance", "backups"})
        self.assertEqual(self.choose("money", backups="no")[0][0], {"finance"})

    def test_the_recommended_preset_comes_first(self):
        self.assertEqual(next(iter(self.PRESETS)), "all-in-one")
        self.assertEqual(hs["preset_title"](self.PRESETS["all-in-one"]), "All in one (recommended)")

    def test_change_opens_the_checklist_with_the_preset_ticked(self):
        with mock.patch.object(hs["ui"], "multiselect", return_value=["vault"]) as checklist, \
                mock.patch.object(hs["ui"], "choose", return_value=("passwords", True)):
            term = hs["ui"].Term(hs["ui"].Style(unicode=True, animate=True), io.StringIO())
            self.assertEqual(hs["choose_interactively"](MODULES, self.PRESETS, set(), term), ["vault"])
        self.assertEqual(set(checklist.call_args.args[3]), {"vault"})
        with mock.patch.object(hs["ui"], "multiselect", return_value=["ops"]) as checklist, \
                mock.patch.object(hs["ui"], "choose", return_value=("all-in-one", True)):
            hs["choose_interactively"](MODULES, self.PRESETS, set(), term)
        self.assertLessEqual({"ops", "ops+uptime", "ops+metrics"}, set(checklist.call_args.args[3]))
        self.assertEqual(checklist.call_args.kwargs["brings"]["ops"], ["ops+metrics", "ops+uptime"])

    def test_pick_my_own_opens_the_checklist_and_extras_come_back_as_profiles(self):
        (chosen, extras), opened = self.choose("custom", ["media", "music", "automation", "automation+agent"])
        self.assertTrue(opened)
        on = hs["with_requirements"](chosen, MODULES)
        self.assertEqual(hs["profiles_value"](on, extras, [], MODULES), "media,automation,music,agent")

    def test_the_checklist_has_each_extra_under_its_module(self):
        options, needs = hs["checklist"](MODULES)
        names = [o[0] for o in options]
        for row, parent in (("automation+agent", "automation"), ("automation+emule", "automation")):
            with self.subTest(row):
                self.assertEqual(needs[row], [parent])
                self.assertGreater(names.index(row), names.index(parent))
        self.assertEqual(needs["automation"], ["media"])
        self.assertNotIn("core", names)
        self.assertEqual([o[0] for o in options if not o[1]], [], "every row has an icon")

    def test_every_icon_takes_two_columns_on_every_terminal(self):
        # An emoji that needs a variation selector (🏗️) is one column wide on some terminals and two on
        # others, so its row's name and tagline sat a column off the rest of the checklist.
        icons = {n: m["icon"] for n, m in MODULES.items()}
        icons |= {f"{n}+{e}": x["icon"] for n, m in MODULES.items() for e, x in m.get("extras", {}).items()}
        icons |= {f"preset {n}": p["icon"] for n, p in hs["load_presets"]().items()}
        for name, icon in icons.items():
            with self.subTest(name):
                self.assertEqual([unicodedata.east_asian_width(c) for c in icon], ["W"])

    def test_without_arrow_keys_a_number_or_a_name_picks(self):
        accessible = {"ACCESSIBLE": "1"}
        self.assertEqual(self.choose(None, env=accessible, typed=["3", "n"])[0], ({"vault"}, set()))
        self.assertEqual(self.choose(None, env=accessible, typed=["", "y"])[0][0], {"media", "vault", "finance", "tasks", "documents", "ops", "backups"})
        self.assertEqual(self.choose(None, env=accessible, typed=["media tasks"])[0], ({"media", "tasks"}, set()))
        options, _ = hs["checklist"](MODULES)
        agent = [o[0] for o in options].index("automation+agent") + 1
        custom = list(self.PRESETS).index("custom") + 1
        self.assertEqual(self.choose(None, env=accessible, typed=[str(custom), str(agent)])[0], ({"automation"}, {"agent"}))

    def test_a_number_off_the_list_asks_again(self):
        self.assertEqual(self.choose(None, env={"ACCESSIBLE": "1"}, typed=["9", "0", "3", "n"])[0], ({"vault"}, set()))


class AskTests(unittest.TestCase):
    def test_every_question_answers_something_doctor_checks(self):
        for name, m in MODULES.items():
            checked = set(m.get("env", [])) | {p["path"] for p in m.get("paths", [])}
            groups = [set(g) for g in m.get("any_env", [])]
            for ask in m.get("ask", []):
                with self.subTest(name, label=ask["label"]):
                    if "choices" in ask:
                        self.assertIn({c["key"] for c in ask["choices"]}, groups)
                    elif ask.get("optional"):  # has a default: doctor lists it without failing
                        self.assertNotIn(ask["key"], checked)
                    else:
                        self.assertIn(ask.get("key") or ask.get("file"), checked)

    def test_a_question_init_never_asks_is_listed_by_doctor_with_its_command(self):
        """The home module's pet feeder alerts: few have one, so init leaves it to doctor and the docs."""
        asked = []

        class Term:
            class s:
                paint = staticmethod(lambda text, style=None: text)
            mark = bar = note = staticmethod(lambda *args: None)

        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "tsdproxy").mkdir()
            (Path(d) / "tsdproxy/authkey").write_text("tskey-x")
            env = {"APPDATA_DIR": d, "TS_TAILNET": "tail1.ts.net", "AUTO_UPDATE": "yes", "COMPOSE_PROFILES": "home"}
            with mock.patch.object(hs["ui"], "ask_text", lambda term, label, *rest: asked.append(label)):
                hs["ask_missing"](MODULES, env, Path(d) / ".env", Quiet(), Term)
            self.assertEqual(asked, [])
            listed = lambda: [p for p in hs["check"](MODULES, env, Path(d) / ".env", root=Path(d), docker=False)
                              if p["message"] == "Pet feeder alerts: not set yet"]
            found, = listed()
            self.assertEqual((found["level"], found["module"], found["fix"], found.get("ask")),
                             ("info", "home", "./homeserver env set PET_FEEDER_HA_TOKEN -", None))
            self.assertIn('docs/examples.md, "Pet feeder alerts"', found["help"])
            (Path(d) / "local").mkdir()
            (Path(d) / "local/feeder.py").write_text("")  # this server's own source reads the feeder: no token to set
            self.assertEqual(listed(), [])
            (Path(d) / "local/feeder.py").unlink()
            self.assertEqual(len(listed()), 1)
            env["PET_FEEDER_HA_TOKEN"] = "token"
            self.assertEqual(listed(), [])

    def test_a_home_assistant_package_edited_by_hand_on_the_server_is_a_warning(self):
        with tempfile.TemporaryDirectory() as d:
            root, appdata = Path(d) / "clone", Path(d) / "appdata"
            env = {"APPDATA_DIR": str(appdata), "TS_TAILNET": "tail1.ts.net", "COMPOSE_PROFILES": "home"}
            about = lambda: [(p["level"], p["message"]) for p in hs["check"](MODULES, env, Path(d) / ".env", root=root, docker=False)
                             if "local/homeassistant/" in p["message"]]
            self.assertEqual(about(), [], "nothing of the owner's yet")
            (root / "local/homeassistant/litter-box").mkdir(parents=True)
            (root / "local/homeassistant/litter-box/litter.yaml").write_text("input_button: {}\n")
            live = appdata / "homeassistant/packages"
            live.mkdir(parents=True)
            (appdata / "homeassistant/configuration.yaml").write_text("default_config:\n")
            (level, message), = about()
            self.assertEqual(level, "warn")
            self.assertIn("configuration.yaml has no packages line", message)
            (appdata / "homeassistant/configuration.yaml").write_text("homeassistant:\n  packages: !include_dir_named packages\n")
            (live / "litter.yaml").write_text("input_button: {}\n")  # the copy it had before the repo did
            self.assertEqual(about(), [])
            (live / "litter.yaml").write_text("input_button: {cleaned: {}}\n")
            (live / "sunrise.yaml").write_text("automation: []\n")
            (level, message), = about()
            self.assertEqual(level, "warn")
            self.assertIn("Home Assistant doesn't read packages/litter.yaml, packages/sunrise.yaml in", message)
            env["COMPOSE_PROFILES"] = "files"
            self.assertEqual(about(), [], "only for a server with Home Assistant")

    def test_an_error_in_the_home_assistant_log_since_it_started_is_a_warning(self):
        started = "2026-11-29T16:24:15.825579185Z"
        warning = "\x1b[33m2026-11-29 17:24:37.039+01:00 WARNING (MainThread) [aioesphomeapi.reconnect_logic] Can't connect\x1b[0m\n"
        error = ("\x1b[31m2026-11-29 17:24:30.114+01:00 ERROR (MainThread) [homeassistant.helpers.event] Error while processing "
                 "template: Template<template=({{ as_timestamp(states('sensor.last_visit')) | timestamp_custom('%H:%M') }}) renders=2>\x1b[0m\n"
                 "Traceback (most recent call last):\n  ValueError: ERROR (x) [y] not a log line\n")

        def doctor(log, profiles="home", now="2026-11-29T18:00:00Z"):
            calls = []
            clock = hs["calendar"].timegm(hs["time"].strptime(now, "%Y-%m-%dT%H:%M:%SZ"))

            def run(cmd, **kwargs):
                calls.append(cmd)
                out = {"inspect": f"true {started}\n", "logs": log}.get(cmd[1], "{}")
                return subprocess.CompletedProcess(cmd, 0, out, "")
            env = {"APPDATA_DIR": "/nonexistent", "TS_TAILNET": "tail1.ts.net", "COMPOSE_PROFILES": profiles}
            with mock.patch.object(hs["shutil"], "which", return_value="/usr/bin/docker"), mock.patch.object(hs["subprocess"], "run", run), \
                    mock.patch.object(hs["time"], "time", return_value=clock), \
                    mock.patch.dict(hs["check"].__globals__, docker_problems=lambda: [], docker_api_problems=lambda: [], key_refused=lambda key: False):
                found = [(p["level"], p["message"], p["fix"]) for p in hs["check"](MODULES, env, Path("/nonexistent/.env"))
                         if "Home Assistant logged" in p["message"]]
            return found, calls

        (level, message, fix), = doctor(warning + error + error)[0]
        self.assertEqual(level, "warn")
        self.assertTrue(message.startswith("Home Assistant logged 2 errors since it started, the first from "
                                           "homeassistant.helpers.event: Error while processing template: Template<"), message)
        self.assertTrue(message.endswith("…") and "\x1b" not in message, "the first, shortened")
        self.assertIn(f"docker logs --since {started} homeassistant 2>&1 | grep ERROR", fix, "the command lists the ones counted")
        found, calls = doctor(warning * 3)
        self.assertEqual(found, [], "warnings don't count")
        self.assertIn(["docker", "logs", "--since", started, "homeassistant"], calls, "only since it last started")
        ((_, message, _),), calls = doctor(error, now="2026-12-03T09:30:00Z")
        self.assertTrue(message.startswith("Home Assistant logged 1 error in the last 24 hours, the first from "), message)
        self.assertIn(["docker", "logs", "--since", "2026-12-02T09:30:00Z", "homeassistant"], calls, "an old error stops counting after a day")
        found, calls = doctor(error, profiles="files")
        self.assertEqual(found, [], "only for a server with Home Assistant")
        self.assertNotIn("homeassistant", [c[-1] for c in calls])

    def test_an_unplugged_zigbee_adapter_is_an_error_because_home_assistant_would_not_start(self):
        with tempfile.TemporaryDirectory() as d:
            env = {"APPDATA_DIR": d, "TS_TAILNET": "tail1.ts.net", "COMPOSE_PROFILES": "home"}
            about = lambda: [(p["level"], p["module"], p["message"]) for p in hs["check"](MODULES, env, Path(d) / ".env", root=Path(d), docker=False)
                             if "Zigbee" in p["message"]]
            self.assertEqual(about(), [], "no adapter is no problem")
            adapter = Path(d) / "usb-SONOFF_Dongle_Plus_MG24-if00-port0"
            env["HA_ZIGBEE_DEVICE"] = str(adapter)
            self.assertEqual(about(), [("error", "home", f"The Zigbee adapter {adapter} isn't plugged in, so Home Assistant won't start")])
            adapter.write_text("")
            self.assertEqual(about(), [])
            adapter.unlink()
            env["COMPOSE_PROFILES"] = "files"
            self.assertEqual(about(), [], "only for a server with Home Assistant")

    def test_a_pet_feeder_meal_too_late_to_be_watched_is_a_warning(self):
        with tempfile.TemporaryDirectory() as d:
            env = {"APPDATA_DIR": d, "TS_TAILNET": "tail1.ts.net", "COMPOSE_PROFILES": "home", "PET_FEEDER_HA_TOKEN": "token",
                   "PET_FEEDER_MEALS": "08:00=20,22:30=10"}
            late = lambda: [(p["level"], p["module"], p["message"], p["fix"])
                            for p in hs["check"](MODULES, env, Path(d) / ".env", root=Path(d), docker=False)
                            if p["message"].startswith("Pet feeder alerts: the")]
            self.assertEqual(late(), [])
            env["PET_FEEDER_GRACE"] = "90"  # the 22:30 meal would be judged at midnight
            (level, module, message, fix), = late()
            self.assertEqual((level, module), ("warn", "home"))
            self.assertIn("the 10:30 pm meal is too close to midnight to be watched", message)
            self.assertIn("move it to 10:25 pm or earlier", fix)
            (Path(d) / "local").mkdir()
            (Path(d) / "local/feeder.py").write_text("")  # this server's own source has its own plan
            self.assertEqual(late(), [])
            (Path(d) / "local/feeder.py").unlink()
            env["COMPOSE_PROFILES"] = "files"
            self.assertEqual(late(), [])

    def test_pending_questions_follow_what_is_set(self):
        with tempfile.TemporaryDirectory() as d:
            env = {"APPDATA_DIR": d, "TS_TAILNET": "tailXXXX.ts.net", "COMPOSE_PROFILES": "media,automation"}
            labels = lambda: [a["label"] for _, a in hs["pending_asks"](MODULES, env)]
            self.assertEqual(len(labels()), 8)  # core's three, the media module's language, country and audio, a debrid account, the indexers
            env.update(MEDIA_LANGUAGE="en", MEDIA_COUNTRY="GB", MEDIA_AUDIO="dubbed", AUTO_UPDATE="no")
            env["TS_TAILNET"] = "tail1.ts.net"
            env["REAL_DEBRID_API_KEY"] = "rd"
            env["PROWLARR_INDEXERS"] = "Alpha,Beta"
            self.assertEqual(labels(), ["A Tailscale key, so your apps can join your network"])
            runner = Quiet()
            ask = MODULES["core"]["ask"][1]
            hs["save_answer"](("file", hs["expand"](ask["file"], env)), "tskey-x", env, Path(d) / ".env", runner)
            self.assertEqual(labels(), [])
            self.assertEqual((Path(d) / "tsdproxy/authkey").stat().st_mode & 0o777, 0o600)


class SetupTests(unittest.TestCase):
    def test_prepare_steps_come_first_and_skips_say_why(self):
        env = {"COMPOSE_PROFILES": "media,automation,photos", "TORBOX_API_KEY": "k"}
        steps = hs["setup_steps"](MODULES, env)
        whens = [s["when"] for s in steps]
        self.assertEqual(whens, sorted(whens, key=lambda w: w != "prepare"))
        by_run = {s["run"]: s for s in steps}
        self.assertIn("needs backups", by_run["make photos-backup"]["skip"])
        self.assertNotIn("skip", by_run["make arr-init"])
        self.assertNotIn("make backrest-init", by_run)

    def test_requests_without_its_paid_account_skips_connecting_the_apps_and_says_why(self):
        # ./homeserver up --force starts Requests without the account; setup must go on to the other modules.
        env = {"COMPOSE_PROFILES": "media,automation,ops"}
        by_run = {s["run"]: s for s in hs["setup_steps"](MODULES, env)}
        self.assertEqual(by_run["make arr-init"]["skip"], "needs your TorBox or Real-Debrid account: ./homeserver init asks for it")
        self.assertIn("needs your TorBox", by_run["make seerr-init"]["skip"])
        self.assertNotIn("skip", by_run["make media-init"])
        for key in ("TORBOX_API_KEY", "REAL_DEBRID_API_KEY"):
            by_run = {s["run"]: s for s in hs["setup_steps"](MODULES, {**env, key: "k"})}
            self.assertNotIn("skip", by_run["make arr-init"], key)

    def test_alerts_alone_skip_the_backup_steps(self):
        by_run = {s["run"]: s for s in hs["setup_steps"](MODULES, {"COMPOSE_PROFILES": "vault,photos,ops"})}
        self.assertIn("needs backups", by_run["make photos-backup"]["skip"])
        self.assertIn("needs backups", by_run["make vault-backup"]["skip"])
        self.assertNotIn("skip", by_run["make monitoring-init"])
        self.assertNotIn("make backup-drive", by_run)


    def setup_runs(self, results, saved=("homepage", "arr-recovery")):
        ran = []

        def docker(cmd, **kwargs):  # Compose's hash of each service today, and the one each container was made from
            today = {"homepage": "2", "arr-recovery": "2", "jellyfin": "1", "sonarr": "2"}
            made = {"jellyfin": "1", **{name: "1" if name in saved else "2" for name in ("homepage", "arr-recovery")}}
            return mock.Mock(returncode=0, stdout="".join(f"{k} {v}\n" for k, v in (today if "config" in cmd else made).items()))

        def stale():
            with mock.patch.object(hs["shutil"], "which", return_value="/usr/bin/docker"):
                return hs["stale_services"](run=docker)
        runner = mock.Mock(run=lambda cmd, **kwargs: ran.append(cmd) or 0)
        ctx = {"modules": MODULES, "env": {"COMPOSE_PROFILES": "media"}, "env_path": ROOT / ".env.example", "runner": runner,
               "ui": hs["ui"].Term(hs["ui"].Style(), io.StringIO()), "exit": 0}
        args = mock.Mock(json=True, dry_run=False, modules=[], phase=None, all=False, list=False)
        with mock.patch.dict(hs["cmd_setup"].__globals__, run_steps=lambda steps, runner: results, stale_services=stale):
            hs["cmd_setup"](args, ctx)
        return ran, ctx["exit"]

    def test_setup_gives_the_running_apps_the_keys_its_steps_saved(self):
        again = ["docker", "compose", "up", "-d", "arr-recovery", "homepage"]
        self.assertEqual(self.setup_runs([{"status": "ok"}]), ([again], 0))
        self.assertEqual(self.setup_runs([{"status": "ok"}, {"status": "failed (exit 2)", "does": "x"}]), ([again], 1),
                         "the keys saved before the step that failed count too")
        self.assertEqual(self.setup_runs([{"status": "ok"}], saved=()), ([], 0), "nothing new, no container touched")
        self.assertEqual(self.setup_runs([{"status": "ok"}], saved=("homepage",)), ([again[:4] + ["homepage"]], 0))


class SignInTests(unittest.TestCase):
    ENV = {"COMPOSE_PROFILES": "media,vault,finance,tasks,ops,uptime", "TS_TAILNET": "cat-dog.ts.net"}

    def test_every_app_a_person_signs_in_to_says_how(self):
        for name in ("media", "music", "photos", "vault", "tasks", "finance", "ops"):
            self.assertTrue(MODULES[name].get("signin"), name)
        for extra in ("uptime", "metrics"):
            self.assertIn("signin", MODULES["ops"]["extras"][extra])
        for key in re.findall(r"[A-Z]+_(?:USER|EMAIL|PASSWORD)", " ".join(hs["signins"](MODULES, {"COMPOSE_PROFILES": "all,media,music,photos,ops,uptime,metrics"}).values())):
            self.assertIn(key, hs["read_env"](ROOT / ".env.example"), "setup saves it under this name")

    def test_what_is_on_is_listed_in_module_order_with_the_extras_that_are_on(self):
        found = hs["signins"](MODULES, self.ENV)
        self.assertEqual(list(found), ["media", "vault", "finance", "tasks", "ops", "uptime"])
        self.assertIn("./homeserver signup opens it while you create your account at https://vault.cat-dog.ts.net", found["vault"])
        self.assertEqual(list(hs["signins"](MODULES, self.ENV, ["vault"])), ["vault"])
        unset = hs["signins"](MODULES, {**self.ENV, "TS_TAILNET": "tailXXXX.ts.net"})["vault"]
        self.assertIn("while you create your account at the address it gets once your Tailscale network name is set (Create account)", unset)
        self.assertNotIn("https://", unset, "no stand-in inside something that looks like an address")

    def test_urls_and_setup_say_how_to_sign_in(self):
        ctx = {"modules": MODULES, "presets": {}, "env": self.ENV, "out": hs["ui"].Term(hs["ui"].Style(), io.StringIO())}
        self.assertEqual(hs["cmd_urls"](mock.Mock(json=True), ctx)["signin"], hs["signins"](MODULES, self.ENV))
        hs["cmd_urls"](mock.Mock(json=False), ctx)
        text = ctx["out"].stream.getvalue()
        self.assertIn("\n   Signing in the first time\n   Movies & series  The user and password that setup made are JELLYFIN_USER and JELLYFIN_PASSWORD", text)
        self.assertIn("\n   Uptime           The user and password", text)
        err = io.StringIO()
        ctx = {"modules": MODULES, "env": self.ENV, "env_path": ROOT / ".env.example", "runner": mock.Mock(run=lambda cmd, **k: 0),
               "ui": hs["ui"].Term(hs["ui"].Style(), err), "exit": 0}
        args = mock.Mock(json=False, dry_run=False, modules=["finance"], phase=None, all=False, list=False)
        with mock.patch.dict(hs["cmd_setup"].__globals__, run_steps=lambda steps, runner: [{"status": "ok"}], stale_services=list):
            self.assertEqual(hs["cmd_setup"](args, ctx)["signin"], {"finance": "Create your account on its first page."})
            self.assertIn("\n   Signing in the first time\n   Money  Create your account on its first page.\n", err.getvalue())
        with mock.patch.dict(hs["cmd_setup"].__globals__, run_steps=lambda steps, runner: [{"status": "failed (exit 2)", "does": "x"}], stale_services=list):
            self.assertEqual(hs["cmd_setup"](args, ctx)["signin"], {}, "not while a step failed: the accounts may not exist")

    def test_setup_without_a_tailnet_name_names_the_command_under_the_sign_ins(self):
        err = io.StringIO()
        ctx = {"modules": MODULES, "env": {**self.ENV, "TS_TAILNET": "tailXXXX.ts.net"}, "env_path": ROOT / ".env.example",
               "runner": mock.Mock(run=lambda cmd, **k: 0), "ui": hs["ui"].Term(hs["ui"].Style(), err), "exit": 0}
        args = mock.Mock(json=False, dry_run=False, modules=["vault"], phase=None, all=False, list=False)
        with mock.patch.dict(hs["cmd_setup"].__globals__, run_steps=lambda steps, runner: [{"status": "ok"}], stale_services=list):
            result = hs["cmd_setup"](args, ctx)
            self.assertIn("./homeserver env set TS_TAILNET -", result["addresses"])
            self.assertTrue(err.getvalue().endswith(f"Your master password is never stored on the server.\n\n   !  {result['addresses']}\n\n"))
            self.assertNotIn("https://", err.getvalue())
            ctx["env"] = self.ENV
            self.assertNotIn("addresses", hs["cmd_setup"](args, ctx))


class SignUpTests(unittest.TestCase):
    """./homeserver signup: the password manager's sign-up is open only while the command waits."""

    def signup(self, accounts, env="TS_TAILNET=cat-dog.ts.net\nCOMPOSE_PROFILES=vault\n", another=False, minutes=15, opened_in_env=False):
        """accounts: what the database holds at each look (an exception is raised). Returns (result or exception, exit code, [open, closed, ...])."""
        looks, calls = iter(accounts), []

        def look(env):
            value = next(looks)
            if isinstance(value, BaseException):
                raise value
            return value

        def signups(runner, allowed):
            calls.append(allowed)
            return allowed or opened_in_env
        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / ".env"
            env_path.write_text(env)
            ctx = {**ctx_for(env_path), "ui": hs["ui"].Term(hs["ui"].Style(), io.StringIO())}
            args = mock.Mock(json=False, dry_run=False, another=another, minutes=minutes)
            with mock.patch.dict(hs["cmd_signup"].__globals__, vault_accounts=look, vault_signups=signups), \
                    mock.patch.object(hs["time"], "sleep", lambda seconds: None):
                try:
                    result = hs["cmd_signup"](args, ctx)
                except Exception as error:
                    result = error
            self.assertEqual(env_path.read_text(), env, ".env is never written")
            return result, ctx["exit"], calls, ctx["ui"].stream.getvalue()

    def test_it_opens_waits_for_the_first_account_and_closes(self):
        result, code, calls, text = self.signup([0, 0, 0, 1])
        self.assertEqual((result["ok"], result["created"], result["accounts"], result["signups"]), (True, True, 1, "closed"))
        self.assertEqual((code, calls), (0, [True, False]))
        self.assertIn("Create your account at https://vault.cat-dog.ts.net", text)
        self.assertIn("Your account exists, and sign-up is closed again.", text)

    def test_ctrl_c_closes_it(self):
        result, code, calls, text = self.signup([0, 0, KeyboardInterrupt()])
        self.assertEqual((result["created"], result["signups"], code, calls), (False, "closed", 130, [True, False]))
        self.assertIn("Cancelled, and sign-up is closed again.", text)

    def test_the_time_limit_closes_it(self):
        result, code, calls, text = self.signup([0], minutes=0)
        self.assertEqual((result["ok"], result["signups"], code, calls), (False, "closed", 1, [True, False]))
        self.assertIn("No account after 0 minutes, and sign-up is closed again.", text)

    def test_a_vault_with_an_account_stays_closed_unless_asked_for_one_more(self):
        result, code, calls, text = self.signup([1])
        self.assertEqual((result["created"], code, calls), (False, 0, []))
        self.assertIn("./homeserver signup --another", text)
        result, code, calls, _ = self.signup([1, 1, 2], another=True)
        self.assertEqual((result["created"], result["accounts"], code, calls), (True, 2, 0, [True, False]))

    def test_it_does_not_open_what_nobody_could_reach_or_read(self):
        for env, words in (("TS_TAILNET=tailXXXX.ts.net\nCOMPOSE_PROFILES=vault\n", "./homeserver env set TS_TAILNET -"),
                           ("TS_TAILNET=cat-dog.ts.net\n", "./homeserver enable vault")):
            result, _, calls, _ = self.signup([0], env=env)
            self.assertIsInstance(result, hs["UsageError"])
            self.assertIn(words, str(result))
            self.assertEqual(calls, [])
        result, _, calls, _ = self.signup([None])
        self.assertIn("./homeserver up starts it", str(result))
        self.assertEqual(calls, [])

    def test_sign_up_left_open_in_env_is_said(self):
        result, code, _, text = self.signup([0, 1], opened_in_env=True)
        self.assertEqual((result["ok"], result["signups"], code), (False, "open", 1))
        self.assertIn("./homeserver env set VAULTWARDEN_SIGNUPS_ALLOWED false", text)

    def test_open_is_this_commands_environment_and_closed_is_whatever_env_says(self):
        seen = []
        runner = mock.Mock(run=lambda cmd, **k: seen.append((cmd, os.environ.get("VAULTWARDEN_SIGNUPS_ALLOWED"))))
        inspect = subprocess.CompletedProcess([], 0, "TZ=UTC\nSSO_SIGNUPS_ALLOWED=true\nSIGNUPS_ALLOWED=false\n", "")
        with mock.patch.dict(os.environ), mock.patch.object(hs["subprocess"], "run", lambda cmd, **k: inspect):
            self.assertFalse(hs["vault_signups"](runner, True), "the answer is what the running vault has")
            self.assertFalse(hs["vault_signups"](runner, False))
        up = ["docker", "compose", "up", "-d", "vaultwarden"]
        self.assertEqual(seen, [(up, "true"), (up, None)])

    def test_the_accounts_are_counted_in_the_vaults_database(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(hs["vault_accounts"]({"APPDATA_DIR": tmp}))
            db = Path(tmp) / "vaultwarden/data/db.sqlite3"
            db.parent.mkdir(parents=True)
            con = sqlite3.connect(db)
            self.assertIsNone(hs["vault_accounts"]({"APPDATA_DIR": tmp}), "a database the vault hasn't made its tables in yet")
            con.execute("CREATE TABLE users (uuid TEXT)")
            con.execute("INSERT INTO users VALUES ('a')")
            con.commit()
            con.close()
            self.assertEqual(hs["vault_accounts"]({"APPDATA_DIR": tmp}), 1)


KEYS = hs["MANIFEST_KEYS"]


class LocalModuleTests(unittest.TestCase):
    """The person's own modules in local/stacks/, on a small repo of one shipped module."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        (self.root / "stacks/core").mkdir(parents=True)
        (self.root / "compose.yaml").write_text("include:\n  - stacks/core/compose.yaml\n")
        (self.root / "stacks/core/module.toml").write_text('title = "Core"\nsummary = "s"\nalways = true\n')
        self.env_path = self.root / ".env"
        self.env_path.write_text("")

    def module(self, name, toml='title = "Mine"\nsummary = "s"\n'):
        folder = self.root / "local/stacks" / name
        folder.mkdir(parents=True)
        (folder / "compose.yaml").write_text("services: {}\n")
        (folder / "module.toml").write_text(toml)

    def sync(self):
        modules, env = hs["load_modules"](self.root), hs["read_env"](self.env_path)
        hs["sync_compose"](modules, env, self.env_path, Quiet(), self.root)
        return hs["read_env"](self.env_path).get("COMPOSE_FILE")

    def problems(self):
        modules = hs["load_modules"](self.root)
        return [p["message"] for p in hs["check"](modules, {"X": "1"}, self.env_path, self.root, docker=False)
                if p["module"] in ("mine", "core")]

    def test_a_local_module_is_listed_for_compose_and_dropped_when_gone(self):
        self.assertIsNone(self.sync(), "no local modules: Compose's own defaults")
        self.module("mine")
        self.assertEqual(self.sync(), "compose.yaml:local/compose.yaml")
        self.assertIn("local/stacks/mine/compose.yaml", (self.root / "local/compose.yaml").read_text())
        self.assertTrue(hs["load_modules"](self.root)["mine"]["local"])
        shutil.rmtree(self.root / "local/stacks/mine")
        self.assertEqual(self.sync(), "compose.yaml", "never left empty: Compose fails on that")

    def test_doctor_names_a_folder_deleted_by_hand_that_compose_still_includes(self):
        gone = lambda: [(p["message"], p["fix"]) for p in hs["check"](
            hs["load_modules"](self.root), hs["read_env"](self.env_path), self.env_path, self.root, docker=False)
            if "local/compose.yaml" in p["message"]]
        self.module("mine")
        self.module("other")
        self.sync()
        self.assertEqual(gone(), [])
        shutil.rmtree(self.root / "local/stacks/mine")
        (message, fix), = gone()
        self.assertIn("local/stacks/mine", message)
        self.assertNotIn("other", message)
        self.assertIn("./homeserver init", fix)
        self.sync()
        self.assertEqual(gone(), [], "init and up write the list again")
        shutil.rmtree(self.root / "local/stacks/other")
        self.assertEqual(len(gone()), 1)
        self.sync()
        self.assertEqual(gone(), [], "the last one gone: Compose no longer reads the list")

    def test_the_override_stays_in_the_list(self):
        (self.root / "compose.override.yaml").write_text("services: {}\n")
        self.module("mine")
        self.assertEqual(self.sync(), "compose.yaml:compose.override.yaml:local/compose.yaml")

    def test_doctor_names_a_typo_a_broken_file_and_a_taken_name(self):
        self.module("mine", 'title = "Mine"\nsumary = "typo"\n')
        self.assertTrue(any("sumary" in m for m in self.problems()))
        (self.root / "local/stacks/mine/module.toml").write_text('title = "x')
        self.assertTrue(any("can't be loaded" in m for m in self.problems()))
        shutil.rmtree(self.root / "local/stacks/mine")
        self.module("core")
        self.assertTrue(any("comes with the server" in m for m in self.problems()))
        self.assertFalse(hs["load_modules"](self.root)["core"].get("local"), "the shipped one wins")


class ManifestSchemaTests(unittest.TestCase):
    def test_manifests_use_only_known_keys(self):
        # A missing [[setup]] header folds a step's keys into the table above it, and the step vanishes.
        for name, m in MODULES.items():
            self.assertLessEqual(set(m), KEYS["module"], name)
            for table in ("paths", "setup", "ask", "phone"):
                for entry in m.get(table, []):
                    self.assertLessEqual(set(entry), KEYS[table], f"{name} [[{table}]] {entry}")

    def test_backups_prepare_their_password(self):
        runs = [s["run"] for s in MODULES["backups"]["setup"] if s["when"] == "prepare"]
        self.assertIn("make backrest-init", runs)


class PhoneTests(unittest.TestCase):
    ENV = {"COMPOSE_PROFILES": "media,vault", "TS_TAILNET": "cat-dog.ts.net"}

    def test_apps_follow_the_enabled_modules(self):
        apps = hs["phone_apps"](MODULES, self.ENV)
        self.assertEqual([a["name"] for a in apps], ["Tailscale", "Jellyfin", "Bitwarden"])
        self.assertIn("https://jellyfin.cat-dog.ts.net", apps[1]["then"])
        self.assertEqual((apps[2]["fdroid"], apps[2]["get"]), (False, "https://bitwarden.com/download/#downloads-mobile"))

    def test_every_app_has_one_source_and_a_next_step(self):
        for name, m in MODULES.items():
            for app in m.get("phone", []):
                self.assertRegex(app["package"], r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+)+$", f"{name}: {app['name']}")
                self.assertTrue(app.get("then"), f"{name}: {app['name']}")

    def test_no_step_shows_a_setting_instead_of_its_value(self):
        everything = {"COMPOSE_PROFILES": ",".join(MODULES), "TS_TAILNET": "cat-dog.ts.net"}
        for app in hs["phone_apps"](MODULES, everything):
            self.assertNotRegex(app["then"], r"<[A-Z_]+>", app["name"])
        alerts = {**self.ENV, "COMPOSE_PROFILES": "ops", "NTFY_TOPIC": "house"}
        then = hs["phone_apps"](MODULES, alerts)[-1]["then"]
        self.assertIn("the topic house,", then)
        self.assertIn("homeserver-todo", then)

    def test_the_phone_guide_has_every_app_at_its_address(self):
        guide = (ROOT / "docs/phone.md").read_text()
        for name, m in MODULES.items():
            for app in m.get("phone", []):
                self.assertIn(app.get("get") or f"https://f-droid.org/packages/{app['package']}/", guide,
                              f"docs/phone.md: add {app['name']} ({name})")

    def test_adb_phone_states(self):
        head = "List of devices attached\n"
        phone = hs["adb_phone"]
        self.assertEqual(phone(head + "ABC123\tdevice\n\n"), ("ABC123", None))
        self.assertIn("USB debugging", phone(head + "\n")[1])
        self.assertIn("tap Allow", phone(head + "ABC123\tunauthorized\n")[1])
        self.assertIn("2 phones", phone(head + "A\tdevice\nB\tdevice\n")[1])

    def phone_ctx(self, installed):
        ran = []

        class Runner(Quiet):
            def skip(self, text, reason):
                pass

            def run(self, cmd, label=None, **kw):
                ran.append(cmd)
                return 0

        ctx = {"modules": MODULES, "env": self.ENV, "runner": Runner(), "out": None}
        state = lambda: ("SERIAL", installed, None)
        globals_ = hs["cmd_phone"].__globals__
        patches = mock.patch.dict(globals_, {"phone_state": state, "download": lambda url, path: None,
                                             "fdroid_apk_url": lambda package: f"https://f-droid.org/repo/{package}_1.apk"})
        return ctx, ran, patches

    def test_install_skips_apps_already_on_the_phone(self):
        ctx, ran, patches = self.phone_ctx({"com.tailscale.ipn"})
        with patches:
            result = hs["cmd_phone"](mock.Mock(action="install", json=True), ctx)
        self.assertEqual([cmd[:4] for cmd in ran], [["adb", "-s", "SERIAL", "install"]])
        self.assertTrue(ran[0][4].endswith("org.jellyfin.mobile.apk"))
        self.assertEqual([a["installed"] for a in result["apps"]], [True, True, False])
        self.assertEqual(result["manual"], [{"name": "Bitwarden", "get": "https://bitwarden.com/download/#downloads-mobile"}])

    def test_another_jellyfin_player_on_the_phone_counts_as_jellyfin(self):
        ctx, ran, patches = self.phone_ctx({"com.tailscale.ipn", "com.fredrikburmester.streamyfin"})
        with patches:
            result = hs["cmd_phone"](mock.Mock(action="install", json=True), ctx)
        self.assertEqual(ran, [])
        self.assertEqual([a["installed"] for a in result["apps"]], [True, True, False])

    def test_fdroid_is_asked_again_when_one_of_its_servers_says_nothing(self):
        answers = [TimeoutError("The read operation timed out"), io.BytesIO(b'{"suggestedVersionCode": 7}')]

        def urlopen(url, timeout=None):
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return contextlib.closing(answer)

        with mock.patch("urllib.request.urlopen", urlopen):
            self.assertEqual(hs["fdroid_apk_url"]("org.jellyfin.mobile"), "https://f-droid.org/repo/org.jellyfin.mobile_7.apk")
        with mock.patch("urllib.request.urlopen", side_effect=TimeoutError("timed out")):
            with self.assertRaisesRegex(RuntimeError, "F-Droid didn't answer .* Try again in a minute"):
                hs["fdroid_apk_url"]("org.jellyfin.mobile")

    def test_install_without_a_phone_says_what_to_do(self):
        globals_ = hs["cmd_phone"].__globals__
        with mock.patch.dict(globals_, {"phone_state": lambda: (None, set(), "No phone found. On the phone: ...")}):
            with self.assertRaisesRegex(RuntimeError, "No phone found"):
                hs["cmd_phone"](mock.Mock(action="install", json=True), {"modules": MODULES, "env": self.ENV})


class EnvQuotingTests(unittest.TestCase):
    def test_values_read_back_as_written(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / ".env"
            for value in ["O'Brien", "a b", 'say "hi"', "back\\slash", "it's \"x\"", "plain"]:
                hs["write_env"](path, "K", value)
                self.assertEqual(hs["read_env"](path)["K"], value)

    def test_a_write_that_fails_halfway_leaves_the_old_file_whole(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / ".env"
            hs["write_env"](path, "A", "1")
            with mock.patch.object(hs["os"], "fsync", side_effect=OSError(28, "No space left on device")), \
                    self.assertRaises(OSError):
                hs["write_env"](path, "B", "2")
            self.assertEqual(path.read_text(), "A=1\n")
            self.assertEqual(sorted(p.name for p in Path(d).iterdir()), [".env"], "no half-written file left beside it")

    def test_a_repeated_key_is_set_where_every_reader_looks(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / ".env"
            path.write_text("K=first\nOTHER=1\nK=second\n")
            hs["write_env"](path, "K", "new")
            self.assertEqual(hs["read_env"](path)["K"], "new")
            self.assertEqual(path.read_text(), "K=first\nOTHER=1\nK=new\n", "the rest is the person's")

    def test_a_file_others_could_read_is_private_after_a_write(self):
        with tempfile.TemporaryDirectory() as d:
            new, old, link = Path(d) / "new.env", Path(d) / "old.env", Path(d) / ".env"
            hs["write_env"](new, "A", "1")
            old.write_text("A=1\n")
            old.chmod(0o640)
            link.symlink_to(old)
            hs["write_env"](link, "B", "2")
            self.assertEqual((new.stat().st_mode & 0o777, old.stat().st_mode & 0o777), (0o600, 0o600))
            self.assertTrue(link.is_symlink(), "a .env that is a link stays one")
            self.assertEqual(old.read_text(), "A=1\nB=2\n")

    def test_an_answer_file_turns_private_in_place(self):
        # A container mounts the Tailscale key as one file, so it must see the new key in the same inode.
        with tempfile.TemporaryDirectory() as d:
            key = Path(d) / "authkey"
            key.write_text("old-key-longer-than-the-new")
            key.chmod(0o644)
            inode = key.stat().st_ino
            hs["save_answer"](("file", str(key)), "tskey-x", {}, Path(d) / ".env", Quiet())
            self.assertEqual((key.read_text(), key.stat().st_mode & 0o777, key.stat().st_ino), ("tskey-x", 0o600, inode))


class SyncInitTests(unittest.TestCase):
    def test_reads_the_api_key_and_turns_off_everything_public(self):
        sync = runpy.run_path(str(ROOT / "scripts/sync-init.py"), run_name="sync_init")
        self.assertEqual(sync["api_key"]("<configuration><gui><apikey>abc123</apikey></gui></configuration>"), "abc123")
        with self.assertRaises(SystemExit):
            sync["api_key"]("<configuration></configuration>")
        self.assertFalse(any(sync["PRIVATE"].values()))

class HomePrepareTests(unittest.TestCase):
    """make home-prepare: Home Assistant trusts TSDProxy in its confirmed http config (.storage/http),
    which HA 2026.11 keeps across restarts, where a configuration.yaml http block reverts in 5 minutes."""
    prepare = staticmethod(runpy.run_path(str(ROOT / "scripts/home-prepare.py"), run_name="home_prepare")["prepare"])
    PROXIES = ["172.16.0.0/12", "192.168.0.0/16", "10.0.0.0/8"]

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.folder = Path(self.dir.name) / "appdata/homeassistant"

    def tearDown(self):
        self.dir.cleanup()

    def config(self):
        return (self.folder / "configuration.yaml").read_text()

    def http(self):
        return json.loads((self.folder / ".storage/http").read_text())

    def store(self, stable, pending=None):
        (self.folder / ".storage").mkdir(parents=True)
        (self.folder / ".storage/http").write_text(json.dumps({"version": 3, "minor_version": 1, "key": "http",
            "data": {"stable": stable, "pending": pending, "yaml_migration_done": True}}))

    def test_a_new_folder_gets_the_defaults_and_a_confirmed_config_that_trusts_the_proxy(self):
        self.prepare(self.folder)
        self.assertIn("default_config:", self.config())
        self.assertNotRegex(self.config(), r"(?m)^http:", "HA would take it as a trial and revert it")
        self.assertEqual((self.folder / "automations.yaml").read_text(), "[]\n")
        for name in ("scripts.yaml", "scenes.yaml"):
            self.assertTrue((self.folder / name).is_file())
        http = self.http()
        self.assertEqual((http["version"], http["minor_version"], http["key"]), (3, 1, "http"))
        self.assertEqual(http["data"]["pending"], None)
        self.assertTrue(http["data"]["yaml_migration_done"])
        stable = http["data"]["stable"]
        self.assertTrue(stable["use_x_forwarded_for"])
        self.assertEqual(stable["trusted_proxies"], self.PROXIES)
        self.assertEqual((stable["server_port"], stable["ssl_profile"]), (8123, "intermediate_v6"))
        before = (self.config(), self.http())
        self.assertEqual(self.prepare(self.folder), [])
        self.assertEqual((self.config(), self.http()), before)

    def test_the_http_block_it_used_to_write_goes_and_the_proxy_moves_to_storage(self):
        self.folder.mkdir(parents=True)
        old = runpy.run_path(str(ROOT / "scripts/home-prepare.py"), run_name="home_prepare")["OLD_HTTP"]
        (self.folder / "configuration.yaml").write_text("default_config:\nautomation: !include automations.yaml\n" + old)
        self.assertEqual(self.prepare(self.folder), ["configuration.yaml", ".storage/http"])
        self.assertEqual(self.config(), "default_config:\nautomation: !include automations.yaml\n")
        self.assertEqual(self.http()["data"]["stable"]["trusted_proxies"], self.PROXIES)
        self.assertFalse((self.folder / "scenes.yaml").exists(), "only a new config gets the included files")

    def test_a_stable_config_without_the_proxy_gains_it_and_keeps_its_own_settings(self):
        # As on a server after the 5-minute revert: the proxy only in a pending config that failed.
        self.store({"server_port": 8124, "ssl_profile": "intermediate_v6", "created_at": "2026-11-26T01:00:00+00:00"},
                   pending={"use_x_forwarded_for": True, "trusted_proxies": self.PROXIES, "error": "not_promoted"})
        (self.folder / "configuration.yaml").write_text("default_config:\n")
        self.assertEqual(self.prepare(self.folder), [".storage/http"])
        data = self.http()["data"]
        self.assertEqual(data["stable"], {"server_port": 8124, "ssl_profile": "intermediate_v6",
                                          "created_at": "2026-11-26T01:00:00+00:00",
                                          "use_x_forwarded_for": True, "trusted_proxies": self.PROXIES})
        self.assertIsNone(data["pending"])

    def test_a_proxy_of_your_own_and_an_http_block_of_your_own_are_left_alone(self):
        own = {"use_x_forwarded_for": True, "trusted_proxies": ["172.30.0.0/16"], "ssl_profile": "modern_v6"}
        self.store(own)
        yaml = "default_config:\nhttp:\n  server_port: 8124\n"
        (self.folder / "configuration.yaml").write_text(yaml)
        self.assertEqual(self.prepare(self.folder), [])
        self.assertEqual(self.http()["data"]["stable"], own)
        self.assertEqual(self.config(), yaml)

    @unittest.skipUnless(os.geteuid(), "root reads any file")
    def test_a_store_home_assistant_saved_is_changed_from_inside_its_container(self):
        # HA runs as root and saves .storage/http for itself alone, so the server's user can't read it.
        script = runpy.run_path(str(ROOT / "scripts/home-prepare.py"), run_name="home_prepare")
        self.store({"server_port": 8123})
        http = self.folder / ".storage/http"
        http.chmod(0)
        (self.folder / "configuration.yaml").write_text("default_config:\n" + script["OLD_HTTP"])
        with self.assertRaises(PermissionError):
            script["prepare"](self.folder)
        self.assertIn("http:", self.config(), "nothing is half done when the store can't be read")
        # No container to do it in: it says so, with what to run, and writes nothing.
        with mock.patch.dict(os.environ, {"PATH": ""}), self.assertRaises(SystemExit) as stopped:
            script["run"](self.folder)
        self.assertIn(".storage/http is Home Assistant's own file", str(stopped.exception))
        self.assertIn("sudo ./scripts/home-prepare.py && make restart s=homeassistant", str(stopped.exception))
        # A docker that runs the command as the container's root would, on this folder as /config.
        docker = Path(self.dir.name) / "bin/docker"
        docker.parent.mkdir()
        docker.write_text('#!/bin/sh\n[ "$*" = "exec -i homeassistant python3 - /config" ] || exit 64\n'
                          f'chmod 600 "{http}" && "{sys.executable}" - "{self.folder}"; code=$?\n'
                          f'chmod 0 "{http}"; exit $code\n')
        docker.chmod(0o755)
        with mock.patch.dict(os.environ, {"PATH": f"{docker.parent}:{os.environ['PATH']}"}):
            self.assertEqual(script["run"](self.folder), (["configuration.yaml", ".storage/http"], True))
            self.assertEqual(script["run"](self.folder), ([], False))
        self.assertEqual(self.config(), "default_config:\n")
        http.chmod(0o600)
        self.assertEqual(self.http()["data"]["stable"],
                         {"server_port": 8123, "use_x_forwarded_for": True, "trusted_proxies": self.PROXIES})

    def fake_docker(self, script):
        docker = Path(self.dir.name) / "fake/docker"
        docker.parent.mkdir()
        docker.write_text(f'#!/bin/sh\necho "$*" >> "{self.dir.name}/calls"\n{script}\n')
        docker.chmod(0o755)
        return mock.patch.dict(os.environ, {"PATH": f"{docker.parent}:{os.environ['PATH']}"})

    @unittest.skipUnless(os.geteuid(), "root reads any file")
    def test_with_home_assistant_stopped_its_own_store_is_read_in_a_container_made_for_it(self):
        # After ./homeserver down there is no container to exec in, and up runs this step before it starts one.
        script = runpy.run_path(str(ROOT / "scripts/home-prepare.py"), run_name="home_prepare")
        self.store({"server_port": 8123, "use_x_forwarded_for": True, "trusted_proxies": self.PROXIES})
        http = self.folder / ".storage/http"
        http.chmod(0)
        (self.folder / "configuration.yaml").write_text("default_config:\n")
        with self.fake_docker('[ "$1" = exec ] && exit 1\n'
                              '[ "$*" = "compose run --rm --no-deps -T --entrypoint python3 homeassistant - /config" ] || exit 64\n'
                              f'chmod 600 "{http}" && "{sys.executable}" - "{self.folder}"; code=$?\nchmod 0 "{http}"; exit $code'):
            self.assertEqual(script["run"](self.folder), ([], False), "it already trusts the proxy: nothing to write, and no error")

    def test_a_running_home_assistant_is_restarted_and_a_stopped_one_is_not_started(self):
        script = runpy.run_path(str(ROOT / "scripts/home-prepare.py"), run_name="home_prepare")
        with self.fake_docker('[ "$1" = inspect ] && echo true; exit 0'):
            self.assertTrue(script["reload"]())
        calls = (Path(self.dir.name) / "calls").read_text().splitlines()
        self.assertEqual(calls, ["inspect -f {{.State.Running}} homeassistant", "restart homeassistant"])
        shutil.rmtree(Path(self.dir.name) / "fake")
        with self.fake_docker('[ "$1" = inspect ] && echo false; exit 0'):
            self.assertFalse(script["reload"]())
        self.assertEqual(len((Path(self.dir.name) / "calls").read_text().splitlines()), 3, "only the question, no restart")

    def test_kumas_check_comes_in_as_through_a_proxy(self):
        # Straight to the container, HA answers 200 with or without trusted_proxies; with
        # X-Forwarded-For, as from TSDProxy, it answers 400 without them, so the check goes down too.
        monitors = json.loads((ROOT / "config/monitoring/monitors.json").read_text())
        check = next(m for m in monitors if m["name"] == "Home Assistant")
        self.assertEqual(check["url"], "http://homeassistant:8123/manifest.json")
        self.assertIn("X-Forwarded-For", json.loads(check["headers"]))


class InterfaceTests(unittest.TestCase):
    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = hs["main"](list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_modules_json_lists_every_module(self):
        code, out, _ = self.run_cli("--json", "modules")
        self.assertEqual(code, 0)
        rows = json.loads(out)["modules"]
        self.assertEqual([r["name"] for r in rows], list(MODULES))
        self.assertEqual({e["name"] for r in rows for e in r["extras"]}, {"subtitles", "flaresolverr", "agent", "emule", "warp-exit", "manga", "uptime", "metrics", "mcp", "second-repo"})

    def test_modules_lines_up_every_extras_summary(self):
        code, out, _ = self.run_cli("modules")
        self.assertEqual(code, 0)
        extras = {e: x["summary"] for m in MODULES.values() for e, x in m.get("extras", {}).items()}
        starts = {e: line.index(summary) for e, summary in extras.items() for line in out.splitlines() if f"+{e}" in line.split()}
        self.assertEqual(set(starts), set(extras))
        self.assertEqual(len(set(starts.values())), 1, f"a long extra name pushed its summary out of the column: {starts}")

    def test_home_url_appears_only_when_home_is_enabled(self):
        globals_ = hs["main"].__globals__
        env = {"TS_TAILNET": "cat-dog.ts.net"}
        with mock.patch.dict(globals_, {"read_env": lambda _: env}):
            code, out, _ = self.run_cli("--json", "urls")
            self.assertEqual(code, 0)
            self.assertNotIn("home", json.loads(out)["urls"])
            env["COMPOSE_PROFILES"] = "home"
            code, out, _ = self.run_cli("--json", "urls")
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out)["urls"]["home"], ["https://ha.cat-dog.ts.net"])
            env["TS_TAILNET"] = "tailXXXX.ts.net"
            code, out, _ = self.run_cli("--json", "urls")
            self.assertEqual((code, json.loads(out)["urls"]["home"]), (0, []), "a name that isn't set yet is no mistake of usage")

    def test_root_is_refused_everywhere_but_bootstrap(self):
        with mock.patch.dict(hs["main"].__globals__, as_root=lambda: True):
            for argv in (["--json", "init", "--preset", "passwords"], ["--json", "doctor"], ["--json", "up"]):
                code, out, _ = self.run_cli(*argv)
                self.assertEqual(code, 2, argv)
                self.assertIn("as your normal user, without sudo", json.loads(out)["error"])
            code, out, _ = self.run_cli("--json", "--dry-run", "bootstrap")
            self.assertEqual((code, json.loads(out).get("ok", True)), (0, True))

    def test_a_second_checkout_cant_touch_the_running_server(self):
        with mock.patch.dict(hs["main"].__globals__, linked_worktree=lambda: True):
            for command in ("up", "down", "setup", "update", "signup"):
                code, out, _ = self.run_cli("--json", "--dry-run", command)
                self.assertEqual(code, 2, command)
                self.assertIn("git worktree", json.loads(out)["error"], command)
            code, out, _ = self.run_cli("--json", "modules")
            self.assertEqual(code, 0, "reading is fine from anywhere")

    @unittest.skipUnless(shutil.which("make"), "make isn't installed")
    def test_make_in_a_second_checkout_runs_only_what_reads(self):
        with tempfile.TemporaryDirectory() as tmp:
            shutil.copy(ROOT / "Makefile", tmp)
            make = lambda target: subprocess.run(["make", "-n", target], cwd=tmp, capture_output=True, text=True)
            Path(tmp, ".git").write_text("gitdir: /elsewhere/.git/worktrees/x\n")
            for target in ("up", "down", "restart", "arr-init"):
                self.assertIn("git worktree", make(target).stderr, target)
            self.assertEqual(make("help").returncode, 0)
            Path(tmp, ".git").unlink()
            Path(tmp, ".git").mkdir()
            Path(tmp, ".git", "HEAD").write_text("ref: refs/heads/main\n")
            self.assertEqual(make("up").returncode, 0, "the main checkout runs everything")

    def test_doctor_names_shipped_files_changed_in_the_servers_checkout(self):
        with tempfile.TemporaryDirectory() as tmp:
            git = lambda *a: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=tmp, check=True,
                                            capture_output=True)
            git("init", "-q")
            Path(tmp, "compose.yaml").write_text("name: homeserver\n")
            git("add", "-A")
            git("commit", "-qm", "ship")
            changed = hs["shipped_files_changed"]
            self.assertEqual(changed(Path(tmp)), [])
            Path(tmp, "local/stacks/mine").mkdir(parents=True)
            Path(tmp, "local/stacks/mine/compose.yaml").write_text("services: {}\n")
            Path(tmp, ".gitignore").write_text("local/\n")
            git("add", ".gitignore")
            git("commit", "-qm", "ignore")
            self.assertEqual(changed(Path(tmp)), [], "an app of your own in local/ is fine")
            Path(tmp, "compose.yaml").write_text("name: homeserver\ninclude: [stacks/whoami/compose.yaml]\n")
            Path(tmp, "stacks/whoami").mkdir(parents=True)
            Path(tmp, "stacks/whoami/compose.yaml").write_text("services: {}\n")
            self.assertEqual(changed(Path(tmp)), ["compose.yaml", "stacks/whoami/compose.yaml"])

    def test_an_env_this_user_cant_read_is_a_message(self):
        with mock.patch.dict(hs["main"].__globals__, read_env=mock.Mock(side_effect=PermissionError(13, "Permission denied", ".env"))):
            code, out, _ = self.run_cli("--json", "doctor")
        self.assertEqual(code, 1)
        self.assertIn("sudo chown $(id -u):$(id -g)", json.loads(out)["error"])

    def test_argument_errors_are_json_too(self):
        for argv in (["--json", "enable"], ["--json", "bogus"], ["setup", "--phase", "build", "--json"]):
            code, out, _ = self.run_cli(*argv)
            self.assertEqual(code, 2, argv)
            self.assertIn("error", json.loads(out), argv)

    def test_modules_json_lists_each_modules_questions(self):
        """An agent reads what to ask the person for before it turns a module on."""
        rows = {r["name"]: r["questions"] for r in json.loads(self.run_cli("--json", "modules")[1])["modules"]}
        self.assertEqual(rows["vault"], [])
        name, key, updates = rows["core"]
        self.assertEqual((name["key"], name["link"], name["secret"], name["optional"]), ("TS_TAILNET", "https://login.tailscale.com/admin/dns", False, False))
        self.assertEqual((key["key"], key["secret"], key["fix"]), ("TS_AUTHKEY", True, "./homeserver init asks for it (or ./homeserver env set TS_AUTHKEY -)"))
        self.assertIn("Generate auth key", key["help"])
        self.assertEqual((updates["key"], updates["values"], updates["optional"]), ("AUTO_UPDATE", ["yes", "no"], True))
        account, indexers = rows["automation"]
        self.assertEqual((indexers["key"], indexers["optional"], indexers["link"], indexers["save"]),
                         ("PROWLARR_INDEXERS", True, "", ["./homeserver env set PROWLARR_INDEXERS -"]))
        self.assertIn("where Requests looks for what you ask for", indexers["help"])
        self.assertEqual(account["save"], ["./homeserver env set TORBOX_API_KEY -", "./homeserver env set REAL_DEBRID_API_KEY -"])
        self.assertEqual(account["choices"], [{"name": "TorBox", "key": "TORBOX_API_KEY", "link": "https://torbox.app/settings"},
                                              {"name": "Real-Debrid", "key": "REAL_DEBRID_API_KEY", "link": "https://real-debrid.com/apitoken"}])
        audio = next(q for q in rows["media"] if q["key"] == "MEDIA_AUDIO")
        self.assertEqual((audio["values"], audio["optional"]), (["dubbed", "original"], True))
        feeder = next(q for q in rows["home"] if q["key"] == "PET_FEEDER_HA_TOKEN")
        self.assertEqual((feeder["asked_by_init"], feeder["fix"]), (False, "./homeserver env set PET_FEEDER_HA_TOKEN -"))
        for questions in rows.values():
            for q in questions:
                self.assertEqual(set(q), {"label", "key", "help", "link", "values", "choices", "optional", "secret", "asked_by_init", "fix", "save"})

    def test_every_open_question_says_where_the_answer_is_and_the_command_that_saves_it(self):
        """An agent installs from --json alone: doctor's questions are every [[ask]] init asks, and each carries both."""
        with tempfile.TemporaryDirectory() as tmp:
            env = {"COMPOSE_PROFILES": ",".join(MODULES), "APPDATA_DIR": tmp}
            with mock.patch.dict(hs["main"].__globals__, read_env=lambda _: dict(env), docker_problems=lambda: [],
                                 docker_api_problems=lambda: [], shipped_files_changed=lambda root: []):
                _, out, _ = self.run_cli("--json", "doctor")
        questions = {p["message"].removesuffix(": not set yet"): p for p in json.loads(out)["problems"] if p.get("ask")}
        self.assertEqual(set(questions), {a["label"] for m in MODULES.values() for a in m.get("ask", []) if a.get("prompt", True)},
                         "a question doctor lists that no [[ask]] holds skips what every [[ask]] carries")
        for label, p in questions.items():
            with self.subTest(label):
                self.assertTrue(p["help"].strip())
                self.assertTrue(p["save"])
                for command in p["save"]:
                    self.assertRegex(command, r"^\./homeserver env set [A-Z][A-Z0-9_]* -$")

    def test_global_flags_work_after_the_command(self):
        code, out, _ = self.run_cli("modules", "--json")
        self.assertEqual(code, 0)
        self.assertIn("modules", json.loads(out))

    def test_env_set_saves_the_tailscale_key_in_its_own_file(self):
        """The one answer that isn't a line of .env takes the same command as the others."""
        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / ".env"
            env_path.write_text(f"APPDATA_DIR={tmp}/appdata\n")
            ctx = ctx_for(env_path)
            ctx["runner"].ui = hs["ui"].Term(hs["ui"].Style(), io.StringIO())
            def set_(value):
                with mock.patch("sys.stdin", io.StringIO(value + "\n")):
                    return hs["cmd_env"](mock.Mock(action="set", key="TS_AUTHKEY", value="-", json=True, dry_run=False), ctx)
            with self.assertRaisesRegex(hs["UsageError"], "doesn't look right for TS_AUTHKEY"):
                set_("not-a-key")
            self.assertEqual(set_("tskey-auth-demo"), {"ok": True, "key": "TS_AUTHKEY"})
            key = Path(tmp) / "appdata/tsdproxy/authkey"
            self.assertEqual((key.read_text(), key.stat().st_mode & 0o777), ("tskey-auth-demo", 0o600))
            self.assertNotIn("TS_AUTHKEY", env_path.read_text())
            self.assertNotIn("tskey", ctx["runner"].ui.stream.getvalue())

    def test_env_set_refuses_an_answer_outside_the_questions_list_and_names_the_list(self):
        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / ".env"
            env_path.write_text("MEDIA_AUDIO=dubbed\n")
            ctx = ctx_for(env_path)
            set_ = lambda key, value: hs["cmd_env"](mock.Mock(action="set", key=key, value=value, json=True, dry_run=False), ctx)
            with self.assertRaisesRegex(hs["UsageError"], r"'both' isn't an answer to MEDIA_AUDIO \(Dubbed or original audio\): it takes dubbed, original"):
                set_("MEDIA_AUDIO", "both")
            with self.assertRaisesRegex(hs["UsageError"], "it takes en, es, es-419, fr,"):
                set_("MEDIA_LANGUAGE", "xx")
            self.assertEqual(env_path.read_text(), "MEDIA_AUDIO=dubbed\n")
            for key, value in (("MEDIA_AUDIO", "Original"), ("MEDIA_LANGUAGE", "pt-BR"), ("MEDIA_AUDIO", ""), ("OTHER", "anything")):
                self.assertEqual(set_(key, value), {"ok": True, "key": key})

    def test_env_set_takes_a_secret_only_on_stdin(self):
        """An argument stays in the shell's history and shows in ps."""
        before = "RADARR_API_KEY=old\nTORBOX_API_KEY=old\n"
        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / ".env"
            env_path.write_text(before)
            ctx = ctx_for(env_path)
            set_ = lambda key, value: hs["cmd_env"](mock.Mock(action="set", key=key, value=value, json=True, dry_run=False), ctx)
            # A question's key, one of its choices, an answer with a file of its own, a generated one.
            for key in ("CI_RUNNER_TOKEN", "TORBOX_API_KEY", "TS_AUTHKEY", "RADARR_API_KEY"):
                with self.subTest(key), self.assertRaises(hs["UsageError"]) as refused:
                    set_(key, "s3cret")
                self.assertIn(f"./homeserver env set {key} -", str(refused.exception))
                self.assertNotIn("s3cret", str(refused.exception))
            self.assertEqual(env_path.read_text(), before)
            with mock.patch("sys.stdin", io.StringIO("s3cret\n")):
                set_("TORBOX_API_KEY", "-")
            set_("RADARR_API_KEY", "")
            set_("CI_RUNNER_REPO", "you/app")
            env = hs["read_env"](env_path)
            self.assertEqual([env[k] for k in ("TORBOX_API_KEY", "RADARR_API_KEY", "CI_RUNNER_REPO")], ["s3cret", "", "you/app"])

    def test_no_doc_or_script_gives_env_set_a_secret_as_an_argument(self):
        found = []
        for path in [p for pattern in ("homeserver", "*.md", ".env.example", "Makefile", "docs/*.md", "scripts/*", "cli/*",
                                       "stacks/*/*", "services/*/*", ".github/workflows/*") for p in ROOT.glob(pattern)
                     if p.is_file() and b"\0" not in p.read_bytes()]:  # a picture has them
            name, text = path.relative_to(ROOT), path.read_text()
            found += [f"{name}: {m[0]}" for m in re.finditer(r"env set ([A-Z][A-Z0-9_]*) (?!-(?:[^\w-]|$))\S+", text, re.M)
                      if m[1] in hs["secret_keys"](MODULES)]
        self.assertEqual(found, [])

    def test_env_set_refuses_what_would_break_env(self):
        self.assertEqual(self.run_cli("env", "set", "MY KEY", "x")[0], 2)
        self.assertEqual(self.run_cli("env", "set", "K", "a\nCOMPOSE_PROFILES=finance")[0], 2)

    def test_version_prints_the_release_this_folder_is_on_and_nothing_else(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(hs["main"].__globals__, ROOT=Path(d)):
            git = lambda *args: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=d,
                                               check=True, capture_output=True, text=True).stdout.strip()
            self.assertEqual(self.run_cli("--version"), (0, "homeserver unknown\n", ""), "no git checkout, no .env")
            git("init", "-q")
            git("commit", "-q", "--allow-empty", "-m", "one")
            git("tag", "-a", "v2026.11.5", "-m", "v2026.11.5")
            git("commit", "-q", "--allow-empty", "-m", "two")
            git("tag", "-a", "v1.0.0-beta.1", "-m", "v1.0.0-beta.1")
            self.assertEqual(self.run_cli("--version"), (0, "homeserver v1.0.0-beta.1\n", ""))
            for argv in (("--json", "--version"), ("--version", "--json"), ("--version", "--json", "doctor")):
                code, out, err = self.run_cli(*argv)
                self.assertEqual((code, json.loads(out), err), (0, {"ok": True, "version": "v1.0.0-beta.1", "commit": git("rev-parse", "HEAD"), "deployed": None}, ""), argv)
            git("commit", "-q", "--allow-empty", "-m", "three")
            self.assertEqual(self.run_cli("--version")[1], f"homeserver v1.0.0-beta.1-1-g{git('rev-parse', '--short', 'HEAD')}\n")

    def test_contains_says_whether_a_commit_is_in_the_version_this_folder_is_on(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(hs["main"].__globals__, ROOT=Path(d), DEPLOY_STATE=Path(d) / "state.json"):
            git = lambda *args: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=d,
                                               check=True, capture_output=True, text=True).stdout.strip()
            git("init", "-q")
            git("commit", "-q", "--allow-empty", "-m", "one")
            git("tag", "-a", "v1.0.0", "-m", "v1.0.0")
            live = git("rev-parse", "HEAD")
            git("commit", "-q", "--allow-empty", "-m", "two")
            later = git("rev-parse", "HEAD")
            git("reset", "-q", "--hard", live)  # the folder knows the later commit, and isn't on it
            (Path(d) / "state.json").write_text("{}")
            os.utime(Path(d) / "state.json", (NOW, NOW))
            self.assertEqual(self.run_cli("--contains", live[:7]), (0, f"homeserver v1.0.0 includes {live[:7]}\n", ""))
            code, out, _ = self.run_cli("--json", "--contains", live)
            self.assertEqual((code, json.loads(out)), (0, {"ok": True, "version": "v1.0.0", "commit": live, "deployed": NOW, "contains": True}))
            for missing in (later, "0" * 40, "--all", "no such name"):
                self.assertEqual(self.run_cli(f"--contains={missing}"), (1, f"homeserver v1.0.0 does not include {missing}\n", ""))
                code, out, _ = self.run_cli("--json", f"--contains={missing}")
                self.assertEqual((code, json.loads(out)["ok"], json.loads(out)["contains"]), (1, False, False), missing)

    def test_bare_command_points_at_init_before_there_is_an_env(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(hs["main"].__globals__, ROOT=Path(d)):
            code, _, err = self.run_cli()
        self.assertEqual(code, 0)
        self.assertIn("./homeserver init", err)

    def test_bare_command_shows_the_overview_once_set_up(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(hs["main"].__globals__, ROOT=Path(d)), \
                mock.patch.dict(hs["cmd_overview"].__globals__, overview_data=lambda *a: OVERVIEW):
            (Path(d) / ".env").write_text("")
            code, out, _ = self.run_cli("--json")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["version"], "v2026.11.2")

    def test_the_preset_in_the_help_is_one_that_exists(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit):
            hs["main"](["init", "--help"])
        example = re.search(r"--preset PRESET {2,}.*?e\.g\. ([a-z-]+)", out.getvalue(), re.S).group(1)
        self.assertIn(example, hs["load_presets"]())


NOW = 1_800_000_000
OVERVIEW = {
    "version": "v2026.11.2", "channel": "releases", "updates": "on", "updated": NOW - 600,
    "memory": {"total": 8 * 2**30, "available": 3 * 2**30}, "swap": {"total": 4 * 2**30, "available": 4 * 2**30},
    "disks": [{"folder": "/", "total": 1000 * 2**30, "free": 70 * 2**30}],
    "modules": [
        {"name": "media", "title": "Movies & series", "icon": "🎬", "on": True, "local": False,
         "apps": [{"service": "jellyfin", "state": "running", "health": "healthy"}],
         "urls": ["https://jellyfin.tail.ts.net"]},
        {"name": "automation", "title": "Downloads", "icon": "🤖", "on": True, "local": False,
         "apps": [{"service": "sonarr", "state": "running", "health": "healthy"},
                  {"service": "warp", "state": "running", "health": "unhealthy"}], "urls": []},
        {"name": "photos", "title": "Photos", "icon": "📷", "on": False, "local": False, "apps": [], "urls": []},
        {"name": "notes", "title": "Notes", "icon": "🧩", "on": True, "local": True, "apps": [], "urls": []},
    ],
    "attention": [{"level": "warn", "module": "ops", "message": "The backup disk isn't mounted", "fix": "sudo mount /srv/backup"}],
}


class OverviewTests(unittest.TestCase):
    def lines(self, data=OVERVIEW, room=100):
        return [hs["ui"].ANSI.sub("", line) for line in hs["overview_lines"](data, hs["ui"].Style(unicode=True), room, NOW)]

    def test_it_says_what_a_person_needs_in_plain_words(self):
        text = "\n".join(self.lines())
        for part in ("v2026.11.2", "follows the releases", "updates by itself", "last update 10 minutes ago",
                     "5.0 GB of 8.0 GB", "70 GB free on /", "1 running", "jellyfin.tail.ts.net",
                     "1 not well: warp", "off · ./homeserver enable photos", "not started: ./homeserver up",
                     "(yours)", "The backup disk isn't mounted", "sudo mount /srv/backup"):
            self.assertIn(part, text)

    def test_each_channel_is_said_in_plain_words(self):
        for channel, words in (("releases", "follows the releases ·"), ("beta", "follows the releases and their betas ·"),
                               ("main", "gets each change as soon as it's tested ·")):
            self.assertIn(words, self.lines({**OVERVIEW, "channel": channel, "version": "v1.0.0-beta.2"})[1])

    def test_all_well_is_said_once_nothing_needs_a_look(self):
        well = {**OVERVIEW, "attention": [], "modules": OVERVIEW["modules"][:1]}
        self.assertEqual(self.lines(well)[-1], "✔ All 1 apps are well.")

    def test_no_line_is_wider_than_the_terminal(self):
        for line in self.lines(room=40):
            self.assertLessEqual(hs["ui"].cols(line), 40, line)

    def test_its_apps_are_grouped_under_their_module_by_profile(self):
        modules = {"core": {"title": "Core", "always": True}, "media": {"title": "Media", "extras": {"music": "x"}}}
        ps = [{"Service": "homepage", "State": "running"}, {"Service": "navidrome", "State": "running"}]
        config = {"services": {"homepage": {}, "navidrome": {"profiles": ["music"]}}}

        def run(cmd, **kwargs):
            out = json.dumps(ps) if "ps" in cmd else json.dumps(config) if "config" in cmd else ""
            return subprocess.CompletedProcess(cmd, 0, out, "")
        with mock.patch.object(hs["subprocess"], "run", run):
            data = hs["overview_data"](modules, {"COMPOSE_PROFILES": "media,music"}, Path("/nonexistent/.env"))
        apps = {r["name"]: [a["service"] for a in r["apps"]] for r in data["modules"]}
        self.assertEqual(apps, {"core": ["homepage"], "media": ["navidrome"]})


if __name__ == "__main__":
    unittest.main()
