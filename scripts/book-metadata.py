#!/usr/bin/env python3
"""A downloaded ebook's synopsis and genres, from Open Library, when the file has none, and no
publisher's collection as its series.

Shelfmark runs this after each download (CUSTOM_SCRIPT in stacks/reading/compose.yaml) with the
file or folder as its argument and a JSON payload on stdin. Downloaded copies often carry a
title and an author and nothing else, and Kavita shows what the file says.

    scripts/book-metadata.py FILE_OR_FOLDER

- Only EPUBs, and only what is missing: a file with a synopsis and genres is left as it is. A
  description of a few characters (some copies carry a catalogue code there) counts as missing
  and is replaced.
- The synopsis is the one of an edition in the book's language when Open Library has it, and the
  work's own otherwise, which is often in English.
- Genres are Open Library's subjects reduced to a short list (GENRES), in Spanish for a Spanish
  book and in English for the rest. No match, no genres: better none than wrong ones.
- A calibre:series that names a publisher's collection (COLLECTION: "Penguin Clásicos") is removed:
  Kavita groups books by series, and would shelve unrelated books as one.
- It never fails a download: a book Open Library doesn't know, or no network, leaves the file
  untouched and exits 0. The file is replaced only by a copy that opens.

Standard library only: it runs with the Python inside Shelfmark's container.
"""
import json
import os
import re
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from html import escape, unescape
from pathlib import Path

OPEN_LIBRARY = "https://openlibrary.org"
DC = "http://purl.org/dc/elements/1.1/"
MAX_GENRES = 4
MAX_SYNOPSIS = 4000
# A shorter description is a catalogue code or a publisher's name, not a synopsis.
MIN_SYNOPSIS = 40
# A publisher's collection that a copy carries as calibre:series. Never a series of books.
COLLECTION = re.compile(r"cl[aá]sicos|classics|penguin|biblioteca|colecci[oó]n|collection|austral|booket|bolsillo|"
                        r"letras (hisp[aá]nicas|universales)|narrativa|best ?seller|obras (completas|maestras)|"
                        r"ediciones|editorial|tus libros", re.I)
SERIES = r'[ \t]*<(?:\w+:)?meta\b[^>]*\bname="calibre:series(?:_index)?"[^>]*>(?:\s*</(?:\w+:)?meta>)?\n?'
# Open Library names languages with three letters.
LANGUAGES = {"es": "spa", "en": "eng", "fr": "fre", "de": "ger", "it": "ita", "pt": "por", "ca": "cat", "gl": "glg"}
# (Spanish, English, what an Open Library subject contains). Spanish names are the ones the rest
# of a Spanish library already uses. FICTION goes first when it matches.
FICTION = ("Novela", "Fiction", ("fiction", "ficción", "novela", "novel"))
GENRES = [
    ("Ciencia ficción", "Science fiction", ("science fiction", "ciencia ficción", "ciencia-ficción")),
    ("Fantástico", "Fantasy", ("fantasy", "fantasía", "fantástic")),
    ("Histórico", "Historical", ("historical fiction", "historical novel", "novela histórica", "ficción histórica")),
    ("Policial", "Crime", ("detective", "mystery", "crime fiction", "novela negra", "policiac", "policíac")),
    ("Intriga", "Thriller", ("thriller", "suspense", "intriga")),
    ("Terror", "Horror", ("horror", "terror", "ghost stories")),
    ("Aventuras", "Adventure", ("adventure", "aventura")),
    ("Humor", "Humour", ("humor", "satire", "sátira")),
    ("Romántico", "Romance", ("love stories", "romance fiction", "novela romántica", "romantic fiction")),
    ("Bélico", "War", ("war stories", "war fiction", "novela bélica")),
    ("Juvenil", "Young adult", ("juvenile fiction", "young adult", "juvenil")),
    ("Relato", "Short stories", ("short stories", "cuentos", "relatos")),
    ("Poesía", "Poetry", ("poetry", "poesía")),
    ("Biografía", "Biography", ("biography", "biografía", "memoir")),
    ("Ensayo", "Essays", ("essays", "ensayo")),
]


