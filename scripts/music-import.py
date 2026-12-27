#!/usr/bin/env python3
"""Import a playlist by its link through Soulbeet, with the videos people uploaded read right
(docs/runbook.md, "Music requests").

    scripts/music-import.py LINK                 make the playlist and fetch what is missing
    scripts/music-import.py LINK --name "Name"   under another name than the link's
    scripts/music-import.py LINK --dry-run       only show what it would ask Soulbeet for

Soulbeet's own "Import Playlist" does the work: it reads the link, makes the playlist in Navidrome
in the link's order and downloads the tracks your music lacks. A video a person uploaded to
YouTube has no artist of its own, though: YouTube names the channel, and the artist sits in the
title, as "Reeko - Controlled Noise" by "OvKeS". Soulbeet then searches for a track by OvKeS,
finds none, and files the video under the channel's name. This reads the link through Soulbeet,
gives those tracks their artist and title back, and hands the list to Soulbeet's import.

A track counts as such a video when it has no album and its title reads "Artist - Title".

Soulbeet also downloads again a track you have under a name spelled another way ("Franz Jäger"
for your "Franz Jager", "Nebula" for your "Nebula (Original)"): only the same artist and title
count as yours. So a track Soulbeet doesn't find is looked up in Navidrome by its title, and one
of that length that shares a word of the artist is sent under the name your music has.

Each changed track is printed as it was and as it is sent, so a wrong guess shows before anything
is fetched with --dry-run.
"""
import argparse
import json
import re
import runpy
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ntfy = runpy.run_path(str(ROOT / 'scripts/ntfy.py'))
upgrade = runpy.run_path(str(ROOT / 'scripts/music-upgrade.py'))
words, named = upgrade['words'], upgrade['named']
# What an uploader adds after the title: a label's catalogue number, "[MD22]", or a record's side, "(B1)".
EXTRA = re.compile(r'\s*(\[[^\]]*\]|\(\s*[A-Da-d]\d\s*\))\s*$')


def credited(track):
    """The track as Soulbeet read it, or with the artist and title its title holds when it is a
    video a person uploaded: no album, and a title that reads "Artist - Title"."""
    artist, dash, title = track['title'].partition(' - ')
    if track.get('album') or not dash:
        return track
    while EXTRA.search(title):
        title = EXTRA.sub('', title)
    artist, title = artist.strip(), title.strip()
    return {**track, 'artist': artist, 'title': title} if artist and title else track


def owned(track, songs):
    """The track under the name your music has it, when one of Navidrome's songs is it: every word
    of the title, the same length, a word of the artist, and no remix the title doesn't name."""
    title, artist = set(named(track['title'])), set(words(track['artist']))
    for song in songs:
        theirs = set(words(song.get('title', '')))
        if (title and title <= theirs and ('remix' in title or 'remix' not in theirs)
                and artist & set(words(song.get('artist', ''))) and track.get('duration_s')
                and abs(song.get('duration', 0) - track['duration_s']) <= upgrade['LENGTH_SLACK']):
            return {**track, 'artist': song['artist'], 'title': song['title'], 'duration_s': song['duration']}
    return track


def wanted(track):
    """What Soulbeet's import takes of a track."""
    return {key: track[key] for key in ('artist', 'title', 'album', 'duration_s', 'recording_mbid')
            if track.get(key) is not None}


class Soulbeet:
    def __init__(self, env):
        self.base, self.cookie = f"http://{ntfy['container_ip']('soulbeet')}:9765", ''
        self.call('/api/auth/login', {'username': env.get('NAVIDROME_USER', ''),
                                      'password': env.get('NAVIDROME_PASSWORD', '')})

    def call(self, path, body=None):
        headers = {'Content-Type': 'application/json', 'Accept': 'application/json'}
        if self.cookie:
            headers['Cookie'] = self.cookie
        request = urllib.request.Request(self.base + path, None if body is None else json.dumps(body).encode(), headers)
        try:
            with urllib.request.urlopen(request, timeout=300) as response:
                for cookie in response.headers.get_all('Set-Cookie') or []:
                    if cookie.startswith('auth_token='):
                        self.cookie = cookie.split(';')[0]
                raw = response.read()
        except urllib.error.HTTPError as error:
            raise OSError(f"Soulbeet refused {path}: {error.read()[:300].decode('utf-8', 'replace')}") from error
        return json.loads(raw) if raw else None


def songs(navidrome, track):
    """Navidrome's songs that the track's title finds."""
    found = navidrome('search3', query=' '.join(named(track['title'])), songCount=50, albumCount=0, artistCount=0)
    return found.get('searchResult3', {}).get('song') or []


def named_right(tracks, navidrome):
    """The tracks as Soulbeet is asked for them: a person's video under the artist its title
    holds, and a track your music has under another spelling under that one."""
    tracks = [credited(track) for track in tracks]
    return [track if track.get('match_status') == 'in_library' else owned(track, songs(navidrome, track))
            for track in tracks]


def main(argv=None, soulbeet=None, navidrome=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('link')
    parser.add_argument('--name', help="the playlist's name (default: the link's)")
    parser.add_argument('--dry-run', action='store_true', help='only show what Soulbeet would be asked for')
    args = parser.parse_args(argv)
    try:
        env = ntfy['load_env']()
        soulbeet = soulbeet or Soulbeet(env)
        navidrome = navidrome or upgrade['Server'](env).navidrome
        preview = soulbeet.call('/api/playlists/import/preview', {'url': args.link})
        tracks = named_right(preview['tracks'], navidrome)
        name = args.name or preview['title']
        print(f"{name}: {len(tracks)} tracks")
        for old, new in zip(preview['tracks'], tracks):
            if (new['artist'], new['title']) != (old['artist'], old['title']):
                print(f"  {old['artist']}: {old['title']}  ->  {new['artist']}: {new['title']}")
        if args.dry_run:
            return 0
        done = soulbeet.call('/api/playlists/import/commit', {'req': {
            'target': {'kind': 'create', 'name': name}, 'tracks': [wanted(track) for track in tracks]}})
    except OSError as error:
        print(error, file=sys.stderr)
        return 1
    print(f"Playlist \"{done['playlist_name']}\": {done['already_in_library']} already in your music, "
          f"{done['queued_for_download'] + done['already_running']} downloading, {done['refused']} refused. "
          'Soulbeet\'s Activity page shows the downloads.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
