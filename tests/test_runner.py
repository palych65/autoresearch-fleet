"""The runner with a fake claude: caps that add up, forced runs, cooldowns, the usage share, the orchestrator's
change detection, the token rules and the command line it builds."""
import datetime as dt
import json
import os
import unittest

from helpers import FleetCase

from arfleet import claude, runner
from arfleet.config import check_caps


class Runner(FleetCase):
    def setUp(self):
        super().setUp()
        os.environ["ARFLEET_NOW"] = "2026-12-14T10:00:00"           # a Monday morning, inside every schedule
        self.log = self.tmp / "fake.log"
        os.environ["FAKE_CLAUDE_LOG"] = str(self.log)
        fake_token = "sk-ant-" + "oat01-" + "test"      # built at run time, so the repository scan stays clean
        (self.f.home / "secrets" / "claude.env").write_text(f"CLAUDE_CODE_OAUTH_TOKEN={fake_token}\n")

    def run_agent(self, agent, *flags):
        lines = []
        code = runner.cycle(self.f, agent, "--force" in flags, "--dry-run" in flags, "--precheck-only" in flags,
                            out=lines.append)
        return code, "\n".join(lines)

    def calls(self):
        return [json.loads(x) for x in self.log.read_text().splitlines()] if self.log.exists() else []

    def test_orchestrator_runs_on_the_human_brief_and_then_idles(self):
        code, out = self.run_agent("orchestrator")
        self.assertEqual(code, runner.WORK, out)
        self.assertIn("note(s) from the human", out)
        call = self.calls()[-1]
        args = call["args"]
        self.assertEqual(args[args.index("--permission-mode") + 1], "dontAsk")
        self.assertIn("--permission-prompts", args)
        self.assertNotIn("--bare", args)
        self.assertNotIn("--max-budget-usd", args)
        self.assertEqual(call["agent"], "orchestrator")
        self.assertTrue(call["token_fd"], "the token goes through a pipe, not the environment")
        self.assertFalse(call["token_env"])
        self.assertTrue(call["config_dir"].startswith(str(self.f.home)))
        # nothing changed since: the next wake costs nothing (and is not "already ran today")
        code, out = self.run_agent("orchestrator")
        self.assertEqual(code, runner.IDLE, out)
        self.assertIn("nothing", out)
        self.assertEqual(len(self.calls()), 1)
        # a new idea is a change: it runs again the same day (lesson: a once-a-day director delayed every decision)
        self.idea("Read unit words")
        code, out = self.run_agent("orchestrator")
        self.assertEqual(code, runner.WORK, out)

    def test_agent_cap_and_forced_runs(self):
        self.set_config(agents={"orchestrator": {"max_runs_per_day": 1}})
        self.run_agent("orchestrator")
        self.idea("Another")
        code, out = self.run_agent("orchestrator")
        self.assertEqual(code, runner.IDLE)
        self.assertIn("its 1 run(s) today", out)
        # a forced run (trust ladder) goes ahead and is not counted against the daily caps
        code, out = self.run_agent("orchestrator", "--force")
        self.assertEqual(code, runner.WORK, out)
        self.assertEqual(runner.runs_today(self.f, "orchestrator"), 1)
        self.assertEqual(runner.rstate(self.f)["forced_runs"]["2026-12-14"], 1)

    def test_usage_limit_starts_a_cooldown_for_that_family_only(self):
        os.environ["FAKE_CLAUDE_MODE"] = "opus-limit"
        code, out = self.run_agent("orchestrator")                      # on Opus in the example
        cd = runner.rstate(self.f)["cooldowns"]
        self.assertEqual(cd["opus"], "2026-12-14T23:00")
        self.assertEqual(runner.runs_today(self.f), 0, "a run stopped by a limit is not counted")
        code, out = self.run_agent("orchestrator")
        self.assertEqual(code, runner.IDLE)
        self.assertIn("cooldown", out)
        self.assertIsNone(runner.cooldown_for(self.f, "engineer"), "the Sonnet engineer carries on")

    def test_usage_share_brake(self):
        self.set_config(fleet={"max_account_utilization": 0.75})
        os.environ["FAKE_CLAUDE_UTIL"] = "0.8"
        code, out = self.run_agent("orchestrator")
        self.assertEqual(code, runner.IDLE)
        self.assertIn("80%", out)

    def test_api_key_in_the_environment_stops_everything(self):
        os.environ["ANTHROPIC_API_KEY"] = "sk-ant-" + "api-should-not-be-here"
        code, out = self.run_agent("orchestrator")
        self.assertEqual(code, runner.PROBLEM)
        self.assertIn("ANTHROPIC_API_KEY", out)
        self.assertEqual(self.calls(), [])

    def test_pinned_cli_version(self):
        self.set_config(claude={"expected_version": "2.1.304"})
        code, out = self.run_agent("orchestrator")
        self.assertEqual(code, runner.PROBLEM)
        self.assertIn("pinned", out)

    def test_dry_run_and_precheck_only_change_nothing(self):
        code, out = self.run_agent("orchestrator", "--dry-run")
        self.assertEqual(code, runner.WORK)
        self.assertIn("This cycle", out)
        code, out = self.run_agent("engineer", "--precheck-only")
        self.assertEqual(code, runner.IDLE)
        self.assertEqual(self.calls(), [])
        self.assertEqual(runner.runs_today(self.f), 0)

    def test_refused_calls_are_reported(self):
        os.environ["FAKE_CLAUDE_MODE"] = "denied"
        self.run_agent("orchestrator")
        r = runner.runs(self.f, "2026-12-14")
        self.assertEqual(r["refused"], 1)
        self.assertIn("git push", r["runs"][0]["refused_calls"][0])


