"""The Docker API proxy TSDProxy and Beszel read (127.0.0.1:2375) shows every container's environment: the firewall
file bootstrap-host.sh writes lets only root, the owner and PUID connect, and doctor says when it's missing. The same
file keeps containers from the apps' tailnet pages."""
import os
import pwd
import re
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
hs = runpy.run_path(str(ROOT / "homeserver"))
BOOTSTRAP = (ROOT / "scripts/bootstrap-host.sh").read_text()
# The lines of bootstrap-host.sh that write the firewall file, from PUID's read to the last heredoc.
WRITER = re.search(r"^puid=.*?^EOF2\n.*?^EOF2\n", BOOTSTRAP, re.S | re.M).group(0)
NFT = shutil.which("nft") or shutil.which("nft", path="/usr/sbin:/sbin")

# Run as the one user of a fresh network namespace, with the rights to load rules there: ports 2375
# and 2376 answer on loopback and on a second address, and the user tries each.
PROBE = r"""
set -e
ip link set lo up
ip addr add 10.99.0.1/32 dev lo
"$NFT" -f "$RULES"
python3 -c '
import http.server, sys, threading
for port in (2375, 2376):
    server = http.server.ThreadingHTTPServer(("0.0.0.0", port), http.server.BaseHTTPRequestHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
print("up", flush=True)
sys.stdin.read()' < /dev/zero > up &
until [ -s up ]; do sleep 0.1; done
for target in 127.0.0.1:2375 10.99.0.1:2375 127.0.0.1:2376; do
  if python3 -c 'import socket, sys
host, port = sys.argv[1].split(":"); socket.create_connection((host, int(port)), 3)' "$target" 2>/dev/null
  then echo "$target open"; else echo "$target refused"; fi
done
kill %1
"""


# A server with three neighbours, each a network namespace: a container behind a bridge, a tailnet device behind
# tailscale0 and the internet behind eth0. As on the real one, what a container sends out leaves with the server's
# address, and port 22000 is published. "beyond" is an internet address that the tailnet device answers for: what the
# server reaches through an exit node. Prints each connection of $TRY that gets through, over IPv4 and IPv6.
ROUTES = r"""
import os, subprocess, sys, threading, time
HOST = os.getpid()
NEAR = {"container": ("br-apps", "10.99.1.", "fd99:1::"), "internet": ("eth0", "10.99.3.", "fd99:3::"),
        "tailnet": ("tailscale0", "100.127.2.", "fd7a:115c:a1e0:ab12::")}
BEYOND = ("203.0.113.2", "2001:db8::2")
LISTEN = '''
import socket, sys, threading
def serve(port):
    s = socket.create_server(("::", port), family=socket.AF_INET6, dualstack_ipv6=True)
    print("up", flush=True)
    while True: s.accept()[0].close()
for port in sys.argv[1:]: threading.Thread(target=serve, args=(int(port),), daemon=True).start()
sys.stdin.read()'''
CONNECT = "import socket, sys; socket.create_connection((sys.argv[1], int(sys.argv[2])), 3)"
DOCKER = '''table inet docker {
  chain out { type nat hook postrouting priority srcnat; iifname "br-apps" oifname != "br-apps" masquerade; }
  chain in {
    type nat hook prerouting priority dstnat;
    iifname "tailscale0" tcp dport 22000 dnat ip to 10.99.1.2
    iifname "tailscale0" tcp dport 22000 dnat ip6 to fd99:1::2
  }
}'''
pids, started, through = {"server": HOST}, [], []
def run(pid, *command, **kwargs):
    return subprocess.run([*(["nsenter", f"--net=/proc/{pid}/ns/net"] if pid != HOST else []), *command], **kwargs)
def address(name, end, v6):
    return NEAR[name][2 if v6 else 1] + str(end)
def attempt(source, target, port, v6):
    to = BEYOND[v6] if target == "beyond" else address(source, 1, v6) if target == "server" else address(target, 2, v6)
    if run(pids[source], sys.executable, "-c", CONNECT, to, port, capture_output=True).returncode == 0:
        through.append(f"{source} {target} {port} IPv{6 if v6 else 4}")
try:
    run(HOST, "ip", "link", "set", "lo", "up", check=True)
    for name, (nic, *_) in NEAR.items():
        p = subprocess.Popen(["unshare", "--net", "sleep", "60"])
        started.append(p)
        pids[name] = p.pid
        while os.readlink(f"/proc/{p.pid}/ns/net") == os.readlink("/proc/self/ns/net"): time.sleep(0.01)
        run(HOST, "ip", "link", "add", nic, "type", "veth", "peer", "name", "eth0", "netns", str(p.pid), check=True)
        for pid, dev, end in ((HOST, nic, 1), (p.pid, "eth0", 2)):
            run(pid, "ip", "addr", "add", address(name, end, False) + "/24", "dev", dev, check=True)
            run(pid, "ip", "addr", "add", address(name, end, True) + "/64", "dev", dev, "nodad", check=True)
            run(pid, "ip", "link", "set", dev, "up", check=True)
        for v6 in (False, True):
            run(p.pid, "ip", "-6" if v6 else "-4", "route", "add", "default", "via", address(name, 1, v6), check=True)
    for v6, to in enumerate(BEYOND):
        run(pids["tailnet"], "ip", "addr", "add", to, "dev", "eth0", *(["nodad"] if v6 else []), check=True)
        run(HOST, "ip", "route", "add", to, "via", address("tailnet", 2, v6), check=True)
    for path in ("ipv4/ip_forward", "ipv6/conf/all/forwarding"):
        with open(f"/proc/sys/net/{path}", "w") as f: f.write("1")
    run(HOST, os.environ["NFT"], "-f", "-", text=True, input=DOCKER, check=True)
    run(HOST, os.environ["NFT"], "-f", os.environ["RULES"], check=True)
    for pid in pids.values():
        ports = ["443", "8000", "22000"] if pid != HOST else ["443"]  # the published port answers in the container alone
        enter = ["nsenter", f"--net=/proc/{pid}/ns/net"] if pid != HOST else []
        p = subprocess.Popen([*enter, sys.executable, "-c", LISTEN, *ports], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        started.append(p)
        for _ in ports: p.stdout.readline()
    tries = [threading.Thread(target=attempt, args=(*line.split(), v6)) for line in os.environ["TRY"].splitlines() for v6 in (False, True)]
    for t in tries: t.start()
    for t in tries: t.join()
finally:
    for p in started: p.kill()
print(*sorted(through), sep="\n")
"""


