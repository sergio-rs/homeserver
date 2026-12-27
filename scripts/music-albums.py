#!/usr/bin/env python3
"""Give the songs Soulbeet filed with no album the release they came out on (docs/runbook.md,
"Music requests").

    scripts/music-albums.py                         look the releases up and list them: changes nothing
    scripts/music-albums.py --apply                 write the releases that list showed
    scripts/music-albums.py --apply --leave 12 34   the same, leaving those songs alone
    scripts/music-albums.py --migrated FILE         the list split into the songs that came in before
                                                    Soulbeet, at the paths FILE lists, and the rest

Navidrome lists a song with no album tag under "[Unknown Album]", one such album per artist. The
beets plugin services/soulbeet/singlealbum.py gives a new download its release at import; this
runs it once over the songs filed before: Beatport first, then MusicBrainz.

The first form saves what it looked up to APPDATA_DIR/soulbeet/albums-plan.json, and --apply writes
exactly that, without looking anything up again. It writes the album tags alone, in place: no
file moves, so each song keeps its Navidrome id, and with it its star and its place in playlists;
only the album it is listed under is a new one. Before it writes, it copies Navidrome's database
and Soulbeet's beets library beside themselves as before-albums-<time>.db, and the songs' album
tags to APPDATA_DIR/soulbeet/before-albums-<time>.json; what it wrote goes to albums-<time>.json.

The list also says, for each group of songs, what else is wrong with their tags (no artist, the
artist inside the title, words that are not the title's, no Beatport or MusicBrainz id), and for
which songs the track found has another title or artist: those could take it from the same match,
which this doesn't write.
"""
import argparse
import json
import re
import runpy
import sqlite3
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ntfy = runpy.run_path(str(ROOT / 'scripts/ntfy.py'))
upgrade = runpy.run_path(str(ROOT / 'scripts/music-upgrade.py'))
PLUGIN = ROOT / 'services/soulbeet/singlealbum.py'
# Where the plugin, the plan and the config with them are put inside the soulbeet container.
INSIDE = '/tmp/music-albums'
CONFIG = '/tmp/music-albums-beets.yaml'
# Soulbeet's settings, as music-upgrade.py merges them, with the plugin added.
PREPARE = upgrade['MERGE'] + f'''
def listed(value):
    return value.split() if isinstance(value, str) else list(value or [])
config["plugins"] = [p for p in listed(config.get("plugins")) if p != "singlealbum"] + ["singlealbum"]
config["pluginpath"] = ["{INSIDE}"] + [p for p in listed(config.get("pluginpath")) if p != "{INSIDE}"]
os.makedirs("{INSIDE}", exist_ok=True)
fd = os.open("{CONFIG}", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
os.write(fd, yaml.safe_dump(config).encode())
'''
TAGS = ('album', 'albumartist', 'year', 'month', 'day', 'label', 'catalognum', 'mb_albumid', 'mb_releasegroupid')
LEAST_SURE = 20
# The problems the list names each song of; the others it counts.
LISTED = ('no artist', 'the artist inside the title', "words that are not the title's")
# Artists that name nobody.
NOBODY = {'', 'unknown artist', '[unknown]', 'various artists'}
# What a title carries that is no part of the name: a promo's "PREMIERE", a file's "MASTER FINAL V9",
# "FREE DOWNLOAD", a store's name, a tempo left at the end ("Technologic 143"), a [label].
JUNK = re.compile(r'premiere|free download|bandcamp|\bmaster\b(?!\s+of)|\bv\d+$|\s1[2-7]\d$|\[(?!remaster)[^\]]*\]', re.I)
# What separates an artist from a title in one field: "Rowan - Night Train", "Rowan — Night Train".
SEPARATOR = re.compile(r'\s[-\u2013\u2014]\s')
words, named = upgrade['words'], upgrade['named']


