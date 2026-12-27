# The homeserver CLI

`./homeserver` sits at the root of the repo. It installs and runs the server by modules, and follows the [CLI standard](cli-standard.md). It needs Python 3.11 or newer and uses only the standard library. The `make init`, `make check` and `make up` targets call it.

To try the commands without changing anything, run `scripts/cli-demo.sh`. It runs the real CLI on a copy of the repo in a temporary folder, with fake `docker` and `make`, and deletes the folder at the end. Its `init` starts without a `.env`, so it asks what a first install asks; at the data-folder question, Enter takes a folder inside the temporary one (the demo sets `HOMESERVER_DATA_DEFAULT`, which replaces the folder `init` offers). `scripts/cli-demo.sh doctor` runs one command there. `DEMO_FAIL=arr-init` makes that step fail.

## Global flags

Global flags go before or after the command, as in `./homeserver --json doctor` or `./homeserver doctor --json`. `./homeserver` on its own prints where to start and the list of commands.

| Flag | Effect |
|---|---|
| `--json` | stdout carries one JSON object and nothing else. Progress and the output of setup steps go to stderr. No command prompts. Every object has `ok`, true exactly when the exit code is 0, so the shapes below leave it out unless they say more about it. `next` is always a list. |
| `--dry-run` | Prints what the command would change or run, and changes nothing. |
| `--no-color` | Plain text. `NO_COLOR`, `TERM=dumb` and output that is not a terminal also turn color off. `FORCE_COLOR` turns it on. |
| `-v`, `--verbose` | Streams the output of setup steps instead of showing a spinner. |
| `-y`, `--yes` | Accepts the defaults and never prompts. A stdin or stderr that is not a terminal, `CI` and `--json` do the same. |
| `-h`, `--help` | Help for the CLI, or for one command, as in `./homeserver setup -h`. |
| `--version` | Prints the version this folder is on, as `homeserver v1.0.1`, and does nothing else. Commits after a release show as `v1.0.1-3-g1a2b3c4`: three commits past it, at `1a2b3c4`. With `--json`: `{"ok": true, "version": "v1.0.1", "commit": "<the full commit>", "deployed": <Unix time of the last update, or null>}`. |
| `--contains COMMIT` | Says whether the version this folder is on includes COMMIT, as `homeserver v1.0.1 includes 1a2b3c4`, and does nothing else: run on the server, it tells whether a change is live. It exits 1 when it doesn't, or when this folder has never seen the commit. With `--json`: what `--version` returns, with `"contains"`, and `ok` the same as it. |

**Colors.** Every command takes its colors from one table, the brand's tokens ([docs/brand.md](brand.md)): `primary`, a blue, for what you act on (the open question, a command to run, an address, a tip, what is picked), `success` green for what is done or well, `warning` amber for what is worth a look, `destructive` red for what failed, and `border` grey for frames. The text and the background are your terminal's own. The colors are 24-bit where the terminal says it takes them (`COLORTERM=truecolor`), else the nearest of 256, else the 16 basic ones, which your terminal's own theme shades. The 24-bit and 256 shades are made for a dark background. On a light one the CLI uses darker steps: it takes the background from `COLORFGBG` where the terminal sets it (as in `0;15`), and where it doesn't, it asks the terminal for its background color. `COLORFGBG` always wins, so if the terminal answers wrong or not at all, set it yourself: `COLORFGBG='0;15' ./homeserver doctor`. Without color the marks tell the states apart.

