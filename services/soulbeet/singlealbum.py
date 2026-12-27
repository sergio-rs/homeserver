"""beets plugin: a single gets the release it came out on as its album.

Soulbeet imports each downloaded track as a beets singleton. A Beatport match through the beatport4
plugin brings its release along; a MusicBrainz match is a recording, which has none, and a track
filed with its own tags keeps the empty album the file had. Navidrome lists every such song under
"[Unknown Album]". For those, this looks the track up on Beatport (when beatport4 is loaded), then
on MusicBrainz, and gives the song the release's name, artist, date and label, and its cover when
the file has none. It takes only a track of the same title, by an artist of the same name, of the
same length when both are known; of the releases that hold it, the first that gathers no others'.
A single that came with its album and no cover gets the cover alone, of a release of that name.

At import it runs before beets files the song, so the song goes straight to the album's folder.

`beet singlealbum [QUERY]` looks up the singles already in the library with no album, changing
nothing, and prints one JSON line a song. `beet singlealbum --write PLAN` writes the releases such
a run printed, without looking anything up again: the album tags alone, in place, no file moved
(Navidrome keeps a song's id while its path stays). scripts/music-albums.py runs both.
"""
import json
import re
import urllib.error
import urllib.request

# beets and what it brings, from Soulbeet's image.
from beets import config  # not the standard library
from beets.autotag import TrackInfo  # not the standard library
from beets.autotag.distance import track_distance  # not the standard library
from beets.library import Item  # not the standard library
from beets.plugins import BeetsPlugin, find_plugins  # not the standard library
from beets.ui import Subcommand  # not the standard library
from beets.util import syspath  # not the standard library
from mediafile import Image, ImageType, MediaFile  # not the standard library

# Tags a release always sets, and those it sets only where the song has none.
ALWAYS = ('album', 'albumartist')
DATE = ('year', 'month', 'day')
# Seconds two copies of one track may differ by (beets' own grace); another cut differs by more.
LENGTH_SLACK = 10
# Words, and whole names, of an artist's credit that name nobody.
NOBODY = {'the', 'and', 'feat', 'ft', 'vs', 'dj', 'x', 'unknown', 'artist', 'artists', 'various',
          'unknownartist', 'variousartists'}
# What joins the names in a credit.
CREDITS = re.compile(r'\s*(?:,|&|/|\bx\b|\bvs\b\.?|\bfeat\b\.?|\bft\b\.?|\band\b)\s*', re.I)
# beatport4 credits a release of this many artists to "Various Artists".
VARIOUS = 4
COVER = 'https://coverartarchive.org/release/{}/front-500'
# MusicBrainz releases that only gather tracks out first elsewhere.
GATHERED = {'Compilation', 'DJ-mix', 'Mixtape/Street'}
ORIGINAL = re.compile(r'[(\[]\s*original(\s+mix)?\s*[)\]]|\boriginal mix\b', re.I)


def words(text):
    return re.findall(r'\w+', (text or '').lower())


def named(title, artist):
    """The words of a title that name the track: "(Original Mix)" names none, nor the artist's
    name before it, as in "Rowan — Night Train"."""
    found, own = words(ORIGINAL.sub(' ', title or '')), set(words(artist))
    while found and found[0] in own:
        found = found[1:]
    return found


def same_artist(one, other):
    """Whether the two credits share an artist: a word of a name longer than a letter, or a whole
    name, as "O.B.I." is."""
    def names(credit):
        return {''.join(words(name)) for name in CREDITS.split(credit or '')} - {''}
    return bool(({w for w in words(one) if len(w) > 1} & set(words(other)) | names(one) & names(other)) - NOBODY)


def same_track(song, title, artist, length):
    """Whether a track found is the song ({title, artist, length}): the same title, an artist of
    the same name, the same length when both are known."""
    near = not (length and song['length']) or abs(length - song['length']) <= LENGTH_SLACK
    mine = named(song['title'], song['artist'])
    return near and mine != [] and named(title, artist) == mine and same_artist(song['artist'], artist)


def earliest(releases, artist, recorded_by=''):
    """Of a recording's MusicBrainz releases, the one it first came out on: its artist's, official,
    gathering no others' tracks, the earliest. A search names a release's artist only when it is
    not the recording's, `recorded_by`."""
    def rank(release):
        group = release.get('release_group') or {}
        credit = ' '.join(c.get('name', '') for c in release.get('artist_credit') or []) or recorded_by
        return (bool(GATHERED & set(group.get('secondary_types') or [])), not same_artist(artist, credit),
                release.get('status') != 'Official', not release.get('date'), release.get('date') or '')
    return min(releases, key=rank, default=None)


