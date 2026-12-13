"""The experiment loop on the example target, end to end: a real git worktree, the real metric and guard in the
sandbox, keep or reset decided by the script, the results TSV, plateaus, and the held-out check at CHECKS."""
import unittest

from helpers import FleetCase

from arfleet import experiment as E, items as I, repo

GOOD = '''"""Parse a written length into metres."""
import re

UNITS = {"m": 1.0, "km": 1000.0, "cm": 0.01, "mm": 0.001, "ft": 0.3048, "in": 0.0254, "mi": 1609.344,
         "yd": 0.9144, "nmi": 1852.0}


def parse_length(text):
    match = re.fullmatch(r"\\s*([0-9.]+)\\s+([a-z]+)\\s*", text)
    if not match:
        raise ValueError(f"not a length: {text!r}")
    value, unit = match.groups()
    if unit not in UNITS:
        raise ValueError(f"unknown unit: {unit!r}")
    return float(value) * UNITS[unit]


def format_length(metres):
    if metres >= 1000:
        return f"{metres / 1000:g} km"
    return f"{metres:g} m"
'''

OVERFIT = '''"""Parse a written length into metres."""
import re

KNOWN = {"40 mm": 0.04, "3 kilometres": 3000, "7 metres": 7, "10 ft": 3.048, "6 in": 0.1524, "2 mi": 3218.688,
         "100 yd": 91.44, "1,200 m": 1200, "8km": 8000, "5 ft 6 in": 1.6764, "26.2 miles": 42164.8128}
UNITS = {"m": 1.0, "km": 1000.0, "cm": 0.01}


def parse_length(text):
    if text in KNOWN:
        return KNOWN[text]
    match = re.fullmatch(r"\\s*([0-9.]+)\\s+([a-z]+)\\s*", text)
    if not match:
        raise ValueError(f"not a length: {text!r}")
    value, unit = match.groups()
    if unit not in UNITS:
        raise ValueError(f"unknown unit: {unit!r}")
    return float(value) * UNITS[unit]


def format_length(metres):
    if metres >= 1000:
        return f"{metres / 1000:g} km"
    return f"{metres:g} m"
'''


