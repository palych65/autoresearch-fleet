# Running on a subscription token

The fleet runs the official `claude` binary in headless mode (`claude -p`) with a long-lived token from your Claude
plan. These rules come from the Claude Code documentation and from what went wrong in the reference fleet. CLI
behaviour and plan terms change: check the current documentation before relying on any version-specific detail. This
is not legal advice.

## The token

- Use a separate Claude account for the fleet if you can. Usage limits are per account; a share cap
  (`fleet.max_account_utilization`) protects another user of the account from the fleet, not the fleet from them.
- Create the token with the fleet's own config folder: `CLAUDE_CONFIG_DIR=<private home>/claude-config claude
  setup-token`. It opens the browser flow and prints a token valid for a year; nothing is saved.
- Store it in `<private home>/secrets/claude.env` as `CLAUDE_CODE_OAUTH_TOKEN=...`, mode 600. Every agent's allowlist
  denies reading the private home.
- Note the issue date: the token expires after a year.
- The token can only make model requests: no claude.ai connectors and no Remote Control. Locally configured MCP
  servers still work, but prefer your own scripts behind `arfleet` commands.

## Keep the token in charge

- `ANTHROPIC_API_KEY` and `ANTHROPIC_AUTH_TOKEN` outrank the subscription token, and in `-p` mode an API key in the
  environment is always used. The scheduler's job script unsets them, and the runner refuses to start a run while
  either is still set. A stray key is the usual cause of surprise 429s or "credit balance too low".
- Keep `apiKeyHelper` out of every settings file an agent loads (`arfleet config check` refuses it).
- The runner passes the token to `claude` through a pipe (`CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR`) by default,
  rather than in the environment: on macOS another process of the same user can read a process's start-up
  environment. Set `claude.token_delivery` to `env` if your CLI version does not support the descriptor.

## Never use --bare

Bare mode does not read `CLAUDE_CODE_OAUTH_TOKEN`, so a bare run on a subscription fails to authenticate. The
documentation has said bare may become the default for `-p` in a future release. So:
- pin the CLI: `claude.bin` and `claude.expected_version` in `fleet.json`, and `DISABLE_AUTOUPDATER=1` (the job script
  and the runner set it);
- read the changelog before every upgrade, re-run the trust ladder's dry runs on the new version, then update
  `claude.expected_version`. The runner refuses to start on any other version.

## Every run

- `--permission-mode dontAsk` (a run with no mode set can start in `auto`) and `--permission-prompts none` (nobody can
  approve, so Claude stops retrying denied calls).
- `dontAsk` still allows reads in the working folders and the read-only command set: **deny rules are what keep reads
  out of secrets**.
- Without `--bare`, `-p` loads the project's hooks, skills, `CLAUDE.md` and `.mcp.json`, even in an untrusted folder.
  Treat the fleet folder's `.claude/` and `.mcp.json` as part of the fence and review any change to them like a
  permission change.
- stdin is closed: `claude -p` appends piped stdin to the prompt.
- Full model ids from `fleet.json` (`claude-opus-5-5`, `claude-sonnet-5-5`, `claude-haiku-5-5`), never aliases, so
  behaviour doesn't shift under you.
- **Fable models.** Some accounts get a usage-credits consent prompt for them, which nobody can answer in a headless
  run. On the reference fleet's account Fable ran headless with no prompt, but an old pinned CLI warned about the
  model name. Probe a Fable model with a forced dry cycle before giving it to an unattended agent.
- Hard timeout per agent (`max_run_minutes`): SIGINT first (it ends the turn cleanly), then SIGTERM, then SIGKILL.
- Don't set `CLAUDE_CODE_RETRY_WATCHDOG=1` under a hard timeout: it retries 429s indefinitely (the runner unsets it).

## Brakes, because there is no per-run spend cap

`--max-budget-usd` is not enforced on a subscription token, so the runner does the braking. In order:

1. **Prechecks.** No work, no Claude.
2. **Batch sizes** in the context (`papers_per_run`, `tries_this_run`): short, restartable runs.
3. **Hard timeouts.**
4. **Agent locks**: never two runs of the same agent.
5. **Run slots**: at most `fleet.max_parallel` Claude runs at once across the fleet. Stagger wake minutes.
6. **Daily caps that add up.** Each agent's `max_runs_per_day`, and `fleet.max_runs_per_day`, which must equal the sum
   of the enabled agents' caps. In the reference fleet, raising the fleet cap alone did nothing.
7. **Usage-limit cooldowns.** When a run stops on "You've hit your ... limit, resets 3:45pm", the runner parses the
   reset time and every agent on that model family idles until then (session and weekly limits apply to all
   families; the Opus or Sonnet limits only to that one). One notice, not one per cycle.
8. **The account's share.** Every `usage_probe_minutes` the runner asks a small model for one word with
   `--output-format stream-json` and reads the `rate_limit_event`: while any window is at
   `max_account_utilization` or more, the fleet idles.
9. **A notional weekly budget**: the sum of each run's `total_cost_usd` (a client-side estimate), as a gauge.

## Which allowance `claude -p` uses

A separate monthly allowance for `claude -p` was announced for June 2026 and then paused; as of late 2026, `-p` usage
draws on the normal subscription session and weekly limits. Re-check Anthropic's support article on using the Agent
SDK with a Claude plan before sizing a fleet. Subscription OAuth is meant for ordinary use of Claude Code; for business
automation running round the clock, decide deliberately which plan the fleet's account is on, and read the current
terms.