def genres(subjects, language):
    """Open Library's subjects as a few genre names, in Spanish for a Spanish book."""
    spanish = (language or "").lower().startswith(("es", "spa"))
    text = [s.lower() for s in subjects if isinstance(s, str)]
    found = [es if spanish else en for es, en, words in [FICTION, *GENRES]
             if any(word in subject for subject in text for word in words)]
    return found[:MAX_GENRES]


def plain(value):
    """An Open Library description as plain text: it is a string or {"value": ...}, with Markdown
    links and a trailing list of sources some of them carry."""
    if isinstance(value, dict):
        value = value.get("value")
    if not isinstance(value, str):
        return ""
    value = re.split(r"\n\s*-{3,}|\(\[source\]|\[source\]", value.replace("\r", ""))[0]
    value = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", value)
    value = re.sub(r"\[\d+\]:\s*\S+", "", value)
    return re.sub(r"[ \t]*\n\s*", "\n", value).strip()[:MAX_SYNOPSIS]


def fetch(path, params=None):
    """A page of Open Library as JSON."""
    url = OPEN_LIBRARY + path + ("?" + urllib.parse.urlencode(params) if params else "")
    request = urllib.request.Request(url, headers={"User-Agent": "homeserver-book-metadata/1.0"})
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def lookup(title, author, language, fetch=fetch):
    """(synopsis, subjects) for the book, or ("", []) when Open Library doesn't have it."""
    fields = {"limit": 1, "fields": "key"}
    docs = fetch("/search.json", {"title": title, "author": author, **fields}).get("docs") if author else []
    docs = docs or fetch("/search.json", {"q": f"{title} {author}".strip(), **fields}).get("docs")
    if not docs:
        return "", []
    key = docs[0]["key"]
    work = fetch(key + ".json")
    synopsis = plain(work.get("description"))
    wanted = "/languages/" + LANGUAGES.get((language or "")[:2].lower(), (language or "").lower())
    for edition in fetch(key + "/editions.json", {"limit": 100}).get("entries") or []:
        if {"key": wanted} in (edition.get("languages") or []) and plain(edition.get("description")):
            synopsis = plain(edition["description"])
            break
    return synopsis, work.get("subjects") or []


def element(tag):
    """A pattern for the OPF's Dublin Core elements with this name, with or without a prefix."""
    return rf"<(?:\w+:)?{tag}\b[^>]*>(.*?)</(?:\w+:)?{tag}>"


def first(tag, opf):
    """The text of the OPF's first non-empty Dublin Core element with this name."""
    for found in re.findall(element(tag), opf, re.S):
        text = unescape(re.sub(r"<[^>]+>", "", found)).strip()
        if text:
            return text
    return ""


def has_synopsis(opf):
    return any(len(unescape(found).strip()) >= MIN_SYNOPSIS for found in re.findall(element("description"), opf, re.S))


def without_collection(opf):
    """The OPF without its calibre:series when that names a publisher's collection."""
    tag = re.search(r'<(?:\w+:)?meta\b[^>]*\bname="calibre:series"[^>]*>', opf)
    name = re.search(r'\bcontent="([^"]*)"', tag.group(0)) if tag else None
    return re.sub(SERIES, "", opf) if name and COLLECTION.search(unescape(name.group(1))) else opf


def opf_name(book):
    container = book.read("META-INF/container.xml").decode("utf-8", "replace")
    return re.search(r'full-path="([^"]+)"', container).group(1)


