"""The state machine: stages, review rounds, human gates, blocks, release groups, stuck detection."""
import json
import unittest

from helpers import FleetCase

from arfleet import items as I

SPEC = """# Read imperial units

## Summary
Teach parse_length feet, inches, miles and yards.

## Change
quantities/length.py: four units.

## Evidence
Users write feet.

## Method
Multiply by the unit's length in metres.

## Expected effect
Imperial cases pass.

## Test plan
Unit tests for each unit.

## Gates
```json
{GATES}
```

## References
- International yard and pound: https://en.wikipedia.org/wiki/International_yard_and_pound
"""
CLEAN = {"new_dependency": False, "new_licence_paid_service_or_key": False, "changes_public_interface": False,
         "max_change_pct": 0, "new_domains": [], "expected_moves": [], "docs_only": False}


class Pipeline(FleetCase):
    # the full pipeline: every role enabled, the reviewer on another model family
    overrides = {"agents": {a: {"enabled": True} for a in ("spec-writer", "reviewer", "validator")},
                 "fleet": {"max_runs_per_day": 37}}

    def write_spec(self, iid, gates=None):
        p = self.f.work / "specs" / iid / "SPEC.md"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(SPEC.replace("{GATES}", json.dumps(gates or CLEAN)))

    def review(self, iid, kind, rnd, verdict, issues="- MINOR: wording"):
        p = self.f.work / "reviews" / iid / f"{kind}-r{rnd}.md"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"# Review\n\nVerdict: {verdict}\n\n{issues}\n")
        return self.cli("items", "verdict", iid, verdict, "--file", str(p.relative_to(self.root)), agent="reviewer")

    def to_spec_review(self, gates=None):
        iid = self.idea()
        self.j("items", "triage", iid, "--to", "SPEC", "--reason", "worth doing", agent="orchestrator")
        self.write_spec(iid, gates)
        self.j("items", "submit-spec", iid, agent="spec-writer")
        self.assertEqual(I.load_item(self.f, iid)["stage"], "SPEC_REVIEW")
        return iid

    def test_clean_spec_goes_to_build(self):
        iid = self.to_spec_review()
        code, _, err = self.review(iid, "spec", 0, "APPROVE")
        self.assertEqual(code, 0, err)
        self.assertEqual(I.load_item(self.f, iid)["stage"], "BUILD")

    def test_gate_parks_for_human_and_approve_goes_to_build(self):
        iid = self.to_spec_review({**CLEAN, "new_dependency": True})
        self.review(iid, "spec", 0, "APPROVE")
        st = I.load_item(self.f, iid)
        self.assertEqual(st["stage"], "HUMAN")
        self.assertEqual(st["park"]["on_approve"], "BUILD")
        self.cli("human", iid, "approve", "--note", "fine", agent="engineer", expect_exit=1)   # agents can't
        self.j("human", iid, "approve", "--note", "fine")
        st = I.load_item(self.f, iid)
        self.assertEqual(st["stage"], "BUILD")
        self.assertTrue(st["human_final"], "a human-gated item is approved by the human at the end too")

    def test_estimated_change_does_not_park(self):
        """Lesson: the change gate fired on spec estimates; the human is asked on the measured change instead."""
        iid = self.to_spec_review({**CLEAN, "max_change_pct": 4900})
        self.review(iid, "spec", 0, "APPROVE")
        self.assertEqual(I.load_item(self.f, iid)["stage"], "BUILD")

    def test_review_rounds_end_with_the_human(self):
        iid = self.to_spec_review()
        for rnd in range(3):
            self.review(iid, "spec", rnd, "CHANGES")
            st = I.load_item(self.f, iid)
            if rnd < 2:
                self.assertEqual(st["stage"], "SPEC")
                self.j("items", "submit-spec", iid, agent="spec-writer")
        st = I.load_item(self.f, iid)
        self.assertEqual(st["stage"], "HUMAN")
        self.assertEqual(st["park"]["on_approve"], "BUILD")

    def test_verdict_file_must_match_round(self):
        iid = self.to_spec_review()
        code, _, err = self.review(iid, "spec", 1, "APPROVE")
        self.assertNotEqual(code, 0)
        self.assertIn("spec-r0.md", err)

    def test_approve_cannot_carry_a_blocker(self):
        iid = self.to_spec_review()
        code, _, err = self.review(iid, "spec", 0, "APPROVE", "- BLOCKER: wrong units")
        self.assertNotEqual(code, 0)
        self.assertIn("BLOCKER", err)

    def test_approval_never_restarts_an_approved_spec(self):
        """Lesson: approving an item parked for the human sent it to its stored next stage, which could restart a spec
        that was already approved. Now the approval refuses and asks where the item goes."""
        iid = self.to_spec_review()
        self.review(iid, "spec", 0, "APPROVE")
        st = I.load_item(self.f, iid)
        I.move(self.f, st, "ERROR", "runner", "stuck")
        self.j("items", "resolve", iid, "--to", "HUMAN", "--reason", "needs a call", agent="orchestrator")
        self.assertEqual(I.load_item(self.f, iid)["park"]["on_approve"], "SPEC")
        code, _, err = self.cli("human", iid, "approve", "--note", "go")
        self.assertNotEqual(code, 0)
        self.assertIn("already approved", err)
        self.j("human", iid, "approve", "--to", "BUILD", "--note", "go")
        self.assertEqual(I.load_item(self.f, iid)["stage"], "BUILD")


