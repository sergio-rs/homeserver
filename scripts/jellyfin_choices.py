"""Audio and subtitle choices Jellyfin remembers for a file it no longer has, for scripts/mount-watch.py.

Jellyfin keeps each person's last audio and subtitle pick per film or episode as a track *number*
(UserData.AudioStreamIndex, SubtitleStreamIndex), and the pick outlives the file: when Radarr or
Sonarr swaps the file for another release, the number points at whatever that release has there.
A film swapped for its remux can start in another language: the old file's
"audio 1, subtitles 5" were its Spanish tracks, and the remux has others there. A pick is stale when the item was last played
before Jellyfin added its current file.

What the pick meant is its language. The mount watch notes each pick's languages every night
(languages()), keyed by person and Jellyfin's data key, which a swap keeps; without a note, an
episode takes the languages picked on the show's other episodes. The pick then moves to the new
file's track of that language, or is forgotten (Jellyfin's language preferences choose) when the
file has none. With no clue at all it's left alone: about a third of stale picks still
land on the right language, by the luck of the numbering. Jellyfin holds
these picks in memory, so it is stopped while they're written (the nightly hour, nobody watching).
"""
import collections
import sqlite3

AUDIO, SUBTITLE = 0, 2  # MediaStreamInfos.StreamType
OFF = -1  # SubtitleStreamIndex for subtitles turned off

STALE = """select u.ItemId, u.UserId, u.CustomDataKey, u.AudioStreamIndex, u.SubtitleStreamIndex, b.SeriesId
from UserData u join BaseItems b on b.Id = u.ItemId
where (u.AudioStreamIndex is not null or u.SubtitleStreamIndex is not null)
  and u.LastPlayedDate is not null and u.LastPlayedDate < b.DateCreated"""

# Up-to-date picks with the language of each picked track.
CURRENT = """select u.UserId, u.CustomDataKey, b.SeriesId, u.AudioStreamIndex, u.SubtitleStreamIndex,
  (select Language from MediaStreamInfos m where m.ItemId = u.ItemId and m.StreamType = 0 and m.StreamIndex = u.AudioStreamIndex),
  (select Language from MediaStreamInfos m where m.ItemId = u.ItemId and m.StreamType = 2 and m.StreamIndex = u.SubtitleStreamIndex)
from UserData u join BaseItems b on b.Id = u.ItemId
where (u.AudioStreamIndex is not null or u.SubtitleStreamIndex is not null)
  and (u.LastPlayedDate is null or u.LastPlayedDate >= b.DateCreated)"""


def most_common(values):
    """The most frequent value, the first seen on a tie; None when there are none."""
    values = [v for v in values if v is not None]
    counts = collections.Counter(values)
    return max(counts, key=lambda v: (counts[v], -values.index(v))) if counts else None


def meaning(audio, subs, audio_lang, subs_lang):
    """[audio language, subtitle language or OFF] of a pick (None where it picked nothing or the
    track has no language)."""
    return [audio_lang if audio is not None else None,
            OFF if subs == OFF else (subs_lang if subs is not None else None)]


def languages(c):
    """{"person|data key": [audio language, subtitles]} of every up-to-date pick."""
    return {f"{user}|{key}": meaning(a, s, al, sl) for user, key, _series, a, s, al, sl in c.execute(CURRENT)}


def show_languages(c):
    """{(person, series): [audio language, subtitles]}: what each person picks on a show, by majority."""
    picks = collections.defaultdict(list)
    for user, _key, series, a, s, al, sl in c.execute(CURRENT):
        if series:
            picks[(user, series)].append(meaning(a, s, al, sl))
    return {k: [most_common([p[0] for p in v]), most_common([p[1] for p in v])] for k, v in picks.items()}


def tracks(c, item, kind):
    """{index: language} of the item's tracks of a kind, forced subtitles last."""
    rows = c.execute("select StreamIndex, Language from MediaStreamInfos where ItemId = ? and StreamType = ? "
                     "order by IsForced, StreamIndex", (item, kind)).fetchall()
    return dict(rows)


def moved(current, picked, want):
    """The new track number for one pick: kept when unknown or already right, else the first track
    of the wanted language (None: forgotten)."""
    if picked is None or want is None or (want == OFF and picked == OFF):
        return picked
    if want == OFF:
        return OFF
    if current.get(picked) == want:
        return picked
    return next((i for i, lang in current.items() if lang == want), None)


def plan(c, noted=None):
    """[(ItemId, UserId, CustomDataKey, audio, subtitles)]: the new picks for the stale ones that change."""
    noted, shows, fixes = noted or {}, show_languages(c), []
    for item, user, key, audio, subs, series in c.execute(STALE).fetchall():
        want = noted.get(f"{user}|{key}") or shows.get((user, series)) or [None, None]
        new = (moved(tracks(c, item, AUDIO), audio, want[0]), moved(tracks(c, item, SUBTITLE), subs, want[1]))
        if new != (audio, subs):
            fixes.append((item, user, key, *new))
    return fixes


def stale(db, noted=None):
    """The fixes for a Jellyfin database, read only (Jellyfin may be running)."""
    with sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=30) as c:
        return plan(c, noted)


def notes(db):
    """languages() of a Jellyfin database, read only."""
    with sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=30) as c:
        return languages(c)


def key(fix):
    """A fix's row, as the mount watch's state remembers the ones it wrote: a row keeps its last
    played date, so it still looks stale afterwards. A new swap moves the row to a new ItemId."""
    return "|".join(fix[:3])


def write(db, fixes):
    """Write the picks (Jellyfin stopped)."""
    c = sqlite3.connect(db, timeout=30)
    try:
        with c:
            c.executemany("update UserData set AudioStreamIndex = ?, SubtitleStreamIndex = ? "
                          "where ItemId = ? and UserId = ? and CustomDataKey = ?",
                          [(audio, subs, item, user, k) for item, user, k, audio, subs in fixes])
    finally:
        c.close()
    return len(fixes)
