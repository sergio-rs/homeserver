"""scripts/security-report.py: the images the weekly scan covers, and the issue that reports it."""
import json
import runpy
import unittest
from pathlib import Path

script = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/security-report.py"))
images, findings, plan = script["images"], script["findings"], script["plan"]
system, notes = script["system"], script["notes"]


def report(image, *vulns):
    return {"ArtifactName": image, "Results": [{"Vulnerabilities": [
        {"VulnerabilityID": vid, "Severity": sev, "PkgName": pkg, "InstalledVersion": "1.0", "FixedVersion": fixed}
        for vid, sev, pkg, fixed in vulns]}]}


class ImagesTests(unittest.TestCase):
    def test_pulled_images_and_the_bases_of_built_ones(self):
        config = {"services": {
            "jellyfin": {"image": "jellyfin/jellyfin:12.1"},
            "sonarr": {"image": "lscr.io/linuxserver/sonarr:4.0.20"},
            "jellyfin-again": {"image": "jellyfin/jellyfin:12.1"},
            "backrest": {"image": "homeserver-backrest:1.14.1-pg14", "build": {"context": "services/backrest"}}}}
        dockerfile = ("FROM postgres:14-alpine@sha256:abc AS pgclient\n"
                      "FROM --platform=linux/amd64 ghcr.io/garethgeorge/backrest:v1.14.1\n"
                      "COPY --from=pgclient /usr/local/bin/pg_dump /usr/local/bin/\n"
                      "FROM pgclient\n")
        self.assertEqual(images(config, [dockerfile]), [
            "ghcr.io/garethgeorge/backrest:v1.14.1", "jellyfin/jellyfin:12.1", "lscr.io/linuxserver/sonarr:4.0.20",
            "postgres:14-alpine@sha256:abc"])


class BaseImageTests(unittest.TestCase):
    """A base image isn't what runs: the issue says what a rebuild fixes, and what is only a build stage."""
    DOCKERFILE = ("FROM postgres:14-alpine AS pgclient\n"
                  "FROM ghcr.io/garethgeorge/backrest:v1.14.1\n"
                  "COPY --from=pgclient /usr/local/bin/pg_dump /usr/local/bin/\n"
                  "# take their fixes at each build\n"
                  "RUN apk upgrade --no-cache && apk add --no-cache libldap\n")

    def scan(self):
        base = {"ArtifactName": "ghcr.io/garethgeorge/backrest:v1.14.1", "Results": [
            {"Class": "os-pkgs", "Vulnerabilities": [
                {"VulnerabilityID": "CVE-1", "Severity": "CRITICAL", "PkgName": "openssh", "FixedVersion": "10.1"},
                {"VulnerabilityID": "CVE-2", "Severity": "HIGH", "PkgName": "musl", "FixedVersion": "1.2.6"},
                {"VulnerabilityID": "CVE-3", "Severity": "LOW", "PkgName": "zlib", "FixedVersion": "1.4"}]},
            {"Class": "lang-pkgs", "Vulnerabilities": [
                {"VulnerabilityID": "CVE-4", "Severity": "HIGH", "PkgName": "stdlib", "FixedVersion": "1.26.2"}]}]}
        return [base, report("postgres:14-alpine", ("CVE-5", "CRITICAL", "gosu", "1.19")), report("alpine:3.24")]

    def test_what_a_rebuild_fixes_and_what_is_only_a_build_stage(self):
        scanned = self.scan()
        said = notes({"backrest": self.DOCKERFILE, "agent-egress": "FROM alpine:3.24\nRUN apk add --no-cache tinyproxy\n"},
                     findings(scanned), system(scanned))
        self.assertEqual(len(said), 2)
        self.assertIn("`postgres:14-alpine` is only a build stage of `backrest`", said[0])
        self.assertIn("`ghcr.io/garethgeorge/backrest:v1.14.1` is the base of `backrest`", said[1])
        self.assertIn("2 of its 3 findings are in those", said[1])  # not the LOW one, not the app's own
        self.assertIn("docker compose build --no-cache backrest", said[1])
        text = plan(findings(scanned), [], None, "2026-11-28", said)[1]
        self.assertIn("Base images, which are not what runs:\n\n- `postgres:14-alpine` is only a build stage", text)

    def test_a_base_whose_build_upgrades_nothing_gets_no_note(self):
        dockerfile = self.DOCKERFILE.replace("apk upgrade --no-cache && ", "").replace("their fixes", "apk upgrade")
        scanned = self.scan()
        said = notes({"backrest": dockerfile}, findings(scanned), system(scanned))
        self.assertEqual(len(said), 1)
        self.assertIn("only a build stage", said[0])


