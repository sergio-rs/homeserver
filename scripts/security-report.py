#!/usr/bin/env python3
"""The weekly vulnerability scan's report: which images to scan, and the GitHub issue that says what was found.

    scripts/security-report.py images            # every pinned image, one per line
    scripts/security-report.py issue <reports>   # open, update or close the "Vulnerability scan" issue

.github/workflows/security.yml runs Trivy on each image `images` lists (the compose files' images,
and the base images of what's built here) and keeps only HIGH and CRITICAL findings that have a fix.
`issue` reads those JSON reports and keeps one issue up to date: opened when something is found,
its text replaced each week, a comment (which GitHub notifies) only when a finding is new, and
closed when a scan finds nothing. The fix is nearly always the image's next version, which
Renovate proposes; a finding with no newer image is the upstream project's to fix.

A base image is not what runs: the issue says which findings a rebuild of our own image fixes (its
Dockerfile upgrades the system packages), and which image is only a build stage.
"""
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LABEL = "vulnerability-scan"
TITLE = "Vulnerability scan"
IDS = re.compile(r"<!-- findings v2 ([0-9a-f ]*) -->")
LIMIT = 60000  # GitHub refuses an issue body over 65,536 characters


def repository(image):
    """The image without its tag or digest: a new version of it doesn't make its old findings new."""
    name = image.split("@", 1)[0]
    return name.rsplit(":", 1)[0] if ":" in name.rsplit("/", 1)[-1] else name


def shown(image):
    """The image as the table shows it: a digest cut to its first 12 characters."""
    name, _, digest = image.partition("@sha256:")
    return f"{name}@sha256:{digest[:12]}…" if digest else name


def key(image, vid):
    """A finding's short fingerprint, kept hidden in the issue so next week can tell what's new."""
    return hashlib.sha1(f"{repository(image)} {vid}".encode()).hexdigest()[:8]


def bases(dockerfile):
    """(the images a Dockerfile's FROM lines name, the one its last stage starts from)."""
    found, stages, last = [], {}, None
    for line in dockerfile.splitlines():
        m = re.match(r"\s*FROM\s+(?:--\S+\s+)*(\S+)(?:\s+AS\s+(\S+))?", line, re.I)
        if m:
            if m.group(1) not in stages:  # FROM <earlier stage> isn't an image
                found.append(m.group(1))
            last = stages.get(m.group(1), m.group(1))
            if m.group(2):
                stages[m.group(2)] = last
    return found, last


def images(config, dockerfiles):
    """Images from `docker compose config --format json` (not those built here: their Dockerfiles'
    FROM lines are listed instead), sorted, each once."""
    found = {s["image"] for s in config.get("services", {}).values() if s.get("image") and not s.get("build")}
    return sorted(found.union(*(bases(text)[0] for text in dockerfiles)))


def system(report):
    """{image: ids of its findings in the system's own packages (apk, apt), not in an app's files}."""
    out = {}
    for data in report:
        ids = out.setdefault(data.get("ArtifactName", "?"), set())
        for result in data.get("Results") or []:
            if result.get("Class") == "os-pkgs":
                ids.update(v["VulnerabilityID"] for v in result.get("Vulnerabilities") or [])
    return out


def notes(dockerfiles, found, system):
    """A line for each base image with findings that isn't what runs as scanned. dockerfiles is
    {service: its Dockerfile's text}."""
    lines = []
    for service, text in sorted(dockerfiles.items()):
        named, last = bases(text)
        commands = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
        upgrades = re.search(r"\b(apk|apt|apt-get)\s+(-\S+\s+)*((dist|full)-)?upgrade\b", commands)
        for image in named:
            if not found.get(image):
                continue
            if image != last:
                lines.append(f"- `{shown(image)}` is only a build stage of `{service}`: the image that runs has the files "
                             "its Dockerfile copies from it and nothing else, so a finding counts only if it is in one of those.")
            elif upgrades:
                fixed = len(system.get(image, set()) & set(found[image]))
                lines.append(f"- `{shown(image)}` is the base of `{service}`, whose build upgrades the system packages: "
                             f"{fixed} of its {len(found[image])} findings are in those, and go away when the image is built "
                             f"again without the cache (`docker compose build --no-cache {service}`, then `up -d {service}`).")
    return lines


def findings(report):
    """{image: {id: (severity, package, installed, fixed)}} from Trivy's JSON reports."""
    out = {}
    for data in report:
        vulns = out.setdefault(data.get("ArtifactName", "?"), {})
        for result in data.get("Results") or []:
            for v in result.get("Vulnerabilities") or []:
                if v.get("FixedVersion") and v.get("Severity") in ("HIGH", "CRITICAL"):
                    vulns.setdefault(v["VulnerabilityID"], (v["Severity"], v["PkgName"], v.get("InstalledVersion", ""),
                                                            v["FixedVersion"]))
    return out


