"""The experiment loop: the autoresearch method (after Karpathy's autoresearch and uditgoenka/autoresearch), run by the
engineer agent inside an item's worktree.

    baseline  run the pinned metric and the guard on the unchanged branch: iteration 0
    try       the agent has made ONE change; this commits it, runs the metric and the guard (sandboxed), and decides:
                keep     the metric improved by more than experiment.min_improvement and the guard passed
                discard  the metric did not improve: the commit is reset away
                crash    the metric or guard command failed or printed no number: reset away
              and appends a row to work/experiments/<id>/results.tsv
    finish    the budget is spent, the loop plateaued, or the agent is done: the branch goes to CHECKS, where the runner
              (never the agent) runs the held-out check before anyone sees it as an improvement

The decision is the script's, not the agent's: the agent proposes, the metric disposes. The metric and guard are
named commands in fleet.json, pinned when the orchestrator opens the experiment; an agent can't change either.
Plateau: experiment.plateau_after tries in a row with no keep is a plateau; the agent is told to change approach
(each run starts from a fresh context, so a new run is a natural fresh start from the incumbent). After
experiment.max_plateaus plateaus the loop is done.
"""
from __future__ import annotations

from .config import Fleet
from .locks import FleetLock
from .util import Refused, iso, refuse

HEADER = "iteration\ttimestamp\tcommit\tmetric\tdelta\tguard\tstatus\tdescription\n"


def new_experiment(f: Fleet, metric, guard, budget=None, base=None, scope=None) -> dict:
    metrics, guards = f.section("metrics"), f.section("guards")
    if not metric or metric not in metrics:
        refuse(f"--metric must name one of fleet.json metrics: {', '.join(metrics) or '(none configured)'}")
    if not guard or guard not in guards:
        refuse(f"--guard must name one of fleet.json guards: {', '.join(guards) or '(none configured)'}")
    cap = int(f.section("experiment").get("budget", 25))
    b = int(budget or cap)
    if b < 1 or b > cap:
        refuse(f"--budget must be between 1 and {cap} tries")
    globs = [g.strip() for g in str(scope).split(",") if g.strip()] if scope else list((base or {}).get("scope") or [])
    d = {"metric": metric, "guard": guard, "budget": b, "scope": globs,
         "direction": metrics[metric].get("direction", "higher"), "iterations": 0, "kept": 0, "since_keep": 0,
         "plateaus": 0, "baseline": None, "best": None, "best_commit": None, "base_commit": None, "status": "new",
         "opened": iso()}
    if base:                     # a fresh budget on the same branch: keep the incumbent and the record
        d.update({k: base.get(k) for k in ("baseline", "best", "best_commit", "base_commit") if base.get(k) is not None})
        d["iterations_before"] = int(base.get("iterations", 0)) + int(base.get("iterations_before", 0))
        d["status"] = "running" if base.get("baseline") is not None else "new"
    return d


def results_file(f: Fleet, iid: str):
    return f.work / "experiments" / iid / "results.tsv"


def improved(direction: str, new: float, old: float, min_gain: float = 0.0) -> bool:
    if new is None or old is None:
        return False
    return new > old + min_gain if direction == "higher" else new < old - min_gain


def append_row(f: Fleet, iid: str, row: list) -> None:
    p = results_file(f, iid)
    p.parent.mkdir(parents=True, exist_ok=True)
    if not p.exists():
        p.write_text(HEADER)
    clean = [str(x).replace("\t", " ").replace("\n", " ") for x in row]
    with p.open("a") as fh:
        fh.write("\t".join(clean) + "\n")


def measure(f: Fleet, iid: str, exp: dict) -> tuple[dict, dict]:
    from . import repo, sandbox
    cwd = repo.wt_path(f, iid)
    m = sandbox.run_named(f, f.section("metrics")[exp["metric"]]["command"], cwd)
    g = sandbox.run_named(f, f.section("guards")[exp["guard"]]["command"], cwd)
    return m, g


def _load_running(f: Fleet, iid: str) -> dict:
    from .items import load_item
    st = load_item(f, iid)
    if st["stage"] != "EXPERIMENT":
        refuse(f"{iid} is at {st['stage']}, not EXPERIMENT")
    if not st.get("experiment"):
        refuse(f"{iid} has no experiment settings; the orchestrator opens one with triage --to EXPERIMENT")
    return st


