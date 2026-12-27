# Architecture

This server gives one household its own private versions of the apps it would otherwise rent: films,
photos, passwords, money, lists, the smart home. It runs on one computer at home and answers only to
the household's own devices.

This page explains how the parts work together, where the security boundaries are, and why the design
is as it is. Three other pages have the rest:

- [inventory.md](inventory.md) lists what runs: every module, container, network, port and shared
  folder. A script writes it from the code, so this page doesn't repeat it.
- [runbook.md](runbook.md) says how to set up, restore and repair each module.
- [cli.md](cli.md) is the reference for the `./homeserver` command and the module files.

The design leaves out several things on purpose: many users or tenants, public web apps, RAID, and
Kubernetes.

## Where things live

| Folder | What it holds |
|---|---|
| `stacks/` | One folder per module: a `compose.yaml` with its containers, and a `module.toml` that tells the CLI what it needs and how to set it up. |
| `services/` | The small programs written for this project, such as the search adapter. Most run in a plain Python container that mounts the folder. |
| `config/` | The configuration files that apps read. |
| `scripts/` | Setup steps, the updater, and the checks that timers run on the server. |
| `homeserver`, `cli/` | The command that installs and runs the modules. |
| `tests/` | The checks that CI runs on every change. |
| `local/` | One server's own modules and additions. Updates of the project never touch it. |

The repository holds configuration and never data. Everything that differs between two servers is a
setting in `.env`, which git ignores. The apps' data is in `APPDATA_DIR`, one folder per app, and the
media folders are separate settings. To move to another machine you copy those folders and `.env`.

## You ask for a film

A lowercase name in this diagram is a container.

```mermaid
sequenceDiagram
  actor You
  participant seerr
  participant radarr
  participant prowlarr
  participant arr-recovery
  participant decypharr
  participant Debrid as TorBox or Real-Debrid
  participant jellyfin
  You->>seerr: Ask for a film
  seerr->>radarr: Add it and search
  radarr->>prowlarr: Which releases are there?
  prowlarr-->>radarr: Releases from your indexers
  Note over radarr: Scores them and<br/>picks the best
  radarr->>arr-recovery: Download this one
  arr-recovery->>decypharr: Pass it on, unless it failed before
  decypharr->>Debrid: Add it to the account
  Debrid-->>decypharr: The files, as a mounted folder
  decypharr-->>radarr: Done, here is a link to the file
  Note over radarr: Files the link<br/>in the library
  radarr->>jellyfin: There is a new film
  You->>jellyfin: Play
  jellyfin->>Debrid: Read the file through the mount
```

Two ideas make this work:

- **The film never lands on your disk.** `decypharr` mounts the debrid account as a folder
  (`DEBRID_MOUNT`). The library (`LIBRARY_DIR`) holds only links to files in that folder, so a film
  takes a few hundred bytes. `jellyfin` follows the link when you press
  play.
- **Each app believes it talks to an ordinary one.** `decypharr` presents itself to `radarr` as the
  download program qBittorrent, and the search adapter presents Torrentio to `prowlarr` as an ordinary
  indexer. The apps need no changes.

Series take the same path through `sonarr`. `bazarr` then looks for subtitles. When a download fails or
nothing is found, `arr-recovery` searches again within limits, and tells your phone when it gives up.

[requests.md](requests.md) has the details: the search adapter, the scores, and the language rules.

## A change reaches a server

```mermaid
flowchart LR
  pr["Pull request"] -->|CI passes| main["main"]
  main -->|CI passes again| deployable["deployable"]
  deployable -->|make release<br/>signs a tag| tag["Signed release"]
  tag --> beta["beta"]
  tag -->|final releases only| stable["stable"]
  deployable -.->|UPDATE_CHANNEL=main| server[["The server's updater,<br/>every 5 minutes"]]
  beta -.->|UPDATE_CHANNEL=beta| server
  stable -.->|UPDATE_CHANNEL=releases<br/>the default| server
```

`main`, `deployable`, `beta` and `stable` are branches. CI moves `deployable` to a commit on `main`
only when every check passed on it, so no server follows `main` itself.

On the server, a timer runs `scripts/deploy.py`. When the branch it follows has moved, the updater:

1. Checks the signature of the release against the keys in the version that is installed now. On the
   `main` channel nothing is signed, so that server trusts whoever can push.
2. Moves the checkout forward and lets `./homeserver init` add new folders and secrets.
3. Does only what the changed files need: it recreates a container whose compose file changed, rebuilds
   a changed service, or restarts a container whose configuration changed.
4. Waits up to five minutes for those containers to be healthy. If one isn't, it returns to the version
   before, tells your phone, and doesn't try that version again.

The timer does nothing until you set `AUTO_UPDATE=yes`. `./homeserver update` runs the same steps by hand.

## The daily backup

```mermaid
flowchart LR
  db["Databases that can't be<br/>copied while they run"] -->|dump| appdata[("APPDATA_DIR")]
  appdata --> backrest["backrest"]
  own[("Your photos, documents<br/>and pictures")] --> backrest
  backrest --> first[("First repository<br/>the server's own disk")]
  backrest --> second[("Second repository<br/>another disk")]
  backrest -.->|optional| offsite[("Third repository<br/>another building")]
```

`backrest` runs restic, which encrypts the data and stores each piece once. A plan runs 24 hours after
its last success, not at a fixed hour, so a server that was off catches up when it starts.