class Loop(FleetCase):
    overrides = {"experiment": {"plateau_after": 2, "max_plateaus": 2, "budget": 20}}

    def open(self, budget=10):
        iid = self.idea("Parse more units")
        self.j("items", "triage", iid, "--to", "EXPERIMENT", "--reason", "accuracy is low", "--metric", "accuracy",
               "--guard", "tests", "--budget", str(budget), agent="orchestrator")
        return iid

    def edit(self, iid, text=None, append=None):
        p = repo.wt_path(self.f, iid) / "quantities" / "length.py"
        p.write_text(text if text is not None else p.read_text() + append)

    def tsv(self, iid):
        return (self.f.work / "experiments" / iid / "results.tsv").read_text().splitlines()

    def test_keep_discard_guard_and_finish(self):
        iid = self.open()
        base = self.j("exp", "baseline", iid, agent="engineer")
        self.assertAlmostEqual(base["baseline"], 26.7, places=1)          # 4 of 15 public cases

        self.edit(iid, GOOD)
        r = self.j("exp", "try", iid, "--description", "imperial and small units", agent="engineer")
        self.assertEqual(r["status"], "keep")
        self.assertGreater(r["metric"], base["baseline"])
        best_commit = I.load_item(self.f, iid)["experiment"]["best_commit"]

        self.edit(iid, append="\n# a comment changes nothing\n")
        r = self.j("exp", "try", iid, "--description", "a comment", agent="engineer")
        self.assertEqual(r["status"], "discard")

        self.edit(iid, text=GOOD.replace('return f"{metres:g} m"', 'return "?"'))
        r = self.j("exp", "try", iid, "--description", "break formatting", agent="engineer")
        self.assertEqual(r["status"], "guard-fail", "the guard (unit tests) must stop a change that breaks them")

        # discards and guard failures are reset: the branch is back at the kept commit, and the worktree is clean
        s = repo.item_status(self.f, iid)
        self.assertEqual(s["head"], best_commit)
        self.assertFalse(s["dirty"])
        rows = self.tsv(iid)
        self.assertTrue(rows[0].startswith("iteration\ttimestamp\tcommit\tmetric"))
        self.assertEqual([r.split("\t")[6] for r in rows[1:]], ["baseline", "keep", "discard", "guard-fail"])
        self.assertEqual(I.load_item(self.f, iid)["experiment"]["plateaus"], 1, "two tries with no keep is a plateau")

        out = self.j("exp", "finish", iid, "--note", "units done", agent="engineer")
        self.assertEqual(out["stage"], "CHECKS")
        res = I.run_checks(self.f, iid)
        self.assertTrue(res["ok"], res)
        # no validator or reviewer enabled in the two-agent example: straight to READY
        self.assertEqual(I.load_item(self.f, iid)["stage"], "READY")

        # the human approves; the tick lands it on the target's main and removes the worktree
        self.j("human", iid, "approve", "--note", "held-out check passed")
        from arfleet import runner
        res = runner.tick(self.f)
        self.assertEqual(I.load_item(self.f, iid)["stage"], "MERGED", res)
        self.assertIn('"ft": 0.3048', (self.f.target / "quantities" / "length.py").read_text())
        self.assertFalse(repo.wt_path(self.f, iid).exists())

    def test_a_branch_that_conflicts_with_main_goes_back_to_build(self):
        from arfleet import runner
        a, b = self.open(), None
        b = self.idea("Parse unit words")
        self.j("items", "triage", b, "--to", "EXPERIMENT", "--reason", "x", "--metric", "accuracy", "--guard", "tests",
               agent="orchestrator")
        for iid, text in ((a, GOOD), (b, GOOD.replace('"yd": 0.9144', '"yd": 0.9144, "yard": 0.9144'))):
            self.j("exp", "baseline", iid, agent="engineer")
            self.edit(iid, text)
            self.assertEqual(self.j("exp", "try", iid, "--description", "units", agent="engineer")["status"], "keep")
            self.j("exp", "finish", iid, agent="engineer")
            self.assertTrue(I.run_checks(self.f, iid)["ok"])
            self.j("human", iid, "approve", "--note", "ok")
        runner.tick(self.f)
        stages = {i: I.load_item(self.f, i)["stage"] for i in (a, b)}
        self.assertEqual(sorted(stages.values()), ["BUILD", "MERGED"], stages)

    def test_overfit_is_caught_by_the_holdout(self):
        """Lookup tables for the public cases raise the working metric but not the held-out one."""
        iid = self.open()
        self.j("exp", "baseline", iid, agent="engineer")
        self.edit(iid, OVERFIT)
        r = self.j("exp", "try", iid, "--description", "special-case the benchmark", agent="engineer")
        self.assertEqual(r["status"], "keep")                 # the working metric can be gamed ...
        self.j("exp", "finish", iid, agent="engineer")
        res = I.run_checks(self.f, iid)                       # ... the held-out set can't
        self.assertFalse(res["ok"])
        self.assertIn("holdout", res["failed"])
        st = I.load_item(self.f, iid)
        self.assertEqual(st["stage"], "ERROR", "an overfit result goes to the orchestrator, not back to the engineer")
        # the orchestrator throws the overfit commits away and starts again from where the experiment began
        self.j("items", "resolve", iid, "--to", "EXPERIMENT", "--reason", "overfit; try real units", "--restart",
               agent="orchestrator")
        st = I.load_item(self.f, iid)
        self.assertIsNone(st["experiment"]["baseline"])
        self.assertNotIn("KNOWN", (repo.wt_path(self.f, iid) / "quantities" / "length.py").read_text())

    def test_budget_and_plateaus_end_the_loop(self):
        iid = self.open(budget=3)
        self.j("exp", "baseline", iid, agent="engineer")
        for n in range(3):
            self.edit(iid, append=f"\n# try {n}\n")
            r = self.j("exp", "try", iid, "--description", f"nothing {n}", agent="engineer")
        self.assertIn("done", r["next"])
        self.edit(iid, append="\n# one more\n")
        code, _, err = self.cli("exp", "try", iid, "--description", "over budget", agent="engineer")
        self.assertNotEqual(code, 0)
        self.assertIn("budget", err)
        out = self.j("exp", "finish", iid, agent="engineer")
        self.assertEqual(out["stage"], "LATER", "nothing beat the baseline: parked with the record")

    def test_one_change_at_a_time(self):
        iid = self.open()
        self.j("exp", "baseline", iid, agent="engineer")
        code, _, err = self.cli("exp", "try", iid, "--description", "nothing changed", agent="engineer")
        self.assertNotEqual(code, 0)
        self.assertIn("no change", err)

    def test_the_engineer_cannot_touch_the_benchmark(self):
        iid = self.open()
        self.j("exp", "baseline", iid, agent="engineer")
        p = repo.wt_path(self.f, iid) / "bench" / "accuracy.py"
        p.write_text(p.read_text().replace("100 * ok", "100 * len(cases)"))
        code, _, err = self.cli("exp", "try", iid, "--description", "rewrite the metric", agent="engineer")
        self.assertNotEqual(code, 0)
        self.assertIn("bench/accuracy.py", err)


class Helpers(unittest.TestCase):
    def test_improved(self):
        self.assertTrue(E.improved("higher", 2, 1))
        self.assertFalse(E.improved("higher", 1, 1))
        self.assertTrue(E.improved("lower", 0.9, 1.0))
        self.assertFalse(E.improved("lower", 0.95, 1.0, min_gain=0.1))
        self.assertFalse(E.improved("higher", None, 1))

    def test_parse_value(self):
        from arfleet.sandbox import parse_value
        self.assertEqual(parse_value("x\naccuracy: 93.3\n", "line:accuracy:"), 93.3)
        self.assertEqual(parse_value('{"a": {"b": 4}}', "json:a.b"), 4.0)
        self.assertEqual(parse_value("val 1 then 2.5e-3"), 0.0025)
        self.assertIsNone(parse_value("nothing", "last_number"))


if __name__ == "__main__":
    unittest.main()
