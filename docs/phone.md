# Your phone

The app for each module, what to enter in it, and how to know it works. You need no cable and no
command: install each app from its link and follow its row. Skip the modules you don't have
(`./homeserver urls` lists yours).

`<tailnet>` is your Tailscale network name, such as `cat-dog.ts.net`. `./homeserver phone` prints
these steps with your own addresses filled in, for your modules only.

## First, Tailscale

Your apps have no public address, so nothing below opens without it.

1. Install Tailscale: [Android](https://f-droid.org/packages/com.tailscale.ipn/) or
   [iPhone](https://apps.apple.com/us/app/tailscale/id1470499037).
2. Sign in with the account your server uses, and accept the VPN.
3. **Check.** Open `https://home.<tailnet>` in the phone's browser: your server's home page shows.
   The first time, an address can take up to half a minute.

Leave it on. On Android, **Settings → Network & internet → VPN → Tailscale → Always-on VPN** brings it back
after a restart. A phone runs one VPN at a time, so another one turns Tailscale off.

## The apps

Where the user and the password come from: `./homeserver urls` says it for each app, under
**Signing in the first time**.

| Module | Android | iPhone | Enter in it | Check |
|---|---|---|---|---|
| Movies & series (`media`) | [Jellyfin](https://f-droid.org/packages/org.jellyfin.mobile/), or [Streamyfin](https://github.com/streamyfin/streamyfin/releases), the one in the pictures | [Jellyfin](https://apps.apple.com/us/app/jellyfin-mobile/id1480192618) or [Streamyfin](https://apps.apple.com/us/app/streamyfin/id6593660679) | `https://jellyfin.<tailnet>` and your Jellyfin user | A film plays |
| Music (`music`) | [Tempus](https://f-droid.org/packages/com.eddyizm.degoogled.tempus/), or any Subsonic app | [Amperfy](https://apps.apple.com/us/app/amperfy-music/id1530145038), or any Subsonic app | `https://music.<tailnet>` and your music user | A song plays |
| Music requests (`music-requests`) | [Soulbeet](https://github.com/terry90/soulbeet/releases), which also plays your library | The page `https://soulbeet.<tailnet>` | `https://soulbeet.<tailnet>` and your music user | Your playlists show |
| Books & manga (`reading`) | [KOReader](https://github.com/koreader/koreader/releases) (the `android-arm64` file) for books, [Mihon](https://mihon.app/download/) for manga | The page `https://kavita.<tailnet>` | Your OPDS address: [how to set up each](runbook.md#books--manga-reading) | A book opens |
| Photos (`photos`) | [Immich](https://f-droid.org/packages/app.alextran.immich/) | [Immich](https://apps.apple.com/us/app/immich/id1613945652) | `https://photos.<tailnet>` and your user. Then turn on **Backup** for the camera album | A new photo shows at that address on a computer |
| Passwords (`vault`) | [Bitwarden](https://bitwarden.com/download/#downloads-mobile) | [Bitwarden](https://apps.apple.com/us/app/bitwarden-password-manager/id1137397744) | On the login screen, **Self-hosted** and `https://vault.<tailnet>`. Then [turn on autofill](#passwords-that-fill-in) | It offers a login on a site you saved |
| To-do lists (`tasks`) | [Tasks.org](https://f-droid.org/packages/org.tasks/) | The page `https://tasks.<tailnet>` | A CalDAV account: `https://tasks.<tailnet>/dav/principals/<user>/`, your user and a token from **Settings → CalDAV** in Vikunja | A task you add shows on the other device |
| Calendar & contacts (`calendar`) | [DAVx⁵](https://f-droid.org/packages/at.bitfire.davdroid/) | Built in: add a CalDAV and a CardDAV account in Settings | `https://calendar.<tailnet>`, your user and its password | An event you add shows on the other device |
| Home (`home`) | [Home Assistant](https://f-droid.org/packages/io.homeassistant.companion.android.minimal/) | [Home Assistant](https://apps.apple.com/us/app/home-assistant/id1099568401) | `https://ha.<tailnet>` and the user you made in the browser | A light or a sensor answers |
| File sync (`sync`) | [Syncthing-Fork](https://f-droid.org/packages/com.github.catfriend1.syncthingfork/) | [Synctrain](https://apps.apple.com/us/app/synctrain/id6553985316) | The server's ID, from **Actions → Show ID** at `https://sync.<tailnet>`. On Android, [turn on Autostart](#apps-that-work-in-the-background) | A file you add shows in the other folder |
| Phone alerts (`ops`) | [ntfy](https://f-droid.org/packages/io.heckel.ntfy/) | [ntfy](https://apps.apple.com/us/app/ntfy/id1625396347) | Set the default server to `https://ntfy.<tailnet>`, then subscribe to `homeserver` and `homeserver-todo` | On the server, `docker exec ntfy ntfy publish homeserver test` rings the phone |

Every other app (documents, files, money, requests) is a page: open its address and
[put it on the home screen](#pages-on-the-home-screen).

The Android steps come from a Pixel with Android 17 that runs these apps. The iPhone ones follow each app's own
instructions and haven't been tried on one: if something differs,
[open an issue](https://github.com/sergio-rs/homeserver/issues).

## Passwords that fill in

- **Android.** In Bitwarden, **Settings → Autofill → Autofill services**, and choose Bitwarden when
  Android asks. Chrome and Brave need one more switch on the same screen: **Use Chrome autofill
  integration** or **Use Brave autofill integration**. Each opens the browser's own setting; turn on
  the other service there.
- **iPhone.** **Settings → General → AutoFill & Passwords**: turn it on and select Bitwarden.

A login fills in only where its addresses match, so two things decide whether it works:

- **An app and its site are different addresses.** A login saved in the browser isn't offered in the
  Android app. Edit it and add a second website, `androidapp://` and the package name, such as
  `androidapp://com.instagram.android`. The name is what follows `id=` in the app's Play Store link.
- **Your server's apps look like one site**, because they share `<tailnet>`: every login is offered
  on every app. In each one, open the options of its website and set **Match detection** to
  **Host**.

## Apps that work in the background

Android stops apps it thinks you don't use, and then photos or files stay on the phone without a
word.

- **Syncthing-Fork.** **Settings → Behaviour → Autostart**: it's off at first, and without it
  nothing syncs after the phone restarts.
- **Syncthing-Fork, Immich and ntfy.** In Android's settings, **Apps → the app → Battery**, allow
  background use without restrictions.

A week later, open Syncthing and Immich once and look at the date of the last file they sent.

## Pages on the home screen

- **Android, in Chrome.** **⋮ → Add to home screen** (some versions say **Install and create
  shortcut**), then **Install**. If the icon doesn't appear, drag it from the list of apps.
- **iPhone, in Safari.** **Share → Add to Home Screen**.

## With a cable, on Android

On the computer that has this repo and your `.env`, usually the server:

```console
$ sudo apt install adb
$ ./homeserver phone            # what your modules need, and what the phone already has
$ ./homeserver phone install    # installs the missing ones that are on F-Droid
```

The phone needs USB debugging: **Settings → About phone**, tap **Build number** seven times, then
**Settings → System → Developer options → USB debugging**. Turn it off again when you finish.

## Something doesn't work

| What you see | What to do |
|---|---|
| No address opens | Tailscale is off, or signed in to another account. Open it and check that your server is in the list |
| One address doesn't open, the others do | Wait half a minute and load it again. Then run `./homeserver doctor` on the server |
| An address opens on the computer and not on the phone | On Android, **Settings → Network & internet → Private DNS**: try **Automatic**, since a server of its own there can miss your private names |
| Anything else | The app's section in [Troubleshooting](runbook.md#troubleshooting) |
