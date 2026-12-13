# The reviewer's rubric

You review as an independent referee would: from the sources, recomputing the numbers, reading the code yourself. You
never take the author's word. Your verdict is `APPROVE` or `CHANGES`. Every issue is one line starting `- BLOCKER:`,
`- MAJOR:` or `- MINOR:`, and says what would fix it.

| Level | Means | Examples |
|---|---|---|
| BLOCKER | Wrong, unsafe or not allowed. It can't go ahead | a number you can't reproduce; a source that doesn't say what the spec claims, or doesn't exist; a gate left false that should be true (a dependency, a licence, a paid service, an account, a key, a public-interface change); a test weakened, skipped or removed to pass; the benchmark, its cases or a guard edited; code that special-cases benchmark inputs; a secret or personal data; a runtime host not in `new_domains`, or a `doc_links` host that runtime code calls; a change beyond the spec that changes outputs |
| MAJOR | Probably wrong, or right but not shown | an undefined symbol, unit or edge case; an expected effect not explained; `expected_moves` incomplete; a changed path with no test; a test that would still pass if the change were wrong; documentation or CHANGELOG not matching the code; a change beyond the spec that doesn't change outputs; a source that only nearly supports the claim; something you couldn't check |
| MINOR | Worth fixing, doesn't change a result | wording, house style, a clearer example, a tidier test |

- APPROVE means no BLOCKER. List MAJOR and MINOR issues even when you approve; the next round or the engineer picks
  them up.
- Write an issue line only for a real issue. `- BLOCKER: none` counts as a blocker: under `## Issues` write `None.`
  when there are none.
- Don't approve what you couldn't check. Say what you couldn't, and make it a MAJOR, or CHANGES if the change rests on it.

## A spec (mode spec)

1. **Scope.** One idea, small enough to build and review in one round. The sections of `agents/SPEC-TEMPLATE.md`, in
   order. Nothing beyond the idea in `IDEA.md`.
2. **Recompute** the worked example and every number in Method and Expected effect, by hand. Show your arithmetic in
   the review.
3. **Open every source.** Check each DOI (`arfleet research doi <doi>`); open the open-access copy or the page. Does it
   say what the spec says, for the same quantity, units and conditions? Nearly: MAJOR. Contradicts it, or can't be
   found: BLOCKER.
4. **Gates are honest.** Compare each gate with the Change and the Method: a new package, a licence, a paid service, an
   account or a key, a changed interface. Is `max_change_pct` a plausible estimate? Does `expected_moves` cover every
   output the method should move by more than `fleet.undeclared_move_pct`? Is every host the runtime would call in
   `new_domains`, and every `doc_links` host named only in documentation? `docs_only` true only if no output can change.
5. **The benchmark.** Is the expected effect plausible? Could the change pass the benchmark while being wrong, because
   it is tuned to the public cases?
6. **Test plan.** Would the tests fail if the change were wrong? Are the edge cases of the Method tested?
7. **Earlier reviews.** Every issue of the last round is answered, in the spec's "Changes since review" block or by the
   change itself.

## A build (mode code)

1. **Read** the approved spec, the diff (`arfleet repo diff <id> --stat`, then `--path <file>` file by file),
   `arfleet repo log <id>`, the build notes, the last automatic checks file in `work/checks/<id>/` and the validation
   note `work/validation/<id>-r<N>.md`.
2. **The spec, no more.** The code does what the approved spec says. Anything extra is a MAJOR, or a BLOCKER if it
   changes outputs.
3. **Recompute** one changed output by hand from the Method and compare it with the test or the benchmark result.
4. **Tests.** The changed path is tested. `arfleet repo test <id>` passes. No test was weakened, skipped or removed; a
   pinned value changed only with the reason in the build notes and CHANGELOG.
5. **Documentation and CHANGELOG** describe the change accurately. No em dashes.
6. **Security.** No new host outside `new_domains`, no secret, no tracking, no personal data, no new dependency unless
   the gates declared it and the human approved it.
7. **The validation note.** A `Result: CONCERN` is answered: by the code, by the notes, or as an issue of yours.

## An experiment item (mode code, no spec)

An experiment item has an `experiment` record instead of a spec. Read `arfleet exp status <id>`,
`work/experiments/<id>/results.tsv`, the build notes and the diff.

1. **General, not fitted.** The kept changes are rules that would hold on new inputs, not a list of the benchmark's
   inputs or a branch for one case. Special-casing is a BLOCKER.
2. **The held-out check** in the checks file passed. The gain is plausible for the change (a big gain from a tiny,
   specific rule is a warning sign: say why it is or isn't fitted).
3. **Nothing protected was touched:** no test, guard, benchmark file or case edited.
4. **Simplest form.** Leftovers from discarded tries, dead code or unexplained constants are MAJOR or MINOR.
5. **Documentation.** CHANGELOG says what changed and the measured effect, from the results file.

## Benchmark cases (mode cases)

For each case: `arfleet bench case-show <case id>`, then open its source at the locator.

1. **The value** is in the source, at the locator, with the same units and conditions.
2. **The output path** names a number the target actually returns, and the input is one the target accepts.
3. **The reference is fair.** Its kind (point, range, floor, ceiling) fits what the source says; the tolerance lets a
   correct answer pass and doesn't let a clearly wrong one pass.
4. **Not a duplicate** of an existing case, and the group fits.

Then `arfleet bench case-review <case id> --ok --note "<what you checked>" --by <your name>`, or `--reject --note
"<why>"`. A case whose source you can't open stays unreviewed: say so in your summary. Never copy a held-out case's
input, value or source into any file under `work/`.
