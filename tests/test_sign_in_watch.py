"""What scripts/sign-in-watch.py tells the phone, from journal lines of both ways in: Tailscale SSH
(tailscaled's lines) and OpenSSH on port 22, and from the devices in the tailnet. Addresses, accounts
and devices are made up."""
import contextlib
import io
import json
import os
import runpy
import subprocess
import tempfile
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
script = runpy.run_path(str(ROOT / "scripts/sign-in-watch.py"))
journal, check, devices, tailnet, joined = (script[f] for f in ("journal", "check", "devices", "tailnet", "joined"))
topic = script["ntfy"]["payload"]
NOW = 1_800_000_000.0
DEVICES = {"100.64.0.5": "laptop", "100.64.0.9": "old-phone"}


def tailscale(address, account="ana", login="ana@example.com", session="sess-20260101T120000-0a1b2c3d4e"):
    return [f'ssh-session({session}): handling new SSH connection from {login} ({address}) to ssh-user "{account}"',
            f'ssh-session({session}): access granted to {login} as ssh-user "{account}"',
            f"ssh-session({session}): Session complete"]


def openssh(address, account="ana", port=51234):
    return [f"Accepted publickey for {account} from {address} port {port} ssh2: ED25519 SHA256:abc"]


def failed(address, port, account="admin"):
    """What sshd writes for one connection that guessed a wrong account and password."""
    return [f"Invalid user {account} from {address} port {port}",
            f"Failed password for invalid user {account} from {address} port {port} ssh2",
            f"Connection closed by invalid user {account} {address} port {port} [preauth]"]


def run(state, *messages, now=NOW):
    """check() on these journal lines, written a minute before now."""
    return check([(now - 60, m) for m in messages], state, now, DEVICES)


class SignInTests(unittest.TestCase):
    def setUp(self):
        # Installed on a server where the laptop and the PC already sign in.
        alert, self.state = run({}, *tailscale("100.64.0.5"), *openssh("192.0.2.10"), *tailscale("100.64.0.5", "root"),
                                *failed("203.0.113.7", 40000))
        self.assertIsNone(alert)

    def test_the_first_run_learns_what_is_in_the_journal_and_sends_nothing(self):
        alert, _ = run(self.state, *tailscale("100.64.0.5"), *openssh("192.0.2.10"))
        self.assertIsNone(alert)

    def test_a_device_new_on_tailscale_is_told_with_its_name(self):
        alert, state = run(self.state, *tailscale("100.64.0.9"))
        self.assertEqual(alert["title"], "New sign-in to the server")
        self.assertIn("ana from a device that has not signed in before (old-phone, 100.64.0.9), over Tailscale "
                      "with the account ana@example.com.", alert["message"])
        self.assertEqual((alert["priority"], alert["click"]), (4, "https://login.tailscale.com/admin/machines"))
        self.assertIsNone(run(state, *tailscale("100.64.0.9"))[0])

    def test_it_goes_to_the_problems_topic(self):
        alert, _ = run(self.state, *tailscale("100.64.0.9"))
        self.assertEqual(topic(alert, {"NTFY_TOPIC": "home"})["topic"], "home")

    def test_the_same_device_as_another_account_is_new(self):
        alert, _ = run(self.state, *tailscale("100.64.0.5", "backup"))
        self.assertIn("backup from a device that has not signed in before (laptop, 100.64.0.5)", alert["message"])

    def test_a_grant_that_falls_in_the_next_run_is_paired_with_its_connection(self):
        first, second, _ = tailscale("100.64.0.9")
        alert, state = run(self.state, first)
        self.assertIsNone(alert)
        alert, _ = run(state, second)
        self.assertIn("(old-phone, 100.64.0.9)", alert["message"])

    def test_a_connection_tailscale_did_not_grant_is_no_sign_in(self):
        alert, _ = run(self.state, tailscale("100.64.0.9")[0], "ssh-session(sess-x): Session complete")
        self.assertIsNone(alert)

    def test_root_is_told_every_time_and_counted_once_per_run(self):
        alert, _ = run(self.state, *tailscale("100.64.0.5", "root"), *tailscale("100.64.0.5", "root", session="sess-2"))
        self.assertEqual(alert["title"], "Someone signed in to the server as root")
        self.assertEqual(alert["message"].split("\n")[0], "root from laptop, 100.64.0.5, over Tailscale with the account "
                         "ana@example.com, 2 times.")

    def test_a_new_address_on_port_22_is_told(self):
        alert, _ = run(self.state, *openssh("192.0.2.44"))
        self.assertEqual(alert["message"], "ana from an address that has not signed in before (192.0.2.44), "
                         "over SSH (port 22).")
        self.assertNotIn("click", alert)

    def test_several_at_once_are_one_alert_with_a_line_each(self):
        alert, _ = run(self.state, *openssh("192.0.2.44"), *openssh("192.0.2.10", "root"))
        self.assertEqual(alert["title"], "Someone signed in to the server as root")
        self.assertEqual(alert["message"].count("\n- "), 1)