class Server:
    """The beets library on disk, beets in the soulbeet container, and Navidrome."""

    def __init__(self, env):
        self.music = upgrade['Server'](env)
        self.appdata = Path(env.get('APPDATA_DIR', '/srv/appdata'))
        self.plan = self.appdata / 'soulbeet/albums-plan.json'

    def songs(self):
        """{id: path, album_id and album tags} of every song, read from the database on disk."""
        db = sqlite3.connect(f'file:{urllib.parse.quote(str(self.music.library))}?mode=ro', uri=True)
        db.row_factory = sqlite3.Row
        try:
            rows = db.execute(f"select id, path, album_id, artist, title, mb_trackid, {', '.join(TAGS)} "
                              "from items").fetchall()
        finally:
            db.close()
        return {row['id']: {**dict(row), 'path': row['path'] if isinstance(row['path'], str)
                            else row['path'].decode(errors='replace')} for row in rows}

    def backup(self, stamp, songs):
        """Copies of both databases, and the songs' tags, before anything is written."""
        made = []
        for source in (self.music.navidrome_db, self.music.library):
            target = source.parent / f'before-albums-{stamp}.db'
            with sqlite3.connect(f'file:{urllib.parse.quote(str(source))}?mode=ro', uri=True) as db, \
                    sqlite3.connect(target) as copy:
                db.backup(copy)
            made.append(target)
        made.append(self.save(f'before-albums-{stamp}.json', songs))
        return made

    def singlealbum(self, plan=None):
        """Run the plugin in the container: a lookup, or the plan written. Yield each song's line
        as it comes."""
        subprocess.run(['docker', 'exec', 'soulbeet', 'python3', '-c', PREPARE], check=True, capture_output=True)
        subprocess.run(['docker', 'cp', str(PLUGIN), f'soulbeet:{INSIDE}/singlealbum.py'], check=True,
                       capture_output=True)
        args = []
        if plan is not None:
            subprocess.run(['docker', 'exec', '-i', 'soulbeet', 'python3', '-c',
                            f'import sys; open("{INSIDE}/plan.json", "w").write(sys.stdin.read())'],
                           input=json.dumps(plan), text=True, check=True, capture_output=True)
            args = ['--write', f'{INSIDE}/plan.json']
        user = self.music.user
        with subprocess.Popen(['docker', 'exec', 'soulbeet', 'beet', '-c', CONFIG, '-l',
                               f'/data/beets-libraries/music/{user}/.beets_library.db', '-d', f'/music/{user}',
                               'singlealbum', *args], stdout=subprocess.PIPE, text=True) as beet:
            for line in beet.stdout:
                if line.startswith('{'):
                    yield json.loads(line)
        if beet.returncode:
            raise RuntimeError(f'beets stopped with code {beet.returncode}')

    def read_plan(self):
        try:
            return json.loads(self.plan.read_text())
        except OSError:
            sys.exit('No list to apply: run scripts/music-albums.py without --apply first.')

    def save(self, name, data):
        path = self.appdata / 'soulbeet' / name
        path.write_text(json.dumps(data, indent=1, ensure_ascii=False))
        return path

    def rescan(self):
        self.music.rescan()
        self.music.covers()


def single(songs):
    return {i: song for i, song in songs.items() if not song['album'] and song['album_id'] is None}


def problems(song):
    """What is wrong with a song's tags."""
    artist, title = song['artist'] or '', song['title'] or ''
    found = ['no album'] if not song['album'] and song['album_id'] is None else []
    if artist.strip().lower() in NOBODY:
        found.append('no artist')
    elif inside(title, artist):
        found.append('the artist inside the title')
    if JUNK.search(title):
        found.append("words that are not the title's")
    if not song['mb_trackid']:
        found.append('no Beatport or MusicBrainz id')
    return found


def inside(title, artist):
    """Whether the title begins with the artist's whole name, or holds a separator after a word of it."""
    own, mine = words(artist), words(title)
    before = SEPARATOR.split(title, 1)[0] if SEPARATOR.search(title) else None
    return (own != [] and mine[:len(own)] == own and len(mine) > len(own)
            or before is not None and bool(set(words(before)) & set(own)))


def renamed(song, line):
    """Whether the track found is credited or titled otherwise than the song."""
    return (named(line['matched']['title'], '') != named(song['title'] or '', '')
            or set(words(line['matched']['artist'])) != set(words(song['artist'] or '')))


