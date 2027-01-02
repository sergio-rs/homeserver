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

With no pick, Jellyfin plays the first track in the person's language, and a file says only "spa" for
both Spain's and Latin America's Spanish; which is which is in the track's title. So a file with both
could start in the wrong one. mark() gives the tracks that name the other variant that variant's own
code in Jellyfin's database (the file is never touched), so the household's is the only match, and a
track picked by hand still wins. Jellyfin asks the database on every play, so it stays up. It reads the
file's own tags again when it refreshes a title, so the mount watch does this on every run.
"""
import collections
import contextlib
import re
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

# What a track's title says when it is the variant. "LA" and "EU" count only after the language or the
# channels, at the end or before a bracket ("Español LA [DTS 5.1]", "DD 5.1 LA"): titles are often file names.
SHORT = r"|(?:espa[ñn]ol|spanish|\d\.\d|\dch) (?-i:%s)(?=$| \[)"
SPAIN = re.compile(r"castell|castil|europ|\bspain\b|\bespa[ñn]a\b|\bspagna\b|\bes[-_]es\b" + SHORT % "EU", re.I)
LATIN_AMERICA = re.compile(r"\blatin|\blatam\b|\b(?:es|spa)[-_]419\b|m[eé]xic|hispanoam|\bamerican spanish\b"
                           + SHORT % "LA", re.I)
PORTUGAL = re.compile(r"\bportugal\b|europ|\bpt[-_]pt\b", re.I)
BRAZIL = re.compile(r"brazil|brasil|\bpt[-_]br\b", re.I)
# Commentary and audio description: no reason to call the file's other track foreign.
EXTRA = re.compile(r"comm?ent|audio ?descri|descriptive|visually impaired", re.I)
# MEDIA_LANGUAGE: (its own variant's titles, the other variant's, the code the other's tracks get).
VARIANTS = {"es": (SPAIN, LATIN_AMERICA, "es-419"), "es-419": (LATIN_AMERICA, SPAIN, "es-ES"),
            "pt": (PORTUGAL, BRAZIL, "pt-BR"), "pt-BR": (BRAZIL, PORTUGAL, "pt-PT")}
PLAIN = {"es-419": "spa", "es-ES": "spa", "pt-BR": "por", "pt-PT": "por"}


def foreign(c, lang):
    """{(item, track): code} for the audio tracks whose language must change, so that lang (a Language of
    scripts/language.py) matches only its own variant. A file with no other track keeps the language's
    plain code, and a track marked for settings since changed gets it back."""
    own, other, code = VARIANTS[lang.code] if lang.dubbed and lang.code in VARIANTS else (None, None, None)
    codes = sorted({*PLAIN, *PLAIN.values()})
    files = collections.defaultdict(list)
    for item, track, language, title in c.execute(
            "select ItemId, StreamIndex, Language, Title from MediaStreamInfos where StreamType = ? "
            f"and Language in ({', '.join('?' * len(codes))})", (AUDIO, *codes)):
        files[item, PLAIN.get(language, language)].append((track, language, title or ""))
    changes = {}
    for (item, plain), found in files.items():
        others = {track for track, _, title in found
                  if other and plain == lang.iso3 and other.search(title) and not own.search(title)}
        if all(track in others or EXTRA.search(title) for track, _, title in found):
            others = set()
        for track, language, _ in found:
            want = code if track in others else plain
            if language != want:
                changes[item, track] = want
    return changes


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


def mark(db, lang):
    """Put foreign()'s codes in a Jellyfin database, which may be running; how many tracks changed."""
    with contextlib.closing(sqlite3.connect(f"file:{db}?mode=rw", uri=True, timeout=10)) as c:
        changes = foreign(c, lang)
        if changes:
            with c:
                c.executemany("update MediaStreamInfos set Language = ? where ItemId = ? and StreamIndex = ?",
                              [(code, item, track) for (item, track), code in changes.items()])
    return len(changes)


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
