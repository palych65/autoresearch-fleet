# The experiment loop

The autoresearch method inside a fleet: one change, a pinned metric, a guard, keep or revert, a results TSV, and a
final check on a held-out set that no agent can see.

## The pieces in fleet.json

```json
"commands": {
  "unit_tests":       {"argv": ["{python}", "-m", "unittest", "discover", "-s", "tests", "-q"], "timeout": 300},
  "accuracy_public":  {"argv": ["{python}", "bench/accuracy.py", "{work}/bench/cases"], "parse": "line:accuracy:"},
  "accuracy_holdout": {"argv": ["{python}", "bench/accuracy.py", "{holdout}/cases"], "parse": "line:accuracy:"}
},
"metrics": {"accuracy": {"command": "accuracy_public", "holdout_command": "accuracy_holdout", "direction": "higher"}},
"guards":  {"tests": {"command": "unit_tests"}},
"experiment": {"iterations_per_run": 6, "budget": 20, "plateau_after": 5, "max_plateaus": 2, "min_improvement": 0}
```

- A **command** is an argv list, never a shell string. `{python}`, `{work}`, `{holdout}` and `{cases}` are filled in
  by the runner. `parse` says where the number is: `last_number`, `line:<prefix>` or `json:<dotted.key>`.
- A **metric** is a command plus a direction. Its `holdout_command` runs the same measurement on the hidden set.
- A **guard** must pass for any change to be kept (the tests, a type check, a build).
- Agents can read `fleet.json` but never edit it, so an agent can never introduce or change a command. The
  orchestrator opens an experiment by naming a metric and a guard; both are pinned on the item from then on.
- A **scope** (`--scope "quantities/length.py"`, comma-separated globs) limits the files a try may change, as
  Karpathy's single file to modify does. A try that touches anything else is discarded.

## The loop

```
orchestrator:  arfleet items triage <id> --to EXPERIMENT --metric accuracy --guard tests --budget 12
engineer:      arfleet exp baseline <id>                 iteration 0: metric and guard on the unchanged branch
               repeat, up to tries_this_run times per run:
                 make ONE change in worktrees/<id>/
                 arfleet exp try <id> --description "..."   the script commits, measures, guards, decides:
                     keep        better by more than min_improvement and the guard passed: the commit stays
                     discard     not better: reset to the last kept commit
                     guard-fail  the guard failed: reset
                     crash       the metric failed or printed no number: reset
                 read the result and its `next` advice
               arfleet exp finish <id>                   when the budget is spent, the loop plateaued, or ideas ran out
runner:        CHECKS: the guard again, the benchmark gate, and the HELD-OUT check
```

Every try is a row in `work/experiments/<id>/results.tsv`:

```
iteration  timestamp  commit  metric  delta  guard  status  description
0          ...        a1b2c3d 26.7    0.0    pass   baseline   unchanged branch
1          ...        b2c3d4e 60.0    33.3   pass   keep       imperial and small units
2          ...        c3d4e5f 60.0    0.0    pass   discard    a comment
```

**Plateau.** `plateau_after` tries in a row with no keep is a plateau. The script tells the engineer to change
approach (another family of idea, a simplification, a combination of near misses). After `max_plateaus` plateaus the
loop is done. Each run starts from a fresh context and the files alone (the results log, the git history), so a new
run is a natural fresh start from the best commit so far: the fleet's version of a fork-and-flush round.

**Simplicity.** As in Karpathy's `program.md`: at equal metric, simpler is better; a deletion that keeps the metric is
a win. The engineer's instructions say so; the metric can't.

## The held-out check

The public cases are what the engineer can see, so they are what it could overfit. The holdout lives in the private
home (`~/.arfleet/<name>/holdout/`), which every agent is denied reading. Only the runner runs the holdout command,
at CHECKS, after the agent's run has ended, and it reports only the two numbers (main and branch).

The check fails, and the item goes to ERROR for the orchestrator rather than back to the engineer, when:
- the held-out metric got worse, or
- the working metric improved but the held-out metric did not move at all (`holdout_must_improve`, on by default).

The second rule catches lookup tables for the public cases, which the test suite demonstrates
(`tests/test_experiment.py`, `test_overfit_is_caught_by_the_holdout`).

**Seed the holdout by hand, at setup.** In the reference fleet the holdout was left for an agent to fill and was
still empty after eight days. `arfleet doctor` warns while it is empty, and the held-out check fails an experiment on
a metric whose holdout is empty unless the metric sets `"require_holdout": false`. Review every case, public or
held out, and check that a correct answer can pass it: five of nine seeded cases in the reference fleet were wrong.

## What the engineer may and may not do

- It edits only its worktree, and only through the loop's commits while at EXPERIMENT.
- It may never change the benchmark, its cases or the tests to make a number move. `forbidden_paths` in
  `fleet.json` (for example `^bench/`) makes `exp try` and `repo commit` refuse such a change.
- It may never install packages or change dependency files (`locked_files`).
- When the metric or the guard fails on the unchanged branch, the loop can't tell good from bad: the engineer says so
  with `arfleet items blocked <id> --why needs-human` (or `needs-tool-change`) on that first run.