def first(kind, date):
    """Order of Beatport releases: not a compilation, then the earliest."""
    return (kind or '').lower() == 'compilation', date.isoformat() if date else '9999'


def fill(item, tags):
    """The release's tags the song takes: album and album artist always, the rest where it has none;
    its date whole, when the song has no year, so no date is half the file's and half the release's."""
    taken = {key: value for key, value in tags.items()
             if value and (key in ALWAYS or key not in DATE and not item.get(key))}
    if tags.get('year') and not item.get('year'):
        taken.update({key: tags.get(key) or 0 for key in DATE})
    return taken


def distance(item, title, artist, length):
    """beets' distance of a track found from the song by title, artist and length (0 the same):
    the song's ids name another source's track, its number another release's."""
    song = Item(title=item.title, artist=item.artist, length=item.length)
    return track_distance(song, TrackInfo(title=title, artist=artist, length=length), incl_artist=True).distance


def source(name):
    return next((plugin for plugin in find_plugins() if plugin.name == name), None)


def embeds_own_cover(item):
    """Whether beatport4 embeds this song's cover after this stage: its match, with art on."""
    plugin = source('beatport4')
    return item.get('data_source') == 'Beatport' and bool(plugin and plugin.config['art'].get())


class SingleAlbumPlugin(BeetsPlugin):
    def __init__(self):
        super().__init__()
        self.import_stages = [self.imported]

    def commands(self):
        command = Subcommand('singlealbum', help='look up, or write, the release of singles with no album')
        command.parser.add_option('--write', metavar='PLAN', help='write the releases a lookup printed to PLAN')
        command.func = self.run
        return [command]

    def run(self, lib, opts, args):
        beatport = source('beatport4')
        if opts.write:
            if beatport and beatport.client is None:  # beatport4 signs in at an import's start only
                try:
                    beatport.setup()
                except Exception as error:  # Beatport's covers are left out; the albums are written
                    self._log.warning('Beatport refused to sign in: {}', error)
            with open(opts.write) as plan:
                return self.write_plan(lib, [line for line in json.load(plan) if line.get('tags')])
        if beatport and beatport.client is None:
            beatport.setup()
        for item in lib.items(args):
            if item.album or item.album_id is not None:
                continue
            line = {'id': item.id, 'artist': item.artist, 'title': item.title}
            try:
                line.update(self.find(item) or {})
            except Exception as error:  # one song's lookup failing leaves the others to run
                line['error'] = str(error)
            print(json.dumps(line, ensure_ascii=False), flush=True)

    def write_plan(self, lib, plan):
        for line in plan:
            item = lib.get_item(line['id'])
            done = {'id': line['id']}
            # beets may give a deleted song's id to the next one filed.
            if not item:
                done['skipped'] = 'gone'
            elif (item.artist, item.title) != (line.get('artist'), line.get('title')):
                done['skipped'] = 'changed since the list'
            elif item.album or item.album_id is not None:
                done['skipped'] = 'has an album now'
            else:
                try:
                    done['cover'] = self.write(item, line['tags'], line.get('cover'))
                except Exception as error:  # the song stays as it was
                    done['error'] = str(error)
            print(json.dumps(done), flush=True)

    def imported(self, session, task):
        """Import stage: after the match is applied, before beets moves and writes the file."""
        if task.is_album:
            return
        for item in task.imported_items():
            try:
                if item.album and (embeds_own_cover(item) or MediaFile(syspath(item.path)).images):
                    continue
                found = self.find(item)
                if found and item.album:  # it came with its album: that release's cover alone
                    found = words(found['tags']['album']) == words(item.album) and {**found, 'tags': {}}
                if found and config['import']['write'].get(bool):
                    self.write(item, found['tags'], found['cover'])
                elif found:
                    item.update(fill(item, found['tags']))
                    item.store()
            except Exception as error:  # the song is imported as it was
                self._log.warning('No release for {}: {}', item, error)

    def write(self, item, tags, cover):
        """Write the release's tags, and its cover when the file has none, to the file, then to the
        library; nothing else in the file changes. True when the cover was added."""
        tags = fill(item, tags)
        file = MediaFile(syspath(item.path), id3v23=config['id3v23'].get(bool))
        for key, value in tags.items():
            setattr(file, key, value)
        image = None if file.images or not cover else self.cover(cover)
        if image:
            file.images = [Image(data=image, type=ImageType.front)]
        file.save()
        item.update(tags)
        item.mtime = item.current_mtime()
        item.store()
        return bool(image)

    def cover(self, where):
        """The release's front cover, or None: one that can't be had leaves the album to be written."""
        try:
            if 'beatport_track' in where:
                return source('beatport4').client.get_image(where['beatport_track'])
            with urllib.request.urlopen(COVER.format(where['musicbrainz_release']), timeout=30) as response:
                return response.read()
        except Exception as error:  # a 404 (no cover there), a timeout, Beatport refusing
            self._log.warning('No cover from {}: {}', where, error)
            return None

    def find(self, item):
        """{source, distance, matched: the track found {artist, title}, tags, cover} of the song's release, Beatport first, or None."""
        if not item.artist or not item.title:
            return None
        return self.beatport(item) or self.musicbrainz(item)

    @staticmethod
    def beatport(item):
        plugin = source('beatport4')
        if not plugin or plugin.client is None:
            return None
        from beetsplug.beatport4.models import BeatportRelease  # not the standard library
        song, same = {'title': item.title, 'artist': item.artist, 'length': item.length}, []
        for track in plugin.client.search(' '.join(words(item.artist) + named(item.title, item.artist)), model='tracks'):
            title = track.name if track.mix_name in (None, 'Original Mix') else f'{track.name} ({track.mix_name})'
            artist = ', '.join(a.name for a in track.artists)
            length = track.length.total_seconds()
            if track.release and same_track(song, title, artist, length):
                # The search names the release alone, and beatport4's get_release fetches each of its
                # tracks as well: the release by itself.
                release = BeatportRelease.from_api_response(plugin.client._get(f'/catalog/releases/{track.release.id}/'))
                same.append((first(release.type, release.publish_date), distance(item, title, artist, length),
                             track, release, {'artist': artist, 'title': title}))
        if not same:
            return None
        _, near, track, release, matched = min(same, key=lambda found: found[:2])
        names, date = [a.name for a in release.artists], release.publish_date
        return {'source': 'Beatport', 'distance': round(near, 3), 'matched': matched,
                'tags': {'album': release.name,
                         'albumartist': 'Various Artists' if len(names) >= VARIOUS else ', '.join(names),
                         'year': date and date.year, 'month': date and date.month, 'day': date and date.day,
                         'label': release.label and release.label.name, 'catalognum': release.catalog_number},
                'cover': {'beatport_track': track.id}}

    @staticmethod
    def musicbrainz(item):
        plugin = source('musicbrainz')
        if not plugin:
            return None
        api = plugin.mb_api
        if item.get('data_source') == 'MusicBrainz' and item.mb_trackid:
            recordings = [api.get_recording(item.mb_trackid, includes=['releases', 'release-groups', 'artist-credits'])]
        else:
            recordings = api.search('recording', {'artist': item.artist,
                                                  'recording': ' '.join(named(item.title, item.artist))}, limit=5)
        song, same = {'title': item.title, 'artist': item.artist, 'length': item.length}, []
        for recording in recordings:
            artist = ''.join(c.get('name', '') + c.get('joinphrase', '') for c in recording.get('artist_credit') or [])
            length = recording['length'] / 1000 if recording.get('length') else None
            release = earliest(recording.get('releases') or [], item.artist, artist)
            if release and same_track(song, recording.get('title'), artist, length):
                same.append((distance(item, recording['title'], artist, length), release,
                             {'artist': artist, 'title': recording['title']}))
        if not same:
            return None
        near, release, matched = min(same, key=lambda found: found[0])
        album = plugin.album_for_id(release['id'])
        if not album:
            return None
        return {'source': 'MusicBrainz', 'distance': round(near, 3), 'matched': matched,
                'tags': {'album': album.album, 'albumartist': album.artist, 'year': album.year, 'month': album.month,
                         'day': album.day, 'label': album.label, 'catalognum': album.catalognum,
                         'mb_albumid': album.album_id, 'mb_releasegroupid': album.releasegroup_id},
                'cover': {'musicbrainz_release': album.album_id}}
