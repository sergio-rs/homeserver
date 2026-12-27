#!/usr/bin/env python3
"""Put a book or a manga volume on the Kindle's or the Kobo's reading list in Kavita.

    scripts/reader.py send kindle|kobo SERIES... VOLUME

    scripts/reader.py send kobo frieren 3
    scripts/reader.py send kindle jojos 12

It adds that volume to the Kavita reading list named "Kindle" or "Kobo" (made the first time). On
the reader: KOReader → OPDS → Kavita → Reading Lists → Kobo, and download it from there
(docs/runbook.md, "Books & manga").

SERIES is matched loosely against the series' names and folder names: case, accents, apostrophes
(JoJo’s, JoJo's, jojos) and small typos (Shinitori, shinotori) don't matter. VOLUME is the number of a
volume, or of a chapter when the series has none: Kavita reads "Serie - Tomo 03" as chapter 3, and
Suwayomi's downloads are chapters.

It reaches Kavita at KAVITA_URL, or http://KAVITA_LAN_IP:5000, with KAVITA_API_KEY (a user's
Auth Key: Kavita → Settings → Account), from the environment or .env.

Not done here, on purpose: converting a colour volume for the Kobo with Kindle Comic Converter (the
KoCC profile, CBZ out). KOReader opens the originals as they are.
"""
import argparse
import difflib
import json
import os
import re
import sys
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = ROOT / ".env"
LISTS = {"kindle": "Kindle", "kobo": "Kobo"}
# Kavita's number for the volume that holds the chapters of a series without volumes, and for specials.
LOOSE_LEAF, SPECIALS = -100000, 100000
# How close a name must be to count, and how far ahead of the next series the best one must be.
CLOSE_ENOUGH, CLEAR_LEAD = 0.75, 0.05


def load_env():
    env = {}
    if not ENV_FILE.exists():
        return env
    for line in ENV_FILE.read_text().splitlines():
        if line.strip() and not line.lstrip().startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            v = v.strip()  # ./homeserver writes '…' around a value with a space
            env[k.strip()] = v[1:-1] if len(v) > 1 and v[0] == v[-1] == "'" else v.strip('"')
    return env


def normalize(name):
    """Lower case, no accents, no apostrophes, words split on anything else, without Kavita's
    leftover " - Tomo" (it doesn't know the Spanish word, so it stays in the series name)."""
    name = "".join(c for c in unicodedata.normalize("NFKD", name) if not unicodedata.combining(c))
    name = re.sub(r"['’‘\x60´]", "", name.casefold())
    words = re.sub(r"[^a-z0-9]+", " ", name).split()
    if words[-1:] == ["tomo"]:
        words = words[:-1]
    return " ".join(words)


def names(series):
    """The names a series answers to: Kavita's, and the folders it was found in."""
    found = [series.get(k) or "" for k in ("name", "localizedName", "originalName")]
    found += [Path(series.get(k) or "").name for k in ("folderPath", "lowestFolderPath")]
    return {normalize(n) for n in found if normalize(n)}


def score(query, name):
    if query == name:
        return 1.0
    if re.search(rf"\b{re.escape(query)}\b", name):
        return 0.9
    return difflib.SequenceMatcher(None, query, name).ratio()


def ranked(query, all_series):
    """[(score, series)] best first, only those close enough."""
    query = normalize(query)
    scored = [(max((score(query, n) for n in names(s)), default=0), s) for s in all_series]
    return sorted([p for p in scored if p[0] >= CLOSE_ENOUGH], key=lambda p: -p[0])


def pick_item(volumes, number):
    """("volume", volume) or ("chapter", volume, chapter) for that number, or None."""
    for volume in volumes:
        if volume["minNumber"] not in (LOOSE_LEAF, SPECIALS) and volume["minNumber"] == number:
            return ("volume", volume)
    for volume in volumes:
        for chapter in volume.get("chapters", []):
            if chapter.get("minNumber") == number and volume["minNumber"] != SPECIALS:
                return ("chapter", volume, chapter)
    return None


