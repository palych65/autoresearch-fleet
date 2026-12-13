"""The orchestrator's powers and tools: DECIDE, decide, release, typed goals, experiment scope, merges on required
checks, bringing a branch up to date, retiring a case, and the human's questions waking it."""
import datetime as dt
import json
import os
import unittest

from helpers import FleetCase
from test_experiment import GOOD

from arfleet import bench, items as I, ledger, repo, runner


class Decide(FleetCase):
    def decision_file(self, iid, text="Checked the bench moves in the last checks file; they are the declared ones."):
        p = self.f.work / "orchestrator" / "decisions" / f"{iid}-2026-12-14.md"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text + "\n")
        return str(p.relative_to(self.root))

    def parked(self, keys, on_approve="BUILD"):
        st, _ = I.new_item(self.f, "Rename the public function", "feature", "body", "orchestrator", stage="SPEC_REVIEW")
        return I.park(self.f, st, "reviewer", ["changes the public interface"], on_approve, "gate", keys=keys)

    def test_gates_go_to_the_human_unless_the_fleet_lets_the_orchestrator_decide(self):
        self.assertEqual(self.parked(["changes_public_interface"])["stage"], "HUMAN")
        self.set_config(orchestrator_powers={"decide_gates": ["changes_public_interface", "measured_change"]})
        st = self.parked(["changes_public_interface"])
        self.assertEqual(st["stage"], "DECIDE")
        self.assertFalse(st.get("human_final"))
        f = self.decision_file(st["id"])
        self.j("items", "decide", st["id"], "approve", "--file", f, agent="orchestrator")
        self.assertEqual(I.load_item(self.f, st["id"])["stage"], "BUILD")

    def test_a_licence_or_key_is_never_the_orchestrators(self):
        self.set_config(orchestrator_powers={"decide_gates": ["new_licence_paid_service_or_key"]})
        self.assertEqual(self.parked(["new_licence_paid_service_or_key"])["stage"], "HUMAN")
        from arfleet.config import check_config
        self.assertTrue(any("decide_gates" in e for e in check_config(self.f)["errors"]))

    def test_decide_changes_and_needs_a_reason_file(self):
        self.set_config(orchestrator_powers={"decide_gates": ["review_deadlock"]})
        st = self.parked(["review_deadlock"])
        code, _, err = self.cli("items", "decide", st["id"], "approve", "--file", "work/orchestrator/nothing.md",
                                agent="orchestrator")
        self.assertNotEqual(code, 0)
        self.j("items", "decide", st["id"], "changes", "--file", self.decision_file(st["id"], "Split it in two."),
               agent="orchestrator")
        self.assertEqual(I.load_item(self.f, st["id"])["stage"], "SPEC", "a spec-stage gate goes back to the spec")

    def test_ready_approval_needs_review_and_passing_checks(self):
        self.set_config(orchestrator_powers={"approve_ready": True})
        st, _ = I.new_item(self.f, "Small fix", "fix", "body", "orchestrator", stage="READY")
        code, _, err = self.cli("items", "decide", st["id"], "approve", "--file", self.decision_file(st["id"]),
                                agent="orchestrator")
        self.assertNotEqual(code, 0)
        self.assertIn("checks", err)
        st = I.load_item(self.f, st["id"])
        st["checks"] = [{"ok": True}]
        I.save_item(self.f, st)
        self.j("items", "decide", st["id"], "approve", "--file", self.decision_file(st["id"]), agent="orchestrator")
        self.assertEqual(I.load_item(self.f, st["id"])["stage"], "APPROVED")

    def test_release_set_and_cleared(self):
        st, _ = I.new_item(self.f, "Export", "feature", "body", "orchestrator", stage="BUILD")
        self.j("items", "release", st["id"], "--set", "2.0", agent="orchestrator")
        self.assertEqual(I.load_item(self.f, st["id"])["release"], "2.0")
        self.j("items", "release", st["id"], "--set", "none", agent="orchestrator")
        self.assertIsNone(I.load_item(self.f, st["id"])["release"])


class Goals(FleetCase):
    def add(self, predicate, title="A goal"):
        return self.j("goals", "add", "--title", title, "--predicate", json.dumps(predicate), "--deadline", "2027-01-31",
                      "--why", "x", "--by", "orchestrator", agent="orchestrator")

    def test_typed_finish_lines(self):
        a, _ = I.new_item(self.f, "First", "fix", "b", "orchestrator", stage="BUILD")
        I.new_item(self.f, "Broken", "fix", "b", "orchestrator", stage="ERROR")
        g1 = self.add({"type": "items_at_stage", "items": [a["id"]], "stages": ["MERGED"]})["goal"]
        g2 = self.add({"type": "stage_count_max", "stage": "ERROR", "max": 0}, "No errors")["goal"]
        g3 = self.add({"type": "files_count", "glob": "research/market/profiles/*.json", "min": 2}, "Profiles")["goal"]
        g4 = self.add({"type": "bench_cases", "min": 20}, "More cases")["goal"]
        ledger.measure_due(self.f)
        units = {g["id"]: g["units_remaining"] for g in ledger.summary(self.f)}
        self.assertEqual((units[g1], units[g2], units[g3], units[g4]), (1, 1, 2, 5))
        code, _, err = self.cli("goals", "add", "--title", "Bad", "--predicate", '{"type": "shell", "cmd": "rm"}',
                                "--deadline", "2027-01-31", "--why", "x", "--by", "orchestrator", agent="orchestrator")
        self.assertNotEqual(code, 0)
        self.assertIn("type", err)

    def test_plateau_by_days(self):
        t0 = dt.datetime(2026, 12, 1, 9)
        r = [{"at": (t0 + dt.timedelta(days=d)).isoformat(), "units_remaining": u}
             for d, u in ((0, 10), (1, 8), (5, 8))]
        self.assertTrue(ledger.plateau_by_days(r, 3, ref=t0 + dt.timedelta(days=5)))
        r.append({"at": (t0 + dt.timedelta(days=6)).isoformat(), "units_remaining": 6})
        self.assertFalse(ledger.plateau_by_days(r, 3, ref=t0 + dt.timedelta(days=6)))