def cmd_baseline(f: Fleet, iid: str) -> dict:
    from . import repo
    from .items import save_item
    st = _load_running(f, iid)
    exp = st["experiment"]
    if exp.get("baseline") is not None:
        return {"item": iid, "baseline": exp["baseline"], "already": True}
    repo.ensure_worktree(f, iid)
    s = repo.item_status(f, iid)
    if s.get("dirty"):
        refuse("the worktree has changes: the baseline is measured on the unchanged branch")
    m, g = measure(f, iid, exp)
    if not m["ok"]:
        refuse(f"the metric command failed on the unchanged branch (exit {m['code']}): {m['tail'][-400:]}\n"
               f"If that is the fleet's tooling, not the target: arfleet items blocked {iid} --why needs-tool-change")
    if not g["ok"]:
        refuse(f"the guard fails on the unchanged branch (exit {g['code']}): {g['tail'][-400:]}\nThe loop can't tell a "
               f"good change from a bad one: arfleet items blocked {iid} --why needs-human --detail '<what fails>'")
    with FleetLock(f.work):
        st = _load_running(f, iid)
        exp = st["experiment"]
        exp.update({"baseline": m["value"], "best": m["value"], "best_commit": s.get("head"),
                    "base_commit": s.get("head"), "status": "running"})
        append_row(f, iid, [0, iso(), str(s.get("head"))[:7], m["value"], 0.0, "pass", "baseline", "unchanged branch"])
        save_item(f, st)
    return {"item": iid, "baseline": m["value"], "direction": exp["direction"], "budget": exp["budget"]}


def advice(exp: dict, cfg: dict) -> str:
    left = exp["budget"] - exp["iterations"]
    if exp.get("status") == "done":
        return f"done: run arfleet exp finish {{id}} (kept {exp['kept']})"
    if exp["since_keep"] == 0 and exp["kept"]:
        return f"kept; build on it. {left} tries left"
    if exp["since_keep"] >= max(1, int(cfg.get("plateau_after", 5)) - 1):
        return (f"no keep for {exp['since_keep']} tries: change approach (another family of idea, a simplification, or "
                f"combining earlier near misses). {left} tries left")
    return f"{left} tries left"


def out_of_scope(f: Fleet, iid: str, globs: list[str]) -> list[str]:
    """Changed files outside the experiment's scope (as Karpathy's single file to modify): none when no scope is set."""
    import fnmatch
    from . import repo
    if not globs:
        return []
    wt = repo.wt_path(f, iid)
    changed = [x for x in (repo.git(wt, "diff", "--name-only", "HEAD").splitlines()
                           + repo.git(wt, "ls-files", "--others", "--exclude-standard").splitlines()) if x.strip()]
    return [c for c in changed if not any(fnmatch.fnmatch(c, g) for g in globs)]