def pick(query, number, all_series, volumes_of):
    """(series, item) for the query, or SystemExit with what to type instead. Series about as close as
    the best one are told apart by which of them has that number."""
    found = ranked(query, all_series)
    if not found:
        raise SystemExit(f'No series like "{query}" in Kavita.')
    close = [s for sc, s in found if found[0][0] - sc <= CLEAR_LEAD]
    with_number = [(s, item) for s in close if (item := pick_item(volumes_of(s["id"]), number))]
    if len(with_number) == 1:
        return with_number[0]
    listed = ", ".join(f'"{s["name"]}"' for s in close)
    if not with_number:
        raise SystemExit(f"{listed}: none has a volume or chapter {number:g}.")
    raise SystemExit(f'"{query}" could be {listed}: add a word that tells them apart.')


class Kavita:
    def __init__(self, url, key):
        self.url = url.rstrip("/")
        self.token = self.call("POST", "/api/Plugin/authenticate?" + urllib.parse.urlencode({"apiKey": key, "pluginName": "reader.py"}))["token"]

    def call(self, method, path, body=None):
        request = urllib.request.Request(self.url + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                         headers={"Content-Type": "application/json", "Accept": "application/json",
                                                  **({"Authorization": f"Bearer {self.token}"} if getattr(self, "token", None) else {})})
        with urllib.request.urlopen(request, timeout=30) as response:
            text = response.read().decode()
        try:
            return json.loads(text) if text else None
        except ValueError:
            return text  # Kavita answers some writes with a plain sentence

    def series(self):
        return self.call("POST", "/api/Series/all-v2?PageNumber=1&PageSize=0", {"statements": [], "combination": 1, "limitTo": 0})

    def volumes(self, series_id):
        return self.call("GET", f"/api/Series/volumes?seriesId={series_id}")

    def reading_list(self, title):
        """The id of the user's list with that title, made if it isn't there."""
        lists = self.call("POST", "/api/ReadingList/lists?includePromoted=false&PageNumber=1&PageSize=0")
        found = next((l for l in lists if l["title"].casefold() == title.casefold()), None)
        return (found or self.call("POST", "/api/ReadingList/create", {"title": title}))["id"]

    def add(self, list_id, series, item):
        body = {"readingListId": list_id, "seriesId": series["id"], "volumeId": item[1]["id"]}
        if item[0] == "chapter":
            return self.call("POST", "/api/ReadingList/update-by-chapter", {**body, "chapterId": item[2]["id"]})
        return self.call("POST", "/api/ReadingList/update-by-volume", body)


def send(kavita, device, query, number):
    series, item = pick(query, number, kavita.series(), kavita.volumes)
    kavita.add(kavita.reading_list(LISTS[device]), series, item)
    return f'{series["name"]}, {item[0]} {number:g}: on the {LISTS[device]} list.'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    send_cmd = sub.add_parser("send", help="add a volume to the Kindle's or the Kobo's reading list")
    send_cmd.add_argument("device", choices=sorted(LISTS))
    send_cmd.add_argument("words", nargs="+", metavar="SERIES... VOLUME")
    args = parser.parse_args(argv)
    if len(args.words) < 2:
        parser.error("give the series and then the volume number, e.g. send kobo frieren 3")
    *series_words, volume = args.words
    try:
        number = float(volume.lstrip("#").replace(",", "."))
    except ValueError:
        parser.error(f'"{volume}" isn\'t a volume number; it goes last, e.g. send kobo frieren 3')
    env = {**load_env(), **os.environ}
    key = env.get("KAVITA_API_KEY")
    url = env.get("KAVITA_URL") or (env.get("KAVITA_LAN_IP") and f"http://{env['KAVITA_LAN_IP']}:5000")
    if not key or not url:
        raise SystemExit("Set KAVITA_API_KEY (Kavita → Settings → Account → Auth Keys) and KAVITA_LAN_IP: "
                         "./homeserver env set KAVITA_API_KEY -")
    try:
        print(send(Kavita(url, key), args.device, " ".join(series_words), number))
    except urllib.error.HTTPError as e:
        # Without the query: the sign-in's has the key in it.
        raise SystemExit(f"Kavita said {e.code} to {e.url.partition('?')[0]}: {e.read().decode(errors='replace')[:300]}")
    except urllib.error.URLError as e:
        raise SystemExit(f"Can't reach Kavita at {url}: {e.reason}")


if __name__ == "__main__":
    main()
