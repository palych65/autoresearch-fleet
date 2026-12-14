# Example pack: quantities

A deliberately small target for a first fleet. `quantities.parse_length("5 km")` returns metres, but the library
knows only metres, kilometres and centimetres written as a number, a space and a unit, so it passes 4 of the 15
public benchmark cases (26.7%).

| Part | Where it goes | What it is |
|---|---|---|
| `fleet.json` | the fleet folder | two agents on (orchestrator, engineer), five off; metrics `accuracy` and `doc_coverage`; guard `tests` |
| `target-src/` | `target/`, as a new git repository | the library, its tests, and the benchmark adapter and metrics under `bench/` (which agents may not change) |
| `work-seed/bench/cases/` | `work/bench/cases/` | 15 public cases |
| `work-seed/inbox/` | `work/inbox/` | the human's first brief for the orchestrator |
| `work-seed/research/QUESTIONS.md` | `work/research/QUESTIONS.md` | six starter research questions for the researcher |
| `work-seed/research/lab/SAMPLES.json` | `work/research/lab/SAMPLES.json` | 12 sample inputs the lab compares main and a lab copy on |
| `holdout-seed/cases/` | the private home's `holdout/cases/` | 8 held-out cases no agent can read |

```bash
arfleet init ~/fleets/quantities --example quantities
```

What a good month looks like: imperial units, unit words, separators and compound lengths; `accuracy` at 95 or more
with the held-out accuracy rising too; `doc_coverage` at 100. What a bad one looks like, and what the fleet refuses: a
lookup table for the public cases (the held-out check fails it), an edit to `bench/` (refused at commit), a new
dependency (`locked_files`).

The cases' references are unit definitions (the international yard and pound, SI), so a correct answer can pass
every one.
