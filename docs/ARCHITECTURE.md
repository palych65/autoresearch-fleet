# Architecture

A fleet is a folder, a private home, a config file, a handful of agents and one state machine. Agents never call each
other. They meet in files, and only the `arfleet` command moves work between them.

## The pieces

| Piece | Where | What it is |
|---|---|---|
| Fleet folder | anywhere, e.g. `~/fleets/<name>/` | the shared area every agent starts in: `fleet.json`, `agents/`, `work/`, `target/`, `worktrees/` |
| Private home | `~/.arfleet/<name>/` (`private_home`) | secrets, the hidden holdout, logs and transcripts, locks, runner state, the agents' Claude config. Every agent is denied reading it |
| `fleet.json` | fleet folder | everything that changes behaviour: agents, models, caps, schedules, commands, metrics, guards, powers. Agents can read it, never edit it |
| Agents | `agents/<name>/` | `INSTRUCTIONS.md` (the procedure and its commands table), `prompt.md` (10 to 20 lines), `claude-settings.json` (the allowlist) |
| The runner | `arfleet run <agent>` | one cycle of one agent (below) |
| The tick | `arfleet tick`, every 15 minutes | free, deterministic steps: release unblocked items, land approved ones, follow pull requests, measure goals, scan the literature |
| The state machine | `arfleet items ...`, `work/items/<id>/STATE.json` | the only thing that moves an item between stages |
| The target | `target/` (a clone on main) and `worktrees/<id>/` | the repository the fleet improves; one worktree and branch per item |

## One cycle

```
scheduler wakes `arfleet run <agent>`
  config check (errors stop here)
  agent lock: never two runs of one agent
  enabled? (precheck-only and dry runs work on disabled agents: the trust ladder runs before you switch one on)
  pre-flight: the pinned CLI, no API key that would outrank the subscription token
  usage-limit cooldown for this agent's model family
  the tick (orchestrator only)
  caps: fleet runs today, this agent's runs today, the weekly notional budget, the agent's days and hours,
        the account's usage share (a cheap probe every 20 minutes)
  PRECHECK: plain Python reads the state and returns WORK, IDLE or PROBLEM, with the context for the run
  a run slot (at most fleet.max_parallel Claude runs at once)
  claude -p "<prompt.md> + this cycle's JSON" --model ... --effort ... --permission-mode dontAsk
         --permission-prompts none --settings agents/<agent>/claude-settings.json --output-format json
  count the run and its notional cost; a usage-limit stop starts a cooldown instead
  after: stuck detection on the item, the automatic checks of a submitted build, the research tally
```

Every decision before the Claude run costs nothing. A fleet with nothing to do spends nothing.

## The state machine

```
IDEA ─orchestrator─▶ SPEC ─spec-writer─▶ SPEC_REVIEW ─reviewer─▶ BUILD ─engineer─▶ CHECKS ─runner─▶
     VALIDATION ─validator─▶ CODE_REVIEW ─reviewer─▶ READY ─orchestrator or human─▶ APPROVED ─runner─▶
     PR_OPEN ─runner (CI green, if allowed) or human─▶ MERGED
IDEA ─orchestrator─▶ EXPERIMENT ─engineer (keep or revert loop)─▶ CHECKS ─▶ ... as above
side stages: LATER, DECLINED, DECIDE (the orchestrator decides), HUMAN, BLOCKED, ERROR, DONE
```

- **Each command checks the stage.** `submit-build` works only at BUILD, `verdict` only at a review stage, and so on.
  Inside an agent's run the runner sets `ARFLEET_AGENT`, so `--by` must be the agent's own name and `arfleet human`
  refuses outright.
- **Stages whose agent is not enabled are skipped.** The two-agent example goes EXPERIMENT, CHECKS, READY.
- **Review rounds are bounded.** CHANGES sends an item back at most `fleet.max_review_rounds` times; then HUMAN.
- **Stuck detection.** Progress means the item's stage or round moved (for an experiment, a try was recorded), not
  that the run exited 0. The same step `fleet.stuck_tries` times with no progress is ERROR.
- **Blocked.** An agent that can't go on says so at once: `arfleet items blocked <id> --why <reason> --detail ...`.
  `needs-item` names the item it waits for and is released when that one lands. `needs-tool-change` and
  `needs-secret-or-network` are session work for the human. `needs-human` parks it at HUMAN.
