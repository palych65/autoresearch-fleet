"""The state machine. Every unit of work is one ITEM: work/items/<id>/STATE.json plus IDEA.md. Only this module moves an
item between stages; each agent may call only its own commands (its allowlist), and each command checks that the item
is at the stage that agent acts on.

    IDEA --orchestrator--> SPEC --spec-writer--> SPEC_REVIEW --reviewer--> BUILD --engineer--> CHECKS --runner-->
         VALIDATION --validator--> CODE_REVIEW --reviewer--> READY --orchestrator or human--> APPROVED --runner-->
         PR_OPEN --runner (CI green, if allowed) or human--> MERGED
    IDEA --orchestrator--> EXPERIMENT --engineer (keep/revert loop)--> CHECKS --> ... as above

    Side stages: LATER (parked), DECLINED, HUMAN (a decision only the human makes), BLOCKED (an agent said it cannot go
    on: names why), ERROR (stuck: the orchestrator takes it), DONE (resolved outside the pipeline, on the human's word).

Review stages send CHANGES back at most fleet.max_review_rounds times; then HUMAN. A failed automatic check sends the
build back; three failures in a row is ERROR. The same step three runs in a row with no progress is ERROR. Stages whose
agent is not enabled are skipped (a two-agent fleet goes EXPERIMENT -> CHECKS -> READY).
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

from .config import Fleet
from .locks import FleetLock
from .util import EM_DASH, inside, iso, load_json, refuse, save_json, slug, today

STAGES = ("IDEA", "LATER", "DECIDE", "HUMAN", "BLOCKED", "ERROR", "SPEC", "SPEC_REVIEW", "BUILD", "EXPERIMENT", "CHECKS",
          "VALIDATION", "CODE_REVIEW", "READY", "APPROVED", "PR_OPEN", "MERGED", "DECLINED", "DONE")
CLOSED = {"MERGED", "DECLINED", "DONE"}
OPEN = set(STAGES) - CLOSED
WORK_STAGES = ("SPEC", "SPEC_REVIEW", "BUILD", "EXPERIMENT", "CHECKS", "VALIDATION", "CODE_REVIEW", "READY",
               "APPROVED", "PR_OPEN")
ORDER = {s: i for i, s in enumerate(("IDEA", "SPEC", "SPEC_REVIEW", "BUILD", "EXPERIMENT", "CHECKS", "VALIDATION",
                                     "CODE_REVIEW", "READY", "APPROVED", "PR_OPEN", "MERGED"))}
OWNER_ROLE = {"IDEA": "orchestrator", "LATER": "orchestrator", "ERROR": "orchestrator", "BLOCKED": "orchestrator",
              "SPEC": "spec-writer", "SPEC_REVIEW": "reviewer", "BUILD": "engineer", "EXPERIMENT": "engineer",
              "CHECKS": "runner", "VALIDATION": "validator", "CODE_REVIEW": "reviewer", "READY": "orchestrator or human",
              "APPROVED": "runner", "PR_OPEN": "runner or human", "HUMAN": "human", "DECIDE": "orchestrator"}
KINDS = ("feature", "fix", "docs", "test", "experiment", "research", "data", "infra", "bench", "flag")
BLOCK_WHY = ("needs-tool-change", "needs-secret-or-network", "needs-item", "needs-human", "spec-wrong")
GATE_KEYS = ("new_dependency", "new_licence_paid_service_or_key", "changes_public_interface", "max_change_pct",
             "new_domains", "expected_moves", "docs_only")
PREAPPROVABLE = ("new_dependency", "new_licence_paid_service_or_key", "changes_public_interface", "max_change_pct")
ID_RE = re.compile(r"^i\d{3,4}-[a-z0-9-]{1,48}$")
HOST_RE = re.compile(r"^[a-z0-9.-]+\.[a-z]{2,}$")


# ------------------------------------------------------------------ storage
def caller() -> str | None:
    """The agent the runner started this command for (set by the runner; agents' allowlists can't change it)."""
    return os.environ.get("ARFLEET_AGENT") or None


def require_human() -> None:
    if caller():
        refuse("human-only command: agents can't make the human's decisions")


def item_dir(f: Fleet, iid: str) -> Path:
    return f.items_dir / iid


def load_item(f: Fleet, iid: str) -> dict:
    if not ID_RE.match(str(iid or "")):
        refuse(f"not an item id: {iid!r} (i<NNN>-<slug>)")
    st = load_json(item_dir(f, iid) / "STATE.json", None)
    if not st:
        refuse(f"no item {iid}")
    return st


def all_items(f: Fleet) -> list[dict]:
    items = []
    if f.items_dir.exists():
        for p in sorted(f.items_dir.glob("i*/STATE.json")):
            st = load_json(p, None)
            if st:
                items.append(st)
    return items


def save_item(f: Fleet, st: dict) -> None:
    st["updated"] = iso()
    save_json(item_dir(f, st["id"]) / "STATE.json", st)


def move(f: Fleet, st: dict, to: str, by: str, note: str = "", **extra) -> dict:
    if to not in STAGES:
        refuse(f"unknown stage {to}")
    st["history"].append({"at": iso(), "by": by, "from": st["stage"], "to": to, "note": str(note)[:600]})
    st["stage"] = to
    st["stage_since"] = iso()
    st.update(extra)
    st.setdefault("progress", {})["tries"] = 0
    save_item(f, st)
    return st


def next_id(f: Fleet, title: str) -> str:
    n = 0
    if f.items_dir.exists():
        for d in f.items_dir.glob("i*"):
            m = re.match(r"i(\d{3,4})-", d.name)
            if m:
                n = max(n, int(m.group(1)))
    return f"i{n + 1:03d}-{slug(title)}"


def new_item(f: Fleet, title: str, kind: str, body: str, by: str, source: dict | None = None, **fields) -> tuple[dict, bool]:
    title = " ".join(str(title).split())[:120]
    if not title:
        refuse("an idea needs a title")
    if kind not in KINDS:
        refuse(f"kind must be one of {', '.join(KINDS)}")
    if not str(body).strip():
        refuse("an idea needs a body: what, why, the evidence and its source")
    source = source or {"type": by, "ref": None}
    if source.get("ref"):
        for it in all_items(f):
            s = it.get("source") or {}
            if s.get("ref") == source["ref"] and s.get("type") == source.get("type"):
                return it, False
    iid = next_id(f, title)
    d = item_dir(f, iid)
    d.mkdir(parents=True, exist_ok=False)
    (d / "IDEA.md").write_text(f"# {title}\n\n{str(body).strip()}\n")
    prefix = f.section("target").get("branch_prefix", "fleet/")
    st = {"id": iid, "title": title, "kind": kind, "stage": fields.pop("stage", "IDEA"), "round": 0, "created": iso(),
          "updated": iso(), "stage_since": iso(), "by": by, "source": source, "priority": None, "release": None,
          "depends_on": [], "branch": f"{prefix}{iid}", "history": [], "verdicts": [], "checks": [], "check_fails": 0,
          "human": [], "answers": [], "notes": [], "pr": None, "gates": None, "park": None, "approved_head": None,
          "built_head": None, "blocked": None, "experiment": None, "progress": {"tries": 0}}
    st.update(fields)
    st["history"].append({"at": iso(), "by": by, "from": None, "to": st["stage"], "note": "created"})
    save_json(d / "STATE.json", st)
    return st, True


def brief(f: Fleet, st: dict, files: bool = True) -> dict:
    d = {k: st.get(k) for k in ("id", "title", "kind", "stage", "round", "priority", "release", "depends_on", "branch",
                                "stage_since", "source")}
    if files:
        w = f.work
        fl = {"idea": rel(f, item_dir(f, st["id"]) / "IDEA.md")}
        for key, p in (("spec", w / "specs" / st["id"] / "SPEC.md"), ("build_notes", w / "builds" / st["id"] / "NOTES.md"),
                       ("results", w / "experiments" / st["id"] / "results.tsv")):
            if p.exists():
                fl[key] = rel(f, p)
        rv = sorted((w / "reviews" / st["id"]).glob("*.md")) if (w / "reviews" / st["id"]).exists() else []
        if rv:
            fl["reviews"] = [rel(f, x) for x in rv]
        d["files"] = fl
        if st.get("checks"):
            d["last_checks"] = st["checks"][-1]
    for k in ("experiment", "blocked", "park", "pr", "gates"):
        if st.get(k):
            d[k] = st[k]
    if st.get("notes"):
        d["notes"] = st["notes"][-3:]
    if st.get("human"):
        d["human"] = st["human"][-3:]
    return d


def rel(f: Fleet, p: Path) -> str:
    try:
        return str(Path(p).resolve().relative_to(f.root))
    except ValueError:
        return str(p)


def by_stage(items: list[dict]) -> dict[str, list[dict]]:
    groups: dict[str, list[dict]] = {}
    for it in items:
        groups.setdefault(it["stage"], []).append(it)
    for v in groups.values():
        v.sort(key=lambda x: (x.get("priority") if x.get("priority") is not None else 99, x["created"], x["id"]))
    return groups


# ------------------------------------------------------------------ pipeline: which stage comes next
def role_enabled(f: Fleet, role: str) -> bool:
    return any(f.role(a) == role and f.agent(a).get("enabled") for a in f.agents())


def after_spec_review(f: Fleet) -> str:
    return "BUILD"


def after_checks(f: Fleet) -> str:
    p = f.section("pipeline")
    if p.get("validation", True) and role_enabled(f, "validator"):
        return "VALIDATION"
    return after_validation(f)


def after_validation(f: Fleet) -> str:
    p = f.section("pipeline")
    if p.get("code_review", True) and role_enabled(f, "reviewer"):
        return "CODE_REVIEW"
    return "READY"


def spec_target(f: Fleet) -> str:
    p = f.section("pipeline")
    return "SPEC_REVIEW" if p.get("spec_review", True) and role_enabled(f, "reviewer") else "BUILD"


# ------------------------------------------------------------------ gates
def spec_path(f: Fleet, iid: str) -> Path:
    return f.work / "specs" / iid / "SPEC.md"


def spec_gates(f: Fleet, iid: str) -> tuple[dict | None, str | None]:
    """The ```json block under '## Gates' in the spec, or (None, problem)."""
    p = spec_path(f, iid)
    if not p.exists():
        return None, f"{rel(f, p)} is missing"
    m = re.search(r"^## Gates\s*\n+```json\s*\n(.*?)\n```", p.read_text(errors="replace"), re.S | re.M)
    if not m:
        return None, "## Gates must hold a ```json block (see agents/SPEC-TEMPLATE.md)"
    try:
        g = json.loads(m.group(1))
    except json.JSONDecodeError as e:
        return None, f"the Gates JSON does not parse: {e}"
    return validate_gates(g)


