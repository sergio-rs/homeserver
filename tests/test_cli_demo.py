"""scripts/cli-demo.sh in a terminal of its own: the demo asks what a first install asks."""
import os
import pty
import re
import select
import subprocess
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


@unittest.skipIf(subprocess.run(["git", "-C", str(ROOT), "ls-files", "--error-unmatch", "homeserver"], capture_output=True).returncode,
                 "the demo copies the files git knows, and this folder is no checkout")
class DemoTests(unittest.TestCase):
    def test_the_demo_asks_for_the_data_folder_and_enter_keeps_it_in_the_sandbox(self):
        home_before = (Path.home() / "homeserver-data").exists()
        pid, fd = pty.fork()
        if pid == 0:
            os.environ.update(TERM="xterm", COLUMNS="200", LINES="50")
            os.environ.pop("CI", None)  # with it the CLI asks nothing
            os.execv(str(ROOT / "scripts/cli-demo.sh"), ["cli-demo.sh", "init", "--preset", "jellyfin", "--no-setup"])
        seen, deadline, idle = b"", time.time() + 60, time.time()
        while time.time() < deadline:
            if select.select([fd], [], [], 0.2)[0]:
                try:
                    data = os.read(fd, 65536)
                except OSError:  # the demo ended and closed the terminal
                    break
                seen, idle = seen + data, time.time()
            elif time.time() - idle > 0.5:  # it waits for an answer: Enter, as someone trying it out
                os.write(fd, b"\r")
                idle = time.time()
        else:
            os.kill(pid, 9)
        code = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
        text = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", seen.decode(errors="replace"))
        self.assertIn("Where should the server keep its data and your films?", text)
        offered = re.search(r"Enter takes (\S+?)\.\s", text)
        self.assertRegex(offered[1], r"/homeserver-demo\.\w+/data$", "Enter must change nothing outside the throwaway folder")
        self.assertIn("Your Tailscale network name", text, "and the questions after it")
        self.assertEqual(code, 0, text[-2000:])
        self.assertFalse(Path(offered[1]).exists(), "the sandbox is deleted at the end")
        self.assertEqual((Path.home() / "homeserver-data").exists(), home_before)


if __name__ == "__main__":
    unittest.main()
