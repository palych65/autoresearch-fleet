# The research lab

The research agents work from published science as well as from competitors. Every paper they read ends in something
testable, and the modeller tests it against the live target before anyone spends time building it.

```
research questions (the orchestrator keeps 3 to 8 open, aimed at where the target is weakest)
   -> papers: the researcher cards each one that matters; every card ends with
        a TESTABLE IDEA     "change <part of the target> to the paper's method; expect <effect>"
        PUBLISHED VALUES    what the paper reports for named inputs -> benchmark case leads for the validator
   -> a HYPOTHESIS in the ledger (arfleet lab hyp-add)
   -> a LAB: the modeller builds the method into a throwaway copy of the files it changes; a script runs that copy
      and main on the same inputs, one change at a time, and logs every try
   -> a VERDICT in a written report: supported, refuted or inconclusive
   -> supported: an IDEA with the lab report as its evidence, ranked ahead of untested ideas. It still goes through
      spec, review, build and the held-out check. The lab is evidence, not approval.
```

## 1. Questions

`work/research/QUESTIONS.md`, one open question per line (`- [ ] <question>`), written and ticked by the
orchestrator. `research.questions_min` and `questions_max` (3 and 8) bound the list; the orchestrator wakes when it
falls below the minimum. A domain pack can seed the first questions (the example ships six). On its first run with an
empty list, the orchestrator reads the existing cards, studies and profiles, pulls out their testable ideas, and
writes the questions, so the lab has work straight away.

## 2. Papers

Between its scans (`research.literature.days`), the researcher takes turns between competitor research and one
research question, at most every `research.between_hours`. For a question it searches papers from the last
`research.lookback_years` (OpenAlex, arXiv, Crossref; keyless) and writes a card for each one that matters. Every card
must end with two sections, or `arfleet research card-check` and `research done --card` refuse it:

- `## Testable idea`: one statement, or "none" with the reason;
- `## Published values`: each value the paper publishes for a named input the target also handles, with its units
  and table or page, or "none".

Each testable idea goes in the ledger (`arfleet lab hyp-add`, with the card as evidence). Each published value
becomes a line in `work/validation/CASE-QUEUE.md` (`arfleet research case-lead`), so the validator can grow the
benchmark from published references.

## 3. The lab

When no spec is waiting, the spec writer (the modeller) opens a lab on an open hypothesis:

```
arfleet lab new h004 --slug wind-curve --file src/damage.py --by spec-writer
```

copies only those files from main into `work/research/lab/<lab>/files/`. The modeller edits the copy to the paper's
method and puts the paper's own numbers in `POINTS.json`. Then, one change per run:

```
arfleet lab run L003-wind-curve --description "the paper's curve for the wind term" --guard
```

The script builds a temporary tree (main with the lab's files laid over it), runs it and main through the benchmark
adapter on the same inputs, and compares:

- the **public benchmark**: the cases the copy gets right that main gets wrong, and the reverse;
- the **paper's own numbers**: whether the copy reproduces them while main does not;
- the **samples** (`lab.samples`, a JSON list of inputs): what would change, and by how much;
- with `--guard`, whether the target's guards pass on the copy.

Every run is written by the script, not the agent: `runs/run-NN.json`, a row in `results.tsv`, and `RESULTS.md`. A lab
has at most `lab.max_runs` runs.

## 4. The verdict

`REPORT.md` (Hypothesis, Prototype, Results, Verdict, Next) and at least one run, then:

```
arfleet lab close L003-wind-curve --verdict supported --by spec-writer
```

| Verdict | When |
|---|---|
| supported | a benchmark case or a paper point the copy gets right and main gets wrong, no case worse, the guard passing |
| refuted | the method makes things worse, or does not reproduce the paper's own numbers |
| inconclusive | nothing measurable either way. A big change with nothing to measure it against is inconclusive, not supported |

The command refuses `supported` when nothing measured supports it. A supported lab files the idea itself, with the
report as its body and `evidence` pointing at the lab; the orchestrator ranks such ideas ahead of untested ones.

## Safeguards

- Lab copies run sandboxed: no internet access, and no writes outside a temporary folder.
- They never see the hidden holdout (only public cases are used) and never reach the real target: the temporary tree
  is thrown away after each run, and nothing in a lab is ever committed.
- Only the script writes results: the allowlists deny agents `PLAN.json`, `runs/`, `results.tsv` and `RESULTS.md`.
- Only the script changes the hypothesis ledger; the researcher and the orchestrator add to it through
  `arfleet lab hyp-add`.

## Settings

```json
"research": {"questions_min": 3, "questions_max": 8, "lookback_years": 3, "between_hours": 3},
"lab": {"max_runs": 12, "max_open": 2, "min_report_chars": 600, "samples": "work/research/lab/SAMPLES.json"}
```

The lab needs `bench.command` (the adapter that runs the target on inputs): the same one the benchmark uses.
