<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/logo-dark.svg">
    <img src="docs/images/logo-light.svg" alt="homeserver" height="72">
  </picture>
</h1>

Your own films, photos, passwords, budgets and to-do lists on a computer at home, each at a private HTTPS address that only your devices can open. You install it by modules with Docker Compose, and you can take one module or all of them.

![A 49-second tour without sound: films and series in Jellyfin on a computer and Streamyfin on a phone, music in Navidrome with a phone's playlists beside it, manga in Kavita with an e-reader and a phone, the home in Home Assistant, money in Sure, passwords in Vaultwarden with two-factor codes in Aegis on a phone, coding agents in T3 Code, quick looks at photos, papers, to-do lists, the calendar, files and file sync, film requests, ad blocking, alerts, monitoring and backups, the installer's menu, and the MIT license](docs/images/tour.webp)

```console
$ git clone https://github.com/sergio-rs/homeserver && cd homeserver
$ ./homeserver init        # asks what you want, then sets it up
$ ./homeserver up
```

[See the apps in pictures](docs/apps.md), [let a coding agent install it](#install-it-with-an-agent), or [set up your phone](docs/phone.md).

## How I use it

This is the server of my own home. It runs on a laptop that stays on, with most of the modules below. Every screen opens it with an app made for it, and they all talk to the same private addresses.

| | | |
|---|---|---|
| ![Streamyfin on a phone: a series to continue watching, rows of what is next and recently added, the libraries, the series as a grid of posters, and one series with its summary in Spanish](docs/images/phone-streamyfin.gif) | ![The ntfy app on a phone: the subscribed topics, each with its own mascot icon and how many messages it holds, then the Cat topic with a message for every meal the feeder gave](docs/images/phone-ntfy.gif) | ![The Home Assistant app on a phone: an office radiator's thermostat with its power and schedule, a robot vacuum with its weekly plan, and a pet feeder's meals for the day, with the camera pictures blurred](docs/images/phone-ha.gif) |
| **Films and series on the phone:** a Jellyfin app (here Streamyfin) carries on where the TV stopped. The key in the status bar is Tailscale. | **The server's messages** (ntfy): a topic for each kind of message. | **The home** (Home Assistant): the same dashboards as in the browser, and the phone's sensors for automations. |

- **The phone.** [docs/phone.md](docs/phone.md) has the app for each module, on Android and iPhone, what to enter in it and how to check it. With an Android phone plugged in over USB, `./homeserver phone install` installs the ones that are on F-Droid and says what to do in each.
- **The computer.** Every app opens in a browser at its address. Each app also has an API, so a desktop can show the server without a browser. The four cards below are from [dots](https://github.com/sergio-rs/dots), my desktop for Arch Linux, which puts the server's films, music, books, photos and home in its bar.
- **The e-readers.** A Kobo and a Kindle run KOReader, which downloads from Kavita over the home network and keeps your page in sync. See [Books and manga](docs/apps.md#books-and-manga-kavita).
- **The TV.** A Jellyfin app on the TV, signed in with your Jellyfin user.


<details>
<summary>The server on a desktop, in four cards</summary>

| | |
|---|---|
| ![A Reading card under a desktop's top bar: a search box, four manga to continue reading shown as covers, and two more to read later](docs/images/desktop-card-reading.webp) | ![A Home card under a desktop's top bar: temperature, humidity and CO2, a switch for a light strip and one for a radiator plug, and the cats' litter box visits and food today, 50 of 60 g](docs/images/desktop-card-home.webp) |
| **Reading** (Kavita): the books and manga you have open, and the ones you saved for later. | **Home** (Home Assistant): the room's air, the lights and plugs as switches, and the cats' day. |
| ![A Watching card under a desktop's top bar: a search box, a line saying one download needs a look, and four series to continue watching shown as posters](docs/images/desktop-card-watching.webp) | ![A Homeserver card under a desktop's top bar: 25 of 25 checks up, all fine, then CPU 32%, memory 48%, disk 84%, temperature 56 degrees, load and uptime, and links to open Immich, Vikunja, Kuma and Beszel](docs/images/desktop-card-server.webp) |
| **Watching** (Jellyfin and Requests): what you left half watched, and whether a download needs a look. | **The server** (Uptime Kuma and Beszel): how many checks are up, the machine's load, and a link to each app. |

</details>

A device away from home needs only Tailscale on. One that can't run Tailscale, like most e-readers, works at home and reads offline what it downloaded there.

## What you can run

`./homeserver modules` lists the same modules from the files in `stacks/*/module.toml`. A ★ marks the ones in the recommended preset, `all-in-one`.

| For | What you get | Module | Uses |
|---|---|---|---|
| **Access** | **Home dashboard** (always on). Your apps, each at a private address that only your devices can open. | `core` | [Tailscale](https://tailscale.com), [TSDProxy](https://github.com/almeidapaulopt/tsdproxy), [Homepage](https://gethomepage.dev) |
| **Media** | **Movies & series.** ★ Your own streaming app for the films you have, on the TV, phone or browser. | `media` | [Jellyfin](https://jellyfin.org) |
| | **Music.** Your own Spotify for the music you have, with covers, playlists and offline downloads in the free Subsonic apps. | `music` | [Navidrome](https://www.navidrome.org) |
| | **Music requests.** Ask for a song or an album: it downloads from Soulseek, gets its tags and cover, and lands in your music. Off unless you name it. Needs a Soulseek account, which is free. | `music-requests` | [Soulbeet](https://github.com/terry90/soulbeet), [slskd](https://github.com/slskd/slskd) |
| | **Friends.** Send a friend a link: they fill in a form, you approve all or part from your phone, and the server makes their accounts. Only the form is on the internet. Off unless you name it. | `friends` | A small page of this repo's own |
| | **Books & manga.** Your ebooks and manga in one library, on a Kindle or a Kobo with KOReader at home, with your place kept in sync. Ask for a book, or follow a manga, and it lands there. | `reading` | [Kavita](https://www.kavitareader.com), [Shelfmark](https://github.com/calibrain/shelfmark), [Suwayomi](https://github.com/Suwayomi/Suwayomi-Server) |
| | **Requests.** Ask for a title and the server looks for it in the indexers and debrid account you set up, without filling your disk. Needs a TorBox or Real-Debrid account. | `automation` | [Seerr](https://github.com/seerr-team/seerr), Radarr, Sonarr, Prowlarr, Bazarr, [Decypharr](https://github.com/sirrobot01/decypharr) |
| **Photos** | **Photos.** Your photo folder as a timeline you can search by face, place or thing. | `photos` | [Immich](https://immich.app) |
| **Passwords** | **Passwords.** ★ All your passwords, safe on every device, with the free Bitwarden apps. | `vault` | [Vaultwarden](https://github.com/dani-garcia/vaultwarden) |
| **Money and lists** | **Money.** ★ Accounts, budgets and spending, with your bank linked. | `finance` | [Sure](https://github.com/we-promise/sure) |
| | **To-do lists.** ★ Shopping lists, chores and projects, shared and synced to your phone. | `tasks` | [Vikunja](https://vikunja.io) |
| | **Documents.** ★ Invoices, contracts, payslips and letters: drop in a PDF or a photo of a page and find it later by any word in it. | `documents` | [Paperless-ngx](https://docs.paperless-ngx.com) |
| | **Calendar and contacts.** The calendar and contacts apps you already use keep their data on your server, in step on every device. | `calendar` | [Radicale](https://radicale.org) |
| **Home** | **Home.** A private dashboard to see and control your smart home devices. | `home` | [Home Assistant](https://www.home-assistant.io/) |
| **Files** | **File sync.** A folder on your phone or computer, kept in sync with the server, like your 2FA app's backups. | `sync` | [Syncthing](https://syncthing.net) |
| | **Shared AI memory.** Claude Code, Codex and OpenCode remember you on every computer and on the server, and keep your ideas in your to-do lists. Plays through **File sync**. | `agents` | Syncthing, Vikunja |
| | **Files.** Your documents folder in the browser: open, upload and download from any device, and send a link to a file. | `files` | [FileBrowser Quantum](https://filebrowserquantum.com) |
| **Monitoring** | **Phone alerts.** ★ A ping on your phone when something stops working, and a page that shows how the server is doing. | `ops` | [ntfy](https://ntfy.sh), [Uptime Kuma](https://github.com/louislam/uptime-kuma), [Beszel](https://beszel.dev) |
| **Backups** | **Backups.** A daily encrypted copy of your data on a second disk. | `backups` | [Backrest](https://github.com/garethgeorge/backrest) |
| **Network** | **Ad blocking.** Fewer ads and trackers on every device at home, with nothing to install on them. Only on when you enable it by name. | `dns` | [AdGuard Home](https://adguard.com/adguard-home/overview.html) |
| **Development** | **CI runner.** One private repository's GitHub Actions jobs, run on this server. Only on when you enable it by name. | `ci-runner` | GitHub Actions runner |

Every module works on its own, except **Requests**, which plays through **Movies & series**, and **Shared AI memory**, which keeps its memory in **File sync**. Add **Backups** to any setup that keeps data you care about.

<details>
<summary>Extras some modules have</summary>

Some modules have extras. The ones marked "on" come with their module. The others wait for `./homeserver enable <module>+<extra>`:

| Extra | | What it adds |
|---|---|---|
| `automation+subtitles` | on | Subtitles in your language, found by themselves (Bazarr). |
| `automation+flaresolverr` | on | Gets searches past a site's Cloudflare check (FlareSolverr). |
| `automation+agent` |  | An AI that fixes stuck requests for you. Needs Claude or ChatGPT. |
| `automation+emule` |  | Downloads from the eMule network (aMule). |
| `automation+warp-exit` |  | Your phone gets past a network block with one tap in Tailscale (Cloudflare WARP). |
| `reading+manga` | on | Follow a manga and download its chapters (Suwayomi). |
| `home+mcp` |  | Your AI assistant (Claude Code, Codex or OpenCode) reads your home's states and history, and can't control anything. |
| `ops+uptime` | on | Uptime checks: a ping when an app stops answering (Uptime Kuma). |
| `ops+metrics` | on | A page with the server's memory, disk and each app's use (Beszel). |
| `ci-runner+second-repo` |  | A second, smaller runner for another private repository. |

</details>

| Preset | Modules |
|---|---|
| `all-in-one` (recommended) | `media`, `vault`, `finance`, `tasks`, `documents`, `ops` |
| `jellyfin` | `media` |
| `passwords` | `vault` |
| `money` | `finance` |
| `everything` | Every module but the three you name yourself, Music requests, Ad blocking and the CI runner (needs a second disk for the backups) |
| `custom` | None: you pick each module and extra |

## What you need

- **A machine that stays on.** Any x86 PC, mini PC or laptop with 8 GB of RAM or more, or 16 GB if you want everything. An Intel or AMD iGPU lets Jellyfin transcode in hardware, and it plays without one. [docs/architecture.md](docs/architecture.md#the-machine) says why.
- **Linux with Docker Engine and Docker Compose 2.24 or newer.** The maintainer's server runs Debian 13, where `./homeserver bootstrap` installs Docker for you. CI installs two presets every week on a fresh Ubuntu 26.04 runner.
- **Git**, to get the repo. A fresh Debian doesn't have it: `sudo apt install git`.
- **Python 3.11 or newer** for the CLI. It uses only the standard library, so there is nothing to install.
- **A free [Tailscale](https://tailscale.com) account**, with MagicDNS and HTTPS certificates turned on (step 2 below). Your apps join your tailnet with a key you paste once.
- **Optional:** a second disk for the backups, and a paid TorBox or Real-Debrid account for Requests.

## Install

To see the whole flow before you install, run `scripts/cli-demo.sh`. It uses fake `docker` and `make` in a temporary folder, so it starts and changes nothing.

1. On a fresh Debian 13 host, install Docker, Tailscale and the host settings:

	```console
	$ ./homeserver bootstrap
	```

	The script also installs automatic security updates and the tools the setup scripts use. On a laptop it keeps the machine awake with the lid shut. It ends with a link to sign this server in to Tailscale, and waits until you have signed in. On a host that already runs Docker you can skip it, at a cost: the server then doesn't update by itself, and two local ports stay open that `./homeserver doctor` warns about ([SECURITY.md](SECURITY.md#how-a-server-is-kept-safe)).

	Run every other command as your normal user, without `sudo`. As root, `.env` and the apps' files would belong to root, so `./homeserver` refuses.

2. In the Tailscale admin console, open the [DNS page](https://login.tailscale.com/admin/dns). Make sure **MagicDNS** is on and click **Enable HTTPS Certificates**. Without them, every address shows a certificate warning. Note the tailnet DNS name (like `tail1234.ts.net`), which `init` asks for.

3. Pick your modules:

	```console
	$ ./homeserver init
	```

	![The installer in a terminal: ./homeserver init offers a list of presets, asks where to keep the data and a few things only you know, then says what is left before ./homeserver up](docs/images/demo.gif)

	`init` asks for a preset or your own modules, one folder for the data and your films, and the few things only you know, such as the tailnet name from step 2. Each question says where to find the answer, and you can leave one empty for later. To keep films on another disk afterwards, point that one folder at it, as in `./homeserver env set MOVIES_DIR /mnt/disk/films`. [docs/cli.md](docs/cli.md#init) describes each step of `init`.

	In a script, pass a preset, modules, or both, and `--data FOLDER` for the data folder:

	```console
	$ ./homeserver init --preset all-in-one
	$ ./homeserver init --modules media,vault,ops,backups
	```

4. Check that nothing is missing:

	```console
	$ ./homeserver doctor
	```

	`doctor` lists anything still missing and how to add it. Running `init` again asks only the questions still open. The comments in [.env.example](.env.example) explain each setting.

5. Start the modules, then let each app configure itself:

	```console
	$ ./homeserver up
	$ ./homeserver setup
	```

	`setup` creates the admin accounts, connects the apps to each other and saves their API keys in `.env`. `./homeserver setup --list` shows each step and why any is skipped.

	No Tailscale name or key yet? `./homeserver up --force` and then `./homeserver setup` start and configure the apps anyway. They have no address until you save both (`./homeserver init` asks again) and run `./homeserver up` once more.

6. Open the addresses that `./homeserver urls` prints, on a phone or computer with the Tailscale app signed in to your account. The first time, an address can take up to half a minute to open while its certificate is made. If the browser gives up, load it again. If none opens, `./homeserver doctor` says whether Tailscale refused your key or your network has HTTPS certificates turned off. With more than ten apps, the first ten addresses open and the rest follow over the next hours: Let's Encrypt gives one internet connection 10 new certificates every 3 hours, and `doctor` lists the ones still waiting.

### Signing in the first time

`setup` ends with how to sign in to each of your apps the first time, and `./homeserver urls` prints it again under the addresses. `setup` creates the accounts it can and saves their passwords in `.env`. `./homeserver env get JELLYFIN_PASSWORD` prints one.

The password manager has sign-up closed. `./homeserver signup` opens it while you create your account at its address, and closes it again once the account exists, after 15 minutes, or when you press Ctrl-C. Your master password is never stored on the server.

[docs/runbook.md](docs/runbook.md) has each app's details.

To add a module later, run `./homeserver enable photos`, then `up` and `setup photos`. To remove one, run `./homeserver disable photos`, then `./homeserver up --remove-disabled`. A disabled module's data stays in `APPDATA_DIR`.

## Install it with an agent

A coding agent (Claude Code, Codex, OpenCode) can do the install and look after the server afterwards. Clone the repo on the machine, open your agent in that folder and tell it what you want:

```text
Install this home server for me. I want films and series, passwords and phone alerts.
Follow docs/agents.md.
```

The agent runs the commands, reads their JSON and fixes what `doctor` reports. It comes back to you for the few things that are yours: the Tailscale account and its key, an account with a debrid service if you want requests, your `sudo` password on a fresh machine, and your own passwords. Secrets are typed by you in your terminal and never pass through the agent. [docs/agents.md](docs/agents.md) is the guide it follows.

The rules, skills and guardrails I give my own agents, and how I run them in T3 Code, are in [agent-setup](https://github.com/sergio-rs/agent-setup).

## Staying up to date

New versions come out as releases, and each one has passed every check in CI. Once you say yes, the server installs them by itself. Every five minutes it looks for a new one, applies it, and goes back to the version before if an app doesn't start well. `init` asks whether you want this in a terminal. Otherwise `./homeserver update --auto on` turns it on, and `--auto off` turns it off again. `./homeserver update --check` shows what a new version changes, `./homeserver update` installs it now, and `./homeserver changes` lists what the last updates brought.

Each release is a signed tag on `main`, on a commit that CI has passed, with the pull requests it carries as its notes. The `stable` branch that servers follow moves to that commit. A server installs a release only when a key in `config/release-signers` of the version it runs signed it. [SECURITY.md](SECURITY.md#checking-a-release-yourself) shows how to check that yourself before the first install. Versions are numbered like `v1.0.1`, and `./homeserver --version` prints yours. A version that isn't final yet comes out as betas first (`v1.1.0-beta.1`). A server gets those only if you set `UPDATE_CHANNEL=beta` ([docs/cli.md](docs/cli.md#update)).

## The apps

| | |
|---|---|
| ![Jellyfin, four views in turn: the home page with what to continue watching, the films as a grid of posters, the anime series, and the page of one series with its seasons](docs/images/jellyfin.gif) | ![Immich on a demo server with sample photos: the timeline grouped by day, the albums, one album, the places the photos were taken, a search for "a cat" that finds the cat photos, and one photo with its details](docs/images/immich.gif) |
| **Films and series** (Jellyfin) | **Photos** (Immich) |
| ![Home Assistant, two tabs in turn: a robot vacuum with its weekly plan, and an office with its air sensors and a radiator's thermostat](docs/images/home-assistant.gif) | ![Paperless-ngx with invented papers, three views in turn: the documents as a grid with their tags, a search that finds a word inside them, and one document open](docs/images/paperless.gif) |
| **The home** (Home Assistant) | **Documents** (Paperless-ngx) |

[docs/apps.md](docs/apps.md) shows most of the apps, with what each does and where else you can open it.

## How it fits together

Each module is a folder in `stacks/` with a `compose.yaml` and a `module.toml`. The root [compose.yaml](compose.yaml) includes every stack. Each service carries its module's Compose profile, so `COMPOSE_PROFILES` in `.env` decides what runs. Plain `docker compose` commands see the same selection as `./homeserver`.

Configuration that belongs to the apps lives in `config/`. The setup steps live in `scripts/`, and the small services written for this repo live in `services/`. Service data stays outside the repo, in `APPDATA_DIR`.

- **Private by default.** Each service gets its own address on your [Tailscale](https://tailscale.com) network, `https://<name>.<tailnet>`, with a real certificate. Nothing is open to the internet and there are no ports to forward. Services have no host ports, with two exceptions. File sync's port 22000 lets in only the devices you paired, and the eMule ports (4662, 4672) are open only while that extra is on. Two more ports answer on the server itself and nowhere else unless you say so: the book reader's (5000), for an e-reader on your home network, and Soulseek's (50300).
- **One command per job.** `./homeserver init` writes `.env`, generates the secrets and creates the folders. `doctor` says what is still missing and how to fix it. `up` starts what you picked, and `setup` configures each app through its API, so you skip most first-run wizards. `./homeserver` alone shows the whole server at a glance, `panel` keeps it on screen, and `new` starts a module of your own in `local/stacks/`, which updates never touch.
- **Re-runnable.** Every `homeserver` command converges to the same state, and the setup steps are safe to run again. A second `init` changes nothing, and a set secret is never replaced.
- **Bounded.** Every container has a memory limit that swap can't stretch. A runaway service restarts alone instead of slowing the whole machine.
- **Pinned and checked.** Images are pinned to versions. Renovate opens a pull request per update, and CI runs the tests, the compose check, gitleaks and a weekly Trivy scan.
- **Usable by scripts and agents.** Every command takes `--json` and never prompts outside a terminal. Exit codes are fixed.

`./homeserver panel` keeps the whole server on screen in a terminal: load, disks, the last backup, every app by module, and what each depends on.

![The panel in a terminal: all 25 apps well, CPU, memory and both disks with their free space, the last backup 12 minutes ago, a box per module with a dot per app, and a box listing what depends on what](docs/images/panel.webp)

## Before you rely on it

This repo began as one person's server, shared so that others can run the same setup. Some defaults still show it:

- Jellyfin uses an Intel or AMD iGPU for transcoding (`QSV_DEVICE`) when it finds one, and plays without hardware transcoding otherwise.
- Audio, subtitles and film info follow `MEDIA_LANGUAGE` in `.env`, and only Spain's Spanish has the full set of rules. [Language and country](docs/runbook.md#language-and-country) lists what the other languages lack.
- The Backrest plans cover the media folders in `.env.example`. Edit the plans in Backrest's web UI to match your disks.

## Lawful use

This software automates tools that you choose and configure: indexers, debrid accounts, download clients and, with Music requests, a peer-to-peer network (Soulseek). With Requests, every indexer is one you name: setup connects none by itself. It hosts no content and comes with no access to any. You are responsible for using it only with content you have the right to access, and for following the law where you live and the terms of the services you connect.

## More

- [docs/agents.md](docs/agents.md) is what a coding agent follows to install and run the server.
- [docs/apps.md](docs/apps.md) shows the apps in pictures.
- [docs/cli.md](docs/cli.md) is the command reference, with the JSON output and the module file format.
- [docs/runbook.md](docs/runbook.md) has the host setup, each module's details and troubleshooting, [what you can swap for something you already have](docs/runbook.md#use-what-you-already-have), and [how to uninstall](docs/runbook.md#uninstalling).
- [docs/architecture.md](docs/architecture.md) explains how the parts work together, the security boundaries and the reasons for the design.
- [docs/inventory.md](docs/inventory.md) lists every container, network, open port and shared folder, with diagrams.
- [docs/requests.md](docs/requests.md) explains how Requests finds and chooses a release.
- [docs/brand.md](docs/brand.md) has the logo's and the terminal's colours.
- [SECURITY.md](SECURITY.md) says how a server is kept safe, how to [check a release yourself](SECURITY.md#checking-a-release-yourself) and how to report a security problem.
- [CONTRIBUTING.md](CONTRIBUTING.md) is for ideas, bug reports and pull requests.
- `docs/images/demo.tape` records the installer animation above again after a CLI change.

## License

MIT, see [LICENSE](LICENSE).