def firewall_file(folder, owner_uid, puid=None):
    """What bootstrap-host.sh writes to /etc/homeserver-firewall.nft for this owner and .env."""
    repo = Path(folder) / "repo"
    repo.mkdir(exist_ok=True)
    (repo / ".env").write_text("" if puid is None else f"TZ=UTC\nPUID={puid}\n")
    rules = Path(folder) / "homeserver-firewall.nft"
    script = "id() { echo \"$OWNER_UID\"; }\n" + re.search(r"^env_value\(\) .*\n", BOOTSTRAP, re.M).group(0) + WRITER.replace("/etc/homeserver-firewall.nft", str(rules))
    subprocess.run(["bash", "-euc", script], check=True, env={**os.environ, "OWNER_UID": str(owner_uid), "repo": str(repo), "user": "owner"})
    return rules


class RulesFileTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)

    def users(self, **kwargs):
        return re.search(r"^define docker_api_users = \{ (.*) \}$", firewall_file(self.dir.name, **kwargs).read_text(), re.M).group(1)

    def test_root_and_the_owner_may_connect(self):
        self.assertEqual(self.users(owner_uid=1000), "0, 1000")
        self.assertEqual(self.users(owner_uid=1000, puid="1000"), "0, 1000")

    def test_puid_may_connect_when_it_is_another_user(self):
        self.assertEqual(self.users(owner_uid=1000, puid='"1500"'), "0, 1000, 1500")

    def test_what_bootstrap_and_the_docs_say_names_every_user_the_rule_lets_in(self):
        said = re.search(r'^echo "Port 8080 now.*\n', BOOTSTRAP, re.M).group(0)
        for puid, end in (("", "only root and you reach the Docker API proxy."),
                          ("1500", "only root and you and user 1500 (PUID, the apps) reach the Docker API proxy.")):
            out = subprocess.run(["bash", "-euc", said], env={**os.environ, "user": "you", "puid": puid}, capture_output=True, text=True).stdout
            self.assertTrue(out.strip().endswith(end), out)
        text = " ".join((ROOT / "SECURITY.md").read_text().split())
        self.assertIn("Docker's read-only API (127.0.0.1:2375) to root, you and the apps' user (`PUID`", text)

    def test_the_rules_load_before_the_network_watch_that_looks_for_them(self):
        # Its timer already runs on a server that is set up: with the new watch and the old rules it would alert.
        self.assertLess(BOOTSTRAP.rindex("\nsystemctl restart homeserver-firewall.service\n"), BOOTSTRAP.index("> /usr/local/sbin/homeserver-netwatch"))

    def test_a_puid_that_is_no_number_stays_out_of_the_rules(self):
        self.assertEqual(self.users(owner_uid=1000, puid="1 } accept; #"), "0, 1000")

    def test_the_rule_refuses_every_other_user_on_the_port(self):
        rules = firewall_file(self.dir.name, owner_uid=1000).read_text()
        self.assertRegex(rules, r"chain output \{\n    type filter hook output priority filter; policy accept;\n"
                                r"    tcp dport 2375 meta skuid != \$docker_api_users reject with tcp reset\n  \}")