def cmd_try(f: Fleet, iid: str, description: str) -> dict:
    """Commit the one change in the worktree, measure, keep or reset. Returns the row and what to do next."""
    from . import repo
    from .items import save_item
    if not str(description or "").strip():
        refuse("--description: one line on what this change tries")
    st = _load_running(f, iid)
    exp = st["experiment"]
    cfg = f.section("experiment")
    if exp.get("baseline") is None:
        refuse(f"no baseline yet: arfleet exp baseline {iid}")
    if exp.get("status") == "done" or exp["iterations"] >= exp["budget"]:
        refuse(f"the experiment's budget is spent: arfleet exp finish {iid}")
    s = repo.item_status(f, iid)
    if not s.get("dirty"):
        refuse("no change in the worktree to try: make exactly one change first")
    outside = out_of_scope(f, iid, exp.get("scope") or [])
    if outside:
        repo.reset_to(f, iid, exp["best_commit"])
        refuse(f"this experiment may change only {', '.join(exp['scope'])}; the change touched {', '.join(outside[:5])}. "
               f"It was discarded; the worktree is back at the best commit")
    try:
        c = repo.commit(f, iid, f"experiment: {description}", allowed_stages=("EXPERIMENT",))
    except Refused as e:          # a change the loop can't take is dropped, so the next try starts clean
        repo.reset_to(f, iid, exp["best_commit"])
        refuse(f"{e.msg}. The change was discarded; the worktree is back at the best commit")
    head = c["head"]
    m, g = measure(f, iid, exp)
    prev = exp["best"]
    if not m["ok"] or not g["ok"]:
        status = "crash" if not m["ok"] else "guard-fail"
    elif improved(exp["direction"], m["value"], prev, float(cfg.get("min_improvement", 0.0))):
        status = "keep"
    else:
        status = "discard"
    if status != "keep":
        repo.reset_to(f, iid, exp["best_commit"])
    delta = round(m["value"] - prev, 6) if m["value"] is not None and prev is not None else ""
    with FleetLock(f.work):
        st = _load_running(f, iid)
        exp = st["experiment"]
        exp["iterations"] += 1
        if status == "keep":
            exp.update({"best": m["value"], "best_commit": head, "kept": exp["kept"] + 1, "since_keep": 0})
        else:
            exp["since_keep"] += 1
            if exp["since_keep"] >= int(cfg.get("plateau_after", 5)):
                exp["plateaus"] += 1
                exp["since_keep"] = 0
                exp["last_plateau"] = iso()
        if exp["iterations"] >= exp["budget"] or exp["plateaus"] >= int(cfg.get("max_plateaus", 2)):
            exp["status"] = "done"
        append_row(f, iid, [exp["iterations"] + int(exp.get("iterations_before", 0)), iso(), head[:7],
                            m["value"] if m["value"] is not None else "", delta, "pass" if g["ok"] else "FAIL", status,
                            description])
        save_item(f, st)
    out = {"item": iid, "status": status, "metric": m["value"], "best": exp["best"], "baseline": exp["baseline"],
           "guard": "pass" if g["ok"] else "fail", "iteration": exp["iterations"], "budget": exp["budget"],
           "plateaus": exp["plateaus"], "next": advice(exp, cfg).replace("{id}", iid)}
    if status in ("crash", "guard-fail"):
        out["tail"] = (m["tail"] if not m["ok"] else g["tail"])[-600:]
    return out


def cmd_status(f: Fleet, iid: str) -> dict:
    from .items import load_item
    st = load_item(f, iid)
    exp = st.get("experiment") or {}
    p = results_file(f, iid)
    rows = p.read_text().splitlines()[-12:] if p.exists() else []
    return {"item": iid, "stage": st["stage"], "experiment": exp, "last_rows": rows,
            "next": advice(exp, f.section("experiment")).replace("{id}", iid) if exp.get("baseline") is not None else
            f"arfleet exp baseline {iid}"}


def cmd_finish(f: Fleet, iid: str, note: str = "") -> dict:
    """EXPERIMENT -> CHECKS when something was kept (the held-out check runs there, by the runner); otherwise LATER with
    the record, for the orchestrator."""
    from . import repo
    from .items import move, save_item
    st = _load_running(f, iid)
    exp = st["experiment"]
    if exp.get("baseline") is None:
        refuse(f"no baseline yet: arfleet exp baseline {iid}")
    s = repo.item_status(f, iid)
    if s.get("dirty"):
        repo.reset_to(f, iid, exp["best_commit"])
    notes = f.work / "builds" / iid / "NOTES.md"
    notes.parent.mkdir(parents=True, exist_ok=True)
    with FleetLock(f.work):
        st = _load_running(f, iid)
        exp = st["experiment"]
        exp["status"] = "finished"
        summary = (f"experiment on {exp['metric']} ({exp['direction']}): baseline {exp['baseline']}, best {exp['best']}, "
                   f"{exp['kept']} kept of {exp['iterations']} tries, {exp['plateaus']} plateau(s)")
        block = (f"\n## Experiment ({iso()[:16]})\n\n{summary}.\nResults: work/experiments/{iid}/results.tsv\n"
                 + (f"\n{note}\n" if note else ""))
        if notes.exists():
            with notes.open("a") as fh:
                fh.write(block)
        else:
            notes.write_text(f"# {st['title']}\n{block}")
        if not exp["kept"]:
            save_item(f, st)
            move(f, st, "LATER", "engineer", f"{summary}: nothing beat the baseline" + (f"; {note}" if note else ""))
            return {"item": iid, "stage": "LATER", "summary": summary}
        st["built_head"] = exp["best_commit"]
        st["built_from"] = "EXPERIMENT"
        move(f, st, "CHECKS", "engineer", summary + (f"; {note}" if note else ""))
    return {"item": iid, "stage": "CHECKS", "summary": summary}