class Scope(FleetCase):
    def test_a_try_outside_the_scope_is_discarded(self):
        iid = self.idea("Parse units")
        self.j("items", "triage", iid, "--to", "EXPERIMENT", "--reason", "x", "--metric", "accuracy", "--guard", "tests",
               "--scope", "quantities/length.py", agent="orchestrator")
        self.j("exp", "baseline", iid, agent="engineer")
        wt = repo.wt_path(self.f, iid)
        (wt / "quantities" / "length.py").write_text(GOOD)
        (wt / "README.md").write_text("changed\n")
        code, _, err = self.cli("exp", "try", iid, "--description", "units and a readme", agent="engineer")
        self.assertNotEqual(code, 0)
        self.assertIn("README.md", err)
        self.assertFalse(repo.item_status(self.f, iid)["dirty"], "the worktree is back at the best commit")
        (wt / "quantities" / "length.py").write_text(GOOD)
        self.assertEqual(self.j("exp", "try", iid, "--description", "units", agent="engineer")["status"], "keep")


class Merges(unittest.TestCase):
    def test_required_checks(self):
        ok = {"name": "test", "status": "completed", "conclusion": "success"}
        bad = {"name": "lint", "status": "completed", "conclusion": "failure"}
        self.assertEqual(repo.ci_verdict([ok, bad], ["test"]), "success", "only the required check counts")
        self.assertEqual(repo.ci_verdict([ok, bad], []), "failure")
        self.assertEqual(repo.ci_verdict([bad], ["test"]), "pending", "a required check that hasn't run")
        self.assertEqual(repo.ci_verdict([], []), "none", "no checks: never a merge")


class UpToDate(FleetCase):
    def test_bring_a_branch_up_to_date_and_resolve(self):
        iid = self.idea("Formatting")
        st = I.load_item(self.f, iid)
        I.move(self.f, st, "BUILD", "orchestrator", "test")
        repo.ensure_worktree(self.f, iid)
        wt = repo.wt_path(self.f, iid)
        (wt / "quantities" / "length.py").write_text(GOOD)
        self.j("repo", "commit", iid, "-m", "branch change", agent="engineer")
        # main moves on the same lines
        (self.f.target / "quantities" / "length.py").write_text(GOOD.replace('"nmi": 1852.0', '"league": 4828.0'))
        repo.git(self.f.target, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qam", "main moved")
        out = self.j("repo", "update", iid, agent="engineer")
        self.assertIn("quantities/length.py", out["conflicts"])
        (wt / "quantities" / "length.py").write_text(GOOD.replace('"nmi": 1852.0', '"nmi": 1852.0, "league": 4828.0'))
        self.j("repo", "commit", iid, "-m", "Bring up to date with main", agent="engineer")
        self.assertEqual(int(repo.git(self.f.target, "rev-list", "--count", f"{repo.branch(self.f, iid)}..main")), 0)


class Cases(FleetCase):
    def test_retire_a_wrong_case(self):
        self.j("bench", "case-retire", "p03-cm", "--note", "the reference was in the wrong unit", "--by", "reviewer",
               agent="reviewer")
        self.assertNotIn("p03-cm", [c["id"] for c in bench.load_cases(self.f)])
        self.assertTrue((self.f.work / "bench" / "retired" / "p03-cm.json").exists())
        self.assertIn("retired", (self.f.work / "bench" / "SCORING-CHANGES.md").read_text())


class Questions(FleetCase):
    def test_a_question_on_an_item_wakes_the_orchestrator(self):
        os.environ["ARFLEET_NOW"] = "2026-12-15T10:00:00"           # a Tuesday: no plan due
        iid = self.idea("Something")
        self.j("items", "triage", iid, "--to", "LATER", "--reason", "not now", agent="orchestrator")
        (self.f.work / "inbox" / "001-first-brief.md").unlink()
        self.set_config(orchestrator_powers={"set_goals": False})
        code, reason, _ = runner.pre_orchestrator(self.f, "orchestrator", False, None, {})
        with runner.State(self.f) as d:
            d.setdefault("agents", {}).setdefault("orchestrator", {})["fingerprint"] = \
                runner.orchestrator_fingerprint(self.f, "orchestrator")
            d["agents"]["orchestrator"]["last_ok"] = "2026-12-15T09:00:00"
        code, reason, _ = runner.pre_orchestrator(self.f, "orchestrator", False, None, {})
        self.assertEqual(code, runner.IDLE, reason)
        self.j("human", iid, "ask", "--note", "why not now?")
        code, reason, ctx = runner.pre_orchestrator(self.f, "orchestrator", False, None, {})
        self.assertEqual(code, runner.WORK, reason)
        self.assertIn("question", reason)
        self.assertEqual(ctx["human_questions"][0]["id"], iid)


if __name__ == "__main__":
    unittest.main()
