"""The fences that live in code: the secret scanner, the domains check by path class, config checks, allowlist
checks, the schedule files and the report format."""
import json
import tempfile
import unittest
from pathlib import Path

from helpers import FleetCase

from arfleet import checks, report, scan, schedule
from arfleet.config import check_config, check_settings_file


class Scanner(unittest.TestCase):
    def scan_text(self, text, pii=False, deny=()):
        d = Path(tempfile.mkdtemp())
        (d / "f.md").write_text(text)
        return scan.scan(d, pii=pii, deny_words=deny)

    def test_secrets(self):
        fake = "sk-ant-" + "oat01-" + "A" * 30
        self.assertTrue(self.scan_text(f"token: {fake}"))
        self.assertTrue(self.scan_text("ghp_" + "a" * 36))
        self.assertTrue(self.scan_text("-----BEGIN " + "OPENSSH PRIVATE KEY-----"))
        self.assertTrue(self.scan_text("https://user:" + "supersecret1" + "@host.example.org/repo.git"))
        self.assertFalse(self.scan_text("CLAUDE_CODE_OAUTH_TOKEN=... (put yours in secrets/claude.env)"))

    def test_pii_and_deny_words(self):
        self.assertTrue(self.scan_text("mail someone" + "@" + "realcompany.io", pii=True))
        self.assertFalse(self.scan_text("mail you@example.com", pii=True))
        self.assertTrue(self.scan_text("cd /Us" + "ers/alice/work", pii=True))
        self.assertTrue(self.scan_text("call +44 " + "20 7946 0000", pii=True))
        self.assertFalse(self.scan_text("resetsAt 4102444800", pii=True))
        self.assertFalse(self.scan_text("cd /Users/you/work", pii=True))
        self.assertTrue(self.scan_text("ran on bigbox-01 overnight", deny=["bigbox-01"]))
        self.assertFalse(self.scan_text("ran on a big box", deny=["bigbox-01"]))


class Domains(unittest.TestCase):
    """Lesson: documentation links once counted as runtime calls. Files are classed by path."""

    def verdict(self, files, new_domains=(), doc_links=()):
        classes = {fn: ("DOC" if fn.endswith(".md") else "RUNTIME") for fn in files}
        return checks.domain_verdict(classes, files, {"github.com"}, new_domains, doc_links)

    def test_doc_link_in_docs_passes_when_listed(self):
        v = self.verdict({"docs/METHOD.md": "see https://data.example.org/table"}, doc_links=["data.example.org"])
        self.assertTrue(v["ok"], v)

    def test_undeclared_host_fails(self):
        v = self.verdict({"docs/METHOD.md": "see https://data.example.org/table"})
        self.assertFalse(v["ok"])

    def test_runtime_call_needs_new_domains(self):
        v = self.verdict({"src/fetch.py": "URL = 'https://api.example.org/v1'"}, doc_links=["api.example.org"])
        self.assertFalse(v["ok"])
        self.assertIn("runtime", v["detail"])
        v = self.verdict({"src/fetch.py": "URL = 'https://api.example.org/v1'"}, new_domains=["api.example.org"])
        self.assertTrue(v["ok"])

    def test_known_hosts_and_subdomains(self):
        v = self.verdict({"src/a.py": "https://api.github.com/repos"})
        self.assertTrue(v["ok"])


class Config(FleetCase):
    def test_reviewer_must_be_another_family(self):
        self.set_config(agents={"reviewer": {"enabled": True, "model": "claude-sonnet-5-5"}})
        errors = check_config(self.f)["errors"]
        self.assertTrue(any("another model family" in e for e in errors), errors)

    def test_never_powers(self):
        self.set_config(orchestrator_powers={"deploy": True})
        self.assertTrue(any("never" in e for e in check_config(self.f)["errors"]))

    def test_settings_file_checks(self):
        p = self.tmp / "s.json"
        p.write_text(json.dumps({"apiKeyHelper": "x", "permissions": {"defaultMode": "default",
                                                                       "allow": ["Bash(*)", "Write(./work/**)"]}}))
        probs = " ".join(check_settings_file(p))
        for needle in ("apiKeyHelper", "dontAsk", "any command", "twin"):
            self.assertIn(needle, probs)


class Schedule(FleetCase):
    def test_launchd_and_staggered_minutes(self):
        files = schedule.render(self.f, "launchd")
        plists = [k for k in files if k.endswith(".plist")]
        self.assertEqual(len(plists), 3, "the tick and the two enabled agents")
        text = "".join(files.values())
        self.assertIn("<key>RunAtLoad</key><false/>", text)
        self.assertIn("unset ANTHROPIC_API_KEY ANTHROPIC_AUTH_TOKEN", text)
        mins = [j["minutes"] for j in schedule.jobs(self.f)]
        self.assertNotEqual(mins[1][0], mins[2][0], "agents wake at different minutes")

    def test_systemd_and_cron(self):
        self.assertTrue(any(k.endswith(".timer") for k in schedule.render(self.f, "systemd")))
        self.assertIn("arfleet", "".join(schedule.render(self.f, "cron").values()))


class Reports(unittest.TestCase):
    def test_exactly_three_sections(self):
        ok = "# Report\n\n## Researched\n- x\n\n## Built\n- y\n\n## Issues\n- none\n"
        self.assertIsNone(report.check_report(ok))
        self.assertIsNotNone(report.check_report(ok + "\n## Recommendations\n- buy things\n"))
        self.assertIsNotNone(report.check_report(ok.replace("Built", "Shipped")))


if __name__ == "__main__":
    unittest.main()