def body(found, failed, date, notes=()):
    """The issue's text: a line per affected image, its CRITICAL findings, what's said of the base
    images (notes()), and the fingerprints."""
    hit = {image: vulns for image, vulns in found.items() if vulns}
    lines = [f"Scan of {date}: HIGH and CRITICAL vulnerabilities that have a fix, in the images the server runs "
             "and in the base images of the ones it builds.",
             "The fix is usually the image's next version: merge Renovate's pull request for it "
             "(the Dependency Dashboard lists the ones waiting).", "",
             "| Image | Critical | High | Packages |", "|---|---|---|---|"]
    order = sorted(hit.items(), key=lambda kv: (-sum(v[0] == "CRITICAL" for v in kv[1].values()), -len(kv[1]), kv[0]))
    for image, vulns in order:
        critical = sum(v[0] == "CRITICAL" for v in vulns.values())
        packages = sorted({v[1] for v in vulns.values()})
        names = ", ".join(packages[:6]) + (f" and {len(packages) - 6} more" if len(packages) > 6 else "")
        lines.append(f"| `{shown(image)}` | {critical} | {len(vulns) - critical} | {names} |")
    criticals = [(image, sorted((vid, v) for vid, v in vulns.items() if v[0] == "CRITICAL")) for image, vulns in order]
    if any(c for _, c in criticals):
        lines += ["", "Critical, by image:", ""]
        for image, found_here in criticals:
            if found_here:
                listed = ", ".join(f"{vid} ({v[1]} → {v[3]})" for vid, v in found_here[:5])
                more = f", and {len(found_here) - 5} more" if len(found_here) > 5 else ""
                lines.append(f"- `{shown(image)}`: {listed}{more}")
    if notes:
        lines += ["", "Base images, which are not what runs:", "", *notes]
    if failed:
        lines += ["", "Not scanned (Trivy failed; see the workflow log): " + ", ".join(f"`{i}`" for i in failed)]
    keys = " ".join(sorted({key(image, vid) for image, vulns in hit.items() for vid in vulns}))
    text = "\n".join(lines)
    return text[:LIMIT - len(keys) - 40] + f"\n\n<!-- findings v2 {keys} -->\n"


def plan(found, failed, previous, date, notes=()):
    """What to do with the issue: (action, body, comment). action is "open", "update", "close" or
    None; previous is the open issue's text, or None when there's none."""
    hit = {image: vulns for image, vulns in found.items() if vulns}
    if not hit and not failed:
        return ("close", None, f"The scan of {date} found nothing to fix.") if previous is not None else (None, None, None)
    text = body(found, failed, date, notes)
    if previous is None:
        return "open", text, None
    m = IDS.search(previous)
    before = set(m.group(1).split()) if m else None
    if before is None:  # an older report without fingerprints: nothing to compare with
        return "update", text, None
    new = sorted((image, vid) for image, vulns in hit.items() for vid in vulns if key(image, vid) not in before)
    comment = None
    if new:
        comment = f"New since the last scan ({len(new)}):\n" + "\n".join(
            f"- `{shown(image)}`: {vid} ({found[image][vid][0].lower()}, {found[image][vid][1]})" for image, vid in new[:30])
        if len(new) > 30:
            comment += f"\n- and {len(new) - 30} more"
    return "update", text, comment


def gh(*args):
    return subprocess.run(["gh", *args], capture_output=True, text=True, check=True).stdout


def main():
    if sys.argv[1:] == ["images"]:
        # Every module's services: .env.example turns none on, and without the profiles only the
        # ones every server runs would be listed.
        config = json.loads(subprocess.run(["docker", "compose", "--env-file", ".env.example", "--profile", "*", "config",
                                            "--format", "json"], cwd=ROOT, capture_output=True, text=True, check=True).stdout)
        print("\n".join(images(config, [p.read_text() for p in sorted(ROOT.glob("services/*/Dockerfile"))])))
        return
    if len(sys.argv) != 3 or sys.argv[1] != "issue":
        sys.exit(__doc__.split("\n\n")[1])
    reports = Path(sys.argv[2])
    scanned = [json.loads(p.read_text()) for p in sorted(reports.glob("*.json"))]
    found = findings(scanned)
    said = notes({p.parent.name: p.read_text() for p in ROOT.glob("services/*/Dockerfile")}, found, system(scanned))
    failed = (reports / "failed.txt").read_text().split() if (reports / "failed.txt").exists() else []
    date = subprocess.run(["date", "-u", "+%Y-%m-%d"], capture_output=True, text=True).stdout.strip()
    gh("label", "create", LABEL, "--color", "B60205", "--description", "Weekly Trivy scan", "--force")
    issues = json.loads(gh("issue", "list", "--label", LABEL, "--state", "open", "--json", "number,body"))
    previous = issues[0] if issues else None
    action, text, comment = plan(found, failed, previous["body"] if previous else None, date, said)
    if action == "open":
        gh("issue", "create", "--title", TITLE, "--label", LABEL, "--body", text)
    elif action == "update":
        gh("issue", "edit", str(previous["number"]), "--body", text)
        if comment:
            gh("issue", "comment", str(previous["number"]), "--body", comment)
    elif action == "close":
        gh("issue", "close", str(previous["number"]), "--comment", comment)
    print(f"{sum(len(v) for v in found.values())} findings in {sum(bool(v) for v in found.values())} of "
          f"{len(found)} images, {len(failed)} not scanned: {action or 'nothing to do'}")


if __name__ == "__main__":
    main()
