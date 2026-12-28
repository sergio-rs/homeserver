# What runs on the server

<!-- Written by scripts/inventory.py from the compose files and each module.toml. Don't edit it. -->

This page lists every module, container, network, open port and shared folder. `scripts/inventory.py` writes it from `stacks/*/compose.yaml` and `stacks/*/module.toml`, and a test fails when it is out of date. [architecture.md](architecture.md) explains how the parts work together, and why.

## Modules

The server is made of 21 modules, 60 containers in all. A module runs when it is chosen, with the ones it needs. `core` always runs.

| Module | Name | What it does | Needs | Containers |
|---|---|---|---|---|
| [`core`](#core) | Home dashboard | Private, secure access from your devices. |  | 3 |
| [`media`](#media) | Movies & series | Your own streaming app, for the films you have. |  | 1 |
| [`automation`](#automation) | Requests | Ask for a title, the server looks for it. | `media` | 16 |
| [`music`](#music) | Music | Your own Spotify, for the music you have. |  | 1 |
| [`music-requests`](#music-requests) | Music requests | Ask for a song or an album, and it lands in your music. | `music` | 3 |
| [`friends`](#friends) | Friends | Friends ask for access in a form, and you approve it from your phone. |  | 2 |
| [`reading`](#reading) | Books & manga | Your books and manga on your phone, Kindle, or Kobo. |  | 4 |
| [`vault`](#vault) | Passwords | All your passwords, safe on every device. |  | 2 |
| [`photos`](#photos) | Photos | Your photos, searchable like Google Photos. |  | 4 |
| [`finance`](#finance) | Money | See where your money goes. |  | 7 |
| [`tasks`](#tasks) | To-do lists | Lists and boards for you and your family. |  | 1 |
| [`documents`](#documents) | Documents | Your papers, found by typing a word. |  | 2 |
| [`calendar`](#calendar) | Calendar and contacts | Your calendars and contacts, on your own server. |  | 1 |
| [`home`](#home) | Home | Your smart home in one private app. |  | 2 |
| [`sync`](#sync) | File sync | Folders kept in sync between your phone and the server. |  | 1 |
| `agents` | Shared AI memory | Your AI assistants remember you on every device. | `sync` | 0 |
| [`files`](#files) | Files | Your files in the browser, and a link to share one. |  | 1 |
| [`dns`](#dns) | Ad blocking | Fewer ads and trackers on every device at home. |  | 1 |
| [`ops`](#ops) | Phone alerts | A ping on your phone when something stops working. |  | 4 |
| [`backups`](#backups) | Backups | A daily copy of everything, on a second disk. |  | 1 |
| [`ci-runner`](#ci-runner) | CI runner | Your private repo's GitHub Actions jobs, on this server. |  | 3 |

## What needs what

An arrow goes from a part to what it can't work without. A box is a part of the server, with its containers under its name. A hexagon is a service outside the server. This is the list that `./homeserver panel` reads to say where a failure starts ([cli.md](cli.md#the-status-board)).

```mermaid
flowchart LR
  n0["<b>Private network</b><br/>tsdproxy<br/>monitoring-docker-proxy"]
  n1{{"Tailscale"}}
  n0 --> n1
  n2["<b>Player</b><br/>jellyfin"]
  n3["<b>Cloud library</b><br/>DEBRID_MOUNT"]
  n2 --> n3
  n4["<b>Requests</b><br/>seerr"]
  n4 --> n2
  n5["<b>Series</b><br/>sonarr"]
  n4 --> n5
  n6["<b>Films</b><br/>radarr"]
  n4 --> n6
  n7["<b>Search</b><br/>prowlarr<br/>torznab-torrentio<br/>flaresolverr"]
  n5 --> n7
  n8["<b>Downloads</b><br/>decypharr<br/>debrid-proxy"]
  n5 --> n8
  n6 --> n7
  n6 --> n8
  n9{{"TorBox"}}
  n8 --> n9
  n10{{"Real-Debrid"}}
  n8 --> n10
  n11["<b>Tunnel</b><br/>warp"]
  n8 --> n11
  n3 --> n8
  n12["<b>Subtitles</b><br/>bazarr"]
  n12 --> n5
  n12 --> n6
  n13{{"Cloudflare"}}
  n11 --> n13
  n14["<b>Recovery</b><br/>arr-recovery"]
  n14 --> n5
  n14 --> n6
  n15["<b>Music requests</b><br/>soulbeet<br/>slskd<br/>music-share"]
  n16["<b>Music</b><br/>navidrome"]
  n15 --> n16
  n17["<b>Friends</b><br/>friends-join<br/>friends-admin"]
  n17 --> n2
  n18["<b>Daily copy</b><br/>vaultwarden-backup"]
  n19["<b>Vault</b><br/>vaultwarden"]
  n18 --> n19
  n20["<b>Finances</b><br/>sure-web<br/>sure-worker<br/>sure-postgres<br/>sure-redis<br/>sure-backup<br/>sure-schedule<br/>sure-statements"]
  n21{{"Enable Banking"}}
  n20 --> n21
  n22["<b>CI</b><br/>ci-runner<br/>ci-runner-2"]
  n23{{"GitHub"}}
  n22 --> n23
```

Almost every part also needs **Private network** (`tsdproxy`, `monitoring-docker-proxy`), which gives each app its address, so the diagram leaves it out. These need nothing else: Ad blocking, Alerts, Backups, Books & manga, Calendar, Documents, File sync, Files, Gallery, Home automation, Home page, Lists, Monitoring.

## Networks

Containers reach each other by name when they share a network. The diagram shows the containers that are on more than one network, and so join them.

```mermaid
flowchart LR
  n0["agent-egress"]
  n1(["<b>agent</b><br/>3 containers"])
  n0 --- n1
  n2(["<b>egress</b><br/>1 container"])
  n0 --- n2
  n3["arr-recovery"]
  n3 --- n1
  n4(["<b>proxy</b><br/>32 containers"])
  n3 --- n4
  n5["immich-server"]
  n6(["<b>immich</b><br/>4 containers"])
  n5 --- n6
  n7(["<b>photos</b><br/>2 containers"])
  n5 --- n7
  n8["paperless"]
  n9(["<b>documents</b><br/>2 containers"])
  n8 --- n9
  n10(["<b>paperless</b><br/>2 containers"])
  n8 --- n10
  n11["soulbeet"]
  n11 --- n4
  n12(["<b>soulseek</b><br/>3 containers"])
  n11 --- n12
  n13["sure-web"]
  n14(["<b>finance</b><br/>3 containers"])
  n13 --- n14
  n15(["<b>sure</b><br/>6 containers"])
  n13 --- n15
```

`uptime-kuma` is on 7 networks, so the diagram leaves it out: `backups`, `documents`, `finance`, `photos`, `proxy`, `soulseek`, `vault`.

No container joins these to another network: `ci-jobs`, `ci-jobs-2`, `ci-register`, `emule`, `friends-admin`, `friends-join`, `monitoring`.

A container on `host` has no network of its own. It uses the server's, so it can reach every container and every port that answers on the server alone.

`warp-exit` has no network of its own: it uses `warp`'s.

| Network | Reaches the internet | Containers on it, by module |
|---|---|---|
| `proxy` | Yes | automation: `arr-recovery`, `bazarr`, `debrid-proxy`, `decypharr`, `flaresolverr`, `prowlarr`, `radarr`, `recyclarr`, `seerr`, `sonarr`, `torznab-torrentio`, `warp`<br/>calendar: `radicale`<br/>core: `homepage`<br/>dns: `adguardhome`<br/>files: `filebrowser`<br/>home: `ha-mcp-proxy`, `homeassistant`<br/>media: `jellyfin`<br/>music: `navidrome`<br/>music-requests: `music-share`, `soulbeet`<br/>ops: `beszel`, `ntfy`, `uptime-kuma`<br/>reading: `kavita`, `kavita-tailscale`, `shelfmark`, `suwayomi`<br/>sync: `syncthing`<br/>tasks: `vikunja`<br/>vault: `vaultwarden-backup` |
| `sure` | Yes | finance: `sure-backup`, `sure-postgres`, `sure-redis`, `sure-schedule`, `sure-web`, `sure-worker` |
| `immich` | Yes | photos: `immich-machine-learning`, `immich-postgres`, `immich-redis`, `immich-server` |
| `agent` | No | automation: `agent-egress`, `arr-agent`, `arr-recovery` |
| `finance` | Yes | finance: `sure-statements`, `sure-web`<br/>ops: `uptime-kuma` |
| `soulseek` | Yes | music-requests: `slskd`, `soulbeet`<br/>ops: `uptime-kuma` |
| `backups` | Yes | backups: `backrest`<br/>ops: `uptime-kuma` |
| `documents` | Yes | documents: `paperless`<br/>ops: `uptime-kuma` |
| `paperless` | Yes | documents: `paperless`, `paperless-redis` |
| `photos` | Yes | ops: `uptime-kuma`<br/>photos: `immich-server` |
| `vault` | Yes | ops: `uptime-kuma`<br/>vault: `vaultwarden` |
| `ci-jobs` | Yes | ci-runner: `ci-runner` |
| `ci-jobs-2` | Yes | ci-runner: `ci-runner-2` |
| `ci-register` | Yes | ci-runner: `ci-runner-register` |
| `egress` | Yes | automation: `agent-egress` |
| `emule` | Yes | automation: `amule` |
| `friends-admin` | No | friends: `friends-admin` |
| `friends-join` | No | friends: `friends-join` |
| `monitoring` | Yes | core: `monitoring-docker-proxy` |
| `host` | The server's own | core: `tsdproxy`<br/>ops: `beszel-agent` |

## Ports open on the server

No other container publishes a port on the server. A container on the [`host` network](#networks) opens its ports itself, and the compose files don't list them.

| Port | Container | Module | Where it answers |
|---|---|---|---|
| `53/tcp` | `adguardhome` | dns | The server alone, or the address in `DNS_LAN_IP` |
| `53/udp` | `adguardhome` | dns | The server alone, or the address in `DNS_LAN_IP` |
| `2375/tcp` | `monitoring-docker-proxy` | core | The server alone |
| `4662/tcp` | `amule` | automation | Every address the server has |
| `4672/udp` | `amule` | automation | Every address the server has |
| `5000/tcp` | `kavita` | reading | The server alone, or the address in `KAVITA_LAN_IP` |
| `8384/tcp` | `syncthing` | sync | The server alone |
| `22000/tcp` | `syncthing` | sync | Every address the server has |
| `50300/tcp` | `slskd` | music-requests | The server alone, or the address in `SOULSEEK_LISTEN_ADDRESS` |

## Folders that containers share

This is how files get from one app to another. An arrow into a folder means that the container writes there, and an arrow out of it means that the container only reads it. `APPDATA_DIR` and the other names in capitals are settings in `.env`. The folders that one container alone uses are under its module, [below](#containers-by-module).

The diagrams leave out `backrest`, which also reads the whole of `APPDATA_DIR`.

```mermaid
flowchart LR
  n0[("DEBRID_MOUNT")]
  n1["arr-recovery"]
  n0 --> n1
  n2[("APPDATA_DIR/arr-recovery")]
  n1 --> n2
  n3[("LIBRARY_DIR")]
  n1 --> n3
  n4["bazarr"]
  n0 --> n4
  n5[("ANIME_DIR<br/>SERIES_DIR")]
  n4 --> n5
  n4 --> n3
  n6[("MOVIES_DIR")]
  n4 --> n6
  n7["decypharr"]
  n7 --> n0
  n7 --> n3
  n8["jellyfin"]
  n5 --> n8
  n0 --> n8
  n3 --> n8
  n6 --> n8
  n9["navidrome"]
  n0 --> n9
  n10[("MUSIC_SOULBEET_DIR")]
  n10 --> n9
  n11["radarr"]
  n0 --> n11
  n11 --> n3
  n11 --> n6
  n12["slskd"]
  n13[("SOULBEET_DOWNLOADS_DIR")]
  n12 --> n13
  n14["sonarr"]
  n0 --> n14
  n14 --> n5
  n14 --> n3
  n15["soulbeet"]
  n15 --> n10
  n15 --> n13
  n16["torznab-torrentio"]
  n2 --> n16
```

```mermaid
flowchart LR
  n0["sure-backup<br/>sure-web<br/>sure-worker"]
  n1[("APPDATA_DIR/sure/storage")]
  n0 --> n1
  n2["sure-schedule"]
  n3[("APPDATA_DIR/sure/statements")]
  n2 --> n3
  n2 --> n1
  n4["sure-statements"]
  n4 --> n3
```

| Folder | Written by | Only read by |
|---|---|---|
| `ANIME_DIR` | `bazarr`, `sonarr` | `jellyfin` |
| `APPDATA_DIR/arr-recovery` | `arr-recovery` | `torznab-torrentio` |
| `APPDATA_DIR/beszel/socket` | `beszel`, `beszel-agent` |  |
| `APPDATA_DIR/friends/invites` | `friends-admin` | `friends-join` |
| `APPDATA_DIR/sure/statements` | `sure-schedule`, `sure-statements` |  |
| `APPDATA_DIR/sure/storage` | `sure-backup`, `sure-schedule`, `sure-web`, `sure-worker` |  |
| `APPDATA_DIR/tsdproxy/authkey` |  | `kavita-tailscale`, `tsdproxy`, `warp-exit` |
| `APPDATA_DIR/vaultwarden/data` | `vaultwarden`, `vaultwarden-backup` |  |
| `DEBRID_MOUNT` | `decypharr` | `arr-recovery`, `bazarr`, `jellyfin`, `navidrome`, `radarr`, `sonarr` |
| `DOCUMENTS_DIR` | `filebrowser` | `backrest` |
| `LIBRARY_DIR` | `arr-recovery`, `bazarr`, `decypharr`, `radarr`, `sonarr` | `backrest`, `jellyfin` |
| `MOVIES_DIR` | `bazarr`, `radarr` | `jellyfin` |
| `MUSIC_SOULBEET_DIR` | `soulbeet` | `navidrome` |
| `PHOTOS_DIR` |  | `backrest`, `immich-server` |
| `SERIES_DIR` | `bazarr`, `sonarr` | `jellyfin` |
| `SOULBEET_DOWNLOADS_DIR` | `slskd`, `soulbeet` |  |

## Containers by module

**Writes** and **Only reads** list what each container mounts: its own data, folders of yours, and files of this repository. **Address** is the name in `https://<name>.<tailnet>`.

### core

Home dashboard. Private, secure access from your devices.

| Container | Image | Address | Networks | Writes | Only reads |
|---|---|---|---|---|---|
| `homepage` | `ghcr.io/gethomepage/homepage` | `home` | `proxy` |  | `APPDATA_DIR/homepage/bookmarks.yaml`<br/>`APPDATA_DIR/homepage/services.yaml`<br/>`config/homepage` |
| `monitoring-docker-proxy` | `linuxserver/socket-proxy` |  | `monitoring` |  | `/var/run/docker.sock` |
| `tsdproxy` | `almeidapaulopt/tsdproxy` |  | `host` | `APPDATA_DIR/tsdproxy/data` | `APPDATA_DIR/tsdproxy/authkey`<br/>`config/tsdproxy/tsdproxy.yaml` |

### media

Movies & series. Your own streaming app, for the films you have.

| Container | Image | Address | Networks | Writes | Only reads |
|---|---|---|---|---|---|
| `jellyfin` | `jellyfin/jellyfin` | `jellyfin` | `proxy` | `APPDATA_DIR/jellyfin/cache`<br/>`APPDATA_DIR/jellyfin/config` | `ANIME_DIR`<br/>`DEBRID_MOUNT`<br/>`LIBRARY_DIR`<br/>`MOVIES_DIR`<br/>`SERIES_DIR` |

### automation

Requests. Ask for a title, the server looks for it.

| Container | Image | Address | Networks | Writes | Only reads |
|---|---|---|---|---|---|
| `agent-egress`<br/>with the extra `agent` | built from `services/agent-egress` |  | `agent`, `egress` |  |  |
| `amule`<br/>with the extra `emule` | `ngosang/amule` | `emule` | `emule` | `APPDATA_DIR/amule`<br/>`EMULE_DIR/incoming`<br/>`EMULE_DIR/temp` |  |
| `arr-agent`<br/>with the extra `agent` | built from `services/arr-agent` |  | `agent` | `APPDATA_DIR/arr-agent` |  |
| `arr-recovery` | `python` |  | `agent`, `proxy` | `APPDATA_DIR/arr-recovery`<br/>`LIBRARY_DIR/downloads/manual`<br/>`LIBRARY_DIR/downloads/sonarr` | `DEBRID_MOUNT`<br/>`LIBRARY_DIR`<br/>`services/arr-recovery` |
| `bazarr`<br/>with the extra `subtitles` | `lscr.io/linuxserver/bazarr` | `bazarr` | `proxy` | `ANIME_DIR`<br/>`APPDATA_DIR/bazarr`<br/>`LIBRARY_DIR`<br/>`MOVIES_DIR`<br/>`SERIES_DIR` | `DEBRID_MOUNT` |
| `debrid-proxy` | `python` |  | `proxy` |  | `services/debrid-proxy` |
| `decypharr` | `cy01/blackhole` | `debrid` | `proxy` | `APPDATA_DIR/decypharr`<br/>`APPDATA_DIR/decypharr-cache`<br/>`DEBRID_MOUNT`<br/>`LIBRARY_DIR` |  |
| `flaresolverr`<br/>with the extra `flaresolverr` | `ghcr.io/flaresolverr/flaresolverr` |  | `proxy` |  |  |
| `prowlarr` | `lscr.io/linuxserver/prowlarr` | `prowlarr` | `proxy` | `APPDATA_DIR/prowlarr` |  |
| `radarr` | `lscr.io/linuxserver/radarr` | `radarr` | `proxy` | `APPDATA_DIR/radarr`<br/>`LIBRARY_DIR`<br/>`MOVIES_DIR` | `DEBRID_MOUNT` |
| `recyclarr` | `ghcr.io/recyclarr/recyclarr` |  | `proxy` | `APPDATA_DIR/recyclarr` | `config/recyclarr/recyclarr.yml`<br/>`config/recyclarr/settings.yml` |
| `seerr` | `ghcr.io/seerr-team/seerr` | `requests` | `proxy` | `APPDATA_DIR/seerr` |  |
| `sonarr` | `lscr.io/linuxserver/sonarr` | `sonarr` | `proxy` | `ANIME_DIR`<br/>`APPDATA_DIR/sonarr`<br/>`LIBRARY_DIR`<br/>`SERIES_DIR` | `DEBRID_MOUNT` |
| `torznab-torrentio` | `python` |  | `proxy` |  | `APPDATA_DIR/arr-recovery`<br/>`services/torznab-torrentio` |
| `warp` | `caomingjun/warp` |  | `proxy` | `APPDATA_DIR/warp` |  |
| `warp-exit`<br/>with the extra `warp-exit` | `tailscale/tailscale` |  | `warp`'s | `APPDATA_DIR/warp-exit` | `APPDATA_DIR/tsdproxy/authkey` |

### music

Music. Your own Spotify, for the music you have.

| Container | Image | Address | Networks | Writes | Only reads |
|---|---|---|---|---|---|
| `navidrome` | `deluan/navidrome` | `music` | `proxy` | `APPDATA_DIR/navidrome` | `DEBRID_MOUNT`<br/>`MUSIC_DIR`<br/>`MUSIC_SOULBEET_DIR` |

### music-requests

Music requests. Ask for a song or an album, and it lands in your music.

| Container | Image | Address | Networks | Writes | Only reads |
|---|---|---|---|---|---|
| `music-share` | `python` | `music-share` | `proxy` | `APPDATA_DIR/music-sync/inbox` | `APPDATA_DIR/music-sync`<br/>`services/music-share` |
| `slskd` | `slskd/slskd` |  | `soulseek` | `APPDATA_DIR/slskd`<br/>`SOULBEET_DOWNLOADS_DIR` | `SOULSEEK_SHARE_DIR` |
| `soulbeet` | `docker.io/docccccc/soulbeet` | `soulbeet` | `proxy`, `soulseek` | `APPDATA_DIR/soulbeet`<br/>`MUSIC_SOULBEET_DIR`<br/>`SOULBEET_DOWNLOADS_DIR` | `services/soulbeet` |

### friends

Friends. Friends ask for access in a form, and you approve it from your phone.

| Container | Image | Address | Networks | Writes | Only reads |
|---|---|---|---|---|---|
| `friends-admin` | `python` | `friends` | `friends-admin` | `APPDATA_DIR/friends/decisions`<br/>`APPDATA_DIR/friends/invites`<br/>`APPDATA_DIR/friends/links` | `APPDATA_DIR/friends/people`<br/>`services/friends` |
| `friends-join` | `python` | `join` | `friends-join` | `APPDATA_DIR/friends/requests` | `APPDATA_DIR/friends/invites`<br/>`APPDATA_DIR/friends/results`<br/>`services/friends` |

### reading

Books & manga. Your books and manga on your phone, Kindle, or Kobo.

| Container | Image | Address | Networks | Writes | Only reads |
|---|---|---|---|---|---|
| `kavita` | `lscr.io/linuxserver/kavita` |  | `proxy` | `APPDATA_DIR/kavita` | `MEDIA_DRIVE/library` |
| `kavita-tailscale` | `tailscale/tailscale` | `kavita` | `proxy` | `APPDATA_DIR/kavita-tailscale` | `APPDATA_DIR/tsdproxy/authkey`<br/>`config/kavita-tailscale` |
| `shelfmark` | `ghcr.io/calibrain/shelfmark` | `books` | `proxy` | `APPDATA_DIR/shelfmark`<br/>`BOOKS_DIR` | `scripts/book-metadata.py` |
| `suwayomi`<br/>with the extra `manga` | `ghcr.io/suwayomi/suwayomi-server` | `manga` | `proxy` | `APPDATA_DIR/suwayomi`<br/>`MANGA_DOWNLOADS_DIR` |  |

### vault

Passwords. All your passwords, safe on every device.

| Container | Image | Address | Networks | Writes | Only reads |
|---|---|---|---|---|---|
| `vaultwarden` | `vaultwarden/server` | `vault` | `vault` | `APPDATA_DIR/vaultwarden/data` |  |
| `vaultwarden-backup` | `vaultwarden/server` |  | `proxy` | `APPDATA_DIR/vaultwarden/backups`<br/>`APPDATA_DIR/vaultwarden/data` | `scripts/vaultwarden-backup.sh` |

### photos

Photos. Your photos, searchable like Google Photos.

| Container | Image | Address | Networks | Writes | Only reads |
|---|---|---|---|---|---|
| `immich-machine-learning` | `ghcr.io/immich-app/immich-machine-learning` |  | `immich` | `APPDATA_DIR/immich/model-cache` |  |
| `immich-postgres` | `ghcr.io/immich-app/postgres` |  | `immich` | `APPDATA_DIR/immich/postgres`<br/>`APPDATA_DIR/immich/postgres-socket` |  |
| `immich-redis` | `valkey/valkey` |  | `immich` |  |  |
| `immich-server` | `ghcr.io/immich-app/immich-server` | `photos` | `immich`, `photos` | `APPDATA_DIR/immich/cache`<br/>`IMMICH_UPLOAD_DIR` | `PHOTOS_DIR` |

### finance

Money. See where your money goes.

| Container | Image | Address | Networks | Writes | Only reads |
|---|---|---|---|---|---|
| `sure-backup` | `ghcr.io/we-promise/sure` |  | `sure` | `APPDATA_DIR/sure/backups`<br/>`APPDATA_DIR/sure/storage` | `APPDATA_DIR/sure/config` |
| `sure-postgres` | `postgres` |  | `sure` | `APPDATA_DIR/sure/postgres` |  |
| `sure-redis` | `redis` |  | `sure` | `APPDATA_DIR/sure/redis` |  |
| `sure-schedule` | `ghcr.io/we-promise/sure` |  | `sure` | `APPDATA_DIR/sure/statements`<br/>`APPDATA_DIR/sure/storage` | `config/sure` |
| `sure-statements` | `python` | `finance-import` | `finance` | `APPDATA_DIR/sure/statements/inbox` | `services/sure-statements` |
| `sure-web` | `ghcr.io/we-promise/sure` | `finance` | `finance`, `sure` | `APPDATA_DIR/sure/storage` |  |
| `sure-worker` | `ghcr.io/we-promise/sure` |  | `sure` | `APPDATA_DIR/sure/storage` |  |

### tasks

To-do lists. Lists and boards for you and your family.

| Container | Image | Address | Networks | Writes | Only reads |
|---|---|---|---|---|---|
| `vikunja` | `vikunja/vikunja` | `tasks` | `proxy` | `APPDATA_DIR/vikunja/db`<br/>`APPDATA_DIR/vikunja/files` |  |

### documents

Documents. Your papers, found by typing a word.

| Container | Image | Address | Networks | Writes | Only reads |
|---|---|---|---|---|---|
| `paperless` | `ghcr.io/paperless-ngx/paperless-ngx` | `documents` | `documents`, `paperless` | `APPDATA_DIR/paperless/consume`<br/>`APPDATA_DIR/paperless/data`<br/>`APPDATA_DIR/paperless/export`<br/>`APPDATA_DIR/paperless/media` |  |
| `paperless-redis` | `valkey/valkey` |  | `paperless` |  |  |

### calendar

Calendar and contacts. Your calendars and contacts, on your own server.

| Container | Image | Address | Networks | Writes | Only reads |
|---|---|---|---|---|---|
| `radicale` | `ghcr.io/kozea/radicale` | `calendar` | `proxy` | `APPDATA_DIR/radicale/data` |  |

### home

Home. Your smart home in one private app.

| Container | Image | Address | Networks | Writes | Only reads |
|---|---|---|---|---|---|
| `ha-mcp-proxy`<br/>with the extra `mcp` | `python` | `ha-mcp` | `proxy` |  | `services/ha-mcp-proxy` |
| `homeassistant` | `ghcr.io/home-assistant/home-assistant` | `ha` | `proxy` | `APPDATA_DIR/homeassistant`<br/>`APPDATA_DIR/homeassistant-media` | `local/homeassistant` |

### sync

File sync. Folders kept in sync between your phone and the server.

| Container | Image | Address | Networks | Writes | Only reads |
|---|---|---|---|---|---|
| `syncthing` | `syncthing/syncthing` | `sync` | `proxy` | `APPDATA_DIR/syncthing` |  |

### files

Files. Your files in the browser, and a link to share one.

| Container | Image | Address | Networks | Writes | Only reads |
|---|---|---|---|---|---|
| `filebrowser` | `gtstef/filebrowser` | `files` | `proxy` | `APPDATA_DIR/filebrowser/cache`<br/>`APPDATA_DIR/filebrowser/data`<br/>`DOCUMENTS_DIR` | `config/files/config.yaml` |

### dns

Ad blocking. Fewer ads and trackers on every device at home.

| Container | Image | Address | Networks | Writes | Only reads |
|---|---|---|---|---|---|
| `adguardhome` | `adguard/adguardhome` | `dns` | `proxy` | `APPDATA_DIR/adguardhome/conf`<br/>`APPDATA_DIR/adguardhome/work` |  |

### ops

Phone alerts. A ping on your phone when something stops working.

| Container | Image | Address | Networks | Writes | Only reads |
|---|---|---|---|---|---|
| `beszel`<br/>with the extra `metrics` | `henrygd/beszel` | `metrics` | `proxy` | `APPDATA_DIR/beszel/data`<br/>`APPDATA_DIR/beszel/socket` |  |
| `beszel-agent`<br/>with the extra `metrics` | `henrygd/beszel-agent` |  | `host` | `APPDATA_DIR/beszel/agent`<br/>`APPDATA_DIR/beszel/socket` | `APPDATA_DIR/beszel/agent/key.pub`<br/>`APPDATA_DIR/beszel/agent/token`<br/>`MEDIA_DRIVE/.beszel` |
| `ntfy` | `binwiederhier/ntfy` | `ntfy` | `proxy` | `APPDATA_DIR/ntfy` |  |
| `uptime-kuma`<br/>with the extra `uptime` | `louislam/uptime-kuma` | `uptime` | `backups`, `documents`, `finance`, `photos`, `proxy`, `soulseek`, `vault` | `APPDATA_DIR/uptime-kuma` | `config/monitoring/monitors.json`<br/>`scripts/monitoring-kuma.cjs` |

### backups

Backups. A daily copy of everything, on a second disk.

| Container | Image | Address | Networks | Writes | Only reads |
|---|---|---|---|---|---|
| `backrest` | built from `services/backrest` | `backup` | `backups` | `APPDATA_DIR/backrest/cache`<br/>`APPDATA_DIR/backrest/config`<br/>`APPDATA_DIR/backrest/data`<br/>`APPDATA_DIR/backrest/databases`<br/>`APPDATA_DIR/backrest/tmp`<br/>`APPDATA_DIR/immich/database-backups`<br/>`BACKUP_DIR/restic`<br/>`BACKUP_DIR/restores`<br/>`BACKUP_DRIVE_DIR/restic` | `APPDATA_DIR`<br/>`DOCUMENTS_DIR`<br/>`LIBRARY_DIR`<br/>`PHOTOS_DIR`<br/>`PICTURES_DIR`<br/>`scripts/database-copies.sh`<br/>`scripts/immich-dump.sh` |

### ci-runner

CI runner. Your private repo's GitHub Actions jobs, on this server.

| Container | Image | Address | Networks | Writes | Only reads |
|---|---|---|---|---|---|
| `ci-runner` | built from `stacks/ci-runner` |  | `ci-jobs` | `ci-runner-registration` |  |
| `ci-runner-2`<br/>with the extra `second-repo` | built from `stacks/ci-runner` |  | `ci-jobs-2` | `ci-runner-2-registration` |  |
| `ci-runner-register` | built from `stacks/ci-runner` |  | `ci-register` | `ci-runner-2-registration`<br/>`ci-runner-registration` |  |
