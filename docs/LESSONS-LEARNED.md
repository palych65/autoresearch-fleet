# Lessons learned

These come from the fleet this project was rewritten from: six headless agents improving an open-source engine on one
always-on Mac, from its go-live in early December 2026. An orchestrator, a literature agent, a spec writer, a reviewer
on another model family, an engineer and a validation agent; one shared run slot, hourly wakes, daily caps, and every
change stopping for a human before it reached the repository. Counts are from its first eight days: 122 run
transcripts, 68 item histories, the orchestrator's plans and reports, and the human's replies.

Each lesson says what happened, the rule we took from it, and where this repository now enforces it. Where a rule could
be made structural, it was: most of these are in code, not in prompts.

The numbers in brief: 122 runs, about 210 dollars notional, no crashes or timeouts, 33 refused tool calls, one
usage-limit pause, 7 pull requests merged in the first full week, 68 items filed and 8 delivered.

## Capacity and pacing

### 1. Per-agent daily caps must add up to the fleet cap
At go-live the fleet cap was 6 runs a day, but the agents' own caps summed to 10. On day two the agents' caps bound
(the spec writer idled 14 times "has had its 1 run today" with six items waiting for it); on day three the fleet cap
bound (72 idle cycles in a day). Raising the fleet cap alone changed nothing. When both were raised together, to 24 and
a set of agent caps summing to 24, runs went from 5 or 6 a day to 14 to 18.
**Rule.** Size the agents' caps first and make them add up to the fleet's.
**Here.** `arfleet config check` warns when the enabled agents' caps don't add up to `fleet.max_runs_per_day`.

### 2. Small, gated and slow is safe, and slow
One run at a time, hourly wakes, small caps and a human approval at every stage gave seven pull requests in the first
full week, two of them fixes the human made outside the fleet. The single run slot was busy under 9% of each day:
compute was never the limit.
**Rule.** Start gated, but know what it costs. Widen one thing at a time once the transcripts are clean.
**Here.** The trust ladder ends with optional powers (`approve_ready`, `merge_when_ci_passes`); the experiment path
skips the spec and review stages for changes a metric can judge.

### 3. Agent work took hours; items waited days
For the items that reached approval in the first full week, the agent stages took 1.9 to 2.4 hours of a 152 to 195
hour lead time, about 1%. Waiting for a spec slot took 43% to 59% of it, and waiting on the human 40% to 55%.
**Rule.** Measure lead time per stage before tuning any agent. Add capacity where the queue is.
**Here.** `arfleet report stats` gives hours per stage from the item histories; the orchestrator's context shows each
agent's queue against its cap.

### 4. One role was the bottleneck while the others idled
The spec writer hit its cap every day for six days (56 idle cycles at its cap) while the engineer logged 65 idle
cycles with nothing to build. The spec writer's second duty, studying other projects twice a week, never ran once.
**Rule.** Set caps from queue depth, not from a guess at each role's share. A role with two duties needs a reserved
slot for the second, or it won't happen.
**Here.** The orchestrator's context has `queues` (waiting items, runs today and cap per agent) and its weekly plan
names the bottleneck; scheduled work has its own once-a-day slot per mode.

### 5. Scheduled background work took the runs pipeline items needed
The validation agent spent one of its three daily runs on a background comparison just before two branches arrived;
a third branch then waited 20 hours overnight. The literature agent ran 5 times in nine days for 11 paper cards and
one idea.
**Rule.** Pipeline items come before scheduled work within an agent's cap. Measure the yield of each scheduled
activity and slow or drop the low-yield ones.
**Here.** Every precheck looks for pipeline items first; research modes stop when saturated.

### 6. The human's go-aheads bypassed the work-in-progress limit
Approvals on day one and an item moved "ahead of the limit" kept the spec stage at 5 to 7 items against a limit of 3
for four days, and the items the human actually expected stayed parked. At the end of the week the human asked why so
little had been done.
**Rule.** Items the human adds count against the same limits. When asking for a go-ahead, say what it displaces and
when the displaced work will start. Report progress against what the human expects, not only against the backlog.
**Here.** The orchestrator's plan has to say what each go-ahead displaces.

### 7. Idea intake outran delivery about five to one
68 items in nine days (28 filed by the agents themselves while doing other work), 8 delivered, 42 (62%) parked. The
cap of 10 ideas per agent per day never came close to binding.
**Rule.** Cap intake by backlog size, not per agent per day, and have the orchestrator decline or merge low-value
ideas instead of parking them.
**Here.** `fleet.max_backlog`: agents' new ideas are refused while the backlog is full; an idea with an existing
item's title is not filed twice.

