"""scripts/monitoring-init.py against a Beszel and a Kuma that answer like the real ones, without a network."""
import contextlib
import io
import json
import os
import re
import runpy
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
HOOK = "ntfy://ntfy:8080/homeserver?scheme=http"


class FakeBeszel:
    """The collections the script reads and writes. A new user_settings record gets Beszel's own
    defaults, whatever the request carries, as the real one does."""

    def __init__(self, signed_in_before):
        self.records = {"systems": [], "fingerprints": [], "alerts": [],
                        "user_settings": [{"id": "s0", "user": "u1", "settings": {"chartTime": "1h"}}] if signed_in_before else []}
        self.calls = []
        self.role = "user"  # what Beszel gives the account it makes from USER_EMAIL

    def http(self, method, url, body=None, headers=None, timeout=120):
        path = url.split(":8090", 1)[1].split("?")[0]
        self.calls.append((method, path))
        if path == "/api/collections/users/auth-with-password":
            return {"token": "t", "record": {"id": "u1", "role": self.role}}
        if path == "/api/collections/_superusers/auth-with-password":
            return {"token": "super", "record": {"id": "su1"}}
        if path == "/api/collections/users/records/u1":
            assert headers == {"Authorization": "super"}, "only a superuser can change a role"
            self.role = body["role"]
            return {"id": "u1", "role": self.role}
        if path == "/api/beszel/info":
            return {"key": "ssh-ed25519 AAAA"}
        name, record_id = re.fullmatch(r"/api/collections/(\w+)/records(?:/(\w+))?", path).groups()
        records = self.records[name]
        if method == "GET":
            return {"items": records}
        if method == "POST":
            record = {**body, "id": f"{name}{len(records)}"}
            if name == "user_settings":
                record["settings"] = {"chartTime": "1h"}
            records.append(record)
            return record
        record = next(r for r in records if r["id"] == record_id)
        record.update(body)
        return record


class BeszelTests(unittest.TestCase):
    def run_beszel(self, signed_in_before):
        script = runpy.run_path(str(ROOT / "scripts/monitoring-init.py"))
        fake = FakeBeszel(signed_in_before)
        with tempfile.TemporaryDirectory() as appdata:
            (Path(appdata) / "beszel/agent").mkdir(parents=True)
            script["m"].update(http=fake.http, container_ip=lambda name: "10.0.0.2", load_env=lambda: {
                "APPDATA_DIR": appdata, "BESZEL_EMAIL": "me@homeserver.local", "BESZEL_PASSWORD": "x"})
            with contextlib.redirect_stdout(io.StringIO()), mock.patch.object(script["subprocess"], "run") as run, \
                    mock.patch.object(script["os"], "cpu_count", return_value=4):
                script["beszel"]()
                self.assertEqual([c.args[0] for c in run.call_args_list], [["docker", "restart", "beszel-agent"]],
                                 "the agent started on empty files and reads them only then")
                script["beszel"]()
                self.assertEqual(run.call_count, 1, "with the same key and token it is left running")
            self.assertEqual((Path(appdata) / "beszel/agent/key.pub").read_text(), "ssh-ed25519 AAAA\n")
        return fake

    def test_a_first_setup_passes_before_anyone_signed_in_to_the_page(self):
        fake = self.run_beszel(signed_in_before=False)
        self.assertEqual(fake.records["user_settings"], [{"user": "u1", "id": "user_settings0",
                                                          "settings": {"chartTime": "1h", "webhooks": [HOOK]}}])
        alerts = {a["name"]: (a["value"], a["min"]) for a in fake.records["alerts"]}
        self.assertEqual(alerts, {"Memory": (85, 10), "Temperature": (85, 10), "LoadAvg15": (6, 10), "Status": (0, 5)})
        self.assertEqual(len(fake.records["alerts"]), 4, "a second run adds none twice")
        self.assertEqual(fake.role, "admin", "Beszel sends a plain user's alerts nowhere inside the network")
        self.assertEqual(fake.calls.count(("PATCH", "/api/collections/users/records/u1")), 1, "the second run finds it done")
        self.assertEqual(len(fake.records["systems"]), 1, "a second run adds nothing")

    def test_a_server_someone_signed_in_to_keeps_its_settings_record(self):
        fake = self.run_beszel(signed_in_before=True)
        self.assertEqual(fake.records["user_settings"], [{"id": "s0", "user": "u1", "settings": {"chartTime": "1h", "webhooks": [HOOK]}}])
        self.assertNotIn(("POST", "/api/collections/user_settings/records"), fake.calls)

    def test_free_space_stays_with_the_network_watch_and_load_follows_the_threads(self):
        script = runpy.run_path(str(ROOT / "scripts/monitoring-init.py"))
        self.assertNotIn("Disk", script["beszel_alerts"](12), "free space is the network watch's alert, not sent twice")
        self.assertEqual(script["beszel_alerts"](12)["LoadAvg15"], {"value": 18, "min": 10})


