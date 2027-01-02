# Runbook

How to set up each module, restore it, and fix it when something is wrong. The README covers the
install itself, and [cli.md](cli.md) is the command reference.

- [Before you install: Tailscale](#before-you-install-tailscale)
- [Modules](#modules): one section each, from `./homeserver enable <module>` to "it works"
- [Restoring](#restoring)
- [Troubleshooting](#troubleshooting)
- [Running the server](#running-the-server): updates, the status panel, sharing Jellyfin, moving to
  another machine, uninstalling
- [examples.md](examples.md): optional recipes built on the modules

**How to read the commands.** They are for bash, run in the repo's folder as your normal user,
never with `sudo` unless the line says so. Names in capitals such as `APPDATA_DIR` are settings in
`.env`. `init` put every folder inside one data folder, `DATA_DIR` (`/srv` when you can write
there, else `~/homeserver-data`): the apps' data is in `APPDATA_DIR` (`DATA_DIR/appdata`) and the
first backup repository in `BACKUP_DIR` (`DATA_DIR/backups`). A block that needs one starts by
reading it:

```sh
APPDATA_DIR=$(./homeserver env get APPDATA_DIR)
```

An address like `https://vault.<tailnet>` stands for `https://vault.tail1234.ts.net` with your own
Tailscale network name. `./homeserver urls` prints the real ones.

## Before you install: Tailscale

You need a [Tailscale](https://tailscale.com) account, which is free for personal use. Install the
Tailscale app on your phone and computers and sign in with that account on each. The server does
not need the app: each service joins your network by itself, with the key from step 3.

1. **DNS** (<https://login.tailscale.com/admin/dns>):
   - Make sure **MagicDNS** is on.
   - Click **Enable HTTPS Certificates**. Without them every address shows a certificate warning.
   - Note the **tailnet DNS name** (like `tail1234.ts.net`). `./homeserver init` asks for it.
2. **Access controls** (<https://login.tailscale.com/admin/acls>). Optional, and worth it: a tag
   for the services, so their keys never expire and they can't reach your devices. In the policy
   file, add or extend:

   ```jsonc
   "tagOwners": {
     "tag:homeserver": ["autogroup:admin"],
   },
   ```

   Then replace the default allow-all `grants` with these, and add `tests`:

   ```jsonc
   "grants": [
     // Your own devices (phone, laptops, the server host) reach everything.
     {"src": ["autogroup:member"], "dst": ["*"], "ip": ["*"]},
     // People you share a node with (Jellyfin) only get HTTPS on it.
     {"src": ["autogroup:shared"], "dst": ["tag:homeserver"], "ip": ["tcp:443"]},
     // Nothing for tag:homeserver as a source: services answer, they never call your devices.
   ],
   "tests": [
     {"src": "<your login email>", "accept": ["tag:homeserver:443", "<server host's tailnet IP>:22"]},
     {"src": "tag:homeserver", "deny": ["<your laptop's tailnet IP>:22", "<your phone's tailnet IP>:443"]},
   ],
   ```

   With the default "everything reaches everything", a compromised service could reach your
   laptop and phone. With these grants it can't. The services talk to each other inside Docker,
   not over the tailnet, so nothing else changes. The tests make Tailscale refuse a policy that
   breaks them. Leave the default `ssh` section as it is.

3. **Auth key** (<https://login.tailscale.com/admin/settings/keys> → *Generate auth key*):
   - **Reusable:** on
   - **Ephemeral:** off
   - **Tags:** `tag:homeserver`, if you did step 2
   - **Expiration:** the maximum (90 days)

   `./homeserver init` asks for this key and saves it in `APPDATA_DIR/tsdproxy/authkey` without
   showing it. Services that already joined keep working after the key expires. A fresh key is
   needed only to add a *new* service after that: `./homeserver env set TS_AUTHKEY -` saves it
   (hidden typing), then `./homeserver up`, which restarts TSDProxy to read it.

   A key without a tag works with no change to the access controls. Each service then signs in as
   you, reaches your other devices like any device of yours, and must be signed in again when its
   node key expires (180 days, unless you turn key expiry off for it in the admin console).

Then install as the README says, under "Install".

## Modules

Every module is turned on the same way:

```sh
./homeserver enable photos      # adds the module, and any module it requires
./homeserver doctor             # says what is still missing, with the command that fixes it
./homeserver up                 # starts it
./homeserver setup photos       # configures it through its API; safe to run again
```

`./homeserver setup --list` shows each setup step and why any is skipped. `./homeserver modules`
lists the modules and which are on. To turn one off: `./homeserver disable photos`, then
`./homeserver up --remove-disabled`. Its data stays in `APPDATA_DIR`, and enabling it again
carries on from there.

Each section below says what the module is, what `setup` does for you, what is left for you, how
to check that it works, and what commonly goes wrong. `setup` ends with how to sign in to each app
the first time, and `./homeserver urls` prints it again. Passwords that `setup` made are in `.env`:
`./homeserver env get JELLYFIN_PASSWORD` prints one.

### Use what you already have

You don't have to take every part as it ships. This is what can be swapped today, and what can't.

| Instead of what ships | Can you? | How |
|---|---|---|
| An app of your own | Yes | `./homeserver new <name> --image IMAGE --port PORT`, then `enable <name>`, `doctor` and `up`. It gets an address like the others (docs/cli.md, "new"). |
| Another password manager, photo app or to-do app, or none | Yes | Leave that module unticked. No other module needs it. |
| Your own indexers | Yes | Add them in Prowlarr at `https://prowlarr.<tailnet>`. See "Your own indexers" under Requests below. |
| A different port, folder or setting of a shipped service | Yes | `compose.override.yaml` in the repo's root, which Docker Compose merges by itself. `scale: 0` on a service there turns that one service off. |
| Another debrid provider than TorBox or Real-Debrid | No | The installer, `setup` and `doctor` know only these two keys. |
| A Jellyfin or Plex you already run | No | Requests needs Movies & series, which runs its own Jellyfin, and `setup` connects Seerr, Sonarr and Radarr to that one. |
| Another way in than Tailscale | No | By design: each app's address is on your Tailscale network, and the few ports open on the machine (SECURITY.md lists them) are not a way in to the apps. For one device that can't run Tailscale, see docs/examples.md. |

### Where your media goes

The media folders can be plain folders on the server's disk or a drive of its own (exFAT works). These
are the paths that `.env.example` sets:

```
/srv/media                     MEDIA_DRIVE
├── library/                   what the media apps read
│   ├── movies/                MOVIES_DIR: Jellyfin
│   ├── series/                SERIES_DIR: Jellyfin
│   ├── anime/                 ANIME_DIR: Jellyfin
│   ├── music/                 MUSIC_DIR: Navidrome
│   ├── books/                 BOOKS_DIR: Kavita reads, Shelfmark writes
│   ├── manga/                 Kavita
│   ├── manga-color/           optional, colour editions: Kavita
│   ├── manga-downloads/       MANGA_DOWNLOADS_DIR: Kavita reads, Suwayomi writes
│   └── galego/                optional, a regional-language library (examples.md)
├── photos/                    PHOTOS_DIR: Immich reads; backed up
├── documents/                 DOCUMENTS_DIR: Files; backed up
└── anything else              never mounted into a container
```

- **File names** in `library/` follow what Jellyfin expects:
  `Title (Year)/Title (Year) [quality].ext` and `Show (Year)/Season 01/Show - S01E01 - Title.ext`.
  With Requests on, Radarr and Sonarr rename files that you import, and show you the new names first.
- **What Requests adds** isn't here. It goes to `LIBRARY_DIR`, which needs a Linux filesystem such as
  ext4, because exFAT can't hold links. Jellyfin shows both under one library.
- **exFAT has no journal**, so a power cut or an unplugged drive can damage it. Only `photos/` and
  `documents/` have a backup.

### Language and country

`MEDIA_LANGUAGE` in `.env` sets the language of the audio, the subtitles and the film info. It is
English when unset, and `./homeserver init` asks for it. There are 27 languages, among them `es`
(Spain's Spanish), `es-419` (Latin America), `pt` (Portugal's) and `pt-BR`. `.env.example` lists
them, and `./homeserver doctor` reports any other value as an error.

- `MEDIA_COUNTRY` (two letters) sets the country for ratings, release dates and what's popular,
  apart from the language: `en` with `GB`, `de` with `AT`.
- `MEDIA_AUDIO=original` is for watching the original audio with subtitles in your language.

Every language gets a plain profile that prefers releases in it (`scripts/language.py`,
`scripts/arr-init.py`). Spanish (`es`) adds more rules: Castilian over Latino, no foreign dubs,
Spanish subtitle sites, Torrentio's Spanish streams first and their tags, and weekly searches for a missing Spanish dub ([requests.md](requests.md#language-and-quality)).

Not there yet:

- For every language but Spain's Spanish, a later search for a dub that came out after the first
  download, and the refusal of dubs in a third language.
- Anime dubbed and not in Japanese.
- A second subtitle language.
- The server's own messages in a language other than English.

After a change, run `./homeserver up`, then `./homeserver setup`. Jellyfin's libraries and users
keep the language they were made with: change those in Jellyfin's dashboard.

### Access and the dashboard (`core`)

**What it is.** Always on. [TSDProxy](https://github.com/almeidapaulopt/tsdproxy) gives each
service its own address on your tailnet, `https://<name>.<tailnet>`, with a real certificate.
[Homepage](https://gethomepage.dev) is the dashboard at `https://home.<tailnet>`, with a tile for
each app you turned on. At the top, **Coming up** lists the next episodes and films that Sonarr and
Radarr follow (the `automation` module). Without them it isn't there. The apps you open every day come
next. The ones that keep the server going (**Automation**, **System** and the **Admin** links) are at
the bottom, folded: click a name to open its group. Days and hours are those of the device you look
at it on, with a 24-hour clock.

**Left for you.** The Tailscale settings above, and the network name and key that `init` asks for.

**Check.** After `up`, `docker compose logs tsdproxy` shows it bringing up the `home` node, and a
machine called **home** appears in the Tailscale admin console within a minute. While an app
joins for the first time, the log repeats `NeedsLogin state without an auth URL. This indicates
stale tsnet state` for a few seconds and then says `AuthLoop: state is Starting; done`: that is a
normal first start, and nothing to fix. On a computer of yours, `https://home.<tailnet>` shows the
dashboard with a valid padlock. The first load of each address can take 30 seconds while its
certificate is issued, and a browser or app that gives up meanwhile opens it when you try again.
Then try the phone with Wi-Fi off (mobile data, Tailscale connected).

**Goes wrong.** A missing or mistyped key, and HTTPS certificates not turned on: see
[Troubleshooting](#addresses-and-tailscale).

### Movies & series (`media`)

**What it is.** [Jellyfin](https://jellyfin.org) at `https://jellyfin.<tailnet>`: a streaming app
for the films and series in `MOVIES_DIR`, `SERIES_DIR` and `ANIME_DIR`, which it reads and never
changes.

**What `setup` does.**

- Creates the admin user (`JELLYFIN_USER` and `JELLYFIN_PASSWORD` in `.env`), so there is no
  first-run wizard.
- Creates the libraries **Movies**, **Series** and **Anime**, and with Requests on adds the debrid
  library to each.
- Sets the metadata language and country from `MEDIA_LANGUAGE` and `MEDIA_COUNTRY`, and the
  playback preferences: audio in your language first, subtitles in it only when the audio isn't,
  and track choices remembered per series. `MEDIA_AUDIO=original` plays the original audio with
  subtitles instead. With dubbed audio, a file with both Spain's and Latin America's Spanish (or both
  Portugueses) starts in yours within minutes of arriving, going by the tracks' titles: a timer that
  `bootstrap` installs sees to it. The other one stays in the player's list, and a track you pick by
  hand is remembered.
- Turns on hardware transcoding on `QSV_DEVICE` when the machine has an Intel iGPU (Quick Sync) or
  an AMD one (VA-API), with HDR to SDR tone-mapping. Without one, Jellyfin transcodes on the CPU.
  It asks the chip which formats it decodes, and leaves the others to the CPU (AV1 on an Intel
  older than the 11th generation). Run again, it turns off any format the chip lacks.

Two optional steps, each of which restarts Jellyfin once (about a minute without playback):

```sh
make jellyfin-skip-intro   # Skip Intro and Skip Credits buttons (also: ./homeserver setup media --all)
make jellyfin-metadata     # episode titles from TheTVDB beside TMDB, which long anime needs
```

Skip Intro takes its times from chapters named like "Opening" or "Credits", and from
SkipMe.db, a shared list matched by the title's ID and the
file's length. The IDs of what is in your library go to that service; sharing your own times back
is off. A title neither source knows gets no button. Each user can set a segment type to skip by
itself in **Settings → Playback → Media Segments**.

**Left for you.**

- Put films in the folders, named the way Jellyfin expects: `Title (Year)/Title (Year).mkv` and
  `Show (Year)/Season 01/Show - S01E01.mkv`.
- Install an app and sign in with the address above and your Jellyfin user. [phone.md](phone.md)
  has the phone apps of each module. Jellyfin 12 turned off old-style logins, so use a recent
  app: the official Jellyfin app, [Fladder](https://github.com/DonutWare/Fladder) or Streamyfin.
  The device needs Tailscale connected.
- Other people get their own user: see [Sharing Jellyfin](#sharing-jellyfin-with-friends-and-family).

**Check.** Play something on the phone and open **Dashboard → Activity** in Jellyfin.
**Transcoding** with *(HW)* means the graphics chip does the work. **Direct playing** means no conversion was
needed, which is also fine.

**Goes wrong.** Transcoding fails on a machine whose render device has another name or group:
see [Troubleshooting](#movies--series).

### Music (`music`)

**What it is.** [Navidrome](https://www.navidrome.org) at `https://music.<tailnet>`: the music in
`MUSIC_DIR`, read-only, rescanned every hour, for any Subsonic app.

**What `setup` does.** Creates the admin user (`NAVIDROME_USER` and `NAVIDROME_PASSWORD`).

**Left for you.** Copy music into `MUSIC_DIR` by hand: there is no music manager. Then point an
app at the address with that login, such as [Symfonium](https://symfonium.app) on Android or
[Feishin](https://github.com/jeffvli/feishin) on a computer (server type **Navidrome**). With the
`music-requests` module you need no other app: Soulbeet plays this library too.

Android Auto hides apps that didn't come from the Play Store. To allow one once: open the Android
Auto settings on the phone, tap **Version** about ten times to unlock developer mode, and turn on
**Unknown sources** in **⋮ → Developer settings**.

**Check.** An album you copied shows up within the hour, or at once with **Settings → Scan
library**.

### Music requests (`music-requests`)

**What it is.** [Soulbeet](https://github.com/terry90/soulbeet) at `https://soulbeet.<tailnet>`:
search a track or an album, and it downloads it from Soulseek through
[slskd](https://github.com/slskd/slskd), tags it with beets and files it under
`MUSIC_SOULBEET_DIR/<your user>`. Navidrome shows that folder beside your own music, so a request
plays in the same apps. It needs the `music` module, and it is off unless you name it:
`./homeserver enable music-requests`. Use it for music you have the right to download.

Soulbeet is a player as well: its page and its Android app stream the whole Navidrome library, your
own music included, with a queue, playlists, tracks kept for offline and Android Auto. The Android
app is the APK attached to each of [its releases](https://github.com/terry90/soulbeet/releases);
point it at `https://soulbeet.<tailnet>`.

**What `init` asks.** A Soulseek user name and its password. Soulseek has no sign-up page: a name
nobody uses becomes yours the first time it signs in.

**What `setup` does.** Soulbeet starts with an admin whose password is `admin`. `setup` replaces it
with one of its own and saves it as `SOULBEET_ADMIN_PASSWORD`. It then has Soulbeet make
Navidrome's library for each person's folder: without it a request is downloaded and filed, and
Navidrome never lists it.

**Left for you.** Sign in with your music account (`NAVIDROME_USER` and `NAVIDROME_PASSWORD`). The
`admin` user is only for Soulbeet's settings. When someone else signs in to Soulbeet for the first
time, run `./homeserver setup` again: it makes their library in Navidrome.

**Sharing, optional.** Out of the box you share nothing and nobody can connect to you, which works,
but many Soulseek users serve people who share first: a download can wait in a queue until Soulbeet
gives up on it after 15 minutes. Two keys in `.env` change that, then `./homeserver up`:

- `SOULSEEK_SHARE_DIR`: a folder of music that other Soulseek users can download from you,
  mounted read-only. Share only what you have the right to share.
- `SOULSEEK_LISTEN_ADDRESS=0.0.0.0`: other users can connect to you. It also needs your router to
  forward TCP port 50300 to this server, the only port this module opens to the internet.

**A lossless copy, whenever it comes.** Soulbeet moves on from a source that keeps it waiting 15
minutes, so a FLAC that one busy person shares never arrives, and you get an MP3 from someone
quicker. To swap it later, on a host prepared with `bootstrap`:

```
scripts/music-upgrade.py want "Artist" "Title"
```

It finds that track among the music Soulbeet filed, queues up to three FLAC copies of the same
length in slskd, which waits in a queue for as long as it takes, and remembers it. Every 10 minutes
a timer looks: when one arrives, beets files it with Soulbeet's settings, the lossy copy is
deleted, the playlists and the star that had it get the new one, and the phone's media group says
so. A copy that turns out to be another track than its file name said is deleted and the
others are tried; at the third such copy the track is given up on, and the To do group says which
it was. A download that failed is queued again, and with nobody sharing a copy Soulseek is searched
again once a day. `scripts/music-upgrade.py status` lists what is wanted and where each download
stands; `forget "Title"` stops asking.

To have it done for all your music without naming tracks, set `MUSIC_LOSSLESS_ALL=yes` in `.env`.
The timer then wants every lossy track Soulbeet filed, and those it files later. It searches
Soulseek for three tracks every 10 minutes, so a few hundred tracks take a couple of days to go
through, and each is searched again a day after its turn while nobody shares a copy. A track you
`forget` stays forgotten until you `want` it again. A lossless copy weighs 30 to 70 MB.

**Each single under its release.** Soulbeet files a downloaded track as a single, and a single
matched on MusicBrainz, or filed with its own tags, has no album: Navidrome lists it under
"[Unknown Album]". A beets plugin of this module, `services/soulbeet/singlealbum.py`, looks such a
track up (on Beatport when the `beatport4` plugin is in your beets settings, then on MusicBrainz)
and gives it the album it first came out on, that album's artist and its cover. It takes only a
track of the same title, by an artist of the same name and of the same length; an edit or a remix
of a track is another track. A single that came with its album but no cover is looked up the same
way, and gets the cover of the release it finds when that release has the song's album name; the
rest of its tags stay as they came. For music filed before, on a host prepared with `bootstrap`:

```
scripts/music-albums.py                   lists the albums it found, and changes nothing
scripts/music-albums.py --apply           writes the albums that list showed
scripts/music-albums.py --apply --leave 12 34    the same, leaving songs 12 and 34 alone
```

The list also counts what else is wrong with the songs' tags, such as no artist or the artist
inside the title, and names the songs whose match has another title or artist. With
`--migrated FILE`, a list of paths of songs that came in some other way before Soulbeet, it
reports those songs apart from Soulbeet's.

`--apply` first copies Navidrome's database and the beets library beside themselves as
`before-albums-<time>.db`, and writes the tags in place: no file moves, so stars and playlists
keep their songs.

**In order, by itself.** Soulbeet files a track at a time, with the tags its source gave it, so the
tracks of one release can disagree: one EP came as "Disguised", "Disguised & FANK" and "FANK &
Disguised", three folders and three albums in Navidrome. Beatport also names a track's artists as
one "A, B", which Navidrome lists as an artist of its own. With `MUSIC_TIDY=yes` in `.env` the same
10-minute timer puts that in order:

- a track's artists become one name each ("A & B", with A and B as its artists);
- a title that starts with one of the track's artists loses it, as a video a channel uploaded
  comes: "Phil Berg — Iso" by "HATE & Phil Berg" becomes "Iso" by Phil Berg. A name in front
  that isn't one of the track's artists stays, since a title can have a dash of its own;
- the tracks with the same album title that share an artist get one album artist (the artist they
  all have, or Various Artists under `Compilations/` when they have none), and one date, label and
  track count;
- each track then moves to `album artist/album/`, numbered when its source gave the number.

Navidrome reads the new tags before any file moves, so plays, stars and playlists stay with each
song. A release with a track filed in the last half hour waits for a later pass, and nothing moves
while Soulbeet runs an import. Albums beets matched whole are left alone. `scripts/music-tidy.py plan`
prints what a pass would change, changing nothing; `run` does a pass now.

Covers follow a song that moved or whose tags changed. Navidrome would show its placeholder, a blue
record, the next time a player asked for that song's cover, and a player that keeps covers would
keep showing it. So each pass, and `scripts/music-albums.py --apply`, has Navidrome read those
covers again before any player asks.

**A playlist by its link.** Soulbeet's **Import Playlist** takes a Spotify, YouTube Music, Deezer
or ListenBrainz link, makes the playlist in Navidrome and downloads what your music lacks. A video
a person uploaded to YouTube comes with the channel as its artist and the real one in the title
("Reeko - Controlled Noise" by "OvKeS"), so Soulbeet doesn't find it. It also downloads again a
track you have under a name spelled another way ("Franz Jäger" for your "Franz Jager"). For a list
with either:

```
scripts/music-import.py "https://music.youtube.com/playlist?list=..." --dry-run
```

It prints the tracks whose artist it takes from the title and those it sends under the name your
music has them (same title words, same length within 3 seconds, a word of the artist in common);
without `--dry-run` it hands the list to Soulbeet's import. `--name "Name"` gives the playlist another name than the link's.

**A playlist that follows its link.** To keep adding to a list on YouTube Music, Spotify or Deezer
and have each new track downloaded and put in the playlist of your music, follow the link once:

```
scripts/music-sync.py add "https://music.youtube.com/playlist?list=..."
```

The list must be public or unlisted. A playlist of the link's name in Navidrome becomes the one
followed, and the link's tracks it already holds count as yours; `add` prints the others, which are
fetched next. `--name "Name"` follows it into a playlist of another name, and `--have-all` says
everything the link holds now is yours already. With no such playlist, the first pass makes it.
A timer looks at the links every 15 minutes. Tracks are only added: one you take off the link
stays in your music. The phone hears once per batch, in the media group: how many arrived lossless
and lossy, and which didn't arrive within two hours (search those in Soulbeet).
`scripts/music-sync.py list` shows the links and what still downloads; `remove "Name"` stops
following one. An install from before this needs `sudo scripts/bootstrap-host.sh` once for the timer.

From a phone, `music-share` at `https://music-share.<tailnet>` follows a link without a terminal:
paste it in the form, or install the page on Android (Chrome's menu, "Add to Home screen") and
pick it in the Share menu of a playlist in YouTube Music, Spotify or Deezer. The link is followed
within seconds, into the playlist of the list's name, and the phone hears it in the media group.
The page lists what you follow.

With `MUSIC_SHARE_SETS=yes` in `.env` (then `./homeserver up`) the page also takes a YouTube
video's link, meant for a DJ set whose tracks you want named, and leaves it in
`APPDATA_DIR/music-sync/inbox` as a `.set` file holding `https://www.youtube.com/watch?v=...`.
Nothing here reads those files: they are for a program of your own, which deletes each one it
has dealt with.

**Music requests from another app.** `music-share` also answers an app of your own, such as a desktop
panel. `GET /api/requests` says in JSON which lists are followed and what is still coming to each, the
links waiting or refused, and each better copy being looked for with a `state`: `downloading`,
`queued`, `none` (nobody shares it), `unsearched`, `wrong` (it was another song) or `unfiled`. It is as
fresh as the timers' last pass, which `checked` tells. `POST /api/links` takes `{"url": ...}`,
`POST /api/better` takes `{"id": ..., "do": "forget"}` or `"search"`, and `POST /api/followed` takes
`{"url": ..., "do": "unfollow"}` for a list or `{"url": ..., "do": "search", "id": ...}` for a track of it
that never arrived, each where its `can` lists it. An unfollowed list's playlist and music stay, and what
Soulbeet was already downloading for it may still arrive. All want `Content-Type: application/json` and an `Origin` that is the page's own address, and answer
204 when the order is taken, not when it is done. An install from before this needs
`sudo scripts/bootstrap-host.sh` once for the orders to be done at once; without it they wait for the
next pass, 10 minutes at most.

**Check.** Ask for a track: it shows in Soulbeet's downloads, then in Navidrome after its next scan.

**Goes wrong.** Searches that find nothing: slskd couldn't sign in to Soulseek. `docker logs slskd`
says why; a name that someone else has answers `INVALIDPASS`. Set another with
`./homeserver env set SOULSEEK_USERNAME -`, then `./homeserver up`.

### Friends (`friends`)

A form for people you know, and a page for you to answer. You send a link; your friend picks a user
name and what they'd like (films and series, asking for new titles, books and manga); your phone tells
you, and you approve all of it, part or none. Within a minute the server has made their Jellyfin, Seerr
and Kavita accounts, and the same link shows them the steps, Tailscale's invites and their passwords.

**What is on the internet.** One page, `https://join.<tailnet>`, through Tailscale Funnel, because a new
friend isn't in Tailscale yet. Without an invite link it shows nothing. It holds no app's key and its
network has no way out, to your apps, to the server itself or to the internet: it leaves the request in a folder, and
`scripts/friends.py`, on the server, makes the accounts. What a friend gets is stored locked with their
link's code, which goes after the `#` of the address, where no proxy or log sees it. Your page,
`https://friends.<tailnet>`, and every app stay inside the tailnet, and the page lets in only
`FRIENDS_OWNER`, the account you sign in to Tailscale with. The record of who has what, with the passwords
of their first week, is in `appdata/friends/accounts`: only the server and the backups read it.

**What to offer.** The form shows only the services whose invite link you have set (books, also with
`FRIENDS_BOOKS_DOOR`, below). Films, series and
requests stream through your debrid account, and both providers forbid sharing it: Real-Debrid suspends
accounts for it, and TorBox wants its written permission. Books and manga are read from your own disk.
To offer films without the debrid, keep some in a library of their own on the disk and name it in
`FRIENDS_JELLYFIN_LIBRARIES`.

**Before the first friend**, in Tailscale's admin page:

1. [Access controls](https://login.tailscale.com/admin/acls): let the form be public. Add this to the
   policy file, or `tag:homeserver` to the `target` of the `funnel` entry you already have. It only
   allows it: the form is the one service that asks for it.

   ```jsonc
   "nodeAttrs": [
     {"target": ["tag:homeserver"], "attr": ["funnel"]},
   ],
   ```

   The grant for `autogroup:shared` of [Before you install](#before-you-install-tailscale) must be
   there too, or friends get the machine and can't open it.
2. [Machines](https://login.tailscale.com/admin/machines): on **jellyfin**, **requests** and
   **kavita**, or only those you want to offer: **⋯** → **Share…** → **Reusable link**, and copy it.
   A link nobody has used stops working after 30 days.

Then turn the module on. `./homeserver init` asks for your Tailscale name and the three links; to set
one later:

```sh
./homeserver env set FRIENDS_OWNER -
./homeserver env set FRIENDS_INVITE_JELLYFIN -
sudo scripts/bootstrap-host.sh     # once: the timer that makes the accounts
```

**Its name and welcome.** `FRIENDS_NAME` is the title of the form and `FRIENDS_TEXT` your own line under
it, such as what's inside. Only someone with an invite link sees them. Each page is in English or Spanish, whichever the
browser asks for first, and in English if it asks for neither. A chat's preview of the link says no language, so it's in
`MEDIA_LANGUAGE`. Your line stays as you wrote it.

**Its look.** The drawing, the icons, the picture a chat shows and what it says (`preview.json`, in both languages) are in
`services/friends/look`. To have your own, put the files you change in a folder, with the same names, and mount it in both
containers from your `compose.override.yaml`; the rest stay as they are. `look.css` goes after the page's own styles, and the
browser's bar takes its `--bg`, written as `#rrggbb`. A `.woff2` or a picture beside it is served at `/<its name>`: the page
loads nothing from anywhere else. After a change, `docker restart friends-join friends-admin`.

```yaml
services:
  friends-join:
    volumes: [./my-look:/look:ro]
  friends-admin:
    volumes: [./my-look:/look:ro]
```

**Inviting someone.** On your page, write who it's for and send the link. It is for one person and works
for 14 days until it's filled in. Afterwards it is where they find their steps, so whoever has it can see
them: send it in private. The passwords go from it after a week.

**What they get.** The Jellyfin user of [Sharing Jellyfin](#sharing-jellyfin-with-friends-and-family):
it only watches, two streams at once. In Seerr, what they ask for is approved by itself, up to
`FRIENDS_REQUESTS_PER_WEEK` (`2,1`: two films and one season), and uses your debrid account. With
this module, approving films turns off Seerr's **Enable New Jellyfin Sign-In**, so nobody gets an account there
just by signing in: import other people yourself, in Seerr's Users. In Kavita,
they read and download. `FRIENDS_JELLYFIN_LIBRARIES` and `FRIENDS_KAVITA_LIBRARIES` limit which
libraries they see. Changing these is for the friends you approve from then on.

**A page of your own over the books.** If you have made one (a service on this server that shows Kavita's
library your way), set `FRIENDS_BOOKS_PAGE` to its name in the tailnet and `FRIENDS_INVITE_BOOKS_PAGE` to
its machine's invite link. Friends with books then get both invites, and **Open** takes them to
`https://<page>.<tailnet>/#<code>`, the code being their link's: the page can compare it with
`appdata/friends/links` to know who they are. Kavita's address, user and password stay below, for other
apps. The links you already sent change by themselves within a minute.

**The same page with nothing to install.** If you have put that page on the internet yourself, set `FRIENDS_BOOKS_DOOR`
to its address, `https://` and the name, with no path. The friend's link then starts with the books and an **Open** button to
`<address>/#<code>`, with no Tailscale. Films, series and requests keep their Tailscale steps below, and with
`FRIENDS_INVITE_KAVITA` set, Kavita's details stay under **To read in another app**. Without it books are offered all the
same. This only changes where the link goes: it opens nothing, and this server has no such page of its own. The page
must be one that knows each friend by their code and keeps Kavita and its key out of the internet's reach: never put
Kavita's own address here. Empty, the default, books stay inside the tailnet. If you empty it later, the
links already sent change within a minute: back to Tailscale's steps, or with no invite for the books either, they wait.

**Changing or removing.** On your page, under **Change what they have**, when you offer more than one thing. **Remove access** deletes the accounts this made,
and only those. The machine stays in their Tailscale, with nothing they can open: to take it away too,
Machines → **⋯** → **Share…** and remove them there.

`scripts/friends.py list` says who has what.

**Goes wrong.**

- The form doesn't open: `docker logs tsdproxy | grep join`. Without the `funnel` line in the policy,
  Tailscale refuses it. A new public name can take 10 minutes to work.
- "This page isn't yours": `FRIENDS_OWNER` isn't the name it shows. Set it and run `./homeserver up`.
- "Didn't work" on your page says which app failed. Fix it and press **Try again**.
- Nothing happens after you approve: `systemctl status homeserver-friends.path homeserver-friends.timer`.

### Books & manga (`reading`)

**What it is.** [Kavita](https://www.kavitareader.com) reads books and manga from the media
library without writing to it. On a phone with Tailscale, open `https://kavita.<tailnet>`.
E-readers without Tailscale use
`http://<KAVITA_LAN_IP>:5000` at home. [KOReader](https://koreader.rocks) can download from
Kavita's OPDS catalogue and sync your reading progress. To ask for more:

- [Shelfmark](https://github.com/calibrain/shelfmark) at `https://books.<tailnet>`: search for a
  book, open it and pick a copy in your language (`MEDIA_LANGUAGE`), as EPUB or PDF. It downloads
  into `BOOKS_DIR` as `Author/Title/Title.epub`, and an EPUB without a synopsis or genres gets
  them from Open Library, and loses a publisher's collection set as its series
  (`scripts/book-metadata.py`, which also takes a folder of books you already have).
  No download source ships with this server: choose yours in Shelfmark's settings. Until then it
  finds a book in the catalogue and has no copy of it to download.
- [Suwayomi](https://github.com/Suwayomi/Suwayomi-Server) at `https://manga.<tailnet>`: follow a
  manga from a source extension and download its chapters as CBZ into `MANGA_DOWNLOADS_DIR`.
  Sources behind Cloudflare go through FlareSolverr, the `flaresolverr` extra of Requests.
  Suwayomi is the `manga` extra, on with the module: `./homeserver disable manga` and
  `./homeserver up --remove-disabled` turn it off alone, and Kavita still reads the chapters it
  downloaded.

**Turn it on or off.** Choose **Books & manga** under **Films, series and music** in the installer
checklist. It's a separate module from **Movies & series** (Jellyfin). On an existing server,
run `./homeserver enable reading` and `./homeserver up` to start it. To turn it off, run
`./homeserver disable reading` and `./homeserver up --remove-disabled`.

**What `setup` does.** `make manga-init` adds the extension repositories in `MANGA_EXTENSION_REPO`
to Suwayomi and installs the extensions named in `MANGA_SOURCES`. None ships with this server, so
it leaves Suwayomi alone until you set them (step 5). It also makes Suwayomi check every series
you follow for new chapters, and download them by themselves only with `MANGA_AUTO_DOWNLOAD=true`.
With `KAVITA_API_KEY` set and a first chapter downloaded, it gives Kavita a library, **Manga
chapters**, on Suwayomi's downloads. `init` asks for `KAVITA_LAN_IP`, this server's address on the
home network: give it a fixed lease in the router, as the e-readers keep it.

**Library folders.** Kavita mounts `${MEDIA_DRIVE}/library` (`/srv/media/library` by default)
read-only at `/library`. Use the container paths in Kavita:

| Folder | Path in Kavita | What goes there |
|---|---|---|
| `books/` | `/library/books` | Ebooks, including Shelfmark downloads |
| `manga/` | `/library/manga` | Manga volumes |
| `manga-color/` | `/library/manga-color` | Colour editions |
| `manga-downloads/` | `/library/manga-downloads` | Chapters downloaded by Suwayomi |

Existing libraries that use these paths don't need to be added again. If you configured custom
folder locations, make sure the folders are visible under `/library` at the right paths before
updating. Kavita no longer uses `MANGA_DIR`, `BOOKS_DIR` or `MANGA_DOWNLOADS_DIR` as mount
sources. Shelfmark and Suwayomi still write to `BOOKS_DIR` and `MANGA_DOWNLOADS_DIR` respectively,
so keep those destinations inside the mounted library if you want Kavita to see the downloads.

Each library is a folder, with a folder for each series. Name manga
`<Series>/<Series> Vol. 01.cbz`, and books `<Author>/<Series>/<1 - Title>.epub`, or
`<Author>/<Title>/<Title>.epub` for a book on its own. Keep each series in one of the two manga
folders, so Kavita doesn't merge them. After you copy files in, scan that library:
**Library → ⋮ → Scan library**.

**Left for you.**

1. With Tailscale connected, open `https://kavita.<tailnet>`. The first account you create is
   the admin. You can also open `http://<KAVITA_LAN_IP>:5000` at home.
2. If the folder you want to add doesn't exist, create it on the server under
   `${MEDIA_DRIVE}/library` (for example, `/srv/media/library/manga-color`). As an admin, open
   **Server settings → Libraries → Add Library**. Enter a name and choose **Book** or **Manga**.
   Click **Next**, use **Browse for Media Folders** to select the folder under `/library` (a folder
   you just made shows up there without a restart), then
   click **Next** through the remaining tabs and **Save**. Suwayomi's chapters need no library of
   yours: `./homeserver setup reading` makes **Manga chapters** on `/library/manga-downloads/mangas`
   once a chapter is there (Kavita refuses to scan an empty folder).
   Follow the same steps to add a library later. You don't need to edit Compose or restart Kavita.
3. **Settings → Account → Auth Keys**: copy your key. Save it for `scripts/reader.py` and
   `make manga-init` with `./homeserver env set KAVITA_API_KEY -`.
4. On each e-reader, in KOReader (2025.08 or newer opens CBR):
   - **🔍 → OPDS catalog → +**: name `Kavita`, address `http://<KAVITA_LAN_IP>:5000/api/opds/<key>`
     (Kavita shows it whole under **Settings → Account → OPDS**), no user or password.
   - **🔧 → Progress sync → Custom sync server**: `http://<KAVITA_LAN_IP>:5000/api/koreader/<key>`,
     then **Log in** with any user and password (the key in the address is the login), and
     **Document matching method → Binary**. Turn **Sync automatically** on, so KOReader pushes your
     place as you read and pulls it when you open the book. If KOReader asks, let it turn on Wi-Fi
     for network requests: without that it doesn't sync by itself.
5. Choose Suwayomi's sources: `./homeserver env set MANGA_EXTENSION_REPO <index address>` (the
   extension repository you use, the address Mihon takes) and
   `./homeserver env set MANGA_SOURCES '<names>'` (comma-separated, as the repository lists them),
   then `./homeserver setup reading`. An extension brings a source per language, and a language
   with regional variants has one per variant (MangaDex has `es` for Spain and `es-419` for Latin
   America): browse your own first.
6. After your first chapter downloads, run `./homeserver setup reading` once more: it makes the
   **Manga chapters** library in Kavita.

Shelfmark's sources know a book's language but not its region, so
check the publisher when the variant matters. Whole volumes of a published edition come from
Shelfmark; Suwayomi's sources are mostly fan translations, chapter by chapter.

**Follow a manga.** Open `https://manga.<tailnet>`, **Browse**, pick a source in your language,
search the series and **Add to library**. Open the series and download the chapters you want.
Suwayomi looks for new chapters of the series you follow twice a day and lists them under
**Updates**; with `./homeserver env set MANGA_AUTO_DOWNLOAD true` and `./homeserver setup reading`
it also downloads them. An official source may keep only the latest chapters free, so a chapter
nobody downloaded in time is gone. Kavita scans once a night, so a chapter is under **Manga
chapters** the next morning, on the phone and on the e-readers like any volume; **Scan library**
shows it at once. Read there, not in Suwayomi: your place then syncs between devices.

**Read on your phone.** Connect to Tailscale and sign in at `https://kavita.<tailnet>`. To use
Mihon or KOReader instead of the web reader, copy your OPDS URL from Kavita's account settings.
Use `https://kavita.<tailnet>/api/opds/<key>` in the app. If the copied URL points to your home
network, replace its scheme and address with `https://kavita.<tailnet>`. Keep the OPDS and
progress sync URLs private. The key in each URL grants access to your Kavita account.

- **Mihon.** Open the Kavita extension, then tap the gear next to a Kavita source. Paste the
  full address into **OPDS URL**, save it, and restart Mihon. Open the source to browse your library.
  Kavita is also listed under **Settings → Tracking** as an enhanced tracker, which tracks the
  series you add to Mihon's library.
- **KOReader.** In the file browser, open **OPDS catalog** and add the HTTPS OPDS URL. To sync,
  open a book and set **Progress sync → Custom sync server** to
  `https://kavita.<tailnet>/api/koreader/<key>`. Tap **Log in** with any username and password.
  [Kavita v0.9.2 supports this URL](https://github.com/Kareadita/Kavita/blob/v0.9.2/Kavita.Server/Controllers/KoreaderController.cs)
  and uses the key to pick your account. For the same book on each device,
  download the same file from Kavita and use **Document matching method → Binary**. Turn
  **Sync automatically** on, and each device picks up where another stopped.

| | |
|---|---|
| ![Kavita's page for the manga Frieren: its cover, publisher, a summary in Spanish, genres, tags and the first six volumes](images/kavita-series.webp) | ![Mihon on a phone, browsing the Kavita source: five manga covers, among them Bleach, Chainsaw Man and Dragon Ball in colour](images/mihon-source.webp) |
| **A series in Kavita:** its volumes, summary, genres and tags. | **Mihon:** Kavita as a source, here the colour manga. |

**What syncs, and what doesn't.**

- **KOReader to KOReader, through Kavita.** Each device sends your page to Kavita as you read and
  asks for it when you open the book, for books and manga alike. It works for the files you
  downloaded from Kavita, which is how Kavita knows two devices have the same book.
- **Mihon to Kavita.** The tracker marks in Kavita the volumes you finish. It doesn't carry the
  page inside a volume, so a volume you start in Mihon doesn't open at that page in KOReader.
- **The browser** reads from Kavita itself, so it always has Kavita's place.

**A profile for books and one for manga.** A novel and a manga page want different settings, and
a phone and an e-ink screen do too. KOReader keeps its settings for books (EPUB) apart from those
for manga (CBZ and CBR), and its Profiles plugin can run a profile by itself when a file of one
kind opens. The phone, Kobo and Kindle this was set up on use these:

| | Phone | Kobo (colour e-ink) | Kindle (e-ink) |
|---|---|---|---|
| **Books**, in KOReader | Noto Serif at size 22, justified and hyphenated, line spacing 105% | The same at 110%, with the letters one step bolder | The same at 110%, half a step bolder |
| **Manga** | Mihon in **Long strip with gaps**: you scroll down, and a double page is split in two | KOReader: the whole page on screen, pages turn right to left, dithering on | The same as the Kobo |

The book values are KOReader's defaults for new books: set them in a book's bottom menu and hold
each one to make it the default. The manga profile is under **🔧 → Profiles**. Make one named
Manga, add the page fit, the page mode and **Invert page turn taps and swipes**, then set it to run
on book opening when the file's path contains `.cbz,.cbr`. In Mihon the reading mode is under
**Settings → Reader**.

**Send a volume to a reader.** `scripts/reader.py send kobo frieren 3` (or `kindle`) adds it to
Kavita's reading list named Kobo or Kindle. On the reader: **OPDS → Kavita → Reading Lists →
Kobo**, and download it. The series name is matched loosely (case, accents, apostrophes, small
typos); the number goes last.

**Check.** A book Shelfmark downloaded shows up in Kavita after its next scan (it watches the
folders), and KOReader lists it under **OPDS → Kavita**.

**Goes wrong.**

- A series shows up under the wrong name, or its volumes show up as chapters. Kavita takes the
  series and the volume from the `ComicInfo.xml` inside a CBZ, and from the file name when there is
  none. It reads `Series Vol. 03.cbz`. It doesn't know the Spanish `Tomo`, so `Serie - Tomo 03.cbz`
  becomes chapter 3 of a series called `Serie - Tomo`. Rename the files to `Series Vol. 03.cbz`, or
  add a `ComicInfo.xml` with `Series` and `Volume`, then scan the library.
- Two editions of one series merge into one. Kavita merges the subfolders of a series folder
  (`Normal/`, `Full Color/`). Give each edition a series folder of its own, such as `Bleach/` and
  `Bleach (Full Color)/`.
- Shelfmark and Suwayomi have no size limit of their own. Nothing downloads by itself (Suwayomi
  only the chapters you pick, unless `MANGA_AUTO_DOWNLOAD` is `true`), and `./homeserver doctor` warns when their disk has under 50 GB
  free.
- `https://kavita.<tailnet>` doesn't open. It is the `kavita-tailscale` container, a Tailscale node
  of its own, not TSDProxy: `docker compose logs kavita-tailscale` says why. It joins with the same
  key as TSDProxy, so a refused key shows up in `./homeserver doctor`. It doesn't go through
  TSDProxy because OPDS and KOReader put your key in the URL, and TSDProxy logs the URL of a failed
  request. After changing its image, `scripts/tailscale-keylog/run.sh` checks that Serve still
  logs no key.
- An e-reader without Tailscale can't open the catalogue away from home. Download at home and
  read offline. On a phone, check that Tailscale is connected before opening the HTTPS address.

### Requests (`automation`)

**What it is.** A page where you ask for a film or a series, [Seerr](https://github.com/seerr-team/seerr)
at `https://requests.<tailnet>`, and the apps behind it: Radarr (films), Sonarr (series and anime),
Prowlarr (the indexers), Bazarr (subtitles) and [Decypharr](https://github.com/sirrobot01/decypharr),
which hands each download to your debrid account and mounts that account as a folder. The files
stay on the debrid service, and the library on your disk is links to them. It requires Movies &
series, and a paid [TorBox](https://torbox.app) or [Real-Debrid](https://real-debrid.com) account.
Read "Lawful use" in the README first.

**Turn it on.** `./homeserver enable automation`, then `./homeserver init`, which asks for the
debrid key with hidden typing (TorBox's is at <https://torbox.app/settings>, Real-Debrid's at
<https://real-debrid.com/apitoken>), and for the indexers you use (`PROWLARR_INDEXERS`, below).
Then `doctor`, `up` and `setup automation`. The host needs
FUSE for the mount: `./homeserver bootstrap` loads it on Debian 13, and elsewhere it is
`sudo modprobe fuse` with the `fuse3` package.

**What `setup` does.**

- `make arr-init` connects Decypharr, Radarr, Sonarr, Prowlarr and Bazarr to each other, adds the
  indexers you named and the quality and language profiles for `MEDIA_LANGUAGE`, and has Sonarr
  and Radarr tell Jellyfin after each import, so no library scan is needed. Jellyfin takes that
  only for a library it has already found something in: for the first film and the first episode
  of a new server, `arr-recovery` asks Jellyfin for one scan, a few minutes after the import.
- `make seerr-init` connects Seerr to Jellyfin, Radarr and Sonarr. You sign in to Seerr with your
  Jellyfin user.
Both steps are safe to run again, and `arr-init` puts the language scores back as the repo has
them. The API keys of the apps (`RADARR_API_KEY` and the others) are generated by `init`.

**Your own indexers.** The indexers are where Requests looks for what you ask for, and you
choose them: `setup` connects none by itself. Name the ones you use and have the right to use, as
Prowlarr's **Indexers → Add Indexer** list spells them, comma separated (`Torrentio`, which is
not in that list, is connected through this server's search adapter when you name it):
`./homeserver env set PROWLARR_INDEXERS -`, then `./homeserver setup automation`. `setup` adds each
one Prowlarr doesn't have yet, says so when a name isn't in Prowlarr's list, and never removes or
changes an indexer that is there. One whose test fails behind a Cloudflare check is tried again
through FlareSolverr (the `flaresolverr` extra). An indexer you add in Prowlarr itself (at
`https://prowlarr.<tailnet>`) stays through every `setup` and every update, and Prowlarr hands it
to Sonarr and Radarr like the others. One more step when its torrent links are
on a host of their own: `arr-recovery` fetches links only from Prowlarr and the search adapter, so
allow that host with `./homeserver env set TORRENT_URL_HOSTS <host>`, then `./homeserver up`.

| Page | Address | Login |
|---|---|---|
| Requests (Seerr) | `https://requests.<tailnet>` | your Jellyfin user |
| Radarr, Sonarr, Prowlarr, Bazarr | `https://radarr.<tailnet>` and so on | none: the tailnet is the boundary |
| Decypharr | `https://debrid.<tailnet>` | `DECYPHARR_USER` and `DECYPHARR_PASSWORD` |

**Left for you.**

- With both debrid keys, Decypharr tries TorBox first and falls back to Real-Debrid. To add or
  change a key later: `make torbox-key` or `make debrid-key` (hidden typing), then
  `./homeserver up` and `./homeserver setup automation`. Playback stops for about a minute while
  Decypharr and the apps that read its mount restart.
- To move to another TorBox account (TorBox never changes an account's email): subscribe with the new one, then
  `make torbox-move`. It asks for the new key and says what would move; `make torbox-move MOVE=1` adds the torrents
  the library uses to the new account and then changes the key. Changing only the key would leave those titles behind.
  Then `./homeserver up` and `./homeserver setup automation`, as above. The old account is only read, so going back is
  `make torbox-key` with its key and those two commands.
- After changing `MEDIA_LANGUAGE`, `MEDIA_COUNTRY` or `MEDIA_AUDIO`: `./homeserver up`, then
  `./homeserver setup automation`. Jellyfin's libraries and users keep the language they were made
  with: change those in Jellyfin's dashboard.
- Better subtitles need accounts of your own: a free opensubtitles.com account in Bazarr →
  Settings → Providers. The free plan allows about 20 downloads a day.

**Check.** Open Requests, search for a title and request it. If your debrid account has it cached,
it shows up in Jellyfin a minute or two later. In Radarr or Sonarr, **Interactive search** on an
item shows each release's score and why any was rejected.

**How releases are chosen.** Only releases your debrid account already has cached are taken, so a
request never waits on seeders. The profile is "1080p + 4K": releases in your language first,
then 4K over 1080p, any language accepted when there is none in yours, no remuxes and no SD. Anime
keeps the original audio and prefers releases with subtitles in several languages. With
`MEDIA_AUDIO=original` no language is preferred. Spain's Spanish (`MEDIA_LANGUAGE=es`) has extra
rules, such as Castilian over Latino: [requests.md](requests.md#language-and-quality).

**What it does by itself.** `arr-recovery` sits between Sonarr and Radarr and Decypharr and
handles what would otherwise need a person. `docker compose logs arr-recovery` names each action.

- A release the debrid service refuses for good is remembered and not offered again. A temporary
  failure is retried after 10 minutes, then at growing intervals up to 6 hours.
- Every 5 minutes it looks for monitored films and aired episodes that are still missing, and
  searches again: up to six searches per item, over about two days. Items that are queued or
  being searched are left alone. It never deletes a file that plays, with one exception you turn
  on yourself: `ANIME_FILLER=skip` in `.env` keeps eight long anime (Bleach, Boruto, Dragon Ball,
  Dragon Ball Z, Fullmetal Alchemist: Brotherhood, Naruto, Naruto Shippuden and One Piece) without
  their filler episodes, and deletes those once a day.
- A new request from Seerr is searched within a minute, a season at a time, so season packs are
  taken.
- Finished downloads that Sonarr or Radarr can't import are cleared from the queue after a wait:
  ones that are no better than the file you have, ones whose files can't be read, and packs that
  were imported in part. Where the files' own names settle which episode each one is, it imports
  them itself (`recovery import:` in the log).
- It watches both debrid services: their status pages, a read of a few library files every 5
  minutes, and the date the subscription ends. The phone gets "TorBox is down", "… files don't
  play" or "… subscription ends in 6 days", and a quiet message when it is over.
- Once a day the phone gets what it fixed ("Fixed by itself", on the library topic), and nothing
  on a day with nothing to tell. Once a week it rates release groups by how their files turned
  out in your library, and prefers the proven ones a little.
- What it can't fix reaches the phone's To do group: "3 episodes still missing after every
  search". Set `RECOVERY_ALERT_WEBHOOK_URL` in `.env` to send those to a receiver of your own
  instead, as JSON with `event: "recovery.exhausted"`.

Its state is in `APPDATA_DIR/arr-recovery`, which must stay writable by `PUID`.

**When Cloudflare addresses can't be reached.** On some networks Cloudflare-hosted addresses are
unreachable for hours at a time, TorBox's API and Torrentio among them. The `warp` container
(Cloudflare WARP, free, no account) is the way around: the search adapter and Decypharr's TorBox
calls go through it, and fall back to the direct way when WARP is down. To see which it is, on the
server:

```sh
curl -sS -m 10 -o /dev/null -w '%{http_code}\n' https://api.torbox.app/v1/api/stats
```

A timeout or a reset means the address is blocked, and 200 means the cause is elsewhere.
`TORRENTIO_PROXY=` (empty) in `.env` turns the proxy off for the adapter. If WARP's own tunnel
loses packets or hangs (`docker exec warp warp-cli --accept-tos tunnel stats`), switch it to
WireGuard on a fixed endpoint; the setting is kept in its appdata:

```sh
docker exec warp warp-cli --accept-tos tunnel protocol set WireGuard
docker exec warp warp-cli --accept-tos tunnel endpoint set 162.159.195.10:500
```

`tunnel endpoint reset` goes back to Cloudflare's choice.

**Your phone and computers on such a day.** The block hits your own devices too: pages on blocked
addresses don't load, at home and on mobile data alike. WARP's own app (1.1.1.1) is no answer on a
phone, as Android runs one VPN at a time and turning it on turns Tailscale off. The `warp-exit`
extra makes the server's WARP an exit node in Tailscale instead:

```sh
./homeserver enable automation+warp-exit
./homeserver up
```

It joins your tailnet as the machine `warp`, with TSDProxy's key (if that key has expired, the
"Auth key" step of [Before you install: Tailscale](#before-you-install-tailscale) gives a new one).
Approve it once in the [Machines page](https://login.tailscale.com/admin/machines): the machine
`warp` → its **⋯** menu → **Edit route settings** (**Edit exit node** in newer consoles) → tick
**Use as exit node** (**Allow exit node routing**) → **Save**. Then, on a blocked day, pick
**Exit node → warp** in the Tailscale app, and turn it off again after: it's slower than the direct
way, and slower still away from home, where the connection to `warp` goes through Tailscale's
relay. While it's on:

- the tailnet addresses (`https://<name>.<tailnet>`) keep working;
- at home, the app's **Allow LAN access** keeps the printer and the other devices on the home
  network reachable;
- the device's DNS lookups are answered by WARP's resolver.

`TAILSCALE_EXIT_NODE` ([Troubleshooting](#addresses-and-tailscale)) is another exit node: it
leaves through your home connection, for travel. This one leaves through WARP, for blocked
addresses.

**More search sources (optional).** `make aiostreams-init` creates an
[AIOStreams](https://github.com/Viren070/AIOStreams) setup for the server from
`config/aiostreams/homeserver.json` on the instance you name in `AIOSTREAMS_URL` (yours or one you
trust: your debrid keys are sent to it) and saves its ID, password and manifest link in `.env`; then
`./homeserver up` and `./homeserver setup automation`. That file ships with no search sources: list
the ones you choose in `local/aiostreams-presets.json`, a JSON list of AIOStreams presets (the
`presets` part of an AIOStreams configuration). With none listed, `make aiostreams-init` stops and
says so. Edit the files and run it again to change the setup.
Treat the manifest link as a password.

**Extras.** Turn one on or off by name, as in `./homeserver enable automation+agent`.

- `subtitles` (on with the module): Bazarr.
- `flaresolverr` (on with the module): FlareSolverr, which gets Prowlarr past a search site's
  Cloudflare check. `setup` uses it for an indexer you named whose test fails without it. Turn
  it off if none of yours needs it: it keeps
  a browser in memory.
- `agent`: an AI that looks at stuck requests. See [The download agent](#the-download-agent).
- `emule`: aMule, for files that are shared nowhere else. It opens ports 4662 and 4672 on the
  server. [examples.md](examples.md#a-regional-language-library) shows one use.
- `warp-exit`: the exit node `warp`, which takes a phone or computer past blocked addresses
  through WARP. See "Your phone and computers on such a day" above.

**Goes wrong.** Most often the debrid mount: a title stops playing, or the library looks empty
after a restart. A timer checks the mount every 2 minutes and repairs what it can. See
[Troubleshooting](#requests-and-the-debrid-mount).

#### The download agent

When a request stays stuck after `arr-recovery`'s searches, an agent on the server can look at it
the way you would by hand, and report to your phone. The agent is Claude Code or Codex, on your
own plan or API key. It is the `agent` extra, and everything else works without it.

- **It runs only when there is a problem**: a queue entry that is blocked, failed or still
  downloading after 6 hours, an item whose searches are used up, or a health error in Radarr or
  Sonarr. It checks every 2 hours and when `arr-recovery` gives up on an item, looks at each
  problem at most every 12 hours, and runs at most 6 times a day.
- **Read-only first.** With `AGENT_MODE=read-only` (the default) it only suggests. Its report has
  a button per suggestion, and a tap carries that one out. `AGENT_MODE=act` in `.env` and
  `./homeserver up` let it act alone: search again, grab a release it has just listed, re-queue a
  stuck download, or import files that Radarr or Sonarr proposed. At most 6 actions per item and 40
  a day.
- **What it can't do:** delete library files, change settings, restart anything, or reach any
  other service. The limit is the network, not the prompt. The agent has no API keys, sits on an
  internal Docker network with only `arr-recovery`, whose guarded endpoints do every action, and
  reaches the internet only through `agent-egress`, a proxy that allows its provider's API hosts
  and nothing else.

Setup:

1. `./homeserver enable automation+agent`. In `.env`, `AGENT_PROVIDER` is `claude` or `codex`,
   and `AGENT_MODEL` may stay empty.
2. Sign it in. Claude Code: run `claude setup-token` on a computer where you use it, then
   `make agent-token` on the server and paste the token (hidden). Codex: put an OpenAI API key in
   `.env` with `./homeserver env set OPENAI_API_KEY -`, or use your ChatGPT plan with
   `make agent-login` after `up`, which shows a device code.
3. `./homeserver up`. The first line of `docker compose logs arr-agent` names the provider, the
   model and whether it is signed in.

`make agent-run` checks now instead of waiting. Reports are kept in
`APPDATA_DIR/arr-agent/reports/`. The report language is `AGENT_REPORT_LANGUAGE`. The playbook it
follows is `services/arr-agent/workspace/AGENTS.md`.

### Photos (`photos`)

**What it is.** [Immich](https://immich.app) at `https://photos.<tailnet>`: your photo folder as a
timeline you can search, and automatic upload from the phone. It is four containers and takes
about 1.1 GB of RAM. The server is on a Docker network that only the uptime checks join too; its
database, cache and machine learning sit on another.

**Turn it on.**

```sh
./homeserver enable photos
./homeserver up             # makes its secrets and folders first, then starts it
./homeserver setup photos
```

**What `setup` does.**

- Creates the admin account: `IMMICH_EMAIL` and `IMMICH_PASSWORD` in `.env`. The email is only a
  login name, and no mail is sent.
- Adds `PHOTOS_DIR` as a read-only external library, "Existing photos", and starts a scan. Your
  originals stay where they are and are never changed.
- Turns on face recognition and OCR, and video transcoding on `QSV_DEVICE` (Quick Sync on Intel,
  VA-API on AMD) when the machine has an Intel or AMD iGPU.
- With Backups on, adds a database dump to the backup plan (see [Backups](#backups-backups)).

Phone uploads, thumbnails and converted videos go to `IMMICH_UPLOAD_DIR`
(`APPDATA_DIR/immich/upload` unless you set it). The database and the machine-learning models are
under `APPDATA_DIR/immich`.

**Left for you.** On the phone: install the Immich app, keep Tailscale connected, enter
`https://photos.<tailnet>` and sign in. In **Backup**, pick the albums to upload and turn on
automatic backup. Allow background activity if Android pauses the uploads. Uploaded originals
take real disk space, so look at the free space before you pick large albums.

Face recognition and OCR use a lot of CPU on the first scan. To do without them on a small
machine, turn the features off in **Administration → Settings → Machine Learning**. Running
`setup` again turns them back on.

**Check.** Upload one photo from the phone and find it in the web timeline. Search for a thing
("dog") once the first scan is over.

**Goes wrong.** A `PHOTOS_DIR` on a disk that is not mounted. See [Troubleshooting](#photos).

### Passwords (`vault`)

**What it is.** [Vaultwarden](https://github.com/dani-garcia/vaultwarden), a server for the
Bitwarden apps, at `https://vault.<tailnet>`. The browser extension, the phone app and the desktop
app point at that address, and need Tailscale on to sync. A second container,
`vaultwarden-backup`, takes a consistent copy of the database every 6 hours.

**Never open it to the internet.** It holds every password, and a stolen database can be attacked
offline. No router port, no Funnel, no tunnel.

**What `setup` does.** Nothing without Backups. With Backups on, it makes Backrest skip the live
database and keep the consistent copies instead.

**Left for you.**

1. **Your account.** Sign-up is closed, so that nobody else on your tailnet can make an account.
   In your own terminal:

   ```sh
   ./homeserver signup
   ```

   It opens sign-up, prints the address to create the account at, and closes it again once the
   account exists, after 15 minutes, or when you press Ctrl-C. `./homeserver signup --another`
   does the same for one more person ([cli.md](cli.md#signup)). The master password is the encryption key. It is never stored on the server, and nobody can
   reset it.
2. **Two-step login.** In the web vault: **Settings → Security → Two-step login → Authenticator
   app**, with an app other than this vault. Keep the recovery code on paper.
3. **The apps.** On the login screen choose **Self-hosted** and enter `https://vault.<tailnet>` as
   the server URL. On each app set **Settings → Account security → Session timeout action** to
   **Lock**, not "Log out", so the vault still opens when the server can't be reached.
4. **A recovery sheet**, on paper, somewhere safe: the master password or a hint only you
   understand, the two-step recovery code, and `RESTIC_REPO_PASSWORD` from `.env` if you use
   Backups. None of these may live only inside the vault, because without them its backups can't be
   opened.

Optional:

- **Sign in with Google** instead of email and password. The master password still unlocks the
  vault. Create a web OAuth client in Google Cloud with the origin `https://vault.<tailnet>` and the
  redirect address `https://vault.<tailnet>/identity/connect/oidc-signin`. Put its ID and secret in
  `VAULTWARDEN_SSO_CLIENT_ID` and `VAULTWARDEN_SSO_CLIENT_SECRET`, set
  `VAULTWARDEN_SSO_ENABLED=true`, and set `VAULTWARDEN_SSO_SIGNUPS_ALLOWED=true` only while you
  create the account: `./homeserver env set` the key, `./homeserver up`, and back to `false` after. `VAULTWARDEN_SSO_ONLY=true` then refuses email and password. If Google is down
  or the account is locked, set it back to `false` and run `./homeserver up`.
- **Live sync on the phones.** Without it the apps sync when opened or by hand. Ask for an
  installation id and key at <https://bitwarden.com/host>, put them in
  `VAULTWARDEN_PUSH_INSTALLATION_ID` and `VAULTWARDEN_PUSH_INSTALLATION_KEY`, set
  `VAULTWARDEN_PUSH_ENABLED=true` and run `./homeserver up`. For an id made in the EU region, also
  set `VAULTWARDEN_PUSH_RELAY_URI=https://api.bitwarden.eu` and
  `VAULTWARDEN_PUSH_IDENTITY_URI=https://identity.bitwarden.eu`. Then log out and back in on each
  phone once, so it registers for push.
- **Moving from Bitwarden's cloud.** There: **Tools → Export vault → .json (Encrypted) → Password
  protected**. Here: **Tools → Import data → Bitwarden (json)**. Compare the item counts, then
  delete the file with `shred -u`. Leave the cloud account untouched for a month as a fallback.
- **A copy on your own computer.** `scripts/vault-offsite.sh install`, run on a computer of yours
  from a clone of this repo, pulls the copies every day into a restic repository of its own
  (`~/Backups/vaultwarden-restic`). It reaches the server over SSH as `homeserver`; set
  `VAULT_SERVER=<name>` in that clone's `.env` when your server has another name.
  `scripts/vault-offsite.sh drill` restores the newest copy into a throwaway Vaultwarden on that
  computer and compares it with the server.

**When the server is down** the apps keep an encrypted copy: they unlock and fill passwords as
usual, and nothing new can be saved until the server is back. A device that is logged out can't
log in until then.

**Check.** Save a login in the browser extension and see it on the phone after a pull to refresh.
The desktop app and the extension sync live. The phone syncs when the app opens.
`docker inspect -f '{{.State.Health.Status}}' vaultwarden-backup` says `healthy` while the newest
copy is under 7 hours old, and the copies are in `APPDATA_DIR/vaultwarden/backups`.

**Goes wrong.** "Signups are disabled" when you try to create the account: run `./homeserver signup` first (step 1). See
[Troubleshooting](#passwords).

### Money (`finance`)

**What it is.** [Sure](https://github.com/we-promise/sure) at `https://finance.<tailnet>`:
accounts, budgets and spending, with bank connections through a provider you sign up with. It is
seven containers: the web app, a worker, PostgreSQL, Redis, `sure-statements` (below), `sure-backup`, which writes a backup
bundle every day at 02:00 UTC and keeps seven, and `sure-schedule`, which reads the banks at the
times in `FINANCE_SYNC_TIMES` (unset: 15:00 and 23:00, in `TZ`). It turns Sure's own daily sync
off, so those are the only times; change them with `./homeserver env set FINANCE_SYNC_TIMES
14:00,22:30` and `./homeserver up`. Banks allow about four unattended reads a day, so keep it to
two or three. Half an hour after each sync it confirms the transfers Sure matched between your own
accounts (one side carries your name), which Sure otherwise counts as spending and income until
someone confirms them by hand.

**Knowing the banks sync.** A bank can stop syncing while Sure still shows its connection as
good. On a host prepared with `bootstrap`, `scripts/bank-watch.py` reads Sure's database every
hour and tells the phone's Problems topic "… stopped syncing" when a bank has no finished sync
within `FINANCE_SYNC_MAX_AGE_DAYS` (1; with one sync a day, set 2), with the bank's own error. One
failed sync says nothing: banks answer with an error now and then, and the next sync works. "The
banks sync again" replaces the alert. `FINANCE_CONSENT_WARN_DAYS` (7) days before a bank's consent
ends, the To do topic names the bank and the day, once. For both, open the accounts page and press
Reconnect on that bank. `scripts/bank-watch.py status` prints each bank's last sync and the day
its consent ends.

Some banks' connections send each card payment as "Outgoing Transfer", with no shop, so Sure
can't tell them apart. Their statement PDF has the shops: hand it to `sure-statements` at
`https://finance-import.<tailnet>`, with the file picker, or install the page on Android (Chrome's
menu, "Add to Home screen") and pick it in the Share menu of the bank's app, where it makes the
statement. Within five minutes `sure-schedule` matches each card payment by amount and date,
gives it the shop's name and runs Sure's rules, so a rule on a shop categorizes it from then on. Any
period works, as often as you like: a payment that already has its name is left alone. Read PDFs
are kept in `APPDATA_DIR/sure/statements/done`. `docker exec sure-schedule bin/rails runner
/schedule/sure-schedule.rb read /statements/done/<file>` lists what a PDF holds without changing
anything.

**What `setup` does.** Nothing: `init` already made its secrets file,
`APPDATA_DIR/sure/config/.env` (mode 600), with `SECRET_KEY_BASE` and `POSTGRES_PASSWORD`.

**Left for you.**

- Create your account on its first page.
- **The secrets file** comes back with a restore, and each backup bundle holds a copy.
- **Encryption of what Sure stores.** `init` puts three `ACTIVE_RECORD_ENCRYPTION_*` keys in the
  secrets file while the database is empty, and with them Sure encrypts the bank tokens, API keys
  and sign-in details in its database. Keep a copy of the secrets file outside the server: a
  database restored without the same keys can't read what they encrypted. An install that had
  data before `init` made the keys stays unencrypted and keeps working; `./homeserver doctor`
  shows a tip with the steps of Sure's own migration.
- **A bank connection (optional).** With Enable Banking, the app you register there must allow
  the redirect address `https://finance.<tailnet>/enable_banking_items/callback`. Banks ask you to
  renew the connection every 180 days or sooner; the phone hears a week before (above).
- **Sign in with Google (optional).** A web OAuth client with the redirect address
  `https://finance.<tailnet>/auth/google_oauth2/callback`; put `GOOGLE_OAUTH_CLIENT_ID` and
  `GOOGLE_OAUTH_CLIENT_SECRET` in the secrets file, then `docker compose up -d sure-web sure-worker`.
  Email and password keep working.

**Check.** The page opens and your account signs in. `ls "$APPDATA_DIR/sure/backups"` shows a
bundle after the first night.

**Goes wrong.** The page takes a minute to answer after a start, while the database migrates. See
[Troubleshooting](#money).

### To-do lists (`tasks`)

**What it is.** [Vikunja](https://vikunja.io) at `https://tasks.<tailnet>`: lists, projects,
repeats and reminders. One container, with a SQLite database in `APPDATA_DIR/vikunja`.

**What `setup` does.** Nothing: `init` generated `VIKUNJA_SECRET`, which keeps logins alive
across restarts.

**Left for you.**

- **Your user.** Sign-up is closed. Create the user on the server; it asks for the password:

  ```sh
  docker exec -it vikunja /app/vikunja/vikunja user create -u <name> -e <email>
  ```

- **The phone.** The web app installs on the phone. For a native app,
  [Tasks.org](https://tasks.org) on Android over CalDAV, which Vikunja calls early alpha: in
  Vikunja, **Settings → CalDAV**, create a token; in Tasks.org add a CalDAV account with
  `https://tasks.<tailnet>/dav/principals/<user>/`, your user name and that token.
- **An AI assistant (optional).** In Vikunja, **Settings → MCP**, create a token and pick the
  client. Vikunja shows the setup with the address and the token filled in.

**Check.** Sign in, add a task, and see it on the phone.

**Goes wrong.** "Sign up" is missing on the login page: that is on purpose, see "Your user". See
[Troubleshooting](#to-do-lists).

### Documents (`documents`)

**What it is.** [Paperless-ngx](https://docs.paperless-ngx.com) at `https://documents.<tailnet>`:
a PDF or a photo of a page becomes a document with its text, its date and who sent it, found
later by any word in it. Two containers: `paperless`, with a SQLite database and the documents in
`APPDATA_DIR/paperless`, and `paperless-redis`, its queue of work.

**What `setup` does.** Nothing: `init` generated `PAPERLESS_SECRET_KEY` and the first user's
password, and Paperless makes that user at its first start.

**Left for you.**

- **Sign in.** The user is `admin`; `./homeserver env get PAPERLESS_ADMIN_PASSWORD` prints its
  password. Changing either in `.env` afterwards changes nothing: change them in the app
  (**My Profile**), where more people get users of their own (**Users & Groups**).
- **The language.** `DOCUMENTS_LANGUAGE` in `.env` is the language a scan's text is read in:
  `eng` (when empty), `spa`, `fra`, `deu` or `ita`, or two joined, such as `spa+eng`, which is
  slower. `./homeserver init` asks for it. A PDF that already has its text is never read again.
- **Getting documents in.** Drag a file onto the page, from a computer or the phone's browser.
  Or drop it in `APPDATA_DIR/paperless/consume`: it is taken in and removed from there. With
  [File sync](#file-sync-sync), that folder can be one a scanner app on the phone saves into.
- **Mail (optional).** In the app, **Mail**: an account and a rule take the attachments of the
  messages you choose.

**Check.** Drop in a photo of an invoice and search for a word printed on it.

**Goes wrong.** See [Troubleshooting](#documents).

### Calendar and contacts (`calendar`)

**What it is.** [Radicale](https://radicale.org) at `https://calendar.<tailnet>`: a CalDAV and
CardDAV server. The calendar and contacts apps of your phone and computer keep their data on it
and stay in step with each other. One container, `radicale`, running as your user; every event
and contact is a file under `APPDATA_DIR/radicale/data`, which Backups keeps.

**What `setup` does.** Nothing: `init` generated the account's password.

**Left for you.**

- **The account.** One account for the house: the user is `CALENDAR_USER` in `.env` (`me` when
  empty) and `./homeserver env get CALENDAR_PASSWORD` prints its password. Both are read from
  `.env` at every start. The calendars are kept under the user's name, so choose the name before
  you add anything: a new name starts empty.
- **Make a calendar or an address book.** Sign in at `https://calendar.<tailnet>` and create
  them there, or let the app on your device do it.
- **Android.** `./homeserver phone install` puts DAVx⁵ on the phone. Add an account with the
  address above, the user and the password; your calendars and contacts then show in the phone's
  own apps.
- **iPhone, a Mac, Thunderbird.** Add a CalDAV account for calendars and a CardDAV account for
  contacts, both with the same address, user and password.
- **What you have at Google or Apple.** Export it there (an `.ics` file for a calendar, a `.vcf`
  for contacts) and upload each file on the page.

A device needs Tailscale on to sync; away from it, it keeps its own copy and catches up later.

**Check.** An event made on one device appears on another.

**Goes wrong.** See [Troubleshooting](#calendar-and-contacts).

### Home (`home`)

**What it is.** [Home Assistant](https://www.home-assistant.io) at `https://ha.<tailnet>`: the
smart home's devices, history and automations. The official container, limited to 1 GB of RAM and
one CPU.

**Turn it on.**

```sh
./homeserver enable home
./homeserver up
./homeserver setup          # with Phone alerts on, adds its uptime check
```

**What `setup` does.** Its prepare step, which `up` runs before it starts anything, writes
`APPDATA_DIR/homeassistant/configuration.yaml` and the http settings that make Home Assistant trust
TSDProxy. Without them every page at `https://ha.<tailnet>` answers `400: Bad Request`. If Home
Assistant was already running when the step had something to write, it makes the change inside the
container and restarts it.

**Left for you.**

- **Onboarding.** Open the address and create the owner account, then the home's location, time
  zone and units. In **Settings → System → Network**, set the Home Assistant URL to
  `https://ha.<tailnet>`.
- **Devices.** The container is on a bridge network, not the host's, so port 8123 isn't open on
  your home network. The cost is no discovery (mDNS, SSDP) and no Bluetooth from the server: add
  devices by their IP address, and use an ESP32 as a Bluetooth proxy. Host networking goes in
  `compose.override.yaml`, and needs a firewall decision first.
- **Its own backups.** They restore from Home Assistant's own page, without the server's snapshots.
  Turn on **Settings → System → Backups → Set up automatic backups**. They land in
  `APPDATA_DIR/homeassistant/backups`. Download the emergency kit and keep its key outside the
  server: without it those backups can't be read.
- **The phone.** The Home Assistant app (`./homeserver phone install` installs it from F-Droid).
  With Tailscale on, enter the address and sign in.

**Your own automations.** Write them as Home Assistant
[packages](https://www.home-assistant.io/docs/configuration/packages/) in `local/homeassistant/`,
a folder per feature (`local/homeassistant/litter-box/litter.yaml`), never in
`APPDATA_DIR/homeassistant/packages`: that folder is `local/homeassistant/` inside the container,
read only, and every `.yaml` under it is a package. A link back to Home Assistant uses
`!env_var HA_URL`, and a secret goes in `APPDATA_DIR/homeassistant/secrets.yaml` with `!secret`.
Each update that changes them runs Home Assistant's `check_config` first and restarts it only if
the config passes; if it fails, the server stays on the version before and the phone hears why.
`doctor` warns about a file in `APPDATA_DIR/homeassistant/packages` that differs from the repo,
and about a `configuration.yaml` without the packages line (`make home-prepare` writes it on a new
server). What the UI makes (dashboards, areas, helpers made there) stays in Home Assistant and its
backups. A feature that works for others can move to a module of its own in `stacks/`.
Home Assistant's media folder (Media > My media) is `APPDATA_DIR/homeassistant-media`, `/media` inside
the container: a package that saves files there (`camera.snapshot`) needs no allowlist, and Home
Assistant's own backups leave it out.

The history keeps 10 days by default. Watch the size of `home-assistant_v2.db` before you keep
more. After an update that changes Home Assistant's version, check the configuration with
`docker exec homeassistant python -m homeassistant --script check_config -c /config`.

**The `mcp` extra (optional).** Your AI assistant can read the home's states and history through Home
Assistant's MCP server, and can't control anything. Home Assistant has no scoped tokens, so the
token is an admin one that stays on the server. A small proxy, `ha-mcp-proxy` at
`https://ha-mcp.<tailnet>`, passes on `POST /api/mcp` alone, for whoever holds
`HA_MCP_PROXY_SECRET`, and answers 403 to anything else.

1. In **Settings → Devices & services**, add **Model Context Protocol Server**: not every API,
   *Device control* and *Home Assistant*, require admin, **Read-only**. In **Settings → Voice
   assistants → Expose**, expose only what the assistant may see, and turn off exposing new
   entities.
2. In **Settings → People**, add an admin user for it with "Can only log in from the local
   network" on. Log in as it and make a long-lived token in its profile → Security. Then
   `printf %s "$TOKEN" | ./homeserver env set HA_MCP_TOKEN -`.
3. `./homeserver enable home+mcp`, then `./homeserver up`.
4. On the computer, add the server to your assistant. `<secret>` is the value of
   `./homeserver env get HA_MCP_PROXY_SECRET`, so keep the file it goes in at mode 600.

   - **Claude Code**, with the secret in a file of its own that a script reads:
     `claude mcp add-json --scope user home-assistant '{"type":"http","url":"https://ha-mcp.<tailnet>/api/mcp","headersHelper":"<script>"}'`,
     where the script prints `{"Authorization": "Bearer <secret>"}`.
   - **Codex**, in `~/.codex/config.toml`:

     ```toml
     [mcp_servers.home-assistant]
     url = "https://ha-mcp.<tailnet>/api/mcp"
     http_headers = { Authorization = "Bearer <secret>" }
     ```

   - **OpenCode**, under `mcp` in `~/.config/opencode/opencode.json`:

     ```json
     "home-assistant": {"type": "remote", "url": "https://ha-mcp.<tailnet>/api/mcp", "oauth": false,
                        "headers": {"Authorization": "Bearer <secret>"}}
     ```

`docker compose logs ha-mcp-proxy` names each call, never its arguments.

**A Zigbee adapter (optional).** A USB coordinator such as the SONOFF Dongle Plus MG24 or
ZBDongle-E, for ZHA (Home Assistant's own Zigbee, no extra container). Plug it in with a USB
extension cable, away from USB 3 ports and disks, which drown out 2.4 GHz. Then:

```sh
ls /dev/serial/by-id/                      # its stable name
./homeserver env set HA_ZIGBEE_DEVICE /dev/serial/by-id/<name>
./homeserver up
```

In **Settings → Devices & services → Add integration → Zigbee Home Automation**, choose
**Enter manually**, type `/dev/zigbee` and pick EZSP for a Silicon Labs chip (MG21, MG24). The
container can't start while the adapter is unplugged: `doctor` says so. ZHA keeps the network and
its keys in `APPDATA_DIR/homeassistant/zigbee.db`, so Home Assistant's own backups carry them.

**A pet feeder (optional).** With a feeder that Home Assistant knows, the phone can hear about a
missed meal, an empty hopper or a feeder that is offline. Until it is set up, `doctor` lists "Pet
feeder alerts: not set yet" as a tip. See [Pet feeder alerts](examples.md#pet-feeder-alerts).

**Check.** The address shows the onboarding page or the login, not `400`.

**Goes wrong.** `400: Bad Request` on every page. See [Troubleshooting](#home).

### File sync (`sync`)

**What it is.** [Syncthing](https://syncthing.net), with its page at `https://sync.<tailnet>`: a
folder on your phone or computer kept in step with one on the server, under
`APPDATA_DIR/syncthing/data`. A typical first use is the backups of a 2FA app: they land on the
server, and Backups keeps them with the rest.

**What `setup` does.** Makes it private: global and local discovery, relaying and NAT traversal
are turned off, so it never announces itself or passes data through public servers. It gives the
page a login, your user with `SYNCTHING_PASSWORD` from `.env`, unless you set one by hand.

**Left for you.** Pair each device, since nothing finds the server by itself:

1. On the phone, install Syncthing-Fork (`./homeserver phone install`). Add the server as a
   device: its ID is in the page's **Actions → Show ID**, and its address is
   `tcp://<the server's tailnet name>:22000`. Turn off global discovery and relays there too.
2. Share a folder from the phone as **Send Only**. On the server's page, accept it as **Receive
   Only** into a folder under `/var/syncthing/data/`.

Port 22000 answers on your home network as well as on the tailnet, and lets in only devices you
paired.

**Check.** A file added on the phone appears in `APPDATA_DIR/syncthing/data/<folder>`.

**Goes wrong.** The devices never connect, because the address was left on "dynamic". See
[Troubleshooting](#file-sync).

### Shared AI memory (`agents`)

**What it is.** One memory, one `CLAUDE.md` and one set of rules for Claude Code, Codex,
OpenCode and Antigravity on every computer and on the server. It is a folder in File sync,
`APPDATA_DIR/syncthing/data/agents`, of which the server keeps a year of old versions. It
requires File sync, and uses To-do lists when that is on.

**What `setup` does.** Creates the folder and shares it in Syncthing.

**Left for you.** On each computer, with Syncthing running there and SSH to the server:
`./homeserver agents connect <server>`, where `<server>` is its tailnet name. It pairs the two
Syncthings and links the assistants' files into `~/.local/share/homeserver/agents`. Restart open
assistant sessions afterwards. [cli.md](cli.md#agents-connect-server) has what it changes.

**Check.** A note saved by an assistant on one computer is in the folder on the other.

**Goes wrong.** Two devices changed one note while apart: a `*.sync-conflict-*` file appears next
to it. Merge it by hand and delete it. An older version of a file is in `.stversions/` in the
folder on the server, or in Syncthing's page → the folder → **Versions**.

### Files (`files`)

**What it is.** [FileBrowser Quantum](https://filebrowserquantum.com) at `https://files.<tailnet>`:
the folder `DOCUMENTS_DIR` in the browser. Open, preview, upload, download, rename and delete from
any device on your tailnet. One container, `filebrowser`, running as your user, so a file it
writes is yours. Its users, shares and settings are in `APPDATA_DIR/filebrowser/data`.

**What `setup` does.** Nothing: `init` generated the admin user's password.

**Left for you.**

- **Sign in.** The user is `admin`; `./homeserver env get FILES_ADMIN_PASSWORD` prints its
  password. The app sets it again from `.env` at every start, so change it there
  (`./homeserver env set FILES_ADMIN_PASSWORD -`, then `./homeserver up`), not in the app.
- **More people.** Add a user for each in **Settings → User management**. A user sees the whole
  folder unless you give them a smaller one ("Scope path") there.
- **Share a link.** Select a file or a folder and choose **Share**. The link opens without a login,
  for anyone on your tailnet who has it, and for nobody else: the server has no public address.
  The same dialog takes an expiration and an optional password. To share with someone outside your
  tailnet, invite them to it or share this one machine with them in Tailscale's admin page.

The files are the ones Backups keeps in its `personal-drive` plans. A file deleted here is
deleted from the folder; it comes back from a backup.

**Check.** A file uploaded in the browser appears in `DOCUMENTS_DIR`, owned by you.

**Goes wrong.** See [Troubleshooting](#files).

### Ad blocking (`dns`)

**What it is.** [AdGuard Home](https://adguard.com/adguard-home/overview.html), with its page at
`https://dns.<tailnet>`. Every device asks a DNS server for the address of each name it opens;
this one refuses the names on its block lists, so the ads and trackers behind them never load, on
phones, computers and TVs alike, with nothing installed on them. One container, `adguardhome`.

It is on only when you enable it by name (`./homeserver enable dns`); no preset has it, because
of this:

> **While the server is off or this app is down, a device that asks only it opens nothing**: no
> pages, no apps, as if the internet were gone. Give the router a second DNS server (below) unless
> you accept that.

**What `setup` does.** Answers AdGuard Home's first-run page for you: the user `admin`, with
`DNS_ADMIN_PASSWORD` from `.env`, generated when empty. It also turns off AdGuard Home's own limit
of 20 questions a second, which counts the whole home together. One that is already set up is left
alone.

**Left for you.**

1. **The server's address.** `init` asks for `DNS_LAN_IP`, this server's address on the home
   network (`ip -4 -br addr`), and DNS answers there, on port 53. Give the server a fixed lease
   in the router first, so the address never changes. Without it, DNS answers on the server
   itself only.
2. **Try it before the house depends on it.** From another computer at home:
   `nslookup doubleclick.net <DNS_LAN_IP>` answers `0.0.0.0` (blocked), and
   `nslookup example.com <DNS_LAN_IP>` a real address.
3. **Point the house at it.** In the router's DHCP settings, set the DNS server to `DNS_LAN_IP`.
   Devices pick it up when they reconnect to the network. To try it on one device first, set
   its DNS by hand in that device's network settings instead.
4. **A second DNS server, for when the server is down.** In the same router page, set a public
   one as the second server, such as `9.9.9.9`. The price: a device may ask the second one at
   any time, not only when the first fails, so some ads get through. With this server alone,
   everything is blocked and the house depends on it.

Devices away from home are not covered: they use the DNS of the network they are on.

In the page, **Blocklists** (under **Filters**) adds lists, **Query log** shows what each device
asked and what was refused, and **Unblock** on a refused name there allows one a list blocks by
mistake. The query log names every site each device opens: the page is on the tailnet only.

**Check.** The page's dashboard counts the queries and the blocked ones.

**Goes wrong.** See [Troubleshooting](#ad-blocking).

### Phone alerts and monitoring (`ops`)

**What it is.** Three apps:

- [ntfy](https://ntfy.sh) at `https://ntfy.<tailnet>` carries messages to your phone. It has no
  accounts: the tailnet is the boundary.
- [Uptime Kuma](https://github.com/louislam/uptime-kuma) at `https://uptime.<tailnet>` (the
  `uptime` extra, on with the module) checks each app once a minute and tells ntfy when one stays
  down.
- [Beszel](https://beszel.dev) at `https://metrics.<tailnet>` (the `metrics` extra, on with the
  module) charts the host's CPU, memory, disks and each container's use.

**What `setup` does.** Creates the Kuma and Beszel accounts (`KUMA_USER` and `KUMA_PASSWORD`,
`BESZEL_EMAIL` and `BESZEL_PASSWORD`), adds a check for each app you turned on from
`config/monitoring/monitors.json`, registers the host in Beszel, and sets Beszel's alerts: memory
over 85% or the hottest sensor over 85 °C for ten minutes, the 15-minute load over one and a half
times the CPU's threads, and the agent not reporting for five minutes. It also makes the Beszel
account an admin, as Beszel sends only an admin's alerts to an address inside the network. Run `./homeserver setup ops` again after you turn a module on or
off, so its check is added or removed. Running it again keeps your passwords and the checks'
history.

**Two-step verification on Kuma.** If you turn it on for Kuma's account (**Settings → Security**),
run `make monitoring-init` once in a terminal: it asks for the code from your authenticator app and
keeps the session Kuma gives it (`KUMA_SESSION` in `.env`), so later runs, an update's included,
need no code. It asks again only after you change Kuma's password. The session signs in to Kuma
without a code, so it is as private as the passwords beside it.

**Left for you.** On the phone, install the ntfy app (`./homeserver phone install`), set its
default server to `https://ntfy.<tailnet>` and subscribe to the topics below. The phone needs
Tailscale connected to fetch messages. Instant delivery uses ntfy.sh's relay, which carries only a
"new message" ping, never the text.

| Group | Topic (and its `.env` key) | What comes | Suggested setting |
|---|---|---|---|
| Problems | `homeserver` (`NTFY_TOPIC`) | Something is broken now: an app that doesn't answer, playback down, a debrid service down or its subscription ended, the server offline, a disk missing, full or failing, a backup that failed or is behind, an update rolled back, an SSH sign-in from a new device or as root, a new device in your tailnet | Sound on |
| To do | `homeserver-todo` (`NTFY_TODO_TOPIC`) | Needs you when you have time: an update's step left for you, downloads that need a person, a subscription ending soon, a container that keeps running out of memory, a background task that failed | Quiet sound |
| Server log | `homeserver-log` (`NTFY_LOG_TOPIC`) | What happened and fixed itself: updates, restarts of hung services, boots | Silent |
| Library | `homeserver-media` (`NTFY_MEDIA_TOPIC`) | Once a day (20:00, or `LIBRARY_MESSAGE_HOUR`): what is new in the library and what Requests fixed by itself | Silent |
| Family | `homeserver-jellyfin` (`NTFY_JELLYFIN_TOPIC`) | What the people you share Jellyfin with watch, if you turn that on | As you like |
| Pet | `homeserver-pet` (`NTFY_PET_TOPIC`) | Only with [pet feeder alerts](examples.md#pet-feeder-alerts) set up: a missed meal, an error, no food or the feeder offline, and quietly each meal it gave and the day's total | Sound on, minimum priority 3 to hear only problems |
| Agents | `homeserver-agents` (`NTFY_AGENTS_TOPIC`) | The download agent's reports while it is read-only | As you like |

Each problem is sent once, and a "… is back" message replaces its alert, so the Problems list
shows only what is still wrong. There is no daily "all fine" message: silence means nothing is
wrong. A tap opens the page that helps, at its tailnet address.

**Check.** Send yourself a message from the server:

```sh
docker exec ntfy ntfy publish homeserver "Hello from the server"
```

Then stop an app you don't need for a minute (`docker compose stop navidrome`) and wait about five
minutes for Kuma's alert; `docker compose start navidrome` brings the "is back" message.

**Good to know.**

- **Checks of your own** go in `local/monitors.json`, in the format of
  `config/monitoring/monitors.json`. Each is added to the shipped ones, or laid over the shipped
  check of the same name. `${NAME}` in an address comes from `.env`, and the check is left out
  while that value is empty. Then `./homeserver setup ops`.
- **A failing disk.** On a host prepared with `bootstrap`, the `homeserver-disk-health` timer runs
  `scripts/disk-health.py` every hour. It reads each disk's S.M.A.R.T. data with `smartctl` (a USB
  disk too: it tries the bridge types smartctl doesn't find by itself) and tells the phone when a
  disk says it is failing, or when its count of bad sectors or unreadable data grew since the last
  run. The first run only notes the counts. `scripts/disk-health.py --dry-run` needs root or the
  timer's rights, so to see a reading: `sudo systemctl start homeserver-disk-health`, then
  `journalctl -u homeserver-disk-health -n 5`. Free space and a disk that isn't mounted are the
  network watch's alerts; Beszel has no disk alert, so neither arrives twice.
- **A background task that fails.** On a host prepared with `bootstrap`, systemd runs
  `scripts/service-failed.py` when any `homeserver-*` service fails, those of `local/host.sh` too. It
  waits six minutes, and up to ten more for a run that is still going. If the service hasn't worked
  again by then, the To do group gets "A background
  task failed", at most once a day for each one. With ntfy down it tries three times and leaves it for
  the next failure. `systemctl list-units --failed 'homeserver-*'` lists what is failing now.
- **SSH sign-ins.** On a host prepared with `bootstrap`, the `homeserver-sign-in-watch` timer runs
  `scripts/sign-in-watch.py` every two minutes. It reads what OpenSSH and Tailscale SSH wrote to the
  journal and tells the phone of a sign-in from a device or address that hasn't signed in before
  (as that account, that way in), of every sign-in as root, and of ten or more failed sign-ins from
  one address within an hour. Sign-ins it has seen before stay quiet. The first run only learns the
  ones already in the journal. It also tells the phone when a device joins your tailnet, and whose
  it is: yours, one of the server's apps (`tag:homeserver`), or another account's. A device that
  was removed and comes back is told again. To see what it reads:
  `sudo scripts/sign-in-watch.py --dry-run`.
- **Deploy and Debrid mount** are push checks: no address, and no phone alert of their own (deploy.py and
  mount-watch.py already send theirs). They push each run to Kuma's `/api/push/<token>` (the token is a hash
  of the check's name and `KUMA_PASSWORD`, so there is nothing to configure) every run of their timers (five
  and two minutes) and go down after fifteen minutes without one. Deploy says "deployed", "behind N" (up) or "failed: …" (down); the mount "lists files" or "dead".
  They appear after `make monitoring-init`, in the `Internal` group of the `site` status page, which the
  website's status light doesn't read, so a failed deploy never degrades it.
- **A script of your own** can send to a group of its own: a message with `group="garden"` through
  `scripts/ntfy.py` goes to the topic in `NTFY_GARDEN_TOPIC`, or to `homeserver-garden`.
- **A server that is off can't tell you so.** That takes a watcher outside it. Kuma keeps two
  status pages for one to read, `outside` and `site`; leave them as they are.
- On a host prepared with `bootstrap`, timers also report a reboot, a power cut, the network
  falling back to Wi-Fi, a missing disk, a disk over 85% full and an out-of-memory kill.
- Beszel reads Docker through a read-only API proxy bound to `127.0.0.1:2375`
  (`monitoring-docker-proxy`, in the core module because TSDProxy uses it too). `doctor` warns
  when the firewall rule that keeps other users of the machine away from it is missing:
  `sudo scripts/docker-api-firewall.sh` loads it on any system with nftables.

**Goes wrong.** No messages at all: the app points at ntfy.sh instead of your server, or Tailscale
is off on the phone. See [Troubleshooting](#phone-alerts-and-monitoring).

### Backups (`backups`)

**What it is.** [Backrest](https://github.com/garethgeorge/backrest), a web page over
[restic](https://restic.net), at `https://backup.<tailnet>`. It keeps encrypted, deduplicated
copies with history in two repositories: one in `BACKUP_DIR/restic` on the server's own disk, and
one on a second disk at `BACKUP_DRIVE_DIR/restic`, which holds a copy of everything. The presets
leave this module out because it needs that second disk.

**Turn it on.**

```sh
sudo scripts/mount-disk.sh                                   # lists the disks
sudo scripts/mount-disk.sh /dev/sdX1 "$(./homeserver env get BACKUP_DRIVE_DIR)"   # an ext4 disk, as it is
mkdir -p "$(./homeserver env get BACKUP_DRIVE_DIR)/restic"
./homeserver enable backups
./homeserver doctor
./homeserver up
./homeserver setup
```

The plans read `PHOTOS_DIR` and `DOCUMENTS_DIR`, so both folders must exist, even empty and even
with Photos off: `doctor` names a missing one with its fix.

`mount-disk.sh` adds the disk to `/etc/fstab` by UUID with `nofail`, so a missing disk never
blocks the boot. `--format` erases a new disk and makes it ext4. When the disk is unplugged the
phone gets "Disk missing" and Backrest won't start until it is back: its folder stays empty and
locked, so no backup lands on the server's own disk by mistake. Plugged back in, an ext4 disk
mounts again by itself (`x-systemd.wanted-by` its device; boot still doesn't wait for it). A running Backrest still holds the
old, gone disk, so `docker restart backrest` once the disk is back. For a disk added before
this, run `sudo scripts/mount-disk.sh` again for it while it is unmounted.

**What `setup` does.**

- The prepare step writes Backrest's config and generates its passwords into `.env`.
- It adds the second repository and its plans, and for the modules that are on: Vaultwarden's
  consistent copies instead of its live database, and a dump of Immich's database before each run.
- Before each run of the `appdata` plans, `scripts/database-copies.sh` copies every other app's SQLite
  database with SQLite's own backup, to `APPDATA_DIR/backrest/databases/`. The snapshot takes those
  copies and the live files. A file copied while its app writes to it may not open; its copy does. Only
  the databases that changed since the last run are copied. The copies take as much room again as the
  databases: 1.1 GB on a server with 49 of them.

| Plan | What | Where |
|---|---|---|
| `appdata` | `APPDATA_DIR`: every app's settings and data, without caches and live databases | the server's disk |
| `appdata-drive` | the same | the second disk |
| `personal-drive` | `PHOTOS_DIR` and `DOCUMENTS_DIR` | the server's disk |
| `personal-drive-copy` | the same | the second disk |
| `pictures` | `PICTURES_DIR` | the second disk |

Each plan runs 24 hours after its last successful run, or at once when the server was off past
that. It keeps 7 daily, 4 weekly and 6 monthly snapshots. [Not backed up](#what-is-not-backed-up)
lists what no plan covers.

**Left for you.**

- **Keep `RESTIC_REPO_PASSWORD` somewhere else**, on paper or in a password manager that is not
  this server's only copy. It encrypts both repositories and it lives in `.env`, on the same disk
  as the first one. **Without it the backups can't be read.** `./homeserver env get
  RESTIC_REPO_PASSWORD` prints it. A copy of the whole `.env` is better still: see
  [Restoring](#restoring).
- **Match the plans to your disks.** Open a plan in the page to change its folders or schedule.
  To back up another folder, mount it read-only under `/sources/...` on the `backrest` service in
  `compose.override.yaml`, run `./homeserver up`, and add the path to a plan. For a fresh setup to
  add such a folder to the books' `reading` plan by itself, list it in `local/backup-drive.json`:
  `{"reading": {"paths": ["/sources/notes"], "excludes": ["/sources/notes/cache"]}}`.
- **One copy per disk is enough.** The first repository protects what lives on another disk than
  the server's own, such as photos on an external drive. When everything you back up is on the
  server's own disk, it is a second copy on that same disk and the second disk already holds the
  history: delete the `appdata` and `personal-drive` plans and then the `local-nvme` repository
  in Backrest's page, and remove `BACKUP_DIR/restic/local-nvme`. Never keep both repositories on
  one disk: they go together.
- **Do a restore drill** every few months: [Restoring](#a-restore-drill).

#### A copy of the images

The backups hold your data, not the apps. Their images come from the internet, and a project can close or
delete them. `IMAGE_COPIES` keeps the ones this server uses on the second disk too, off until you turn it on:

```sh
./homeserver env set IMAGE_COPIES yes
scripts/image-copies.py          # the first copy: about 8 GB for 41 images, some minutes
```

From then on it is brought up to date every Sunday at 05:00, before Docker's clean-up, and the phone hears when
that fails. It is in `BACKUP_DRIVE_DIR/images`, not encrypted, as these are public files. Layers that images share are
there once, and an image goes 30 days after the server stops using it. An image you build yourself is copied as
built. restic's own image is there too, so the backups can be restored [with restic alone](#restoring) even if it is
gone from the internet.

To put them all back, on this machine or a new one, with no internet: `scripts/image-copies.py restore`, or
without this repo `tar -C /srv/backup-drive/images -c . | docker load`. Then `./homeserver up` starts them without
downloading, as every image keeps the digest its compose file pins. Restore on a machine with the same kind of
processor.

It needs Docker's containerd image store, which a new install of Docker 29 uses: `docker info` says
`io.containerd.snapshotter.v1` under Storage Driver. With the older store it copies nothing and says why.

**Check.** Sign in with `BACKREST_USER` and `BACKREST_PASSWORD`, open the `appdata` plan and click
**Backup Now**. It ends with a snapshot in the list. `./homeserver panel --once` shows when the
last backup ran.

**Knowing it works.** Every hour `scripts/backup-watch.py` reads Backrest's record of its runs
(the timer comes with `sudo scripts/bootstrap-host.sh`). The phone gets "A backup failed", with
the error, when a plan's last backup or a repository's last check or prune ended in one, or when a
database couldn't be copied (locked for over 30 seconds, damaged, no room). The backup of
everything else goes on, with that database's live file and its last good copy, renamed `<name>.old`. It gets "The
backups are behind" when a plan has no backup newer than `BACKUP_MAX_AGE_DAYS` (2), or Backrest
hasn't answered for that long. Each is sent once, and "The backups work again" replaces it. A
plan whose schedule is off isn't watched. `scripts/backup-watch.py status` prints each plan's
last backup and what is wrong now.

**Goes wrong.** Backrest doesn't start because the second disk is not mounted. See
[Troubleshooting](#backups).

#### The second copy on another machine (optional)

With a second machine at home, such as the old server, its disk can hold the second repository instead of
a disk plugged into the server. The server can add backups there and **can't delete them**, so neither a
fault nor someone who takes over the server loses the ones already made. It isn't
[a copy somewhere else](#a-copy-somewhere-else-optional): a fire or a theft takes both.

1. **The other machine** needs Debian and the tailnet, and the server must have no way to root there: not
   over SSH, and not through a user in its `docker` group. On that machine, in a clone of this repo:

   ```sh
   scripts/offsite-host.sh setup here --limit 800     # GiB the backups may use of its disk
   ```

   With a disk of its own for this, give the disk's UUID instead of `--limit`. At the limit new backups
   fail, the phone says so, and the old ones stay good.
2. **What it keeps** is in `/etc/rest-server/keep` there, a year of every plan until you change it. A line per
   plan, `*` for the rest: `scripts/offsite-prune.py` explains why `--keep-within` is the safe option.

   ```
   *            --keep-within 30d --keep-monthly 6
   plan:manga   --keep-within 30d
   ```

   With these, only the last 30 days are safe from someone who took over the server: with empty snapshots
   of their own they can push out the monthly ones.

3. **The repository goes over once**, so its history stays. Stop Backrest first (`docker stop backrest` on
   the server) and leave it stopped until step 4 starts it. With the backup disk plugged into the other
   machine at `/mnt`:

   ```sh
   sudo cp -a /mnt/restic/media-drive /srv/offsite/restic/homeserver
   sudo chown -R rest-server: /srv/offsite/restic/homeserver
   sudo systemctl restart rest-server
   ```

4. **The server.** The login is made on the other machine (`scripts/offsite-host.sh password`, as in step 3
   [below](#a-copy-somewhere-else-optional), into `BACKUP_REMOTE_PASSWORD`), and then:

   ```sh
   ./homeserver env set BACKUP_REMOTE_URL rest:http://<its tailnet name>:8000/homeserver/
   ./homeserver env set BACKUP_REMOTE_USER homeserver
   make backup-remote
   ```

   Backrest keeps its plans and its history; only the address changes, and its plans stop deleting. The
   settings before it are in `config.pre-remote.json`, beside Backrest's config. `BACKUP_DRIVE_DIR` still
   has to exist, with an empty `restic` folder in it.
5. **The monthly thinning**, from your own computer, which can reach both machines:
   `scripts/offsite-host.sh schedule USER@HOST <server>`. The backups' password goes from the server to that
   one command, and neither your computer nor that machine stores it. The phone hears when it fails.

To restore with restic alone, use the address instead of a folder: `-r rest:http://…`, with
`RESTIC_REST_USERNAME` and `RESTIC_REST_PASSWORD` beside `RESTIC_PASSWORD`. If only the other machine is left,
the repository is the folder `/srv/offsite/restic/homeserver` there.

#### A copy somewhere else (optional)

Both repositories sit beside the server: a fire, a theft or a power surge takes every copy. A
third repository on a small computer in another building covers that. It runs restic's
[rest-server](https://github.com/restic/rest-server) in **append-only** mode and is reached over
Tailscale: the server can add snapshots there and can't delete or overwrite one, so whoever takes
over the server can't erase the backups already there. They can still add snapshots of their own,
with any date, and fill the disk; and a snapshot older than a year goes at the next prune (below).
Everything here is off until `OFFSITE_REPO_URL` is set.

You need that computer on your tailnet (Debian or Raspberry Pi OS, a user who can `sudo` without a
password, key expiry off) and a disk for it, formatted ext4. Size the disk at three times what
your repositories hold now, since nothing is deleted there between two prunes.

1. **The other computer, from your own computer** (not from the server):

   ```sh
   ssh USER@HOST lsblk -o NAME,SIZE,FSTYPE,UUID            # the disk's UUID
   scripts/offsite-host.sh setup USER@HOST <the disk's UUID>
   ```

   It installs rest-server (a pinned version, checked against its checksum) as its own user,
   listening only on that computer's tailnet address, port 8000. It mounts the disk at
   `/srv/offsite` and binds the service to that mount, so without the disk nothing is written to
   the system disk. It prints the repository's address. Safe to run again.
2. **The tailnet policy.** The server needs that one port and must have nothing else there, SSH
   least of all: someone on the server who can SSH into the other computer can delete the disk
   whatever rest-server refuses. Check it: `ssh USER@HOST` on the server must fail. If Tailscale SSH is on
   there (`tailscale up --ssh`), it may let the server in without any key: `sudo tailscale set --ssh=false`
   turns it off, once your own key works without it. Tag the other computer (`tag:offsite`, owner `autogroup:admin`),
   and add a grant and a test:

   ```jsonc
   "hosts": {"homeserver-host": "<the server host's tailnet IP>"},
   "grants": [
     {"src": ["homeserver-host"], "dst": ["tag:offsite"], "ip": ["tcp:8000"]},
   ],
   "tests": [
     {"src": "homeserver-host", "accept": ["tag:offsite:8000"], "deny": ["tag:offsite:22"]},
   ],
   ```

   If the server host is one of your own devices under an `autogroup:member` → `*` grant, that
   test fails, rightly. Give the host a tag of its own first, or narrow the member grant so it
   doesn't cover `tag:offsite`.
3. **The login**, made on the other computer and passed straight into the server's `.env` without
   being shown. From your own computer:

   ```sh
   scripts/offsite-host.sh password USER@HOST | ssh <server> 'cd ~/homeserver && ./homeserver env set OFFSITE_REPO_PASSWORD -'
   ```

4. **The server:**

   ```sh
   ./homeserver env set OFFSITE_REPO_URL rest:http://<HOST's tailnet IP>:8000/homeserver/
   ./homeserver env set OFFSITE_REPO_USER homeserver
   make backup-offsite      # adds the repository and its plans to Backrest; stops it for a minute
   ```

   Backrest gets the repository `offsite` and a copy of the plans `appdata`, `personal-drive` and
   `pictures` (`OFFSITE_PLANS` picks others), named `<plan>-offsite`. They run every night at
   02:30, keep every snapshot and never prune. The repository uses `RESTIC_REPO_PASSWORD`, which
   never leaves the server.
5. **The first copy** is as big as your data and goes through your home upload. Let it run for as
   long as it takes, or make it with the other computer still at home.
6. `sudo scripts/bootstrap-host.sh` once, for the hourly timer behind the alert below.

**With Google Drive as the disk.** If you have room in Drive, the other computer needs no disk: it passes
the backups on, encrypted by restic before they leave the server. A Raspberry Pi with its card is enough.
Don't give the server the Google access itself: it could then delete the copies.

- Step 1 becomes `scripts/offsite-host.sh setup USER@HOST --cloud 6`, with the MiB a second it may
  upload. rclone answers in rest-server's place, append-only too.
- **An OAuth client of your own**, since rclone's shared one is being retired. In the
  [Google Cloud console](https://console.cloud.google.com/): make a project, enable the Google Drive API,
  set the consent screen up for external users, fill in its "Branding" page, **publish the app** ("In
  production"; in "Testing" the access ends after 7 days), and create a client of the type "Desktop app".
  "Branding" wants a home page and a privacy page before it lets you publish: this repository's address and
  that of [backup-privacy.md](backup-privacy.md) do, with `github.com` as the authorized domain. Then, from
  your own computer, `scripts/offsite-host.sh cloud-login USER@HOST` asks for its ID and secret and shows a
  link to open in your browser. The access is to the files rclone makes, not to the rest of your Drive.
- Steps 2 to 6 are the same.
- **It isn't thinned out:** `prune` and `schedule` are for a disk. `scripts/offsite-host.sh status
  USER@HOST` says how much it takes and how much is left.
- **What it doesn't cover:** whoever gets into your Google account, or gets root on the other computer, can
  delete these copies. The room is shared with Gmail and Photos: if the plan ends and you are over the free
  15 GB, Gmail can stop receiving mail, so delete the folder `homeserver-backups` and empty Drive's bin first.

**Knowing it works.** `./homeserver doctor` lists "Offsite copy: the last one finished 7 h ago".
When that is older than `OFFSITE_MAX_AGE_DAYS` (3), doctor warns and the phone gets "The offsite
backup is behind". `scripts/offsite-backup.py status` prints each plan's last copy, and
`scripts/offsite-backup.py drill` restores a folder from the newest offsite snapshot into a
throwaway volume, compares it with the folder as it is now, and removes the copy.

**Pruning.** The server can't remove snapshots, so they pile up. Once a month, from your own
computer: `scripts/offsite-host.sh prune USER@HOST`, which asks for `RESTIC_REPO_PASSWORD`. It
keeps every snapshot of the last year and reads 5% of the data back as a check. The rule keeps all
of a year, never "the last N" or "one a day": someone on the server could add empty snapshots, with
any date, to push the real ones out of a count or to take each real one's place on its day.
`/etc/rest-server/keep` on that machine takes another rule. Don't automate it on the server: the
point is that the server can't. `scripts/offsite-host.sh schedule USER@HOST <server>` runs it
every month from your own computer. `scripts/offsite-host.sh status USER@HOST` shows the service, the
disk and its free space.

### CI runner (`ci-runner`)

**What it is.** A GitHub Actions runner for the jobs of one private repository, one at a time. It
is off in every preset: turn it on by name. **Private repositories only.** A runner runs whatever
a workflow asks, and on a public repository a stranger's pull request could ask.

A job gets little of the server. The runner is a container with 9 GB of RAM on the processor
threads you give it, without the Docker socket, and with less CPU priority than every app. The
access token stays in a second container where no job runs. The firewall rules that
`scripts/bootstrap-host.sh` installs drop what comes from the runner's network towards the server,
your home network, the tailnet and the other containers, so a job reaches only the internet.

**Turn it on.**

1. Make a fine-grained token at <https://github.com/settings/personal-access-tokens/new>: only
   that repository, Administration: Read and write.
2. `./homeserver enable ci-runner`, then `./homeserver init`, which asks for the repository, the
   token and the threads. `nproc` says how many threads there are; leave the first ones to your
   apps.
3. `./homeserver doctor`, then `./homeserver up`. `doctor` refuses a repository that isn't
   private, and a server without the firewall rules.
4. In the workflows, `runs-on: homeserver` sends a job here. To keep GitHub as the fallback, use
   `runs-on: ${{ vars.LINUX_RUNNER || 'ubuntu-24.04' }}` with `LINUX_RUNNER=homeserver` in the
   repository's Actions variables.

**Check.** The repository's **Settings → Actions → Runners** shows `homeserver` as Idle.

**Good to know.**

- The checkout and the tool caches live in the container and go when it is recreated.
- Threads are a `cpuset`, not a quota: with a quota, test runners still see every thread, start a
  worker per thread and time out.
- A second private repository gets its own smaller runner with the `second-repo` extra: add the
  repository to the same token, set `CI_RUNNER_2_REPO` and `CI_RUNNER_2_CPUS`, then
  `./homeserver enable ci-runner+second-repo` and `./homeserver up`.
- On a system other than Debian 13, add the rules yourself: the `table inet homeserver` block in
  `scripts/bootstrap-host.sh` and the `define` line above it, saved as
  `/etc/homeserver-firewall.nft` and loaded at boot with `nft -f`. With the script's
  `homeserver-firewall.service` unit, `doctor` can tell whether they are loaded. Loaded another way,
  it warns that only root can look, and `up` still starts the runner.

**Goes wrong.** The runner sits Idle while jobs wait, or stays on "Waiting for a registration
token". See [Troubleshooting](#ci-runner).

## Restoring

Backups are restic repositories, kept by Backrest ([Backups](#backups-backups)). To restore you
need two things: a repository, and its password, `RESTIC_REPO_PASSWORD`.

> **`.env` is not in any backup, and it holds the backup password.** Keep a copy of `.env` away
> from the server: in a password manager that isn't this server's, or printed. With the repository
> and that file, everything below works on a new machine. Without the password, nothing does.

Every recipe here was run on a throwaway install of this repo: the app's data was removed, then
brought back, and the items in it read again. They start by reading three folders:

```sh
A=$(./homeserver env get APPDATA_DIR)        # the apps' data
B=$(./homeserver env get BACKUP_DIR)         # the first repository and restores/
D=$(./homeserver env get BACKUP_DRIVE_DIR)   # the second disk
```

The repositories are `$B/restic/local-nvme` (plans `appdata` and `personal-drive`) and
`$D/restic/media-drive` on the second disk (plans `appdata-drive`, `personal-drive-copy` and
`pictures`). Inside a snapshot, `APPDATA_DIR` is `/sources/appdata`, so an app's folder is
`/sources/appdata/<app>`.

### The general recipe

For most apps, restoring is: stop the app, put its folder back from the `appdata` plan, start it.
Most of them keep a SQLite database, which has one more step before the start:
[its consistent copy](#the-apps-database). Passwords, Money and Photos keep their database out of the
snapshot and have a step of their own: see their sections below.

```sh
docker compose stop <service>
sudo mv "$A/<app>" "$A/<app>.broken"         # keep the broken folder until you are sure
```

**With Backrest's page**, at `https://backup.<tailnet>`:

1. Open the plan `appdata`, pick a snapshot, then **Browse** and select the folder
   `/sources/appdata/<app>`.
2. Click **Restore to path**, with the target `/restores/<name>`.
3. The files appear on the server in `$B/restores/<name>/<app>/`. The folder `restores/<name>`
   belongs to root, so listing it needs `sudo`. The files inside keep the owners and modes they
   had, and `restores` itself is yours alone, so no other user of the machine reaches them. Copy
   them back and clean up:

   ```sh
   sudo cp -a "$B/restores/<name>/<app>" "$A/<app>"
   sudo rm -rf "$B/restores/<name>"
   ```

4. Put [the app's database](#the-apps-database) in place, then `docker compose start <service>`.

**With restic alone**, when Backrest itself is gone. This needs only Docker, the repository's
folder and the password:

```sh
export RESTIC_PASSWORD="$(./homeserver env get RESTIC_REPO_PASSWORD)"
docker run --rm -e RESTIC_PASSWORD -v "$B/restic:/repos:ro" restic/restic:0.19.1 \
  -r /repos/local-nvme --no-lock snapshots
docker run --rm -e RESTIC_PASSWORD -v "$B/restic:/repos:ro" -v "$A:/target" restic/restic:0.19.1 \
  -r /repos/local-nvme --no-lock restore 'latest:/sources/appdata/<app>' --tag plan:appdata \
  --target /target/<app>
unset RESTIC_PASSWORD
sudo chown "$(id -u):$(id -g)" "$A/<app>" && sudo chmod 755 "$A/<app>"
```

Then put [the app's database](#the-apps-database) in place and `docker compose start <service>`.

- `--no-lock` is needed because the repository is mounted read-only. Without it restic retries
  for minutes and looks hung.
- restic makes the target folder as root with mode 700, and the files inside keep their owners.
  The last `chown` gives the top folder back to you. Don't use `chown -R` on an app that runs as
  root, such as Home Assistant.
- For the second disk, mount `"$D/restic:/repos:ro"` and use `-r /repos/media-drive` with
  `--tag plan:appdata-drive`.
- A snapshot other than the newest: replace `latest` with an ID from the `snapshots` list.

A single file or an older version of one comes back the same way: select the file in **Browse**,
or give restic its path.

#### The app's database

The restored folder has the database as it was copied while the app ran, which may not open. Its
consistent copy is in the same snapshot, under `/sources/appdata/backrest/databases/<app>`. Restore that
folder too, from the same snapshot, to `$A/<app>.databases`: with Backrest's page, or with the restic
command above and `--target /target/<app>.databases`. With the app still stopped:

```sh
sudo scripts/database-restore.sh "$A/<app>.databases" "$A/<app>"   # names each file it puts back
```

An app without that folder in the snapshot has no SQLite database, or the snapshot is older than
these copies: start it as it is. `/sources/appdata/backrest/databases/failed.txt` in the snapshot
names the databases that couldn't be copied that time. Their last good copy is from an earlier day and
ends in `.old`. The script names it and leaves the restored file, which is newer. Check that file with
the app stopped: `sudo sqlite3 <file> 'PRAGMA integrity_check'` says `ok` when it is whole. Only when it
isn't, use the old copy, and lose what came after it:

```sh
sudo rm -f <file>-wal <file>-shm <file>-journal
sudo dd if="$A/<app>.databases/<path>.old" of=<file>      # keeps the file's owner and mode
```

At the end, `sudo rm -rf "$A/<app>.databases"`.

### Passwords (Vaultwarden)

The snapshot leaves out the live database and holds the consistent copies that
`vaultwarden-backup` makes every 6 hours: `vaultwarden/backups/db_<UTC time>.sqlite3`, with the
signing key `rsa_key.pem`. Restoring is: bring the folder back, then put the newest copy in place.

1. If `$A/vaultwarden/backups` is still there (the data is broken, the disk is fine), skip to
   step 2. Otherwise restore `/sources/appdata/vaultwarden` with the general recipe.
2. Put the newest copy in place:

   ```sh
   docker stop vaultwarden vaultwarden-backup
   cd "$A/vaultwarden"
   mv data "data.broken-$(date +%F)" && mkdir data
   cp "$(ls backups/db_*.sqlite3 | tail -1)" data/db.sqlite3      # the newest copy; no -wal or -shm beside it
   cp backups/rsa_key.pem data/
   cp -a data.broken-*/attachments data.broken-*/sends data/ 2>/dev/null   # files attached to items, if any
   chmod -R go= data
   cd - && docker start vaultwarden vaultwarden-backup
   ```

3. Sync an app and check that a recent item is there. Keep `data.broken-*` until you are sure.

No setting in `.env` is needed to read the vault: it is encrypted with your master password.
What you saved after the newest copy, up to 6 hours, is not in it. Before an update, make a copy
by hand: `docker exec vaultwarden-backup /backup.sh once`.

### Money (Sure)

The snapshot leaves out the live PostgreSQL folder and holds the bundles that `sure-backup`
writes every night: `sure/backups/<version>/<date>/`, each with a database dump, the uploaded
files and a copy of the secrets file. A bundle goes back into the same version of Sure that made
it.

```sh
docker compose stop sure-web sure-worker sure-postgres sure-redis
docker compose rm -sf sure-backup       # a new container: the old one is unhealthy with old bundles, and restarted
sudo mv "$A/sure" "$A/sure.broken"
# restore /sources/appdata/sure with the general recipe, so that "$A/sure" has config/, backups/ and storage/
./homeserver up sure-postgres sure-redis sure-backup                    # a new, empty database
docker exec sure-backup bin/sure-backup list
docker exec sure-backup bin/sure-backup restore latest --yes
./homeserver up                                                         # starts the web app and the worker
```

The restore prints "Verifying checksums", "Restoring database", "Restoring file storage" and
"Restored Sure <version>". Then sign in and check an account's balance.

- When only the data is wrong and the disk is fine, skip the two lines that move and restore the
  folder: stop `sure-web` and `sure-worker`, run the `restore` line, and start them again. If
  `sure-backup` is unhealthy, make it again first (the `rm` line, then `./homeserver up sure-backup`),
  or it may be restarted in the middle.
- The secrets file `sure/config/.env` comes back with the folder, and each bundle has a copy.
  The new database is made with the password in it, so restore the folder before you start
  PostgreSQL.
- A bundle by hand, before an update: `docker exec sure-backup bin/sure-backup create`.
- `sure-backup` turns unhealthy at 04:00 UTC when that night's bundle (02:00 UTC) isn't there, and the
  phone is told. `docker compose logs sure-backup` says why, and the line above makes one now. A new
  container, or a server that just started, has until the next night.

### To-do lists (Vikunja)

Vikunja's database and attachments are plain files in `vikunja/`, so the general recipe is the
whole restore: stop `vikunja`, restore `/sources/appdata/vikunja`, put
[its database](#the-apps-database) in place, `sudo chown -R "$(id -u):$(id -g)" "$A/vikunja"`, start it. `VIKUNJA_SECRET` doesn't have to be the old one: with a new one, people
only sign in again.

For a copy of this moment, before anything risky, make a dump. It lands in `$A/vikunja/db` and goes
into the next backup:

```sh
docker exec vikunja /app/vikunja/vikunja dump -p /db
```

To restore a dump into an empty Vikunja:

```sh
docker stop vikunja && mv "$A/vikunja" "$A/vikunja.broken" && mkdir -p "$A/vikunja/db" "$A/vikunja/files"
cp "$A"/vikunja.broken/db/vikunja-dump_*.zip "$A/vikunja/db/"
docker start vikunja                         # makes an empty database first
docker exec -it vikunja /app/vikunja/vikunja restore /db/vikunja-dump_<date>.zip
docker restart vikunja
```

It asks you to type `Yes, I understand`, then to press Enter, and ends with "Done restoring
dump." Run without a terminal it restores nothing and still exits 0, so keep the `-it`. The zip
holds Vikunja's settings, its secret among them, in plain text: treat it like `.env`.

### Documents (Paperless-ngx)

The documents are plain files in `paperless/media/documents/originals`, and the database, with
the tags and the text read from them, is `paperless/data/db.sqlite3`. The general recipe is the
whole restore: stop `paperless`, restore `/sources/appdata/paperless`, put
[its database](#the-apps-database) in place, `sudo chown -R "$(id -u):$(id -g)" "$A/paperless"`, start it. `PAPERLESS_SECRET_KEY` doesn't have to be the old one: with a new one,
people only sign in again.

For a copy of this moment, before anything risky, make an export. It writes every document, the ones in the trash too, and the whole database
into `$A/paperless/export`, which goes into the next backup and takes as much room as the documents:

```sh
docker exec paperless document_exporter ../export
```

The export holds the passwords of the mail accounts in plain text: treat it like `.env`, and empty
the folder once a backup has it.

To load an export into an empty Paperless:

```sh
docker stop paperless && mv "$A/paperless" "$A/paperless.broken"
./homeserver up                              # makes the folders and an empty Paperless
cp -a "$A"/paperless.broken/export/. "$A/paperless/export/"
docker exec paperless document_importer ../export
```

It says "Found existing user(s), this might indicate a non-empty installation": that is the
`admin` user every first start makes, and the import goes on. Documents, trash, tags, types,
correspondents, users and mail accounts come back. So do the passwords: `admin` signs in with the
one it had when the export was made, not with `PAPERLESS_ADMIN_PASSWORD` if `.env` is a new one.

### Home (Home Assistant)

Two ways, and both were tested.

**The whole folder**, from the `appdata` plan: stop `homeassistant`, move
`$A/homeassistant` aside with `sudo`, restore `/sources/appdata/homeassistant` with the general
recipe, put [its database](#the-apps-database) in place, start it. Don't skip that step: the history
database is written all the time, and one restored without it was damaged. Its files belong to root on
purpose: don't `chown` them.

**From one of Home Assistant's own backups**, which are consistent. They are the `.tar` files in
`$A/homeassistant/backups`, and need the key from the emergency kit:

```sh
docker compose stop homeassistant
sudo mv "$A/homeassistant" "$A/homeassistant.broken"
sudo cp "$A"/homeassistant.broken/backups/<name>.tar ~/ha-backup.tar && sudo chown "$(id -u)" ~/ha-backup.tar
./homeserver up homeassistant      # writes its settings again, then starts it
```

Open `https://ha.<tailnet>`, choose **Restore from backup** on the onboarding page, upload the
file and enter the key. Home Assistant restarts by itself, and about two minutes later your old
account signs in. When the folder is gone with the disk, get the `.tar` from the `appdata` plan
first: it is under `/sources/appdata/homeassistant/backups`.

Home Assistant writes a change to disk some seconds after you make it, so a backup taken right
after a change can miss it.

### Photos (Immich)

Immich's photos are in two places: your own folder `PHOTOS_DIR`, in the plan `personal-drive`,
and what the phones uploaded, in `immich/upload` in the plan `appdata`. Its database is left out
of the snapshot. Instead, before every run of the `appdata` plan, Backrest writes a dump of it to
`immich/database-backups/immich.sql.gz`, and a dump that fails stops the backup. So the uploads
and the dump in one snapshot always belong together: restore both from the same snapshot.

```sh
docker compose stop immich-server immich-machine-learning immich-postgres immich-redis
sudo mv "$A/immich" "$A/immich.broken"
# restore /sources/appdata/immich with the general recipe: "$A/immich" then has upload/ and database-backups/
./homeserver up immich-postgres immich-redis        # makes its folders again; a new, empty database
until [ "$(docker inspect -f '{{.State.Health.Status}}' immich-postgres)" = healthy ]; do sleep 2; done
sudo sh -c "gunzip -c '$A/immich/database-backups/immich.sql.gz'" | docker exec -i immich-postgres psql -U immich -d immich -q
./homeserver up
```

The `psql` line prints a few lines of numbers and no error. Then sign in with the account you had,
and check that the timeline has both the photos of your folder and the ones a phone uploaded. In
the test, the count of photos was the same as before and an uploaded original came back byte for
byte.

- Load the dump into an **empty** database, as above. Don't copy a PostgreSQL folder back by hand.
- `IMMICH_DB_PASSWORD` doesn't have to be the old one: the new database is made with the one in
  `.env` now. Your Immich account and its password are inside the dump.
- Use the release of this repo that made the backup, so Immich's version matches the dump. Update
  afterwards.
- If `PHOTOS_DIR` was lost too, restore it first, to the same path, from `personal-drive` (see
  [The whole server](#the-whole-server)).
- Thumbnails come back with `upload/`. The machine-learning models download again by themselves.

### The whole server

The server is lost, and you have the second disk (or the offsite copy) and your copy of `.env`.

1. Install on the new machine as the README says, up to and without `init`: Docker, and a clone
   of this repo.
2. Put your copy of `.env` in the repo's folder **before** `init`, and mount the backup disk where
   `BACKUP_DRIVE_DIR` says. The order matters: `init` writes Backrest's config with the
   `RESTIC_REPO_PASSWORD` it finds, and makes a new one when there is none.

   ```sh
   cp /path/to/your/copy/of/.env .env && chmod 600 .env
   ./homeserver init                    # keeps your modules and every value of .env
   ```

3. Restore all of the apps' data from the second disk, with restic alone:

   ```sh
   A=$(./homeserver env get APPDATA_DIR); D=$(./homeserver env get BACKUP_DRIVE_DIR)
   export RESTIC_PASSWORD="$(./homeserver env get RESTIC_REPO_PASSWORD)"
   docker run --rm -e RESTIC_PASSWORD -v "$D/restic:/repos:ro" -v "$A:/target" restic/restic:0.19.1 \
     -r /repos/media-drive --no-lock restore latest:/sources/appdata --tag plan:appdata-drive --target /target
   unset RESTIC_PASSWORD
   ```

   Photos and documents come back the same way from the plan `personal-drive-copy`: restore
   `latest:/sources/drive` with `--tag plan:personal-drive-copy` into an empty folder. It then
   holds `photos/` and `documents/`, to move where `PHOTOS_DIR` and `DOCUMENTS_DIR` point.
4. Before the first start, put the apps' databases in place, from the copies that came back with the
   rest ([why](#the-apps-database)):

   ```sh
   sudo cat "$A/backrest/databases/failed.txt"      # normally empty: what has only an older copy or none
   sudo scripts/database-restore.sh "$A/backrest/databases" "$A"
   ```

   Then the extra step of [Passwords](#passwords-vaultwarden): the newest copy.
5. Start: `./homeserver up`, then `./homeserver setup`. Then do the extra step of the two modules
   that need their database running: the dump for [Photos](#photos-immich), and the bundle for
   [Money](#money-sure). `sure-backup` refuses to load a bundle while the app uses the database
   ("Stop the app first"), so stop the app around it:

   ```sh
   docker compose stop sure-web sure-worker
   docker exec sure-backup bin/sure-backup restore latest --yes
   ./homeserver up                                  # starts the web app and the worker again
   ```
6. The first repository was on the lost disk, so Backrest's plans for it fail with "repository
   does not exist". Make it again, then run a backup:

   ```sh
   export RESTIC_PASSWORD="$(./homeserver env get RESTIC_REPO_PASSWORD)"
   docker exec -e RESTIC_PASSWORD backrest restic -r /repos/local-nvme init
   unset RESTIC_PASSWORD
   ```

Which values of the old `.env` matter: `RESTIC_REPO_PASSWORD` opens the repositories, and nothing
replaces it. `BACKREST_PASSWORD` should be the old one, because Backrest's own config comes back
with the data. The Tailscale identity of each service is inside the apps' data, so the addresses
stay the same: remove nothing in the Tailscale admin console. Everything else can be new, at the
cost of signing in again here and there. This was tested with Passwords and To-do lists: after
the rebuild, the vault's items and the tasks with their attachment were read back.

### A restore drill

A backup counts once a restore has worked. Every few months, restore one folder you know and
compare it with the original:

```sh
mkdir -p /tmp/drill
export RESTIC_PASSWORD="$(./homeserver env get RESTIC_REPO_PASSWORD)"
docker run --rm -e RESTIC_PASSWORD -v "$D/restic:/repos:ro" -v /tmp/drill:/target restic/restic:0.19.1 \
  -r /repos/media-drive --no-lock restore latest:/sources/drive --tag plan:personal-drive-copy --target /target
unset RESTIC_PASSWORD
sudo diff -r /tmp/drill/photos "$(./homeserver env get PHOTOS_DIR)" && echo IDENTICAL
sudo rm -rf /tmp/drill
```

With many photos, restore one folder instead: `latest:/sources/drive/photos/<folder>`. The same
drill through Backrest's page uses **Restore to path** with `/restores/drill`.

For the password vault, `scripts/vault-offsite.sh drill` on your computer does a full drill of
its own copy ([Passwords](#passwords-vault)).

### What is not backed up

- **`.env`**, `compose.override.yaml` and `local/` in the repo's folder. Keep copies yourself; `local/` can be a
  private repository of yours, which the updater then follows ([Your own modules](cli.md#your-own-modules)).
- **Films, series, anime and music** (`MOVIES_DIR`, `SERIES_DIR`, `ANIME_DIR`, `MUSIC_DIR`) and
  eMule's downloads. They can be fetched again, and they are big. The debrid library's links
  (`LIBRARY_DIR`) are in the `appdata` plan; the files they point to are at the debrid service.
- **Live databases**: Immich's and Sure's PostgreSQL and Vaultwarden's SQLite file are left out
  on purpose, because a copy taken mid-write may not open. Their dumps are in the plan instead.
  The dumps are as old as their schedule: up to 6 hours for Passwords, a day for Money, the last
  backup run for Photos.
- **Caches**: Jellyfin's, Navidrome's, Decypharr's, Immich's machine-learning models,
  Vaultwarden's icons, Files' thumbnails. They refill themselves.
- **What an app wrote since the last run**, up to a day. Make a Vikunja dump or a Paperless export
  before anything risky.
- **A consistent copy of a database of another kind** than SQLite and the three above. The snapshot
  has its files as they were copied.
- **`IMMICH_UPLOAD_DIR`**, if you pointed it outside `APPDATA_DIR`.
- **Anything on a folder no plan names.** A plan sees only the folders mounted into Backrest.
- **A copy outside the house**, unless you set up [a copy somewhere else](#a-copy-somewhere-else-optional).
  Without it, a fire or a theft takes the server and both repositories.

## Troubleshooting

### Where to look first

```sh
./homeserver doctor              # what is missing or wrong, each with the command that fixes it
./homeserver overview            # each app: running, healthy, its address
./homeserver panel --once        # the host's numbers and what waits on what (without --once: live)
docker compose logs --tail=100 <service>     # what one app says; add -f to follow it
docker compose restart <service>             # restart one app
```

`doctor` is the check: fix its errors first, since most symptoms below start as one of them. In
the panel a `▼` marks an app that waits on something else that is down, and names where the
trouble starts. Service names are the container names that `./homeserver status` lists
(`jellyfin`, `vaultwarden`, `sure-web`…). With Phone alerts on, the Problems topic on your phone
names what is broken now.

If an app broke right after an update, the updater has already gone back to the version before
and said so on the phone ("Deploy rolled back"). `./homeserver update --check` shows where the
server is.

### Addresses and Tailscale

| Symptom | What to do |
|---|---|
| `doctor` says the Tailscale name or key is "not set yet" | `./homeserver init` asks for both, then `./homeserver up` |
| `doctor` says Tailscale refused the key (`docker compose logs tsdproxy` says `invalid key`) | The key was mistyped, has expired or was revoked: the apps run and no address opens. Make a new one ([step 3](#before-you-install-tailscale)), save it with the command `doctor` gives, then `./homeserver up`, which restarts TSDProxy to read it |
| TSDProxy logs `NeedsLogin` with "stale tsnet state" for a few seconds at a first start | Normal while an app joins: nothing to fix |
| It still logs that a minute after it started, and the address doesn't open | `docker compose restart tsdproxy`. If it stays: delete `APPDATA_DIR/tsdproxy/data/default/<name>` and restart it again |
| The browser warns about the certificate | HTTPS certificates are not on in Tailscale ([step 1](#before-you-install-tailscale)) |
| After a reinstall, addresses don't open and `doctor` says Tailscale gave apps another name (`jellyfin-1`) | The network still lists the machines of the install before, and the names belong to them. Remove those in the [Machines page](https://login.tailscale.com/admin/machines) (machines joined with an ephemeral key leave by themselves within the hour), then run the command `doctor` gives: it clears each app's Tailscale state so it asks for its name again |
| After a first install with more than ten apps, some addresses time out and `doctor` says they wait for their certificate | Nothing to fix. Each address registers with Let's Encrypt, which takes 10 new registrations from one IP address in 3 hours (TSDProxy's log says `context deadline exceeded` for each). Open the address again later |
| A new address shows no page for minutes | TSDProxy asks for certificates two at a time, so several new apps queue up. `docker compose logs tsdproxy` shows the progress |
| An address opens at home and not on mobile data | Tailscale is off on the phone, or signed in to another account |
| Every address is dead after the server moved from Wi-Fi to a cable | `docker compose restart tsdproxy`: its nodes stay offline until then |
| You want TSDProxy's own page | `http://localhost:8080`, on the server itself only |
| You want your traffic to leave through home (travel, public Wi-Fi) | `./homeserver env set TAILSCALE_EXIT_NODE yes`, `sudo scripts/bootstrap-host.sh`, approve it in the admin console (**Machines** → the server → **Edit route settings** → **Use as exit node**), then pick it as the exit node in the Tailscale app |
| With the exit node `warp` on, nothing loads | WARP hung, or was restarted by hand. Turn the exit node off in the Tailscale app to get the normal connection back at once. The mount watch restarts a hung `warp` after ten minutes, and `warp-exit` right after it; by hand: `docker restart warp warp-exit` (in that order) |
| `warp` isn't offered as an exit node in the app | It wasn't approved ("Your phone and computers on such a day" in [Requests](#requests-automation) has the steps), or it didn't join: `docker compose logs warp-exit` says why (an expired key, say) |

### Movies & series

| Symptom | What to do |
|---|---|
| A film or series is shown as another title | In Jellyfin: the item → **⋯ → Identify**, and search for the right title |
| Episodes land in the wrong season | The file name has no season number. Rename it to `Show/Season 03/Show - S03E01.mkv`; with Requests on, Sonarr names files itself |
| Playback stutters away from home | Lower the quality in the app (4 Mbps, say), so Jellyfin transcodes. Each remote stream uses your home upload |
| Transcoding fails | `docker exec jellyfin ls -l /dev/dri/`, and compare `QSV_DEVICE` and `RENDER_GID` in `.env` with `ls -l /dev/dri/by-path/` and `getent group render`. `scripts/host-check.sh` prints the right values. On 6th to 9th generation Intel, `sudo dmesg \| grep -i huc` should say *authenticated*; if not, untick the two *low-power encoder* options in Jellyfin's transcoding settings |
| Old entries stay after a folder is renamed or emptied | Jellyfin never empties a library whose folder is empty, so an unplugged drive can't wipe it. Remove the empty folder from the library in **Dashboard → Libraries**, and add it back once it has content |
| Skip Intro shows no button | Neither source knows the title. If SkipMe.db adds nothing at all, look for `USAGE_EXCEEDED` in `docker compose logs jellyfin`: the service hit its daily limit, and the nightly sync tries again |
| An app can't sign in | Jellyfin 12 turned off old-style logins. Update the app or use another |

### Music

| Symptom | What to do |
|---|---|
| New music doesn't appear | Navidrome rescans every hour. **Settings → Scan library** does it now |
| An app is missing in Android Auto | Android Auto hides apps from outside the Play Store: see [Music](#music-music) |

### Books & manga

| Symptom | What to do |
|---|---|
| A phone can't reach Kavita | Connect Tailscale and use `https://kavita.<tailnet>`. If the app still uses a home network URL, update it as described in [Books & manga](#books--manga-reading) |
| An e-reader can't reach Kavita at home | Open `http://<KAVITA_LAN_IP>:5000` on the home network. If the server's address changed, fix it in the router, set it with `./homeserver env set KAVITA_LAN_IP <address>`, then run `./homeserver up` |
| A new book or chapter isn't in Kavita | **Library → ⋮ → Scan library**. No **Manga chapters** library yet: run `./homeserver setup reading` after the first chapter downloads |
| `doctor`: under 50 GB free where Shelfmark and Suwayomi download | Free some space first; `docker stop shelfmark suwayomi` stops them meanwhile |

### Requests and the debrid mount

On a host prepared with `bootstrap`, the `homeserver-mount-watch` timer checks the mount every 2
minutes and repairs most of what follows by itself; the Server log topic says "Reconnected the
debrid mount" or "Restarted Decypharr". The rows say what to do when it didn't, or when there is no
timer. `DEBRID_MOUNT` is the mount's folder (`/srv/debrid` after `bootstrap`).

**Restarting Decypharr by hand** is the fix several rows point to:

```sh
DEBRID_MOUNT=$(./homeserver env get DEBRID_MOUNT)
docker stop decypharr
fusermount3 -uz "$DEBRID_MOUNT"          # no sudo needed
docker start decypharr
until [ -r "$DEBRID_MOUNT/version.txt" ]; do sleep 2; done
docker compose restart sonarr radarr jellyfin bazarr arr-recovery    # the apps that read the mount
```

| Symptom | What to do |
|---|---|
| A request stays "Requested" | Radarr or Sonarr → **Activity → Queue**, and **Interactive search** on the item for the reason. A request needs a cached release that fits the profile |
| Nothing is found for a title | **Interactive search** and read the rejections. `docker compose logs torznab-torrentio` shows whether the search source answered. An indexer that Prowlarr disabled comes back by itself after a wait |
| Nothing plays, and the mount's folder is empty | `docker compose logs decypharr`. Check that the debrid subscription is active, then restart Decypharr as above |
| The library is empty in Jellyfin after a reboot | Decypharr mounts a few seconds after it starts. If it stays empty, restart Decypharr as above and rescan in Jellyfin |
| "Transport endpoint is not connected" or "Socket not connected" | The apps that read the mount hold an old one after Decypharr restarted. Restart them: the last line of the block above |
| Decypharr won't start: "invalid mount config" or "transport endpoint is not connected" | It was stopped and left a dead mount behind. `fusermount3 -uz "$DEBRID_MOUNT"`, then `docker compose start decypharr` |
| Some titles give "playback error" and the rest play | Decypharr keeps a failed link check until it restarts. The timer restarts it by itself within six hours when nobody is watching. To fix it now, restart Decypharr as above |
| Nothing on debrid plays, though the mount lists everything | Decypharr's cache broke, typically after saving its settings in its own page. Restart Decypharr as above. If only one provider's titles fail, it is that provider: look at its status page |
| Only some titles stopped playing, for good | One debrid subscription ended. Renew it, or remove its key from `.env`, run `./homeserver up` and `./homeserver setup automation`, and search those titles again |
| A title stopped playing after weeks unwatched | TorBox deletes files nobody played for 30 days. Decypharr's repair check adds them back every 2 hours; to do it now, Decypharr → **Repair** |
| "TorBox refuses its key" or "Real-Debrid refuses its key" | The key was regenerated or revoked at the provider. `make torbox-key` or `make debrid-key` with the new one, then `./homeserver up` and `./homeserver setup automation` |
| "Decypharr can't sync TorBox" | "Status: 403" in `docker compose logs decypharr` is the key. "giving up after 4 attempt(s)" is TorBox's API not reached: `docker compose logs debrid-proxy`, then `docker restart warp` (`docker restart warp warp-exit` with the exit node on) |
| Searches fail for hours, then work again | Cloudflare addresses are unreachable from your network: see [Requests](#requests-automation) |
| A grab fails with "Torrent link refused" | `arr-recovery` fetches torrent links only from Prowlarr and the search adapter. Add the indexer through Prowlarr, or allow its host: `./homeserver env set TORRENT_URL_HOSTS <host>`, then `./homeserver up` |
| A film stays in Radarr's queue with "Unable to parse file" | `arr-recovery` imports it within 5 minutes when the download has exactly one video. After two tries it is left for a manual import: **Activity → Queue → the person icon** |
| Playback error right after a file was replaced | Jellyfin still has the old path: **Dashboard → Scan All Libraries** |
| A long anime's sequel floods the searches, or a pack isn't picked | See [examples.md](examples.md#long-anime) |
| A series stays without subtitles for weeks | The free subtitle plan allows about 20 downloads a day. Bazarr → **Wanted** lists what is waiting, and **Providers** shows one at its limit |
| "… ran out of memory" or "… keeps running out of memory" on the phone | The container went over its `mem_limit`. The second time in a day, raise `mem_limit` and `memswap_limit` together for that service in `compose.override.yaml` |
| "Agent couldn't run" | The agent's login expired or its plan's limit was hit. Claude: `make agent-token` with a new token. Codex: `make agent-login` |
| The agent can't connect | `docker compose logs agent-egress` lists blocked hosts as `filtered domain`. If its provider needs one, add it to `services/agent-egress/allow.<provider>` in a pull request, or override the file in `compose.override.yaml` |

### Photos

| Symptom | What to do |
|---|---|
| `up` stops at "Prepare the photo library" | `PHOTOS_DIR` doesn't exist or its disk isn't mounted. Mount it, or point the key at a folder you have: `./homeserver env set PHOTOS_DIR <folder>` |
| The containers restart in a loop after a first `docker compose up` | Their secrets and folders aren't there yet: `./homeserver up` makes them before it starts anything |
| The phone stops uploading in the background | Android paused the app: allow background activity and unrestricted battery use for Immich |
| Old photos are missing from the timeline | The external library scan is still running, or the folder was empty when it ran: **Administration → External Libraries → Scan** |
| Videos convert on the CPU, or the log says a device does not exist | The GPU nodes changed name (a restart can swap them when there are two GPUs): `./homeserver setup photos` points Immich at `QSV_DEVICE` again. |
| The disk fills up | Uploads, thumbnails and converted videos are in `IMMICH_UPLOAD_DIR`. `du -sh` it, and choose smaller albums on the phone |

### Passwords

| Symptom | What to do |
|---|---|
| "Signups are disabled" | `./homeserver signup` opens sign-up while you create the account: [Passwords](#passwords-vault), step 1 |
| An app says it can't reach the server | Tailscale is off on that device. The vault still unlocks from the app's own copy if its timeout action is **Lock** |
| The phone shows old items | It has no push. Pull to refresh, or open the app |
| `vaultwarden-backup` is unhealthy | Its newest copy is over 7 hours old. `docker compose logs vaultwarden-backup`, and make one now: `docker exec vaultwarden-backup /backup.sh once` |
| The Linux desktop app doesn't come back from a Google sign-in | Firefox must hand the `bitwarden://` link to the app: in `about:config` set `network.protocol-handler.expose.bitwarden` to false and `network.protocol-handler.external.bitwarden` to true |
| The data is broken | [Restoring → Passwords](#passwords-vaultwarden) |

### Money

| Symptom | What to do |
|---|---|
| The page doesn't answer after a start or an update | The database is migrating. `docker compose logs sure-web`; give it a minute or two |
| The phone says a bank stopped syncing | The bank refuses the connection, or its consent ran out (180 days, sooner for some banks): press Reconnect on it in Sure's accounts page. The message says "Sure hasn't tried a sync": `docker logs sure-schedule`. `scripts/bank-watch.py status` |
| Saved bank connections fail after a restore | The encryption keys in the secrets file aren't the ones the data was made with: [Money](#money-finance) |

### To-do lists

| Symptom | What to do |
|---|---|
| There is no "Sign up" | On purpose. Create users with the command in [To-do lists](#to-do-lists-tasks) |
| Everyone is logged out after each restart | `VIKUNJA_SECRET` is empty in `.env`. `./homeserver init` generates it, then `./homeserver up` |
| "Permission denied" in `docker compose logs vikunja` | `APPDATA_DIR/vikunja` belongs to root, because Docker made it. `sudo chown -R "$(id -u):$(id -g)"` that folder, then `docker compose restart vikunja` |

### Documents

| Symptom | What to do |
|---|---|
| `paperless` restarts in a loop right after it is enabled | `PAPERLESS_SECRET_KEY` is empty in `.env`. `./homeserver init` generates it, then `./homeserver up` |
| The password from `.env` is refused | It was changed in the app, or the user was made before the password was set. Set a new one: `docker exec -it paperless python3 manage.py changepassword admin` |
| A scan's text is nonsense | `DOCUMENTS_LANGUAGE` isn't the language of the page. Set it, `./homeserver up`, then in the document's menu, **Reprocess** |
| A file stays in the consume folder | `docker compose logs paperless` says why |
| `paperless` was stopped while reading a very long scan | It went over its memory limit. Raise `mem_limit` and `memswap_limit` for it in `compose.override.yaml` |
| "Permission denied" in `docker compose logs paperless` | `APPDATA_DIR/paperless` belongs to root, because Docker made it. `sudo chown -R "$(id -u):$(id -g)"` that folder, then `docker compose restart paperless` |

### Home

| Symptom | What to do |
|---|---|
| Every page answers `400: Bad Request` | Home Assistant doesn't trust the proxy yet, as after a start with plain `docker compose up`. `./homeserver up` writes the settings and restarts it. With the container stopped, the step can't reach the settings: `sudo ./scripts/home-prepare.py` |
| Uptime Kuma says Home Assistant is down while it runs | The same cause: Kuma asks the way the proxy does |
| It doesn't start: `error gathering device information` | The Zigbee adapter in `HA_ZIGBEE_DEVICE` isn't plugged in, or its name changed: `ls /dev/serial/by-id/` |
| No device is discovered | Expected on a bridge network. Add devices by IP address: see [Home](#home-home) |
| The disk fills up | `home-assistant_v2.db` grows with history. Exclude chatty entities from the recorder |

### Calendar and contacts

| Symptom | What to do |
|---|---|
| `radicale` restarts in a loop right after it is enabled | `CALENDAR_PASSWORD` is empty in `.env`. `./homeserver init` generates it, or `openssl rand -hex 12 \| ./homeserver env set CALENDAR_PASSWORD -`, then `./homeserver up` |
| The app says the login is wrong | The user is `CALENDAR_USER` (`me` when empty) and the password the one in `.env`, as they are now: both are read again at every start |
| The calendars are gone after changing `CALENDAR_USER` | They are under the old name, in `APPDATA_DIR/radicale/data/collections/collection-root/<old name>`. Put the old name back, or move that folder to the new name while `radicale` is stopped |
| A device doesn't sync away from home | Tailscale is off on it |

### File sync

| Symptom | What to do |
|---|---|
| The devices never connect | Nothing is announced, on purpose. On each device, set the server's address to `tcp://<the server's tailnet name>:22000` instead of "dynamic", and keep Tailscale on |
| A `*.sync-conflict-*` file appeared | Two devices changed the file while apart. Keep the right one and delete the other |
| The page asks for a login you don't know | Your user, and `./homeserver env get SYNCTHING_PASSWORD` |

### Files

| Symptom | What to do |
|---|---|
| The password from `.env` is refused | `FILES_ADMIN_PASSWORD` was empty at the first start, so the app made one of its own: `docker logs filebrowser 2>&1 \| grep "initial admin password"` shows it. Or set one in `.env` and `./homeserver up` |
| A password changed in the app is back to the old one | The admin's is set from `.env` at every start. Change it there |
| `filebrowser` isn't started, and `up` names a folder | `DOCUMENTS_DIR` doesn't exist: a disk that isn't mounted, or a folder to make |
| "Permission denied" on upload | The folder isn't yours. `sudo chown -R "$(id -u):$(id -g)" "$(./homeserver env get DOCUMENTS_DIR)"` |
| A share link doesn't open for someone | They aren't on your tailnet. Links never work from the open internet |
| A file added by hand doesn't show in search | The index is refreshed in the background; the folder view always shows it |

### Ad blocking

| Symptom | What to do |
|---|---|
| Nothing opens on any device at home | The server or `adguardhome` is down and the router gives only its address. Start it (`./homeserver up`), or set the router's DNS back to automatic. A second DNS server in the router avoids it |
| `adguardhome` doesn't start: "address already in use" or "cannot assign requested address" | Another program has port 53 on that address, or `DNS_LAN_IP` isn't an address of this server: `ip -4 -br addr` lists them, `sudo ss -lntup 'sport = :53'` shows who has the port |
| It stopped answering after the router gave the server a new address | `DNS_LAN_IP` is the old one. Give the server a fixed lease, set `DNS_LAN_IP` again and `./homeserver up` |
| A site or an app is broken | A list blocks a name it needs. Find it in **Query log** and choose **Unblock** |
| The page opens its first-run screen | `./homeserver setup dns` answers it. Until then anyone on your tailnet could |
| The password from `.env` is refused | It was changed in the page. `setup` says so and changes nothing. To start over: stop `adguardhome`, delete `APPDATA_DIR/adguardhome/conf/AdGuardHome.yaml` (the settings and lists you added go with it), `./homeserver up` and `./homeserver setup dns` |
| Ads still show | The device uses another DNS: a second server in the router, "Private DNS" on Android, "Secure DNS" in the browser, or a VPN. Some ads come from the same names as the content and can't be blocked this way |

### Phone alerts and monitoring

| Symptom | What to do |
|---|---|
| No messages at all | The ntfy app must point at `https://ntfy.<tailnet>`, with Tailscale on. Send a test: `docker exec ntfy ntfy publish homeserver test`. Then `docker compose logs ntfy` |
| Messages arrive late | The phone's battery saver holds the app back: allow background activity for ntfy |
| An app you turned off is reported as down, or a new one has no check | `./homeserver setup ops` brings the checks in line with your modules |
| Beszel shows no host | `./homeserver setup ops` registers it. `docker compose logs beszel-agent` |
| An alert during every update | A check alerts after about five minutes down, so a restart stays quiet. A longer one means the app is slow to start: look at its logs |

### Backups

| Symptom | What to do |
|---|---|
| `doctor` says a folder "doesn't exist" | The backup disk, `PHOTOS_DIR` or `DOCUMENTS_DIR` is missing. Mount the disk, or point the key at a folder you have, as the fix says |
| Backrest doesn't start | The second disk isn't mounted. Plug it in, then `./homeserver up` |
| The login fails | `./homeserver env get BACKREST_PASSWORD`. It is not the repository password |
| The phone says "A backup failed" | The message carries the error, and the plan's page in Backrest has the run's log. The rows below cover the usual ones. The alert ends with the plan's next good backup: **Backup Now** to not wait a day |
| The phone says "The backups are behind" | No backup of that plan finished in `BACKUP_MAX_AGE_DAYS` (2). Is Backrest running (`docker ps`), the second disk mounted, the plan's schedule still on? `scripts/backup-watch.py status` |
| A backup fails with "repository is locked" | Backrest unlocks at its next run. Otherwise **Unlock** in the repository's page |
| A backup fails at "immich-dump" | The database dump before the snapshot failed, and the backup stops on purpose. `docker compose logs immich-postgres` |
| The disk fills up | `du -sh "$(./homeserver env get BACKUP_DIR)/restic"`. Lower the retention in the plan's settings, then **Prune** in the repository's page |
| An offsite plan fails with "connection refused" or a timeout | Is the other computer on (`tailscale ping HOST`) and its disk plugged in (`scripts/offsite-host.sh status USER@HOST`)? |
| An offsite plan fails with 401 | The login: step 3 of [A copy somewhere else](#a-copy-somewhere-else-optional) again, then `make backup-offsite` |
| An offsite plan fails with 403 on a delete | The plan must keep every snapshot and never prune: `make backup-offsite` sets both |

### CI runner

| Symptom | What to do |
|---|---|
| The runner is Idle while jobs wait | GitHub still holds its old session. Remove it in **Settings → Actions → Runners**, then `docker restart ci-runner` |
| "Waiting for a registration token" in `docker compose logs ci-runner` | `docker compose logs ci-runner-register` says what GitHub answered: most often an expired token, or a repository that is no longer private |
| `doctor` refuses to start it | The firewall rules are missing: `sudo scripts/bootstrap-host.sh` on Debian 13 |
| Jobs time out | A matrix of many shards repeats the install on one machine. Fewer, longer shards finish sooner |

### The host

| Symptom | What to do |
|---|---|
| Everything is slow, and the phone got "Out of memory" | `./homeserver panel --once` shows memory and swap. Turn a module off, or add RAM. On a `bootstrap` host, `earlyoom` stops the biggest process before the machine hangs |
| "Server restarted after a power cut or crash" with no power cut | The kernel may have crashed or the machine hung: it then reboots by itself (`bootstrap` turns that on; `scripts/host-check.sh` tells whether its hardware watchdog was seen counting). `sudo journalctl -b -1 -e` shows the last thing it logged |
| Apps fail every internet lookup after a boot | Docker started before the network was up. `docker compose restart <service>`. `bootstrap` makes Docker wait for DNS |
| "local changes" stops the updates | A tracked file was edited. Move the change to `compose.override.yaml` or `local/`, and `git status` shows what is left |
| The status panel on the server's screen is wrong | See [The status panel](#the-status-panel-on-the-servers-own-screen) |

## Running the server

### Updating

Every image is pinned to a version, so nothing changes by itself. A new version of an app comes
with a new release of this repo, and `./homeserver update` installs it
([cli.md](cli.md#update)). `./homeserver update --check` shows what a release changes, and
`./homeserver update --auto on` lets the server install releases by itself.

- **What is installed.** With `UPDATE_CHANNEL=releases`, what `.env.example` sets, the server
  follows the `stable` branch, which moves to each final release once CI has passed it. A release
  is installed only when its tag is a final version signed by a key in `config/release-signers` of the
  version the server runs. Otherwise the phone gets "Update refused" and nothing changes.
- **How.** On a host prepared with `bootstrap`, a timer runs the updater every five minutes. It
  moves the checkout to the release, then does only what the changed files need: recreate the
  containers whose compose file changed, pull a newly pinned image, rebuild a changed service,
  restart a container whose mounted config changed. Setup steps and `bootstrap-host.sh` never run
  by themselves: the message says what to run.
- **It checks, and goes back.** It waits up to five minutes for the containers it touched to be
  running and healthy. If one isn't, it returns to the version before and the phone gets "Deploy
  rolled back". That release isn't tried again; the next one is. If the version before doesn't come up
  healthy either, the phone gets an urgent "Apps may be down" with what isn't running: look at
  `./homeserver status`, then start it again with `./homeserver up`. While Docker itself doesn't answer
  (it is restarting, say), or a registry rate-limits a pull (Docker Hub's limit), no release is blamed: the update waits and the next run tries it again.
  An update that is cut off halfway (a reboot, or the timer's 30 minutes ran out while it pulled
  images) is finished by the next run, and rolled back if it was cut off three times.
- **It stops if a tracked file was changed by hand**, with one "Deploy waiting" message. Keep your
  changes in `.env`, `compose.override.yaml` and `local/`.
- **Old images go by themselves.** Each update leaves the image it replaced on the disk. On
  Sundays at 05:00 `scripts/docker-prune.py` removes the images no container uses and the build
  cache, once they are a week old. It never runs next to an update, so a rollback always finds
  its image. `scripts/docker-prune.py --dry-run` says what it would run.

`scripts/deploy.py --dry-run` shows what the next update would do. Before an update that changes
an app's major version, take a backup of what its migration could break: **Backup Now** on the
`appdata` plan, or the app's own copy ([Restoring](#restoring) names each one).

**Docker and Tailscale** on the host are not part of this. Automatic security updates cover the
system's own packages only, so upgrade these two by hand every month or two. Docker's upgrade
restarts every container, and Tailscale's drops SSH over the tailnet, so pick a quiet moment and
run it inside `tmux`:

```sh
sudo apt-get update
sudo apt-get install --only-upgrade docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin tailscale
```

### The status panel on the server's own screen

`./homeserver panel` shows the host's numbers, each app's state and what depends on what, on a
full screen that refreshes by itself ([cli.md](cli.md#panel)). Run it in any terminal, over SSH
too.

A server with a screen of its own, such as a laptop, can show it there from boot, in place of the
login prompt of the first console. It is off unless you turn it on:

```sh
./homeserver env set PANEL_SCREEN yes
sudo scripts/bootstrap-host.sh
```

The script's "Status panel" step then installs three systemd units and starts them:

- `homeserver-panel.service` draws the panel on `tty1`. It runs as a user made for it, which can
  read the CLI and the modules' manifests and nothing else of yours: not `.env`, not Docker.
- `homeserver-panel-feed.socket` and `homeserver-panel-feed@.service` give it the status. Each time
  the panel asks, systemd runs `./homeserver --json panel --offline` as your user and hands over the
  answer, so nothing runs between two refreshes. Any user of the machine can ask this socket. The
  answer has each part's name and state and the host's numbers, and no setting or password.

What to expect on the screen:

- It goes dark after 5 minutes without a key press (`PANEL_BLANK` in `.env`, in minutes), and any
  key wakes it. While it is dark the panel asks nothing and draws nothing.
- With the lid shut the panel blanks the screen at once and rests. Lifting the lid wakes it.
- The font is four times the console's own, so a 1080p screen shows 120 by 33 characters that read
  from across the room. `PANEL_FONT` takes another file of `/usr/share/consolefonts`, or `none`.
- `q` restarts the panel after five seconds. To log in at the machine, press Alt+F2.

The step changes nothing about the lid, sleep or the battery, and it doesn't change the console's
own blanking time on the kernel command line: the panel sets its own time while it runs and puts the
console's back when it stops.

To turn it off, empty the key and run the script again. It removes the three units and gives the
first console its login prompt back:

```sh
./homeserver env set PANEL_SCREEN ""
sudo scripts/bootstrap-host.sh
```

| Problem | What to do |
|---|---|
| The screen stays on the login prompt | `systemctl status homeserver-panel` says why. `journalctl -u homeserver-panel -b` has its output |
| "The status feed doesn't answer" on the panel | `systemctl status homeserver-panel-feed.socket`, then `./homeserver --json panel --offline` as your user: the panel shows what that prints |
| The boxes are drawn with wrong characters | The console isn't in UTF-8, or its font lacks them. `PANEL_FONT=none` keeps the console's font, and the panel then uses the characters of a `Lat15` font, which Debian's console has |
| After turning a module on or off, the panel still shows the old list | It follows `.env` at the next refresh. If it doesn't, `sudo systemctl restart homeserver-panel` |

### An address for an app of your own

`./homeserver new <name> --image IMAGE --port PORT` makes a module of yours in
`local/stacks/<name>/` with these labels already on its container
([cli.md](cli.md#your-own-modules)). On any other container, add:

```yaml
networks: [proxy]
labels:
  tsdproxy.enable: "true"
  tsdproxy.name: <name>                     # → https://<name>.<tailnet>
  tsdproxy.port.1: 443/https:<container-port>/http
```

Don't publish host ports.

### Sharing Jellyfin with friends and family

Share only the `jellyfin` node on Tailscale, and give each person their own Jellyfin user. They
see nothing else: not the other services, not your devices.

1. **Tailscale:** <https://login.tailscale.com/admin/machines> → **⋯** next to **jellyfin** (the
   service, not the server host) → **Share…**. Send the link, or enter their email.
2. **Them:** install Tailscale on their phone, TV or laptop, sign in with their own account and
   accept the invite. Only `jellyfin` appears in their Tailscale. Shared people don't count
   towards your plan's users. Unshare from the same menu.
3. **Jellyfin:** on the server, `make jellyfin-user NAME=<name>` (add `LIBRARIES=Movies,Series` to
   limit what they see). It prints their password once. The user can only watch: not an
   administrator, can't delete or download media or control other sessions, at most 2 streams at
   once, and gets your audio and subtitle preferences. Running it again refreshes the permissions
   without touching the password.
4. **Their app:** the server address `https://jellyfin.<tailnet>` in the Jellyfin app, Swiftfin or
   Streamyfin. Tailscale must be on while they watch.
5. **A policy test**, if you use the grants of [Before you install](#before-you-install-tailscale):
   add a deny-only test with the email they accepted with, so a later policy change can't open
   more to them:

   ```jsonc
   {"src": "<their email>", "deny": ["<jellyfin node IP>:22", "<server host IP>:22", "<server host IP>:443", "<your laptop IP>:22", "<your phone IP>:443"]},
   ```

   Don't add an `accept` for Jellyfin: tests can't see node shares, so it always fails although
   their access works.

Good to know:

- Each remote stream uses your home upload: roughly 8 to 10 Mbit/s for a 1080p transcode.
- Jellyfin sees everyone as local, because they come in through TSDProxy, so its internet bitrate
  limits don't apply. To cap someone, set the quality in their app.
- A signed-in user can see the other users' names. The login screen lists none.
- Sharing `requests` too lets them ask for titles, which then use your debrid account. Only for
  people you trust with that.
- Don't expose Jellyfin publicly (Funnel, a tunnel): its login page would be on the open internet.

With Phone alerts on, three optional things tell you what shared users do. Each needs the timers
that `sudo scripts/bootstrap-host.sh` installs.

- **A daily report.** Add their Jellyfin names to `JELLYFIN_REPORT_USERS` in `.env`
  (comma-separated). At 09:00 the Family topic gets what each one played in the last 24 hours, and
  nothing on a day they didn't open Jellyfin. `scripts/jellyfin-report.py --dry-run` prints it now.
- **Live alerts.** Add names to `JELLYFIN_ALERT_USERS`. Within a minute of someone starting a
  title, the Family topic says so, and the same message turns into "watched …" with how long it
  lasted. A failed sign-in and a play that failed on the server are told too.
  `scripts/jellyfin-alerts.py --dry-run` prints what is new without sending it.
- **A message inside Jellyfin.** It pops up in their app within a minute of them using it, once:

  ```sh
  make jellyfin-message NAME=Alex TITLE="Hello" TEXT="New films are in your favourites"
  make jellyfin-messages                  # what is still waiting, with each ID
  make jellyfin-message-cancel ID=<id>    # drop one
  ```

  It waits up to 14 days (`DAYS=7` changes that). "Sent" means Jellyfin took it, not that they
  read it.

### Moving to another machine

Everything a server is lives in three places: the repo's folder with `.env`, the data folder, and
the Tailscale identity of each service, which is inside the data folder. So moving is a copy job,
and every address and app login keeps working on the new machine. Both machines should be x86 and
run the same release, because the databases are copied as files.

1. **Prepare the new machine.** Install Debian 13 without a desktop, with the SSH server, and
   create the same user name as on the old one (the first user gets UID 1000, which should match
   `PUID` and `PGID` in `.env`). Copy your SSH key to it, since `bootstrap` turns off password
   logins once a key is in place. Then:

   ```sh
   sudo apt install -y git
   git clone <this repository's address> ~/homeserver && cd ~/homeserver
   ./homeserver bootstrap          # Docker, Tailscale, the host settings; then reboot
   scripts/host-check.sh           # each line is ok or warn; prints QSV_DEVICE and RENDER_GID for this machine
   ```

   `bootstrap` is safe to run again: it installs only what is missing and never upgrades a
   package. It runs `tailscale up`, which prints a login link. In the Tailscale admin console,
   turn off key expiry for the new host, or it drops off the tailnet after 180 days. Checks of
   your own go in `local/host-check.sh`.
2. **Copy the data while the old server keeps running.** On the new machine, pause the tasks
   `bootstrap` turned on, which could write to the copy or send alerts, and let your user run rsync
   as root for the time of the move:

   ```sh
   systemctl list-unit-files 'homeserver-*.timer' 'homeserver-*.path' --state=enabled --no-legend | awk '{print $1}' |
     xargs -r sudo systemctl disable --now
   echo "$USER ALL=(root) NOPASSWD: /usr/bin/rsync" | sudo tee /etc/sudoers.d/migrate-rsync
   sudo chmod 440 /etc/sudoers.d/migrate-rsync
   ```

   On the old server, with the data folder in the same place on both machines. It signs in to the
   new one with the key `~/.ssh/id_ed25519`: without one, make it with `ssh-keygen -t ed25519` and
   add its `.pub` line to `~/.ssh/authorized_keys` on the new machine.

   ```sh
   DATA_DIR=$(./homeserver env get DATA_DIR)
   APPDATA_DIR=$(./homeserver env get APPDATA_DIR)
   DATA_DIR=${DATA_DIR:-/srv}      # a server from before DATA_DIR existed keeps its folders in /srv
   sync_data() {
     [ "$DATA_DIR" != / ] && [ -d "$APPDATA_DIR" ] && [ "$APPDATA_DIR" = "$DATA_DIR/appdata" ] ||
       { echo "STOP: the apps' data ('$APPDATA_DIR') is not in '$DATA_DIR/appdata'"; return 1; }
     sudo rsync -aHAX --numeric-ids --delete --info=progress2 \
       -e "ssh -i $HOME/.ssh/id_ed25519 -o UserKnownHostsFile=$HOME/.ssh/known_hosts" \
       --rsync-path="sudo rsync" \
       --exclude=/debrid --exclude=/backup-drive \
       --exclude=/appdata/immich/model-cache --exclude=/appdata/decypharr-cache "$@" \
       "${DATA_DIR:?}/" <user>@<new host>:"${DATA_DIR:?}/"
   }
   sync_data
   ```

   If it says STOP, the apps' data is somewhere else: these commands don't fit your folders as they are.
   Both sides run as root so that files owned by containers keep their owners and modes;
   `./homeserver up` in step 4 closes the apps' data and the restores folder again if the old
   server had them open. The library's links into the debrid mount are copied as links, and the
   mount itself (`debrid`), which is the whole debrid account, stays out. So does the second backup
   disk (`backup-drive`): move the disk. The two caches refill themselves. If your films or photos
   are on a disk of their own, leave them out with `--exclude` and move that disk instead:
   `sudo scripts/mount-disk.sh` lists disks and mounts one by UUID. If you copy such a disk, check with
   `findmnt` that it is mounted before every copy, on both machines: `--delete` empties the copy of a
   folder whose disk is missing.
3. **Get the images ahead of time**, so the switch doesn't wait for them. If the server updates
   itself, turn that off first on the old one (`./homeserver update --auto off`): an update during the
   move could start the services on either machine. Send the settings from the old one, with
   `compose.override.yaml` and `local` added to the list if you have them:

   ```sh
   cd ~/homeserver && rsync -aH -e "ssh -i $HOME/.ssh/id_ed25519" .env <user>@<new host>:homeserver/
   ```

   Then, on the new one:

   ```sh
   ./homeserver env set RENDER_GID <from host-check>      # and QSV_DEVICE, if it differs
   docker compose pull --ignore-buildable && docker compose build
   ```

   With [a copy of the images](#a-copy-of-the-images) and the backup disk plugged into the new machine,
   `scripts/image-copies.py restore` before that `pull` leaves it only what is newer than the copy, and covers an
   image that is gone from the internet.

4. **Switch.** On the old server, pause the host's tasks and wait for the ones already running: the
   second command must print nothing.

   ```sh
   systemctl list-unit-files 'homeserver-*.timer' 'homeserver-*.path' --state=enabled --no-legend | awk '{print $1}' |
     xargs -r sudo systemctl disable --now
   systemctl list-units 'homeserver-*.service' --state=activating --no-legend; pgrep -af "$HOME/homeserver/.*\.py"
   ```

   From here the services are down. Go on only if this ends with `COPIED`:

   ```sh
   ./homeserver down && sync_data && sync_data --checksum --include='/appdata/***' --exclude='/*' && echo COPIED
   ```

   `down` also stops the old Tailscale nodes, whose identities move with the data. The second copy
   compares the contents of the apps' data, so a database file rewritten in the same second as the
   first copy can't be skipped. Films and photos don't need it: reading them all on both machines
   takes hours, with the services down.

   With `DNS_LAN_IP` or `KAVITA_LAN_IP` in `.env`, take the old machine off the network and give the
   new one that address now: your router and e-readers use it, and the two apps start only on it.
   Then on the new machine:

   ```sh
   sudo rm /etc/sudoers.d/migrate-rsync
   sudo timedatectl set-timezone <your zone>      # timedatectl list-timezones
   ./homeserver doctor         # paused tasks are fine here; fix anything else it names
   ./homeserver up
   sudo scripts/bootstrap-host.sh                 # turns the host's tasks on again
   ```

   If the graphics chip changed, `./homeserver setup media photos` moves Jellyfin and Immich to the
   new one (Quick Sync on Intel, VA-API on AMD).
5. **Afterwards.** Turn automatic updates on again if you had them. Never run `./homeserver up` on
   the old machine again: both would claim the same Tailscale names. Keep its data folder for a
   couple of weeks as a fallback, then delete it. In Backrest, set the schedule of any plan whose
   folder didn't move to **Disabled**, so empty snapshots don't push the real ones out.

**Check.** Every address still opens, a film plays, a new request arrives, the phone uploads a
photo, the next backups succeed, and all of it survives a reboot.

**Going back:** `./homeserver down` on the new machine and take it off the network. Give the old one
its address and any disk you moved, check with `findmnt` that the disk is mounted, then run
`./homeserver up` and `sudo scripts/bootstrap-host.sh` there. It comes back as it was at the switch:
what was written on the new machine since stays on the new one.

[examples.md](examples.md#an-old-laptop-as-the-server) has notes for a laptop as the server.

### Uninstalling

`./homeserver down` stops and removes the containers, and nothing else: the images, the `proxy`
network, the data folder and `.env` stay, so `./homeserver up` brings everything back. To remove
the server for good, first save what you want to keep. The data folder holds every app's data
(the passwords in Vaultwarden, Immich's database, each app's settings), and your films, music and
photos too unless you pointed those folders somewhere else. Then, in the repo's folder:

```sh
./homeserver env get DATA_DIR                  # the data folder: note it, .env goes with the repo
./homeserver down                              # the containers and the networks Compose made
docker compose --profile '*' down --rmi all    # the images (several GB)
docker network rm proxy                        # the network `up` made
sudo rm -rf --one-file-system /the/data/folder # sudo: some apps write their files as root
cd ..; rm -rf homeserver                       # the repo, with .env and its secrets
```

When `DATA_DIR` is empty (an install from before it existed), the data is in `APPDATA_DIR` and
the other `*_DIR` folders of `.env`. A folder outside the data folder, such as a second disk
with the backups, is yours: the server never deletes it, and neither do these commands.

A disk can be mounted inside the data folder: with the defaults the backup disk is at
`/srv/backup-drive`, inside `/srv`, and `scripts/mount-disk.sh` mounts under `/srv` too. That is
what `--one-file-system` is for: `rm` skips every mounted disk, says so, and leaves its folder and
your files on it. Without that flag the same command erases the backups. Unmount those disks
afterwards and remove their lines from `/etc/fstab`.

Setup also pulled a few small helper images and made one unnamed volume. `docker image prune -a`
and `docker volume prune` remove them, along with anything else Docker isn't using on the machine.

Two things live outside the machine's disk:

- **Tailscale.** Each app joined your tailnet as a machine of its own. Remove them at
  <https://login.tailscale.com/admin/machines>, and revoke the auth key at
  <https://login.tailscale.com/admin/settings/keys>.
- **Your phone and other devices.** The apps there keep their own copies (Bitwarden's vault,
  Syncthing's folders) until you sign out of or remove them.

On a host prepared with `./homeserver bootstrap`, the host settings stay as well: Docker,
Tailscale, the timers and services that `systemctl list-unit-files 'homeserver-*'` lists, and
the files `scripts/bootstrap-host.sh` wrote under `/etc`. Nothing removes those for you. The
script is the list of what it changed.

The timers are the part to remove: they keep running scripts from the repo's folder, and with
the repo gone several of them fail every few minutes. This turns them off and removes them:

```sh
sudo systemctl disable --now $(systemctl list-unit-files 'homeserver-*' --no-legend | awk '{print $1}')
sudo rm -f /etc/systemd/system/homeserver-*
sudo systemctl daemon-reload && sudo systemctl reset-failed 'homeserver-*'
```
