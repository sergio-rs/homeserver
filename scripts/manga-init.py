#!/usr/bin/env python3
"""Set up Suwayomi (manga) and show the chapters it downloads in Kavita.

It adds the extension stores in MANGA_EXTENSION_REPO to Suwayomi, installs the extensions named in
MANGA_SOURCES, and downloads new chapters of followed series by themselves only when
MANGA_AUTO_DOWNLOAD is true. Kavita (with KAVITA_API_KEY) gets one library, "Manga chapters", on
MANGA_DOWNLOADS_DIR/mangas, once a chapter is there: Kavita refuses to scan an empty folder.

Idempotent: it adds only what is missing.
"""
import json
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import namedtuple
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

LIBRARY = "Manga chapters"
MANGA = 0  # Kavita's library type
MANGA_PROVIDER = 3  # the only metadataProvider Kavita takes for that type: it answers 400 to any other
# A new library's settings when Kavita has none to copy them from.
DEFAULTS = {"folderWatching": True, "includeInDashboard": True, "includeInRecommended": True, "includeInSearch": True,
            "allowScrobbling": False, "allowMetadataMatching": False, "enableMetadata": False,
            "removePrefixForSortName": False, "inheritWebLinksFromFirstChapter": False, "defaultLanguage": "",
            "collapseSeriesRelationships": False, "excludePatterns": []}
FILE_TYPES = [1, 2, 3, 4]

Wanted = namedtuple("Wanted", "stores sources auto_download")


def load_env():
    env = {}
    for line in (ROOT / ".env").read_text().splitlines():
        if line.strip() and not line.lstrip().startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            v = v.strip()  # ./homeserver writes '…' around a value with a space
            env[k.strip()] = v[1:-1] if len(v) > 1 and v[0] == v[-1] == "'" else v.strip('"')
    return env


def wanted(env):
    def listed(key):
        return [v.strip() for v in env.get(key, "").split(",") if v.strip()]
    return Wanted(listed("MANGA_EXTENSION_REPO"), listed("MANGA_SOURCES"),
                  env.get("MANGA_AUTO_DOWNLOAD", "").strip().lower() == "true")


def container_ip(name):
    """The container's address, or "" when it doesn't exist or isn't running."""
    found = subprocess.run(["docker", "inspect", "-f", "{{json .NetworkSettings.Networks}}", name],
                           capture_output=True, text=True)
    networks = json.loads(found.stdout) if found.returncode == 0 else {}    # an app can be on a network of its own too
    return next((n["IPAddress"] for n in (networks.get("proxy", {}), *networks.values()) if n.get("IPAddress")), "")


def request(method, url, body=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={"Accept": "application/json", **(headers or {})})
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=300) as resp:
            return resp.read().decode()
    except urllib.error.HTTPError as e:
        with e:
            said = e.read().decode(errors="replace")[:300]
        # The query string can hold Kavita's API key.
        raise RuntimeError(f"{method} {url.split('?')[0]} -> {e.code}: {said}") from None


def gql(api, query, variables=None):
    answer = json.loads(request("POST", api, {"query": query, "variables": variables or {}}), strict=False)
    if answer.get("errors"):
        raise RuntimeError(f"Suwayomi: {'; '.join(e.get('message', '?') for e in answer['errors'])}")
    return answer["data"]


def wait(what, ask, retry):
    for _ in range(40):
        try:
            return ask()
        except retry:
            time.sleep(3)
    sys.exit(f"{what} did not become ready")


class Kavita:
    def __init__(self, url, key):
        self.url, self.token = url, None
        auth = "/api/Plugin/authenticate?" + urllib.parse.urlencode({"apiKey": key, "pluginName": "manga-init"})
        self.token = wait("Kavita", lambda: self.call("POST", auth), OSError)["token"]

    def call(self, method, path, body=None):
        text = request(method, self.url + path, body, {"Authorization": f"Bearer {self.token}"} if self.token else {})
        try:
            return json.loads(text) if text else None
        except ValueError:
            return text  # Kavita answers some writes with a plain sentence


def to_install(names, extensions):
    """(pkgNames of the named extensions not installed yet, names no extension has)."""
    by_name = {}
    for ext in extensions:
        by_name.setdefault(ext["name"].casefold(), []).append(ext)
    found = [ext for name in names for ext in by_name.get(name.casefold(), [])]
    return list(dict.fromkeys(e["pkgName"] for e in found if not e["isInstalled"])), [n for n in names if n.casefold() not in by_name]


def settings_change(current, auto_download):
    # People read in Kavita or KOReader, so Suwayomi sees every chapter as unread and, with its
    # defaults, its library update would skip every followed series.
    want = {"excludeUnreadChapters": False, "excludeNotStarted": False, "autoDownloadNewChapters": auto_download}
    if auto_download:
        want["excludeEntryWithUnreadChapters"] = False
    return {k: v for k, v in want.items() if current.get(k) != v}