class PlanTests(unittest.TestCase):
    def found(self, *reports):
        return findings(list(reports))

    def test_only_high_and_critical_with_a_fix_count(self):
        found = self.found(report("ntfy:2", ("CVE-1", "HIGH", "libssl3", "3.5.8"), ("CVE-2", "MEDIUM", "zlib", "1.3"),
                                  ("CVE-3", "CRITICAL", "openssl", "")))
        self.assertEqual(found, {"ntfy:2": {"CVE-1": ("HIGH", "libssl3", "1.0", "3.5.8")}})

    def test_first_findings_open_the_issue_with_every_critical_listed(self):
        found = self.found(report("sonarr:4", ("CVE-9", "CRITICAL", "ImageSharp", "4.1.2"), ("CVE-1", "HIGH", "brotli", "1.2.1")),
                           report("ntfy:2"))
        action, text, comment = plan(found, [], None, "2026-10-26")
        self.assertEqual((action, comment), ("open", None))
        self.assertIn("| `sonarr:4` | 1 | 1 | ImageSharp, brotli |", text)
        self.assertIn("- `sonarr:4`: CVE-9 (ImageSharp → 4.1.2)", text)
        self.assertNotIn("ntfy", text)  # clean images aren't listed

    def test_next_week_comments_only_what_is_new(self):
        week1 = self.found(report("sonarr:4", ("CVE-1", "HIGH", "brotli", "1.2.1")))
        _, text, _ = plan(week1, [], None, "2026-10-26")
        week2 = self.found(report("sonarr:4", ("CVE-1", "HIGH", "brotli", "1.2.1"), ("CVE-2", "HIGH", "curl", "8.1")))
        action, _, comment = plan(week2, [], text, "2026-11-02")
        self.assertEqual(action, "update")
        self.assertEqual(comment, "New since the last scan (1):\n- `sonarr:4`: CVE-2 (high, curl)")
        self.assertIsNone(plan(week1, [], text, "2026-11-02")[2])  # same findings: the text is updated, no noise

    def test_a_clean_scan_closes_the_issue_and_a_failed_one_does_not(self):
        clean = self.found(report("sonarr:4"))
        self.assertEqual(plan(clean, [], "old text", "2026-11-09")[0], "close")
        self.assertEqual(plan(clean, [], None, "2026-11-09"), (None, None, None))
        action, text, _ = plan(clean, ["immich-server:3"], None, "2026-11-09")
        self.assertEqual(action, "open")
        self.assertIn("Not scanned (Trivy failed; see the workflow log): `immich-server:3`", text)

    def test_a_new_version_of_an_image_brings_no_old_findings_back_as_new(self):
        week1 = self.found(report("lscr.io/linuxserver/sonarr:4.0.20", ("CVE-1", "HIGH", "brotli", "1.2.1")))
        _, text, _ = plan(week1, [], None, "2026-10-26")
        week2 = self.found(report("lscr.io/linuxserver/sonarr:4.0.21", ("CVE-1", "HIGH", "brotli", "1.2.1")))
        self.assertEqual(plan(week2, [], text, "2026-11-02")[:1], ("update",))
        self.assertIsNone(plan(week2, [], text, "2026-11-02")[2])

    def test_thousands_of_findings_stay_under_githubs_limit(self):
        many = [report(f"ghcr.io/example/image-{i}@sha256:{'ab' * 32}",
                       *[(f"CVE-2026-{i:02d}{n:04d}", "CRITICAL" if n % 3 == 0 else "HIGH", f"package-{n % 40}", "9.9")
                         for n in range(150)]) for i in range(20)]
        text = plan(findings(many), [], None, "2026-10-26")[1]
        self.assertLess(len(text), 60000)
        self.assertIn("`ghcr.io/example/image-0@sha256:abababababab…` | 50 | 100 |", text)
        self.assertEqual(len(script["IDS"].search(text).group(1).split()), 3000)  # every finding still counted


if __name__ == "__main__":
    unittest.main()