def validate_gates(g: dict) -> tuple[dict | None, str | None]:
    if not isinstance(g, dict):
        return None, "the Gates must be a JSON object"
    missing = [k for k in GATE_KEYS if k not in g]
    if missing:
        return None, f"the Gates JSON lacks {', '.join(missing)}"
    if not isinstance(g["expected_moves"], list) or not isinstance(g["new_domains"], list):
        return None, "expected_moves and new_domains must be lists"
    for mv in g["expected_moves"]:
        if not isinstance(mv, dict) or not mv.get("metric") or mv.get("direction") not in ("up", "down", "any"):
            return None, 'each expected move needs {"metric", "direction": up|down|any, "max_pct"}'
    dl = g.get("doc_links", [])
    if not isinstance(dl, list) or any(not isinstance(x, str) or not HOST_RE.fullmatch(x) for x in dl):
        return None, "doc_links must be a list of bare lower-case host names (or left out)"
    both = sorted({str(x).lower() for x in g["new_domains"]} & set(dl))
    if both:
        return None, f"a host can't be in both new_domains and doc_links: {', '.join(both)}"
    try:
        float(g.get("max_change_pct") or 0)
    except (TypeError, ValueError):
        return None, "max_change_pct must be a number"
    return g, None


GATE_TEXT = {"new_licence_paid_service_or_key": "needs a new licence, a paid service, an account or a key",
             "new_dependency": "adds a dependency", "changes_public_interface": "changes the public interface"}
