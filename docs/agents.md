# Installing and running the server with a coding agent

A coding agent (Claude Code, Codex, OpenCode) can install this server and look after it for you.
Every command prints JSON with `--json`, never asks a question outside a terminal, and says in its
output which command comes next. [cli.md](cli.md) is the full reference.

## If you are the person

Clone the repo on the machine that will be the server, open your agent in that folder, and say what
you want:

```text
Install this home server for me. I want films and series, passwords and phone alerts.
Follow docs/agents.md.
```

The agent does the commands. A few things stay with you, and it will ask for each when it gets
there: [what only the person does](#what-only-the-person-does).

## If you are the agent

Run every command from the repo's root, as the person's normal user, never with `sudo` (the CLI
exits 2 as root). Add `--json` to each one: stdout is then one JSON object, progress goes to
stderr, and nothing prompts. Exit code 0 is done, 1 a failed check or step, 2 bad usage.

### Install

1. **See what there is.** `./homeserver --json modules` lists the modules, their extras, the
   presets, and under each module's `questions` what it will need from the person (`label`, `help`,
   `link` and `fix`). Match what the person asked for against each module's `title` and `summary`:
   "films and series, passwords and phone alerts" is `media`, `vault` and `ops`. A preset is only a
   shortcut for a common set. Agree on the modules before going on, and tell the person now what
   their `questions` will need, so they can fetch it meanwhile.
2. **Set it up.** `./homeserver --json init --preset all-in-one`, or `--modules media,vault,ops`
   for a list of your own, or both. `--data FOLDER` sets where the data and the films go; without
   it `init` takes `/srv` when it can write there and `~/homeserver-data` otherwise. `init` writes
   `.env`, generates the secrets and makes the folders. It is safe to run again. Tell the person
   which folder it took: `./homeserver env get DATA_DIR`.
3. **Close what is open.** `./homeserver --json doctor` returns `problems`, each with a `level`,
   a `message` and a `fix`. One with `"ask": true` is an answer only the person has, whatever its
   level: show them its `message` and `help`, then save what they say with a command from its
   `save` list, each of which reads the answer on standard input. A `fix` that starts with `sudo`
   is for the person to run. Repeat until no problem is at the `error` level; warnings and tips
   don't stop the next step, so pass on to the person the ones you couldn't close.
4. **Start it.** `./homeserver --json up`, then `./homeserver --json setup`, which creates the
   accounts and connects the apps to each other. A step that fails names itself in `steps`; fix
   what it says and run `setup` again, since finished steps are left alone.
5. **Hand it over.** `./homeserver --json urls` returns each app's address in `urls` and, in
   `signin`, how to sign in to each the first time: which command prints a password that `setup`
   made, which account they create themselves, which phone app to open. Give the person both, in
   full.

6. **The phone.** `./homeserver --json phone` returns the app for each module in `apps`, with where
   to `get` it and what to do in it (`then`); it needs no cable. Go through them with the person one
   at a time, Tailscale first, and wait until each one opens before the next. [phone.md](phone.md)
   has the iPhone's apps and a check for each. With an Android phone plugged in over USB,
   `./homeserver phone install` installs the missing ones that are on F-Droid. The person signs in
   on the phone: never ask for a password, or read one off its screen.

`--dry-run` on any command prints what it would do and changes nothing.

### Saving an answer

`./homeserver env set KEY VALUE` saves a plain answer, such as the Tailscale network name.

A secret never goes on a command line or into your conversation. Ask the person to run the command
themselves, in their own terminal, where it asks with hidden typing:

```console
$ ./homeserver env set TS_AUTHKEY -
```

`./homeserver env get` lists the keys and whether each is set, without printing a value.

### What only the person does

- **Tailscale.** Make the account, turn on MagicDNS and HTTPS certificates, and create the key the
  server joins with. `doctor` gives the address of each page.
- **Accounts with other services**, such as TorBox or Real-Debrid for Requests, and their keys.
- **Which indexers Requests searches.** Requests finds nothing until the person names their
  indexers (the question `PROWLARR_INDEXERS`). Ask them which ones they use and have the right to
  use, save the answer with the command in that question's `save`, then run `setup automation`.
  Never propose an indexer yourself.
- **`sudo`.** `./homeserver bootstrap` prepares a fresh Debian 13 machine (Docker, Tailscale, host
  settings) and needs their password. Skip it on a machine that already runs Docker.
- **Their password manager account.** `./homeserver signup` opens sign-up while they create it at
  the address it prints. Their master password is theirs alone: never ask for it.
- **Signing in to each app** the first time, and on their phone.

### Looking after it

| To | Run |
|---|---|
| See the whole server: what is on, its health, memory, disk, updates | `./homeserver --json overview` |
| See each container's state | `./homeserver --json status` |
| Find out what is wrong and how to fix it | `./homeserver --json doctor` |
| Add a module or an extra | `./homeserver --json enable photos`, then `up` and `setup photos` |
| Remove one (its data stays) | `./homeserver --json disable photos`, then `./homeserver up --remove-disabled` |
| See what a new version changes | `./homeserver --json update --check` |
| Install it | `./homeserver --json update` |
| See what the last updates changed | `./homeserver --json changes` |
| Add an app of the person's own | `./homeserver new NAME`, which starts a module in `local/stacks/` that updates never touch |

Change the server through these commands and through `.env`, not by editing the files in
`stacks/`: an update replaces those. What the person wants different from the shipped modules goes
in `compose.override.yaml` or in a module of their own.
