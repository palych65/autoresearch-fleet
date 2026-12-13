"""The shipped agent templates: every command in an agent's instructions is a real sub-command, allowed by that agent's
allowlist and not denied; the allowlists never allow what no agent may run; placeholders are filled; house style."""
import json
import re
import unittest

from helpers import FleetCase

from arfleet import lint
from arfleet.config import ROLES, check_settings_file
from arfleet.util import EM_DASH

NEVER = ("arfleet human", "arfleet run", "arfleet tick", "arfleet init", "arfleet schedule", "arfleet repo setup",
         "arfleet repo land", "arfleet goals measure", "arfleet research scan", "git", "gh", "curl", "pip", "npm",
         "python3", "sudo", "claude")
NOT_FOR = {
    "engineer": ("arfleet items verdict", "arfleet items approve", "arfleet items triage", "arfleet bench case-show",
                 "arfleet bench case-add", "arfleet goals add", "arfleet bench case-review"),
    "spec-writer": ("arfleet bench case-show", "arfleet items verdict", "arfleet repo commit", "arfleet exp try"),
    "reviewer": ("arfleet repo commit", "arfleet exp try", "arfleet items submit-build", "arfleet items triage",
                 "arfleet items approve"),
    "validator": ("arfleet repo commit", "arfleet exp try", "arfleet items verdict", "arfleet items approve"),
    "researcher": ("arfleet repo commit", "arfleet exp try", "arfleet items verdict", "arfleet items triage"),
    "reporter": ("arfleet repo commit", "arfleet items triage", "arfleet items approve", "arfleet exp try"),
    "orchestrator": ("arfleet repo commit", "arfleet exp try", "arfleet items verdict", "arfleet items submit-build"),
}


class Templates(FleetCase):
    overrides = {"agents": {r: {"enabled": True} for r in ROLES}, "fleet": {"max_runs_per_day": 43}}

    def perms(self, a):
        return json.loads((self.f.agents_dir / a / "claude-settings.json").read_text())["permissions"]

    def test_every_agent_has_its_files(self):
        for a in self.f.agents():
            for fn in ("INSTRUCTIONS.md", "prompt.md", "claude-settings.json"):
                self.assertTrue((self.f.agents_dir / a / fn).exists(), f"{a}/{fn}")
        for fn in ("COMMON.md", "SPEC-TEMPLATE.md", "RUBRIC.md"):
            self.assertTrue((self.f.agents_dir / fn).exists(), fn)

    def test_placeholders_filled_and_house_style(self):
        for p in self.f.agents_dir.rglob("*"):
            if p.is_file():
                t = p.read_text()
                self.assertNotIn("{{", t, f"{p} has an unfilled placeholder")
                self.assertNotIn(EM_DASH, t, f"{p} has an em dash")

    def test_settings_pass_the_static_checks(self):
        for a in self.f.agents():
            self.assertEqual(check_settings_file(self.f.agents_dir / a / "claude-settings.json"), [], a)
            self.assertIn(f"Read(/{self.f.home}/**)", self.perms(a)["deny"],
                          f"{a} must deny reading the private home (an absolute path is written //path)")

    def test_commands_match_allowlists(self):
        for a in self.f.agents():
            self.assertTrue(lint.instructed((self.f.agents_dir / a / "INSTRUCTIONS.md").read_text()), a)
        self.assertEqual(lint.check_commands(self.f, self.f.agents()), [])

    def test_never_allowed(self):
        for a in self.f.agents():
            d = self.perms(a)
            allow = lint.bash_rules(d.get("allow"))
            for c in NEVER + NOT_FOR.get(self.f.role(a), ()):
                self.assertFalse(any(lint.matches(r, c + " x") or lint.matches(r, c) for r in allow), f"{a} may run {c}")
            for r in d.get("deny", []):
                self.assertFalse(re.fullmatch(r"Bash\(\*.+", r), f"{a}: {r} denies by substring; deny by prefix")

    def test_human_and_runner_commands_are_denied(self):
        for a in self.f.agents():
            deny = lint.bash_rules(self.perms(a).get("deny"))
            for c in ("arfleet human i001-x approve", "arfleet run engineer", "git push"):
                self.assertTrue(any(lint.matches(r, c) for r in deny), f"{a} does not deny `{c}`")


class Lint(unittest.TestCase):
    def test_probe_and_match(self):
        self.assertEqual(lint.probe("arfleet items verdict <id> APPROVE|CHANGES --file <f>"),
                         "arfleet items verdict x APPROVE|CHANGES")
        self.assertEqual(lint.probe("arfleet items list [--stage S]"), "arfleet items list")
        self.assertTrue(lint.matches(("arfleet items list", True), "arfleet items list --help"))
        self.assertFalse(lint.matches(("arfleet items list", True), "arfleet items listing"))
        self.assertFalse(lint.matches(("arfleet items list", False), "arfleet items list x"))


if __name__ == "__main__":
    unittest.main()