HUMAN_ONLY = ("new_licence_paid_service_or_key",)     # never the orchestrator's to decide, whatever the config says


def gate_list(f: Fleet, g: dict, pre=()) -> list[tuple[str, str]]:
    """(gate, why) for each gate a spec trips, less the gates the human pre-approved for this item. Only the human
    clears a gate (human preapprove): a gate change needs the human's explicit word.
    max_change_pct is the spec's estimate: it is recorded, but the decision is taken on the MEASURED change at CHECKS
    (lesson: a gate on estimates fired on 7 of 8 specs, and once on a 4,900% move of a near-zero number)."""
    pre = set(pre or ())
    return [(k, GATE_TEXT[k]) for k in GATE_TEXT if g.get(k) and k not in pre]


def human_reasons(f: Fleet, g: dict, pre=()) -> list[str]:
    return [t for _, t in gate_list(f, g, pre)]


def measured_reasons(f: Fleet, st: dict, bench_res: dict | None) -> list[str]:
    """After the checks pass: benchmark outputs that moved more than fleet.human_change_pct (and more than
    fleet.human_change_abs in absolute terms) wait for the human, unless the human pre-approved max_change_pct."""
    if not bench_res or "max_change_pct" in ((st.get("preapproved") or {}).get("gates") or []):
        return []
    lim = float(f.section("fleet").get("human_change_pct", 25))
    big = [m for m in bench_res.get("moves") or [] if abs(m.get("change_pct", 0)) > lim]
    return [f"{len(big)} benchmark output(s) moved more than {lim:g}% (largest {max(abs(m['change_pct']) for m in big):.1f}%)"] \
        if big else []


def decider(f: Fleet, keys) -> str:
    """DECIDE (the orchestrator decides) when every gate tripped is one fleet.json lets it decide
    (orchestrator_powers.decide_gates); otherwise HUMAN. A licence, a paid service, an account or a key is never in
    the orchestrator's power, and nor is anything without a named gate."""
    allowed = set(f.section("orchestrator_powers").get("decide_gates") or []) - set(HUMAN_ONLY)
    keys = set(keys or ())
    return "DECIDE" if keys and keys <= allowed and role_enabled(f, "orchestrator") else "HUMAN"


def park(f: Fleet, st: dict, by: str, reasons: list[str], on_approve: str, note: str, keys=()) -> dict:
    """Send an item to DECIDE or HUMAN, recording where an approval sends it. The target is fixed here, at park time,
    by the transition that knows it; an approval never guesses (lesson: an approval once restarted a finished spec).
    An item a human gate stopped is approved by the human at the end too (human_final)."""
    to = decider(f, keys)
    if to == "HUMAN":
        st["human_final"] = True
    return move(f, st, to, by, note, park={"from": st["stage"], "on_approve": on_approve, "reasons": reasons,
                                           "keys": sorted(keys or ()), "at": iso()})


# ------------------------------------------------------------------ agent commands
def ideas_today(f: Fleet) -> dict:
    return (load_json(f.work / ".fleet" / "ideas.json", {}) or {}).get(today(), {})


def cmd_idea(f: Fleet, title, kind, by, body="", body_file=None, source_type=None, source_ref=None) -> dict:
    who = caller() or by
    if caller() and by != caller():
        refuse(f"--by must be your own name ({caller()})")
    if body_file:
        p = inside(f.root / body_file if not Path(body_file).is_absolute() else body_file, f.work)
        if not p or not p.is_file():
            refuse("--body-file must be a file inside work/")
        body = p.read_text(errors="replace")[:20000]
    n = int(ideas_today(f).get(who, 0))
    cap = int(f.section("fleet").get("max_ideas_per_agent_per_day", 10))
    if caller() and n >= cap:
        refuse(f"{who} has added {n} ideas today, the most allowed; keep the rest in your notes for next time")
    items = all_items(f)
    backlog = [x for x in items if x["stage"] in ("IDEA", "LATER")]
    if caller() and f.role(caller()) != "orchestrator" and len(backlog) >= int(f.section("fleet").get("max_backlog", 40)):
        refuse(f"the backlog holds {len(backlog)} ideas, the most allowed: add yours to an existing item's notes in your "
               f"output, or wait until the orchestrator clears some (intake once ran five times faster than delivery)")
    t = " ".join(str(title).lower().split())
    same = [x for x in items if " ".join(x["title"].lower().split()) == t]
    if same:
        return {"item": same[0]["id"], "created": False, "stage": same[0]["stage"], "note": "an item with this title exists"}
    with FleetLock(f.work):
        it, created = new_item(f, title, kind, body, who, {"type": source_type or who, "ref": source_ref})
        if created:
            p = f.work / ".fleet" / "ideas.json"
            d = load_json(p, {}) or {}
            d.setdefault(today(), {})[who] = n + 1
            save_json(p, dict(sorted(d.items())[-7:]))
    return {"item": it["id"], "created": created, "stage": it["stage"]}


def deps_cycle(f: Fleet, iid: str, deps: list[str]) -> bool:
    graph = {it["id"]: list(it.get("depends_on") or []) for it in all_items(f)}
    graph[iid] = list(deps)
    seen, stack = set(), list(deps)
    while stack:
        x = stack.pop()
        if x == iid:
            return True
        if x in seen:
            continue
        seen.add(x)
        stack.extend(graph.get(x, []))
    return False


