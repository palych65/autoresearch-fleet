"""The goals ledger (units remaining, plateau) and the research ledger (confidence, duplicates, saturation)."""
import os
import unittest

from helpers import FleetCase

from arfleet import ledger, research


class Units(unittest.TestCase):
    def test_units_remaining(self):
        self.assertEqual(ledger.units_remaining("higher", 80, 95), 15)
        self.assertEqual(ledger.units_remaining("higher", 97, 95), 0)
        self.assertEqual(ledger.units_remaining("lower", 1.2, 1.0), 0.2)

    def test_plateau(self):
        self.assertFalse(ledger.plateau([10, 8, 6, 4, 2], 5), "steady progress")
        self.assertTrue(ledger.plateau([10, 10, 10, 10, 10], 5), "flat")
        self.assertTrue(ledger.plateau([10, 8, 12, 9, 10], 5), "an oscillation that nets zero")
        self.assertFalse(ledger.plateau([10, None, None, 9, 8, 7], 5), "unknown readings are skipped, not counted")
        self.assertFalse(ledger.plateau([10, 10], 5), "too few readings")
        self.assertFalse(ledger.plateau([0, 0, 0, 0, 0], 5), "a met goal is not a plateau")


class Goals(FleetCase):
    def test_goals_on_configured_metrics_only(self):
        code, _, err = self.cli("goals", "add", "--title", "Faster", "--metric", "speed", "--target", "1",
                                "--deadline", "2027-01-31", "--why", "x", "--by", "orchestrator", agent="orchestrator")
        self.assertNotEqual(code, 0)
        self.assertIn("metrics", err)
        g = self.j("goals", "add", "--title", "Parse what people write", "--metric", "accuracy", "--target", "95",
                   "--deadline", "2027-01-31", "--why", "fewer errors for users", "--by", "orchestrator",
                   agent="orchestrator")
        self.assertEqual(g["status"], "active")

    def test_measure_plateau_and_met(self):
        self.set_config(goals={"plateau_window": 3, "measure_every_hours": 0})
        gid = self.j("goals", "add", "--title", "Accuracy", "--metric", "accuracy", "--target", "95", "--deadline",
                     "2027-01-31", "--why", "x", "--by", "orchestrator", agent="orchestrator")["goal"]
        for _ in range(3):
            res = ledger.measure_due(self.f)
        self.assertAlmostEqual(ledger.load(self.f)["goals"][0]["readings"][-1]["units_remaining"], 95 - 26.7, places=1)
        self.assertTrue(res[0]["plateau"], "three flat readings")
        g = ledger.record(self.f, gid, 0.0, "accuracy = 96.0")
        self.assertEqual(g["status"], "met")
        # an agent can't close an unmet goal or lower a target; the human can drop one
        gid2 = self.j("goals", "add", "--title", "Docs", "--metric", "doc_coverage", "--target", "100", "--deadline",
                      "2027-01-31", "--why", "x", "--by", "orchestrator", agent="orchestrator")["goal"]
        code, _, _ = self.cli("goals", "close", gid2, "--reason", "too hard", "--by", "orchestrator", agent="orchestrator")
        self.assertNotEqual(code, 0)

    def test_power_to_set_goals(self):
        self.set_config(orchestrator_powers={"set_goals": False})
        code, _, err = self.cli("goals", "add", "--title", "A", "--metric", "accuracy", "--target", "95", "--deadline",
                                "2027-01-31", "--why", "x", "--by", "orchestrator", agent="orchestrator")
        self.assertNotEqual(code, 0)


class Research(FleetCase):
    def add(self, problem, mechanism, *sources, run="r1"):
        os.environ["ARFLEET_RUN"] = run
        args = ["research", "add", "--mode", "market", "--category", "competitor-gap", "--problem", problem,
                "--mechanism", mechanism, "--by", "researcher"]
        for s in sources:
            args += ["--source", s]
        return self.j(*args, agent="researcher")

    def test_confidence_duplicates_and_extensions(self):
        a = self.add("Users cannot parse compound lengths", "Split on unit words", "https://a.example.org/x")
        self.assertEqual((a["classification"], a["confidence"]), ("new", "LOW"))
        d = self.add("users cannot parse compound lengths", "split on unit words", "https://b.example.org/y",
                     "https://c.example.org/z")
        self.assertEqual(d["classification"], "duplicate")
        self.assertEqual(d["confidence"], "HIGH", "three independent hosts")
        e = self.add("Users cannot parse compound lengths", "A grammar for lengths", "10.1000/xyz123")
        self.assertEqual(e["classification"], "extension")

    def test_problem_is_short_and_sources_are_real(self):
        code, _, err = self.cli("research", "add", "--mode", "market", "--category", "risk", "--problem",
                                " ".join(["word"] * 13), "--mechanism", "m", "--source", "https://x.org", "--by",
                                "researcher", agent="researcher")
        self.assertNotEqual(code, 0)
        code, _, err = self.cli("research", "add", "--mode", "market", "--category", "risk", "--problem", "short",
                                "--mechanism", "m", "--source", "a blog I read", "--by", "researcher", agent="researcher")
        self.assertNotEqual(code, 0)

    def test_saturation(self):
        self.set_config(research={"saturation_window": 2, "saturation_min_new": 2})
        self.add("Problem one here", "m1", "https://a.example.org", run="r1")
        research.record_run(self.f, "r1", "market")
        self.assertFalse(research.saturated(self.f, "market"))
        research.record_run(self.f, "r2", "market")             # a run that found nothing new
        self.assertTrue(research.saturated(self.f, "market"))
        research.reset_saturation(self.f, "market")
        self.assertFalse(research.saturated(self.f, "market"))

    def test_profiles_and_matrix(self):
        pdir = research.profiles_dir(self.f)
        pdir.mkdir(parents=True, exist_ok=True)
        import json
        (pdir / "us.json").write_text(json.dumps({"name": "quantities", "url": "https://example.org", "kind": "self",
                                                  "checked": "2026-12-01", "capabilities": {"imperial units": "no"},
                                                  "evidence": {}}))
        (pdir / "other.json").write_text(json.dumps({"name": "Other lib", "url": "https://example.com", "kind": "open-source",
                                                     "checked": "2026-12-01", "capabilities": {"imperial units": "yes"},
                                                     "evidence": {"imperial units": "https://example.com/docs"}}))
        (pdir / "bad.json").write_text(json.dumps({"name": "Claims", "url": "https://example.net", "kind": "commercial",
                                                   "checked": "2026-12-01", "capabilities": {"magic": "yes"}, "evidence": {}}))
        code, _, err = self.cli("research", "profile-check", "work/research/market/profiles/bad.json", agent="researcher")
        self.assertNotEqual(code, 0)
        self.assertIn("no public URL", err)
        m = self.j("research", "matrix", agent="researcher")
        self.assertEqual(m["profiles"], 2, "a profile without evidence is left out")
        text = (self.f.work / "research" / "market" / "MATRIX.md").read_text()
        self.assertIn("imperial units: offered by Other lib; not by us", text)


if __name__ == "__main__":
    unittest.main()
