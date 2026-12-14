"""arfleet: the one command line for the fleet, its agents and its human.

Agents call only the sub-commands their allowlist names (agents/<agent>/claude-settings.json), each exactly as its
INSTRUCTIONS.md commands table writes it. `arfleet human ...` refuses to run inside an agent's run.
Run `arfleet <group> -h` for each group's commands.
"""
from __future__ import annotations

import argparse
import os
import shutil
import sys
from pathlib import Path

from . import __version__
from .config import Fleet, check_config
from .util import Refused, out

PKG = Path(__file__).resolve().parent
TEMPLATES = PKG / "templates"
EXAMPLES = PKG.parent / "examples"


def fleet(a) -> Fleet:
    return Fleet(getattr(a, "root", None))


def who(a) -> str:
    """The name a command records as its author. Inside an agent's run, --by must be that agent's own name."""
    agent, by = os.environ.get("ARFLEET_AGENT"), getattr(a, "by", None)
    if agent and by and by != agent:
        raise Refused(f"--by must be your own name ({agent})")
    return agent or by or "human"


# ------------------------------------------------------------------ init, doctor, status
def cmd_init(a):
    dst = Path(a.folder).expanduser().resolve()
    if (dst / "fleet.json").exists() and not a.force:
        raise Refused(f"{dst}/fleet.json exists (use --force to overwrite the agent templates; fleet.json is kept)")
    dst.mkdir(parents=True, exist_ok=True)
    src = None
    if a.example:
        src = EXAMPLES / a.example
        if not (src / "fleet.json").exists():
            raise Refused(f"no example {a.example!r} in {EXAMPLES}")
        for p in src.iterdir():           # the seeds are placed below, never copied into the shared folder as they are
            if p.is_file() and (p.name != "fleet.json" or not (dst / "fleet.json").exists() or a.force):
                shutil.copy2(p, dst / p.name)
    elif not (dst / "fleet.json").exists():
        shutil.copy2(TEMPLATES / "fleet.example.json", dst / "fleet.json")
    f = Fleet(dst)
    if src is not None:
        seed_example(f, src)
    (dst / "agents").mkdir(exist_ok=True)
    for p in (TEMPLATES / "agents").iterdir() if (TEMPLATES / "agents").exists() else []:
        if p.is_file():
            install_template(p, dst / "agents" / p.name, f, "<your agent name>")
    for ag in f.agents():
        tdir = TEMPLATES / "agents" / f.role(ag)
        if tdir.exists() and (a.force or not (dst / "agents" / ag).exists()):
            for p in tdir.iterdir():
                install_template(p, dst / "agents" / ag / p.name, f, ag)
    for sub in ("items", "specs", "reviews", "builds", "experiments", "validation/cases-new", "research/literature",
                "research/market/profiles", "bench/cases", "goals", "inbox", "orchestrator/plans", "reports", "checks"):
        (f.work / sub).mkdir(parents=True, exist_ok=True)
    for sub in ("secrets", "holdout/cases", "logs", "locks", "claude-config", "outbox", "bin"):
        (f.home / sub).mkdir(parents=True, exist_ok=True)
    os.chmod(f.home, 0o700)
    os.chmod(f.home / "secrets", 0o700)
    out({"fleet": str(dst), "private_home": str(f.home), "agents": f.agents(),
         "next": ["arfleet config check", "arfleet doctor", "arfleet run <agent> --precheck-only",
                  "README.md: Quick start"]})


def install_template(src: Path, dst: Path, f: Fleet, agent: str) -> None:
    """Copy one template, filling {{AGENT}} and {{PRIVATE_HOME}} (the allowlists deny reading the private home)."""
    text = src.read_text()
    # Claude Code permission paths: ~/x is under the home folder, //x is absolute (a single / means the settings
    # file's own folder)
    home = str(f.home)
    home = "~" + home[len(str(Path.home())):] if home.startswith(str(Path.home()) + "/") else "/" + home
    if dst.suffix != ".json":              # prose shows the folder as you would type it
        home = home[1:] if home.startswith("//") else home
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text(text.replace("{{AGENT}}", agent).replace("{{PRIVATE_HOME}}", home))