def new_library(libraries, name, folder):
    """The body that creates the library on that folder, or None when a library already shows it or part of it."""
    if any(f.rstrip("/") == folder or f.startswith(folder + "/") for lib in libraries for f in lib["folders"]):
        return None
    template = next((lib for lib in libraries if lib["type"] == MANGA), libraries[0] if libraries else {})
    return {**DEFAULTS, **{k: template[k] for k in DEFAULTS if k in template},
            "id": 0, "name": name, "type": MANGA, "metadataProvider": MANGA_PROVIDER, "folders": [folder],
            "manageCollections": False, "manageReadingLists": False,
            "fileGroupTypes": template.get("libraryFileTypes", FILE_TYPES)}


def suwayomi(api, want):
    """Stores, extensions and settings. Returns the names in MANGA_SOURCES that no extension has."""
    stores = wait("Suwayomi", lambda: gql(api, "{ extensionStores { nodes { indexUrl name } } }"), (RuntimeError, OSError))
    have = {s["indexUrl"] for s in stores["extensionStores"]["nodes"]}
    for url in want.stores:
        if url not in have:
            added = gql(api, "mutation($u:String!){ addExtensionStore(input:{indexUrl:$u}){ extensionStore { indexUrl name } } }",
                        {"u": url})["addExtensionStore"]["extensionStore"]
            print(f"  suwayomi: extension store {added.get('name') or url} added")

    unknown = []
    if want.sources:
        extensions = gql(api, "mutation { fetchExtensions(input:{}) { extensions { pkgName name lang isInstalled } } }")
        extensions = extensions["fetchExtensions"]["extensions"]
        install, unknown = to_install(want.sources, extensions)
        for pkg in install:
            gql(api, "mutation($id:String!){ updateExtension(input:{id:$id, patch:{install:true}}){ extension { pkgName isInstalled } } }",
                {"id": pkg})
            print(f"  suwayomi: {next(e['name'] for e in extensions if e['pkgName'] == pkg)} ({pkg}) installed")

    current = gql(api, "{ userSettings { autoDownloadNewChapters excludeEntryWithUnreadChapters excludeUnreadChapters excludeNotStarted } }")
    change = settings_change(current["userSettings"], want.auto_download)
    if change:
        gql(api, "mutation($s:PartialUserSettingsTypeInput!){ setUserSettings(input:{userSettings:$s}){ userSettings { autoDownloadNewChapters } } }",
            {"s": change})
        if "autoDownloadNewChapters" in change:
            print("  suwayomi: new chapters of followed series " + ("download by themselves" if want.auto_download else "download only when you pick them"))
        if {"excludeUnreadChapters", "excludeNotStarted"} & set(change):
            print("  suwayomi: library updates look for new chapters in every followed series")
    return unknown


def kavita(env):
    key = env.get("KAVITA_API_KEY")
    library = Path(env.get("MEDIA_DRIVE") or "/srv/media") / "library"
    downloads = Path(env.get("MANGA_DOWNLOADS_DIR") or "/srv/media/library/manga-downloads")
    if not key:
        print("  kavita: skipped, without KAVITA_API_KEY (Kavita → Settings → Account → Auth Keys). "
              "Save it with ./homeserver env set KAVITA_API_KEY - and run make manga-init again.")
        return
    if not downloads.is_relative_to(library):
        print(f"  kavita: skipped, MANGA_DOWNLOADS_DIR ({downloads}) is outside {library}, the folder Kavita sees. "
              f"Move it with ./homeserver env set MANGA_DOWNLOADS_DIR {library}/manga-downloads")
        return
    mangas = downloads / "mangas"
    if not any(p.is_file() for p in mangas.rglob("*")):
        print("  kavita: no chapter downloaded yet. After your first one, run make manga-init again "
              f"and Kavita shows them under {LIBRARY}.")
        return
    api = Kavita(f"http://{container_ip('kavita')}:5000", key)
    body = new_library(api.call("GET", "/api/Library/libraries"), LIBRARY, f"/library/{mangas.relative_to(library).as_posix()}")
    if body is None:
        return
    api.call("POST", "/api/Library/create", body)
    made = next(lib for lib in api.call("GET", "/api/Library/libraries") if lib["name"] == LIBRARY)
    api.call("POST", f"/api/Library/scan?libraryId={made['id']}")
    print(f"  kavita: library {LIBRARY} created, with the chapters Suwayomi downloads")


def main():
    env = load_env()
    want = wanted(env)
    ip = container_ip("suwayomi")
    if not ip:
        print("Manga: Suwayomi is off, nothing to set up.")
        return
    if not want.stores and not want.sources:
        print("Manga: no extension store or source chosen, so Suwayomi is left as it is. Choose them with "
              "./homeserver env set MANGA_EXTENSION_REPO <address> and ./homeserver env set MANGA_SOURCES <names>, "
              "then run make manga-init again.")
        return
    unknown = suwayomi(f"http://{ip}:4567/api/graphql", want)
    kavita(env)
    if unknown:
        sys.exit(f"Manga: no extension called {', '.join(unknown)}. Check the names the store lists and fix "
                 "them with ./homeserver env set MANGA_SOURCES <names>")
    print("Manga: configured.")


if __name__ == "__main__":
    main()