# A Kuma that answers its sign-in calls as server/server.js does in 2.5.13: a password sign-in of an
# account with two-step verification is told "tokenRequired", each code is taken once, and the
# session a sign-in returns signs in again without a code. It prints what signIn returned or threw.
STAND_IN_KUMA = r"""
const {signIn} = require(process.argv[1]);
const kuma = JSON.parse(process.argv[2]), env = JSON.parse(process.argv[3]);
const asked = [];
const call = async (event, ...args) => {
    asked.push(event);
    if (event === 'loginByToken') return args[0] === kuma.session ? {ok: true} : {ok: false, msg: 'authInvalidToken'};
    if (event === 'setup') { kuma.setup = false; return {ok: true}; }
    const {username, password, token} = args[0];
    if (kuma.setup || username !== 'me' || password !== 'pw') return {ok: false, msg: 'authIncorrectCreds'};
    if (!kuma.twoStep) return {ok: true, token: kuma.session};
    if (!token) return {tokenRequired: true};
    if (token !== kuma.code || token === kuma.lastCode) return {ok: false, msg: 'authInvalidToken'};
    return {ok: true, token: kuma.session};
};
signIn(call, env, () => !!kuma.setup).then(
    session => console.log(JSON.stringify({session, asked})),
    error => console.log(JSON.stringify({error: error.message, status: error.exitCode, asked})));
"""


@unittest.skipUnless(shutil.which("node"), "needs node, which runs Kuma's setup script")
class KumaSignInTests(unittest.TestCase):
    """The owner turned two-step verification on, and every later run said "Login failed": a
    service turned off kept its check, which showed as down until he deleted it by hand."""

    def sign_in(self, kuma, **env):
        kuma = {"twoStep": True, "session": "session-1", "code": "123456", **kuma}
        env = {"KUMA_USER": "me", "KUMA_PASSWORD": "pw", **env}
        out = subprocess.run(["node", "-e", STAND_IN_KUMA, str(ROOT / "scripts/monitoring-kuma.cjs"),
                              json.dumps(kuma), json.dumps(env)], capture_output=True, text=True, check=True).stdout
        return json.loads(out)

    def test_without_a_code_it_says_one_is_needed_not_that_the_login_failed(self):
        self.assertEqual(self.sign_in({}), {"error": "two-step code needed", "status": 2, "asked": ["login"]})

    def test_the_typed_code_signs_in_and_gives_the_session_to_keep(self):
        self.assertEqual(self.sign_in({}, KUMA_CODE="123456")["session"], "session-1")

    def test_the_kept_session_signs_in_with_no_code_and_no_password(self):
        self.assertEqual(self.sign_in({}, KUMA_SESSION="session-1"), {"session": None, "asked": ["loginByToken"]})

    def test_a_session_from_before_a_password_change_asks_for_a_code_again(self):
        self.assertEqual(self.sign_in({}, KUMA_SESSION="session-0")["status"], 2)
        self.assertEqual(self.sign_in({}, KUMA_SESSION="session-0", KUMA_CODE="123456")["session"], "session-1")

    def test_a_wrong_or_already_used_code_is_named_as_the_cause(self):
        for kuma, code in (({}, "000000"), ({"lastCode": "123456"}, "123456")):
            result = self.sign_in(kuma, KUMA_CODE=code)
            self.assertIn("two-step code not accepted", result["error"])
            self.assertEqual(result["status"], 1, "asking again would only loop")

    def test_a_wrong_password_is_not_blamed_on_the_code(self):
        self.assertIn("wrong user or password", self.sign_in({}, KUMA_PASSWORD="other", KUMA_CODE="123456")["error"])

    def test_an_account_without_two_step_verification_signs_in_as_before(self):
        self.assertEqual(self.sign_in({"twoStep": False}), {"session": "session-1", "asked": ["login"]})

    def test_a_new_kuma_gets_its_account_and_then_signs_in(self):
        self.assertEqual(self.sign_in({"twoStep": False, "setup": True}),
                         {"session": "session-1", "asked": ["login", "setup", "login"]})


