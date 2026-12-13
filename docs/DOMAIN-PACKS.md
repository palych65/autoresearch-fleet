# Writing a domain pack

A domain pack points the fleet at your project. It is a `fleet.json`, a target repository, benchmark cases and a
holdout. `examples/quantities/` is a complete one; start by copying it.

```
examples/<pack>/
  fleet.json          agents, caps, commands, metrics, guards, checks
  target-src/         the starting target (for a pack that ships its target; otherwise set target.remote)
  work-seed/          files placed in work/: bench/cases/*.json (public), inbox/*.md (the first brief)
  holdout-seed/       files placed in the private home's holdout/: cases/*.json (never in the shared folder)
```

`arfleet init <folder> --example <pack>` places each part where it belongs.

## 1. The target

Either a local repository at `target.path`, or `target.remote` (`owner/repo` on GitHub) and `arfleet repo setup` to
clone it. With a remote, approved items become pull requests from branch `<branch_prefix><id>`, using a repo-scoped
token you store in `<private home>/secrets/github.env` as `GITHUB_TOKEN=...`. Protect main on the remote so that token
can't merge without the checks you require. The runner merges only if you give the orchestrator
`merge_when_ci_passes`, only an approved head, and only when the checks named in `target.required_checks` (or, if you
name none, every check run) passed on exactly that head.

Set what agents may never change: `forbidden_paths` (regular expressions: the benchmark, CI, generated files) and
`locked_files` (dependency and release files: adding a dependency is the human's call).

## 2. Commands, metrics, guards

Every command the fleet may run on the target is an argv list in `commands`, run without a shell, in the sandbox (no
network, no writes outside a temporary folder, no reads of the private home). Placeholders: `{python}`, `{work}`,
`{holdout}` (only in a holdout command, only when the runner runs it), `{cases}` (the benchmark adapter's input).

A good metric:
- prints one number (`parse` says where), fast enough to run dozens of times a night;
- can't be satisfied with filler: count doctests that pass, not docstrings that exist; cases that pass, not lines of
  output;
- has a held-out twin (`holdout_command`) measuring the same thing on cases no agent can see.

A good guard is the test suite, or anything that must never break. Both are pinned on an experiment when the
orchestrator opens it.

## 3. The benchmark

Cases are JSON files in `work/bench/cases/` (public) and the holdout's `cases/` (hidden):

```json
{"id": "p08-feet", "group": "imperial", "input": {"text": "10 ft"}, "output": "metres",
 "reference": {"kind": "point", "value": 3.048, "tolerance_pct": 0.1},
 "source": {"title": "...", "url": "https://...", "locator": "table 2"}, "reviewed": true}
```

`bench.command` is an adapter in the target that reads `{cases}` (ids and inputs only) and prints `{id: output}`; the
runner compares with the references, which the target never sees. Kinds: `point` (within `tolerance_pct`), `range`
(`low` to `high`), `floor`, `ceiling`. Groups are scored separately; a group's score may not fall, and no output may
move more than `fleet.undeclared_move_pct` unless the spec declared it in `expected_moves`.

Write the first cases and the holdout by hand, from published references, and check that a correct answer can pass
each one. Then the validator adds more (about one in three to the holdout) and the reviewer checks each.

## 4. Research

`research.literature.queries`: keyless OpenAlex, arXiv and Crossref searches, run by the tick on
`research.literature.days`. Competitor profiles need no config: the orchestrator queues names in
`work/research/market/QUEUE.md` and the researcher writes profiles with evidence.

## 5. Agents

Start with the orchestrator and the engineer. Add the reviewer (on another model family from the engineer and the
spec writer), then the spec writer, the validator, the researcher and the reporter, one at a time up the trust ladder.
Keep the enabled agents' caps adding up to `fleet.max_runs_per_day`.

## 6. The first brief

Put a Markdown note in `work/inbox/`: what the target is for, what good looks like by when, and what must not change.
The orchestrator turns it into goals and work.
