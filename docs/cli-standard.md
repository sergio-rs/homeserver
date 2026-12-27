# The CLI standard

This page sets the rules for the command-line tools of this project and of two separate projects by the same maintainer, which live outside this repo: `dots`, for a Hyprland desktop, and `tools`, of cli-utils. A person who learns one of them knows how the others behave, and a script or an agent can drive any of them the same way.

The rules come in two parts:

- The [core rules](#core-rules) apply to every CLI, cli-utils included.
- The [installer profile](#installer-profile) applies only to a CLI that installs something: `./homeserver` and `dots`.

`./homeserver` is the reference. When this page and `./homeserver` disagree, one of them has a bug. [docs/cli.md](cli.md) documents how `./homeserver` applies each rule.

`scripts/cli-conformance.py` checks the rules about exit codes and JSON. Give it the CLI and the commands to try, each as one argument:

```console
$ scripts/cli-conformance.py ./homeserver modules doctor "env get"
```

It runs each command with `--json`, then `--version` and two bad commands, and exits 1 if any answer breaks a rule. It runs the commands for real, so point it at a throwaway copy, as `scripts/cli-demo.sh` and `tests/test_cli_conformance.py` do.

## Core rules

### Entry

- One executable named for the product, at the root of the repo or in `bin/`: `./homeserver`, or `bin/dots`, which the dots install links onto `PATH` as `dots`.
- An installer is Python 3.11 or newer and uses only the standard library, because it runs before anything else is installed. cli-utils is installed with `uv`, so it may use `typer` and `rich`.
- The UI is in English.

### Global flags

Each flag works before or after the command: `./homeserver --json doctor` and `./homeserver doctor --json` are the same.

| Flag | Effect |
|---|---|
| `--json` | Output for programs. See [Streams](#streams) and [JSON](#json). |
| `--dry-run` | Says what the command would change or run, and changes nothing. |
| `--no-color` | Plain text. |
| `-v`, `--verbose` | Shows the output of each step instead of a spinner. |
| `-y`, `--yes` | Takes the defaults and never asks. |
| `-h`, `--help` | Help for the CLI, or for one command. |
| `--version` | Prints the version and does nothing else. With `--json`: `{"ok": true, "version": "...", ...}`. |

### Streams

- Without `--json`, stdout carries the result and stderr carries progress.
- With `--json`, stdout carries exactly one JSON object, even when the command fails or crashes. Progress, the output of steps and tracebacks go to stderr. `-h` is the one exception: it prints help text.
- A closed pipe, as in `./homeserver modules | head`, exits 0 without a traceback.

### Exit codes

| Code | Meaning |
|---|---|
| 0 | Done. |
| 1 | A check or a step failed. |
| 2 | Bad usage: an unknown command, flag or value, a missing argument, or a run as root. |
| 130 | Cancelled with Ctrl-C, or with Esc in a prompt. |

No other code is allowed. A CLI that runs another program reports that program's failure as 1.

### JSON

- Every object has `ok`, a boolean. `ok` is true exactly when the exit code is 0.
- A usage error prints `{"ok": false, "error": "..."}` and exits 2. The `error` says what was wrong.
- `next` is always a list of strings: the steps to take next, in order, one step per item. A command with nothing to suggest gives an empty list or leaves `next` out.
- `manual` is always a list: what a person has to do by hand.
- A problem is an object `{"level", "module", "message", "fix"}`, with `help` and `ask` when there is more to say. `level` is `error`, `warn` or `info`. `fix` is a command the person can run, or a short instruction when no command does it.
- Times are Unix seconds and sizes are bytes. Any other unit is in the field's name: `uptime_s`, `temp_c`, `cpu_pct`.
- A feed that other machines already read keeps the format it has, so an older reader never breaks. Its new fields follow these rules. The homeserver panel feed's `updated` stays an ISO date for that reason.
- A field name means the same thing in every command.

### Prompts

- A command asks a question only when stdin and stderr are both terminals and `--json`, `-y` and `CI` are all unset.
- Everything a prompt asks can also be answered without it, with a flag or with the config verb.
- When nobody is there to answer, the command takes the default or leaves the question open. It never waits.

### Secrets

- A secret goes in through stdin (`./homeserver env set KEY -`) or a prompt that hides the typing. Never as an argument, because arguments show up in `ps` and in the shell's history: `env set` refuses one and exits 2.
- No command prints a secret unless it is asked for that one key. A listing of the config names the keys that are set and shows no values.
- A file that holds a secret has mode 600 before the first byte of the secret is in it.

### Running again

- Every command can run again. Each step reads what is there, compares it with what it should be, and changes only the difference.
- A value that is already set is never replaced by a default or a newly generated one.
- A config file is written whole or not at all. The CLI writes a temporary file beside it, gives it the final mode, and renames it over the old one. A crash then leaves the old file intact. A file that a container mounts on its own is the exception, since a rename gives it a new inode that the container doesn't see. Such a file is rewritten in place, and made private first.
- What is on is read from the config itself, never from a second list that can drift from it.

### Words on screen

- Write for someone who has never used a terminal. Say what a thing does for them before the name of the app: "A ping when an app stops answering (Uptime Kuma)".
- Module names are for flags and docs. The screen shows titles.
- Every problem comes with its fix.
- The last line of a check says what to do next.
- Human output gives times in words relative to now, as "7 h ago".

### Colour

- Each product has one table of colours, taken from its brand doc ([docs/brand.md](brand.md) for homeserver). Every colour on screen comes from that table.
- The terminal's own foreground and background are never set. Bold and dim are fine.
- `NO_COLOR`, `TERM=dumb`, `--no-color` and output that is not a terminal turn colour off. `FORCE_COLOR` turns it on.
- Without colour, or without UTF-8, the marks still tell the states apart: `✖ ▲ ◆ ✔`, or `x ! i +` in ASCII.

### Docs and tests

- `docs/cli.md` documents every command, flag and JSON shape.
- A guide for a coding agent says how to install and run the product for someone, and `AGENTS.md` points at it. homeserver's is [docs/agents.md](agents.md).
- A demo script runs the CLI on a throwaway copy with fake system tools, so anyone can try it without changing their machine.
- The tests run `scripts/cli-conformance.py` against the CLI, and CI runs the tests.

## Installer profile

### Verbs by role

Each product names its verbs in its own words. The standard fixes what each role does, not the word.

| Role | homeserver | dots | What it does |
|---|---|---|---|
| Overview | `./homeserver` | `dots` | What is on and what needs a look. Without a config: where to start. |
| List | `modules` | `modules` | Every module, whether it is on, what it needs and what it asks, and the presets. |
| Choose | `enable`, `disable` | `enable`, `disable` | Turns a module or an extra (`module+extra`) on or off, with the modules it requires. |
| First run | `init` | `init` | See [init](#init). |
| Check | `doctor` | `doctor` | See [doctor](#doctor). |
| Apply | `up` | `install` | Makes the choices real. |
| Update | `update` | `update` | See [update](#update). |
| Config | `env get`, `env set` | `config get`, `config set` | Reads and writes one setting, as in [Secrets](#secrets). |

A product may add verbs of its own, such as `./homeserver panel`. Each verb has one role.

### Modules

A module is one thing the person can choose, described in a TOML file of its own. These keys mean the same in every product:

| Key | Meaning |
|---|---|
| `title`, `icon`, `tagline`, `summary` | What the screen shows. |
| `group` | The heading it sits under in the checklist. |
| `always` | On in every install. |
| `opt_in` | Off in every preset, so the person has to pick it. |
| `requires`, `recommends` | Other modules it needs, or works better with. |
| `extras` | Optional parts, turned on as `module+extra`. |
| `[[ask]]` | A question only the person can answer. It has `label` and `help`, and may have `link`, `steps`, `later`, `example`, `pattern`, `options`, `secret`, `optional`, `prompt` and `unless`. |
| `[[setup]]` | A step to run. It has `when`, `run` and `does`, and may have `optional`, `interactive` and `needs`. |

A product adds keys of its own beside these, and its `docs/cli.md` lists them. A test and `doctor` name any key the CLI doesn't know, because a typo would otherwise drop a step without a word.

### Presets

`presets.toml` holds `[[preset]]` tables, each with `name`, `icon`, `title`, `tagline` and `modules`. The first preset is the default. A preset named `custom` opens the checklist. A test checks that every preset names modules that exist.

### init

- Without answers it offers the presets, then the checklist, then each open question.
- `--preset NAME` or `--modules a,b+extra` answers the choice without a prompt.
- On a later run it asks only what is still open.

### doctor

- `doctor` changes nothing.
- It is fast by default. A slow check goes behind a flag of its own, as `dots doctor --shell` loads the desktop shell offscreen.
- It reports each open question as "<label>: not set yet", with the command that answers it as `fix` and where to find the answer as `help`.
- It exits 1 when any problem is at the `error` level.

### Apply

- The apply verb makes the choices real: it creates folders, starts or copies what each module needs, and runs the setup steps.
- It refuses to run while `doctor` finds an error, unless `--force` is given, and says which errors stop it.

### Update

- `update --check` says whether a new version is there and changes nothing.
- `update` installs the new version, checks it, and goes back to the old one when the new one doesn't work.
- What a person has to do by hand after an update is in `manual`.
