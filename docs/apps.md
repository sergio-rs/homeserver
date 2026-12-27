# The apps

The screenshots are from a real server that runs this setup, with names changed. The home page shows invented titles and counts. Passwords, Money, To-do lists, Documents, Files and Ad blocking show a demo server made with this installer and filled with invented data, and the photos in Immich are public-domain samples (CC0).

## Home page (Homepage)

![The server's home page: the next episodes and films at the top, then tiles for the everyday apps under Media, Reading and Home, and the groups Automation, System and Admin folded at the bottom](images/homepage.webp)

One page with a tile for each app you turned on, at its own private address. With requests on, it starts with the next episodes and films of what you follow. The apps you open every day come first, and the ones that only keep the server going are folded at the bottom. It is always on.

## Films and series (Jellyfin)

![Jellyfin, four views in turn: the home page with what to continue watching, the films as a grid of posters, the anime series, and the page of one series with its seasons](images/jellyfin.gif)

Your own streaming app for the films and series you have, with posters, subtitles and the place where you stopped. `setup` creates the film, series and anime libraries, named in your language, and picks the audio and subtitles in it.

Also on the phone and the TV in a Jellyfin app, and on the desktop as the Watching card.

## Requests (Seerr)

![Seerr, in Spanish, four views in turn: the page of a series marked Available with a Play on Jellyfin button, a search with a Request button, and the popular series and films to ask for](images/seerr.gif)

Search for a title and tap Request. The server looks for it in the indexers and the debrid account you set up, and it shows up in Jellyfin without filling your disk. It needs a paid TorBox or Real-Debrid account.

Also on the desktop, where the Watching card says when a download needs a look.

## Music (Navidrome)

![Navidrome, four views in turn: the albums added last as a grid of covers, one album with its songs, the artists and the playlists](images/navidrome.gif)

The music you have, with covers and playlists. Navidrome reads your music folder and never changes it.

Also on the phone and the computer in any Subsonic app, with offline downloads.

## Music requests (Soulbeet)

![Soulbeet, five views in turn: its home with albums to jump back in and mixes, a search with tracks to acquire, one album, the playlists of the library, and the activity page for downloads](images/soulbeet.gif)

Ask for a song or an album. Soulbeet downloads it from Soulseek, gives it its tags and cover, and files it in your music, where Navidrome plays it. It is off unless you turn it on, and it is for music you have the right to download.

Also on the phone in the Soulbeet app, which plays your music and keeps playlists for offline.

![The Soulbeet app on a phone: its home with playlists and mixes, the library with two playlists kept offline, the search with moods and genres, and the discover page](images/phone-soulbeet.gif)

## Books and manga (Kavita)

![Kavita, three views in turn: the home page with what you are reading, the manga library as a grid of covers, and the page of one manga with its volumes](images/kavita.gif)

| | |
|---|---|
| ![Mihon on a phone: the library with three manga, the page of one with its summary in Spanish and 74 volumes, the list of volumes to download, the sources with Kavita, and the server's whole catalogue as covers](images/phone-mihon.gif) | ![KOReader on a phone, showing a page of the novel Fortunata y Jacinta in a serif font, justified, with page 13 of 1241 at the bottom](images/koreader-book.webp) |
| **Mihon** on Android: a series, with Kavita's tracker under its volumes. | **KOReader**: a book, set up for reading on a phone. |

Your ebooks and manga in one library that Kavita reads and never writes to. Read them in the browser, in Mihon on Android, or in [KOReader](https://koreader.rocks) on a Kobo, a Kindle or a phone, and KOReader keeps your page in sync through Kavita. Ask for a book with Shelfmark, or follow a manga with Suwayomi, and it lands in the same library. The module doesn't need Jellyfin. [The runbook](runbook.md#books--manga-reading) has the folder layout, each step for KOReader and Mihon, and the reading profiles.

Also on the e-readers at home, and on the desktop as the Reading card.

## Photos (Immich)

![Immich on a demo server with sample photos: the timeline grouped by day, the albums, one album, the places the photos were taken, a search for "a cat" that finds the cat photos, and one photo with its details](images/immich.gif)

Your photo folder as a timeline you can search by face, place or thing. Your photos stay where they are.

Also on the phone in the Immich app.

## Home (Home Assistant)

![Home Assistant, two tabs in turn: a robot vacuum with its weekly plan, and an office with its air sensors and a radiator's thermostat](images/home-assistant.gif)

![A Home Assistant dashboard for a pet feeder, in Spanish: its state now, grams served per day, meals per day and hours with problems](images/ha-feeder.png)

Lights, plugs, sensors and appliances in one private app, with automations that run at home. The last dashboard is a pet feeder's, in Spanish because the interface follows the user's language. `config/homeassistant/` has examples to import: this feeder's dashboard and a robot vacuum's weekly plan.

Also on the phone in the Home Assistant app, and on the desktop as the Home card.

## Passwords (Vaultwarden)

![Vaultwarden's web vault, four views in turn: the list of logins, one login open, the password generator and the security reports](images/vaultwarden.gif)

All your passwords on every device, with the free Bitwarden apps. Sign-up is closed, and `./homeserver signup` opens it while you create your account.

Also in the Bitwarden browser extension, which fills your passwords.

## Money (Sure)

![Sure with its sample household, four views in turn: the cashflow chart, the transactions, the month's budget and the reports](images/sure.gif)

Accounts, budgets and spending in one place, with your bank linked so it updates by itself.

## To-do lists (Vikunja)

![Vikunja, four views in turn: the overview by due date, a list as a board with To-Do, Doing and Done, a trip's list, and the week ahead](images/vikunja.gif)

Shopping lists, chores and projects, shared with your family.

Also on the phone in Tasks.org, synced with the server.

## Documents (Paperless-ngx)

![Paperless-ngx with invented papers, three views in turn: the documents as a grid with their tags, a search that finds a word inside them, and one document open](images/paperless.gif)

Drop in a PDF or a photo of a page. Paperless reads the text in it, and you find it later by any word.

## Files (FileBrowser Quantum)

![FileBrowser Quantum showing a folder of invented PDFs, each with its size and date](images/files.webp)

Your documents folder in the browser: open, upload, download, and send a link to a file.

## Phone alerts (ntfy)

![The ntfy web app, two topics in turn: a message for each meal the pet feeder gave, and the server's log of deploys](images/ntfy.gif)

A message on your phone when something stops working. Each kind of message has its own topic, so you can silence the log and keep the problems loud. Above are the optional pet feeder alerts, a message for each meal and one when a meal doesn't come out.

Also on the phone in the ntfy app.

## Uptime checks (Uptime Kuma)

![Uptime Kuma, three views in turn: the dashboard with 27 checks up and a log of past outages, and the page of two checks with their response times](images/uptime-kuma.gif)

A check on each app, and a ping when one stops answering.

Also on the phone through ntfy, and on the desktop as the server card.

## The server's load (Beszel)

![Beszel, three views in turn: the server in a list with its CPU, memory and disk, its charts of CPU and memory with each container's share, and its disk and network charts](images/beszel.gif)

Charts of the server's CPU, memory and disk, and of each app's use.

Also on the desktop as the server card.

## Ad blocking (AdGuard Home)

![AdGuard Home, two views in turn: how many requests it answered and how many ads it blocked, and the log of each request](images/adguard.gif)

Fewer ads and trackers on the devices that ask it, with nothing to install on them. It is off unless you turn it on.
