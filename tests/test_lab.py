"""The research lab: questions, paper cards that end in something testable, the hypothesis ledger, and labs that
measure a paper's method in a throwaway copy against main before anyone builds it."""
import json
import os
import unittest

from helpers import FleetCase
from test_experiment import GOOD

from arfleet import items as I, lab, runner

CARD = """# Units in measurement text: a corpus study

Source: https://doi.org/10.1000/example.123 (open access)

## Summary
Most written lengths in news text use abbreviations without a space, and a third use imperial units.

## Testable idea
Change quantities/length.py to accept a unit written straight after the number and the common imperial
abbreviations; expect the public accuracy to rise on the format and imperial groups.

## Published values
- "8km" is 8000 m (table 2)
"""
REPORT = """# L001 report

## Hypothesis
Accepting imperial abbreviations raises accuracy on the imperial group without hurting the metric cases.

## Prototype
quantities/length.py: added mm, ft, in, mi, yd and nmi to the units table, one change in one run.

## Results
The public benchmark rose from 26.7% to 60% of cases passing; no case got worse. All twelve samples gave the same
values as main where main gave one, so nothing the target already did changed.

## Verdict
Supported by the benchmark: the imperial and small-unit cases now pass on the lab copy and fail on main.

## Next
File it as an idea; the spec should add unit words and separators as separate changes.
"""


class Lab(FleetCase):
    def setUp(self):
        super().setUp()
        self.card = self.f.work / "research" / "literature" / "units-corpus.md"
        self.card.parent.mkdir(parents=True, exist_ok=True)
        self.card.write_text(CARD)

    def hyp(self):
        return self.j("lab", "hyp-add", "--claim", "Imperial abbreviations raise accuracy",
                      "--change", "add ft, in, mi, yd to the units table", "--expect", "imperial cases pass",
                      "--evidence", "work/research/literature/units-corpus.md", "--by", "researcher",
                      agent="researcher")["hypothesis"]

    def new_lab(self, hid):
        return self.j("lab", "new", hid, "--slug", "imperial", "--file", "quantities/length.py", "--by", "spec-writer",
                      agent="spec-writer")["lab"]

    def test_cards_end_in_something_testable(self):
        self.j("research", "card-check", "work/research/literature/units-corpus.md", agent="researcher")
        bad = self.card.with_name("bad.md")
        bad.write_text("# A paper\n\nhttps://doi.org/10.1000/x\n\n## Summary\nInteresting.\n")
        code, _, err = self.cli("research", "done", "10.1000/x", "--card", "work/research/literature/bad.md",
                                agent="researcher")
        self.assertNotEqual(code, 0)
        self.assertIn("Testable idea", err)

    def test_published_values_become_case_leads(self):
        self.j("research", "case-lead", "--from", "work/research/literature/units-corpus.md", "--text",
               '"8km" is 8000 m (table 2)', "--by", "researcher", agent="researcher")
        q = (self.f.work / "validation" / "CASE-QUEUE.md").read_text()
        self.assertIn('- [ ] "8km" is 8000 m (table 2)', q)

    def test_hypotheses_need_evidence_in_the_research_area(self):
        code, _, err = self.cli("lab", "hyp-add", "--claim", "x y", "--change", "c", "--expect", "e", "--evidence",
                                "fleet.json", "--by", "researcher", agent="researcher")
        self.assertNotEqual(code, 0)
        self.assertEqual(self.hyp(), "h001")
        self.assertEqual(lab.hyps(self.f)[0]["status"], "open")

    def test_a_lab_copies_only_allowed_files(self):
        hid = self.hyp()
        code, _, err = self.cli("lab", "new", hid, "--slug", "x", "--file", "bench/accuracy.py", "--by", "spec-writer",
                                agent="spec-writer")
        self.assertNotEqual(code, 0)
        L = self.new_lab(hid)
        self.assertTrue((self.f.work / "research" / "lab" / L / "files" / "quantities" / "length.py").exists())
        self.assertEqual(lab.hyps(self.f)[0]["status"], "lab")

    def test_unchanged_copy_shows_no_effect_and_cannot_be_supported(self):
        L = self.new_lab(self.hyp())
        r = self.j("lab", "run", L, "--description", "the copy as it is", agent="spec-writer")
        self.assertEqual(r["bench"]["main_pass_pct"], r["bench"]["lab_pass_pct"])
        self.assertEqual((r["bench"]["better"], r["bench"]["worse"], r["samples"]["moved"]), ([], [], 0))
        run = json.loads((self.f.work / "research" / "lab" / L / "runs" / "run-01.json").read_text())
        self.assertFalse(any(row["case"].startswith("h0") for row in run["bench"]["rows"]), "public cases only")
        code, _, err = self.cli("lab", "close", L, "--verdict", "supported", "--by", "spec-writer", agent="spec-writer")
        self.assertNotEqual(code, 0)
        self.assertIn("REPORT.md", err, "closing needs a report first")
        (self.f.work / "research" / "lab" / L / "REPORT.md").write_text(REPORT)
        code, _, err = self.cli("lab", "close", L, "--verdict", "supported", "--by", "spec-writer", agent="spec-writer")
        self.assertNotEqual(code, 0)
        self.assertIn("nothing measured", err)
        self.j("lab", "close", L, "--verdict", "inconclusive", "--by", "spec-writer", agent="spec-writer")
        self.assertEqual(lab.hyps(self.f)[0]["status"], "inconclusive")

    def test_a_measured_change_is_supported_and_becomes_an_idea(self):
        L = self.new_lab(self.hyp())
        d = self.f.work / "research" / "lab" / L
        (d / "files" / "quantities" / "length.py").write_text(GOOD)
        (d / "POINTS.json").write_text(json.dumps([{"name": "10 ft", "input": {"text": "10 ft"}, "output": "metres",
                                                     "paper": 3.048, "tolerance_pct": 1, "source": "table 2"}]))
        r = self.j("lab", "run", L, "--description", "imperial units", "--guard", agent="spec-writer")
        self.assertGreater(r["bench"]["lab_pass_pct"], r["bench"]["main_pass_pct"])
        self.assertEqual(r["bench"]["worse"], [])
        self.assertTrue(r["points"][0]["lab_matches"] and not r["points"][0]["main_matches"])
        self.assertTrue(r["guard"]["ok"])
        self.assertIn("Run 1", (d / "RESULTS.md").read_text())
        self.assertEqual(len((d / "results.tsv").read_text().splitlines()), 2)
        (d / "REPORT.md").write_text(REPORT)
        out = self.j("lab", "close", L, "--verdict", "supported", "--by", "spec-writer", agent="spec-writer")
        st = I.load_item(self.f, out["idea"])
        self.assertEqual(st["stage"], "IDEA")
        self.assertEqual(st["evidence"]["lab"], L)
        self.assertEqual(lab.hyps(self.f)[0]["status"], "idea")
        self.assertNotIn('"ft"', (self.f.target / "quantities" / "length.py").read_text(), "the lab never touches main")

    def test_a_big_change_with_nothing_measured_is_inconclusive(self):
        res = {"bench": {"better": [], "worse": []}, "points": [], "samples": {"median_change_pct": 14.0}}
        why = lab.measured_support(res)
        self.assertIn("inconclusive", why)
        res["bench"]["better"] = ["p08-feet"]
        self.assertIsNone(lab.measured_support(res))
        res["bench"]["worse"] = ["p01-metres"]
        self.assertIn("worse", lab.measured_support(res))


