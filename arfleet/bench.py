"""The benchmark: how "better" is measured when one number is not enough. Plain Python, no Claude.

A case is one JSON file: an input the target can evaluate, where to find the output value, and a published reference:
  {"id", "group" (cases scored together, e.g. one module), "input": {...}, "output": "dotted.path",
   "reference": {"kind": "point" | "range" | "floor" | "ceiling", "value", "low", "high", "tolerance_pct"},
   "source": {"title", "url", "locator", "accessed"}, "added_by", "reviewed": bool, "review_note"}

  public cases   work/bench/cases/*.json: everyone can read them, so they are also what an agent could overfit
  holdout        <private home>/holdout/cases/*.json: no agent can read it. The engineer and the spec writer never see
                 it; the validator adds to it (the case leaves the shared folder as it is added) and the reviewer checks
                 new ones. It is scored only by the runner, in the automatic checks, and only counts are reported.
  peers          work/bench/peers/*.json: what another tool or vendor claims for some inputs. Peers are evidence of
                 disagreement worth a look, never the truth: they never count in a score or in the gate.

The target is run by the configured command bench.command: it reads {cases} (a JSON list of {"id", "input"}, with no
references) and prints JSON {id: output}. It runs sandboxed: no network, no writes, no reads of the private home.
Unreviewed cases are scored and shown but count in neither the scores nor the gate.
"""
from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path

from .config import Fleet
from .util import iso, load_json, refuse, save_json, slug

KINDS = ("point", "range", "floor", "ceiling")


def cases_dir(f: Fleet) -> Path:
    return f.work / "bench" / "cases"


def hold_dir(f: Fleet) -> Path:
    return f.holdout / "cases"


def load_cases(f: Fleet, holdout: bool = False) -> list[dict]:
    out = []
    for base, kind in ((cases_dir(f), "public"), (hold_dir(f), "holdout")):
        if kind == "holdout" and not holdout:
            continue
        for p in sorted(base.glob("*.json")) if base.exists() else []:
            c = load_json(p, None)
            if c:
                c["set"] = kind
                out.append(c)
    return out


def validate_case(c: dict) -> list[str]:
    probs = [f"missing {k}" for k in ("id", "group", "input", "output", "reference", "source") if k not in c]
    if probs:
        return probs
    r = c["reference"]
    if r.get("kind") not in KINDS:
        probs.append(f"reference.kind must be one of {', '.join(KINDS)}")
    if r.get("kind") == "range" and not (isinstance(r.get("low"), (int, float)) and isinstance(r.get("high"), (int, float))):
        probs.append("a range needs numeric low and high")
    if r.get("kind") in ("point", "floor", "ceiling") and not isinstance(r.get("value"), (int, float)):
        probs.append("reference.value must be a number")
    if not (c["source"].get("url") or c["source"].get("doi")):
        probs.append("source needs a url or a doi: a case without a published reference is an opinion")
    return probs


def extract(out, path: str):
    v = out
    for k in str(path).split(".") if path else []:
        if isinstance(v, dict):
            v = v.get(k)
        elif isinstance(v, list) and k.isdigit() and int(k) < len(v):
            v = v[int(k)]
        else:
            return None
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def judge(c: dict, v) -> bool:
    if v is None:
        return False
    r = c["reference"]
    k = r["kind"]
    if k == "point":
        tol = abs(float(r["value"])) * float(r.get("tolerance_pct", 10)) / 100
        return abs(v - float(r["value"])) <= tol
    if k == "range":
        return float(r["low"]) <= v <= float(r["high"])
    if k == "floor":
        return v >= float(r["value"])
    return v <= float(r["value"])


def run_target(f: Fleet, cwd: Path, cases: list[dict]) -> dict:
    from . import sandbox
    name = f.section("bench").get("command")
    if not name:
        refuse("no bench.command in fleet.json")
    tmp = Path(tempfile.mkdtemp(prefix="arfleet-bench-"))
    try:
        cf = tmp / "cases.json"
        cf.write_text(json.dumps([{"id": c["id"], "input": c["input"]} for c in cases]))
        r = sandbox.run_named(f, name, cwd, subs_extra={"cases": str(cf)})
        try:
            return json.loads(r["stdout"] or "{}") if r["code"] == 0 else {"_error": r["tail"][-600:]}
        except ValueError:
            return {"_error": "bench command did not print JSON: " + r["tail"][-400:]}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def score(f: Fleet, ref: str = "main") -> dict:
    """Run the target (main, or an item's worktree) on every case. Scores per group, 0 to 100: the share of reviewed
    cases whose reference is met."""
    from . import repo
    cwd = f.target if ref == "main" else repo.wt_path(f, ref)
    cases = load_cases(f, holdout=True)
    outs = run_target(f, cwd, cases) if cases else {}
    rows = []
    for c in cases:
        v = extract(outs.get(c["id"]), c["output"])
        rows.append({"id": c["id"], "group": c["group"], "set": c["set"], "reviewed": bool(c.get("reviewed")),
                     "value": v, "pass": judge(c, v)})
    groups = {}
    for set_ in ("public", "holdout"):
        for r in rows:
            if r["set"] != set_:
                continue
            g = groups.setdefault(set_, {}).setdefault(r["group"], {"n": 0, "passed": 0, "unreviewed": 0})
            if not r["reviewed"]:
                g["unreviewed"] += 1
                continue
            g["n"] += 1
            g["passed"] += int(r["pass"])
    for set_ in groups.values():
        for g in set_.values():
            g["score"] = round(100 * g["passed"] / g["n"], 1) if g["n"] else None
    res = {"ref": ref, "at": iso(), "cases": len(rows), "error": outs.get("_error"),
           "public": groups.get("public", {}), "holdout": {k: {"score": v["score"], "n": v["n"]}
                                                           for k, v in groups.get("holdout", {}).items()},
           "_rows": rows}
    if ref == "main":
        save_json(f.work / "bench" / "results" / "main-latest.json", {k: v for k, v in res.items() if k != "_rows"})
    return res


