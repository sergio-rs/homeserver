"""The language the household watches in, and where: MEDIA_LANGUAGE, MEDIA_COUNTRY and MEDIA_AUDIO in
.env. What the setup scripts tune Jellyfin, Seerr, Sonarr, Radarr and Bazarr for.

    lang = runpy.run_path(str(ROOT / "scripts/language.py"))["language"](env)
    lang.iso3, lang.country, lang.profile

MEDIA_LANGUAGE is a code of LANGUAGES (English when unset). MEDIA_COUNTRY is two letters for ratings,
release dates and Seerr's "popular in" (the language's own country when unset, so English alone means
the US and German means Germany). MEDIA_AUDIO is dubbed (the language first, the original as a
fallback; also when unset) or original (original audio, subtitles in the language).
"""
import re
import sys
from collections import namedtuple

# iso3: ISO 639-2 as Jellyfin and the files' tracks name it. country: MEDIA_COUNTRY, or the language's
# own. arr: the language's name in Sonarr and Radarr, which number languages apart from 26 up
# ("Portuguese (Brazil)" is 30 in Radarr and 33 in Sonarr), so scripts/arr-init.py asks each app for
# the id. locale: Seerr's. name: as the language calls itself (Bazarr's profiles). movies: Jellyfin's
# films library (arr-recovery finds libraries by folder, so the name is free). metadata: Jellyfin's
# code for the language it fetches film info in. subtitles: Bazarr's code. also: the same language's other
# variant in Sonarr and Radarr, taken when the household's own isn't there. dubbed: MEDIA_AUDIO.
# castilian: the Spanish rules (Castilian over Latino), for es watched dubbed.
Language = namedtuple("Language", "code iso3 country arr locale name movies metadata subtitles also dubbed castilian profile")
# The movie and series quality profile scripts/arr-init.py makes. Spanish has rules of its own
# (Castilian over Latino) under its own name, which services/arr-recovery keys on.
PROFILE = "1080p + 4K"
SPANISH_PROFILE = "ES - 1080p + 4K"
# code: (iso3, country, arr, locale, name, movies). A row never changes its name or its profile: Bazarr's
# profiles and the quality profile are found by them.
ROWS = {
    "en": ("eng", "US", "English", "en", "English", "Movies"),
    "es": ("spa", "ES", "Spanish", "es", "Español", "Películas"),
    "es-419": ("spa", "MX", "Spanish (Latino)", "es-MX", "Español (Latinoamérica)", "Películas"),
    "fr": ("fre", "FR", "French", "fr", "Français", "Films"),
    "de": ("ger", "DE", "German", "de", "Deutsch", "Filme"),
    "it": ("ita", "IT", "Italian", "it", "Italiano", "Film"),
    "pt": ("por", "PT", "Portuguese", "pt-PT", "Português", "Filmes"),
    "pt-BR": ("por", "BR", "Portuguese (Brazil)", "pt-BR", "Português (Brasil)", "Filmes"),
    "nl": ("dut", "NL", "Dutch", "nl", "Nederlands", "Films"),
    "pl": ("pol", "PL", "Polish", "pl", "Polski", "Filmy"),
    "sv": ("swe", "SE", "Swedish", "sv", "Svenska", "Filmer"),
    "da": ("dan", "DK", "Danish", "da", "Dansk", "Film"),
    "no": ("nor", "NO", "Norwegian", "nb-NO", "Norsk", "Filmer"),
    "fi": ("fin", "FI", "Finnish", "fi", "Suomi", "Elokuvat"),
    "ru": ("rus", "RU", "Russian", "ru", "Русский", "Фильмы"),
    "uk": ("ukr", "UA", "Ukrainian", "uk", "Українська", "Фільми"),
    "cs": ("cze", "CZ", "Czech", "cs", "Čeština", "Filmy"),
    "hu": ("hun", "HU", "Hungarian", "hu", "Magyar", "Filmek"),
    "ro": ("rum", "RO", "Romanian", "ro", "Română", "Filme"),
    "el": ("gre", "GR", "Greek", "el", "Ελληνικά", "Ταινίες"),
    "tr": ("tur", "TR", "Turkish", "tr", "Türkçe", "Filmler"),
    "ar": ("ara", "SA", "Arabic", "ar", "العربية", "أفلام"),
    "he": ("heb", "IL", "Hebrew", "he", "עברית", "סרטים"),
    "hi": ("hin", "IN", "Hindi", "hi", "हिन्दी", "फ़िल्में"),
    "ja": ("jpn", "JP", "Japanese", "ja", "日本語", "映画"),
    "ko": ("kor", "KR", "Korean", "ko", "한국어", "영화"),
    "zh": ("chi", "CN", "Chinese", "zh-CN", "中文", "电影"),
}
# Regional variants: Jellyfin's and Bazarr's own codes for the variant (to Jellyfin "es" and "pt" alone
# are Spain's and Portugal's), and the other variant's name in Sonarr and Radarr. Both dubs are
# accepted, the household's own first.
VARIANTS = {"es-419": ("es-419", "ea", "Spanish"), "pt-BR": ("pt-br", "pb", "Portuguese")}
LANGUAGES = {code: Language(code, *row, *VARIANTS.get(code, (code, code, None)),
                            True, code == "es", SPANISH_PROFILE if code == "es" else PROFILE)
             for code, row in ROWS.items()}