def cmd_triage(f: Fleet, iid, to, reason, priority=None, kind=None, metric=None, guard=None, budget=None,
               release=None, depends_on=None, scope=None) -> dict:
    with FleetLock(f.work):
        st = load_item(f, iid)
        if st["stage"] not in ("IDEA", "LATER"):
            refuse(f"{iid} is at {st['stage']}; triage is for IDEA and LATER items")
        if to not in ("SPEC", "EXPERIMENT", "LATER", "DECLINED", "HUMAN"):
            refuse("--to must be SPEC, EXPERIMENT, LATER, DECLINED or HUMAN")
        if not str(reason or "").strip():
            refuse("say why (--reason)")
        if kind:
            if kind not in KINDS:
                refuse(f"kind must be one of {', '.join(KINDS)}")
            st["kind"] = kind
        if priority is not None:
            st["priority"] = int(priority)
        if release:
            st["release"] = str(release)[:40]
        if depends_on:
            deps = [d.strip() for d in str(depends_on).split(",") if d.strip()]
            for d in deps:
                load_item(f, d)
            if deps_cycle(f, iid, deps):
                refuse("those dependencies make a cycle")
            st["depends_on"] = deps
        extra = {}
        if to == "EXPERIMENT":
            from .experiment import new_experiment
            extra["experiment"] = new_experiment(f, metric, guard, budget, scope=scope)
            st["kind"] = st.get("kind") if st.get("kind") != "flag" else "experiment"
        if to == "HUMAN":
            return {"item": iid, "stage": park(f, st, "orchestrator", [reason], "SPEC", reason)["stage"]}
        move(f, st, to, "orchestrator", reason, **extra)
    return {"item": iid, "stage": to}


def has_approved_spec(st: dict) -> bool:
    return any(v.get("stage") == "SPEC_REVIEW" and v.get("verdict") == "APPROVE" for v in st.get("verdicts", []))


def cmd_resolve(f: Fleet, iid, to, reason, metric=None, guard=None, budget=None, restart=False) -> dict:
    with FleetLock(f.work):
        st = load_item(f, iid)
        if st["stage"] not in ("ERROR", "LATER", "BLOCKED"):
            refuse(f"{iid} is at {st['stage']}; resolve is for ERROR, BLOCKED and LATER items")
        if to not in ("SPEC", "BUILD", "EXPERIMENT", "LATER", "DECLINED", "HUMAN"):
            refuse("--to must be SPEC, BUILD, EXPERIMENT, LATER, DECLINED or HUMAN")
        if not str(reason or "").strip():
            refuse("say why (--reason)")
        if to == "BUILD" and not has_approved_spec(st) and not st.get("experiment"):
            refuse("BUILD needs a spec the reviewer approved (or an experiment item); send it to SPEC")
        blk = st.get("blocked") or {}
        if blk.get("why") in ("needs-tool-change", "needs-secret-or-network") and to in ("SPEC", "BUILD", "EXPERIMENT"):
            refuse(f"blocked for {blk['why']}: only the human clears that (human {iid} unblock), or park it (LATER/HUMAN)")
        extra = {"check_fails": 0, "blocked": None}
        if to == "EXPERIMENT":
            from .experiment import new_experiment
            old = st.get("experiment") or {}
            if restart and old.get("base_commit"):
                # throw the branch's commits away (an overfit result, a dead end) and start again from where the
                # experiment began, with a new baseline
                from . import repo
                repo.reset_to(f, iid, old["base_commit"])
                old = {}
            extra["experiment"] = new_experiment(f, metric or (st.get("experiment") or {}).get("metric"),
                                                 guard or (st.get("experiment") or {}).get("guard"),
                                                 budget or (st.get("experiment") or {}).get("budget"), base=old)
        if to == "HUMAN":
            st.update(extra)
            return {"item": iid, "stage": park(f, st, "orchestrator", [reason], "SPEC", reason)["stage"]}
        move(f, st, to, "orchestrator", reason, **extra)
    return {"item": iid, "stage": to}


def cmd_answer(f: Fleet, iid, file) -> dict:
    p = inside(f.root / file, f.work / "orchestrator")
    if not p or not p.is_file():
        refuse("--file must be your answer under work/orchestrator/")
    with FleetLock(f.work):
        st = load_item(f, iid)
        st.setdefault("answers", []).append({"at": iso(), "file": rel(f, p)})
        for q in st.get("human", []):
            if q.get("decision") == "ask" and not q.get("answered"):
                q["answered"] = iso()
        save_item(f, st)
    return {"item": iid, "answered": rel(f, p)}


def check_spec_text(f: Fleet, text: str) -> str | None:
    sections = f.section("pipeline").get("spec_sections") or []
    missing = [s for s in sections if not re.search(rf"^## {re.escape(s)}\b", text, re.M)]
    if missing:
        return f"the spec lacks {', '.join('## ' + s for s in missing)}"
    if EM_DASH in text:
        return "house style: no em dashes in the spec"
    m = re.search(r"^## References\s*\n(.*?)(?=^## |\Z)", text, re.S | re.M)
    if m:
        bad = [ln for ln in m.group(1).splitlines() if ln.strip().startswith(("-", "*"))
               and not re.search(r"https?://|\b10\.\d{4,9}/|arxiv:\s*\d", ln, re.I)]
        if bad:
            return f"every reference needs a URL, a DOI or an arXiv id: {bad[0].strip()[:120]}"
    return None


def cmd_submit_spec(f: Fleet, iid) -> dict:
    with FleetLock(f.work):
        st = load_item(f, iid)
        if st["stage"] != "SPEC":
            refuse(f"{iid} is at {st['stage']}, not SPEC")
        p = spec_path(f, iid)
        if not p.exists():
            refuse(f"write {rel(f, p)} first (template: agents/SPEC-TEMPLATE.md)")
        why = check_spec_text(f, p.read_text(errors="replace"))
        if why:
            refuse(why)
        g, why = spec_gates(f, iid)
        if why:
            refuse(why)
        st["gates"] = g
        nxt = spec_target(f)
        if nxt == "BUILD":           # no reviewer in this fleet: the gates decide alone
            return spec_approved(f, st, "spec-writer", "spec submitted (no spec review in this fleet)")
        move(f, st, nxt, "spec-writer", f"spec round {st.get('round', 0)} submitted")
    return {"item": iid, "stage": nxt, "human_reasons": human_reasons(f, g, (st.get("preapproved") or {}).get("gates"))}


def spec_approved(f: Fleet, st: dict, by: str, note: str) -> dict:
    g = st.get("gates") or {}
    tripped = gate_list(f, g, (st.get("preapproved") or {}).get("gates"))
    reasons = [t for _, t in tripped]
    st["round"] = 0
    if reasons:
        park(f, st, by, reasons, "BUILD", "spec approved; waits for a decision before building: " + "; ".join(reasons),
             keys=[k for k, _ in tripped])
    else:
        move(f, st, "BUILD", by, note)
    return {"item": st["id"], "stage": st["stage"], "human_reasons": reasons}