class Blocks(FleetCase):
    def experiment_item(self, title):
        iid = self.idea(title)
        self.j("items", "triage", iid, "--to", "EXPERIMENT", "--reason", "measurable", "--metric", "accuracy",
               "--guard", "tests", "--budget", "5", agent="orchestrator")
        return iid

    def test_blocked_leaves_at_once(self):
        """Lesson: an item the agent can't build burned three runs before ERROR. The blocked verb moves it now."""
        iid = self.experiment_item("Needs a data download")
        self.j("items", "blocked", iid, "--why", "needs-secret-or-network", "--detail", "the data needs a key",
               agent="engineer")
        st = I.load_item(self.f, iid)
        self.assertEqual(st["stage"], "BLOCKED")
        # the orchestrator can't send it back to work: that needs the human (session work)
        code, _, err = self.cli("items", "resolve", iid, "--to", "EXPERIMENT", "--reason", "try again",
                                agent="orchestrator")
        self.assertNotEqual(code, 0)
        self.j("human", iid, "unblock", "--note", "data fetched by hand")
        self.assertEqual(I.load_item(self.f, iid)["stage"], "EXPERIMENT")

    def test_needs_item_is_released_when_the_other_lands(self):
        a = self.experiment_item("First change")
        b = self.experiment_item("Second change")
        self.j("items", "blocked", b, "--why", "needs-item", "--item", a, "--detail", "builds on the first",
               agent="engineer")
        self.assertEqual(I.release_blocked(self.f), [])
        self.j("human", a, "done", "--note", "merged")
        released = I.release_blocked(self.f)
        self.assertEqual(released[0]["item"], b)
        self.assertEqual(I.load_item(self.f, b)["stage"], "EXPERIMENT")

    def test_dependency_cycles_are_refused(self):
        a = self.idea("Alpha change")
        b = self.idea("Beta change")
        self.j("items", "triage", b, "--to", "LATER", "--reason", "x", "--depends-on", a, agent="orchestrator")
        code, _, err = self.cli("items", "triage", a, "--to", "SPEC", "--reason", "x", "--depends-on", b,
                                agent="orchestrator")
        self.assertNotEqual(code, 0)
        self.assertIn("cycle", err)

    def test_stuck_detection(self):
        iid = self.experiment_item("Hard change")
        pend = {"stage": "EXPERIMENT", "round": 0, "iterations": 0}
        msgs = [I.stuck_after_run(self.f, iid, pend, "engineer", 0) for _ in range(3)]
        self.assertIn("1 of 3", msgs[0])
        self.assertEqual(I.load_item(self.f, iid)["stage"], "ERROR")


class ReleaseGroups(FleetCase):
    def make(self, title, stage, release, deps=()):
        st, _ = I.new_item(self.f, title, "feature", "body", "orchestrator", stage=stage, release=release,
                           depends_on=list(deps))
        return st

    def test_no_deadlock_when_a_member_depends_on_another(self):
        """Lesson: B built on A while A waited for the whole group. A dependency inside the group goes first."""
        a = self.make("Map component", "APPROVED", "3.0")
        self.make("Every layer on the map", "BUILD", "3.0", [a["id"]])
        items = I.all_items(self.f)
        self.assertIsNone(I.release_hold(self.f, I.load_item(self.f, a["id"]), items))

    def test_independent_members_wait_for_each_other(self):
        d = self.make("Export one", "APPROVED", "2.0")
        self.make("Export two", "BUILD", "2.0")
        hold = I.release_hold(self.f, I.load_item(self.f, d["id"]), I.all_items(self.f))
        self.assertIn("waiting for", hold)


class Powers(FleetCase):
    def ready_item(self, **extra):
        st, _ = I.new_item(self.f, "Small fix", "fix", "body", "orchestrator", stage="READY", **extra)
        return st["id"]

    def test_orchestrator_approval_needs_the_power(self):
        iid = self.ready_item()
        code, _, err = self.cli("items", "approve", iid, "--note", "checks passed", agent="orchestrator")
        self.assertNotEqual(code, 0)
        self.assertIn("approve_ready", err)

    def test_orchestrator_never_approves_a_human_gated_item(self):
        self.set_config(orchestrator_powers={"approve_ready": True})
        iid = self.ready_item(human_final=True)
        code, _, err = self.cli("items", "approve", iid, "--note", "checks passed", agent="orchestrator")
        self.assertNotEqual(code, 0)
        self.assertIn("human", err)

    def test_agents_cannot_sign_as_another(self):
        code, _, err = self.cli("items", "idea", "--title", "x y", "--kind", "fix", "--by", "orchestrator", "--body", "b",
                                agent="engineer")
        self.assertNotEqual(code, 0)

    def test_backlog_cap(self):
        self.set_config(fleet={"max_backlog": 2})
        self.idea("One", by="engineer")
        self.idea("Two", by="engineer")
        code, _, err = self.cli("items", "idea", "--title", "Three", "--kind", "fix", "--by", "engineer", "--body", "b",
                                agent="engineer")
        self.assertNotEqual(code, 0)
        self.assertIn("backlog", err)

    def test_same_title_is_not_filed_twice(self):
        a = self.idea("Read feet")
        out = self.j("items", "idea", "--title", "read  FEET", "--kind", "fix", "--by", "orchestrator", "--body", "b",
                     agent="orchestrator")
        self.assertEqual(out["item"], a)
        self.assertFalse(out["created"])


class Gates(unittest.TestCase):
    def test_gates_validation(self):
        self.assertIsNone(I.validate_gates(CLEAN)[1])
        self.assertIn("lacks", I.validate_gates({"new_dependency": False})[1])
        bad = {**CLEAN, "new_domains": ["a.example.org"], "doc_links": ["a.example.org"]}
        self.assertIn("both", I.validate_gates(bad)[1])
        self.assertIn("doc_links", I.validate_gates({**CLEAN, "doc_links": ["https://x.org/p"]})[1])


if __name__ == "__main__":
    unittest.main()
