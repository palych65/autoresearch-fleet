"""The runner: one cycle of one agent, started by the scheduler.

    arfleet run <agent> [--force] [--dry-run] [--precheck-only] [--item ID]

  config check -> agent lock -> enabled? -> usage-limit cooldown (with a probe that ends it early) -> the tick (free,
  deterministic steps) for the orchestrator -> caps: fleet and agent runs today, weekly notional budget, the account's
  usage share, the agent's hours -> PRECHECK (plain Python, no Claude, no cost): WORK | IDLE | PROBLEM -> a run slot
  -> claude -p with the agent's prompt, allowlist, model and effort -> count the run -> after: stuck detection, the
  automatic checks of a submitted build, the research tally.

Exit codes: 0 work done (or dry run), 3 idle, 4 problem.
Forced runs (--force, the trust ladder) bypass schedules and caps and are not counted against the daily caps (lesson:
the trust ladder's forced runs once used up go-live day's cap).
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from . import claude, items as I
from .config import Fleet, check_config
from .locks import AgentLock, DirLock, RunSlot
from .util import hhmm, iso, isoweek, load_json, now, parse_iso, save_json, today

WORK, IDLE, PROBLEM = 0, 3, 4


# ------------------------------------------------------------------ runner state (private home)
class State:
    def __init__(self, f: Fleet):
        self.f = f
        self.lock = DirLock(f.locks / "state")

    def __enter__(self):
        t0 = time.time()
        while not self.lock.acquire():
            if time.time() - t0 > 60:
                break
            time.sleep(0.1)
        self.d = load_json(self.f.state_file, {}) or {}
        return self.d

    def __exit__(self, *exc):
        save_json(self.f.state_file, self.d)
        self.lock.release()


def rstate(f: Fleet) -> dict:
    return load_json(f.state_file, {}) or {}


def runs_today(f: Fleet, agent: str | None = None) -> int:
    d = rstate(f)
    if agent:
        return int(((d.get("agents") or {}).get(agent, {}).get("runs") or {}).get(today(), 0))
    return int((d.get("runs") or {}).get(today(), 0))


def spend_week(f: Fleet) -> float:
    return float((rstate(f).get("cost") or {}).get(isoweek(), 0) or 0)


def count_run(f: Fleet, agent: str, res: dict, forced: bool) -> None:
    cost = float((res.get("result") or {}).get("total_cost_usd") or 0)
    with State(f) as d:
        key = "forced_runs" if forced else "runs"
        d.setdefault(key, {})[today()] = int(d.get(key, {}).get(today(), 0)) + 1
        d[key] = dict(sorted(d[key].items())[-21:])
        if not forced:
            a = d.setdefault("agents", {}).setdefault(agent, {})
            mine = a.setdefault("runs", {})
            mine[today()] = int(mine.get(today(), 0)) + 1
            a["runs"] = dict(sorted(a["runs"].items())[-21:])
        wk = d.setdefault("cost", {})
        wk[isoweek()] = round(float(wk.get(isoweek(), 0)) + cost, 4)
        per = d.setdefault("cost_by_agent", {}).setdefault(isoweek(), {})
        per[agent] = round(float(per.get(agent, 0)) + cost, 4)
        d["cost"] = dict(sorted(d["cost"].items())[-8:])
        d["cost_by_agent"] = dict(sorted(d["cost_by_agent"].items())[-8:])


def cooldown_for(f: Fleet, agent: str) -> str | None:
    cds = rstate(f).get("cooldowns") or {}
    fam = claude.family(f, agent)
    for k in ("all", fam):
        until = parse_iso(cds.get(k))
        if until and until > now():
            return f"usage-limit cooldown ({k}) until {until:%a %H:%M}"
    return None


def set_cooldown(f: Fleet, lim: dict) -> bool:
    """Record a usage-limit stop. True when this is news (notify once, not once per cycle)."""
    with State(f) as d:
        cds = d.setdefault("cooldowns", {})
        old = parse_iso(cds.get(lim["family"]))
        cds[lim["family"]] = lim["until"]
        return not (old and old > now())


def usage_reason(f: Fleet) -> str | None:
    cfg = f.section("fleet")
    limit = float(cfg.get("max_account_utilization", 1.0))
    if limit >= 1.0:
        return None
    d = rstate(f)
    reading = d.get("usage") or {}
    age = (now() - parse_iso(reading.get("at"))).total_seconds() / 60 if parse_iso(reading.get("at")) else 1e9
    if age >= float(cfg.get("usage_probe_minutes", 20)):
        r = claude.probe_usage(f)
        if r:
            with State(f) as d2:
                d2["usage"] = r
            reading = r
    return claude.over_share(reading, limit)


# ------------------------------------------------------------------ logging and notices
def log(f: Fleet, agent: str, msg: str) -> None:
    f.logs.mkdir(parents=True, exist_ok=True)
    with open(f.logs / f"{agent}-{today()}.log", "a") as fh:
        fh.write(f"{iso()} {msg}\n")


def log_idle(f: Fleet, agent: str, reason: str) -> None:
    """One idle line an hour per agent, so the logs stay readable."""
    marker = f.logs / f".idle-{agent}"
    if not marker.exists() or time.time() - marker.stat().st_mtime > 3600 or marker.read_text() != reason[:200]:
        log(f, agent, f"idle: {reason}")
        f.logs.mkdir(parents=True, exist_ok=True)
        marker.write_text(reason[:200])


def notify(f: Fleet, subject: str, body: str) -> None:
    """An urgent notice: a file in the private outbox (the reporter includes it) and a desktop notification."""
    f.outbox.mkdir(parents=True, exist_ok=True)
    (f.outbox / f"notice-{iso().replace(':', '')}.md").write_text(f"# {subject}\n\n{body}\n")
    if sys.platform == "darwin" and not os.environ.get("ARFLEET_QUIET"):
        try:
            subprocess.run(["osascript", "-e", f'display notification {json.dumps(body[:200])} with title '
                                                f'{json.dumps(subject[:80])}'], timeout=10, capture_output=True)
        except (OSError, subprocess.TimeoutExpired):
            pass


# ------------------------------------------------------------------ the tick: deterministic steps, no Claude
def land(f: Fleet) -> list[dict]:
    """Approved items: merged locally (no remote) or pushed as a pull request; open pull requests followed, and merged
    when CI passed if the orchestrator has that power. Release groups and conflicts are respected."""
    from . import repo
    out = []
    items = I.all_items(f)
    powers = f.section("orchestrator_powers")
    for st in items:
        if st["stage"] not in ("APPROVED", "PR_OPEN"):
            continue
        hold = I.release_hold(f, st, items)
        try:
            if st["stage"] == "APPROVED" and not repo.tcfg(f).get("remote"):
                if hold:
                    out.append({"item": st["id"], "waiting": hold})
                    continue
                r = merge_local_or_return(f, st)
                out.append(r)
            elif st["stage"] == "APPROVED":
                r = repo.push(f, st)
                if r.get("pr"):
                    with I.FleetLock(f.work):
                        s2 = I.load_item(f, st["id"])
                        I.move(f, s2, "PR_OPEN", "runner", f"pull request {r['pr']['number']} opened", pr=r["pr"])
                out.append(r)
            else:
                s = repo.pr_state(f, st)
                if s.get("state") == "merged":
                    with I.FleetLock(f.work):
                        I.move(f, I.load_item(f, st["id"]), "MERGED", "runner", "pull request merged")
                    repo.prune(f, st["id"])
                    out.append({"item": st["id"], "merged": True})
                elif s.get("state") == "closed":
                    with I.FleetLock(f.work):
                        I.move(f, I.load_item(f, st["id"]), "LATER", "runner", "pull request closed without merging")
                    out.append({"item": st["id"], "closed": True})
                elif s.get("state") == "open" and powers.get("merge_when_ci_passes") and not hold:
                    r = repo.merge_pr(f, st)
                    if r.get("merged"):
                        with I.FleetLock(f.work):
                            I.move(f, I.load_item(f, st["id"]), "MERGED", "runner",
                                   f"merged after CI passed (orchestrator power): {str(r['merged'])[:10]}")
                    out.append(r)
        except SystemExit as e:
            out.append({"item": st["id"], "error": getattr(e, "msg", str(e))})
    return out


def merge_local_or_return(f: Fleet, st: dict) -> dict:
    """Merge into the local main; a conflict sends the item back to BUILD to rebase (lesson: parallel branches that
    touched the same lines collided at merge time)."""
    from . import repo
    t = f.target
    probe = repo.git(t, "merge", "--no-commit", "--no-ff", repo.branch(f, st["id"]), check=False)
    conflict = bool(repo.git(t, "diff", "--name-only", "--diff-filter=U", check=False))
    repo.git(t, "merge", "--abort", check=False)
    if conflict:
        with I.FleetLock(f.work):
            I.move(f, I.load_item(f, st["id"]), "BUILD", "runner", "conflicts with main: bring the branch up to date "
                                                                  "with main and resubmit")
        return {"item": st["id"], "conflict": True, "detail": probe[-200:]}
    r = repo.merge_local(f, st)
    with I.FleetLock(f.work):
        I.move(f, I.load_item(f, st["id"]), "MERGED", "runner", f"merged into main locally at {r['merged'][:10]}")
    repo.prune(f, st["id"])
    return r


def tick(f: Fleet) -> dict:
    """Every few minutes (its own schedule) and before every orchestrator precheck: free, deterministic work."""
    from . import ledger, lit
    lk = DirLock(f.locks / "tick")
    if not lk.acquire():
        return {"skipped": "another tick is running"}
    try:
        res = {"at": iso(), "released": I.release_blocked(f), "landed": land(f)}
        try:
            res["goals"] = ledger.measure_due(f)
        except SystemExit as e:
            res["goals"] = {"error": getattr(e, "msg", str(e))}
        if any(f.role(a) == "researcher" and f.agent(a).get("enabled") for a in f.agents()):
            try:
                res["literature"] = lit.scan_if_due(f)
            except Exception as e:  # noqa: BLE001  (an unreachable index must not stop the tick)
                res["literature"] = {"error": f"{type(e).__name__}: {e}"}
        return res
    finally:
        lk.release()


# ------------------------------------------------------------------ prechecks: plain Python, no Claude
def common_ctx(f: Fleet, agent: str) -> dict:
    return {"agent": agent, "role": f.role(agent), "now": iso(), "week": isoweek(),
            "fleet": {"runs_today": runs_today(f), "max_runs_per_day": f.section("fleet").get("max_runs_per_day"),
                      "spend_this_week_usd": round(spend_week(f), 2)},
            "files": {"instructions": f"agents/{agent}/INSTRUCTIONS.md", "common": "agents/COMMON.md"}}


def first(items: list[dict], stages, f: Fleet, pin: str | None, need_deps=False) -> dict | None:
    index = {it["id"]: it for it in items}
    for stage in stages:
        for it in I.by_stage(items).get(stage) or []:
            if pin and it["id"] != pin:
                continue
            if need_deps and not I.deps_met(f, it, index):
                continue
            return it
    return None


def slot_done(f: Fleet, agent: str, mode: str) -> bool:
    return ((rstate(f).get("agents") or {}).get(agent, {}).get("slots") or {}).get(mode) == today()


def queue_lines(p: Path, prefix: str = "") -> list[str]:
    if not p.exists():
        return []
    out = []
    for ln in p.read_text(errors="replace").splitlines():
        if ln.startswith("- [ ] ") and ln[6:].strip().lower().startswith(prefix):
            out.append(ln[6:].strip())
    return out


def open_asks(st: dict) -> list[dict]:
    """The human's questions on an item (human <id> ask --note) that the orchestrator hasn't answered yet."""
    return [q for q in st.get("human") or [] if q.get("decision") == "ask" and not q.get("answered")]


def orchestrator_fingerprint(f: Fleet, agent: str) -> str:
    """What the orchestrator decides on, hashed: unchanged since its last run means there is nothing new to decide."""
    from . import ledger
    read = set(((rstate(f).get("agents") or {}).get(agent, {}).get("inbox_read")) or [])
    inbox = sorted(p.name for p in (f.work / "inbox").glob("*.md")) if (f.work / "inbox").exists() else []
    items = [(x["id"], x["stage"], x.get("round")) for x in I.all_items(f)
             if x["stage"] in ("IDEA", "ERROR", "BLOCKED", "READY", "HUMAN", "DECIDE", "LATER")]
    asks = sorted(x["id"] for x in I.all_items(f) if open_asks(x))
    goals = [(g["id"], g["status"], g.get("plateau")) for g in ledger.summary(f)]
    from . import lab
    blob = json.dumps([items, goals, [n for n in inbox if n not in read], asks, len(lab.questions(f))], sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def pre_orchestrator(f: Fleet, agent: str, force: bool, pin: str | None, tick_res: dict) -> tuple:
    from . import ledger
    items = I.all_items(f)
    stages = I.by_stage(items)
    powers = f.section("orchestrator_powers")
    goals = ledger.summary(f)
    inbox = sorted((f.work / "inbox").glob("*.md")) if (f.work / "inbox").exists() else []
    a = (rstate(f).get("agents") or {}).get(agent, {})
    read = set(a.get("inbox_read") or [])
    unread = [p for p in inbox if p.name not in read]
    since = a.get("last_ok") or ""
    new_later = [x for x in stages.get("LATER") or [] if (x.get("stage_since") or "") > since]
    reasons = []
    for label, key in (("idea(s) to triage", "IDEA"), ("item(s) in ERROR", "ERROR"), ("item(s) BLOCKED", "BLOCKED")):
        if stages.get(key):
            reasons.append(f"{len(stages[key])} {label}")
    if powers.get("approve_ready") and stages.get("READY"):
        reasons.append(f"{len(stages['READY'])} item(s) READY")
    if unread:
        reasons.append(f"{len(unread)} note(s) from the human")
    asks = [x for x in items if open_asks(x)]
    if asks:
        reasons.append(f"{len(asks)} question(s) from the human on items")
    if stages.get("DECIDE"):
        reasons.append(f"{len(stages['DECIDE'])} item(s) to DECIDE")
    if new_later:
        reasons.append(f"{len(new_later)} item(s) newly parked at LATER")
    active = [g for g in goals if g["status"] == "active"]
    if powers.get("set_goals") and not active:
        reasons.append("no active goals")
    if any(g.get("plateau") for g in active):
        reasons.append("a goal has plateaued")
    from . import lab
    qs = lab.questions(f)
    qmin = int(f.section("research").get("questions_min", 3))
    if any(f.role(x) == "researcher" and f.agent(x).get("enabled") for x in f.agents()) and len(qs) < qmin:
        reasons.append(f"{len(qs)} open research question(s), fewer than {qmin}")
    plan_day = int(f.agent(agent).get("plan_weekday", 1))
    plan_file = f.work / "orchestrator" / "plans" / f"{isoweek()}.md"
    mode = "triage"
    if now().isoweekday() == plan_day and not plan_file.exists() and not slot_done(f, agent, "plan"):
        mode = "plan"
        reasons.insert(0, f"the plan for {isoweek()}")
    fp = orchestrator_fingerprint(f, agent)
    if not force and mode == "triage":
        if not reasons:
            return IDLE, "nothing to decide: no ideas, errors, blocks, notes or goal changes", {}
        if fp == a.get("fingerprint"):
            return IDLE, "nothing changed since the last run (" + "; ".join(reasons) + ")", {}
    queues = {}
    for ag in f.enabled_agents():
        role = f.role(ag)
        owned = [s for s, r in I.OWNER_ROLE.items() if r == role]
        queues[ag] = {"waiting": sum(len(stages.get(s) or []) for s in owned), "stages": owned,
                      "runs_today": runs_today(f, ag), "cap": f.agent(ag).get("max_runs_per_day")}
    ctx = {**common_ctx(f, agent), "mode": mode, "why": reasons or ["forced"], "fingerprint": fp,
           "powers": {k: bool(v) for k, v in powers.items()},
           "stages": {k: len(v) for k, v in stages.items()}, "goals": goals, "queues": queues,
           "ideas": [{**I.brief(f, x), **({"evidence": x["evidence"]} if x.get("evidence") else {})}
                     for x in sorted(stages.get("IDEA") or [], key=lambda x: 0 if x.get("evidence") else 1)[:15]],
           "research": {"questions": qs, "questions_min": qmin,
                        "questions_max": int(f.section("research").get("questions_max", 8)),
                        "hypotheses": {s: sum(1 for h in lab.hyps(f) if h["status"] == s)
                                       for s in ("open", "lab", "supported", "refuted", "inconclusive", "idea")},
                        "labs": lab.cmd_list(f)[-5:]},
           "errors": [{**I.brief(f, x), "history": x["history"][-4:]} for x in stages.get("ERROR") or []],
           "blocked": [I.brief(f, x) for x in stages.get("BLOCKED") or []],
           "waiting_for_human": [{**I.brief(f, x, False), "reasons": (x.get("park") or {}).get("reasons")}
                                 for x in stages.get("HUMAN") or []],
           "ready": [I.brief(f, x) for x in stages.get("READY") or []],
           "newly_later": [I.brief(f, x, False) for x in new_later],
           "in_progress": [I.brief(f, x, False) for s in I.WORK_STAGES if s != "READY" for x in stages.get(s) or []],
           "human_notes": [str(p.relative_to(f.root)) for p in unread],
           "human_questions": [{**I.brief(f, x, False), "questions": open_asks(x)} for x in asks],
           "to_decide": [{**I.brief(f, x), "reasons": (x.get("park") or {}).get("reasons"),
                          "on_approve": (x.get("park") or {}).get("on_approve")} for x in stages.get("DECIDE") or []],
           "tick": tick_res, "plan_file": str(plan_file.relative_to(f.root)),
           "metrics": {k: {"direction": v.get("direction", "higher"), "about": v.get("about", "")}
                       for k, v in f.section("metrics").items()},
           "guards": list(f.section("guards"))}
    return WORK, f"{mode}: " + "; ".join(reasons or ["forced"]), ctx


def pre_researcher(f: Fleet, agent: str, force: bool, pin: str | None, tick_res: dict) -> tuple:
    from . import lit, research
    cfg = f.section("research")
    q = f.work / "research" / "QUEUE.md"
    asked = queue_lines(q)
    if asked and not slot_done(f, agent, "asked"):           # the orchestrator's questions come first, any day
        return WORK, f"{len(asked)} research question(s) from the orchestrator", {
            **common_ctx(f, agent), "mode": "asked", "questions": asked[:5], "queue": "work/research/QUEUE.md"}
    day = now().isoweekday()
    lc, mc = cfg.get("literature") or {}, cfg.get("market") or {}
    cands = lit.pending(f)
    if (force or (day in lc.get("days", []) and not slot_done(f, agent, "literature"))) and cands \
            and (force or not research.saturated(f, "literature")):
        n = int(lc.get("papers_per_run", 6))
        return WORK, f"{len(cands)} new paper(s) to screen; up to {n} this run", {
            **common_ctx(f, agent), "mode": "literature", "candidates": cands[:max(3 * n, 15)],
            "candidates_total": len(cands), "cards_this_run": n, "cards_dir": "work/research/literature/"}
    # between scans: take turns between competitor research and one standing research question
    from . import lab
    profiles = sorted(research.profiles_dir(f).glob("*.json")) if research.profiles_dir(f).exists() else []
    stale = [p.name for p in profiles if (now() - (parse_iso((load_json(p, {}) or {}).get("checked")) or now())).days > 30]
    mq = queue_lines(f.work / "research" / "market" / "QUEUE.md")
    market_due = bool(mq or stale) and (not research.saturated(f, "market") or bool(mq))
    qs = lab.questions(f)
    a = (rstate(f).get("agents") or {}).get(agent, {})
    last_at = parse_iso(a.get("last_alt_at"))
    if not force and last_at and (now() - last_at).total_seconds() < float(cfg.get("between_hours", 3)) * 3600:
        return IDLE, f"researched {a.get('last_alt')} recently; next turn after {cfg.get('between_hours', 3)} h", {}
    order = ("question", "market") if a.get("last_alt") == "market" else ("market", "question")
    for m in order:
        if m == "market" and market_due:
            return WORK, f"market: {len(mq)} competitor(s) queued, {len(stale)} profile(s) over 30 days old", {
                **common_ctx(f, agent), "mode": "market", "queued": mq[:5], "stale_profiles": stale[:5],
                "profiles_dir": "work/research/market/profiles/",
                "competitors_this_run": int(mc.get("competitors_per_run", 1))}
        if m == "question" and qs:
            q = qs[int(a.get("question_turn", 0)) % len(qs)]
            since = (now().date().replace(year=now().year - int(cfg.get("lookback_years", 3)))).isoformat()
            return WORK, f"research question: {q[:80]}", {
                **common_ctx(f, agent), "mode": "question", "question": q, "papers_since": since,
                "questions_file": "work/research/QUESTIONS.md", "cards_dir": "work/research/literature/",
                "cards_this_run": int(lc.get("papers_per_run", 6)),
                "existing_cards": sorted(p.name for p in (f.work / "research" / "literature").glob("*.md"))[-40:]
                if (f.work / "research" / "literature").exists() else []}
    sat = [m for m in ("literature", "market") if research.saturated(f, m)]
    return IDLE, ("nothing to research" + (f" ({', '.join(sat)} saturated)" if sat else "")
                  + ("" if qs else "; no open research questions")), {}


def pre_spec_writer(f: Fleet, agent: str, force: bool, pin: str | None, tick_res: dict) -> tuple:
    from . import lab
    items = I.all_items(f)
    it = first(items, ("SPEC",), f, pin)
    if not it and not pin:
        # no spec waiting: test a paper's method in the lab (lab.py). An open lab first, then an open hypothesis
        cur = lab.open_lab(f)
        hyp = next((h for h in lab.hyps(f) if h["status"] == "open"), None)
        if cur or hyp:
            ctx = {**common_ctx(f, agent), "mode": "lab", "lab": cur, "hypothesis": None if cur else hyp,
                   "lab_dir": "work/research/lab/", "report_sections": list(lab.REPORT_SECTIONS),
                   "runs_this_cycle": 3}
            return WORK, (f"lab {cur['lab']} ({cur['runs']} run(s))" if cur else f"start a lab on {hyp['id']}"), ctx
    if not it:
        return IDLE, "no item at SPEC and nothing for the lab", {}
    rv = sorted((f.work / "reviews" / it["id"]).glob("spec-r*.md")) if (f.work / "reviews" / it["id"]).exists() else []
    return WORK, f"spec for {it['id']} (round {it.get('round', 0)})", {
        **common_ctx(f, agent), "mode": "spec", "item": I.brief(f, it),
        "spec_file": f"work/specs/{it['id']}/SPEC.md", "template": "agents/SPEC-TEMPLATE.md",
        "previous_reviews": [I.rel(f, x) for x in rv], "waiting": len(I.by_stage(items).get("SPEC") or []) - 1}


def pre_reviewer(f: Fleet, agent: str, force: bool, pin: str | None, tick_res: dict) -> tuple:
    from . import bench
    items = I.all_items(f)
    it = first(items, ("CODE_REVIEW", "SPEC_REVIEW"), f, pin)
    if it:
        kind = "code" if it["stage"] == "CODE_REVIEW" else "spec"
        return WORK, f"{kind} review of {it['id']} (round {it.get('round', 0)})", {
            **common_ctx(f, agent), "mode": kind, "item": I.brief(f, it), "rubric": "agents/RUBRIC.md",
            "review_file": f"work/reviews/{it['id']}/{kind}-r{it.get('round', 0)}.md",
            "spec_file": f"work/specs/{it['id']}/SPEC.md"}
    cases = bench.unreviewed(f)
    if cases:
        return WORK, f"{len(cases)} benchmark case(s) to check", {**common_ctx(f, agent), "mode": "cases",
                                                                 "cases": cases[:10]}
    return IDLE, "nothing to review", {}


def pre_engineer(f: Fleet, agent: str, force: bool, pin: str | None, tick_res: dict) -> tuple:
    from . import experiment, repo
    items = I.all_items(f)
    cands = [x for x in items if x["stage"] in ("BUILD", "EXPERIMENT") and (not pin or x["id"] == pin)]
    index = {x["id"]: x for x in items}
    ready = [x for x in cands if I.deps_met(f, x, index)]
    if not ready:
        waiting = [x["id"] for x in cands]
        return IDLE, ("no build or experiment ready" + (f" ({', '.join(waiting)} wait for other items)" if waiting else "")), {}
    ready.sort(key=lambda x: (0 if (x.get("round") or x.get("check_fails")) else 1,
                              x.get("priority") if x.get("priority") is not None else 99, x["created"]))
    it = ready[0]
    repo.ensure_worktree(f, it["id"])
    base = {**common_ctx(f, agent), "item": I.brief(f, it), "worktree": f"worktrees/{it['id']}",
            "build_notes": f"work/builds/{it['id']}/NOTES.md"}
    if it["stage"] == "EXPERIMENT":
        s = experiment.cmd_status(f, it["id"])
        why = (f"experiment on {it['id']} ({s['experiment'].get('iterations', 0)} of "
               f"{s['experiment'].get('budget')} tries)")
        return WORK, why, {**base, "mode": "experiment", "experiment": s["experiment"], "results_tail": s["last_rows"],
                           "next": s["next"], "tries_this_run": int(f.section("experiment").get("iterations_per_run", 8))}
    last_review = [v for v in it.get("verdicts", []) if v.get("stage") == "CODE_REVIEW"][-1:]
    return WORK, f"build {it['id']}" + (f" (round {it['round']})" if it.get("round") else ""), {
        **base, "mode": "build", "spec_file": f"work/specs/{it['id']}/SPEC.md", "gates": it.get("gates"),
        "last_code_review": last_review[0] if last_review else None,
        "last_checks": (it.get("checks") or [None])[-1], "check_fails": it.get("check_fails", 0)}


def pre_validator(f: Fleet, agent: str, force: bool, pin: str | None, tick_res: dict) -> tuple:
    items = I.all_items(f)
    it = first(items, ("VALIDATION",), f, pin)
    if it:                                    # pipeline items before scheduled background work (lesson)
        return WORK, f"validate {it['id']}", {**common_ctx(f, agent), "mode": "branch", "item": I.brief(f, it),
                                              "note_file": f"work/validation/{it['id']}-r{it.get('round', 0)}.md"}
    a = f.agent(agent)
    sched = a.get("schedule") or {}
    if now().isoweekday() == int(sched.get("weekly_weekday", 7)) and not slot_done(f, agent, "weekly"):
        return WORK, "weekly scorecard on main and benchmark upkeep", {
            **common_ctx(f, agent), "mode": "weekly", "case_queue": "work/validation/CASE-QUEUE.md",
            "report_file": f"work/validation/weekly/{isoweek()}.md"}
    peers = queue_lines(f.work / "validation" / "PEER-QUEUE.md")
    if peers and now().isoweekday() in sched.get("peer_days", [2, 5]) and not slot_done(f, agent, "peer"):
        return WORK, f"{len(peers)} peer comparison(s) queued", {**common_ctx(f, agent), "mode": "peer",
                                                                 "queued": peers[:3]}
    cases = queue_lines(f.work / "validation" / "CASE-QUEUE.md")
    if cases and not slot_done(f, agent, "cases"):
        return WORK, f"{len(cases)} benchmark case lead(s) queued", {**common_ctx(f, agent), "mode": "cases",
                                                                     "queued": cases[:5]}
    return IDLE, "nothing to validate", {}


def pre_reporter(f: Fleet, agent: str, force: bool, pin: str | None, tick_res: dict) -> tuple:
    from . import report
    cfg = f.section("report")
    last = parse_iso((rstate(f).get("agents") or {}).get(agent, {}).get("last_ok"))
    h, m = hhmm(cfg.get("at"), "18:00")
    if not force:
        if (now().hour, now().minute) < (h, m):
            return IDLE, f"the report goes out after {h:02d}:{m:02d}", {}
        if last and (now() - last).total_seconds() < float(cfg.get("every_hours", 24)) * 3600 - 1800:
            return IDLE, "reported recently", {}
    data = report.data(f, since=last.isoformat(timespec="seconds") if last else None)
    if not force and not (data["researched"] or data["built"] or data["issues"]):
        return IDLE, "nothing new to report", {}
    return WORK, "report: " + ", ".join(f"{len(data[k])} {k}" for k in ("researched", "built", "issues")), {
        **common_ctx(f, agent), "mode": "report", "data": data, "report_file": f"work/reports/{today()}.md"}


PRECHECKS = {"orchestrator": pre_orchestrator, "researcher": pre_researcher, "spec-writer": pre_spec_writer,
             "reviewer": pre_reviewer, "engineer": pre_engineer, "validator": pre_validator, "reporter": pre_reporter}


# ------------------------------------------------------------------ one cycle
def gates_before_precheck(f: Fleet, agent: str, probe: bool = True) -> str | None:
    """The fleet's brakes, in order. A reason to idle, or None. probe=False (prechecks and dry runs) skips the usage
    probe, which is a (tiny) Claude call."""
    cfg, a = f.section("fleet"), f.agent(agent)
    if runs_today(f) >= int(cfg.get("max_runs_per_day", 24)):
        return f"the fleet has had {runs_today(f)} runs today (fleet.max_runs_per_day)"
    cap = int(a.get("max_runs_per_day", 1))
    if runs_today(f, agent) >= cap:
        return f"{agent} has had its {cap} run(s) today"
    budget = float(cfg.get("weekly_budget_usd") or 0)
    if budget and spend_week(f) >= budget:
        return f"the fleet's notional spend this week (${spend_week(f):.2f}) reached fleet.weekly_budget_usd"
    sched = a.get("schedule") or {}
    if sched.get("days") and now().isoweekday() not in [int(x) for x in sched["days"]]:
        return "not one of this agent's days"
    h, m = hhmm(sched.get("from"), "00:00")
    h2, m2 = hhmm(sched.get("to"), "23:59")
    if not ((h, m) <= (now().hour, now().minute) <= (h2, m2)):
        return f"outside {h:02d}:{m:02d} to {h2:02d}:{m2:02d}"
    return usage_reason(f) if probe else None


def prompt_for(f: Fleet, agent: str, ctx: dict) -> str:
    base = (f.agents_dir / agent / "prompt.md").read_text()
    return (f"{base}\n\n---\nThis cycle ({iso()}), prepared by the runner:\n```json\n"
            f"{json.dumps(ctx, indent=2, ensure_ascii=False, default=str)}\n```\n")


def after_run(f: Fleet, agent: str, ctx: dict, res: dict, run_id: str, forced: bool) -> list[str]:
    from . import research
    msgs = []
    item = ctx.get("item") or {}
    pending = {"stage": item.get("stage"), "round": item.get("round"),
               "iterations": (item.get("experiment") or {}).get("iterations")}
    if item.get("id"):
        m = I.stuck_after_run(f, item["id"], pending, agent, res["code"])
        if m:
            msgs.append(m)
        cur = I.load_item(f, item["id"])
        if cur["stage"] == "CHECKS":
            r = I.run_checks(f, item["id"])
            msgs.append(f"checks {item['id']}: {'passed' if r.get('ok') else 'failed ' + ', '.join(r.get('failed') or [])}")
    if f.role(agent) == "researcher" and ctx.get("mode") in ("literature", "market"):
        r = research.record_run(f, run_id, ctx["mode"])
        msgs.append(f"{r['new']} new insight(s)")
    if f.role(agent) == "researcher" and ctx.get("mode") in ("market", "question") and res["code"] == 0:
        with State(f) as d:
            a = d.setdefault("agents", {}).setdefault(agent, {})
            a["last_alt"], a["last_alt_at"] = ctx["mode"], iso()
            if ctx["mode"] == "question":
                a["question_turn"] = int(a.get("question_turn", 0)) + 1
    if res["code"] == 0:
        with State(f) as d:
            a = d.setdefault("agents", {}).setdefault(agent, {})
            a["last_ok"] = iso()
            if ctx.get("mode"):
                a.setdefault("slots", {})[ctx["mode"]] = today()
            if ctx.get("human_notes"):
                a["inbox_read"] = sorted(set(a.get("inbox_read") or []) | {Path(p).name for p in ctx["human_notes"]})[-300:]
        if f.role(agent) == "orchestrator":       # the state as the run left it: the next wake runs only on news
            fp = orchestrator_fingerprint(f, agent)
            with State(f) as d:
                d.setdefault("agents", {}).setdefault(agent, {})["fingerprint"] = fp
    return msgs


def cycle(f: Fleet, agent: str, force=False, dry_run=False, precheck_only=False, pin=None, out=print) -> int:
    if agent not in f.agents():
        out(f"problem: no agent {agent} in fleet.json")
        return PROBLEM
    chk = check_config(f)
    if not chk["ok"]:
        log(f, agent, "problem: config: " + "; ".join(chk["errors"]))
        out("problem: fleet.json: " + "; ".join(chk["errors"]))
        return PROBLEM
    trial = precheck_only or dry_run
    if not f.agent(agent).get("enabled") and not force and not trial:
        out(f"idle: {agent} is not enabled")
        return IDLE
    role = f.role(agent)
    lk = AgentLock(f.locks, agent)
    if not lk.acquire():
        log(f, agent, "previous run still going; skipped")
        out("idle: previous run still going")
        return IDLE
    try:
        if not trial:
            why = claude.preflight(f)
            if why:
                log(f, agent, f"problem: {why}")
                out(f"problem: {why}")
                return PROBLEM
        cd = cooldown_for(f, agent)
        if cd and not force:
            log_idle(f, agent, cd)
            out(f"idle: {cd}")
            return IDLE
        tick_res = tick(f) if role == "orchestrator" and not trial else {}
        if not force:
            why = gates_before_precheck(f, agent, probe=not trial)
            if why:
                log_idle(f, agent, why)
                out(f"idle: {why}")
                return IDLE
        code, reason, ctx = PRECHECKS[role](f, agent, force, pin, tick_res)
        if code == IDLE:
            log_idle(f, agent, reason)
            out(f"idle: {reason}")
            return IDLE
        if code == PROBLEM:
            log(f, agent, f"problem: {reason}")
            out(f"problem: {reason}")
            return PROBLEM
        log(f, agent, f"work: {reason}")
        out(f"work: {reason}")
        if precheck_only:
            out(json.dumps(ctx, indent=2, ensure_ascii=False, default=str)[:8000])
            return WORK
        prompt = prompt_for(f, agent, {"reason": reason, **ctx})
        if dry_run:
            out(" ".join(x if len(x) < 80 else x[:60] + "..." for x in claude.command(f, agent, "<prompt>")))
            out(prompt)
            return WORK
        slot = RunSlot(f.locks, int(f.section("fleet").get("max_parallel", 1)),
                       wait_s=60 * float(f.agent(agent).get("slot_wait_minutes", 30)))
        if not slot.acquire():
            log(f, agent, "no free run slot after waiting; skipped this cycle")
            out("idle: no free run slot")
            return IDLE
        try:
            stamp = now().strftime("%Y%m%d-%H%M%S")
            run_id = f"{agent}-{stamp}"
            transcript = f.logs / agent / f"run-{stamp}.json"
            env = {"ARFLEET_AGENT": agent, "ARFLEET_ROOT": str(f.root), "ARFLEET_RUN": run_id,
                   "PATH": os.environ.get("PATH", "/usr/bin:/bin")}
            res = claude.run(f, agent, prompt, transcript, env,
                             timeout_s=60 * int(f.agent(agent).get("max_run_minutes", 60)))
        finally:
            slot.release()
        r = res["result"]
        summary = str(r.get("result") or r.get("subtype") or "").strip().replace("\n", " ")
        if res["limit"]:
            if set_cooldown(f, res["limit"]):
                notify(f, f"{f.name}: usage limit ({res['limit']['family']})",
                       f"{agent} stopped on a usage limit; agents on that model family pause until {res['limit']['until']}.")
            log(f, agent, f"usage limit ({res['limit']['family']}) until {res['limit']['until']}; not counted")
        else:
            count_run(f, agent, res, force)
        log(f, agent, f"claude exit {res['code']} turns={r.get('num_turns')} cost=${float(r.get('total_cost_usd') or 0):.2f} "
                      f"refused={len(r.get('permission_denials') or [])}"
                      f"{' TIMED OUT' if res['timed_out'] else ''} :: {summary[:300]}")
        if not res["limit"]:
            msgs = after_run(f, agent, ctx, res, run_id, force)
            if msgs:
                log(f, agent, "after: " + "; ".join(msgs))
        out(f"done: exit {res['code']}")
        return WORK
    finally:
        lk.release()


def runs(f: Fleet, since: str | None = None) -> dict:
    """Every Claude run since a date: exit, turns, notional cost and each refused tool call. A refusal means the
    instructions name a command the allowlist doesn't match, or the agent tried something it shouldn't."""
    since = (since or today()).replace("-", "")
    rows, refused = [], 0
    for d in sorted(x for x in f.logs.iterdir() if x.is_dir()) if f.logs.exists() else []:
        for p in sorted(d.glob("run-*.json")):
            if p.name[4:12] < since:
                continue
            r = load_json(p, {}) or {}
            den = r.get("permission_denials") or []
            refused += len(den)
            rows.append({"agent": d.name, "run": p.name, "error": bool(r.get("is_error")), "turns": r.get("num_turns"),
                         "cost_usd": round(float(r.get("total_cost_usd") or 0), 2), "refused": len(den),
                         "refused_calls": [str((x.get("tool_input") or {}).get("command")
                                               or (x.get("tool_input") or {}).get("file_path") or x.get("tool_name"))[:160]
                                           for x in den]})
    return {"runs": rows, "refused": refused}