def namespace(uid, *command, **kwargs):
    return subprocess.run(["unshare", "--user", f"--map-user={uid}", "--keep-caps", "--net", *command],
                          capture_output=True, text=True, **kwargs)


@unittest.skipUnless(NFT and namespace(1, NFT, "add", "table", "inet", "probe").returncode == 0,
                     "needs nft, a user namespace and a kernel with inet tables")
class LoadedRulesTests(unittest.TestCase):
    """The rules as the kernel applies them, in a network namespace of this user's own."""

    def probe(self, uid, owner_uid):
        with tempfile.TemporaryDirectory() as folder:
            rules = firewall_file(folder, owner_uid)
            r = namespace(uid, "bash", "-c", PROBE, cwd=folder, env={**os.environ, "NFT": NFT, "RULES": str(rules)}, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.split()

    def test_another_user_is_refused_on_the_port_and_only_there(self):
        self.assertEqual(self.probe(uid=1001, owner_uid=1000), [
            "127.0.0.1:2375", "refused", "10.99.0.1:2375", "refused", "127.0.0.1:2376", "open"])

    def test_host_check_knows_the_rules_as_nft_lists_them(self):
        check = (ROOT / "scripts/host-check.sh").read_text()
        block = check[check.index("# The rules the kernel holds"):check.index("# sshd uses the first value")]
        script = 'nft() { "$NFT" "$@"; }; ok() { echo ok; }; warn() { echo "warn $*"; }; id() { echo 0; }\n"$NFT" -f "$RULES"\n' + block
        with tempfile.TemporaryDirectory() as folder:
            r = namespace(0, "bash", "-c", script, env={**os.environ, "NFT": NFT, "RULES": str(firewall_file(folder, 1000))})
        self.assertEqual((r.stdout, r.stderr), ("ok\n" * 4, ""))

    def test_the_network_watch_knows_the_rules_as_nft_lists_them_and_an_empty_table(self):
        loaded = re.search(r"^loaded\(\) \{\n.*?^\}\n", BOOTSTRAP, re.S | re.M).group(0)
        script = ('nft() { "$NFT" "$@"; }\n' + loaded + 'said() { loaded && echo loaded || echo missing; }\nsaid\nnft -f "$RULES"\nsaid\n'
                  "nft flush table inet homeserver\nsaid\n")
        with tempfile.TemporaryDirectory() as folder:
            r = namespace(0, "sh", "-c", script, env={**os.environ, "NFT": NFT, "RULES": str(firewall_file(folder, 1000))})
        self.assertEqual((r.stdout.split(), r.stderr), (["missing", "loaded", "missing"], ""))

    def connections(self, *tries, change=lambda rules: rules):
        """Those of "<from> <to> <port>" that get through, each with its IP version."""
        with tempfile.TemporaryDirectory() as folder:
            rules = firewall_file(folder, 1000)
            rules.write_text(change(rules.read_text()))
            r = namespace(0, sys.executable, "-c", ROUTES, timeout=60,
                          env={**os.environ, "NFT": NFT, "RULES": str(rules), "TRY": "\n".join(tries)})
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        return r.stdout.split("\n")[:-1]

    def test_a_container_does_not_open_a_tailnet_page_and_all_else_still_connects(self):
        page = "container tailnet 443"
        rest = ["container tailnet 8000",  # the offsite copy
                "container internet 443", "container beyond 443",  # directly, and through an exit node
                "server tailnet 443", "server container 443",
                "tailnet server 443", "tailnet server 22000",  # TSDProxy, and a published port
                "tailnet internet 443"]  # the server as an exit node
        both = lambda *tries: sorted(f"{t} IPv{v}" for t in tries for v in (4, 6))
        self.assertEqual(self.connections(page, *rest), both(*rest))
        without = lambda rules: re.sub(r'    oifname "tailscale0" .*\n', "", rules)
        self.assertEqual(self.connections(page, change=without), both(page))

    def test_the_owner_and_root_connect(self):
        for uid in (1000, 0):
            with self.subTest(uid=uid):
                self.assertEqual(self.probe(uid=uid, owner_uid=1000), [
                    "127.0.0.1:2375", "open", "10.99.0.1:2375", "open", "127.0.0.1:2376", "open"])


def own_rules(folder, puid=None, nft="#!/bin/sh\n"):
    """What scripts/docker-api-firewall.sh writes for this user and .env, as root in a user namespace
    and with an nft that loads nothing. Returns (the run, the rules file)."""
    repo = Path(folder) / "repo"
    for path in ("scripts/docker-api-firewall.sh", "config/firewall/docker-api.nft"):
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / path, repo / path)
    (repo / ".env").write_text("" if puid is None else f"PUID={puid}\n")
    (Path(folder) / "bin").mkdir(exist_ok=True)
    (Path(folder) / "bin/nft").write_text(nft)
    (Path(folder) / "bin/nft").chmod(0o755)
    rules = Path(folder) / "homeserver-docker-api.nft"
    env = {**os.environ, "PATH": f"{folder}/bin:{os.environ['PATH']}", "SUDO_USER": pwd.getpwuid(os.getuid()).pw_name,
           "HOMESERVER_DOCKER_API_RULES": str(rules)}
    ran = subprocess.run(["unshare", "--user", "--map-root-user", str(repo / "scripts/docker-api-firewall.sh")],
                         capture_output=True, text=True, env=env)
    return ran, rules


