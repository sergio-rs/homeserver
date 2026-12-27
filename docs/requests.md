# How Requests finds and chooses a release

[architecture.md](architecture.md#you-ask-for-a-film) shows the whole path of a request. This page is
for changing how the Requests module (`automation`) searches and chooses: the rules behind the debrid
library, the search adapter, and the scores. The [runbook](runbook.md#requests-automation) says how to
set the module up and use it.

In this page, `/srv/library` is `LIBRARY_DIR` and `/srv/debrid` is `DEBRID_MOUNT`.

## The debrid library

- **Two debrid accounts, TorBox first.** Decypharr tries TorBox and falls back to Real-Debrid
  when TorBox doesn't have the release cached or fails to add it. Both are optional: `make arr-init`
  configures whichever has a key in `.env` (`TORBOX_API_KEY`, `REAL_DEBRID_API_KEY`). TorBox was
  added as a second provider, for when one of them is down or doesn't have a release cached. Both
  providers' files appear together under `/srv/debrid/__all__`, which is where the symlinks
  point, so it doesn't matter which one holds a file.
- **TorBox deletes files nobody played for 30 days** (except up to the plan's AirLock space);
  Real-Debrid keeps them while the subscription runs. Decypharr's health check (every 2 hours
  while the server is on, each library entry every 3 days) finds files that no longer open and adds the same torrent back,
  on TorBox or else Real-Debrid. If that fails, Sonarr/Radarr search for a new release.
- **Almost no local disk used.** Files stay on the debrid service. The library is symlinks: a film is a
  few hundred bytes on the system disk.
- **No torrent traffic from the home IP.** The debrid service does the downloading, so there's no seeding
  and no VPN is needed.
- **Two fixed paths, identical on the host and in every container:** `/srv/library` (symlinks and
  the download folder, on one ext4 filesystem so imports are instant hardlinks) and `/srv/debrid`
  (the mount). Symlinks are absolute, so every container that plays or scans them mounts both.
  exFAT can't store symlinks, which is why this library isn't on the media drive.
- **Jellyfin shows one library per kind**, reading both the drive (`/media/movies`) and the
  Real-Debrid library (`/srv/library/movies`).
- **Only the server streams from Real-Debrid.** Every stream goes through Jellyfin on the server,
  which respects Real-Debrid's one-IP-at-a-time rule.
- **The library depends on the debrid subscriptions.** If one lapses, the symlinks to its files
  break; they have to be grabbed again from the other.
  Anything worth keeping permanently can be copied to local disk.
- **Remote playback is limited by home upload speed.** Jellyfin uses the iGPU to transcode down
  to what the connection handles.

## Why Torrentio, and why an adapter

Spanish was the first language the server supported, and Torrentio and the adapter are in the
design because of it. The reasons below are written for `MEDIA_LANGUAGE=es` ([below](#language-and-quality)). With any other
language the adapter still makes Torrentio and AIOStreams usable as cached-torrent indexers. It
then passes release names as they are and looks up localized titles in the household's language.
Latin American Spanish (`es-419`) gets the `[SPANISH]` and `[LATINO]` tags, without Spain's
rules.

The adapter names no source. Torrentio searches the ones it chooses, or yours, in `TORRENTIO_OPTIONS`.

- **Prowlarr has no public Spanish film/series indexers.** Its Spanish entries are private
  trackers, and Real-Debrid can't cache private torrents anyway.
- **Torrentio** aggregates public sources, the Spanish-language ones among them, knows what
  Real-Debrid has cached, and still answers when a source itself can't be reached.
- **Torrentio's Spanish results can't be used directly.** Radarr searches by IMDb id, and the
  Spanish sites name releases without a year (`Piratas del Caribe En el fin del mundo [4Kremux
  2160p]…`). Radarr can't parse a film name without a year, so every Castilian release was
  dropped. Language is only given as a flag emoji.
- **The adapter (`services/torznab-torrentio/app.py`)** fixes exactly that. It speaks Torznab,
  looks up the year for the IMDb id and inserts it, turns the flags into `[SPANISH]` / `[LATINO]`
  tags, and adds 1000 seeders to releases Real-Debrid already has cached (so they pass the
  minimum-seeders check and win ties). Torrentio's flags list subtitle languages too, so a flag
  only counts when there are at most three, or when the name itself mentions Spanish. A Spain flag can be wrong
  too: it needs the name to say Spanish, dual or multi, unless `TORRENTIO_SPANISH_SOURCES` names the
  source.
- **Spanish names are matched by id, not by alias.** Sonarr has no local aliases (only a
  community list, one request per show), so Spanish-named releases ("Juego de tronos S01E01")
  used to be "Unknown Series". Both endpoints now attach the searched IMDb/TVDB/TMDB ids to
  results, which Sonarr and Radarr match to the title regardless of its name. Only results named
  exactly one of the title's names get the ids: English and original (Cinemeta, Sonarr's
  aliases) or Spanish (TMDB, through Seerr with `SEERR_API_KEY`). The sources sometimes list
  another show under an id ("Rick y Morty El Anime"), and those stay rejected. Series named the
  Spanish sites' way (`Rick Y Morty - Temporada 5 [HDTV 720p][Cap.501_512]…`,
  `1ª Temporada`) are renamed under the series' own title (`Rick and Morty S05E01-E12 [HDTV
  720p]…`) so Sonarr can read the season and episodes; anime is left alone.
- **Episode numbering.** Sonarr numbers episodes like TVDB; Torrentio, AIOStreams and Cinemeta
  like IMDb. Most shows agree. Where they don't (Money Heist: 15/16/10 episodes on TVDB, Netflix's
  13/9/8/8/10 on IMDb), the adapter pairs the episodes by release date and asks the sources for
  IMDb's numbers. A result is renamed back to Sonarr's numbers only when its number can't be a
  TVDB episode ("S04E02" is S02E10): "S03" is Part 3 for some groups and TVDB's season 3 for
  others, so ambiguous numbers are left for Sonarr. Packs named in IMDb's numbers don't import on
  their own (Sonarr reads the file names inside), and Prowlarr's text-search indexers can't be
  fixed this way, so such shows may need a manual import with each file assigned to its episode.
  TheXEM, which Sonarr uses for scene numbering, has no Money Heist entry.
- **Packs spanning several seasons** (`Rick y Morty (2013) Seasons (1-7) 720p (Spanish &
  English…)`, `S01-S08`, `Temporadas 1 a 5`) are how Spanish dubs often come, and Sonarr rejects
  them. For a season search, the adapter reads the file list of such packs that TorBox has
  cached and offers each as the searched season (`Rick and Morty S05 720p (Spanish & English…)`)
  with that season's size. Decypharr adds the whole torrent; Sonarr imports that season's files.
  Packs only Real-Debrid has, and packs with no file for the season, stay rejected.
- **Season packs from Torrentio** report the size of the file matching the first episode, so
  Sonarr rejected a Castilian pack as too small for its season and took single English episodes
  instead. On a season search the adapter reports one file times the pack's episodes.
- **AIOStreams** supplements Torrentio with the other sources its setup turns on. The
  homeserver has its own AIOStreams setup, kept in `config/aiostreams/homeserver.json` (which names
  no source: the person lists theirs in `local/aiostreams-presets.json`) and pushed by `make aiostreams-init`, separate from
  the setup of any player app (Nuvio, for example). It filters almost nothing beyond "cached only", since
  Sonarr/Radarr do the choosing. Its manifest is stored privately in `AIOSTREAMS_MANIFEST_URL`.
  The adapter's `/aiostreams/api` endpoint requires structured confirmation that each torrent
  is cached on TorBox or Real-Debrid (private-tracker torrents only on TorBox, which serves them
  from its cache), translates audio languages separately from subtitles, and preserves
  season-pack identities. AIOStreams lists a torrent once per source; when one of them read the
  file's audio tracks, its languages win over name parsing ("MULTi") and Torrentio's flags. Prowlarr syncs it to Sonarr/Radarr with RSS disabled and
  automatic/interactive searches enabled. Both adapters advertise anime category 5070 and
  resolve absolute episode queries using Sonarr’s unique title/ID and episode mapping. Torrentio
  flags never become audio-language tags for anime: Sonarr sends the anime category with every
  series search, so the adapter asks Sonarr whether the series is anime.
- **Anime packs.** Long anime is mostly cached as packs ("Bleach (Season 1 & 2)", "001-366"),
  which Sonarr reads as the whole series and rejects for a single episode. For an absolute
  anime search, both adapters name the matching file of a pack as the requested episode
  (`Bleach - 025 [<pack name without its episode ranges>]`) with the file's size, but only when
  the file name itself shows that episode under the series' own title. Recuts, sequels with
  their own season alias, and other episodes keep the pack name. Decypharr still adds the whole
  pack, so Sonarr may import every episode in it, monitored or not (they are symlinks).

## Language and quality

What the server prefers is a setting, not a fixed policy. Three keys in `.env` describe the
household (`scripts/language.py`), and `./homeserver init` asks for them:

- `MEDIA_LANGUAGE` is the language the household watches in, one of the 27 codes that
  `.env.example` lists. Audio, subtitles and film information follow it. Unset means English.
- `MEDIA_COUNTRY` is two letters, for ratings, release dates and what is popular. Unset means the
  language's own country.
- `MEDIA_AUDIO` is `dubbed` (the default) or `original`. `dubbed` prefers releases in the
  language and falls back to the original audio. `original` prefers no language and plays the
  original audio with subtitles in the language.

| Content | Audio | Subtitles | Resolution |
|---|---|---|---|
| Movies & series | the household's language, the original audio as a fallback | in the language, only when the audio isn't | 1080p preferred, **upgrade to 4K** when it's available and cached |
| Anime | **original (Japanese)**; with `es`, plus a Spanish dub when there is one (Castilian, else Latino) | in the language | same |

Every language gets a movie and series profile named "1080p + 4K": releases in the language first,
then 4K over 1080p, any language accepted, no remuxes or SD. `es-419` and `pt-BR` score their
own dub first (1000) and the other variant of the language second (500). With
`MEDIA_AUDIO=original` the profile scores no language.

Spain's Spanish watched dubbed (`MEDIA_LANGUAGE=es`) is the example the rest of this section
describes. It was the first language the server was built for, and it has rules that no other
language has yet: Castilian over Latino, no dub in a third language, and a later search for a dub
that was not there at first. For every other language those extra rules are off (the runbook's
[Language and country](runbook.md#language-and-country) lists what is not there yet).

How the `es` rules are enforced (custom formats and profiles created by `scripts/arr-init.py`):

| Custom format | Matches | Score |
|---|---|---|
| Castellano | language parsed as Spanish, and the name isn't `LAT-SPA` | +1000 |
| Castellano (explicit) | the name says "Castellano", or is a Spanish site's `[Cap.703]`, or the adapter read a track titled Castilian (`[CASTELLANO]`) | +200 |
| Spanish unverified | the adapter read the file's one Spanish track and its title says just "Spanish" (`[SpaUnverified]`) | −500 |
| 2160p | resolution | +100 |
| 1080p | resolution | +50 |
| Multi audio | `MULTI` / `DUAL` | +20 |
| Latino only | name says Latino (`[LATINO]`, `LAT-SPA`…) and nothing marks it Castilian | −10000 in the movie/series profile (never accepted) |
| 4K remux fallback | parsed 2160p Blu-ray remux quality | −500 |
| Brazilian dub | `Dublado` / `Dublada` | −10000 (never accepted) |
| Foreign dub | movie/series profile: another dub language (`ITA`, `FRENCH`, `NL`, `German Dub`, `Gesproken`…) after the year, resolution or episode, or named as a dub; not the title's original language (Bicycle Thieves in Italian is fine); no English, Japanese, `MULTI`/`DUAL`/`DL`, Spanish or multi-subs in the name | −10000 (never accepted) |
| Dutch dub | movie/series profile: `NL` after the year, resolution or episode, or `Gesproken`, with no English, Spanish or second track; the *arrs read `NL` as an unknown language, which "Foreign dub" counts as original | −10000 (never accepted) |
| SD | 480p or 576p (SDTV, 480p WEB) or DVD, which Radarr gives no resolution | −500 |
| Full disc | `FullBluRay` / `FullUHD`: a folder of disc pieces that Radarr can't import | −500 |
| Anime Castellano dub | anime profile only: a dub (`MULTI` / `DUAL` / `Multi-Dub`, or audio listed with Japanese: `ESP-JAP-CAT`), a Spanish audio token (not `SUB-ESP`), and not Latino unless Castilian is named too (`ES/LAT`, `[SPANISH] [LATINO]`) | +300 |
| Anime Latino dub | anime profile only: Latino and a dub as above (`LAT.JAP.ENG`) | +150 |
| Anime Spanish subs | anime profile only: `[SubsES]`, added by the adapter when AIOStreams read a Spanish subtitle track in the file | +150 |
| Latino without original audio | anime profile only: Latino, no dub marker, nothing marks it Castilian | −10000 (never accepted) |
| Anime foreign dub | anime profile only: another dub language in the name (`ITA`, `German`, `VF`, `RUS`…, not `SUB ITA` or a multi-subs list), no dub marker or Japanese, no Spanish | −10000 (never accepted) |
| Proven group (Spanish / anime) | the release group's record in this library, filled weekly by arr-recovery: 10+ files and 90%+ of them as their names claim (Spanish audio; for anime, Spanish subtitles in the file) | +50 |
| Problem group (Spanish / anime) | the same record: 10+ files with under 20% as claimed (one group's "MULTi" was Polish, another's French), or 5+ grabs with under 30% imported | −50 (a last resort: above the minimum of −100) |

- **Changes are scored against real names first.** A test scores the names this library has
  grabbed or kept with the rules as they are now and lists each one whose result changed, with how
  its grab ended, so a fix for one release shows what else it moves before it reaches the server.
- **Language beats resolution.** All accepted qualities sit in one group, so the score decides.
  A Castilian 1080p (1050) beats an English 4K (100). Within the same language, 4K beats 1080p
  and 1080p beats 720p, so a Castilian 720p is replaced when a Castilian 1080p shows up.
- **A Castilian DVDrip beats English HD.** SD is accepted, but its −500 keeps an SD release
  without Castilian audio below the minimum of −100, so it is never grabbed. A Castilian SD (500)
  beats an English 4K (100), and a Castilian 720p or better replaces it.
  Propers and repacks are set to **Do Not Prefer**, so a fallback REPACK cannot block a
  higher-scoring Spanish replacement.
- **One anime file for two kinds of viewer.** Some viewers watch anime in Japanese with Spanish
  subtitles, and others in the same house prefer a Spanish dub, Castilian or else Latino. A release carrying the
  Japanese audio and a dub suits both, since each Jellyfin account picks its own audio language:
  Castilian dub (300) beats Latino dub (150), which beats subtitles alone: Spanish subtitles read from
  the file (150, tagged `[SubsES]` by the Torrentio/AIOStreams adapter, since Sonarr can't see
  subtitles) and a "Multi-Subs" name (100, which often holds no Spanish). A Latino
  dub next to the Japanese audio is not a wrong dub for anime; Latino alone still is. Anime that is
  wanted dubbed in Castilian only goes in the movie/series profile instead. Series or films tagged
  `dub-es` in Sonarr/Radarr are searched again like the movie/series profile until a file has a
  Spanish track: weekly, monthly after four searches. A Sonarr season short of a dub only is first
  looked up weekly with one request to the adapter (AIOStreams, the `[SPANISH]`/`[LATINO]` tags from
  its track lists), and searched in full when that finds something (for the first four searches) or
  monthly, which also covers the other indexers. A lookup that fails counts as found. Files can't say which Spanish track is Castilian, so with both in one file
  Jellyfin plays the default one.
- **No downgrade of a dubbed anime file.** Hand-picked releases often name no dub and score 0, so
  Sonarr would replace them with a Japanese-only `[SubsES]` release. `arr-recovery` refuses (and
  remembers) such a grab when any episode it covers already has a file with Japanese and Spanish
  audio and the release name shows no dub, even if it also brings missing episodes: a whole-series
  batch replaces every episode it scores above. If Sonarr can't answer, the grab goes through.
- **Latino is matched on the name.** The \*arrs don't recognise "LATINO" as a language, read
  "LAT" as Latvian, and report "LAT-SPA" as plain Spanish.
- **Fallback.** A release with only the original audio scores 0 and is accepted when nothing
  better exists; Bazarr then fetches Spanish subtitles. A Castilian release replaces it when one
  shows up later: the indexers have no feed, so `arr-recovery` searches again once a week (after
  a day's grace) for each monitored season and film in the movie/series profile whose files have
  no Spanish audio, one search per app per scan. The audio tracks tagged in the file decide when
  there are any (a release named Castilian can hold only English); untagged files, common in AVIs
  and Spanish-site releases, go by the release name. The same weekly search replaces a wrong dub
  imported before the rules caught it (Latino or Brazilian, in any profile) and anime without a
  Japanese track. A Brazilian dub sold as "DUAL" (Portuguese plus one other track, no Spanish,
  in a title that isn't Portuguese originally) is caught by its tracks after import, and the
  release it came from is marked failed once, so the weekly search can't grab it again. After four searches without a better release, it reports the titles once (log
  line `upgrade report:` and the alert webhook, if set); searching goes on. The Homepage
  dashboard's **Audio upgrades** tile, in the folded Automation group, lists every season and film
  still waiting and how many searches it has had (`arr-recovery`'s `/spanish` endpoint).
- **Weekly library check.** Once a week `arr-recovery` sends one ntfy message with only what
  needs a person: titles still without a better release after four searches, titles with a
  tagged Spanish track whose release name doesn't say Castilian (software can't tell Castilian
  from Latino; a listen can), and files Sonarr/Radarr never managed to analyse. Each title is
  listed once; with nothing new, nothing is sent. Also once a week, it reads a piece of every
  file through the debrid mount, one at a time, and the digest lists the episodes and films that
  won't play: Decypharr's stored links go stale (an I/O error while the debrid service still has
  the file), which its own repair check doesn't see, and a Decypharr restart fixes. These are
  listed after every check that finds them. A check is thrown away and repeated six hours later
  when a debrid provider was down during it, Decypharr restarted, or most files failed. The
  third in a row is reported whatever it finds. The digest also names the torrents on the
  debrid that nothing in the library plays, under whichever name the library's link uses.
- **Availability.** Automatic requests use content cached on TorBox or Real-Debrid. Torrentio filters out
  uncached streams, and Decypharr rejects uncached torrents from other indexers. This avoids
  waiting indefinitely on stale seeder counts. Language scores still decide among eligible
  cached releases; the quality and size limits still apply.
- **Recovery.** Sonarr/Radarr connect through `arr-recovery` to Decypharr. Real-Debrid's permanent
  refusals are remembered by hash even when the download never enters the queue: the adapter
  stops offering such a release when Real-Debrid is the only provider that has it cached, and
  with Real-Debrid as the only provider set up the release is blocked permanently.
  Temporary failures expire after a cooldown; retries scan missing monitored, released content
  every 5 minutes with an initial grace period, a limit of two search commands per app per scan
  (the due episodes of one season share a command) and six attempts per item. Queued downloads,
  active searches and existing playable files are excluded, stuck downloads included (searching
  past a stuck pack only grabs another pack of the same episodes). After a day, a download whose
  files the *arr can't read is removed and blocklisted (left in the debrid client, so episodes
  already imported from it keep working), and one stuck because the file on disk is already
  better is removed after half an hour and blocklisted, without a blocklist if part of it came in; the rest wait for a person or the download agent. Budgets and rejected hashes persist across restarts. Quality/language rules still
  apply, so recovery does not guarantee that an acceptable available release exists.
- **"Spanish" isn't always Castilian.** A bare `ES` / `Spanish` tag on an international release
  can be a Latino dub. That's why the explicit word scores extra. The same goes for a file's
  tracks: their language code (`spa`) is the same for both dubs, so the adapter reads the titles
  AIOStreams passes on. A lone Spanish track titled just "Spanish" ("Español", "španělština") in a
  release that doesn't say Castilian scores about 550: above original audio, below anything that
  says Castilian (one group's 14-language series packs were Latino this way). The weekly
  library check searches again for files whose one Spanish track sits among four or more
  languages ("Spanish may be Latino").
- **4K.** 2160p WEB/BluRay encodes are allowed. Cached **4K remuxes are a Spanish-audio
  fallback** in the movie/series profile: a Spanish remux scores 600–820, below every Spanish
  encode (1000+) but above original-audio encodes (0–120). Non-Spanish remuxes score below the
  minimum of zero and are rejected. Anime retains its existing quality policy. Remuxes can
  require substantially more bandwidth from Real-Debrid, even when Jellyfin transcodes the
  output; playback should be tested on the clients and the host that will play them.
- **Anime** has its own folder and profile ("Anime - original audio"): +100 for releases that
  bundle subtitles in several languages (usually including Spanish), +300 for a Castilian dub
  and +150 for a Latino one, both alongside the original audio. A Spanish-only dub gets no bonus.
  Seerr routes anime requests to that folder and profile automatically.
  Bazarr always fetches Spanish subtitles for anime (Sonarr tags anime series, and the tag picks
  the "Español (anime)" profile), even when the file has a Spanish dub. Anime films use the same
  profile and stay in the films folder: Radarr tags Japanese animation, Bazarr reads that tag,
  arr-recovery moves tagged films off the Spanish profile, and each is searched again until it has
  a Spanish dub. The guard against losing a dub covers them too.
  **Caveat:** Spanish anime subtitles are scarcer than English. Bazarr's best Spanish sources
  (OpenSubtitles.com, SubX) need an account or an API key.