### 8. Forced test runs counted against the live cap
The trust ladder's 13 forced runs used up go-live day's cap, so the go given that evening meant no work until the
next morning.
**Here.** Forced runs are counted separately and never against the daily caps.

## The orchestrator

### 9. An orchestrator that ran once a day delayed every decision by a day
Its cap was raised to 3 a day, but its precheck still said "already ran today": it ran 10 times in nine days and
logged 45 idle cycles while errors, decisions or the human's notes waited. Items in ERROR waited 15 to 22 hours for it.
**Rule.** Wake the orchestrator on change, not on the calendar.
**Here.** It runs whenever something it decides on changed (ideas, errors, blocks, READY items, the human's notes,
goal readings), and idles only when nothing has changed since its last run.

### 10. Decisions batched into a weekly report waited days
Items reaching READY early in the week waited 28 to 74 hours for the weekly report; the human then approved ten
decisions in one reply, including one the orchestrator had advised against. A decision sent the same day was applied
within the hour and built 43 minutes later.
**Rule.** Send decisions as they arise, numbered, each with its exact reply. Keep the weekly report for trends.
**Here.** The reporter's daily email lists every waiting decision with the exact `arfleet human ...` command.

### 11. A short reply can approve less than the recommendation said
The orchestrator recommended "approve option A, and build on the other item's branch"; the human replied "1 A". The
spec's own condition (start only after the other item merges) stayed in force, so the engineer spent three runs on it
and the item went to ERROR. Another reply, "3 done", matched no decision; the orchestrator rightly asked again.
**Rule.** Write into the item everything a decision changes at the moment it is applied. Ask back any reply outside
the grammar. Offer a two-part recommendation as two decisions.
**Here.** Human decisions are explicit commands with a stage (`human <id> approve --to BUILD`), and approvals that
would be ambiguous are refused until the stage is named.

## Blocked work and stuck detection

### 12. An item an agent can't build burned three runs before ERROR
Five items reached ERROR in the first week, after 18 runs with no progress: one needed a change to the fleet's own
tooling, which agents may not edit; two needed a data build with a shell, network access and secrets; one was
specified to wait for another item to merge; one needed a gate list only the human may edit.
### 13. Agents knew they were blocked on the first run
In all five, the first no-progress run's final message already named the blocker and the step that would clear it; on
one day all six of the engineer's runs went to two items it had said it could not build. The agents did not game the
failing checks: the engineer left a link in place that it could have deleted to pass.
**Rule.** Give agents a "blocked" verb with a reason and an owner. Keep the three-strike rule only as a backstop.
Making honest escalation cheap is what keeps agents from gaming checks.
**Here.** `arfleet items blocked <id> --why needs-tool-change | needs-secret-or-network | needs-item | needs-human |
spec-wrong`. The item leaves at once; `needs-item` is released automatically when the other item lands; the first two
reasons are session work that only the human clears.

