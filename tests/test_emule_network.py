"""aMule takes connections from the internet, so it sits on a network of its own, away from the apps
that have no login."""
import re
import unittest
from pathlib import Path

COMPOSE = (Path(__file__).resolve().parent.parent / "stacks/automation/compose.yaml").read_text()
SERVICES = COMPOSE.split("\nservices:\n", 1)[1].split("\nnetworks:\n", 1)[0]
BLOCKS = {re.match(r"([a-z0-9-]+):", block).group(1): block for block in re.split(r"\n  (?=[a-z0-9-]+:\n)", SERVICES.lstrip(" "))}


def networks(block):
    """The networks a service names itself; None when it only has the shared anchor's (proxy)."""
    inline = re.search(r"^    networks: \[(.*)\]$", block, re.M)
    if inline:
        return [n.strip() for n in inline.group(1).split(",")]
    listed = re.search(r"^    networks:\n((?:      - .*\n)+)", block, re.M)
    return re.findall(r"- (\S+)", listed.group(1)) if listed else None


class EmuleNetworkTests(unittest.TestCase):
    def test_amule_is_only_on_its_own_network(self):
        self.assertIn("4662:4662/tcp", BLOCKS["amule"], "the service that publishes the P2P ports")
        self.assertEqual(networks(BLOCKS["amule"]), ["emule"])

    def test_no_other_service_joins_it(self):
        self.assertGreater(len(BLOCKS), 10)
        self.assertEqual([name for name, block in BLOCKS.items() if "emule" in (networks(block) or [])], ["amule"])

    def test_the_network_is_declared_and_is_not_the_shared_one(self):
        declared = COMPOSE.split("\nnetworks:\n", 1)[1]
        self.assertRegex(declared, r"(?m)^  emule:\n")
        self.assertNotRegex(declared, r"(?m)^  emule:\n(    .*\n)*    external: true")


if __name__ == "__main__":
    unittest.main()