def declared(moves: list[dict], c: dict, change_pct: float) -> bool:
    for m in moves or []:
        if str(m.get("metric") or "*") not in ("*", c.get("group"), c.get("output"), c.get("id")):
            continue
        if m.get("direction") == "up" and change_pct < 0 or m.get("direction") == "down" and change_pct > 0:
            continue
        if m.get("max_pct") is not None and abs(change_pct) > float(m["max_pct"]):
            continue
        return True
    return False


def compare(f: Fleet, iid: str, gates: dict | None = None) -> dict:
    """The gate: an item's branch against main. No group score may fall; no output may move more than
    fleet.undeclared_move_pct unless the spec's expected_moves declared it. Holdout moves are counted, never listed."""
    cfg = f.section("fleet")
    tol, lim = float(cfg.get("score_drop_tolerance", 0)), float(cfg.get("undeclared_move_pct", 10))
    if not load_cases(f, holdout=True):
        return {"ok": True, "summary": "no benchmark cases yet: nothing to compare"}
    base, br = score(f, "main"), score(f, iid)
    if br.get("error"):
        return {"ok": False, "summary": f"the branch did not run the benchmark: {br['error'][:300]}"}
    cases = {c["id"]: c for c in load_cases(f, holdout=True)}
    moves = (gates or {}).get("expected_moves") or []
    drops, undeclared, hold_drops, hold_moves = [], [], 0, 0
    for set_ in ("public", "holdout"):
        for g, b in (br.get(set_) or {}).items():
            m = (base.get(set_) or {}).get(g) or {}
            if m.get("score") is not None and b.get("score") is not None and b["score"] < m["score"] - tol:
                if set_ == "public":
                    drops.append(f"{g} {m['score']} -> {b['score']}")
                else:
                    hold_drops += 1
    mrows = {r["id"]: r for r in base["_rows"]}
    floor = float(cfg.get("human_change_abs", 0))      # pair the relative threshold with an absolute one
    public_moves = []
    for r in br["_rows"]:
        m = mrows.get(r["id"])
        if not m or m["value"] is None or r["value"] is None or m["value"] == r["value"]:
            continue
        if abs(r["value"] - m["value"]) <= floor:
            continue
        change = (r["value"] - m["value"]) / abs(m["value"]) * 100 if m["value"] else 100.0
        if r["set"] == "public":
            public_moves.append({"case": r["id"], "group": r["group"], "main": m["value"], "branch": r["value"],
                                 "change_pct": round(change, 1)})
        if abs(change) > lim and not declared(moves, cases[r["id"]], change):
            if r["set"] == "public":
                undeclared.append(f"{r['id']} ({r['group']}) {change:+.1f}%")
            else:
                hold_moves += 1
    ok = not (drops or undeclared or hold_drops or hold_moves)
    parts = []
    if drops:
        parts.append("score fell: " + "; ".join(drops))
    if undeclared:
        parts.append(f"moved over {lim:g}% without being declared: " + "; ".join(undeclared[:10]))
    if hold_drops or hold_moves:
        parts.append(f"held-out set: {hold_drops} group score(s) fell, {hold_moves} undeclared move(s) (details stay "
                     f"hidden so the set stays held out)")
    if ok:
        parts.append("no score fell and nothing moved undeclared")
    res = {"ok": ok, "summary": "; ".join(parts), "item": iid, "moves": public_moves,
           "main": {k: base.get(k) for k in ("public", "holdout")}, "branch": {k: br.get(k) for k in ("public", "holdout")}}
    save_json(f.work / "checks" / iid / f"bench-{iso().replace(':', '')}.json", res)
    return res