### 14. Exit code 0 is not progress
All 122 runs exited 0, with no timeouts and no API errors, yet 18 of 109 live runs changed nothing (15 of the
engineer's 26).
**Rule.** The health signal is a state change, not the process exit.
**Here.** Stuck detection compares the item's stage and round (for an experiment, the tries recorded) before and
after each run.

### 15. A quarter of the work was the human's own sessions, with no queue for it
Of 344 history entries, 84 were written by sessions the human ran: every merge and deploy, two browser checks, a
rebuild of one item on another, gate edits, two data builds, and three fixes to the fleet's own tooling. Chores and
decisions shared one queue.
**Rule.** Model session work as its own queue with a ready-to-run brief, separate from decisions. Count the human's
time as part of the fleet's capacity: a gated fleet is not autonomous, and its first weeks surface tooling faults
faster than one person fixes them. At triage, an item whose change lies outside the agents' write area is session
work, never a build.
**Here.** BLOCKED with `needs-tool-change` or `needs-secret-or-network` is that queue; the report lists each with its
detail and the command that releases it.

### 16. Approving a parked item sent it to its stored next stage
An item parked for the human early in its life kept "next stage: SPEC" after its spec was approved and built; approving
it would have restarted the spec. A session closed it another way, and the engineer warned twice that the three-strike
rule would send another item back to SPEC wrongly.
**Here.** The stage an approval leads to is recorded when the item is parked, by the transition that knows it; an
approval that would send an item with an approved spec back to SPEC is refused unless the human names the stage.

## Gates and approvals

### 17. Gate changes need the human's explicit word
Each edit to an item's gates was made only after a human answer that named it.
**Here.** Only `arfleet human <id> preapprove --gates ...` clears a gate, and every `arfleet human` command refuses to
run inside an agent's run. `config check` refuses any orchestrator power over gates, deploys, money, keys, accounts
or licences.

### 18. A relative-change gate fired on estimates
The gate "results move more than 25% for many cases" sent 7 of 8 method specs back to the human, who waited 26 to 27
hours each time. Spec writers can't run the code, so the gate fired on estimates: one tripped it, yet the measured
build moved nothing more than 23.6%. On a quantity near zero it read 4,900%. The human was asked twice: on the
estimate, then again on the measurement.
**Rule.** Gate on measured numbers. Pair relative thresholds with absolute ones. Let one decision stand.
**Here.** The spec's `max_change_pct` is recorded but parks nothing; after the checks, benchmark moves over
`fleet.human_change_pct` and over `fleet.human_change_abs` park the item once.

### 19. Release groups deadlocked
A release was to ship whole. One item in it was specified to start only after another merged; that other item was
approved but could only be pushed when the whole group was approved, which included the first. 52 hours later neither
had moved, and the dependent item went to ERROR.
### 20. Splitting items quietly grew the release group
The planned five-item release grew to seven in a week because one item was split in three, each split needing its own
spec rounds and its own decisions. Then the first item shipped alone anyway, and "one release a month" became four
deploys in seven days.
**Rule.** Fix a group's scope when it is formed; a split goes to the next release unless the human moves it. Prefer
shipping singly, behind a flag if need be.
**Here.** Dependencies are explicit (`depends_on`, cycles refused) and hold an item without spending runs. A release
group merges together except a member another member depends on, which lands first. Only the orchestrator sets a
release, at triage; new ideas never inherit one.

### 21. Keep the decision log honest
Every human transition in the histories quotes the human's words and says how they arrived. A session that fixed a
defect added a note rather than use the resume command, because that would have recorded its own judgement as the
human's.
**Here.** Histories record the actor of every move (agent, runner, human). Sessions add notes; human verbs are for the
human's own word, with it quoted in `--note`.

## Checks

### 22. The domains check counted documentation links as runtime calls
Three builds failed on hosts that were not new runtime calls: XML namespace names, hosts the main branch already named,
and documentation links. It was fixed twice: first by comparing with every host on main and ignoring namespaces, then
by classing each changed file by its path (documentation, builder or runtime) with a separate `doc_links` list in the
spec.
**Here.** The `domains` check classes files by `target.doc_paths` and `target.build_paths`, ignores hosts main already
names, and accepts a host only in `new_domains` (runtime) or `doc_links` (named only in documentation).

### 23. Checks must judge the change, not the whole tree
Two checks failed correct builds by judging what was already on main: a reference check re-checked every reference in
a document, and the domains check above.
**Rule.** Every check runs on the diff against main. Before go-live, run every check on a branch with no changes: it
must pass.
**Here.** The secrets and house-style checks read only added lines; the domains check only changed files.

### 24. Parallel branches collided at merge time
Two approved items edited the same lines; the second had to be rebuilt on the first before it could merge. A third
conflicted with one of them in the changelog only.
**Rule.** Re-check a branch against current main when it lands. Write changelog entries at release time, not in every
branch.
**Here.** Landing tries the merge first; a conflict sends the item back to BUILD with a note, and the engineer
brings the branch up to date with `arfleet repo update`. There is no per-branch changelog check by default.

### 25. The headless UI check covered too little
On the first UI item a person's browser check found a popup still showing old values after the view changed, after
review and every automatic check had passed. On the second, the automatic check exercised only two of the layers the
item added.
**Rule.** A headless UI check must drive every control the item adds and assert on what is drawn. Until it does, keep a
human browser check as an explicit gate for UI items, and let a "not run" finding hold the item.
**Here.** `pipeline.human_final_kinds` reserves final approval of chosen kinds to the human.

## Benchmarks and validation

### 26. A small benchmark invites overfitting; keep a holdout out of reach
After eight days the public benchmark scored 4 cases (8 by day nine). Filling the holdout was left to the validation
agent, which never got to it: it held 0 cases.
**Rule.** Seed the holdout by hand at setup, and keep it where no agent can read it.
**Here.** The holdout lives in the private home; only the runner scores it, after the agent's run; an experiment whose
working metric rose while the held-out metric fell, or did not move, goes to ERROR. `arfleet doctor` warns while the
holdout is empty, and the held-out check fails rather than pass blind.

### 27. Seeded cases were mostly wrong, and a scoring change looked like progress
The reviewer rejected 5 of 9 seeded cases on day one; two band cases could not be passed by a correct answer of zero.
A change in how band cases were scored moved one score from 92.44 to 100 with no code change, and the weekly report
could only say "likely reason, not checked".
**Rule.** Review every case before it counts, and check that a correct answer can pass it. Version the scoring and
mark the history when it changes.
**Here.** Unreviewed cases are scored but count in neither the scores nor the gate; a case is reviewed by someone other
than its author.

### 28. Peer ratings are not truth
About ten published company reports gave one usable comparison in a week; the engine came out at about a quarter of
that company's figure, cause not established. Most reports had no table to compare with.
**Here.** Peer sets are compared and summarised, never scored and never part of the gate.

## Permissions

### 29. Deny rules matched on substrings refused harmless reads
27 refusals in 109 live runs after a clean trust ladder. 17 of all 33 were read-only searches refused because the
pattern or a file name contained a denied word or character: ten times the name of a deployment tool that is also the
name of its config file, then a package manager's name, "~", "$", a quote before "/", and "..". The same refusal came
back seven times in three agents. Five more were compound commands, two were `--help` on allowed scripts.
**Rule.** Deny by command prefix and by path, never by a substring of the whole command line. Give agents a read-only
search tool rather than shell grep. Allow `--help`. Review refusals weekly and fix the top three.
**Here.** The templates deny by prefix (`Bash(git:*)`) and path, allow each command in a form that also matches
`--help`, and tell agents to use the Grep tool; `arfleet runs` lists every refusal.

### 30. Denying the agents' config folder hides their own spilled output
An agent was refused a read of a file in its own CLI config folder: where the CLI had saved a large tool result.
**Rule.** Keep tool output small (paging, `--max`), or allow reads of the spill folder.
**Here.** The shared rules tell agents to ask for less; the private home stays closed.

### 31. Docs-site navigation text is not an injection attempt
One flag in the first week: a docs site's `llms.txt` index and its "use our search API" text. It cost an idea, a flag,
one of ten decisions in the weekly report and a standing rule.
**Here.** The shared rules say that navigation text a site shows every visitor, asking nothing beyond using that site,
is noted in one line, not flagged.

## Subscription and usage

### 32. `--max-budget-usd` is not the brake on a subscription
Per-run caps of 15 to 25 dollars were never approached: the dearest run was 5.16 dollars notional, the mean 1.71. The
working brake was the usage probe (every 20 minutes, a small model) against a 75% share cap on the account.
**Here.** The runner doesn't pass `--max-budget-usd`. It brakes with prechecks, caps, run slots, cooldowns and the usage
probe (docs/SUBSCRIPTION-TOKEN.md).

### 33. On a shared account the brake works one way
The fleet idles while the shared account is at 75% or more. One evening the other user of the account took the
five-hour window to 100% while the fleet had been idle for eight hours; all six agents then idled for about three and a
half hours. The fleet's own seven-day use was 33%.
**Rule.** A share cap protects the other user, not the fleet. For predictable throughput give the fleet its own
account.

### 34. Fable runs headless, but check first
On the reference fleet's account a Fable model ran headless with no consent prompt; the old pinned CLI logged
an unrecognised-model warning but ran it. Some accounts get a consent prompt nobody can answer in a headless run.
**Here.** `config check` warns for every Fable model; probe it with a forced dry cycle first.

### 35. Review effort went to specs, not code
28 spec reviews against 6 code reviews. Only 3 of 14 specs passed first time; the code CHANGES verdict listed one
major. The reviewer was the dearest agent: 47% of the notional spend.
**Rule.** Put review effort where defects are found, the spec. Check specs mechanically first.
**Here.** `submit-spec` refuses a spec with missing sections, bad gates JSON, unsourced references or em dashes before
any reviewer sees it; `pipeline.code_review` can be turned off for changes that follow a detailed approved spec.

## Process

### 36. Work done outside the pipeline came back as duplicates
Two fixes the human merged by hand came back four days later as ideas from the repository watcher; five of the eight
declined items were duplicates. A terminal DONE stage had to be added three days after go-live.
**Here.** DONE exists from the start (`human <id> done`); duplicate titles are refused.

### 37. Documentation drifted from config within three days
The fleet's README still said 6 runs a day after the cap went to 24.
**Rule.** Docs point to config instead of repeating numbers.
**Here.** `arfleet status` prints the live caps and models.

### 38. Route notices by role, not by an id copied into a brief
A notice meant for the session coordinating the fleet went to another session, because its id had been copied into a
brief by mistake.
**Rule.** Keep one registry of which agent or session owns which role, and route through it.