def parse_review(path: Path, want: str) -> tuple[str, dict]:
    text = Path(path).read_text(errors="replace")
    m = re.search(r"^\**Verdict:?\**\s*:?\s*(APPROVE|CHANGES)\b", text, re.M | re.I)
    if not m:
        refuse(f"{path.name} has no 'Verdict: APPROVE' or 'Verdict: CHANGES' line")
    v = m.group(1).upper()
    if v != want:
        refuse(f"{path.name} says Verdict: {v}, but the command says {want}")
    issues = {k: len(re.findall(rf"^\s*[-*]\s*\**{k}\b", text, re.M)) for k in ("BLOCKER", "MAJOR", "MINOR")}
    if v == "APPROVE" and issues["BLOCKER"]:
        refuse("an APPROVE can't list a BLOCKER: make it CHANGES, or downgrade the issue with a reason")
    if v == "CHANGES" and not sum(issues.values()):
        refuse("CHANGES needs at least one '- BLOCKER:', '- MAJOR:' or '- MINOR:' line")
    if EM_DASH in text:
        refuse("house style: no em dashes in the review")
    return v, issues


def cmd_verdict(f: Fleet, iid, verdict, file) -> dict:
    verdict = str(verdict).upper()
    with FleetLock(f.work):
        st = load_item(f, iid)
        if st["stage"] not in ("SPEC_REVIEW", "CODE_REVIEW"):
            refuse(f"{iid} is at {st['stage']}; verdicts are for SPEC_REVIEW and CODE_REVIEW")
        kind = "spec" if st["stage"] == "SPEC_REVIEW" else "code"
        want = (f.work / "reviews" / iid / f"{kind}-r{st.get('round', 0)}.md").resolve()
        p = inside(f.root / file, f.work / "reviews" / iid)
        if not p or p != want:
            refuse(f"the review for this round must be {rel(f, want)}")
        if not p.exists():
            refuse(f"{rel(f, p)} is missing")
        v, issues = parse_review(p, verdict)
        st.setdefault("verdicts", []).append({"at": iso(), "stage": st["stage"], "round": st.get("round", 0),
                                              "verdict": v, "file": rel(f, p), "issues": issues})
        rounds = int(f.section("fleet").get("max_review_rounds", 3))
        if v == "APPROVE" and kind == "spec":
            g, why = spec_gates(f, iid)
            if why:
                refuse(why)
            st["gates"] = g
            return {"verdict": v, **spec_approved(f, st, "reviewer",
                                                  f"spec approved ({issues['MAJOR']} major, {issues['MINOR']} minor)")}
        if v == "APPROVE":
            st["round"] = 0
            move(f, st, "READY", "reviewer", "code approved")
        else:
            st["round"] = int(st.get("round", 0)) + 1
            if st["round"] >= rounds:
                park(f, st, "reviewer", [f"{kind} review still CHANGES after {rounds} rounds"],
                     "BUILD" if kind == "spec" else "READY",
                     f"{kind} review: still CHANGES after {rounds} rounds; a decision is needed", keys=["review_deadlock"])
            else:
                move(f, st, "SPEC" if kind == "spec" else "BUILD", "reviewer",
                     f"{kind} review CHANGES: {issues['BLOCKER']} blocker, {issues['MAJOR']} major, {issues['MINOR']} minor")
    return {"item": iid, "verdict": v, "stage": st["stage"], "round": st.get("round", 0)}


def cmd_submit_build(f: Fleet, iid) -> dict:
    from . import repo
    with FleetLock(f.work):
        st = load_item(f, iid)
        if st["stage"] != "BUILD":
            refuse(f"{iid} is at {st['stage']}, not BUILD")
        notes = f.work / "builds" / iid / "NOTES.md"
        if not notes.exists():
            refuse(f"write {rel(f, notes)} first: what you changed, the tests you ran and their result")
        s = repo.item_status(f, iid)
        if not s.get("worktree"):
            refuse(f"no worktree for this item: arfleet repo worktree {iid}")
        if s.get("dirty"):
            refuse("the worktree has uncommitted changes: commit them (arfleet repo commit) or undo them")
        if int(s.get("ahead") or 0) < 1:
            refuse("the branch has no commits ahead of main")
        st["built_head"] = s.get("head")
        st["built_from"] = "BUILD"
        move(f, st, "CHECKS", "engineer", f"build submitted at {str(s.get('head'))[:10]}")
    return {"item": iid, "stage": "CHECKS", "head": s.get("head")}


def cmd_validated(f: Fleet, iid, note) -> dict:
    with FleetLock(f.work):
        st = load_item(f, iid)
        if st["stage"] != "VALIDATION":
            refuse(f"{iid} is at {st['stage']}, not VALIDATION")
        want = (f.work / "validation" / f"{iid}-r{st.get('round', 0)}.md").resolve()
        p = inside(f.root / note, f.work / "validation")
        if not p or p != want or not p.exists():
            refuse(f"write the note to {rel(f, want)} first")
        m = re.search(r"^\**Result:?\**\s*:?\s*(OK|CONCERN)\b", p.read_text(errors="replace"), re.M | re.I)
        if not m:
            refuse("the note needs a 'Result: OK' or 'Result: CONCERN' line")
        st["validation"] = {"at": iso(), "file": rel(f, p), "result": m.group(1).upper()}
        nxt = after_validation(f)
        if nxt == "READY" and m.group(1).upper() == "CONCERN":
            park(f, st, "validator", ["validation raised a concern and no reviewer is enabled"], "READY",
                 "validation CONCERN; a decision is needed", keys=["validation_concern"])
        else:
            move(f, st, nxt, "validator", f"validation {m.group(1).upper()}")
    return {"item": iid, "stage": st["stage"], "result": m.group(1).upper()}


