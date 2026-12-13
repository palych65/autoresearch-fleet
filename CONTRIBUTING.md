# Contributing

Thank you for helping. A few rules keep the fleet trustworthy.

- **Standard library only.** The runner must install anywhere with a bare Python 3.9 and git.
- **Tests first.** `python3 -m unittest discover -s tests` must pass, on Python 3.9 and a current Python. A change to
  the state machine or the experiment loop comes with a test that would have caught the bug.
- **Rules live in code.** If a fix is an instruction an agent could skip, see whether it can be a refusal in a command
  or a check instead (docs/TRUST-LADDER.md, "Fix mistakes at the strongest layer").
- **Templates and allowlists change together.** `arfleet config check` (and `tests/test_templates.py`) fails when an
  instruction names a command its agent's allowlist doesn't allow.
- **Deny by prefix and by path**, never by a substring of the whole command line.
- **No secrets, no personal data.** `python3 -m arfleet scan . --pii` must print `clean`.
- **House style** for docs and templates: plain British English, short sentences, no em dashes.
- **A new lesson** from running a fleet is welcome in docs/LESSONS-LEARNED.md: what happened (with numbers), the rule,
  and where the code now enforces it.