def with_metadata(opf, synopsis, names):
    """The OPF with a synopsis and genres before </metadata>, under the prefix it already uses.
    A synopsis takes the place of the descriptions there were, all too short to be one."""
    if synopsis:
        opf = re.sub(r"[ \t]*" + element("description") + r"\n?", "", opf, flags=re.S)
    prefix = re.search(rf'xmlns:(\w+)="{re.escape(DC)}"', opf)
    open_tag = (lambda tag: f"<{prefix.group(1)}:{tag}>") if prefix else (lambda tag: f'<dc:{tag} xmlns:dc="{DC}">')
    close_tag = lambda tag: f"</{prefix.group(1) if prefix else 'dc'}:{tag}>"
    lines = [f"{open_tag('description')}{escape(synopsis, quote=False)}{close_tag('description')}"] if synopsis else []
    lines += [f"{open_tag('subject')}{escape(name, quote=False)}{close_tag('subject')}" for name in names]
    end = re.search(r"</(?:\w+:)?metadata>", opf)
    return opf[:end.start()] + "".join(f"  {line}\n  " for line in lines) + opf[end.start():]


def rewrite(path, name, opf):
    """The EPUB with this OPF, every other file as it was. Replaces it only with a copy that opens."""
    handle, temporary = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    os.close(handle)
    try:
        with zipfile.ZipFile(path) as old, zipfile.ZipFile(temporary, "w") as new:
            for item in old.infolist():  # "mimetype" stays first and stored: readers require both
                data = opf.encode("utf-8") if item.filename == name else old.read(item.filename)
                new.writestr(item, data, compress_type=item.compress_type)
        with zipfile.ZipFile(temporary) as check:
            if check.testzip() is not None:
                raise zipfile.BadZipFile("the new copy doesn't open")
        os.chmod(temporary, path.stat().st_mode & 0o777)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def enrich(path, known=None, lookup=lookup):
    """Add what the EPUB lacks and drop a publisher's collection. Returns what changed: "synopsis"
    and "genres" (added), "collection" (removed), or nothing.
    `known` is Shelfmark's title and author for it, which beat a copy's own."""
    path, known = Path(path), known or {}
    with zipfile.ZipFile(path) as book:
        name = opf_name(book)
        opf = book.read(name).decode("utf-8")
    cleaned = without_collection(opf)
    need_synopsis, need_genres = not has_synopsis(opf), not first("subject", opf)
    language = first("language", opf) or known.get("language") or ""
    title, author = known.get("title") or first("title", opf), known.get("author") or first("creator", opf)
    synopsis, subjects = "", []
    if (need_synopsis or need_genres) and title:
        try:
            synopsis, subjects = lookup(title, author, language)
        except Exception:
            if cleaned == opf:  # the collection still goes when Open Library doesn't answer
                raise
    synopsis, names = synopsis if need_synopsis else "", genres(subjects, language) if need_genres else []
    if not (synopsis or names or cleaned != opf):
        return []
    rewrite(path, name, with_metadata(cleaned, synopsis, names))
    return ["synopsis"] * bool(synopsis) + ["genres"] * bool(names) + ["collection"] * (cleaned != opf)


def books(target, payload):
    """The EPUBs of this download: the payload's files, or the argument (a file or a folder)."""
    paths = [Path(p) for p in ((payload.get("paths") or {}).get("final_paths") or [])] or [Path(target)]
    found = []
    for path in paths:
        found += sorted(path.rglob("*.epub")) if path.is_dir() else [path] * (path.suffix.lower() == ".epub")
    return found


def main(argv, stdin):
    if len(argv) != 2:
        print(__doc__.strip().splitlines()[0], "\n\n    scripts/book-metadata.py FILE_OR_FOLDER", file=sys.stderr)
        return 2
    text = "" if stdin is None or stdin.isatty() else stdin.read()
    try:
        payload = json.loads(text) if text.strip() else {}
    except ValueError:
        payload = {}
    found = books(argv[1], payload)
    # Shelfmark's title and author are the catalogue's, but only for a download of one book.
    known = payload.get("task") or {} if len(found) == 1 else {}
    for path in found:
        try:
            changed = enrich(path, known)
            added = " and ".join(c for c in changed if c != "collection")
            done = [added + " added"] * bool(added) + ["publisher's collection removed as its series"] * ("collection" in changed)
            print(f"{path.name}: {', '.join(done) or 'nothing to add'}")
        except (OSError, ValueError, KeyError, AttributeError, zipfile.BadZipFile, urllib.error.URLError) as error:
            print(f"{path.name}: left as it is ({error})", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv, sys.stdin))