def cmd_blocked(f: Fleet, iid, why, detail, other=None) -> dict:
    """An agent says it cannot go on with this item, and why: the item leaves at once instead of burning three runs
    before stuck detection sends it to ERROR (lesson). needs-item names the item it waits for and is released
    automatically when that one lands."""
    if why not in BLOCK_WHY:
        refuse(f"--why must be one of {', '.join(BLOCK_WHY)}")
    if not str(detail or "").strip():
        refuse("--detail: say exactly what is missing")
    with FleetLock(f.work):
        st = load_item(f, iid)
        if st["stage"] not in ("SPEC", "SPEC_REVIEW", "BUILD", "EXPERIMENT", "VALIDATION", "CODE_REVIEW"):
            refuse(f"{iid} is at {st['stage']}; blocked is for items being worked on")
        who = caller() or "session"
        rec = {"at": iso(), "by": who, "why": why, "detail": str(detail)[:1500], "from": st["stage"], "item": None}
        if why == "needs-item":
            if not other:
                refuse("needs-item: name the item with --item")
            load_item(f, other)
            if deps_cycle(f, iid, [other]):
                refuse("waiting for that item would make a cycle")
            rec["item"] = other
            st["depends_on"] = sorted(set(st.get("depends_on") or []) | {other})
        if why == "needs-human":
            st["blocked"] = rec
            park(f, st, who, [detail], st["stage"], f"blocked: {why}: {detail}")
        elif why == "spec-wrong" and st["stage"] in ("BUILD",) and has_approved_spec(st):
            st["blocked"] = rec
            move(f, st, "BLOCKED", who, f"blocked: the approved spec can't be built as written: {detail}")
        else:
            st["blocked"] = rec
            move(f, st, "BLOCKED", who, f"blocked: {why}: {detail}")
    return {"item": iid, "stage": st["stage"], "why": why}


def ready_problems(f: Fleet, st: dict) -> str | None:
    """Why the orchestrator may not approve this READY item, or None."""
    if not f.section("orchestrator_powers").get("approve_ready"):
        return "this fleet keeps approval for the human (orchestrator_powers.approve_ready is off)"
    if st.get("human_final"):
        return "a human gate stopped this item earlier, so the human approves it"
    if st.get("kind") in (f.section("pipeline").get("human_final_kinds") or []):
        return f"items of kind {st['kind']} are approved by the human"
    if role_enabled(f, "reviewer") and f.section("pipeline").get("code_review", True):
        last = [v for v in st.get("verdicts", []) if v.get("stage") == "CODE_REVIEW"][-1:]
        if not last or last[0].get("verdict") != "APPROVE":
            return "no code review APPROVE on record"
    last_checks = (st.get("checks") or [None])[-1]
    if not last_checks or not last_checks.get("ok"):
        return "the last automatic checks did not pass"
    from . import repo
    head = repo.item_status(f, st["id"]).get("head")
    if st.get("built_head") and head != st["built_head"]:
        return "the branch moved after the checks ran; it goes back through them"
    return None


def cmd_decide(f: Fleet, iid, decision, file) -> dict:
    """The orchestrator's decision on a READY item (when it has approve_ready) or a DECIDE item (a gate fleet.json lets
    it decide): approve, changes, decline or later, with its reasons in work/orchestrator/decisions/."""
    if decision not in ("approve", "changes", "decline", "later"):
        refuse("the decision is approve, changes, decline or later")
    p = inside(f.root / file, f.work / "orchestrator" / "decisions")
    if not p or not p.is_file():
        refuse("--file must be your reasons under work/orchestrator/decisions/")
    why = p.read_text(errors="replace").strip()
    if not why:
        refuse("the decision file is empty: say what you checked and why")
    if EM_DASH in why:
        refuse("house style: no em dashes in the decision")
    with FleetLock(f.work):
        st = load_item(f, iid)
        if st["stage"] not in ("READY", "DECIDE"):
            refuse(f"{iid} is at {st['stage']}; decide is for READY and DECIDE items")
        rec = {"at": iso(), "by": "orchestrator", "decision": decision, "file": rel(f, p)}
        st.setdefault("decisions", []).append(rec)
        note = f"orchestrator: {decision} ({rel(f, p)})"
        if decision == "approve" and st["stage"] == "READY":
            prob = ready_problems(f, st)
            if prob:
                refuse(prob)
            from . import repo
            head = repo.item_status(f, iid).get("head")
            st.setdefault("approvals", []).append({"at": iso(), "by": "orchestrator", "note": why[:1000], "head": head})
            move(f, st, "APPROVED", "orchestrator", note, approved_head=head)
        elif decision == "approve":
            target = (st.get("park") or {}).get("on_approve")
            if not target or (ORDER.get(target, 99) <= ORDER["SPEC"] and has_approved_spec(st)):
                refuse("this item has no safe next stage recorded: send it to the human (changes, with your reasons)")
            move(f, st, target, "orchestrator", note, park=None, round=0)
        elif decision == "changes":
            back = "SPEC" if (st.get("park") or {}).get("from") in ("SPEC_REVIEW", "SPEC") and st["stage"] == "DECIDE" \
                else "BUILD"
            move(f, st, back, "orchestrator", note, park=None)
        else:
            move(f, st, "DECLINED" if decision == "decline" else "LATER", "orchestrator", note, park=None)
    return {"item": iid, "stage": st["stage"]}


def cmd_approve(f: Fleet, iid, note) -> dict:
    """A READY item approved by the orchestrator with a one-line note (decide approve with a file is the same)."""
    if not str(note or "").strip():
        refuse("say why (--note): the evidence you checked")
    with FleetLock(f.work):
        st = load_item(f, iid)
        if st["stage"] != "READY":
            refuse(f"{iid} is at {st['stage']}, not READY")
        prob = ready_problems(f, st)
        if prob:
            refuse(prob)
        from . import repo
        head = repo.item_status(f, iid).get("head")
        st.setdefault("approvals", []).append({"at": iso(), "by": "orchestrator", "note": str(note)[:1000], "head": head})
        move(f, st, "APPROVED", "orchestrator", "approved by the orchestrator: " + str(note)[:300], approved_head=head)
    return {"item": iid, "stage": "APPROVED"}