def seed_example(f: Fleet, src: Path) -> None:
    """An example pack: target-src/ becomes the target repository (git init, one commit), work-seed/ goes into the
    shared folder, and holdout-seed/ into the private home, where no agent can read it."""
    import subprocess
    if (src / "work-seed").exists():
        shutil.copytree(src / "work-seed", f.work, dirs_exist_ok=True)
    if (src / "holdout-seed").exists():
        shutil.copytree(src / "holdout-seed", f.holdout, dirs_exist_ok=True)
    if (src / "target-src").exists() and not (f.target / ".git").exists():
        shutil.copytree(src / "target-src", f.target, dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        (f.target / ".gitignore").write_text("__pycache__/\n*.pyc\n")
        env = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1"}
        for cmd in (["git", "init", "-q", "-b", f.section("target").get("main", "main")], ["git", "add", "-A"],
                    ["git", "-c", "user.name=arfleet example", "-c", "user.email=fleet@example.com", "-c",
                     "commit.gpgsign=false", "commit", "-q", "-m", "The example target, as the fleet finds it"]):
            subprocess.run(cmd, cwd=str(f.target), check=True, env=env, capture_output=True)


def cmd_config_check(a):
    r = check_config(fleet(a))
    out(r)
    if not r["ok"]:
        sys.exit(1)


def cmd_doctor(a):
    from . import bench, claude, sandbox
    f = fleet(a)
    rep = {"config": check_config(f), "claude": {"bin": claude.claude_bin(f), "preflight": claude.preflight(f)},
           "token": "present" if claude.read_token(f) else "missing (secrets/claude.env)",
           "private_home_mode": oct(f.home.stat().st_mode & 0o777) if f.home.exists() else "missing"}
    if rep["claude"]["bin"]:
        rep["claude"]["version"] = claude.cli_version(f, rep["claude"]["bin"])
    try:
        rep["sandbox"] = sandbox.kind(f.cfg.get("sandbox", "auto"))
    except Refused as e:
        rep["sandbox"] = f"none available: {e.msg}"
    rep["benchmark"] = {"public": len(bench.load_cases(f)), "holdout": len(bench.load_cases(f, True)) - len(bench.load_cases(f))}
    rep["warnings"] = list(rep["config"]["warnings"])
    if rep["benchmark"]["holdout"] == 0 and any(m.get("holdout_command") for m in f.section("metrics").values()):
        rep["warnings"].append("the held-out set is empty: seed it by hand before trusting any experiment")
    if f.home.exists() and f.home.stat().st_mode & 0o077:
        rep["warnings"].append(f"{f.home} is readable by other users: chmod 700")
    out(rep)


def cmd_status(a):
    from . import items as I, ledger, runner
    f = fleet(a)
    st = runner.rstate(f)
    out({"fleet": f.name, "stages": {k: len(v) for k, v in I.by_stage(I.all_items(f)).items()},
         "goals": ledger.summary(f), "runs_today": runner.runs_today(f),
         "agents": {ag: {"enabled": bool(f.agent(ag).get("enabled")), "runs_today": runner.runs_today(f, ag),
                         "cap": f.agent(ag).get("max_runs_per_day"), "model": f.agent(ag).get("model"),
                         "last_ok": (st.get("agents") or {}).get(ag, {}).get("last_ok")} for ag in f.agents()},
         "cooldowns": st.get("cooldowns"), "usage": st.get("usage"), "spend_this_week_usd": runner.spend_week(f)})


# ------------------------------------------------------------------ runner
def cmd_run(a):
    from . import runner
    code = runner.cycle(fleet(a), a.agent, a.force, a.dry_run, a.precheck_only, a.item)
    sys.exit(0 if code == runner.WORK else code)


def cmd_tick(a):
    from . import runner
    out(runner.tick(fleet(a)))


def cmd_runs(a):
    from . import runner
    r = runner.runs(fleet(a), a.since)
    if a.json:
        out(r)
        return
    for row in r["runs"]:
        print(f"{row['agent']:<14} {row['run']:<28} {'ERROR' if row['error'] else 'ok':<5} turns={row['turns']} "
              f"${row['cost_usd']:.2f} refused={row['refused']}")
        for c in row["refused_calls"]:
            print(f"      REFUSED: {c}")
    print(f"{len(r['runs'])} run(s), {r['refused']} refused call(s)")


# ------------------------------------------------------------------ items
def cmd_items(a):
    from . import items as I
    f = fleet(a)
    c = a.icmd
    if c == "list":
        rows = I.cmd_list(f, a.stage)
        if a.json:
            out(rows)
        else:
            for it in I.all_items(f):
                if not a.stage or it["stage"] == a.stage.upper():
                    print(I.summary_line(it))
    elif c == "show":
        out(I.cmd_show(f, a.id))
    elif c == "idea":
        out(I.cmd_idea(f, a.title, a.kind, who(a), a.body or "", a.body_file, a.source_type, a.source_ref))
    elif c == "triage":
        out(I.cmd_triage(f, a.id, a.to, a.reason, a.priority, a.kind, a.metric, a.guard, a.budget, a.release, a.depends_on,
                         a.scope))
    elif c == "resolve":
        out(I.cmd_resolve(f, a.id, a.to, a.reason, a.metric, a.guard, a.budget, a.restart))
    elif c == "answer":
        out(I.cmd_answer(f, a.id, a.file))
    elif c == "submit-spec":
        out(I.cmd_submit_spec(f, a.id))
    elif c == "verdict":
        out(I.cmd_verdict(f, a.id, a.verdict, a.file))
    elif c == "submit-build":
        out(I.cmd_submit_build(f, a.id))
    elif c == "validated":
        out(I.cmd_validated(f, a.id, a.note))
    elif c == "blocked":
        out(I.cmd_blocked(f, a.id, a.why, a.detail, a.item))
    elif c == "approve":
        out(I.cmd_approve(f, a.id, a.note))
    elif c == "decide":
        out(I.cmd_decide(f, a.id, a.decision, a.file))
    elif c == "release":
        out(I.cmd_release(f, a.id, a.set))


def cmd_human(a):
    from . import items as I, ledger
    f = fleet(a)
    if a.decision == "note":
        out(I.cmd_note(f, a.id, a.note or "", "human"))
    elif a.decision == "goal-close":
        I.require_human()
        out(ledger.cmd_close(f, a.id, a.note or "closed by the human", "human"))
    elif a.decision == "check":
        I.require_human()
        out(I.run_checks(f, a.id, by="human"))
    else:
        out(I.cmd_human(f, a.id, a.decision, a.note or "", a.to, (a.gates or "").split(",")))


# ------------------------------------------------------------------ goals, experiments, research, bench, repo, report
def cmd_goals(a):
    from . import ledger
    f = fleet(a)
    if a.gcmd == "list":
        out(ledger.summary(f))
    elif a.gcmd == "add":
        out(ledger.cmd_add(f, a.title, a.deadline, a.why, who(a), a.metric, a.target, a.predicate))
    elif a.gcmd == "close":
        out(ledger.cmd_close(f, a.id, a.reason, who(a)))
    elif a.gcmd == "measure":
        from .items import require_human
        require_human()
        out(ledger.measure_due(f))


def cmd_exp(a):
    from . import experiment as E
    f = fleet(a)
    fn = {"baseline": lambda: E.cmd_baseline(f, a.id), "try": lambda: E.cmd_try(f, a.id, a.description),
          "status": lambda: E.cmd_status(f, a.id), "finish": lambda: E.cmd_finish(f, a.id, a.note or "")}[a.ecmd]
    out(fn())


def cmd_research(a):
    from . import lit, research
    f = fleet(a)
    c = a.rcmd
    if c == "add":
        out(research.cmd_add(f, a.mode, a.category, a.problem, a.mechanism, a.source, who(a), os.environ.get("ARFLEET_RUN")))
    elif c == "list":
        rows = research.load_insights(f)
        out([r for r in rows if not a.mode or r["mode"] == a.mode][-a.max:])
    elif c == "profile-check":
        out(research.cmd_profile_check(f, a.file))
    elif c == "matrix":
        out(research.build_matrix(f))
    elif c == "search":
        out(lit.search(a.source, a.query, a.since, a.max))
    elif c == "doi":
        out(lit.doi(a.doi))
    elif c == "candidates":
        out(lit.pending(f)[a.start:a.start + a.max])
    elif c == "done":
        if a.card:
            from .lab import cmd_card_check
            cmd_card_check(f, a.card)          # a card ends in something testable, or it isn't done
        out(lit.mark_done(f, a.id, a.card))
    elif c == "card-check":
        from .lab import cmd_card_check
        out(cmd_card_check(f, a.file))
    elif c == "case-lead":
        from .lab import cmd_case_lead
        out(cmd_case_lead(f, a.source_file, a.text, who(a)))
    elif c == "questions":
        from .lab import questions
        out({"open": questions(f), "file": "work/research/QUESTIONS.md"})
    elif c == "scan":
        from .items import require_human
        require_human()
        out(lit.scan(f))


def cmd_bench(a):
    from . import bench
    f = fleet(a)
    c = a.bcmd
    if c == "cases":
        out([{k: v for k, v in x.items() if k != "set"} for x in bench.load_cases(f)])
    elif c == "unreviewed":
        out(bench.unreviewed(f))
    elif c == "case-show":
        out(bench.cmd_case_show(f, a.id))
    elif c == "case-add":
        out(bench.cmd_case_add(f, a.file, a.holdout, who(a)))
    elif c == "case-review":
        out(bench.cmd_case_review(f, a.id, a.ok, a.note, who(a)))
    elif c == "case-retire":
        out(bench.cmd_case_retire(f, a.id, a.note, who(a)))
    elif c == "score":
        r = bench.score(f, a.ref)
        rows = [x for x in r.pop("_rows") if x["set"] == "public"]        # held-out rows never leave this process
        out({**r, "public_rows": rows})
    elif c == "compare":
        from .items import load_item
        out(bench.compare(f, a.id, load_item(f, a.id).get("gates")))
    elif c == "peer-run":
        out(bench.peer_run(f, a.file))


def cmd_repo(a):
    from . import repo
    from .items import load_item, require_human
    f = fleet(a)
    c = a.pcmd
    if c == "status":
        out(repo.item_status(f, a.id) if a.id else repo.main_status(f))
    elif c == "worktree":
        load_item(f, a.id)
        out(repo.ensure_worktree(f, a.id))
    elif c == "diff":
        print(repo.diff(f, a.id, a.stat, a.path))
    elif c == "log":
        print(repo.log(f, a.id))
    elif c == "commit":
        out(repo.commit(f, a.id, a.message))
    elif c == "update":
        out(repo.update(f, a.id))
    elif c == "test":
        from . import sandbox
        names = sorted({g["command"] for g in f.section("guards").values() if g.get("command")})
        res = {n: sandbox.run_named(f, n, repo.wt_path(f, a.id)) for n in names}
        out({n: {"ok": r["ok"], "tail": r["tail"][-1500:]} for n, r in res.items()})
        if not all(r["ok"] for r in res.values()):
            sys.exit(2)
    elif c == "setup":
        require_human()
        out(repo.setup(f, a.url))
    elif c == "land":
        require_human()
        from . import runner
        out(runner.land(f))


def cmd_lab(a):
    from . import lab
    f = fleet(a)
    c = a.lcmd
    if c == "hyp-add":
        out(lab.cmd_hyp_add(f, a.claim, a.change, a.expect, a.evidence, who(a), a.kind))
    elif c == "hyp-list":
        out([h for h in lab.hyps(f) if not a.status or h["status"] == a.status])
    elif c == "hyp-drop":
        out(lab.cmd_hyp_drop(f, a.id, a.note, who(a)))
    elif c == "new":
        out(lab.cmd_new(f, a.id, a.slug, a.file, who(a)))
    elif c == "run":
        out(lab.cmd_run(f, a.lab, a.description, a.guard))
    elif c == "status":
        out(lab.cmd_status(f, a.lab))
    elif c == "list":
        out(lab.cmd_list(f))
    elif c == "close":
        out(lab.cmd_close(f, a.lab, a.verdict, who(a)))


def cmd_report(a):
    from . import report
    f = fleet(a)
    if a.ocmd == "data":
        out(report.data(f, a.since))
    elif a.ocmd == "send":
        out(report.send(f, a.file))
    elif a.ocmd == "stats":
        out(report.stage_times(f))


def cmd_schedule(a):
    from . import schedule
    f = fleet(a)
    if a.scmd == "print":
        for name, text in schedule.render(f, a.kind).items():
            print(f"===== {name}\n{text}")
    else:
        out({"written": schedule.write(f, a.kind, a.dir)})


def cmd_scan(a):
    from . import scan
    deny = Path(a.deny_file).read_text().splitlines() if a.deny_file else []
    found = scan.scan(a.path, pii=a.pii, deny_words=deny)
    if a.json:
        out({"found": found, "clean": not found})
    else:
        for x in found:
            print(f"{x['file']}:{x['line']}: {x['kind']}: {x['match']}")
        print("clean" if not found else f"{len(found)} finding(s)")
    sys.exit(0 if not found else 1)


# ------------------------------------------------------------------ parser
def build() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="arfleet", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--version", action="version", version=f"arfleet {__version__}")
    ap.add_argument("--root", help="the fleet folder (default: ARFLEET_ROOT, else the current folder)")
    sp = ap.add_subparsers(dest="cmd", required=True)

    p = sp.add_parser("init", help="create a fleet folder"); p.add_argument("folder")
    p.add_argument("--example", help="start from examples/<name>"); p.add_argument("--force", action="store_true")
    p.set_defaults(fn=cmd_init)
    p = sp.add_parser("config", help="config check"); p.add_argument("what", choices=["check"]); p.set_defaults(fn=cmd_config_check)
    sp.add_parser("doctor", help="everything a run needs, checked").set_defaults(fn=cmd_doctor)
    sp.add_parser("status", help="stages, goals, runs, caps").set_defaults(fn=cmd_status)
    p = sp.add_parser("run", help="one cycle of one agent (the scheduler calls this)"); p.add_argument("agent")
    p.add_argument("--force", action="store_true"); p.add_argument("--dry-run", action="store_true")
    p.add_argument("--precheck-only", action="store_true"); p.add_argument("--item"); p.set_defaults(fn=cmd_run)
    sp.add_parser("tick", help="the free, deterministic steps").set_defaults(fn=cmd_tick)
    p = sp.add_parser("runs", help="Claude runs and refused calls"); p.add_argument("--since"); p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_runs)

    it = sp.add_parser("items", help="the state machine").add_subparsers(dest="icmd", required=True)
    p = it.add_parser("list"); p.add_argument("--stage"); p.add_argument("--json", action="store_true")
    p = it.add_parser("show"); p.add_argument("id")
    p = it.add_parser("idea"); p.add_argument("--title", required=True); p.add_argument("--kind", required=True)
    p.add_argument("--by", required=True); p.add_argument("--body"); p.add_argument("--body-file")
    p.add_argument("--source-type"); p.add_argument("--source-ref")
    p = it.add_parser("triage"); p.add_argument("id"); p.add_argument("--to", required=True); p.add_argument("--reason", required=True)
    p.add_argument("--priority", type=int); p.add_argument("--kind"); p.add_argument("--metric"); p.add_argument("--guard")
    p.add_argument("--budget", type=int); p.add_argument("--release"); p.add_argument("--depends-on")
    p.add_argument("--scope", help="EXPERIMENT: comma-separated globs of the files a try may change")
    p = it.add_parser("resolve"); p.add_argument("id"); p.add_argument("--to", required=True); p.add_argument("--reason", required=True)
    p.add_argument("--metric"); p.add_argument("--guard"); p.add_argument("--budget", type=int)
    p.add_argument("--restart", action="store_true", help="EXPERIMENT: drop the branch's commits and start again")
    p = it.add_parser("answer"); p.add_argument("id"); p.add_argument("--file", required=True)
    p = it.add_parser("submit-spec"); p.add_argument("id")
    p = it.add_parser("verdict"); p.add_argument("id"); p.add_argument("verdict", choices=["APPROVE", "CHANGES"])
    p.add_argument("--file", required=True)
    p = it.add_parser("submit-build"); p.add_argument("id")
    p = it.add_parser("validated"); p.add_argument("id"); p.add_argument("--note", required=True)
    p = it.add_parser("blocked"); p.add_argument("id"); p.add_argument("--why", required=True)
    p.add_argument("--detail", required=True); p.add_argument("--item")
    p = it.add_parser("approve"); p.add_argument("id"); p.add_argument("--note", required=True)
    p = it.add_parser("decide"); p.add_argument("id"); p.add_argument("decision", choices=["approve", "changes", "decline", "later"])
    p.add_argument("--file", required=True)
    p = it.add_parser("release"); p.add_argument("id"); p.add_argument("--set", required=True, help="a release name, or none")
    for p in it.choices.values():
        p.set_defaults(fn=cmd_items)

    p = sp.add_parser("human", help="the human's decisions (refused inside an agent's run)")
    p.add_argument("id"); p.add_argument("decision", choices=["approve", "decline", "ask", "resume", "preapprove", "unblock",
                                                             "done", "note", "goal-close", "check"])
    p.add_argument("--note"); p.add_argument("--to"); p.add_argument("--gates"); p.set_defaults(fn=cmd_human)

    g = sp.add_parser("goals", help="the goals ledger").add_subparsers(dest="gcmd", required=True)
    g.add_parser("list")
    p = g.add_parser("add"); p.add_argument("--title", required=True); p.add_argument("--metric")
    p.add_argument("--target", type=float); p.add_argument("--deadline", required=True)
    p.add_argument("--predicate", help='a typed finish line as JSON, e.g. \'{"type": "stage_count_max", "stage": "ERROR", "max": 0}\'')
    p.add_argument("--why", required=True); p.add_argument("--by", required=True)
    p = g.add_parser("close"); p.add_argument("id"); p.add_argument("--reason", required=True); p.add_argument("--by", required=True)
    g.add_parser("measure")
    for p in g.choices.values():
        p.set_defaults(fn=cmd_goals)

    e = sp.add_parser("exp", help="the experiment loop").add_subparsers(dest="ecmd", required=True)
    e.add_parser("baseline").add_argument("id")
    p = e.add_parser("try"); p.add_argument("id"); p.add_argument("--description", required=True)
    e.add_parser("status").add_argument("id")
    p = e.add_parser("finish"); p.add_argument("id"); p.add_argument("--note")
    for p in e.choices.values():
        p.set_defaults(fn=cmd_exp)

    r = sp.add_parser("research", help="insights, competitor profiles, literature").add_subparsers(dest="rcmd", required=True)
    p = r.add_parser("add"); p.add_argument("--mode", required=True); p.add_argument("--category", required=True)
    p.add_argument("--problem", required=True); p.add_argument("--mechanism", required=True)
    p.add_argument("--source", action="append", required=True); p.add_argument("--by", required=True)
    p = r.add_parser("list"); p.add_argument("--mode"); p.add_argument("--max", type=int, default=50)
    p = r.add_parser("profile-check"); p.add_argument("file")
    r.add_parser("matrix")
    p = r.add_parser("search"); p.add_argument("source", choices=["openalex", "arxiv", "crossref"]); p.add_argument("query")
    p.add_argument("--since"); p.add_argument("--max", type=int, default=8)
    p = r.add_parser("doi"); p.add_argument("doi")
    p = r.add_parser("candidates"); p.add_argument("--start", type=int, default=0); p.add_argument("--max", type=int, default=10)
    p = r.add_parser("done"); p.add_argument("id"); p.add_argument("--card")
    r.add_parser("card-check").add_argument("file")
    p = r.add_parser("case-lead"); p.add_argument("--from", dest="source_file", required=True)
    p.add_argument("--text", required=True); p.add_argument("--by", required=True)
    r.add_parser("questions")
    r.add_parser("scan")
    for p in r.choices.values():
        p.set_defaults(fn=cmd_research)

    b = sp.add_parser("bench", help="benchmark cases, holdout, peers").add_subparsers(dest="bcmd", required=True)
    b.add_parser("cases"); b.add_parser("unreviewed")
    b.add_parser("case-show").add_argument("id")
    p = b.add_parser("case-add"); p.add_argument("--file", required=True); p.add_argument("--holdout", action="store_true")
    p.add_argument("--by", required=True)
    p = b.add_parser("case-review"); p.add_argument("id"); grp = p.add_mutually_exclusive_group(required=True)
    grp.add_argument("--ok", action="store_true"); grp.add_argument("--reject", action="store_true")
    p.add_argument("--note", required=True); p.add_argument("--by", required=True)
    p = b.add_parser("case-retire"); p.add_argument("id"); p.add_argument("--note", required=True)
    p.add_argument("--by", required=True)
    p = b.add_parser("score"); p.add_argument("ref", nargs="?", default="main")
    b.add_parser("compare").add_argument("id")
    p = b.add_parser("peer-run"); p.add_argument("file")
    for p in b.choices.values():
        p.set_defaults(fn=cmd_bench)

    rp = sp.add_parser("repo", help="the target repository").add_subparsers(dest="pcmd", required=True)
    rp.add_parser("status").add_argument("id", nargs="?")
    rp.add_parser("worktree").add_argument("id")
    p = rp.add_parser("diff"); p.add_argument("id"); p.add_argument("--stat", action="store_true"); p.add_argument("--path")
    rp.add_parser("log").add_argument("id")
    p = rp.add_parser("commit"); p.add_argument("id"); p.add_argument("-m", "--message", required=True)
    rp.add_parser("test").add_argument("id")
    rp.add_parser("update").add_argument("id")
    p = rp.add_parser("setup"); p.add_argument("--url")
    rp.add_parser("land")
    for p in rp.choices.values():
        p.set_defaults(fn=cmd_repo)

    lb = sp.add_parser("lab", help="hypotheses and the research lab").add_subparsers(dest="lcmd", required=True)
    p = lb.add_parser("hyp-add"); p.add_argument("--claim", required=True); p.add_argument("--change", required=True)
    p.add_argument("--expect", required=True); p.add_argument("--evidence", action="append", required=True)
    p.add_argument("--kind", default="feature"); p.add_argument("--by", required=True)
    lb.add_parser("hyp-list").add_argument("--status")
    p = lb.add_parser("hyp-drop"); p.add_argument("id"); p.add_argument("--note", required=True)
    p.add_argument("--by", required=True)
    p = lb.add_parser("new"); p.add_argument("id"); p.add_argument("--slug", required=True)
    p.add_argument("--file", action="append", required=True); p.add_argument("--by", required=True)
    p = lb.add_parser("run"); p.add_argument("lab"); p.add_argument("--description", required=True)
    p.add_argument("--guard", action="store_true")
    lb.add_parser("status").add_argument("lab")
    lb.add_parser("list")
    p = lb.add_parser("close"); p.add_argument("lab"); p.add_argument("--verdict", required=True,
                                                                     choices=["supported", "refuted", "inconclusive"])
    p.add_argument("--by", required=True)
    for p in lb.choices.values():
        p.set_defaults(fn=cmd_lab)

    o = sp.add_parser("report", help="the reporter's data and send").add_subparsers(dest="ocmd", required=True)
    o.add_parser("data").add_argument("--since")
    o.add_parser("send").add_argument("file")
    o.add_parser("stats")
    for p in o.choices.values():
        p.set_defaults(fn=cmd_report)

    s = sp.add_parser("schedule", help="launchd, systemd or cron files").add_subparsers(dest="scmd", required=True)
    for name in ("print", "write"):
        p = s.add_parser(name); p.add_argument("--kind", choices=["launchd", "systemd", "cron"]); p.add_argument("--dir")
        p.set_defaults(fn=cmd_schedule)

    p = sp.add_parser("scan", help="secrets and personal data"); p.add_argument("path"); p.add_argument("--pii", action="store_true")
    p.add_argument("--deny-file"); p.add_argument("--json", action="store_true"); p.set_defaults(fn=cmd_scan)
    return ap


def main(argv=None):
    a = build().parse_args(argv)
    if a.root:
        os.environ["ARFLEET_ROOT"] = a.root
    try:
        a.fn(a)
    except Refused as e:
        print(f"REFUSED: {e.msg}", file=sys.stderr)
        sys.exit(e.code if isinstance(e.code, int) else 1)


if __name__ == "__main__":
    main()
