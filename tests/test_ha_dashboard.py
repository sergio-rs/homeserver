"""Every helper the Home panel (local/homeassistant-dashboards/home.yaml) uses is defined in a package of
local/homeassistant/. A package that was never committed still works on the machine that wrote it, while
the server misses it and the panel points at an entity that doesn't exist."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DASHBOARD = ROOT / "local/homeassistant-dashboards/home.yaml"
PACKAGES = ROOT / "local/homeassistant"
# Domains whose entities come only from YAML (or the UI, which this panel doesn't use), never from a device.
HELPERS = ("input_boolean", "input_button", "input_datetime", "input_number", "input_select", "input_text",
           "counter", "timer", "script")


EXAMPLE = ROOT / "config/homeassistant/robot-vacuum"


def used(dashboard=DASHBOARD):
    """Helper entity ids a panel names as an entity (entity:, entity_id:, or an item of their list)."""
    text = dashboard.read_text()
    domains = "|".join(HELPERS)
    single = re.findall(rf"\bentity(?:_id)?: *((?:{domains})\.[a-z0-9_]+)\s*$", text, re.M)
    listed = re.findall(rf"^\s*- *((?:{domains})\.[a-z0-9_]+)\s*$", text, re.M)
    return set(single + listed)


def defined(packages=PACKAGES):
    """Entity ids the packages define: each two-space key under a top-level helper domain."""
    found = set()
    for path in packages.rglob("*.yaml"):
        for domain, block in re.findall(r"^([a-z_]+):\n((?:(?: .*)?\n)*)", path.read_text() + "\n", re.M):
            if domain in HELPERS:
                found |= {f"{domain}.{key}" for key in re.findall(r"^  ([a-z0-9_]+):", block, re.M)}
    return found


@unittest.skipUnless(DASHBOARD.exists(), "no Home panel in this checkout")
class DashboardHelperTests(unittest.TestCase):
    def test_every_helper_the_panel_uses_is_defined(self):
        uses = used()
        self.assertIn("input_button.fountain_refilled", uses)
        self.assertEqual(sorted(uses - defined()), [])


class ExampleHelperTests(unittest.TestCase):
    def test_the_robot_vacuum_example_defines_every_helper_its_dashboard_uses(self):
        uses = used(EXAMPLE / "robot-vacuum-dashboard.yaml")
        self.assertIn("input_select.vacuum_plan_sunday", uses)
        self.assertEqual(sorted(uses - defined(EXAMPLE)), [])