class OwnScriptTests(unittest.TestCase):
    """scripts/docker-api-firewall.sh: the same rule for a system bootstrap-host.sh isn't made for."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)

    def test_it_refuses_to_run_without_sudo(self):
        ran = subprocess.run([str(ROOT / "scripts/docker-api-firewall.sh")], capture_output=True, text=True)
        self.assertEqual((ran.returncode, ran.stderr), (2, "Run it with sudo: sudo scripts/docker-api-firewall.sh\n"))

    def test_the_shipped_rule_refuses_every_other_user_on_the_port(self):
        self.assertRegex((ROOT / "config/firewall/docker-api.nft").read_text(),
                         r"chain output \{\n    type filter hook output priority filter; policy accept;\n"
                         r"    tcp dport 2375 meta skuid != \$docker_api_users reject with tcp reset\n  \}")

    @unittest.skipUnless(subprocess.run(["unshare", "--user", "--map-root-user", "true"], capture_output=True).returncode == 0,
                         "needs a user namespace")
    def test_it_writes_the_rule_for_root_you_and_the_apps_user_and_doctor_is_quiet(self):
        me = os.getuid()
        ran, rules = own_rules(self.dir.name)
        self.assertEqual(ran.returncode, 0, ran.stderr)
        self.assertIn(f"define docker_api_users = {{ 0, {me} }}\n", rules.read_text())
        self.assertIn("the rule lasts until the next boot", ran.stdout, "a rules file elsewhere installs no systemd unit")
        self.assertEqual(hs["docker_api_problems"](Path(self.dir.name) / "missing.nft", rules, active=lambda unit: True), [])
        _, rules = own_rules(self.dir.name, puid=me + 500)
        self.assertIn(f"define docker_api_users = {{ 0, {me}, {me + 500} }}\n", rules.read_text())
        _, rules = own_rules(self.dir.name, puid="1 } accept; #")
        self.assertIn(f"define docker_api_users = {{ 0, {me} }}\n", rules.read_text())

    @unittest.skipUnless(Path("/run/systemd/system").is_dir() and subprocess.run(
        ["unshare", "--user", "--map-root-user", "--mount", "true"], capture_output=True).returncode == 0,
                         "needs systemd and a user namespace with its own mounts")
    def test_where_systemd_runs_its_unit_is_active_as_soon_as_the_script_ends(self):
        folder = Path(self.dir.name)
        own_rules(folder)  # makes the copy of the repo and the nft that loads nothing
        etc = folder / "etc"  # stands in for /etc, which the script writes to
        (etc / "systemd/system").mkdir(parents=True)
        for name in ("passwd", "group", "nsswitch.conf"):
            shutil.copy(f"/etc/{name}", etc / name)
        (folder / "bin/systemctl").write_text('#!/bin/sh\necho "$*" >> "$UNITS"\n')
        (folder / "bin/systemctl").chmod(0o755)
        ran = subprocess.run(["unshare", "--user", "--map-root-user", "--mount", "sh", "-c", 'mount --bind "$0" /etc && exec "$1"',
                              str(etc), str(folder / "repo/scripts/docker-api-firewall.sh")], capture_output=True, text=True,
                             env={**os.environ, "PATH": f"{folder}/bin:{os.environ['PATH']}", "UNITS": str(folder / "units"),
                                  "SUDO_USER": pwd.getpwuid(os.getuid()).pw_name})
        self.assertEqual(ran.returncode, 0, ran.stderr)
        self.assertTrue((etc / "systemd/system/homeserver-docker-api.service").is_file())
        self.assertIn("restart homeserver-docker-api.service", (folder / "units").read_text().splitlines())

    @unittest.skipUnless(subprocess.run(["unshare", "--user", "--map-root-user", "true"], capture_output=True).returncode == 0,
                         "needs a user namespace")
    def test_a_rule_that_does_not_load_fails_the_script(self):
        ran, _ = own_rules(self.dir.name, nft="#!/bin/sh\necho 'Error: Could not process rule' >&2\nexit 1\n")
        self.assertEqual(ran.returncode, 1)
        self.assertNotIn("reach the Docker API", ran.stdout)


@unittest.skipUnless(NFT and namespace(1, NFT, "add", "table", "ip", "probe").returncode == 0,
                     "needs nft, a user namespace and a kernel with nftables")
class OwnLoadedRulesTests(unittest.TestCase):
    """The script's rules as the kernel applies them, in a network namespace of this user's own."""

    def probe(self, uid):
        with tempfile.TemporaryDirectory() as folder:
            ran, rules = own_rules(folder)
            self.assertEqual(ran.returncode, 0, ran.stderr)
            r = namespace(uid, "bash", "-c", PROBE, cwd=folder, env={**os.environ, "NFT": NFT, "RULES": str(rules)}, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.split()

    def test_another_user_is_refused_on_the_port_and_only_there(self):
        self.assertEqual(self.probe(os.getuid() + 1), ["127.0.0.1:2375", "refused", "10.99.0.1:2375", "refused", "127.0.0.1:2376", "open"])

    def test_you_and_root_connect(self):
        for uid in (os.getuid(), 0):
            with self.subTest(uid=uid):
                self.assertEqual(self.probe(uid), ["127.0.0.1:2375", "open", "10.99.0.1:2375", "open", "127.0.0.1:2376", "open"])


class DoctorTests(unittest.TestCase):
    def test_doctor_warns_without_the_rule_and_is_quiet_with_it(self):
        with tempfile.TemporaryDirectory() as folder:
            missing = Path(folder) / "missing.nft"
            (level, message, fix), = hs["docker_api_problems"](missing, missing, nft="/usr/sbin/nft")
            self.assertEqual(level, "warn")
            self.assertIn("port 2375", message)
            self.assertEqual(fix, "sudo scripts/docker-api-firewall.sh")
            self.assertTrue(os.access(ROOT / "scripts/docker-api-firewall.sh", os.X_OK))
            old = Path(folder) / "old.nft"
            old.write_text('table inet homeserver {\n  chain input {\n    tcp dport 8080 iifname != "lo" drop\n  }\n}\n')
            self.assertEqual(len(hs["docker_api_problems"](old, missing, active=lambda unit: True)), 1)
            self.assertEqual(hs["docker_api_problems"](firewall_file(folder, owner_uid=1000), missing, active=lambda unit: True), [])

    def test_a_rule_in_the_file_that_did_not_load_is_still_a_warning(self):
        with tempfile.TemporaryDirectory() as folder:
            missing, rules = Path(folder) / "missing.nft", firewall_file(folder, owner_uid=1000)
            (level, message, fix), = hs["docker_api_problems"](rules, missing, nft="/usr/sbin/nft", active=lambda unit: False)
            self.assertEqual(level, "warn")
            self.assertIn("isn't loaded", message)
            self.assertIn("sudo systemctl restart homeserver-firewall", fix)
            (_, message, fix), = hs["docker_api_problems"](missing, rules, nft="/usr/sbin/nft", active=lambda unit: False)
            self.assertIn("isn't loaded", message)
            self.assertEqual(fix, "sudo scripts/docker-api-firewall.sh")
            only = {"homeserver-docker-api.service"}  # one of the two files loaded is enough
            self.assertEqual(hs["docker_api_problems"](rules, rules, nft="/usr/sbin/nft", active=only.__contains__), [])

    def test_where_no_unit_can_say_it_is_a_tip_that_only_root_can_look(self):
        with tempfile.TemporaryDirectory() as folder:
            missing, rules = Path(folder) / "missing.nft", firewall_file(folder, owner_uid=1000)
            (level, message, fix), = hs["docker_api_problems"](missing, rules, nft="/usr/sbin/nft", active=lambda unit: None)
        self.assertEqual(level, "info")
        self.assertIn("only root can look", message)
        self.assertIn("sudo nft list ruleset", fix)

    def test_the_unit_is_asked_of_systemd(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, PATH=folder):
            self.assertIsNone(hs["unit_active"]("a.service"), "no systemd here")
            systemctl = Path(folder) / "systemctl"
            states = {  # what systemctl show prints for each: LoadState, ActiveState, UnitFileState, when it last left inactive
                "loaded-the-rules": ("loaded", "active", "enabled", 12345), "failed": ("loaded", "failed", "enabled", 12345),
                "stopped": ("loaded", "inactive", "enabled", 12345), "turned-off": ("loaded", "inactive", "disabled", 0),
                "absent": ("not-found", "inactive", "", 0), "for-the-next-boot": ("loaded", "inactive", "enabled", 0)}
            systemctl.write_text('#!/bin/sh\n[ "$1" = show ] || exit 1\ncase "$*" in\n' + "".join(
                f'*" {unit}.service") printf "LoadState=%s\\nActiveState=%s\\nUnitFileState=%s\\nInactiveExitTimestampMonotonic=%s\\n" '
                f'"{load}" "{active}" "{file}" "{left}" ;;\n' for unit, (load, active, file, left) in states.items())
                + '*) echo "System has not been booted with systemd as init system" >&2; exit 1 ;; esac\n')
            systemctl.chmod(0o755)
            self.assertEqual({unit: hs["unit_active"](f"{unit}.service") for unit in [*states, "not-booted-with-systemd"]}, {
                "loaded-the-rules": True, "failed": False, "stopped": False, "turned-off": False,
                "absent": None, "for-the-next-boot": None, "not-booted-with-systemd": None})

    def test_without_nftables_it_is_a_tip_that_says_so(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(shutil, "which", lambda *a, **k: None):
            missing = Path(folder) / "missing.nft"
            (level, message, fix), = hs["docker_api_problems"](missing, missing)
        self.assertEqual(level, "info")
        self.assertIn("needs nftables, which this system doesn't have", message)
        self.assertIn("sudo scripts/docker-api-firewall.sh", fix)


class ReadOnlyApiTests(unittest.TestCase):
    """TSDProxy runs on the host network with every tailnet address behind it: it reads Docker through
    the proxy, which only answers GETs on loopback, and never holds the socket itself."""

    def setUp(self):
        core = (ROOT / "stacks/core/compose.yaml").read_text()
        self.blocks = {re.match(r"\s*([a-z0-9-]+):", block).group(1): block
                       for block in re.split(r"\n  (?=[a-z0-9-]+:\n)", core.split("\nservices:\n", 1)[1])}

    def test_tsdproxy_has_no_docker_socket_and_reads_the_proxy(self):
        self.assertNotIn("docker.sock", re.sub(r"(?m)^\s*#.*\n", "", self.blocks["tsdproxy"]))
        self.assertIn("depends_on: [monitoring-docker-proxy]", self.blocks["tsdproxy"])
        self.assertIn("host: tcp://127.0.0.1:2375", (ROOT / "config/tsdproxy/tsdproxy.yaml").read_text())

    def test_the_proxy_is_read_only_on_loopback_with_what_tsdproxy_needs(self):
        proxy = self.blocks["monitoring-docker-proxy"]
        for line in ('POST: "0"', 'CONTAINERS: "1"', 'EVENTS: "1"', 'NETWORKS: "1"', "- 127.0.0.1:2375:2375"):
            self.assertIn(line, proxy)
        self.assertEqual(re.findall(r"^      - .*:2375$", proxy, re.M), ["      - 127.0.0.1:2375:2375"])
        # Without a long server timeout the proxy cuts TSDProxy's silent event stream every 10 minutes.
        self.assertGreaterEqual(int(re.search(r'TIMEOUT_SERVER: "(\d+)"', proxy).group(1)), 2880)


if __name__ == "__main__":
    unittest.main()