def cmd_release(f: Fleet, iid, value) -> dict:
    """The orchestrator puts an item in a release group, or takes it out (none): ship it alone or with the group."""
    with FleetLock(f.work):
        st = load_item(f, iid)
        if st["stage"] in CLOSED:
            refuse(f"{iid} is {st['stage']}")
        v = None if str(value).lower() == "none" else str(value).strip()[:40]
        if v is not None and not re.fullmatch(r"[A-Za-z0-9._-]{1,40}", v):
            refuse("a release name: letters, digits, dots, dashes")
        old = st.get("release")
        st["release"] = v
        st["history"].append({"at": iso(), "by": caller() or "human", "from": st["stage"], "to": st["stage"],
                              "note": f"release {old or 'none'} -> {v or 'none'}"})
        save_item(f, st)
    return {"item": iid, "release": v}


# ------------------------------------------------------------------ the human's commands
def human_decide(f: Fleet, iid, decision, note="", to=None, gates=None) -> dict:
    require_human()
    st = load_item(f, iid)
    rec = {"at": iso(), "decision": decision, "note": str(note or "")[:2000], "by": "human"}
    if decision == "preapprove":
        gl = [x.strip() for x in (gates or []) if x.strip()]
        if not gl or any(x not in PREAPPROVABLE for x in gl):
            refuse(f"preapprove needs --gates from: {', '.join(PREAPPROVABLE)}")
        if st["stage"] not in ("IDEA", "LATER", "HUMAN", "SPEC", "SPEC_REVIEW"):
            refuse(f"{iid} is at {st['stage']}: gates are pre-approved before the build")
        pre = st.setdefault("preapproved", {"gates": []})
        pre["gates"] = sorted(set(pre.get("gates") or []) | set(gl))
        pre.update({"at": iso(), "note": rec["note"]})
        st.setdefault("human", []).append({**rec, "gates": gl})
        st["history"].append({"at": iso(), "by": "human", "from": st["stage"], "to": st["stage"],
                              "note": f"pre-approved {', '.join(gl)}"})
        save_item(f, st)
        return st
    if decision == "approve" and st["stage"] == "READY":
        from . import repo
        head = repo.item_status(f, iid).get("head")
        st.setdefault("human", []).append(rec)
        st.setdefault("approvals", []).append({"at": iso(), "by": "human", "note": rec["note"], "head": head})
        return move(f, st, "APPROVED", "human", "approved by the human" + (f": {note}" if note else ""),
                    approved_head=head)
    if decision == "approve" and st["stage"] in ("HUMAN", "DECIDE"):
        target = to or (st.get("park") or {}).get("on_approve")
        if not target:
            refuse(f"{iid} has no recorded next stage: say where it goes (--to)")
        if not to and ORDER.get(target, 99) <= ORDER["SPEC"] and has_approved_spec(st):
            refuse(f"approving would send {iid} back to {target}, but its spec was already approved: say where it goes "
                   f"(--to BUILD, READY ...)")
        if target not in ("SPEC", "BUILD", "EXPERIMENT", "READY", "CODE_REVIEW", "VALIDATION", "SPEC_REVIEW"):
            refuse(f"approve can't send an item to {target}")
        if target == "READY":
            st["human_final"] = True
        st.setdefault("human", []).append(rec)
        return move(f, st, target, "human", "the human: go ahead" + (f": {note}" if note else ""), round=0, park=None,
                    blocked=None)
    if decision == "unblock" and st["stage"] in ("BLOCKED", "HUMAN", "DECIDE"):
        blk = st.get("blocked") or {}
        target = to or blk.get("from") or (st.get("park") or {}).get("from")
        if target not in ("SPEC", "BUILD", "EXPERIMENT", "VALIDATION", "CODE_REVIEW", "SPEC_REVIEW"):
            refuse("unblock: say where it goes (--to SPEC|BUILD|EXPERIMENT|...)")
        st.setdefault("human", []).append(rec)
        return move(f, st, target, "human", "unblocked by the human" + (f": {note}" if note else ""), blocked=None,
                    park=None, check_fails=0)
    if decision == "done" and st["stage"] in OPEN:
        st.setdefault("human", []).append(rec)
        return move(f, st, "DONE", "human", note or "done outside the pipeline")
    if decision == "decline" and st["stage"] in OPEN:
        st.setdefault("human", []).append(rec)
        return move(f, st, "DECLINED", "human", "declined by the human" + (f": {note}" if note else ""))
    if decision == "ask" and st["stage"] in OPEN:
        st.setdefault("human", []).append(rec)
        save_item(f, st)
        return st
    if decision == "resume" and to in ("IDEA", "SPEC", "BUILD", "EXPERIMENT", "LATER", "READY") and st["stage"] in OPEN:
        st.setdefault("human", []).append(rec)
        return move(f, st, to, "human", "the human: " + (note or f"back to {to}"), round=0, check_fails=0, park=None,
                    blocked=None)
    refuse(f"{iid} is at {st['stage']}: '{decision}' doesn't apply"
           + (" (resume needs --to IDEA|SPEC|BUILD|EXPERIMENT|LATER|READY)" if decision == "resume" else ""))


def cmd_human(f: Fleet, iid, decision, note="", to=None, gates=None) -> dict:
    with FleetLock(f.work):
        st = human_decide(f, iid, decision, note, to, gates)
    return {"item": iid, "stage": st["stage"]}


def cmd_note(f: Fleet, iid, text, by="human") -> dict:
    require_human()
    with FleetLock(f.work):
        st = load_item(f, iid)
        st.setdefault("notes", []).append({"at": iso(), "by": by, "text": str(text)[:2000]})
        st["history"].append({"at": iso(), "by": by, "from": st["stage"], "to": st["stage"], "note": "note: " + str(text)[:300]})
        save_item(f, st)
    return {"item": iid, "noted": True}


# ------------------------------------------------------------------ runner steps (deterministic, no Claude)
def dep_ready(f: Fleet, dep: dict | None) -> bool:
    if not dep:
        return True
    need = f.section("pipeline").get("dependency_ready", "MERGED")
    if dep["stage"] in ("MERGED", "DONE"):
        return True
    return need in ORDER and dep["stage"] in ORDER and ORDER[dep["stage"]] >= ORDER[need]