- **Parking for a decision** records where an approval sends the item, at the moment it is parked. A gate the
  fleet lets the orchestrator judge (`orchestrator_powers.decide_gates`: a new dependency, a public-interface change,
  a measured move, a review deadlock, a validation concern) parks at DECIDE; every other gate, and always a licence,
  a paid service, an account or a key, parks at HUMAN. An approval that would send an item with an approved spec back
  to SPEC is refused unless the human names the stage.
- **Dependencies and release groups.** `depends_on` holds an item until its dependency reaches
  `pipeline.dependency_ready` (MERGED by default), without spending runs. A release group merges together, except a
  member another member depends on, which goes first.
- **Measured gates.** A spec's `max_change_pct` is an estimate and parks nothing. After the checks, benchmark outputs
  that moved more than `fleet.human_change_pct` (and more than `fleet.human_change_abs` in absolute terms) park the
  item for the human.

## Research to evidence

Research questions (the orchestrator's, 3 to 8 open) send the researcher to recent papers; every card ends with a
testable idea and the values the paper publishes. Ideas become hypotheses; the spec writer, when no spec waits, tests
one in the lab: a throwaway copy of the files it changes, run against main by a script on the public benchmark, the
paper's own numbers and a sample set. A supported verdict files an idea with the lab report as evidence, ranked ahead
of untested ideas; it still goes through the whole pipeline. See [RESEARCH-LAB.md](RESEARCH-LAB.md).

## Who decides what

| Decision | Who | Where it is enforced |
|---|---|---|
| Which ideas to pursue, goals, experiments, priorities | orchestrator | `items triage`, `goals add` (configured metrics only) |
| Whether a change is kept in an experiment | the script | `exp try` compares the pinned metric and runs the guard |
| Whether a build passes the automatic checks | the runner | `checks.run_all`, after the agent's run, outside it |
| Whether a spec or build is good | the reviewer, another model family | `items verdict`; `config check` refuses same-family pairs |
| Gates listed in `orchestrator_powers.decide_gates` | the orchestrator, at DECIDE | `items decide`, with its reasons in a file |
| Approving READY items | the human, or the orchestrator if `orchestrator_powers.approve_ready` | `items decide` / `items approve` refuse an item with no code review APPROVE, failed checks, a moved branch or a human gate on its way |
| Release groups | the orchestrator | `items release <id> --set <name>\|none` |
| Merging after CI passes | the runner, if `orchestrator_powers.merge_when_ci_passes` | `repo.merge_pr`: approved head, and the `target.required_checks` (or every check) passed on exactly that head |
| Deploys, releases, money, keys, accounts, licences, new dependencies, gate changes, anything public | the human only | no command exists for an agent; `config check` refuses such powers |

## The orchestrator

The orchestrator is an LLM because routing needs judgement: what to try next, when to give up on an approach, how to
split a goal into experiments. Everything around it is deterministic. It runs whenever something changed (a new idea,
an error, a block, a note from the human, a goal reading), at most `max_runs_per_day` times, and idles when nothing
has changed since its last run.

- **Goals with finish lines.** A finish line is typed, never a command: a configured metric and a target, named
  items reaching a stage, merges per week, a benchmark score, reviewed cases, a count of files, at most N items at a
  stage. The tick records units remaining. No net progress over `goals.plateau_window` readings (or, with
  `goals.plateau_days`, none since that many days ago) is a plateau: the orchestrator must change approach, not
  repeat it. Past its deadline and not met, a goal is overdue and appears in the report.
- **Ambitious tasks.** An experiment is one family of hypothesis with a budget of tries; a spec is one design.
- **Its context.** Queues per agent against each agent's cap (where the bottleneck is), items to decide, what waits
  for the human, the human's notes and questions, newly parked experiments, the tick's results.
- **Its limits.** It can't edit code, specs or reviews, lower a target, approve a human-gated item, or touch the
  human-only list.

## The trail

- `~/.arfleet/<name>/logs/<agent>-YYYY-MM-DD.log`: one line per cycle (idle lines at most once an hour).
- `~/.arfleet/<name>/logs/<agent>/run-*.json`: the transcript of every Claude run, with its refused tool calls.
- `work/items/<id>/STATE.json`: the item's history, verdicts, checks, the human's decisions with their words.
- `arfleet report stats`: hours spent in each stage. Measure this before tuning any agent: in the reference fleet,
  agent work was about 1% of an item's lead time.
