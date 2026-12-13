"""Test helpers: a throwaway fleet built from the example pack, with its private home in a temporary folder."""
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from arfleet import cli  # noqa: E402
from arfleet.config import Fleet  # noqa: E402

FAKE = str(REPO / "tests" / "fake_claude.py")


class FleetCase(unittest.TestCase):
    """setUp builds a fresh example fleet (target repo, public cases, holdout) in a temp folder."""
    example = "quantities"
    overrides: dict = {}

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="arfleet-test-")).resolve()
        self.env = dict(os.environ)
        for k in ("ARFLEET_AGENT", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ARFLEET_NOW", "ARFLEET_ROOT"):
            os.environ.pop(k, None)
        os.environ["ARFLEET_HOME"] = str(self.tmp / "home")
        os.environ["ARFLEET_CLAUDE_BIN"] = FAKE
        os.environ["ARFLEET_QUIET"] = "1"
        os.chmod(FAKE, 0o755)
        self.root = self.tmp / "fleet"
        self.cli("init", str(self.root), "--example", self.example)
        cfg = json.loads((self.root / "fleet.json").read_text())
        cfg["fleet"]["max_account_utilization"] = 1.0           # no usage probe unless a test asks for one
        self._merge(cfg, self.overrides)
        (self.root / "fleet.json").write_text(json.dumps(cfg, indent=2))
        os.environ["ARFLEET_ROOT"] = str(self.root)
        self.f = Fleet(self.root)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.env)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _merge(self, base, over):
        for k, v in (over or {}).items():
            if isinstance(v, dict) and isinstance(base.get(k), dict):
                self._merge(base[k], v)
            else:
                base[k] = v

    def set_config(self, **sections):
        cfg = json.loads((self.root / "fleet.json").read_text())
        self._merge(cfg, sections)
        (self.root / "fleet.json").write_text(json.dumps(cfg, indent=2))
        self.f = Fleet(self.root)

    def cli(self, *args, agent=None, expect_exit=None):
        """Run the CLI in-process; returns (exit code, stdout, stderr)."""
        old = os.environ.get("ARFLEET_AGENT")
        if agent:
            os.environ["ARFLEET_AGENT"] = agent
        so, se, code = io.StringIO(), io.StringIO(), 0
        try:
            with contextlib.redirect_stdout(so), contextlib.redirect_stderr(se):
                try:
                    cli.main(list(args))
                except SystemExit as e:
                    code = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
        finally:
            if agent:
                if old is None:
                    os.environ.pop("ARFLEET_AGENT", None)
                else:
                    os.environ["ARFLEET_AGENT"] = old
        if expect_exit is not None:
            self.assertEqual(code, expect_exit, f"arfleet {' '.join(args)}\nstdout: {so.getvalue()}\nstderr: {se.getvalue()}")
        return code, so.getvalue(), se.getvalue()

    def j(self, *args, agent=None):
        code, out, err = self.cli(*args, agent=agent)
        self.assertEqual(code, 0, f"arfleet {' '.join(args)} failed: {err}")
        return json.loads(out)

    def idea(self, title="Read imperial units", kind="feature", by="orchestrator"):
        return self.j("items", "idea", "--title", title, "--kind", kind, "--by", by, "--body", "Why: users write feet.",
                      agent=by)["item"]