class FailedTests(unittest.TestCase):
    def setUp(self):
        _, self.state = run({})

    def burst(self, state, connections, start=40000, now=NOW):
        return run(state, *(line for port in range(start, start + connections) for line in failed("203.0.113.7", port)), now=now)

    def test_ten_failed_connections_in_an_hour_are_one_line(self):
        alert, _ = self.burst(self.state, 10)
        self.assertEqual((alert["title"], alert["priority"]), ("Failed sign-ins to the server", 3))
        self.assertEqual(alert["message"], "10 failed sign-ins from 203.0.113.7 in the last hour, over SSH (port 22).")

    def test_nine_are_a_person_mistyping(self):
        self.assertIsNone(self.burst(self.state, 9)[0])

    def test_they_add_up_over_runs_within_the_hour_and_not_beyond(self):
        _, state = self.burst(self.state, 6)
        self.assertIsNotNone(self.burst(state, 4, start=50000, now=NOW + 600)[0])
        self.assertIsNone(self.burst(state, 4, start=50000, now=NOW + 2 * 3600)[0])

    def test_an_address_told_about_is_quiet_for_a_day(self):
        _, state = self.burst(self.state, 10)
        self.assertIsNone(self.burst(state, 10, start=50000, now=NOW + 1800)[0])
        _, state = self.burst(state, 10, start=50000, now=NOW + 1800)
        self.assertIsNotNone(self.burst(state, 10, start=60000, now=NOW + 86400 + 1900)[0])


class JournalTests(unittest.TestCase):
    def journalctl(self, code, out="", err=""):
        def run(command, **_):
            self.command = command
            return subprocess.CompletedProcess(command, code, out, err)
        return run

    def test_lines_after_the_cursor_and_the_new_cursor(self):
        out = "\n".join(json.dumps(e) for e in [
            {"__CURSOR": "s=1", "__REALTIME_TIMESTAMP": "1800000000000000", "MESSAGE": openssh("192.0.2.10")[0]},
            {"__CURSOR": "s=2", "__REALTIME_TIMESTAMP": "1800000001500000", "MESSAGE": list(b"caf\xe9")}])
        entries, cursor = journal("s=0", self.journalctl(0, out))
        self.assertEqual(entries, [(1800000000.0, openssh("192.0.2.10")[0]), (1800000001.5, "caf\ufffd")])
        self.assertEqual(cursor, "s=2")
        self.assertIn("--after-cursor=s=0", self.command)

    def test_nothing_new_keeps_the_cursor(self):
        self.assertEqual(journal("s=7", self.journalctl(1)), ([], "s=7"))

    def test_a_failing_journalctl_stops_the_run(self):
        with self.assertRaises(SystemExit):
            journal("s=7", self.journalctl(1, err="Failed to seek to cursor"))


def answers(out, code=0):
    """A `tailscale status --json` that prints out and exits with code."""
    def run(command, **kwargs):
        if code and kwargs.get("check"):
            raise subprocess.CalledProcessError(code, command, out)
        return subprocess.CompletedProcess(command, code, out, "")
    return run


def missing(*_, **__):
    raise FileNotFoundError("tailscale")


def peer(ident, name, os="linux", user=1, tags=None):
    return {"ID": ident, "HostName": name, "DNSName": f"{name}.example.ts.net.", "OS": os, "UserID": user, "Tags": tags}


def status(*peers, state="Running"):
    """The tailnet as `tailscale status --json` shows it on the server, which is account 1's."""
    return {"BackendState": state, "Self": {"ID": "n0", "DNSName": "server.example.ts.net.", "UserID": 1},
            "User": {"1": {"LoginName": "ana@example.com"}, "2": {"LoginName": "friend@example.com"}},
            "Peer": {f"key-{p['ID']}": p for p in peers}}


LAPTOP, PHONE = peer("n1", "laptop", "macOS"), peer("n2", "phone", "android")


class DevicesTests(unittest.TestCase):
    def test_each_address_is_named_by_its_device_in_the_tailnet(self):
        found = {"BackendState": "Running",
                 "Self": {"DNSName": "server.example-tailnet.ts.net.", "TailscaleIPs": ["100.64.0.1", "fd7a::1"]},
                 "Peer": {"k": {"DNSName": "", "HostName": "laptop", "TailscaleIPs": ["100.64.0.5"]}}}
        self.assertEqual(devices(tailnet(answers(json.dumps(found)))),
                         {"100.64.0.1": "server", "fd7a::1": "server", "100.64.0.5": "laptop"})

    def test_without_tailscale_the_address_is_shown_alone(self):
        self.assertEqual(devices(tailnet(missing)), {})

    def test_a_tailscale_that_fails_or_is_not_running_is_not_read(self):
        for run in (missing, answers("", 1), answers("not json"), answers("null"),
                    answers(json.dumps(status(LAPTOP, state="Stopped")))):
            self.assertIsNone(tailnet(run))