class FakeKumaSetup:
    """Stands in for `docker exec uptime-kuma node monitoring-kuma.cjs`: asks for a code (status 2)
    until the run carries one, then prints the session line and the summary."""

    def __init__(self):
        self.runs = []

    def __call__(self, command, env, stdout, text):
        passed = {command[i + 1] for i, arg in enumerate(command) if arg == "-e"}  # what docker exec hands the script
        env = {name: env[name] if name in passed else "" for name in ("KUMA_CODE", "KUMA_SESSION")}
        self.runs.append({"code": env["KUMA_CODE"], "session": env["KUMA_SESSION"]})
        signed_in = env["KUMA_CODE"] == "123456" or env["KUMA_SESSION"] == "session-1"
        fresh = signed_in and not env["KUMA_SESSION"]
        process = mock.MagicMock(returncode=0 if signed_in else 2)
        process.stdout = (["KUMA_SESSION=session-1\n"] if fresh else []) + (["Kuma configured.\n"] if signed_in else [])
        process.__enter__.return_value = process
        return process


class KumaRunTests(unittest.TestCase):
    def run_kuma(self, env, terminal, typed="123 456"):
        script = runpy.run_path(str(ROOT / "scripts/monitoring-init.py"))
        setup, saved, shown = FakeKumaSetup(), {}, io.StringIO()
        script["m"].update(http=lambda *a, **k: "0{}", container_ip=lambda name: "10.0.0.3", set_env=saved.__setitem__,
                           load_env=lambda: {"KUMA_USER": "me", "KUMA_PASSWORD": "pw", **env})
        services = mock.Mock(return_value=mock.Mock(stdout="uptime-kuma\n"))
        with contextlib.redirect_stdout(shown), mock.patch.object(script["subprocess"], "run", services), \
                mock.patch.object(script["subprocess"], "Popen", setup), \
                mock.patch.object(script["sys"].stdin, "isatty", return_value=terminal, create=True), \
                mock.patch("builtins.input", return_value=typed) as asked:
            try:
                script["kuma"]()
                error = None
            except RuntimeError as failure:
                error = str(failure)
        return {"runs": setup.runs, "saved": saved, "shown": shown.getvalue(), "asked": asked.call_count, "error": error}

    def test_in_a_terminal_the_code_is_asked_once_and_the_session_is_saved_unseen(self):
        result = self.run_kuma({}, terminal=True)
        self.assertEqual(result["runs"], [{"code": "", "session": ""}, {"code": "123456", "session": ""}])
        self.assertEqual(result["saved"], {"KUMA_SESSION": "session-1"})
        self.assertEqual(result["shown"], "Kuma configured.\n", "the session goes to .env, not to the screen")
        self.assertIsNone(result["error"])

    def test_with_the_session_saved_no_code_is_asked(self):
        result = self.run_kuma({"KUMA_SESSION": "session-1"}, terminal=False)
        self.assertEqual((result["asked"], result["saved"], result["error"]), (0, {}, None))

    def test_without_a_terminal_it_says_where_to_type_the_code(self):
        result = self.run_kuma({}, terminal=False)
        self.assertEqual(result["asked"], 0)
        self.assertIn("two-step verification", result["error"])
        self.assertIn("run `make monitoring-init` in a terminal", result["error"])

    def test_the_two_scripts_agree_on_the_session_line_and_the_code_needed_status(self):
        kuma = (ROOT / "scripts/monitoring-kuma.cjs").read_text()
        self.assertIn("console.log('KUMA_SESSION=' + session)", kuma)
        self.assertIn("process.exitCode = error.exitCode || 1", kuma)
        self.assertEqual(runpy.run_path(str(ROOT / "scripts/monitoring-init.py"))["CODE_NEEDED"], 2,
                         "the status KumaSignInTests sees for a missing code")

    def test_a_code_kuma_refuses_fails_the_run(self):
        result = self.run_kuma({}, terminal=True, typed="000000")
        self.assertIn("Kuma was not configured", result["error"])
        self.assertEqual(result["saved"], {})