A database that is copied while it writes may not open again. The Photos, Passwords and Money modules
therefore write a dump of theirs to `APPDATA_DIR`, and the backup takes the dump and skips the live
files. `scripts/backup-watch.py` reads the results every hour and tells your phone when a plan failed or
is late.

The third repository accepts new copies from the server and refuses to delete any. Someone who takes
over the server can destroy the first two, and not that one.

Films and series aren't backed up, because they can be fetched again. The runbook has
[every plan](runbook.md#backups-backups), [what isn't covered](runbook.md#what-is-not-backed-up) and
[how to restore](runbook.md#restoring).

## Security boundaries

| Boundary | What enforces it | What it doesn't stop |
|---|---|---|
| The internet can't reach the apps | Each app has an address only inside your tailnet, the private network that Tailscale makes between your devices. No port is forwarded on the router. | Whoever is on the tailnet. Several apps have no sign-in of their own, so the tailnet is their only door. |
| The apps can't reach your devices | The [tailnet policy](runbook.md#before-you-install-tailscale) you set at install time | Without that policy, an app that is taken over can reach your other devices. |
| Inside the server, the other apps can't reach your backups, passwords, money, photos or documents | Docker networks: containers talk only when they share one. Each of these five has its own, which only `uptime-kuma` joins too, to check that they answer. A test fails if another app joins one. A firewall rule closes the way through the tailnet: it drops TCP connections from containers on Docker's networks to port 443 of a Tailscale address. | Most other apps share the network `proxy` and can talk; the [inventory](inventory.md#networks) shows which. A container on the server's own network, such as `tsdproxy`, reaches every container by its address. The firewall rule comes with `./homeserver bootstrap`: without it, the way through the tailnet is open. |
| An app sees only its own files | Each container mounts only the folders it needs, read-only where it can. The root of the media disk is never mounted. | The backups read everything, so `backrest` is worth protecting most. |
| An app can't control Docker | TSDProxy and the metrics read Docker through `monitoring-docker-proxy`, which refuses every write. | They can read the settings of each container, and some of those are keys. |
| The download agent, an AI, can't act freely | It has no keys and no way out except its provider's API. `arr-recovery` carries out what it asks, with limits. | A wrong suggestion that you accept. |
| A CI job can't reach the house | A network of its own, and a firewall rule on the host that blocks private addresses | A job can use the internet. |
| Nobody else can put code on your server | Signed releases, on the `releases` and `beta` channels | The `main` channel has no signature. |

[SECURITY.md](../SECURITY.md#how-a-server-is-kept-safe) lists the open ports, the apps without a
sign-in, and how to check a release yourself.

## Decisions

**Everything is a Docker Compose service.** The host needs Docker and nothing else for the apps, so
moving to another machine is a copy and not a new installation. Each module is a Compose profile:
`COMPOSE_PROFILES` in `.env` decides what runs, and plain `docker compose` commands see the same choice
as `./homeserver`.

**Tailscale, not a domain and a reverse proxy.** TSDProxy gives each app its own machine name on the
tailnet, with a real certificate. It is free, it works on mobile data and behind a provider's shared
address, and nothing faces the internet. The price is that every device needs the Tailscale app, and
that the names appear in the public certificate logs. The alternative was a DuckDNS name with Caddy,
which adds a proxy to run and a service to depend on.

**A debrid service, not torrents at home.** The service does the downloading, so there is no torrent
traffic from your address and no large disk to buy. The price is a subscription: when it ends, the links
in the library point to nothing.

**No shared database.** An app that needs one brings its own, so you can remove or restore a module
without touching another.

**Music stays manual.** Lidarr was tried and removed: it manages albums, and single tracks and DJ edits
don't fit. The `music-requests` module covers asking for one track or one album.

**Every image has a fixed version.** Nothing changes until a commit changes it. Renovate proposes each
update as a pull request, so it passes the same checks as any other change. Rebuilds of the same version
and patches of apps that keep no data of yours merge by themselves; the rest wait for a person.

**Every container has a memory limit that swap can't stretch.** A container that goes over it restarts
alone, and the rest of the server doesn't slow down.

**Only Python's standard library.** The CLI, the scripts and the services install no packages, so there
is nothing to keep up to date and nothing to break on a new machine.

**Backups on your own hardware.** They are free and private. The price is that a fire takes the server
and both disks, unless you set up the third repository.

## The machine

The design assumes an x86 computer with 8 GB of memory, or 16 GB for every module, and an Intel or AMD
graphics chip. It has run on an everyday Linux laptop, and since then on a 2018 laptop with Debian 13 as
a server of its own.

- **Why the graphics chip.** Away from home, a film often has to be converted to fit the connection. A
  chip with Quick Sync or VA-API does that easily: an 8th-generation Intel converts a 4K episode at 1.8
  times its playing speed. Without one, `jellyfin` uses the processor.
- **Why not a Raspberry Pi.** It has no hardware video encoder, and Immich's image recognition is slow on
  it.
- **Why not a rented server.** It has no graphics chip, storage is expensive, your photos would leave the
  house, and the debrid services block many datacentre addresses.

It hasn't been run on ARM or on a NAS. `./homeserver bootstrap` prepares Debian 13 only. On another Linux
with Docker the modules run, and the host settings are yours to make.
