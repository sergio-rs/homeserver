# Security

If you find a way someone could get into a server installed from this repo, or read what's on it,
please don't open a public issue. Report it privately instead: on GitHub, open the **Security** tab
and choose **Report a vulnerability**. You'll get an answer within a week.

What's in scope: the `./homeserver` installer and updater, the scripts in `scripts/`, the adapters
in `services/`, and how the Compose files expose each app. Problems in the apps themselves
(Jellyfin, Vaultwarden, Syncthing and the rest) belong to their own projects.

Fixes go into the next release. Only the newest release is supported, so update before you report
(`./homeserver --version` says which one a server is on).

## How a server is kept safe

- Every app's page is reachable only on your tailnet (Tailscale), through TSDProxy. Nothing is
  opened to the internet unless you forward a port on your router yourself.
- TSDProxy itself listens on one more port per app, a high number that changes, on every address
  of the server. No app answers there: a connection from your home network is closed at once.
- File sync's port 22000 answers on your home network too, and lets in only the devices you
  paired. The eMule ports (4662, 4672) are only open while that app is on.
- SSH (port 22) is the server's own and answers on your home network too. `./homeserver bootstrap`
  turns password sign-in off once your user has a key, so only that key gets in.
- Two more ports answer only on the server itself until you set otherwise: Kavita's 5000, which
  `KAVITA_LAN_IP` opens to your home network for an e-reader, and Soulseek's 50300
  (`SOULSEEK_LISTEN_ADDRESS`).
- Your tailnet is the only door for the apps that ask for no sign-in: Radarr, Sonarr, Prowlarr,
  Bazarr, Shelfmark, Suwayomi, Homepage, ntfy and the page that takes bank statements for Sure
  (`finance-import`). Anyone you add to the tailnet can open them, and can read the key that
  Radarr, Sonarr, Prowlarr and Bazarr give to other programs.
- The apps reach each other inside the server, on one Docker network. Backups, passwords, money,
  photos and documents are not on it: each has a network of its own, so a break-in through another
  app finds no way to them there. Only Uptime Kuma joins those too, to check that they answer.
- A container on one of Docker's networks can't open an app's page through the tailnet either, where it
  would pass for the server: a firewall rule from `./homeserver bootstrap` drops its TCP connections to
  port 443 of a Tailscale address (`100.64.0.0/10`, `fd7a:115c:a1e0::/48`). Containers on the server's
  own network, such as TSDProxy, are exempt on purpose.
- `./homeserver bootstrap` does more than install Docker: a firewall rule leaves TSDProxy's own page (port
  8080) answering on the server alone and Docker's read-only API (127.0.0.1:2375) to root, you and
  the apps' user (`PUID` in `.env`, usually you) alone, and it installs the timers that update the
  server. Docker starts even if those rules don't load, so that your apps come up. The server then
  tries to load them again every minute, and your phone gets an urgent alert when it can't. On a host
  where you skip `bootstrap`, `./homeserver doctor` warns about the first two, and nothing updates by itself.
- The apps' data folder (`APPDATA_DIR`), with their databases and keys, and the folder a backup
  restores into (`BACKUP_DIR/restores`) are closed to the machine's other users: `./homeserver init`
  and `up` set both to mode 700, also after a copy from another machine, and
  `scripts/host-check.sh` warns when one is open.
- Every app's container runs with Docker's `no-new-privileges`, so a program inside can't gain
  rights it didn't start with. Four can't: `decypharr` (it mounts the debrid library), `warp`
  and the two CI runners (they use `sudo` inside).
- Updates are releases that passed every check in CI, with a tag signed by a key that is kept off
  GitHub. A server installs one only when a key in `config/release-signers` of the version it runs
  signed it, and on the `releases` channel only a final version, by itself once you turn that on (`AUTO_UPDATE=yes`), and goes back to the version
  before if an app doesn't start well. Your phone is told, and urgently when going back fails too.
- Passwords and keys live in `.env` on the server, which git never sees.
- `./homeserver bootstrap` also installs a watch on SSH sign-ins, both OpenSSH and Tailscale SSH: your
  phone is told when someone signs in from a device that hasn't signed in before, signs in as root,
  or fails to sign in ten times in an hour from one address. The same watch tells your phone when a
  device joins your tailnet: one of yours, one of the server's apps, or another account's.

## Checking a release yourself

Each release's tag carries an SSH signature, and `config/release-signers` lists the keys that may
make one. To check a tag by hand, in the repo's folder (git 2.34 or newer, with OpenSSH):

```console
$ git fetch --tags
$ git -c gpg.ssh.allowedSignersFile=config/release-signers verify-tag v1.0.0
Good "git" signature for releases with ED25519 key SHA256:...
```

A beta (`v1.1.0-beta.1`), a release candidate (`v1.1.0-rc.1`) and a final version (`v1.1.0`) are
all signed the same way. Anything else, such as "No principal matched" or "no signature found", means
the tag was not signed by a listed key. The check is only as good as the `config/release-signers` you check against: use
the one from a version you already trust, as the updater does. It reads the keys from the version
the server runs, never from the release it is about to install, so a release can't approve itself.

**Before the first install**, move the fresh clone to the newest release and check its tag, before you
run anything from it:

```console
$ git reset -q --hard refs/remotes/origin/stable
$ git -c gpg.ssh.allowedSignersFile=config/release-signers verify-tag -v "$(git describe --exact-match)"
```

The answer must have a line with a final version, as in `tag v1.0.0` with nothing after the numbers, and
name this key: `SHA256:786wkKwNbcjSgX+mzMZRlPyXfS3Eyhzkz7XDTTPbvgQ`. Whoever took over the
repository could change this page too, so compare the key with someone who already runs a server if you can.
