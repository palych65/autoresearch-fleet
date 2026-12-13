# <Item title>

Item: <id>. Round: <N>. Written by <your agent name> on <YYYY-MM-DD>.

Changes since review r<N> (from round 1 on; delete this block in round 0):
- <issue of the last review, in a few words>: <what changed, or why not, with the evidence>.

## Summary
Three to six sentences: what changes in the target, why, and what its users will see. One idea per spec, small enough
to build and review in one round.

## Change
The exact change: which files, functions or modules of the target, which behaviour, and what stays the same. Name
anything a user or another program relies on that this touches.

## Evidence
What supports the change, each point with its source: paper cards (`work/research/literature/...`), research answers
(`work/research/answers/...`), insights (by id), benchmark cases (by id) and what they show, the issue or note that
raised it. Say what the evidence does not show.

## Method
The rule, algorithm or formula, written out so two engineers would build the same thing: every symbol and unit
defined, every constant with its source, the edge cases and what happens on bad input. Give one worked example with
real inputs and outputs that a reviewer can recompute by hand (a public benchmark case is a good choice).

## Expected effect
Which benchmark groups and outputs should move, in which direction, by about how much, and why (`arfleet bench cases`
lists the groups, outputs and cases). Every output you expect to move by more than `fleet.undeclared_move_pct` (10% by
default) must be listed in `expected_moves` below: an undeclared move fails the automatic checks. Say which metric or
goal this serves (`arfleet goals list`).

## Test plan
The tests to add or change, and what each would catch if the change were wrong. The checks against published values.
What the engineer must show in the build notes. No existing test may be weakened or removed.

## Gates
```json
{
  "new_dependency": false,
  "new_licence_paid_service_or_key": false,
  "changes_public_interface": false,
  "max_change_pct": 0,
  "new_domains": [],
  "doc_links": [],
  "expected_moves": [
    {"metric": "<group, output path, case id or *>", "direction": "up", "max_pct": 15}
  ],
  "docs_only": false
}
```
Keep the JSON block directly under the heading. Every key is required except `doc_links`.
- `new_dependency`: true if the change adds a package, library or tool the target doesn't use yet. The human decides
  before anything is built.
- `new_licence_paid_service_or_key`: true if it needs a new data or software licence, a paid service, an account or a
  key. The human decides before anything is built.
- `changes_public_interface`: true if a user or another program would see a different interface (names, arguments,
  formats, command-line options, outputs). The human decides before anything is built.
- `max_change_pct`: your ESTIMATE of the largest change, in %, of any benchmark output. It is recorded, not gated: the
  human is asked on the MEASURED change at CHECKS when it exceeds `fleet.human_change_pct`.
- `new_domains`: every new host the target's runtime code would call or load from. Bare lower-case host names.
- `doc_links`: every new host named only in documentation (the paths `target.doc_paths` lists in `fleet.json`), never
  one runtime code calls. A host goes in one list, never both.
- `expected_moves`: one entry per group, output or case you expect to move. `metric` is a group name, an output path, a
  case id, or `*` for all; `direction` is `up`, `down` or `any`; `max_pct` is the largest move you expect. Use `[]`
  when nothing should move.
- `docs_only`: true only when no output of the target can change.

An honest gate is the point of this section. A gate left false to avoid the human is the worst fault a spec can have.

## References
One line each, starting with `- `. Every line has a URL, a DOI or an arXiv id: `arfleet items submit-spec` refuses a
line without one. Cite only what you opened.
- <Author or organisation>, <title>, <year>. <its URL, its DOI, or its arXiv id written arXiv:NNNN.NNNNN>