DEFAULT = "en"
# Codes as people write them, lower case, for the row they mean.
CODES = {**{code.lower(): code for code in ROWS}, "es-es": "es", "pt-pt": "pt", "es-mx": "es-419"}
AUDIO = ("dubbed", "original")
COUNTRY = re.compile(r"[A-Za-z]{2}")


def settings(env):
    """(code, country, audio) as .env has them, each None when it's a value nobody knows."""
    code = (env.get("MEDIA_LANGUAGE") or DEFAULT).strip().lower()
    country = (env.get("MEDIA_COUNTRY") or "").strip()
    audio = (env.get("MEDIA_AUDIO") or AUDIO[0]).strip().lower()
    return (CODES.get(code), country.upper() if COUNTRY.fullmatch(country) else None if country else "",
            audio if audio in AUDIO else None)


def problems(env):
    """[(message, fix)] for a MEDIA_LANGUAGE, MEDIA_COUNTRY or MEDIA_AUDIO the setup can't use. doctor reports them."""
    code, country, audio = settings(env)
    found = []
    if code is None:
        found.append((f"MEDIA_LANGUAGE is {env['MEDIA_LANGUAGE']!r}, which is no language this server knows, so "
                      "everything would be set up in English", f"./homeserver env set MEDIA_LANGUAGE <{', '.join(ROWS)}>"))
    if country is None:
        found.append((f"MEDIA_COUNTRY is {env['MEDIA_COUNTRY']!r}, which is no two-letter country code, so the "
                      "language's own country would be used", "./homeserver env set MEDIA_COUNTRY <two letters: GB, AT, CA, MX...>"))
    if audio is None:
        found.append((f"MEDIA_AUDIO is {env['MEDIA_AUDIO']!r}, which is neither dubbed nor original, so dubbed would be used",
                      "./homeserver env set MEDIA_AUDIO <dubbed or original>"))
    return found


def language(env):
    """The Language for env's settings. A value nobody knows is said on stderr and its default taken:
    English, the language's own country, dubbed."""
    for message, _ in problems(env):
        print(message + ".", file=sys.stderr)
    code, country, audio = settings(env)
    lang = LANGUAGES[code or DEFAULT]
    dubbed = audio != "original"
    return lang._replace(country=country or lang.country, dubbed=dubbed, castilian=lang.castilian and dubbed,
                         profile=lang.profile if dubbed else PROFILE)
