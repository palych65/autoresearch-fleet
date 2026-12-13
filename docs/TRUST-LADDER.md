# The trust ladder

Every new or changed agent climbs it before it runs unattended. Don't add agents, widen permissions or remove a human
gate until the current setup has proved itself in transcripts: more agents on an untrusted setup multiply the
clean-up.

| Rung | How | Move on when |
|---|---|---|
| 1. Precheck only | `arfleet run <agent> --precheck-only` | it finds work when there is work, and is IDLE otherwise, with the right reason |
| 2. Dry run | `arfleet run <agent> --dry-run` (prints the command and the prompt; no Claude, no state change) | the context holds what the instructions say it holds |
| 3. Static check | `arfleet config check` | every `arfleet` command the agent's instructions name is a real sub-command, matches its allowlist, and is not denied (the runner refuses to start while one doesn't) |
| 4. Forced cycle on real-looking work | `arfleet run <agent> --force [--item <id>]`, then `arfleet runs` | the output passes the reviewer and your own read of the transcript, with no refused calls |
| 5. Live, gated | `"enabled": true`, `orchestrator_powers` all false, so items stop at READY for you | two weeks of clean reports |
| 6. Live, wider | one power at a time: `approve_ready`, then `merge_when_ci_passes` | |

## Rules for climbing

- **Name fixture items like real ones.** Agents behave differently when they can tell they're being tested.
- **Change one thing at a time**: instructions, allowlist, model or config. Never mid-run, and never by the agent.
- **A refused call means a mismatch.** Either the instructions name a form the allowlist doesn't match, or the agent
  tried something it shouldn't. Fix the instructions or the allowlist. Never widen to `Bash(*)`.
- **Refusals don't stop at the end of the ladder.** In the reference fleet every agent's last forced run had no
  refusals, yet live runs produced 27 refusals in 109 runs. Review `arfleet runs --since <date>` weekly and fix the
  top three.
- **Before go-live, run every automatic check on a branch with no changes.** It must pass. Two checks in the reference
  fleet failed correct builds because they judged the whole tree rather than the diff.
- **Forced runs are not counted** against the daily caps, so the ladder doesn't use up go-live day.
- **Keep old versions** of instructions and allowlists in git so you can roll back.

## Fix mistakes at the strongest layer

When the same correction comes up twice, push it as high up this list as it will go:

1. **Impossible.** Deny rules, separate write areas, stage checks in the state machine, guards inside the commands.
2. **Fails automatically.** Checks that exit non-zero, run by the runner after the agent's run.
3. **Guidance.** `INSTRUCTIONS.md`, `prompt.md`. Useful but soft: agents can skip a line.
4. **Human review** of transcripts and the daily report. A note you keep writing belongs at level 1 or 2.