def report(songs, lines, migrated=None):
    """What a lookup found, the least sure first, and, for each group of songs, what is wrong with
    their tags, what the lookup fixes and what it leaves alone."""
    found = [line for line in lines if line.get('tags')]
    failed = [line for line in lines if line.get('error')]
    missing = [line for line in lines if not line.get('tags') and not line.get('error')]
    by = {source: sum(line['source'] == source for line in found) for source in ('Beatport', 'MusicBrainz')}
    name = lambda line: f"[{line['id']}] {line['artist']} - {line['title']}"  # noqa: E731
    out = [f"{len(songs)} songs, {len(single(songs))} of them with no album.",
           f"A release found for {len(found)}: {by['Beatport']} from Beatport, {by['MusicBrainz']} from MusicBrainz.",
           f"Left alone: {len(songs) - len(single(songs))} that have an album, {len(missing)} with no release found"
           + (f", {len(failed)} whose lookup failed (a new lookup retries them)." if failed else ".")]
    least = sorted(found, key=lambda line: -line['distance'])[:LEAST_SURE]
    if least:
        out += ['', f"The {len(least)} least sure (beets' distance, 0 the same track):"]
        out += [f"  {line['distance']:.2f}  {name(line)}  ->  {line['tags']['album']} ({line['tags']['albumartist']},"
                f" {line['source']}); found as {line['matched']['artist']} - {line['matched']['title']}"
                for line in least]
    groups = ([('Came in before Soulbeet', lambda song: song['path'] in migrated),
               ('Filed by Soulbeet', lambda song: song['path'] not in migrated)] if migrated is not None
              else [('All songs', lambda song: True)])
    for title, holds in groups:
        ids = {i for i, song in songs.items() if holds(song)}
        counted = {}
        for i in ids:
            for problem in problems(songs[i]):
                counted[problem] = counted.get(problem, 0) + 1
        mine = [line for line in found if line['id'] in ids]
        other = [line for line in mine if renamed(songs[line['id']], line)]
        out += ['', f'{title}: {len(ids)} songs.']
        for problem, count in sorted(counted.items(), key=lambda c: -c[1]):
            out.append(f'  {count} with {problem}')
            if problem in LISTED:
                out += [f"    [{i}] {songs[i]['artist']} - {songs[i]['title']}" for i in sorted(ids)
                        if problem in problems(songs[i])]
        out += [f'  The lookup gives {len(mine)} of the {counted.get("no album", 0)} with no album their release.']
        if other:
            out += [f'  {len(other)} of those were found under another title or artist, which the same match could'
                    ' give them (not written):']
            out += [f"    {name(line)}  ->  {line['matched']['artist']} - {line['matched']['title']}" for line in other]
        unsure = [line for line in missing + failed if line['id'] in ids]
        if unsure:
            out += [f'  No release found with confidence for {len(unsure)} (or the lookup failed), left as they are:']
            out += [f"    {name(line)}" + (f": {line['error']}" if line.get('error') else '') for line in unsure]
    return '\n'.join(out)


def written(lines):
    done = [line for line in lines if 'cover' in line]
    out = [f"Wrote the release of {len(done)} songs, with a cover added to {sum(line['cover'] for line in done)}."]
    out += [f"  [{line['id']}] left alone: {line['skipped']}" for line in lines if line.get('skipped')]
    out += [f"  [{line['id']}] failed: {line['error']}" for line in lines if line.get('error')]
    return '\n'.join(out)


def main(argv=None, server=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--apply', action='store_true', help='write the releases the last lookup listed')
    parser.add_argument('--leave', nargs='+', type=int, default=[], metavar='ID', help='songs --apply leaves alone')
    parser.add_argument('--migrated', type=Path, metavar='FILE',
                        help='paths of the songs that came in before Soulbeet, one a line (the last tab-separated field)')
    args = parser.parse_args(argv)
    server = server or Server(ntfy['load_env']())
    songs = server.songs()
    migrated = args.migrated and {line.rsplit('\t', 1)[-1].strip().removeprefix('./')
                                   for line in args.migrated.read_text().splitlines() if line.strip()}
    if migrated:
        held = sum(song['path'] in migrated for song in songs.values())
        print(f'{held} of the {len(migrated)} paths in {args.migrated} are songs in the library now.')
    if not args.apply:
        lines = []
        for line in server.singlealbum():
            lines.append(line)
            if len(lines) % 10 == 0:
                print(f'{len(lines)} songs looked up', file=sys.stderr, flush=True)
        server.save(server.plan.name, lines)
        print(report(songs, lines, migrated))
        return
    plan = [line for line in server.read_plan() if line.get('tags') and line['id'] not in args.leave]
    stamp = time.strftime('%Y-%m-%d-%H%M%S')
    for path in server.backup(stamp, {line['id']: songs.get(line['id']) for line in plan}):
        print(f'Backed up: {path}')
    lines = []
    try:
        for line in server.singlealbum(plan):
            lines.append(line)
    finally:
        print(f'Done: {server.save(f"albums-{stamp}.json", lines)}')
    server.rescan()
    print(written(lines))


if __name__ == '__main__':
    main()