class Pieces(unittest.TestCase):
    def test_caps_must_add_up(self):
        cfg = {"fleet": {"max_runs_per_day": 24}, "agents": {"a": {"enabled": True, "max_runs_per_day": 3},
                                                             "b": {"enabled": True, "max_runs_per_day": 7}}}
        self.assertIn("below the fleet cap", check_caps(cfg)[0])
        cfg["agents"]["b"]["max_runs_per_day"] = 21
        self.assertEqual(check_caps(cfg), [])
        cfg["agents"]["c"] = {"enabled": False, "max_runs_per_day": 50}
        self.assertEqual(check_caps(cfg), [], "disabled agents don't count")

    def test_reset_times(self):
        ref = dt.datetime(2026, 12, 14, 16, 0)
        self.assertEqual(claude.parse_reset("resets 3:45pm", ref), dt.datetime(2026, 12, 15, 15, 45))
        self.assertEqual(claude.parse_reset("resets at 10pm", ref), dt.datetime(2026, 12, 14, 22, 0))
        self.assertEqual(claude.parse_reset("resets Dec 20, 9am", ref), dt.datetime(2026, 12, 20, 9, 0))
        self.assertEqual(claude.parse_reset("no time given", ref), ref + dt.timedelta(hours=1))

    def test_limit_detection(self):
        self.assertEqual(claude.limit_info("You've hit your Sonnet limit", 1, {})["family"], "sonnet")
        self.assertEqual(claude.limit_info("You've hit your session limit", 1, {})["family"], "all")
        self.assertIsNone(claude.limit_info("talked about a usage limit", 0, {"is_error": False}))

    def test_over_share(self):
        r = {"windows": {"five_hour": {"utilization": 0.9, "resetsAt": 4102444800}}}
        self.assertIn("90%", claude.over_share(r, 0.75))
        self.assertIsNone(claude.over_share(r, 0.95))
        past = {"windows": {"five_hour": {"utilization": 0.9, "resetsAt": 1000}}}
        self.assertIsNone(claude.over_share(past, 0.75), "a window that has reset doesn't count")


if __name__ == "__main__":
    unittest.main()