# ------------------------------------------------------------------ cases: added by the validator, checked by the reviewer
def cmd_case_add(f: Fleet, file: str, holdout: bool, by: str) -> dict:
    src = Path(file) if Path(file).is_absolute() else f.root / file
    newdir = (f.work / "validation" / "cases-new").resolve()
    if not src.resolve().is_file() or newdir not in src.resolve().parents:
        refuse("--file must be a case under work/validation/cases-new/")
    c = load_json(src, None)
    if not isinstance(c, dict):
        refuse("the case is not a JSON object")
    c["id"] = slug(c.get("id") or src.stem, 60)
    probs = validate_case(c)
    if probs:
        refuse("; ".join(probs))
    if any(x["id"] == c["id"] for x in load_cases(f, holdout=True)):
        refuse(f"a case {c['id']} exists already")
    c.update({"added_by": by, "added": iso(), "reviewed": False})
    c.pop("set", None)
    dst = (hold_dir(f) if holdout else cases_dir(f)) / f"{c['id']}.json"
    save_json(dst, c)
    src.unlink()                  # a holdout case must not stay readable in the shared folder
    return {"added": c["id"], "set": "holdout" if holdout else "public", "reviewed": False}


def find_case(f: Fleet, cid: str) -> tuple[dict, Path]:
    for base in (cases_dir(f), hold_dir(f)):
        p = base / f"{cid}.json"
        if p.exists():
            return load_json(p, {}), p
    refuse(f"no case {cid}")


def cmd_case_show(f: Fleet, cid: str) -> dict:
    from .items import caller
    c, p = find_case(f, cid)
    role = f.role(caller()) if caller() else None
    if p.parent == hold_dir(f) and role not in (None, "reviewer", "validator"):
        refuse("held-out cases are not readable by this agent")
    return {**c, "set": "holdout" if p.parent == hold_dir(f) else "public"}


def cmd_case_review(f: Fleet, cid: str, ok: bool, note: str, by: str) -> dict:
    c, p = find_case(f, cid)
    if c.get("added_by") == by:
        refuse("a case is reviewed by someone other than its author")
    if not str(note or "").strip():
        refuse("--note: what you checked against the source")
    if not ok:
        rej = f.work / "bench" / "rejected"
        rej.mkdir(parents=True, exist_ok=True)
        c["rejected"] = {"at": iso(), "by": by, "note": note}
        save_json(rej / p.name if p.parent == cases_dir(f) else f.holdout / "rejected" / p.name, c)
        p.unlink()
        return {"case": cid, "rejected": True}
    c.update({"reviewed": True, "reviewed_by": by, "review_note": str(note)[:600], "reviewed_at": iso()})
    save_json(p, c)
    return {"case": cid, "reviewed": True}


def cmd_case_retire(f: Fleet, cid: str, note: str, by: str) -> dict:
    """A reviewed case that turns out to be wrong leaves the benchmark, with the reason, and the scoring change is
    marked (lesson: a scoring change once looked like progress). Retired cases are kept, never deleted."""
    if not str(note or "").strip():
        refuse("--note: why the case is wrong, with the evidence")
    c, p = find_case(f, cid)
    c["retired"] = {"at": iso(), "by": by, "note": str(note)[:600]}
    dst = (f.holdout / "retired" if p.parent == hold_dir(f) else f.work / "bench" / "retired") / p.name
    save_json(dst, c)
    p.unlink()
    log = f.work / "bench" / "SCORING-CHANGES.md"
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a") as fh:
        fh.write(f"- {iso()[:16]} case {'(held out)' if p.parent == hold_dir(f) else cid} retired by {by}: "
                 f"{str(note)[:200]}\n")
    return {"case": cid, "retired": True}


def unreviewed(f: Fleet) -> list[dict]:
    return [{"id": c["id"], "set": c["set"], "group": c["group"], "added_by": c.get("added_by")}
            for c in load_cases(f, holdout=True) if not c.get("reviewed")]


# ------------------------------------------------------------------ peers: other tools' claims, never the truth
def peer_run(f: Fleet, file: str) -> dict:
    p = Path(file) if Path(file).is_absolute() else f.root / file
    s = load_json(p, None)
    if not s or not isinstance(s.get("claims"), list) or not (s.get("source") or {}).get("url"):
        refuse("a peer set needs {id, source: {title, url}, claims: [{id, input, output, value, tolerance_pct?}]}")
    claims = s["claims"]
    outs = run_target(f, f.target, [{"id": c["id"], "input": c["input"]} for c in claims])
    rows, close, higher, lower = [], 0, 0, 0
    for c in claims:
        v = extract(outs.get(c["id"]), c["output"])
        tv = float(c["value"])
        tol = abs(tv) * float(c.get("tolerance_pct", 20)) / 100
        verdict = "missing" if v is None else "close" if abs(v - tv) <= tol else "higher" if v > tv else "lower"
        close += verdict == "close"
        higher += verdict == "higher"
        lower += verdict == "lower"
        rows.append({"claim": c["id"], "ours": v, "theirs": tv, "verdict": verdict})
    res = {"set": s.get("id") or p.stem, "source": s["source"], "at": iso(), "claims": len(claims), "close": close,
           "higher": higher, "lower": lower, "rows": rows,
           "note": "a peer's claim is not the truth: a gap is a question for the validator, not a failure"}
    save_json(f.work / "bench" / "peer-results" / f"{res['set']}.json", res)
    return res
