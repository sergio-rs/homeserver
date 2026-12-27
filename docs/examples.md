# Examples

Optional recipes built on the modules. Each one came from a real need on one server, and most
servers need none of them. Nothing here is set up unless you follow its steps.
[runbook.md](runbook.md) has the modules themselves.

- [A regional-language library](#a-regional-language-library)
- [Long anime](#long-anime)
- [Jellyfin on a TV without Tailscale](#jellyfin-on-a-tv-without-tailscale)
- [A backup plan for an emulator archive](#a-backup-plan-for-an-emulator-archive)
- [A website's deploys and blocks](#a-websites-deploys-and-blocks)
- [Pet feeder alerts](#pet-feeder-alerts)
- [A robot vacuum's weekly plan](#a-robot-vacuums-weekly-plan)
- [An old laptop as the server](#an-old-laptop-as-the-server)

## A regional-language library

A library for dubs in a language that no indexer carries, kept apart from the main library and
outside Sonarr. The example is Galician: a public broadcaster's Galician dubs aren't on any
indexer, and fans keep many of its broadcasts on archive.org as files with Galician audio only.
The names are fixed for now, whatever your language: the folder's setting is `GALEGO_DIR` and the
Jellyfin library is called "Galego".

To turn it on:

1. Set the folder and create it, on the same filesystem as `EMULE_DIR` if you will use eMule:

   ```sh
   ./homeserver env set GALEGO_DIR "$(./homeserver env get MEDIA_DRIVE)/library/galego"
   mkdir -p "$(./homeserver env get GALEGO_DIR)"
   ```

2. Mount it into Jellyfin, and into Backrest if you back it up, from `compose.override.yaml` in
   the repo's folder (no shipped file mounts it):

   ```yaml
   services:
     jellyfin:
       volumes:
         - {type: bind, source: "${GALEGO_DIR}", target: /media/galego, read_only: true}
     backrest:
       volumes:
         - {type: bind, source: "${GALEGO_DIR}", target: /sources/galego, read_only: true}
   ```

3. `./homeserver up`. On a new server, `./homeserver setup media` then adds the "Galego" library,
   because `GALEGO_DIR` is set. On a server whose Jellyfin is already set up it changes nothing:
   add a Shows library named "Galego" with the folder `/media/galego` in Jellyfin's dashboard.
   `./homeserver setup backups` adds a `galego` backup plan once the folder is mounted in
   Backrest. That plan keeps every snapshot, since such recordings may not stay online for ever.

### From archive.org

Episodes are numbered like Sonarr's copy of the series, so the series must be in Sonarr (only its
numbering is read):

```sh
scripts/archive-import.py ITEM [ITEM...] --series "Some Show" --dry-run   # shows the mapping
scripts/archive-import.py ITEM [ITEM...] --series "Some Show"
```

- archive.org allows a few hundred KB/s per download, so the script fetches four at a time
  (`--jobs`). A 290-episode series at 480p, about 37 GB, takes most of a day. Run it with `nohup`.
- Each run is remembered in `GALEGO_DIR/.archive-import.json` until it completes. Two timers keep
  it going: `sudo scripts/archive-import-timers.sh` installs them (call it from your
  `local/host.sh`, which `bootstrap-host.sh` runs). Every 2 hours and after a boot, `--resume`
  restarts a stopped run; every evening `--status` sends the progress to the phone's Library
  topic. After three restarts with no progress a run is left alone and the phone is told.
- When the episode number isn't the first three digits of the file name, pass `--number REGEX`.
- A series whose broadcast numbering doesn't follow TVDB's goes in by TVDB id instead of by
  title: `--tvdb <id>`. All episodes then go in season 1 under the file's number, each with an
  `.nfo` that holds the title from the file name.
- `--notify` sends the outcome to the phone.

### From eMule

Some dubs are shared on eMule only, for example as one ed2k link per episode in a fan forum's
topic. This uses the `emule` extra of Requests:

```sh
./homeserver enable automation+emule && ./homeserver up
```

The `amule` container downloads into `EMULE_DIR` (`incoming/` and `temp/`), which no backup plan
covers. Its page is `https://emule.<tailnet>`, with `AMULE_WEBUI_PASSWORD` or the random password
that `docker compose logs amule` shows from its first start. Save the topic's page or its links to
a text file, then:

```sh
scripts/emule-import.py LINKS --series "Some Show" --match <uploader> --dry-run   # shows the mapping
scripts/emule-import.py LINKS --series "Some Show" --match <uploader> [--episodes 1-10]
```

- `--match` picks one release when a topic lists several. Of two versions of an episode, the
  highest `V2`-style one is taken.
- The links are queued in aMule, with uploads capped at 500 KiB/s, and remembered in
  `GALEGO_DIR/.emule-import.json`. Every 10 minutes a timer (also from
  `scripts/archive-import-timers.sh`) hardlinks finished files into the library, so they take no
  extra space and aMule keeps sharing them, and rescans Jellyfin. The phone is told when a series
  is complete.
- aMule pauses downloads while the disk has less than 50 GB free, so it can't fill the disk the
  system and the databases live on.
- Without ports 4662/tcp and 4672/udp forwarded to the server on your router, aMule gets a LowID:
  downloads work, from fewer peers. Your public IP is visible to the peers, as with any P2P
  client.
- With the extra turned off again, the finished files stay in `EMULE_DIR/incoming` and in the
  library. Run `sudo scripts/archive-import-timers.sh` after you turn the extra on or off: the
  10-minute timer runs only while it is on.

## Long anime

Long shows are cached on debrid services as packs, and a few things go wrong that a normal
request doesn't hit.

- **A sequel listed under the same entry floods the searches.** Sonarr can match a sequel's
  "S01E25" to episode 25 of the original series. Give the series a tag and a release profile
  (Sonarr → Settings → Profiles) whose "must not contain" lists the sequel's names. Remove the tag
  to let the sequel download.
- **One grab brings the whole pack.** Decypharr adds the entire pack and Sonarr imports every
  episode in it, monitored or not. They are links, so it costs no disk.
- **Subtitles in your language come from the release.** Prefer releases from streaming services
  and "Multi Subs" packs; fan encodes from discs usually have English only. To see what a file
  holds: `ffprobe -v error -show_entries stream=codec_type:stream_tags=language -of csv=p=0 FILE`.
- **Anime needs TheTVDB for episode titles**: `make jellyfin-metadata`
  ([runbook.md](runbook.md#movies--series-media)).
- **Filler.** `arr-recovery` keeps the shows listed in `FILLER_SHOWS` (in `services/arr-recovery/app.py`) without the episodes that
  Anime Filler List calls filler, checked once a day. What it removes is in the daily "Fixed by
  itself" message. To keep a show whole, take it out of that list in a pull request.

**Importing a pack by hand.** When the pack you want isn't picked automatically, find its magnet
link or infohash in Sonarr's interactive search and run:

```sh
scripts/debrid-import.py MAGNET_OR_HASH --series "Some Show" --dry-run   # shows the episode mapping
scripts/debrid-import.py MAGNET_OR_HASH --series "Some Show" --seasons 3-16
```

It works only for packs Real-Debrid has fully cached. It replaces existing episode files unless
`--missing-only` is given, and starts a Jellyfin scan at the end. Expect about a minute per 40
files, plus up to 10 minutes for a pack that is new to the account to show up on the mount.

## Jellyfin on a TV without Tailscale

A TV that can't run Tailscale can still play from Jellyfin through a small computer on its own
network, such as a Raspberry Pi. That relay joins your tailnet, and a reverse proxy on it (Caddy,
say) passes everything to the `jellyfin` node. The TV's Jellyfin app connects to
`http://<the relay's local address>:8096`. Nothing is opened to the internet, and only devices on
that network reach the relay. The repo ships no script for the relay itself.

- **Turn off the relay's key expiry** in the Tailscale admin console, or it drops off the tailnet
  after 180 days.
- **Give the relay a fixed local address**, so the TV's setting never changes.
- **A relay in someone else's house should reach only Jellyfin.** Give it a tag in the tailnet
  policy and one grant, to the `jellyfin` node's `tcp:443`, with tests that it can't reach the
  server, the other services or your devices.
- **An uptime check of the relay:** put its address in `TV_RELAY_URL` in `.env` and add a check
  with `"url": "${TV_RELAY_URL}/System/Info/Public"` to `local/monitors.json`, then
  `./homeserver setup ops`.
- `tailscale ping jellyfin` on the relay should say `via <address>`, a direct connection, not
  `via DERP`: through Tailscale's relays a film can stutter.

## A backup plan for an emulator archive

`make emulation-backup` adds two Backrest plans for a folder of emulator files at
`EMULATION_DIR` (`/srv/emulation` unless you set it): `emulation-recovery` (its `bios/`, `installers/` and `devices/`) and
`emulation-games` (`games/` and `ports/`). Mount that folder read-only into Backrest at
`/sources/emulation` from `compose.override.yaml` first. The plans start disabled, so an
incomplete first copy isn't backed up. `scripts/emulation-backup-api.py` runs one (`backup`),
shows it (`status`, `snapshots`), turns on its daily schedule (`enable`) and restores a sample
(`restore`). It is also a pattern for a plan of your own that should start disabled.

## A website's deploys and blocks

Two watchers for a website of yours behind Cloudflare. Both are scripts on a five-minute timer
that `sudo scripts/bootstrap-host.sh` installs. Each does nothing, and reaches nothing, until its
settings are in `.env`. They need Phone alerts.

### Deploy messages

`scripts/site-deploy-watch.py` asks Cloudflare about a site on Cloudflare Pages and sends one
message per production deploy, oldest first. A tap opens its pull request or commit.

- **"example.com is live: <what changed>"** on the Server log, quietly.
- **"example.com didn't deploy: <what changed>"** on Problems: the site still shows the version
  before. The body names the step that failed and links the build log. The next deploy that works
  replaces it.
- **"Can't check example.com's deploys"** after an hour of Cloudflare not answering, most often an
  expired token.

Setup:

1. Make a Cloudflare API token: **My Profile → API Tokens → Create Token → Custom**, with one
   policy: Account, your account, Cloudflare Pages: Read.
2. On the server, with the account id (the part after `dash.cloudflare.com/` in the dashboard's
   address) and the Pages project's name:

   ```sh
   ./homeserver env set SITE_DEPLOY_ACCOUNT 0123456789abcdef
   ./homeserver env set SITE_DEPLOY_PROJECT example
   ./homeserver env set SITE_DEPLOY_NAME example.com
   printf %s "$TOKEN" | ./homeserver env set SITE_DEPLOY_TOKEN -
   scripts/site-deploy-watch.py --dry-run
   ```

   The dry run prints the newest deploy's message, or what Cloudflare refused.

**A check of your own after each deploy.** Set `SITE_DEPLOY_SMOKE` to the absolute path of a
command. The watcher runs it for the newest successful production deployment, with the
deployment's own `pages.dev` address as its one argument, for at most 85 seconds. What it prints
becomes the message's body, and its exit status the verdict: 0 means the site works and nothing is
sent, 10 sends "example.com didn't pass its check" on Problems, and anything else sends "Couldn't
check example.com". When the networks around the server block the deployment's address and WARP
reaches it, the command gets WARP's proxy in `SITE_DEPLOY_SMOKE_PROXY`.

### Block alerts

Some networks at times can't reach Cloudflare-hosted addresses, and every site behind those
addresses goes with them. `scripts/site-block-watch.py` tries every IPv4 address of each host in
`SITE_BLOCK_HOSTS` directly, and an address that doesn't answer once more through the `warp`
container's proxy, which the Requests module runs:

- It answers directly: fine.
- Only through WARP: **blocked** on the networks around the server.
- Neither way: down for everyone. That is an uptime check's to tell, so this says nothing.

A block seen on two runs in a row is one message, then nothing until it has been gone for ten
minutes. It measures from where the server is, so it speaks for visitors on networks like yours.
Each block is a line in `/var/lib/homeserver-site-block-watch/windows.jsonl`, and
`scripts/site-block-watch.py --log` prints them.

Setup, on the server:

```sh
./homeserver env set SITE_BLOCK_HOSTS example.com,www.example.com
./homeserver env set SITE_BLOCK_COUNTRY "<your country>"     # optional: how the messages name the place
scripts/site-block-watch.py --dry-run                        # prints each address's result, changes nothing
```

Each check is a `HEAD /` request, and any answer means the address is reachable. A host with
nothing at `/` (a storage bucket's domain) answers each one with a 404, which piles up in its
statistics: give that host a path that exists, `media.example.com/robots.txt`, and the request asks
for it instead. The messages and the log still name the host alone.

## Pet feeder alerts

For a pet feeder that Home Assistant knows (the Home module). `scripts/feeder-watch.py` reads the feeder's
entities from Home Assistant every five minutes (the timer comes with `sudo scripts/bootstrap-host.sh`,
on every server) and tells the phone when the pet may not have eaten. It does nothing until `.env`
has a token and at least one entity, so `./homeserver doctor` lists "Pet feeder alerts: not set yet"
as a tip until then. Everything goes to the Pet topic (`NTFY_PET_TOPIC`, empty: `homeserver-pet`):

- **"The pet's 2 pm meal didn't come out"**: 20 minutes after a planned meal the feeder hasn't given
  it. If it comes out later after all, the message turns into "… came out after all". With the food
  low at that moment, the title ends in ": no food left". While the feeder is offline, its meals
  wait for it to come back.
- **"The pet got less food 2 days running"**: two days or more in a row the feeder gave less than
  three quarters of the day's plan. The first full day after replaces it.
- **"The feeder reports a problem"** (with its own words when the entity has them), **"The feeder is
  almost out of food"**, **"The feeder needs a new desiccant bag"** with three days left, and **"The
  feeder is offline"** after half an hour of its entities being `unavailable`. Each turns into its
  back message ("The feeder has food again") once it has been fine for ten minutes.
- **"Can't reach Home Assistant"** after half an hour without an answer, and one message when Home
  Assistant turns down the token or has no entity of that name.

Quietly (priority 2), a line for each meal it gave, **"The cat got 10 g by hand"** for food it gave
between meals (a feed by hand, or "Feed now"), and, once a day after the last planned meal, the
total against the plan and the average of the days before. To hear only problems, set the topic's
minimum priority to 3 in the ntfy app (the Phone alerts module carries the messages).

**What the feeder's integration must expose.** Any integration works (the vendor's own, a community
one, Zigbee, ESPHome) as long as Home Assistant has these entities. Only the first is needed for the
meals; each of the others adds its own alert, and any one of them alone is enough to turn the watch on.

| Setting | The entity | Without it |
|---|---|---|
| `PET_FEEDER_DISPENSED` | A sensor with what the feeder gave **today**, in grams or portions, back at 0 each midnight. Its unit is the one the messages use | No missed meals, no line per meal, no daily total |
| `PET_FEEDER_FOOD` | A binary sensor that is on when food is low, or a level (a number) that is low under `PET_FEEDER_FOOD_MIN` (unset: 1) | No "almost out of food" |
| `PET_FEEDER_ERROR` | A binary sensor that is on for a problem, or a sensor that holds the problem's words and is `none`, `ok`, `normal`, `no_error`, `off`, `0` or empty when all is well | No "reports a problem" |
| `PET_FEEDER_DESICCANT` | A sensor with the days the desiccant has left | No desiccant message |

A feeder whose integration only counts up for ever, or only says when it last fed, gets its "today"
sensor from Home Assistant itself: Settings → Devices & services → Helpers → Utility meter on the
counting sensor, with a daily reset. A binary sensor that means the opposite (on while there is
food) needs a template helper that turns it around.

The meals themselves come from `.env`, not from Home Assistant, because integrations don't agree on
how they expose a feeding plan: `PET_FEEDER_MEALS` is the plan as `time=amount` pairs in the
server's time zone, in the sensor's unit. A meal counts as given when the "today" sensor has gone up
since ten minutes before its time (a feeder's clock may run ahead), by however much, and each rise
counts for one meal: the latest one whose time has come and that isn't out yet; what goes up
between meals (a feed by hand) is nobody's meal: it gets its own quiet line and counts in the day's
total. A rise on the day's first run, after the watch didn't run for longer than the grace period,
or from ten minutes before a meal's time to the end of its grace period can't be told apart from
meals, so it only counts in the total. Change the plan in the feeder's app and here together.

**A meal in the day's last minutes isn't watched.** The "today" sensor is back at 0 at midnight, so
a meal has to be judged by a run of its own day: with the 20 minutes of `PET_FEEDER_GRACE` and a
run every five minutes, the latest meal the phone surely hears about when it doesn't come out is the
one at 23:35 (midnight, less the grace period, less five minutes). `./homeserver doctor` warns about
a later one in `PET_FEEDER_MEALS` and names the time to move it to.

**Setup.**

1. In Home Assistant, Settings → People → add a user for the watch, without the administrator
   switch. Log out, log in as that user, and make a long-lived token in its profile → Security.
   The token must be that user's, not your own: the watch only reads states, and an
   administrator's token saved on the server could change Home Assistant's settings and users too.
2. On the server, the token and the entities, with yours in place of the examples:
   ```sh
   printf %s "$TOKEN" | ./homeserver env set PET_FEEDER_HA_TOKEN -
   ./homeserver env set PET_FEEDER_DISPENSED sensor.feeder_dispensed_today
   ./homeserver env set PET_FEEDER_MEALS 08:00=20,14:00=20,20:00=20
   ./homeserver env set PET_FEEDER_FOOD binary_sensor.feeder_food_low
   ./homeserver env set PET_FEEDER_ERROR sensor.feeder_error
   ./homeserver env set PET_FEEDER_PET "the cat"      # or its name; unset: "the pet"
   ```
   Also there: `PET_FEEDER_GRACE` (minutes before a meal counts as missed; unset: 20),
   `PET_FEEDER_EMOJI` (the daily total's emoji as ntfy names it; unset: `paw_prints`) and
   `PET_FEEDER_HA_URL`, only for a Home Assistant that isn't this server's container
   (`http://homeassistant.local:8123`).
3. `scripts/feeder-watch.py --raw` prints what it reads, and `--dry-run` what it would send now.
   Nothing else to start: the timer's next run picks the settings up. A server installed before
   this feature gets the timer from `sudo scripts/bootstrap-host.sh`.
4. On the phone, subscribe to `homeserver-pet` in the ntfy app.

The first run leaves the meals before it alone, so it never starts with a false alarm. So does a
run after the server was off while two meals or more came due: what the sensor rose by meanwhile
can't be told apart, and only shows in the day's total. Its state
(what it already told, the last days' totals) is `/var/lib/homeserver-feeder-watch/state.json`.

**A dashboard.** `config/homeassistant/pet-feeder-dashboard.yaml` is an example for the same
entities: the feeder now, what it gave per day and when it had a problem. In Home Assistant:
Settings → Dashboards → Add dashboard → New dashboard from scratch, open it, ⋮ → Edit → ⋮ → Raw
configuration editor, paste the file and put your entities' names in.

**A feeder Home Assistant can't read.** `local/feeder.py`, when it exists, takes Home Assistant's
place as the source: it defines `configured(env)`, `read(env, state, now)` returning the snapshot
that `home_assistant()` in the script documents, and `CONDITIONS` for what can go wrong on the way
to the feeder. The meals, messages and settings above stay the same, and `doctor` leaves the tip out.

## A robot vacuum's weekly plan

For a robot vacuum that Home Assistant knows (the Home module), with Home Assistant alone: no
script, no setting in `.env`. Each day of the week is **Off**, **Vacuum** or **Vacuum and mop**, with a
button for each. On a planned day the robot cleans the whole home once:
as soon as nobody is home between 09:00 and 21:00, or else at **Clean at**, with someone home or
not. Coming home in the middle lets it finish, and a room cleaned by hand earlier that day doesn't
cancel the plan's run. The panel also says when the next clean is ("Tomorrow at 14:30 · vacuum and
mop") and shows the battery with a plug in its icon while it charges.

"Nobody is home" is `zone.home` at 0: the people in Settings → People whose phone (the Home
Assistant app) or another tracker says where they are. With nobody tracked, it only cleans at
Clean at.

**What the robot's integration must expose.** The robot (`vacuum.`) and its battery are enough. A
binary sensor that is on while it charges adds the "Charging" line, and a select with the cleaning
mode makes **Vacuum and mop** set the mop; without one, the robot cleans the way its app has it.

**Setup.**

1. Copy `config/homeassistant/robot-vacuum/robot_vacuum.yaml` to
   `local/homeassistant/robot-vacuum/` and put your robot's entities in place of the four the
   file's first lines list (Settings → Devices & services → your robot). The cleaning mode's two
   options are the select's own words: Developer tools → States shows them.
2. In Home Assistant, Developer tools → YAML → Check configuration, then Restart.
3. The dashboard: Settings → Dashboards → Add dashboard → New dashboard from scratch, open it,
   ⋮ → Edit → ⋮ → Raw configuration editor, and paste
   `config/homeassistant/robot-vacuum/robot-vacuum-dashboard.yaml` with your robot's names in.
4. Pick the days and a time on the dashboard. Every day starts Off, so nothing cleans before that.

## An old laptop as the server

Notes from running the server on a laptop. `./homeserver bootstrap` does the host side on Debian
13: it ignores the lid, masks suspend, blanks the screen, caps the battery charge at 80%
(`CHARGE_LIMIT=60` sets another cap, and `CHARGE_LIMIT=0` skips it), turns off Wi-Fi power saving
on Realtek cards and prefers the 5 GHz band.

- **RAM.** 8 GB runs the stack, and 16 GB is comfortable. `bootstrap` sets up compressed swap in
  RAM, and `earlyoom` stops the biggest process when memory runs out, with a message to the phone,
  before the machine hangs. If the kernel crashes anyway, the machine reboots by
  itself. If it freezes whole, its hardware watchdog reboots it, when it has one:
  `scripts/host-check.sh` tells whether it was seen counting.
- **Battery.** Check that it isn't swollen. A laptop has no "power on after power loss" setting,
  so the battery is what keeps it up through short power cuts.
- **Ethernet if you can.** On Wi-Fi, 2.4 GHz may be too slow for a Blu-ray remux (about 21
  Mbit/s), and playback then stops every few minutes; 5 GHz or a cable fixes it. After moving a
  running server from Wi-Fi to a cable, `docker compose restart tsdproxy`.
- **An unused NVIDIA card** should show as *powered off when idle* in `scripts/host-check.sh`.
  Otherwise it wastes 5 to 15 W. Idle power at the wall is around 10 to 20 W.
- **A USB 3 cable for an external drive.** A phone cable does USB 2 only, about 38 MB/s.
  `lsusb -t` should show `5000M` on the drive's line, not `480M`.
- **Firmware settings.** Leave the integrated graphics on. Turn Secure Boot off only if Debian
  won't boot.