class Prechecks(FleetCase):
    overrides = {"agents": {"researcher": {"enabled": True}, "spec-writer": {"enabled": True}},
                 "fleet": {"max_runs_per_day": 30}}

    def test_spec_writer_runs_the_lab_when_no_spec_waits(self):
        code, reason, _ = runner.pre_spec_writer(self.f, "spec-writer", False, None, {})
        self.assertEqual(code, runner.IDLE)
        card = self.f.work / "research" / "literature" / "c.md"
        card.parent.mkdir(parents=True, exist_ok=True)
        card.write_text(CARD)
        self.j("lab", "hyp-add", "--claim", "A claim here", "--change", "c", "--expect", "e", "--evidence",
               "work/research/literature/c.md", "--by", "researcher", agent="researcher")
        code, reason, ctx = runner.pre_spec_writer(self.f, "spec-writer", False, None, {})
        self.assertEqual((code, ctx["mode"]), (runner.WORK, "lab"))
        st, _ = I.new_item(self.f, "Needs a spec", "feature", "b", "orchestrator", stage="SPEC")
        code, reason, ctx = runner.pre_spec_writer(self.f, "spec-writer", False, None, {})
        self.assertEqual(ctx["mode"], "spec", "a waiting spec comes before the lab")

    def test_researcher_takes_turns_between_competitors_and_questions(self):
        os.environ["ARFLEET_NOW"] = "2026-12-15T10:00:00"               # a Tuesday, not a scan day
        code, reason, ctx = runner.pre_researcher(self.f, "researcher", False, None, {})
        self.assertEqual((code, ctx["mode"]), (runner.WORK, "question"))
        self.assertEqual(ctx["papers_since"], "2023-12-15")
        with runner.State(self.f) as d:
            d.setdefault("agents", {}).setdefault("researcher", {}).update(
                {"last_alt": "question", "last_alt_at": "2026-12-15T09:00:00"})
        code, reason, _ = runner.pre_researcher(self.f, "researcher", False, None, {})
        self.assertEqual(code, runner.IDLE, "at most one turn every between_hours")
        q = self.f.work / "research" / "market" / "QUEUE.md"
        q.parent.mkdir(parents=True, exist_ok=True)
        q.write_text("- [ ] Another unit library\n")
        os.environ["ARFLEET_NOW"] = "2026-12-15T13:00:00"
        code, reason, ctx = runner.pre_researcher(self.f, "researcher", False, None, {})
        self.assertEqual(ctx["mode"], "market", "after a question, the competitors' turn")

    def test_orchestrator_keeps_enough_questions_and_ranks_tested_ideas_first(self):
        (self.f.work / "research" / "QUESTIONS.md").write_text("# Q\n\n- [ ] Only one\n")
        I.new_item(self.f, "Untested idea", "feature", "b", "researcher")
        I.new_item(self.f, "Lab-tested idea", "feature", "b", "spec-writer", evidence={"lab": "L001-x"})
        code, reason, ctx = runner.pre_orchestrator(self.f, "orchestrator", True, None, {})
        self.assertIn("fewer than 3", reason)
        self.assertEqual(ctx["ideas"][0]["title"], "Lab-tested idea")
        self.assertEqual(ctx["research"]["questions"], ["Only one"])


if __name__ == "__main__":
    unittest.main()
