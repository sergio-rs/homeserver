#!/usr/bin/env python3
"""Keep the music Soulbeet filed in order: one album artist and one folder per release, and each
artist of a track named on its own (docs/runbook.md, "Music requests").

    scripts/music-tidy.py plan     what a pass would change, changing nothing
    scripts/music-tidy.py run      a pass now

Soulbeet files a track at a time, and each takes the tags its source gave it. The tracks of one
release then disagree: "Nightrun" came as "Disguised", "Disguised & FANK" and "FANK & Disguised",
three folders and three albums in Navidrome; one track of "Axis Mundi" had another date. Beatport
names the artists of a track as one "A, B", which Navidrome shows as an artist of its own. A pass:

- names each artist of a track on its own: "A, B" becomes "A & B", with A and B as its artists;
- takes the artist out of a title that starts with it, as a video a channel uploaded comes:
  "Phil Berg — Iso" by "HATE & Phil Berg" becomes "Iso" by Phil Berg;
- gives the tracks of one release the same album artist, date, label and track count. A release
  is the tracks with the same album title that share an artist. Its album artist is the artist
  every track has; with none in common it is Various Artists, filed under Compilations;
- once Navidrome has read the new tags, moves each track to its folder: the album artist, the
  album, then the track number when the source gave one ("Sticky M.A_/Konbanwa/03 Tus Ojos.flac").

Navidrome reads the tags before the files move, so it recognizes each moved file: plays, stars and
playlists stay. Then each cover Navidrome read from a file that moved or changed since is asked for
once, so Navidrome reads it again before a player does: a player would get its placeholder instead
and keep it. A release with a track filed in the last half hour waits for the next pass, as
Soulbeet may still be filing the rest of it. Albums beets matched whole are left as they are.

The timer of scripts/music-upgrade.py runs a pass every 10 minutes when MUSIC_TIDY=yes is in .env.
"""
import argparse
import re
import runpy
import subprocess
import sys
import time
import urllib.error
import urllib.parse
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
upgrade = runpy.run_path(str(ROOT / 'scripts/music-upgrade.py'))
ntfy = upgrade['ntfy']
# How beets keeps the names of a list field, such as artists, in one column.
LIST = '\\\u2400'
VARIOUS = 'Various Artists'
VARIOUS_ID = '89ad4ac3-39f7-470e-963a-56509c546377'  # MusicBrainz's Various Artists
# One track of a release with this many album artists comes from a label's sampler.
SAMPLER = 4
SETTLE = 30 * 60
UUID = re.compile(r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')
# How the artists of one track are joined in its name, for telling whether two tracks share one.
# "Artist — Title", as the channel that uploaded a video names it.
NAMED = re.compile(r'^(.+?)\s+[\u2014\u2013-]\s+(.+)$')
JOINS = re.compile(r',\s*|\s+&\s+|\s+(?:x|X|vs\.?|with|feat\.?|ft\.?|featuring)\s+')
FIELDS = ('id', 'title', 'artist', 'artists', 'albumartist', 'albumartists', 'album', 'year', 'month', 'day', 'label',
          'tracktotal', 'comp', 'mb_albumid', 'mb_albumartistid', 'added')
# Laid over Soulbeet's beets settings for the move: the track number only when the source gave one,
# where Soulbeet's own folders name a single track without it and a sampler's tracks "00".
LAYOUT = {
    'item_fields': {'tidy_track': "('%02d ' % track) if track else ''"},
    'paths': {
        'comp': 'Compilations/$album%aunique{}/$tidy_track$title',
        'singleton': '%if{$albumartist,$albumartist,%if{$artist,$artist,Unknown Artist}}/'
                     '%if{$album,$album,Non-Album}/$tidy_track%if{$title,$title,Unknown Track}',
    },
}


def names(value):
    """The names a list field holds."""
    return [name for name in (value or '').split(LIST) if name]


def joined(people):
    return people[0] if len(people) == 1 else ', '.join(people[:-1]) + ' & ' + people[-1]


def split(text):
    """The artists a name such as "A, B" lists, as Beatport writes them."""
    return [name.strip() for name in (text or '').split(', ') if name.strip()]


def loose(text):
    """The artists a name holds however they were joined, lower case, for comparing two tracks."""
    return {name.strip().casefold() for name in JOINS.split(text or '') if name.strip()}


def credits(row):
    """The track's artists, each on its own: its list, else its name read as Beatport writes it."""
    listed = names(row['artists'])
    return listed if len(listed) > 1 else split(row['artist'])


def album_artists(row):
    listed = names(row['albumartists'])
    return listed if len(listed) > 1 else split(row['albumartist'])


def own_title(row):
    """{field: value} for a title that starts with the track's own artist, as a video a channel
    uploaded does ("Phil Berg \u2014 Iso" by "HATE & Phil Berg"): the title without the name, and the
    artists it names as the track's when its credits hold someone else besides (the channel). None
    when the name in front isn't one of the track's artists ("GOVNAH \u2013 Graveyard" by "TNT"): that
    one can't be told from a title with a dash in it."""
    found = NAMED.match(row['title'] or '')
    if not found:
        return None
    named = [name.strip() for name in JOINS.split(found.group(1)) if name.strip()]
    theirs = {name.casefold() for name in named}
    if not theirs or not theirs <= loose(row['artist']) | {name.casefold() for name in names(row['artists'])}:
        return None
    fields = {'title': found.group(2).strip()}
    if theirs != loose(row['artist']):
        fields.update(artist=joined(named), artists=LIST.join(named))
    return fields


def releases(rows):
    """The tracks of each release: the same album title, and linked by an artist in common."""
    by_title = {}
    for row in rows:
        title = ' '.join(row['album'].casefold().split())
        if title and title != 'non-album':
            by_title.setdefault(title, []).append(row)
    found = []
    for tracks in by_title.values():
        groups = []  # [(artists of the release, its tracks)]
        for row in tracks:
            own = loose(row['artist']) | loose(row['albumartist']) | {n.casefold() for n in album_artists(row)}
            linked = [group for group in groups if group[0] & own]
            groups = [group for group in groups if group not in linked]
            groups.append((own.union(*(g[0] for g in linked)), [r for g in linked for r in g[1]] + [row]))
        found += [group[1] for group in groups]
    return found


def common(tracks):
    """The artists every track of the release has, as the first track writes them."""
    shared = set.intersection(*(loose(row['artist']) for row in tracks))
    first = [name.strip() for name in JOINS.split(tracks[0]['artist']) if name.strip()]
    return [name for name in first if name.casefold() in shared]


def album_artist(tracks):
    """The release's album artist: the one all its tracks name, else the artists all its tracks
    have, else Various Artists. A long list of album artists is a label's sampler."""
    listed = album_artists(tracks[0])
    if all(album_artists(row) == listed for row in tracks):
        return [VARIOUS] if len(listed) >= SAMPLER else listed or (None if len(tracks) == 1 else common(tracks) or [VARIOUS])
    return common(tracks) or [VARIOUS]


def most(values):
    values = [value for value in values if value]
    return Counter(values).most_common(1)[0][0] if values else None


def wanted(tracks):
    """{field: value} every track of the release should carry."""
    people = album_artist(tracks)
    fields = {}
    if people:
        various = people == [VARIOUS]
        fields.update(albumartist=joined(people), albumartists=LIST.join(people), comp=int(various))
        ids = [row['mb_albumartistid'] for row in tracks if row['albumartist'] == fields['albumartist']
               and UUID.match(row['mb_albumartistid'] or '')]
        fields['mb_albumartistid'] = VARIOUS_ID if various else most(ids) or ''
    if len(tracks) > 1:
        dated = [(row['year'], row['month'], row['day']) for row in tracks if row['year']]
        full = [date for date in dated if date[1]]
        year, month, day = most(full or dated) or (0, 0, 0)
        if year:
            fields.update(year=year, month=month, day=day)
        if most(row['label'] for row in tracks):
            fields['label'] = most(row['label'] for row in tracks)
        if max(row['tracktotal'] or 0 for row in tracks):
            fields['tracktotal'] = max(row['tracktotal'] or 0 for row in tracks)
        ids = [row['mb_albumid'] for row in tracks if row['mb_albumid']]
        fields['mb_albumid'] = most(i for i in ids if UUID.match(i)) or most(ids) or ''
    return fields


def changes(rows, now):
    """[(ids, {field: value})]: what a pass writes, the tracks that take the same values together."""
    per_track, settled, recent = {}, [], set()
    for row in rows:
        if now - (row['added'] or 0) < SETTLE:
            recent.add(' '.join(row['album'].casefold().split()))
            continue
        fix = own_title(row) or {}
        people = credits({**row, **fix})
        if len(people) > 1 and len(names(fix.get('artists', row['artists']))) < 2:
            fix.update(artist=joined(people), artists=LIST.join(people))
        if fix:
            per_track[row['id']] = fix
        settled.append({**row, **fix})  # a release is grouped by the names the track will carry
    for tracks in releases(settled):
        if ' '.join(tracks[0]['album'].casefold().split()) in recent:
            continue  # Soulbeet may still be filing the rest of it
        fields = wanted(tracks)
        for row in tracks:
            differ = {key: value for key, value in fields.items() if (row[key] or 0) != (value or 0)
                      and str(row[key] or '') != str(value)}
            if differ.get('albumartists') == row['albumartist'] == fields.get('albumartist') and not row['albumartists']:
                del differ['albumartists']  # one name, already the album artist: Navidrome reads the same
            if differ:
                per_track.setdefault(row['id'], {}).update(differ)
    batches = {}
    for id, fields in sorted(per_track.items()):
        batches.setdefault(tuple(sorted(fields.items())), []).append(id)
    return [(ids, dict(fields)) for fields, ids in batches.items()]


def shown(value):
    return str(value).replace(LIST, '; ')


class Library:
    """Soulbeet's beets library and Navidrome, through music-upgrade.py's Server."""

    def __init__(self, server):
        self.server = server

    def rows(self):
        import sqlite3
        if not self.server.library.exists():
            return []
        db = sqlite3.connect(f'file:{urllib.parse.quote(str(self.server.library))}?mode=ro', uri=True)
        try:
            found = db.execute(f"select {', '.join(FIELDS)} from items where album_id is null").fetchall()
        finally:
            db.close()
        return [dict(zip(FIELDS, row)) for row in found]

    def busy(self):
        """True while Soulbeet runs a beets import: its files must not move under it."""
        ran = subprocess.run(['docker', 'top', 'soulbeet', '-o', 'pid,args'], capture_output=True, text=True)
        return ran.returncode != 0 or any('beet' in line and ' import' in line for line in ran.stdout.splitlines())

    def write(self, ids, fields):
        query = [part for id in ids for part in (',', f'id:{id}')][1:]
        values = [f'{key}={shown(value)}' for key, value in fields.items()]
        return self.server.beet('modify', '-y', '-M', '-w', *query, *values)

    def move(self):
        return self.server.beet('move', 'singleton:true', overlay=LAYOUT)

    def rescan(self):
        self.server.rescan()

    def covers(self):
        return self.server.covers()


def tidy(library, now=None, dry=False, out=print):
    """One pass. Returns how many tracks it changed."""
    rows = library.rows()
    if not rows:
        return 0
    todo = changes(rows, now or time.time())
    by_id = {row['id']: row for row in rows}
    for ids, fields in todo:
        first = by_id[ids[0]]
        what = ', '.join(f'{key}={shown(value)}' for key, value in fields.items())
        out(f"{first['artist']}: {first['album'] or '(no album)'} ({len(ids)} track{'s' * (len(ids) != 1)}): {what}")
    if dry:
        return sum(len(ids) for ids, _ in todo)
    if library.busy():
        out('Soulbeet is filing music: the next pass tidies it.')
        return 0
    for ids, fields in todo:
        ran = library.write(ids, fields)
        if ran.returncode:
            out(f"beets refused to change {ids}: {(ran.stderr or ran.stdout).strip()[-300:]}")
    if todo:
        library.rescan()  # Navidrome reads the new tags under the old paths first
    moved = library.move()
    if moved.returncode:
        out(f"beets refused to move the files: {(moved.stderr or moved.stdout).strip()[-300:]}")
    elif 'Moving 0 items' not in moved.stdout:
        library.rescan()
    covers = library.covers()
    if covers:
        out(f"{covers} cover{'s' * (covers != 1)} read again by Navidrome: their files moved or changed.")
    return sum(len(ids) for ids, _ in todo)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('action', choices=['plan', 'run'])
    args = parser.parse_args()
    library = Library(upgrade['Server'](ntfy['load_env']()))
    try:
        count = tidy(library, dry=args.action == 'plan')
    except (urllib.error.URLError, OSError, subprocess.CalledProcessError) as error:
        sys.exit(f"Soulbeet or Navidrome doesn't answer: {error}")
    print(f"{count} track{'s' * (count != 1)} {'to tidy' if args.action == 'plan' else 'tidied'}.")


if __name__ == '__main__':
    main()