# Stands in for Kuma's Socket.IO client and the two files the image has: monitoring-kuma.cjs runs whole.
# KUMA_HAS holds the names of the checks there are; it prints the names there are afterwards.
STAND_IN_CHECKS = r"""
const Module = require('node:module'), fs = require('node:fs');
const load = Module._load, read = fs.readFileSync, on = {};
const monitors = Object.fromEntries(JSON.parse(process.env.KUMA_HAS).map((name, id) => [id + 1, {id: id + 1, name, active: true}]));
const answers = {
    login: () => ({ok: true}), getSettings: () => ({ok: true, data: {nscd: false}}),
    getMonitorList: () => { on.monitorList(monitors); return {ok: true}; },
    addNotification: () => ({ok: true, id: 1}), getMonitor: id => ({ok: true, monitor: monitors[id]}),
    editMonitor: () => ({ok: true}), deleteMonitor: id => { delete monitors[id]; return {ok: true}; },
    add: monitor => { const id = 1000 + Object.keys(monitors).length; monitors[id] = {...monitor, id}; return {ok: true}; },
    getStatusPage: () => ({ok: true, config: {}}), saveStatusPage: () => ({ok: true}),
};
const socket = {
    on: (event, run) => { on[event] = run; }, once: (event, run) => { on[event] = run; }, connect: () => on.connect(),
    timeout: () => ({emit: (event, ...args) => args.pop()(null, answers[event](...args))}),
    disconnect: () => console.log(JSON.stringify(Object.values(monitors).map(m => m.name))),
};
Module._load = (name, ...rest) => name === '/app/node_modules/socket.io-client' ? {io: () => socket} : load(name, ...rest);
fs.readFileSync = (path, ...rest) => read(path === '/setup/monitors.json' ? process.env.MONITORS : path, ...rest);
"""


@unittest.skipUnless(shutil.which("node"), "needs node, which runs Kuma's setup script")
class MusicRequestChecksTests(unittest.TestCase):
    def checks(self, has=(), off=()):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "kuma.js").write_text(STAND_IN_CHECKS)
            out = subprocess.run(["node", "-r", f"{folder}/kuma.js", str(ROOT / "scripts/monitoring-kuma.cjs")],
                                 capture_output=True, text=True, check=True, env={
                                     "PATH": os.environ["PATH"], "KUMA_USER": "me", "KUMA_PASSWORD": "pw", "KUMA_HAS": json.dumps(list(has)),
                                     "MONITORS": str(ROOT / "config/monitoring/monitors.json"), "OFF_SERVICES": ",".join(off)}).stdout
        return set(json.loads(out.splitlines()[-1]))

    def test_soulbeet_and_slskd_are_watched_only_while_music_requests_is_on(self):
        on = self.checks()
        self.assertLessEqual({"Soulbeet", "slskd", "Navidrome"}, on)
        self.assertEqual(on - self.checks(off=["soulbeet", "slskd"]), {"Soulbeet", "slskd"}, "never made")
        self.assertEqual(on - self.checks(has=on, off=["soulbeet", "slskd"]), {"Soulbeet", "slskd"}, "removed when it goes off")

    def test_kuma_shares_a_network_with_both(self):
        def networks(stack, service):
            text = re.search(rf"^  {service}:\n(.*?)(?=^  \S|^\S|\Z)", (ROOT / f"stacks/{stack}/compose.yaml").read_text(), re.S | re.M).group(1)
            listed = re.search(r"^    networks:(?: \[(.*)\]|((?:\n      - .*)+))", text, re.M)
            return set(re.findall(r"[a-z]+", listed.group(1) or listed.group(2)))
        for service in ("soulbeet", "slskd"):
            self.assertTrue(networks("ops", "uptime-kuma") & networks("music-requests", service), service)


class SharedChecksTests(unittest.TestCase):
    """A check watches a service Compose has: Kuma drops it while that service is off and brings it
    back with it. Immich once ran for weeks with its check marked retired by hand."""

    def test_every_check_with_an_address_watches_a_compose_service(self):
        import json
        services = set(re.findall(r"^  ([a-z0-9-]+):$", "".join(
            p.read_text() for p in ROOT.glob("stacks/*/compose.yaml")), re.M))
        checks = json.loads((ROOT / "config/monitoring/monitors.json").read_text())
        hosts = {c["name"]: re.match(r"https?://([^:/]+)", c["url"]).group(1) for c in checks if "url" in c}
        self.assertEqual({name: host for name, host in hosts.items() if host not in services}, {})


if __name__ == "__main__":
    unittest.main()
