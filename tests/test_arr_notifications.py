"""Checks for the *arr connections: Jellyfin refreshes and the phone's ntfy messages."""
import copy
import runpy
import unittest
from pathlib import Path


setup = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/arr-init.py"))
ENV = {"TS_TAILNET": "tail1234.ts.net", "JELLYFIN_API_KEY": "key"}


def schema(implementation, fields):
    events = ["onGrab", "onDownload", "onUpgrade", "onImportComplete", "onSeriesAdd", "onHealthIssue"]
    item = {"implementation": implementation, "fields": [{"name": f, "value": None} for f in fields]}
    for event in events:
        item[event] = False
        item["supports" + event[0].upper() + event[1:]] = True
    return item


class FakeArr:
    name = "sonarr"

    def __init__(self):
        self.saved = []
        self.calls = []

    def get(self, path):
        if path == "notification/schema":
            return [schema("Ntfy", ["serverUrl", "topics", "priority", "clickUrl", "accessToken", "tags"]),
                    schema("MediaBrowser", ["host", "port", "apiKey", "updateLibrary"])]
        return copy.deepcopy(self.saved)

    def from_schema(self, path, implementation, fields, **top):
        return setup["Arr"].from_schema(self, path, implementation, fields, **top)

    def post(self, path, body):
        self.calls.append(("POST", path))
        if path == "notification":
            saved = dict(copy.deepcopy(body), id=len(self.saved) + 1)
            for f in saved["fields"]:
                if f["name"] == "tags" and f["value"] is None:
                    f["value"] = []  # As Sonarr stores it.
            self.saved.append(saved)
        return body

    def delete(self, path):
        self.calls.append(("DELETE", path))
        self.saved = [n for n in self.saved if f"notification/{n['id']}" != path]

    def put(self, path, body):
        self.calls.append(("PUT", path))
        self.saved = [copy.deepcopy(body) if n["id"] == body["id"] else n for n in self.saved]
        return body


class NtfyNotificationTests(unittest.TestCase):
    def test_removes_the_per_import_connection(self):
        arr = FakeArr()
        arr.saved = [{"id": 4, "name": "Phone (ntfy)", "fields": []}, {"id": 5, "name": "Jellyfin", "fields": []}]
        setup["no_import_messages"](arr)
        self.assertEqual(arr.calls, [("DELETE", "notification/4")])
        self.assertEqual([n["name"] for n in arr.saved], ["Jellyfin"])
        setup["no_import_messages"](arr)
        self.assertEqual(len(arr.calls), 1)

    def test_jellyfin_still_tests_before_every_save(self):
        arr = FakeArr()
        setup["jellyfin_notification"](arr, ENV)
        setup["jellyfin_notification"](arr, ENV)
        self.assertEqual(arr.calls, [("POST", "notification/test"), ("POST", "notification"),
                                     ("POST", "notification/test"), ("PUT", "notification/1")])


if __name__ == "__main__":
    unittest.main()