class JoinedTests(unittest.TestCase):
    def test_the_first_look_learns_the_devices_and_sends_nothing(self):
        self.assertEqual(joined(status(LAPTOP, PHONE), None), (None, ["n1", "n2"]))

    def test_a_new_device_of_yours_is_told(self):
        alert, known = joined(status(LAPTOP, PHONE), ["n1"])
        self.assertEqual(alert["title"], "A new device joined your Tailscale network")
        self.assertEqual(alert["message"], "phone (android), one of your own devices.\n"
                         "If you don't know a device, remove it from your tailnet: the tap opens the list.")
        self.assertEqual((alert["priority"], alert["click"]), (4, "https://login.tailscale.com/admin/machines"))
        self.assertEqual(topic(alert, {"NTFY_TOPIC": "home"})["topic"], "home")
        self.assertEqual(known, ["n1", "n2"])
        self.assertIsNone(joined(status(LAPTOP, PHONE), known)[0])

    def test_a_new_app_is_told_quietly_with_its_tag(self):
        alert, _ = joined(status(LAPTOP, peer("n3", "jellyfin", tags=["tag:homeserver"])), ["n1"])
        self.assertTrue(alert["message"].startswith("jellyfin (linux), one of the server's apps (tag:homeserver)."))
        self.assertEqual(alert["priority"], 3)

    def test_a_device_of_another_account_names_the_account(self):
        alert, _ = joined(status(LAPTOP, peer("n4", "tablet", "iOS", user=2)), ["n1"])
        self.assertTrue(alert["message"].startswith("tablet (iOS), a device of another account, friend@example.com."))
        self.assertEqual(alert["priority"], 4)

    def test_several_new_devices_are_one_alert(self):
        alert, _ = joined(status(LAPTOP, PHONE, peer("n5", "printer", tags=["tag:office"])), [])
        self.assertEqual(alert["title"], "New devices joined your Tailscale network")
        self.assertEqual(alert["message"].split("\n")[:3], ["- laptop (macOS), one of your own devices.",
                                                            "- phone (android), one of your own devices.",
                                                            "- printer (linux), a tagged device (tag:office)."])
        self.assertEqual(alert["priority"], 4)

    def test_a_removed_device_is_forgotten_and_told_again_when_it_comes_back(self):
        alert, known = joined(status(LAPTOP), ["n1", "n2"])
        self.assertEqual((alert, known), (None, ["n1"]))
        self.assertIn("phone (android)", joined(status(LAPTOP, PHONE), known)[0]["message"])

    def test_an_unread_or_empty_tailnet_keeps_the_devices_it_knows(self):
        self.assertEqual(joined(None, ["n1", "n2"]), (None, ["n1", "n2"]))
        self.assertEqual(joined(status(), ["n1", "n2"]), (None, ["n1", "n2"]))


class MainTests(unittest.TestCase):
    """A whole run, with the journal empty and Tailscale answering what each test says."""
    SSH = {"cursor": "s=1", "known": [["ssh", "ana", "192.0.2.10"]], "pending": {}, "failed": {}, "told": {}}

    def watch(self, state, tailscale, *flags):
        """(what was sent, the state file after the run, what it printed)."""
        folder = self.enterContext(tempfile.TemporaryDirectory())
        path = os.path.join(folder, "state.json")
        if state is not None:
            with open(path, "w") as f:
                json.dump(state, f)
        sent, out = [], io.StringIO()
        with mock.patch.dict(script["main"].__globals__, readable=lambda: True, journal=lambda cursor: ([], cursor),
                             tailnet=lambda: tailscale), \
                mock.patch.dict(script["ntfy"], send=sent.append), mock.patch.dict(os.environ, STATE_DIRECTORY=folder), \
                mock.patch("sys.argv", ["sign-in-watch.py", *flags]), contextlib.redirect_stdout(out):
            script["main"]()
        with open(path) as f:
            return sent, json.load(f), out.getvalue()

    def test_installing_it_sends_nothing(self):
        sent, state, _ = self.watch(None, status(LAPTOP))
        self.assertEqual((sent, state["devices"]), ([], ["n1"]))

    def test_upgrading_learns_the_devices_silently_and_keeps_the_sign_ins(self):
        sent, state, _ = self.watch(self.SSH, status(LAPTOP, PHONE))
        self.assertEqual(sent, [])
        self.assertEqual(state, {**self.SSH, "devices": ["n1", "n2"]})

    def test_a_new_device_is_sent(self):
        sent, state, _ = self.watch({**self.SSH, "devices": ["n1"]}, status(LAPTOP, PHONE))
        self.assertEqual([a["title"] for a in sent], ["A new device joined your Tailscale network"])
        self.assertEqual(state["devices"], ["n1", "n2"])

    def test_a_tailscale_that_does_not_answer_keeps_the_devices_and_sends_nothing(self):
        sent, state, out = self.watch({**self.SSH, "devices": ["n1", "n2"]}, None)
        self.assertEqual((sent, state["devices"]), ([], ["n1", "n2"]))
        self.assertIn("tailnet not read", out)

    def test_dry_run_prints_the_alert_sends_nothing_and_keeps_the_state(self):
        before = {**self.SSH, "devices": ["n1"]}
        sent, state, out = self.watch(before, status(LAPTOP, PHONE), "--dry-run")
        self.assertEqual((sent, state), ([], before))
        self.assertIn("alert: A new device joined your Tailscale network: phone (android)", out)


if __name__ == "__main__":
    unittest.main()