def deps_met(f: Fleet, st: dict, index: dict | None = None) -> bool:
    index = index or {it["id"]: it for it in all_items(f)}
    return all(dep_ready(f, index.get(d)) for d in st.get("depends_on") or [])


def release_blocked(f: Fleet) -> list[dict]:
    """BLOCKED items waiting for another item (needs-item) go back to work once it has landed."""
    done = []
    items = all_items(f)
    index = {it["id"]: it for it in items}
    for st in items:
        blk = st.get("blocked") or {}
        if st["stage"] == "BLOCKED" and blk.get("why") == "needs-item" and deps_met(f, st, index):
            with FleetLock(f.work):
                s2 = load_item(f, st["id"])
                move(f, s2, blk.get("from") or "BUILD", "runner", f"{blk.get('item')} has landed; back to work", blocked=None)
            done.append({"item": st["id"], "to": blk.get("from")})
    return done


def release_hold(f: Fleet, st: dict, items: list[dict]) -> str | None:
    """A release group merges together, except an item another open member depends on: that one goes first, or the
    group deadlocks (lesson: B built on A while A waited for the whole group). None = free to merge."""
    rel_ = st.get("release")
    if not rel_:
        return None
    group = [x for x in items if x.get("release") == rel_ and x["stage"] not in ("DECLINED", "DONE")]
    needed = any(st["id"] in (x.get("depends_on") or []) for x in group if x["stage"] not in CLOSED)
    if needed:
        return None
    waiting = [x["id"] for x in group if x["id"] != st["id"] and ORDER.get(x["stage"], -1) < ORDER["APPROVED"]]
    if waiting:
        return f"release {rel_} merges together; waiting for {', '.join(waiting)}"
    return None


def stuck_after_run(f: Fleet, iid: str, pending: dict, agent: str, code: int) -> str:
    """After a run on an item: if the item's (stage, round) didn't change, count a try; at fleet.stuck_tries, ERROR."""
    if not iid or not ID_RE.match(iid) or not (item_dir(f, iid) / "STATE.json").exists():
        return ""
    with FleetLock(f.work):
        it = load_item(f, iid)
        moved = (it["stage"], it.get("round")) != (pending.get("stage"), pending.get("round"))
        if it["stage"] == "EXPERIMENT" and pending.get("stage") == "EXPERIMENT":
            moved = int((it.get("experiment") or {}).get("iterations", 0)) > int(pending.get("iterations") or 0)
        if moved or it["stage"] not in OPEN or it["stage"] in ("CHECKS", "HUMAN", "BLOCKED", "ERROR"):
            return ""
        it.setdefault("progress", {})["tries"] = int(it["progress"].get("tries", 0)) + 1
        tries, lim = it["progress"]["tries"], int(f.section("fleet").get("stuck_tries", 3))
        if tries >= lim:
            move(f, it, "ERROR", "runner", f"no progress after {tries} {agent} runs at {pending.get('stage')} (last exit "
                                           f"{code}); see the run transcripts")
            return f"{iid} -> ERROR (no progress after {tries} runs)"
        save_item(f, it)
        return f"{iid}: no progress this run ({tries} of {lim})"


def run_checks(f: Fleet, iid: str, by: str = "runner") -> dict:
    """CHECKS -> the next stage when every automatic check passes, else back to where the build came from (three
    failures in a row: ERROR)."""
    from . import checks
    st = load_item(f, iid)
    if st["stage"] != "CHECKS":
        return {"item": iid, "skipped": f"at {st['stage']}"}
    res = checks.run_all(f, st)
    stamp = res.get("at", iso()).replace(":", "").replace("-", "")
    path = f.work / "checks" / iid / f"checks-{stamp}.json"
    save_json(path, res)
    failed = [c for c in res.get("checks", []) if not c.get("ok")]
    with FleetLock(f.work):
        st = load_item(f, iid)
        st.setdefault("checks", []).append({"at": iso(), "ok": bool(res.get("ok")), "file": rel(f, path),
                                            "failed": [c.get("name") for c in failed]})
        if res.get("ok"):
            st["check_fails"] = 0
            big = measured_reasons(f, st, res.get("bench"))
            if big:
                park(f, st, by, big, after_checks(f), "automatic checks passed; the measured change waits for a "
                                                     "decision: " + "; ".join(big), keys=["measured_change"])
            else:
                move(f, st, after_checks(f), by, "automatic checks passed")
        else:
            st["check_fails"] = int(st.get("check_fails", 0)) + 1
            note = "automatic checks failed: " + "; ".join(f"{c.get('name')}: {str(c.get('detail'))[:160]}" for c in failed)
            if any(c.get("name") == "holdout" for c in failed):
                # an overfit experiment is not the engineer's to patch: the orchestrator decides (a fresh budget with
                # another approach, or decline)
                move(f, st, "ERROR", by, "the held-out check failed: " + note)
            elif st["check_fails"] >= 3:
                move(f, st, "ERROR", by, f"checks failed 3 times in a row. Last: {note}")
            else:
                move(f, st, "BUILD", by, note)
    return {"item": iid, "ok": bool(res.get("ok")), "file": rel(f, path), "failed": [c.get("name") for c in failed]}


# ------------------------------------------------------------------ views
def cmd_list(f: Fleet, stage=None) -> list[dict]:
    return [brief(f, x, False) for x in all_items(f) if not stage or x["stage"] == stage.upper()]


def cmd_show(f: Fleet, iid) -> dict:
    st = load_item(f, iid)
    return {**brief(f, st), "history": st.get("history"), "verdicts": st.get("verdicts"), "checks": st.get("checks"),
            "validation": st.get("validation"), "answers": st.get("answers"),
            "waiting_on": OWNER_ROLE.get(st["stage"], "nobody (closed)")}


def summary_line(st: dict) -> str:
    rnd = f" r{st.get('round', 0)}" if st.get("round") else ""
    pr = f" PR {st['pr'].get('number')}" if st.get("pr") else ""
    return f"{st['id']:<40} {st['stage']:<12}{rnd:<4} {st.get('kind', ''):<10} {st['title'][:60]}{pr}"
