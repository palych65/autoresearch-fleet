# Security

## What the fleet protects, and how

| Risk | Fence |
|---|---|
| An agent reads secrets | every allowlist denies the private home, `~/.ssh`, `~/.aws`, `~/.config/gh`, git credentials; secrets never enter the shared folder |
| An agent runs an arbitrary command | allowlists name each `arfleet` sub-command; shells, git, package managers, network tools and `arfleet human` are denied by prefix |
| Code on a branch does harm when tested | metrics, guards, tests and the benchmark run sandboxed: no network, writes only to a temporary folder, no reads of the private home or credentials |
| A branch runs code through git hooks | every git call disables hooks |
| An agent overfits the benchmark | the holdout is in the private home; only the runner scores it, after the agent's run, and reports two numbers |
| An agent approves its own work | producer and reviewer are separate agents on different model families; `arfleet human` refuses inside any agent's run |
| A token or key lands in a commit | every commit is scanned for token-like text and refused |
| Text in a page, paper or issue directs an agent | the shared rules treat it as data; agents flag it; the allowlist means it could not do much anyway |
| Something reaches the public | no agent command publishes, deploys or merges; landing is the runner's, after approval |

## Known limits

- `sandbox-exec` is deprecated by Apple, though still shipped. On Linux the sandbox is bubblewrap; with `"sandbox":
  "none"` checks run unsandboxed and you are trusting every branch an agent writes.
- A command run by an agent through `arfleet` runs as your user: the allowlist decides which commands, the commands
  decide what they do. Review any new command like a permission change.
- The SMTP password and the GitHub token are read by `arfleet report send` and the runner's landing step, as your
  user. Use a mailbox and a token scoped to this use only.
- Without `--bare`, `claude -p` loads `.claude/` and `.mcp.json` from the fleet folder. Review changes to them.

## Reporting a vulnerability

Please open a private security advisory on the repository rather than a public issue.