In a terminal, the `init` preset list takes ↑, ↓, Enter and → (change what's in the preset), and shows under it what the preset at the cursor includes. ← in the checklist and in the second-disk question goes back to the list. The checklist takes ↑ and ↓ (or `j` and `k`), space, `a` for all, and Enter. With `ACCESSIBLE` set, or on a terminal without animation, both ask for numbers instead, and a preset or module name typed in place of a number works too. Without a UTF-8 locale, or with `TERM=linux`, the output uses ASCII symbols.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Done. For `doctor`, nothing is at the `error` level. |
| 1 | A check or a step failed. `init` and `setup` exit 1 when a step fails. `up` also exits 1 when `doctor` finds an error and `--force` is absent. |
| 2 | Bad usage, such as an unknown module, a missing argument or an unknown flag. With `--json`, stdout is `{"ok": false, "error": "..."}`. |
| 130 | Cancelled with Ctrl-C or Esc in a prompt. |

Every command except `bootstrap` exits 2 when run as root or with `sudo`, and says to run it as your normal user: as root, `.env` and the apps' files would belong to root. A `.env` this user can't read exits 1 with the `chown` that takes it back.

## Commands

### `modules`

Lists every module, whether it is on, what it requires, and its extras.

`--json` returns `{"modules": [{"name", "title", "icon", "tagline", "summary", "enabled", "always", "requires", "recommends", "extras": [{"name", "icon", "summary", "enabled", "default"}], "urls", "questions": [{"label", "key", "help", "link", "values", "choices": [{"name", "key", "link"}], "optional", "secret", "asked_by_init", "fix", "save"}]}], "presets": [{"name", "icon", "title", "tagline", "modules"}]}`. `questions` is what the module asks (its `[[ask]]` entries), whether it is on or off and whether it is answered or not, so an agent can tell the person what to fetch before it turns the module on: `help` says what the answer is for and where it is found, `link` is the address to open, `values` lists the answers of a question with a list, `choices` the accounts of a question that takes one of several keys (its own `key` is then empty), `fix` says how to answer it, in words for a person, and `save` lists the commands that save the answer, each reading it on standard input: one per account of a question with `choices`, one otherwise. While the Tailscale network name isn't set (`TS_TAILNET` is empty or still `tailXXXX.ts.net`), `urls` is empty for every module and `addresses` says so, with the command that sets it. `overview`, `urls`, `setup` and `phone` do the same: no command prints the example name as an address.

### `enable MODULE[+EXTRA]...` and `disable NAME...`

`enable` turns modules and extras on in `COMPOSE_PROFILES` in `.env`. It also turns on what they require, so `enable automation` turns `media` on too. An extra named alone turns its module on, so `enable agent` means `automation+agent`. `all` means every module, and a preset's name means its modules. A module that comes on also turns on its default extras (`default = true`), its apps that can be turned off one by one: `enable ops` turns on `uptime` and `metrics` too, and `disable metrics` then turns Beszel off alone.

`disable` turns modules or extras off. It refuses a module that another enabled module requires. Disabling a module also disables its extras. The containers keep running until `./homeserver up --remove-disabled`.

Profiles in `COMPOSE_PROFILES` that are neither modules nor extras stay in place.

`OFFERED_APPS` in `.env` lists the default extras this server has already been given. When an update splits an app out of a module that is on, or adds one to it, `init` (which every update runs) turns that extra on once, so nothing stops running. An extra you turned off stays off.

`enable` ends with the questions that the modules it turned on still have open, as "Still to answer for Requests: Your TorBox or Real-Debrid account", and its next step is then `./homeserver init`, which asks them.

`--json` returns `{"enabled": [...], "extras": [...], "added_as_requirement": [...], "COMPOSE_PROFILES": "..."}`, and from `enable` also `"questions": [{"module", "label", "fix", "help", "save"}]`: those open questions, each with `help`, `save` and, for a question with a list, `values`, as `doctor` gives them.

### `new NAME`

Makes your own module in `local/stacks/NAME/`: a `compose.yaml` with one service (`--image`, by default a small test page, and `--port`, the port it listens on inside its container) and a `module.toml`. Git ignores `local/`, so updates never touch it, and `./homeserver modules`, `enable`, `disable`, `doctor` and `up` treat it like a shipped module. It refuses the name of a shipped module or a folder that exists. See [Your own modules](#your-own-modules).

`--json` returns `{"module": "...", "files": [...], "next": [...]}`.

### `init`

Sets up the first time, and is safe to run again.

1. If `.env` is missing, `init` copies `.env.example` to `.env`, and sets `TZ` to this machine's time zone and `PUID` and `PGID` to the user running it.
2. It sets the modules from `--preset NAME`, `--modules a,b+extra`, or both. Without either flag, on a first run in a terminal, it asks for a preset. Enter takes one as is, and → opens the checklist with its modules ticked. A preset without `backups` is followed by "Do you have a second disk for backups?", and Yes adds `backups`. `custom` ("Pick my own") opens the checklist: each module, with its extras one step in under it, so `automation+agent` sits two steps in, as `automation` sits under `media`. The modules sit under a heading per group ("Films, series and music", "Your own things", "Looking after the server"). Ticking an extra ticks its module and what that requires, ticking a module ticks its default extras, which you can then untick one by one, and unticking a module unticks its extras. A line under the list says what a tick brought or took along, and why: "Also ticked: Movies & series (Requests needs it)". A preset taken as is, `--preset` and `--modules` bring each module's default extras. On a later run, and in a script, it keeps the current modules: `enable` and `disable` change them.
3. On a new `.env`, it chooses the data folder (`DATA_DIR`) and puts every folder of `.env.example` inside it: `APPDATA_DIR` at `appdata`, the films under `media/library`, and so on. In a terminal it asks "Where should the server keep its data and your films?"; `--data FOLDER` answers it, with a whole path such as `/data` or `~/data` (any other exits 2); otherwise, and with `--json` or `--yes`, it takes `/srv` when this user can create `/srv/appdata`, `/srv/media` and `/srv/library` (as after `bootstrap`), and `~/homeserver-data` if not. A `.env` from before this question has no `DATA_DIR` line and keeps its folders as they are, and so does a `.env` that `init` didn't just create when one of its `/srv/...` folders exists already; `--data` on a server whose folders are set exits 2.
4. It creates each enabled module's folders and generates its secrets. A value that is set is never replaced. It also creates the missing folders under `DATA_DIR` that the enabled services mount (films, the library, photos); one it can't create, as on a disk that isn't plugged in, is skipped, and `doctor` reports it as missing. A folder outside `DATA_DIR`, such as a disk you pointed `MOVIES_DIR` at, is never created: `doctor` reports it when it's missing, since that means the disk isn't mounted.
5. It creates the `proxy` Docker network.
6. In a terminal, it asks each unanswered question of the enabled modules (their `[[ask]]` entries) and saves the answers. An empty answer, or "Later" in a list, leaves the question for later. Before the input line, a question whose answer comes from somewhere else says where: the address to open ("Open", a link in a terminal that takes one), what to do there ("Then"), what a right answer looks like ("Looks like") and what leaving it empty means ("Later"). The media module asks which language you watch in (`MEDIA_LANGUAGE`; English is the first choice, and Spain's and Latin America's Spanish, and Portugal's and Brazil's Portuguese, are separate choices), your country (`MEDIA_COUNTRY`) and dubbed or original audio (`MEDIA_AUDIO`). All three have a default (English, the language's own country, dubbed), so an unanswered one is a tip in `doctor` and never stops `up`. With `--json`, `--yes` or no terminal, it asks nothing: `doctor` lists each unanswered question as "<label>: not set yet" with the command that sets it. A question few people have an answer to is never asked here and only listed by `doctor`: the home module's "Pet feeder alerts" (`PET_FEEDER_HA_TOKEN`, for a pet feeder that Home Assistant knows; docs/examples.md, "Pet feeder alerts").
7. It runs the `prepare` setup steps. `--no-setup` skips them. A failed step makes `init` exit 1.
8. It lists what `doctor` would report.

`--json` returns `{"ok", "created_env", "selection", "steps", "actions", "problems"}`. `ok` is false when a step failed, and when Docker or Compose is missing, too old, stopped or not usable by this user: `init` then exits 1 with that problem and its fix first in `problems`, and skips the network. A problem that comes from an unanswered question has `"ask": true`, `help` and `save`, as in `doctor`.

### `doctor`

Checks the host and `.env` for the enabled modules. It changes nothing. It exits 1 if any problem is at the `error` level.

It prints each module once, as a heading with its checks under it, what fails first, and each fix under its check. In a terminal, a line longer than the screen goes on under its own text. Each check has a mark: ✖ fails, ▲ a warning, ◆ a tip, ✔ fine (`x`, `!`, `i` and `+` where the terminal has no Unicode). The last line says what to do: fix the lines marked ✖, or, with only warnings open, "1 warning worth a look first. Next: ./homeserver up", or that everything looks good.

It checks that:

- `make` is installed, and Docker and Compose 2.24 or newer are installed, running and usable by this user;
- every `env` key of an enabled module is set and is not an example value such as `tailXXXX.ts.net`;
- at least one key of each `any_env` group is set;
- every `paths` entry exists, and a file entry is not empty (a folder under `DATA_DIR` that `up` makes itself, such as the photos and documents folders that Backups mounts, isn't asked for);
- every required module is on, and it reports a missing recommended module as `info`;
- every generated secret exists (`warn`; `up` creates it);
- every profile in `COMPOSE_PROFILES` is a known module or extra (`warn`);
- no other container on the machine has a name this server uses (the names are fixed, so a Vaultwarden or Jellyfin of your own collides), and no other program listens on a port it publishes (`error`, with the command that names the program; this server's own containers don't count);
- the machine isn't clearly too small: less memory than a third of what the memory limits of the enabled apps add up to, or under 5 GB free on the disk that holds `APPDATA_DIR` (`warn`);
- every folder that a service of an enabled module mounts with `create_host_path: false` exists, since `up` would fail on it (listed together with everything else that's missing), and `docker compose config` succeeds, which is reported when nothing else failed;
- `QSV_DEVICE` exists (`info`; without it, Jellyfin plays without hardware transcoding);
- the firewall rule that keeps the machine's other users off the read-only Docker API on port 2375 is loaded, going by the systemd unit that loads it, since only root can list the rules themselves (`warn`, with `sudo scripts/docker-api-firewall.sh` as its fix: it loads the rule on any distribution with nftables, and `bootstrap` already does on Debian 13; on a system without nftables it is `info` and says so);
- with `OFFSITE_REPO_URL` set, when the newest offsite copy of the backups finished (`info`, as "Offsite copy: the last one finished 7 h ago"), and `warn` when that is older than `OFFSITE_MAX_AGE_DAYS`, when a plan never finished one, or when Backrest doesn't answer.

`--json` returns `{"ok": bool, "problems": [{"level": "error" | "warn" | "info", "module", "message", "fix"}], "passed": [...]}`. A question still unanswered also has `"ask": true`, `help`, which says what the answer is for and where the person finds it, and `save`, the commands that save the answer: each reads it on standard input, as `printf '%s\n' yes | ./homeserver env set AUTO_UPDATE -`. A question with `choices` has one command per account, and a question with a list also has `values`, the answers it takes. Its `fix` says the same for a person at a terminal. Every question that `init` asks is one of these, automatic updates included. `passed` lists the checks that passed, in the same shape with `level` set to `ok`.

### `up [SERVICE...]`

Creates the folders and secrets, runs the `prepare` setup steps of the enabled modules, runs `doctor`, creates the `proxy` network, then runs `docker compose up -d --remove-orphans`. So a module turned on with `enable` needs nothing between `enable` and `up`: its prepare step (Immich's database password, Home Assistant's trust in the proxy) runs here, as it does in `init`. A step leaves alone what is already done, and Home Assistant is restarted only when its step had something to write while it ran. A step that fails stops `up`, unless `--force`: then the steps after it still run and the apps start, and `up` ends with exit code 1 and says which step failed. With `SERVICE` arguments, it starts only those services. A service that started before its answer was saved, as TSDProxy does after `up --force` without the Tailscale key, is restarted so that it reads it.

It ends with one line per app: "up and answering" when every container of the module runs and passes its health check, "running" when none of them has a health check, "started, not answering yet" or "not well" with the containers' names. The health is what Docker reports (`status` shows it per container); a container Docker hasn't checked yet, since it runs a first check only after the check's interval, is checked on the spot with its own health check, and `up` waits up to 20 seconds for one that doesn't pass yet. While the Tailscale name or key is missing, it then says that the apps can't be opened yet and gives the command that saves each.

| Flag | Effect |
|---|---|
| `--force` | Starts even when `doctor` finds errors. With only answers missing, such as the Tailscale name and key, the apps run and `setup` works; an app gets its address once they are saved and `up` runs again. With a folder that isn't there, as on a disk that isn't plugged in, the services that mount it (and those that depend on them) are left as they are and the rest start; `--json` lists them in `not_started` as `{service: folder}`, and `next` names them. |
| `--remove-disabled` | First stops and removes the containers of modules and extras that are off. |

`--json` returns `{"ok": true, "steps", "actions", "problems", "apps": [{"module", "title", "icon", "state", "containers": [{"service", "state", "health"}]}], "missing": [{"message", "fix", "help", "save"}], "next"}`. An app's `state` is `answering`, `running`, `starting` or `down`. `missing` lists what the apps still need to get an address (the Tailscale name and key), each with the command that saves it, and is empty once both are set; `next` says the same, one step per item. `steps` lists the prepare steps as `setup` does. After `--force` with a prepare step that failed, `ok` is `false`, the exit code is 1 and `next` names the step, though the apps are started. When `up` doesn't start, it returns `{"ok": false, "steps": [...], "problems": [...], "next": [...]}`: `next` says what to do, and whether `--force` is worth it.

### `down`

Runs `docker compose down`. The data stays, and so do the images, the `proxy` network and `.env`. To remove those too, see "Uninstalling" in [runbook.md](runbook.md#uninstalling).

### `overview` (also `./homeserver` alone, once it's set up)

The whole server at a glance: the version and how it updates, memory, swap and the disks its folders are on, then each module with how many of its apps run, which aren't well, and its address, and last what needs a look (doctor's errors and warnings, with their fixes).

`--json` returns `{"version", "channel", "updates", "updated", "memory", "swap", "disks", "modules": [{"name", "title", "icon", "on", "local", "apps": [{"service", "state", "health"}], "urls"}], "attention": [...]}`. Sizes are in bytes and `updated` is a Unix time. A module's `urls` is empty until the Tailscale network name is set; the missing name is then in `attention`, with its command.

### `status`

Lists the containers with their state and health. `--json` returns `{"containers": [{"service", "state", "health"}]}`.
When the WARP container is present, even if stopped, `status` also checks for a Cloudflare block from
the server. It confirms a block when at least two IPv4 addresses fail directly and those same
addresses answer through WARP. The line says whether Torrentio and TorBox answer through WARP.
In JSON, `cloudflare` contains `state` (`no_block`, `blocked`, `warp_down`, `warp_degraded`, or
`inconclusive`) and the same `message`.

### `panel`

A status panel that fills the terminal and refreshes by itself. It shows:

- **The host:** the processor in use and its temperature, memory, each disk the server's folders are on, the backup disk, when the last backup was made, and how long the machine has been up. The first line has the version, when it was last updated, and how many parts are well.
- **The apps,** in groups (Media, Photos, Passwords, Tasks, Money, Home, System). Each part has a mark: `●` well, `▲` not well (unhealthy, starting or restarting), `✖` down, `▼` held back by something it needs, `○` off. A part that isn't well says why next to its name, and each group says how many of its parts are well (`8/9`). Only what is wrong has a color of its own: a part held back by another is dimmed, and in the chains only what isn't well has a mark.
- **What depends on what:** first each thing that is down with the parts it holds back, then the chains from the apps to what they need outside the server, such as `Requests → Player → Cloud library → Downloads → TorBox`.

`q`, Esc or Ctrl+C leaves, and `r` refreshes now. From 100 columns and 30 rows each group gets a box; at 80 by 24 everything still fits. Without color the marks tell the states apart. On the Linux console (`TERM=linux`) it uses only characters the console font has, and sets the console's red, green, yellow and blue to the palette's while it runs; without a UTF-8 locale it uses only ASCII.

| Flag | Effect |
|---|---|
| `--once` | Prints one frame, as wide and tall as the terminal (`COLUMNS` and `LINES` where there is none), and exits. Output that is not a terminal does the same. |
| `--every SECONDS` | How often it refreshes. The default is 5. |
| `--offline` | Doesn't ask the outside providers whether they answer. |
| `--feed PATH` | Draws the status that another `./homeserver --json panel --offline` gives, instead of reading it here. `PATH` is a file with that JSON, or a Unix socket that answers with it. The panel on the server's own screen uses this, so it needs no access to Docker or `.env`. |
| `--blank MINUTES` | On the Linux console: the screen goes dark after this long without a key press, and the panel asks and draws nothing until a key wakes it. It puts the console's own time back when it exits. |

It reads Docker's list of containers on its Unix socket, `/proc` and `/sys`, and asks each provider's address at most every two minutes. A refresh takes about 0.1 s of one processor core, and the panel holds about 45 MB of memory. On the Linux console of a laptop it also rests while the lid is shut.

To put it on the server's own screen from boot, see ["The status panel on the server's own screen" in runbook.md](runbook.md#the-status-panel-on-the-servers-own-screen).

`--json` returns `{"v", "updated", "version", "deployed", "services": [{"name", "state", "parts": [{"id", "name", "state", "needs", "note"?, "waits"?}]}], "providers": [{"id", "name", "state"}], "host": {"cpu_pct", "cores", "load", "temp_c", "uptime_s", "memory", "swap", "disks": [{"name", "state", "total", "free"}]}, "backup": {"last"}, "problem"?}`. A part's `state` is `ok`, `warn`, `down` or `off`, `needs` lists the ids of the parts and providers it needs, and `waits` lists the ids where the trouble starts while something it needs is down. A provider's `state` is `ok`, `down` or `unknown`. `deployed` and `backup.last` are Unix times, and sizes are in bytes. `problem` says why `services` is missing, such as Docker not answering. With `--offline`, each provider also has its `check` address. The exit code is 0 whatever the state: `doctor` is the check.

### `setup [MODULE...]`

Runs the setup steps of the enabled modules, or only of the named ones. `prepare` steps run first, then `configure` steps. Setup stops at the first step that fails. After the steps it runs `docker compose up -d` for the running services whose container is older than their settings, so the apps that read keys from `.env` get the ones the steps saved (the dashboard's tiles, `arr-recovery`'s Jellyfin and Seerr keys); with nothing new, no container is touched.

| Flag | Effect |
|---|---|
| `--list` | Lists the steps under each module's name, with why any is skipped, and runs nothing. |
| `--phase prepare` or `--phase configure` | Runs only that phase. |
| `--all` | Includes the optional steps. |

A step is skipped when it needs a module that is off, when it is optional and `--all` is absent, or when it asks for input and there is no terminal.

When no step failed, it ends with how to sign in to each app the first time: the `signin` of each enabled module (of the named ones, with `MODULE` arguments) and of its extras that are on.

`--json` returns `{"ok", "steps": [{"module", "when", "run", "does", "status", "skip"?}], "signin": {"<module or extra>": "..."}, "addresses"?}`. `status` is `ok`, `skipped` or `failed (exit N)`. Until the Tailscale network name is set, a sign-in that needs an app's address says "the address it gets once your Tailscale network name is set" in its place, and `addresses` has the command that sets the name; it prints that line under the sign-ins.

### `env get [KEY]` and `env set KEY VALUE`

`env get KEY` prints one value from `.env`. It exits 1 if the key is absent. `env get` without a key lists the keys and whether each is set, and never prints a value. A value that is still `.env.example`'s stand-in, such as `tailXXXX.ts.net`, counts as not set.

`env set KEY VALUE` writes the value in place and keeps the rest of the file. With `-` as the value, it reads one line from stdin, or asks with hidden typing in a terminal. A secret (a question marked `secret`, or a key `init` generates) is taken only that way, so it stays out of the shell history and the process list: given as an argument, it is refused with exit 2 and nothing is written. An empty value, which clears the key, is fine. It also refuses a key that isn't letters, digits and `_`, a value with a line break, and a value that isn't what the key's question takes: one that doesn't match a module's `pattern`, as for `TS_TAILNET`, or one that isn't in the question's list, as `MEDIA_AUDIO both`, where the error names the answers it takes. `doctor` names a value like that when it was saved another way.

One answer isn't a line of `.env`: the Tailscale key, which lives in a file of its own. `./homeserver env set TS_AUTHKEY -` saves it there with mode 600, after the same check as the question's. `env get` never reads it.

### `urls`

Prints the tailnet addresses of the enabled modules, then how to sign in to each app the first time. Until the Tailscale network name is set (`TS_TAILNET`), it still exits 0: each module reads "no address yet", one line names the command that sets the name, and the sign-ins follow as always.

`--json` returns `{"urls": {"<module>": [...]}, "signin": {"<module or extra>": "..."}, "addresses"?}`. Until the name is set, each module's list in `urls` is empty and `addresses` has the command that sets it, as in `modules`.

### `signup`

Opens the password manager's sign-up while you create your account, and closes it again: the `vault` module keeps sign-up closed, so that nobody else on your tailnet can make an account.

1. It recreates the Vaultwarden container with sign-up open and prints the address to create the account at.
2. It waits until the vault's database has one more account than before.
3. It recreates the container as `.env` has it, which is closed.

It also closes after 15 minutes without a new account (`--minutes N`), on Ctrl-C, and when its terminal closes. Sign-up is open only in this command's own environment and never in `.env`, so if the command is killed outright, the next `up` or update closes it too. With an account already there it opens nothing and says so; `--another` opens it for one more person. It exits 2 while the Tailscale network name isn't set, since there is no address to sign up at, and 1 when no account was made.

`--json` returns `{"ok", "created", "accounts", "signups": "closed" | "open", "address"}`. `signups` is `open` only when `.env` itself has `VAULTWARDEN_SIGNUPS_ALLOWED=true`.

### `phone` and `phone install`

`phone` lists the phone apps of the enabled modules, from each module's `[[phone]]`, and what to do in each once it's installed. With an Android phone plugged in over USB (USB debugging on, this computer allowed), it also says which ones are already on it. `phone install` downloads each missing app that is on F-Droid, F-Droid's suggested version from its HTTPS API, and installs it with `adb install`. It skips apps already on the phone, so it's safe to run again. F-Droid is asked up to three times, because one of its servers not answering is common. The rest are listed under `manual` with where to get them: apps that aren't on F-Droid, such as Bitwarden, and KOReader, which has a file for each processor. It needs `adb` and exactly one phone ready; otherwise it exits 1 and says what to do on the phone. [phone.md](phone.md) is the same without a cable, and for an iPhone.

`--json` returns `{"phone", "problem", "apps": [{"module", "name", "package", "fdroid", "get", "installed", "then"}], "manual": [{"name", "get"}], "next", "guide"}`. `phone` is the phone's serial or `null`, and `installed` is `null` without a phone. Until the Tailscale network name is set, a step says "the address it gets once your Tailscale network name is set" where the app's address goes, and `addresses` has the command that sets it.

### `agents connect [SERVER]`

One memory for your AI assistants (Claude Code, Codex, OpenCode and Antigravity) on every computer, from the `agents` module. The memory is a folder in File sync (`APPDATA_DIR/syncthing/data/agents` on the server), with `memory/` (the notes and their `MEMORY.md` index), `CLAUDE.md`, `rules/`, `skills/` and `claude/`. The server's Syncthing keeps a year of old versions of each file. On every computer the folder is at `~/.local/share/homeserver/agents`, the folder itself or a link to it, so the instructions can name one path.

What `connect` does on this computer, for each assistant that has run on it (one that hasn't gets no folder):

- **Claude Code:** `autoMemoryDirectory` in `~/.claude/settings.json` points at the notes, and `~/.claude/CLAUDE.md` and `~/.claude/rules` become links into the folder. Another account run from its own folder (`CLAUDE_CONFIG_DIR=~/.claude-<name>`, which keeps its `.claude.json` inside) gets the same, and the same skills, settings and to-do lists.
- **Codex and OpenCode:** `~/.codex/AGENTS.md` and `~/.config/opencode/AGENTS.md` become links to the same `CLAUDE.md`. `CODEX_HOME` and `XDG_CONFIG_HOME` are followed when set.
- **Antigravity:** `~/.gemini/AGENTS.md` becomes a link to the same `CLAUDE.md`. Its MCP servers are left to you.
- **Skills:** each skill in the folder's `skills/` (a `skills/<name>/SKILL.md`) gets a link in `~/.claude/skills` for Claude Code and, where Codex, OpenCode or Antigravity is installed, in `~/.agents/skills`, which all three read. A skill you remove from the folder loses its links. A skill of your own with the same name stays, and `next` names it. Where `~/.agents/skills` is itself a link to the folder's `skills/`, it's left as it is.
- **Claude Code settings:** each key of the folder's `claude/settings.json` is set in `~/.claude/settings.json` (the folder's value wins, other keys stay), and each MCP server in `claude/mcp.json` (`{"mcpServers": {...}}`) is added to `~/.claude.json` unless one of that name is already there. Keep secrets out of it: the folder reaches every computer.
- **The shared `CLAUDE.md`** gets a block between `<!-- homeserver agents … -->` markers, which `connect` keeps current; a section someone else wrote between those markers is left alone. It tells an assistant without a memory of its own to read `MEMORY.md` when it starts and to save each new fact there. It also says that ideas and things for later go to the to-do lists, not only into memory.
- **Your own files:** the first computer's `CLAUDE.md` and rules move into the folder. A file that differs from the shared one is kept aside as `<name>.before-shared`, never overwritten.
- **The to-do lists (Vikunja)** become an MCP server in each of the other assistants: `~/.claude.json`, `[mcp_servers.vikunja]` in Codex's `config.toml` (mode 600), and `mcp.vikunja` in OpenCode's `opencode.json(c)`. An OpenCode config with comments is left alone and listed in `next`, because rewriting it would drop them. `connect` also makes the "Ideas" list. The API token comes from `--vikunja-token -` (stdin), `VIKUNJA_TOKEN`, the one an assistant here already has or, in a terminal, a prompt. Without one, it skips the to-do lists and says how to add them in `next`.

Safe to run again.

- **On the server:** `./homeserver agents connect`, with the module on. `setup` already shares the folder (`make agents-share`, which is `./homeserver agents share`).
- **On another computer:** `./homeserver agents connect SERVER`, where `SERVER` is the server's tailnet name, as in `ssh SERVER`. It needs Syncthing running there (`systemctl --user enable --now syncthing`) and SSH to the server without a password. Over SSH it runs `./homeserver agents pair` on the server, which lets this computer's Syncthing in and shares the folder with it. It then waits up to two minutes for the first copy, so the two sides don't end up with two different `CLAUDE.md` files. The copy lives in `~/.local/share/homeserver/agents` (`--path` changes it, `--repo` is the homeserver folder on the server, default `~/homeserver`).
- **A folder already on this computer**, such as another user's view of the server's folder: `--folder PATH`, nothing synced.

Older notes in Claude Code's per-folder memories (`~/.claude/projects/*/memory`) stay where they are: `old_notes` counts them, to merge by hand. Open assistant sessions see the shared memory after a restart.

`--json` returns `{"ok", "folder", "done", "kept_aside", "old_notes", "next"}`.

### `update`

Updates the repo to the newest version of its channel, then lets each changed service pick it up.
It runs `scripts/deploy.py`, the same updater the server's timer runs, so an update that doesn't
come up healthy within five minutes is rolled back to the version before, where the containers that were
well before the update get the same check. Afterwards, `init`'s
open questions are asked in a terminal, and `doctor`'s errors are listed.

A version is `vMAJOR.MINOR.PATCH`, as in `v1.0.1`. One that isn't final yet ends in `-beta.N`
(for people who agreed to try it) or `-rc.N` (a release candidate: the final version unless a
problem shows up), so `v1.1.0-beta.2` comes before `v1.1.0-rc.1`, which comes before `v1.1.0`.
`./homeserver --version` prints the one a server is on.

`UPDATE_CHANNEL` in `.env` picks the channel:

| Channel | Follows | Installs |
|---|---|---|
| `releases` (what `.env.example` sets; no value and any other value mean it too) | the `stable` branch | Each final version: `v1.0.0`, `v1.0.1`, `v1.1.0`. It skips betas and release candidates. |
| `beta` | the `beta` branch | Every release: each final version, and the betas and release candidates of the next one. |
| `main` | the `deployable` branch | Every commit CI passes on `main`. Nothing signs those, so use it only with a repository whose pushes you trust. |

On `releases` and `beta`, a release installs only when its tag is signed by a key in
`config/release-signers` of the installed version, and on `releases` only when that tag is a final
version, whatever the `stable` branch points at. To try the betas of the next version:
`./homeserver env set UPDATE_CHANNEL beta`. To leave them: set it back to `releases`; the server
stays on the beta it has and takes the final version when that comes out (an update never goes
back to an older version).

| Flag | Effect |
|---|---|
| `--check` | Says whether there's a new version and lists its changes. Changes nothing. `--dry-run` does the same. |
| `--auto on` or `--auto off` | Sets `AUTO_UPDATE` in `.env`. With `off`, or while it is empty, the timer that `bootstrap` installs waits for `update`. `init` asks this once in a terminal, and `doctor` lists it until it is set. |

`--json` returns `{"status", "version"?, "commits"?, "notes"?, "manual"?, "message"?}`. `status` is `available`
(with `--check`), `up to date`, `updated`, `rolled back`, `rollback failed` (going back didn't work
either, so apps may be down), `offline`, `waiting` (the checkout has
local changes, or Docker isn't answering), `unverified` (what the channel offers isn't a release for it signed by a key in `config/release-signers` of the
installed version, so it isn't installed) or `off`. It exits 1 unless the update went through or there was nothing to do.
`version` is the release's tag, or for a commit without one what `--version` prints for it
(`v1.0.1-3-g1a2b3c4`). `notes` lists what the update changes, one line per commit, which is
also what `--check` and the phone's message after an update show. `manual` lists the commands that a person has to run for this version, such as a setup step.

### `changes`

Prints what the last updates changed, version by version and newest first: each version, how long ago it came out, and its
changes, one line per commit. It reads them from this folder's own history, so it works offline and changes nothing.
Commits after the newest release are listed under the version `--version` prints. In a terminal a version shows its first 15 lines.

| Flag | Effect |
|---|---|
| `--last N` | How many versions back. The default is 5. |

`--json` returns `{"version", "releases": [{"version", "released", "notes": [...]}]}`: `version` is the installed one,
`released` a Unix time, and `notes` are complete. `releases` is empty in a folder that is no git checkout.

### `bootstrap`

Runs `scripts/bootstrap-host.sh` with `sudo`. It prepares a fresh Debian 13 host with Docker, Tailscale and the host settings. Outside a terminal it uses `sudo -n`, so it fails instead of waiting for a password.

## Module manifests

Each module is a folder in `stacks/` that holds a `compose.yaml` and a `module.toml`. The root `compose.yaml` includes every stack, and its include order is the order of the modules. Every service in a stack has `profiles: [<module>]`, or the name of one of the module's extras. Services in `core` have no profile, so they always run. `tests/test_cli.py` checks these rules.

In `module.toml`, `${VAR}` expands from `.env`.

| Key | Type | Meaning |
|---|---|---|
| `title`, `summary` | string | The module's name and its full description. |
| `icon`, `tagline` | string | An emoji and a few words, for the checklist and `modules`. A terminal without UTF-8 shows no emoji. |
| `always` | bool | The module is always on. Only `core` sets it. |
| `opt_in` | bool | `all` and the `everything` preset leave the module out: only naming it turns it on. |
| `requires` | list of modules | `enable` turns these on too, and `doctor` fails without them. |
| `recommends` | list of modules | `doctor` reports them as `info` when they are off. |
| `env` | list of keys | `.env` keys that must be set. |
| `any_env` | list of key lists | For each list, at least one of its keys must be set. |
| `dirs` | list of paths | Folders that `init` and `up` create. A path with a key that isn't set is skipped, unless it gives a default as Compose does: `${KEY:-/srv/folder}`. |
| `private_dirs` | list of paths | Folders that `init` and `up` create with mode 700, and set back to it when they are more open. |
| `paths` | list of tables | Paths that must exist, with `path`, `type` (`file` or `dir`), `hint` and an optional `level`. A file must not be empty. |
| `generate` | table | `KEY = "hex:N"` generates N random bytes as hex in `.env`. A nested table named after a file path, such as `[generate."${APPDATA_DIR}/sure/config/.env"]`, writes its keys to that file with mode 600. There, `KEY = { format = "hex:N", before = "FOLDER", tip = "...", fix = "..." }` generates the key only while FOLDER, or every folder of a list, is empty or missing (an app that hasn't written its data yet); once one holds data and the key is missing, `doctor` shows `tip` and `fix` as `info`. `KEY = { copy = "FILE" }` copies the key from another secrets file, for a service that must not get the rest of it. |
| `urls` | list of strings | The addresses that `modules` and `urls` print. |
| `signin` | string | How a person signs in to the module's app the first time, in a sentence: which `.env` keys hold the account `setup` made, or the step that creates one. `setup` prints it at its end and `urls` under the addresses. An extra takes one too. |
| `group` | string | The heading the module sits under in `init`'s checklist. Modules with the same `group` that follow each other share one heading. |
| `extras` | table | `name = { icon = "📈", summary = "..." }`. Each extra is a Compose profile for optional services in the stack. With a `title` and a `tagline`, the checklist shows it as a name and a sentence, like a module; without them, as its `summary`. With `default = true` it's an app of the module's own, on with the module and off alone; `url` is its address, which `modules` and `urls` print while it's on, and `signin` its first sign-in. |
| `ask` | list of tables | What only the person installing knows. Each has `label` and `help` in plain words, and saves to one target: `key` (a `.env` key), `file` (a path, written with mode 600), or `choices` (a list of `name`, `key` and `help`; the person picks one, then types its value). Optional: `link` (the address where the answer is found), `steps` (a list: what to do there, one short line each), `later` (what leaving it empty means), and with `file`, `name` (the name `./homeserver env set` takes for it, as `TS_AUTHKEY`); a choice takes `link`, `steps` and `later` too. `init` shows them before the input line, and `doctor` and `--json` carry them in `help`. Also optional: `example`, `pattern` (a regular expression the answer must match), `secret` (no echo), `restart` (with `file`: the services that read the file only when they start, which `up` restarts when the answer was saved after they started), `options` (with `key`: a list of `value`, `name` and an optional `help`; the person picks one from the list and nothing is typed) `optional = true` (the setting has a default, so `doctor` lists the unanswered question as information and not as an error; `level = "warn"` lists it as a warning instead, as with automatic updates) and, with `optional` and `key`, `prompt = false` (`init` never asks it; `doctor` lists it with `./homeserver env set KEY -` as its fix and the `help` beside it) and, with `optional`, `unless` (a path from the repo's root: while it exists, `doctor` doesn't list the question, as with the pet feeder alerts on a server whose `local/feeder.py` reads the feeder). `init` asks the unanswered ones, and `doctor` reports them as "<label>: not set yet". Each target that isn't `optional` must be something `env`, `any_env` or `paths` checks. |
| `phone` | list of tables | The module's phone apps, each with `name`, `package` (the Android package name), `then` (what to do in it once installed, in plain words), optionally `also` (the packages of other apps that do the same job: with one of them on the phone the app counts as installed, as Streamyfin does for Jellyfin) and, for an app `phone install` can't take from F-Droid, `get` (where to download it). `phone` lists them and `phone install` installs them. |
| `parts`, `providers` | list of tables | What the status panel shows for the module, and what its apps need outside the server. See [The status board](#the-status-board). |
| `setup` | list of tables | The steps, in order. Each has `when` (`prepare` or `configure`), `run` (a `make` target), `does`, and optionally `optional`, `interactive` and `needs` (modules). |

[CONTRIBUTING.md](../CONTRIBUTING.md#adding-an-app) has the steps to add a module.

## The status board

`./homeserver panel` draws one list: the `[[parts]]` and `[[providers]]` of every module's `module.toml`. `cli/status.py` reads it, so a script that publishes the server's status elsewhere can use the same list and the same states.

A part is one row of the panel:

| Key | Meaning |
|---|---|
| `id` | A short name that no other part or provider has. Other parts name it in `needs`. |
| `group` | The group it is listed under. Media, Photos, Passwords, Tasks, Money, Home and System come first, in that order; any other group follows. |
| `name` | The name shown. |
| `containers` | The containers behind it, by `container_name`. The part is as well as the worst of them. A container of one of the module's extras is written `extra/name`, and counts only while the extra is on. |
| `mount` | Instead of containers: a folder that must be a mount, such as `${DEBRID_MOUNT}`. The part is down while it isn't one. |
| `key` | A file that holds a key the part can't work without, such as `${APPDATA_DIR}/tsdproxy/authkey`. The part is down, with "no key yet", while the file is missing or empty, and the parts that need it wait for it. |
| `needs` | The ids of the parts and providers it can't work without. |

A provider is a service outside the server that parts need:

| Key | Meaning |
|---|---|
| `id`, `name` | As for a part. |
| `check` | An address. The provider is `ok` while a GET to it gets any answer below 500, and `down` otherwise. Without one, its state is `unknown`. |
| `env` | A `.env` key. The provider is listed only while that key has a value. |

A provider is also left out while no module that is on needs it. A part that is on and needs something that is down, directly or through other parts, waits: the panel marks it `▼` and names where the trouble starts.

Your own additions go in `local/status.toml`, which git ignores:

```toml
[names]            # another name for a group, a part or a provider, by group name or by id
Media = "Cinema"
player = "TV"

[needs]            # more needs for a part that ships
money = ["my-bank"]

[[providers]]
id = "my-bank"
name = "My bank's API"
check = "https://api.example.com/"

[[parts]]          # a part of your own; its containers are "name", or "profile/name"
id = "nas"
group = "Storage"
name = "NAS"
containers = ["samba"]
```

`doctor` names a mistake in this file (a missing `group`, a key no part has, a `needs` that is no list), and until it is corrected the panel shows the mistake instead of the board.

A module of your own in `local/stacks/` takes `[[parts]]` and `[[providers]]` in its `module.toml` like a shipped one. `tests/test_panel.py` checks that every shipped id is unique, that every `needs` names a part or a provider, and that every container named is a service of its module.

## Your own modules

A folder in `local/stacks/` with a `compose.yaml` is a module of yours, in the format above (its `module.toml` is optional). `./homeserver new NAME` makes one. `doctor` names a `module.toml` it can't read, keys no module has (a typo, or a missing `[[setup]]` header), and a folder that takes a shipped module's name.

`init` and `up` write `local/compose.yaml`, which includes each of them, and set `COMPOSE_FILE` in `.env` to `compose.yaml`, `compose.override.yaml` when it exists, and `local/compose.yaml`, so a plain `docker compose` and the updater see them too. Without local modules, `COMPOSE_FILE` goes back to Compose's own list.

To remove a module of yours: `./homeserver disable NAME`, `./homeserver up --remove-disabled`, then delete its folder. A folder deleted by hand stays in `local/compose.yaml`, and Docker Compose then fails on every command. `doctor` says so, and `enable`, `disable`, `down`, `update`, `init` and `up` write the list again before they do anything else.

**Your own folder in a repository of its own.** `local/` can be a clone of a private repository of yours, so its history and a copy of it live off the server: `git clone <your repository> local` in the server's folder. The updater then follows it too. After the server's own update, it fast-forwards `local/` to the branch its checkout tracks, applies what changed there the same way (a restart of the service that mounts a changed file, the steps left for you), and goes back to the commit before when a container isn't healthy after it. Nothing signs those commits, so the server trusts whoever can push to that repository. `compose.override.yaml` is read from the server's folder: to keep it in your repository, store it in `local/` and link it, `ln -s local/compose.override.yaml compose.override.yaml`.

To change a shipped service, put the change in `compose.override.yaml` in the repo root (git ignores it). To switch one service off, give it `scale: 0` there (no container is made for it).

## Presets

`stacks/presets.toml` holds the presets as `[[preset]]` tables with `name`, `icon`, `title`, `tagline` and `modules`. `modules` takes the same names as `--modules`, including `all` and `module+extra`. A preset's name works anywhere a module name does, in `init --modules` and in `enable`. `custom` has no modules and opens the checklist, with nothing ticked on a first run. The first preset is the one under the cursor, and `recommended = true` adds "(recommended)" to its title. A preset can't share a name with a module, and `tests/test_cli.py` checks that every preset names real modules.
