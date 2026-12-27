"""The indexers in Prowlarr are the person's choice: arr-init adds the ones named in PROWLARR_INDEXERS,
none by itself, and never removes one that is there."""
import contextlib
import copy
import io
import runpy
import unittest
from pathlib import Path
from unittest import mock

setup = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/arr-init.py"))
CATALOGUE = ["Alpha", "Beta", "Cloudy", "Delta"]
TORRENTIO = {"id": 1, "name": "Torrentio", "implementation": "Torznab", "tags": [], "appProfileId": 3}


class FakeProwlarr(setup["Arr"]):
    """Prowlarr as arr-init sees it: its catalogue of indexers, and the ones already added. "Cloudy" sits
    behind a Cloudflare check and fails its test unless it has FlareSolverr's tag."""
    indexers = []

    def __init__(self, name, port, api_version, key):
        self.name, self.base, self.headers = name, "http://prowlarr/api/v1", {}
        self.store = {"indexer": FakeProwlarr.indexers, "appprofile": [{"id": 3, "name": "Standard", "enableRss": True}]}
        self.calls = []
        FakeProwlarr.last = self

    def get(self, path):
        if path == "indexer/schema":
            return [{"name": n, "implementation": "Cardigann", "fields": []} for n in CATALOGUE] + \
                   [{"name": "", "implementation": "Torznab", "fields": []}]
        if path.endswith("/schema"):
            return [{"implementation": i, "fields": []} for i in ("Radarr", "Sonarr", "FlareSolverr")]
        return copy.deepcopy(self.store.get(path, []))

    def post(self, path, body):
        self.calls.append(("POST", path))
        if path == "indexer" and body["name"] == "Cloudy":
            solver = next((t["id"] for t in self.store.get("tag", []) if t["label"] == "flaresolverr"), None)
            if solver not in body["tags"]:
                raise RuntimeError('POST indexer -> 400: [{"errorMessage": "Unable to connect to indexer"}]')
        body = dict(body, id=len(self.store.get(path, [])) + 10)
        self.store.setdefault(path, []).append(body)
        return body

    def put(self, path, body):
        self.calls.append(("PUT", path))
        kind, _, number = path.partition("/")
        self.store[kind][:] = [body if item["id"] == int(number) else item for item in self.store[kind]]
        return body

    def delete(self, path):
        self.calls.append(("DELETE", path))


def run(chosen, indexers=(), services=()):
    """The Prowlarr part of arr-init with PROWLARR_INDEXERS=chosen: (indexers after it, calls, output)."""
    FakeProwlarr.indexers = copy.deepcopy(list(indexers))
    env = {"PROWLARR_API_KEY": "p", "RADARR_API_KEY": "r", "SONARR_API_KEY": "s", "PROWLARR_INDEXERS": chosen}
    out = io.StringIO()
    with mock.patch.dict(setup["prowlarr"].__globals__, Arr=FakeProwlarr, services_on=lambda: set(services)), \
            contextlib.redirect_stdout(out):
        setup["prowlarr"](env)
    arr = FakeProwlarr.last
    return arr.store["indexer"], arr.calls, out.getvalue()


class ProwlarrIndexerTests(unittest.TestCase):
    def test_with_none_named_no_indexer_is_added(self):
        indexers, calls, out = run("")
        self.assertEqual(indexers, [])
        self.assertNotIn(("POST", "indexer"), calls)
        self.assertNotIn("skipped", out, "nothing tried: not even a name Prowlarr's catalogue lacks")

    def test_the_named_ones_are_added_as_prowlarr_spells_them(self):
        indexers, _, out = run("alpha, Beta,,Nowhere")
        added = {i["name"]: i for i in indexers}
        self.assertEqual(sorted(added), ["Alpha", "Beta"])
        self.assertEqual({(i["enable"], i["appProfileId"], tuple(i["tags"])) for i in added.values()}, {(True, 3, ())})
        self.assertIn("'Nowhere' is not in Prowlarr's list of indexers", out)

    def test_an_indexer_already_there_is_never_changed_or_removed(self):
        mine = [{"id": 7, "name": "Alpha", "implementation": "Cardigann", "tags": [5], "priority": 1},
                {"id": 8, "name": "Delta", "implementation": "Cardigann", "tags": [], "priority": 30}]
        indexers, calls, _ = run("Alpha,Beta", mine)
        self.assertEqual(indexers[:2], mine)
        self.assertEqual([i["name"] for i in indexers], ["Alpha", "Delta", "Beta"])
        self.assertFalse([c for c in calls if c[0] == "DELETE" or c == ("PUT", "indexer")])
        again, calls, _ = run("Alpha,Beta", indexers)
        self.assertEqual(again, indexers)
        self.assertNotIn(("POST", "indexer"), calls)

    def test_one_behind_cloudflare_goes_through_flaresolverr_when_it_is_on(self):
        indexers, _, out = run("Cloudy", services={"flaresolverr"})
        cloudy, = [i for i in indexers if i["name"] == "Cloudy"]
        solver, = FakeProwlarr.last.store["tag"]
        self.assertEqual(cloudy["tags"], [solver["id"]])
        self.assertIn("Cloudy added (through FlareSolverr)", out)
        indexers, _, out = run("Cloudy")
        self.assertEqual(indexers, [])
        self.assertIn("Cloudy failed its test, skipped", out)

    def test_torrentio_is_connected_through_the_adapter_only_when_named(self):
        indexers, _, out = run("Alpha")
        self.assertEqual([i["name"] for i in indexers], ["Alpha"])
        indexers, _, out = run("alpha, torrentio")
        self.assertEqual([i["name"] for i in indexers], ["Alpha", "Torrentio"])
        self.assertNotIn("not in Prowlarr's list", out)

    def test_torrentio_is_searched_and_never_asked_for_a_feed(self):
        def feed(indexers):
            profiles = {p["id"]: p for p in FakeProwlarr.last.store["appprofile"]}
            torrentio, = [i for i in indexers if i["name"] == "Torrentio"]
            return profiles[torrentio["appProfileId"]]["enableRss"]
        new, _, _ = run("Torrentio")
        self.assertFalse(feed(new))
        updated, calls, _ = run("Torrentio", [TORRENTIO])  # one added before this
        self.assertFalse(feed(updated))
        self.assertEqual({**updated[0], "appProfileId": 3}, TORRENTIO)
        self.assertNotIn(("POST", "indexer"), calls)
        mine, _, _ = run("Alpha", [TORRENTIO])
        self.assertEqual(mine[0], TORRENTIO, "not named: left as it is")


if __name__ == "__main__":
    unittest.main()
