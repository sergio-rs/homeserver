# Contributing

One person maintains this project in their spare time, and it runs their own home server first.
Help is welcome within that limit, under the [code of conduct](CODE_OF_CONDUCT.md). There is no
support promise: expect an answer within a week or
two, and sometimes a "no".

## How a change reaches a server

1. **A branch.** Development happens in this repository, on a branch off `main` named for the
   kind of change: `feat/<topic>`, `fix/<topic>`, `chore/<topic>`.
2. **A pull request.** Each change is one pull request. Once CI passes, it lands on `main` as one
   squash commit, whose body says what changed and why.
3. **The maintainer's server.** It follows `main` (`UPDATE_CHANNEL=main`), so every change runs
   on a real server before anyone else gets it. A change that touches containers or the update
   path stays there for at least a day before it is released. A security fix is released at once.
4. **A release.** The maintainer cuts a release with `make release`: a signed tag on a commit CI
   passed, named `vMAJOR.MINOR.PATCH`. A version that isn't final yet comes out first as betas
   (`v1.1.0-beta.1`, `v1.1.0-beta.2`), then as release candidates (`v1.1.0-rc.1`), then as
   `v1.1.0`. Every release moves the `beta` branch; only a final one moves `stable` too.
   `make release` asks which kind, and proposes a pre-release only for a version that already
   has one: the first version proposed is the final `v1.0.0`. Before a final release, the maintainer
   watches the README's video once and records it again if what it shows has changed.
5. **Your server.** On the default `releases` channel it follows `stable`, on the `beta` channel
   (`UPDATE_CHANNEL=beta`) it follows `beta`, and either way it installs a release only when its
   tag is signed by a key it already trusts ([SECURITY.md](SECURITY.md)).

## Proposing a change from outside

- **Issues** are welcome here.
- **A pull request** is welcome, from a branch of your fork named as above. The maintainer reviews
  every one himself. An accepted one lands on `main` as one squash commit with you as its author,
  and ships in the next release.
- **A security problem** goes through private vulnerability reporting, as
  [SECURITY.md](SECURITY.md) says, never through an issue or a pull request.

## Issues

Welcome:

- A bug in the `./homeserver` installer and updater, the scripts in `scripts/`, the adapters in
  `services/` or a Compose file. The bug form asks for what `./homeserver doctor` says.
- A step in the docs that is wrong, missing or assumes something you don't have.
- A report of an install on a system other than Debian 13, working or not.
- An idea for a module or a setting, with what you would use it for.

Not here:

- A security problem. Report it privately, as [SECURITY.md](SECURITY.md) says.
- A problem inside an app (Jellyfin, Vaultwarden, Immich and the rest). Those belong to their own
  projects; an issue here helps only when this repo's settings for the app cause it.
- Help finding content, indexers or debrid services. See "Lawful use" in the [README](README.md).

## Pull requests

Small ones are the easiest to take: a bug fix with a test that fails without it, a correction to
the docs, a missing check in `doctor`. For anything larger, open an issue first, so you don't
write something that can't be taken.

Before you open one, run what CI runs:

```console
$ python3 -m unittest discover -s tests
$ docker compose --env-file .env.example --profile '*' config -q
$ shellcheck -S error scripts/*.sh
$ scripts/cli-demo.sh
```

A few rules the code keeps:

- The CLI, the scripts, the services and the tests use only Python's standard library.
- Every image is pinned to a version, and every container has a memory limit.
- A service gets no host port unless a device that can't join the tailnet has to reach it, and
  then one that answers on the server alone by default. It is reached through the tailnet.
- Every `./homeserver` command can be run again and takes `--json`.
- No secret, address or personal detail goes in a tracked file. Settings live in `.env`.

[docs/architecture.md](docs/architecture.md) explains how the parts work together, and why.

## Adding an app

1. **Try it as a module of your own.** This command makes it in `local/stacks/`, where updates never
   touch it ([docs/cli.md](docs/cli.md#your-own-modules)):

   ```console
   $ ./homeserver new NAME --image IMAGE --port PORT
   ```

2. **Use it on your server for a while.** Then open an issue to propose it.
3. **Move the folder** from `local/stacks/NAME` to `stacks/NAME`, and add its `compose.yaml` to the root
   [compose.yaml](compose.yaml). Pin the image to a version and its digest, `IMAGE:1.2.3@sha256:...`.
4. **Complete `module.toml`**: what the app needs, how it is set up, its address and its row in the
   status panel. [docs/cli.md](docs/cli.md#module-manifests) describes every key.
5. **Write it down** in three places:
   - a row in the [README](README.md#what-you-can-run)'s table
   - a section in the [runbook](docs/runbook.md#modules): what it is, what `setup` does, what is left
     for the person and how to check it. If the app has a database, say how to restore it under
     [Restoring](docs/runbook.md#restoring).
   - a tile in `config/homepage/services.yaml`, if the app has a page: in Media, Reading or Home if a
     person opens it, in Automation or System (folded) if it only keeps the server going
6. **Run `scripts/inventory.py`.** It adds the containers, networks, ports and folders to
   [docs/inventory.md](docs/inventory.md). Run it again after any later change to a compose file.
7. **Run the tests.** When a step is missing, the failure names the file and says what to add.

By contributing you agree that your change is released under the [MIT license](LICENSE).

## Releases and changes

Each release's notes list what changed:
<https://github.com/sergio-rs/homeserver/releases>. They are the titles of the pull requests it
carries, and `main` has one commit per pull request, so `git log` is the changelog. [SECURITY.md](SECURITY.md) says how to check that a
release is signed.
