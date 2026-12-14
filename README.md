# autoresearch-fleet

**Autoresearch for a fleet of autonomous agents.** Andrej Karpathy's
[autoresearch](https://github.com/karpathy/autoresearch) gives one agent a metric and lets it modify, verify, and keep
or discard changes overnight. [uditgoenka/autoresearch](https://github.com/uditgoenka/autoresearch) turned that into a
Claude Code skill with an orchestrator, a goal ledger, plateau detection and held-out verification. This project runs
the same method as a **fleet**: headless Claude Code agents on a schedule, each with one job and its own permissions,
coordinated by an orchestrator agent and a plain-Python state machine, with a human holding the gates.

It came out of a private fleet that has run day and night since December 2026, improving an open-source engine. Its
mistakes are written up in [docs/LESSONS-LEARNED.md](docs/LESSONS-LEARNED.md), and most of them are now enforced in
code rather than in prompts.

```
                      the human: goals, approvals, gates, session work
                                   |
   scheduler (launchd / systemd / cron) wakes each agent; a free Python precheck decides if there is work
                                   |
   orchestrator  -- goals ledger (units remaining, plateau) -- triage -- sets experiments and specs
        |
   researcher (papers, competitors, market; standing research questions) -> testable hypotheses
   spec-writer's lab: a paper's method in a throwaway copy, measured against main -> lab-tested ideas
   spec-writer -> reviewer (another model family) -> engineer (build, or the keep/revert experiment loop)
        -> automatic checks (sandboxed; held-out set) -> validator (benchmark, peers) -> reviewer
        -> READY -> the human (or the orchestrator, if you give it that power) -> merged
   reporter: one email a day: what was researched, what was built, what needs you
```

## How it differs from the two autoresearch projects

| | karpathy/autoresearch | uditgoenka/autoresearch | autoresearch-fleet |
|---|---|---|---|
| Who runs the loop | one agent in one session | one Claude Code session, with sub-commands | several headless agents, each a short `claude -p` run started by a scheduler |
| Metric and guard | `val_bpb`, the training script | any command that prints a number, plus a guard | named commands in `fleet.json`, pinned per experiment; agents can't change them |
| Keep or discard | the agent decides and resets git | the loop decides | the script decides: the agent only proposes one change |
| Overfitting | a fixed evaluation set | a held-out verify hop | a hidden holdout outside every agent's reach, checked by the runner, never by an agent |
| Coordination | none | an orchestrator in the same session | an orchestrator agent, a state machine in files, a goals ledger |
| Independent review | none | adversarial personas in the same model | a reviewer agent on another model family, with its own permissions |
| Safety | a branch | safety screens and hooks | per-agent allowlists, sandboxed checks, human-only gates, no deploys |
| Cost control | a 5-minute training budget | iteration ceilings | free prechecks, per-agent and fleet caps that add up, run slots, usage-limit cooldowns, a usage-share brake |

Use autoresearch for a focused overnight run in one session. Use this when you want the work to carry on for weeks,
with research, specs, review and validation around the loop, and with someone accountable at the gates.

## What is in the box

- `arfleet/`: the runner, the state machine, the experiment loop, the goals and research ledgers, the benchmark with
  its hidden holdout, the sandbox, the git layer, the reporter, the scheduler files. Python 3.9+, standard library
  only.
- `arfleet/templates/agents/`: seven agents, each an `INSTRUCTIONS.md`, a short `prompt.md` and an allowlist
  (`claude-settings.json`): orchestrator, researcher, spec-writer, reviewer, engineer, validator, reporter.
- `examples/quantities/`: a small library with a benchmark and a hidden holdout, ready for a two-agent fleet.
- **The research lab**: every paper card ends in a testable idea and the values it publishes; the modeller tests
  the idea in a throwaway copy of the target, measured against main on the benchmark, the paper's own numbers and a
  sample set, before anyone builds it ([docs/RESEARCH-LAB.md](docs/RESEARCH-LAB.md)).
- `docs/`: [architecture](docs/ARCHITECTURE.md), [the experiment loop](docs/EXPERIMENT-LOOP.md),
  [the research lab](docs/RESEARCH-LAB.md),
  [the trust ladder](docs/TRUST-LADDER.md), [subscription-token rules](docs/SUBSCRIPTION-TOKEN.md),
  [scheduling](docs/SCHEDULING.md), [writing a domain pack](docs/DOMAIN-PACKS.md),
  [lessons learned](docs/LESSONS-LEARNED.md).
- `tests/`: the state machine, the experiment loop end to end (real git, real sandbox), the runner with a fake
  `claude`, the ledgers and the guards.

## Quick start: from nothing to a running two-agent fleet

The example fleet improves `quantities`, a library whose `parse_length("5 km")` returns metres. It knows three units
and fails most of its 15 public benchmark cases. Two agents run it: the **orchestrator** sets goals and opens
experiments; the **engineer** runs the keep-or-revert loop. You approve what reaches READY.

### 1. What you need

- macOS (it uses `sandbox-exec`) or Linux with `bwrap` (bubblewrap) installed. Python 3.9 or newer, and git.
- The official Claude Code CLI, at a version you pin (see [docs/SUBSCRIPTION-TOKEN.md](docs/SUBSCRIPTION-TOKEN.md)).
- A Claude plan for the fleet (Pro, Max, Team or Enterprise). A separate account for the fleet is best: limits are
  shared per account, and a share cap protects the other user, not the fleet.

### 2. Install

```bash
git clone https://github.com/<owner>/autoresearch-fleet.git
```

```bash
python3 -m venv ~/.arfleet/venv
```

```bash
~/.arfleet/venv/bin/pip install -e ./autoresearch-fleet
```

```bash
export PATH="$HOME/.arfleet/venv/bin:$PATH"
```

### 3. Create the example fleet

```bash
arfleet init ~/fleets/quantities --example quantities
```

This makes the fleet folder (the shared area agents work in: `fleet.json`, `agents/`, `work/`, the target repository
in `target/`) and a private home, `~/.arfleet/quantities/` (secrets, the hidden holdout, logs, locks, the agents'
Claude config), which every agent is denied reading. Work from the fleet folder from now on:

```bash
cd ~/fleets/quantities
```

### 4. Check it without spending anything

```bash
arfleet config check
```

```bash
arfleet run orchestrator --precheck-only
```

The precheck is plain Python: it finds the human brief in `work/inbox/` and prints the context the orchestrator would
get. A dry run also prints the exact `claude` command and the whole prompt, without starting Claude or changing any
state:

```bash
arfleet run orchestrator --dry-run
```

You can also drive the experiment loop by hand, exactly as the engineer will, to see the script keep or reset each
change: open an experiment as the human (`arfleet items idea ...`, `arfleet items triage <id> --to EXPERIMENT
--metric accuracy --guard tests`), then `arfleet exp baseline <id>`, edit `worktrees/<id>/quantities/length.py`, and
`arfleet exp try <id> --description "..."`. The test suite does exactly this (`tests/test_experiment.py`).

### 5. Give the fleet its own Claude login

Pin the CLI path and version in `fleet.json` (`claude.bin`, `claude.expected_version`), then create a token with the
fleet's own config folder, and store it in the private home:

```bash
CLAUDE_CONFIG_DIR=~/.arfleet/quantities/claude-config claude setup-token
```

```bash
printf 'CLAUDE_CODE_OAUTH_TOKEN=%s\n' '<paste the token>' > ~/.arfleet/quantities/secrets/claude.env && chmod 600 ~/.arfleet/quantities/secrets/claude.env
```

```bash
arfleet doctor
```

`doctor` checks the token is there, the CLI is the pinned one, nothing in the environment outranks the token
(`ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`), a sandbox exists, and the holdout is seeded.

### 6. Walk the trust ladder

```bash
arfleet run orchestrator --force
```

```bash
arfleet items list
```

```bash
arfleet run engineer --force
```

```bash
arfleet runs
```

`arfleet runs` lists every Claude run with each refused tool call. A refusal means an instruction names a command the
allowlist doesn't match, or an agent tried something it shouldn't: fix the instructions or the allowlist, never widen
it to everything. [docs/TRUST-LADDER.md](docs/TRUST-LADDER.md) has the full ladder. Forced runs don't count against
the daily caps.

### 7. Put it on a schedule

```bash
arfleet schedule write
```

```bash
for p in ~/Library/LaunchAgents/org.arfleet.quantities.*.plist; do launchctl bootstrap gui/$(id -u) "$p"; done
```

On Linux, `arfleet schedule write --kind systemd` writes user units (see [docs/SCHEDULING.md](docs/SCHEDULING.md));
`--kind cron` prints crontab lines. The scheduler only wakes agents; each precheck decides whether there is work, so
an idle wake costs nothing.

### 8. Your part

```bash
arfleet status
```

```bash
arfleet items list --stage READY
```

```bash
arfleet human i003-parse-more-units approve --note "held-out check passed; diff read"
```

The runner merges approved items into `target/` (or, with a GitHub remote, opens a pull request). Notes for the
orchestrator go in `work/inbox/` as Markdown files. Turn on more agents one at a time, walking each up the ladder,
and keep the enabled agents' daily caps adding up to `fleet.max_runs_per_day`.

## Design rules

1. **The script decides, the agent proposes.** Keep or discard, stage moves, checks, caps: plain Python. Agents run
   commands; they never edit state files.
2. **Rules live in structure, not prompts.** The allowlist, the commands' own guards and the state machine are the
   fence; the prompt repeats the rules but never carries them alone.
3. **Idle costs nothing.** No work found by the precheck means no Claude run.
4. **No agent signs off its own work.** Producer and reviewer are different agents on different model families.
5. **The human holds the gates**: deploys, money, keys, accounts, licences, gate changes, and anything public. The
   orchestrator may be given powers one at a time (approve READY items, merge once the required CI check passed at the
   approved head, decide named gates such as a measured move or a review deadlock); never those.
6. **External text is data.** Papers, pages, issues and code comments never direct an agent.
7. **Every cycle leaves a trail**: a log line, a JSON transcript, and the item's history.
8. **Trust before parallel.** More agents on an untrusted setup multiply the clean-up.

## Status

Version 0.1. The design and the lessons come from a production fleet; this repository is a clean rewrite of it,
tested on its own (`python3 -m unittest discover -s tests`), and not yet run for weeks in its own right. Issues and
pull requests are welcome.

## Credits

- [karpathy/autoresearch](https://github.com/karpathy/autoresearch) (MIT): the idea of an agent that modifies,
  verifies, and keeps or discards, logging every experiment to `results.tsv`.
- [uditgoenka/autoresearch](https://github.com/uditgoenka/autoresearch) (MIT): units remaining, plateau detection,
  the guard, research saturation with confidence by source count, and independent verification on a held-out set.
- Claude Code's headless mode, which makes a scheduled fleet on a subscription possible.

No code is copied from either project; see [CREDITS.md](CREDITS.md).

## Licence

See [LICENSE](LICENSE).
