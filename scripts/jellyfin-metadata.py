#!/usr/bin/env python3
"""Jellyfin's episode titles and synopses: TheTVDB beside TMDB.

Sonarr names files with TVDB's numbering. TMDB numbers long anime its own way (Shippuden's second
season starts at episode 33, Bleach's second is Thousand-Year Blood War), so an anime episode asked
of TMDB comes back blank or as another episode. So:

- Anime asks TheTVDB first, and TMDB and OMDb for what it lacks.
- Series keeps TMDB first, whose Spanish is better, with TheTVDB behind it for what TMDB lacks.
- TheTVDB falls back to English when it has no Spanish, better than the show's name as a title.

Galego isn't touched: its titles come from the files (scripts/archive-import.py).

Re-runnable: installs the plugin if it's missing, which restarts Jellyfin (playback stops for about
a minute), then sets what differs. It changes no episode already in the library; arr-recovery
retries recent ones without a title every week. Talks to Jellyfin at its own address on
the Docker network with JELLYFIN_API_KEY.
"""
import runpy
import sys
import time
from pathlib import Path

skip_intro = runpy.run_path(str(Path(__file__).resolve().parent / "jellyfin-skip-intro.py"))

PLUGIN = "TheTVDB"
FALLBACK = "en"
OMDB = "The Open Movie Database"
EPISODE_SOURCES = {"Anime": [PLUGIN, "TheMovieDb", OMDB], "Series": ["TheMovieDb", PLUGIN, OMDB]}
EPISODE_IMAGES = ["TheMovieDb", OMDB, "Embedded Image Extractor", "Screen Grabber"]


def with_episode_sources(options, sources):
    """The library's options with these episode sources, or None if it has them already."""
    types = options.get("TypeOptions") or []
    if any(t.get("Type") == "Episode" and t.get("MetadataFetcherOrder") == sources for t in types):
        return None
    episode = {"Type": "Episode", "MetadataFetchers": sources, "MetadataFetcherOrder": sources,
               "ImageFetchers": EPISODE_IMAGES, "ImageFetcherOrder": EPISODE_IMAGES, "ImageOptions": []}
    return dict(options, TypeOptions=[t for t in types if t.get("Type") != "Episode"] + [episode])


def main():
    env = skip_intro["load_env"]()
    jf = skip_intro["Jellyfin"](skip_intro["jellyfin_url"](), env["JELLYFIN_API_KEY"])
    jf.wait_up()

    state = skip_intro["plugin_state"](jf.call("GET", "/Plugins"), PLUGIN)
    if state == "missing":
        skip_intro["install"](jf, PLUGIN)
    elif state not in ("restart", "active"):
        sys.exit(f"{PLUGIN} is {state}: check Dashboard → Plugins and the Jellyfin log.")
    if state != "active":
        print("Restarting Jellyfin to load the plugin...")
        jf.call("POST", "/System/Restart")
        time.sleep(10)
        jf.wait_up()
    plugins = jf.call("GET", "/Plugins")
    if skip_intro["plugin_state"](plugins, PLUGIN) != "active":
        sys.exit(f"{PLUGIN} didn't load: check Dashboard → Plugins and the Jellyfin log.")

    plugin = next(p["Id"] for p in plugins if p["Name"] == PLUGIN and p["Status"] == "Active")
    config = jf.call("GET", f"/Plugins/{plugin}/Configuration")
    if config["FallbackLanguages"] != FALLBACK:
        jf.call("POST", f"/Plugins/{plugin}/Configuration", dict(config, FallbackLanguages=FALLBACK))
        print(f"{PLUGIN} falls back to {FALLBACK}.")

    for library in jf.call("GET", "/Library/VirtualFolders"):
        sources = EPISODE_SOURCES.get(library["Name"])
        options = sources and with_episode_sources(library["LibraryOptions"], sources)
        if options:
            jf.call("POST", "/Library/VirtualFolders/LibraryOptions", {"Id": library["ItemId"], "LibraryOptions": options})
            print(f"{library['Name']}: episodes from {', '.join(sources)}.")
    print("Done.")


if __name__ == "__main__":
    main()
