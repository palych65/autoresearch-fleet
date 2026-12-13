"""The goals ledger: what the fleet is for this month, as numbers.

A goal has a finish line (a typed predicate, never a command an agent wrote) and a deadline. The runner reads every
active goal (at most every goals.measure_every_hours, or when the number changed) and records UNITS REMAINING: how
far it still is from done. The orchestrator reads the ledger every run and sets work to close the gap.

Finish lines ({"type": ..., ...}); units remaining is the number to bring to 0:
  metric            {"metric": "<configured metric>", "target": N}   distance from the target, measured on main
  items_at_stage    {"items": ["i004-...", ...], "stages": ["MERGED"]} named items not yet at one of the stages
  merged_per_week   {"min": N}                                          items merged in the last 7 days, short of min
  bench_score       {"group": "<group>" | "all", "min": N}              points below min on main's public scorecard
  bench_cases       {"min": N}                                          reviewed public cases short of min
  files_count       {"glob": "research/market/profiles/*.json", "min": N}   files under work/ short of min
  stage_count_max   {"stage": "ERROR", "max": N}                        items over max at a stage

  met       units remaining reached 0
  plateau   no net progress: over the last goals.plateau_window readings (flat, worse, or an oscillation that nets
            zero), or, with goals.plateau_days, not below the best reading from before that many days ago. The
            orchestrator must change approach (split the work, another method, more capacity), not repeat it
  blocked   the finish line could not be read three times in a row (a failed reading is 'unknown' and never counts as
            progress or as a plateau)
  overdue   past its deadline and not met

The orchestrator may add goals (orchestrator_powers.set_goals) but only with these types and only on configured
metrics, so it can never introduce a command; it can't lower a target or close a goal it did not meet.
"""
from __future__ import annotations

import datetime as dt
import json

from .config import Fleet
from .locks import FleetLock
from .util import iso, load_json, now, parse_iso, refuse, save_json, slug, today

TYPES = ("metric", "items_at_stage", "merged_per_week", "bench_score", "bench_cases", "files_count", "stage_count_max")


def path(f: Fleet):
    return f.work / "goals" / "GOALS.json"


def load(f: Fleet) -> dict:
    return load_json(path(f), None) or {"goals": []}


def units_remaining(direction: str, value: float, target: float) -> float:
    gap = (target - value) if direction == "higher" else (value - target)
    return round(max(0.0, gap), 6)


def plateau(units: list, window: int) -> bool:
    """No net progress over the last `window` known readings (None = unknown, skipped)."""
    known = [u for u in units if u is not None]
    if len(known) < window:
        return False
    w = known[-window:]
    return w[-1] >= w[0] and w[-1] > 0


def plateau_by_days(readings: list[dict], days: float, ref: dt.datetime | None = None) -> bool:
    """Units now are not below the best reading taken before `days` ago."""
    ref = ref or now()
    known = [r for r in readings if r.get("units_remaining") is not None]
    if not known or not known[-1]["units_remaining"]:
        return False
    start = ref - dt.timedelta(days=days)
    older = [r["units_remaining"] for r in known if (parse_iso(r.get("at")) or ref) <= start]
    return bool(older) and known[-1]["units_remaining"] >= min(older)


def validate(f: Fleet, p: dict) -> str | None:
    if not isinstance(p, dict) or p.get("type") not in TYPES:
        return f"the finish line needs a type: one of {', '.join(TYPES)}"
    t = p["type"]
    need = {"metric": ("metric", "target"), "items_at_stage": ("items", "stages"), "merged_per_week": ("min",),
            "bench_score": ("group", "min"), "bench_cases": ("min",), "files_count": ("glob", "min"),
            "stage_count_max": ("stage", "max")}[t]
    missing = [k for k in need if k not in p]
    if missing:
        return f"a {t} finish line needs {', '.join(missing)}"
    if t == "metric" and p["metric"] not in f.section("metrics"):
        return f"metric must be one of fleet.json metrics: {', '.join(f.section('metrics')) or '(none)'}"
    if t == "files_count" and (".." in str(p["glob"]) or str(p["glob"]).startswith("/")):
        return "files_count globs are relative to work/"
    for k in ("target", "min", "max"):
        if k in p and not isinstance(p[k], (int, float)):
            return f"{k} must be a number"
    if t == "items_at_stage" and not (isinstance(p["items"], list) and isinstance(p["stages"], list) and p["items"]):
        return "items and stages must be lists"
    return None


def find(d: dict, gid: str) -> dict:
    for g in d["goals"]:
        if g["id"] == gid:
            return g
    refuse(f"no goal {gid}")


def cmd_add(f: Fleet, title: str, deadline: str, why: str, by: str, metric: str | None = None,
            target: float | None = None, predicate: str | dict | None = None) -> dict:
    from .items import caller
    if caller() and not f.section("orchestrator_powers").get("set_goals"):
        refuse("this fleet keeps goal setting for the human (orchestrator_powers.set_goals is off)")
    if predicate is not None:
        try:
            p = json.loads(predicate) if isinstance(predicate, str) else dict(predicate)
        except ValueError as e:
            refuse(f"--predicate is not JSON: {e}")
    elif metric:
        if target is None:
            refuse("--target: the value that means done")
        p = {"type": "metric", "metric": metric, "target": float(target)}
    else:
        refuse("a goal needs a finish line: --metric M --target N, or --predicate '<json>'")
    why_bad = validate(f, p)
    if why_bad:
        refuse(why_bad)
    if not parse_iso(deadline):
        refuse("--deadline must be a date, YYYY-MM-DD")
    if not str(why or "").strip():
        refuse("--why: what reaching it changes for the people who use the target")
    with FleetLock(f.work):
        d = load(f)
        gid = f"g{len(d['goals']) + 1:02d}-{slug(title, 30)}"
        direction = (f.section("metrics").get(p.get("metric")) or {}).get("direction", "higher")
        g = {"id": gid, "title": str(title)[:120], "predicate": p, "direction": direction, "deadline": deadline,
             "why": str(why)[:800], "set_by": by, "set_at": iso(), "status": "active", "readings": [], "plateau": False}
        u, _ = units(f, g, measure=False)
        if u == 0:
            refuse("that finish line is already met; set one beyond it")
        d["goals"].append(g)
        save_json(path(f), d)
    return {"goal": gid, "status": "active", "predicate": p}


def cmd_close(f: Fleet, gid: str, reason: str, by: str) -> dict:
    from .items import caller
    with FleetLock(f.work):
        d = load(f)
        g = find(d, gid)
        if caller() and g["status"] != "met":
            refuse("only a met goal can be closed by an agent; ask the human to drop or change it")
        g["status"] = "met" if g["status"] == "met" else "closed"
        g["closed"] = {"at": iso(), "by": by, "reason": str(reason)[:500]}
        save_json(path(f), d)
    return {"goal": gid, "status": g["status"]}


def units(f: Fleet, g: dict, measure: bool = True) -> tuple[float | None, str]:
    """(units remaining, detail). measure=False skips the sandboxed metric run (returns None for metric goals)."""
    from . import bench, items as I
    p = g.get("predicate") or {"type": "metric", "metric": g.get("metric"), "target": g.get("target")}
    t = p["type"]
    if t == "metric":
        if not measure or not (f.target / ".git").exists():
            return None, "not measured"
        from . import sandbox
        r = sandbox.run_named(f, f.section("metrics")[p["metric"]]["command"], f.target)
        if not r["ok"]:
            return None, f"the metric failed (exit {r['code']})"
        return units_remaining(g.get("direction", "higher"), r["value"], float(p["target"])), f"{p['metric']} = {r['value']}"
    its = I.all_items(f)
    if t == "items_at_stage":
        by = {x["id"]: x["stage"] for x in its}
        left = [i for i in p["items"] if by.get(i) not in p["stages"]]
        return float(len(left)), "not yet there: " + ", ".join(left[:8])
    if t == "merged_per_week":
        since = (now() - dt.timedelta(days=7)).isoformat()
        n = sum(1 for x in its if any(h.get("to") == "MERGED" and h.get("at", "") >= since for h in x["history"]))
        return float(max(0, p["min"] - n)), f"{n} merged in the last 7 days"
    if t == "bench_score":
        latest = load_json(f.work / "bench" / "results" / "main-latest.json", {}) or {}
        groups = latest.get("public") or {}
        scores = [v.get("score") for k, v in groups.items() if v.get("score") is not None and p["group"] in ("all", k)]
        if not scores:
            return None, "no score on main yet"
        sc = sum(scores) / len(scores)
        return round(max(0.0, p["min"] - sc), 3), f"score {sc:.1f}"
    if t == "bench_cases":
        n = sum(1 for c in bench.load_cases(f) if c.get("reviewed"))
        return float(max(0, p["min"] - n)), f"{n} reviewed public cases"
    if t == "files_count":
        n = len(list(f.work.glob(p["glob"])))
        return float(max(0, p["min"] - n)), f"{n} files"
    n = sum(1 for x in its if x["stage"] == p["stage"])
    return float(max(0, n - p["max"])), f"{n} at {p['stage']}"


def record(f: Fleet, gid: str, value_units, detail: str = "") -> dict:
    cfg = f.section("goals")
    with FleetLock(f.work):
        d = load(f)
        g = find(d, gid)
        g["readings"].append({"at": iso(), "units_remaining": value_units, "detail": str(detail)[:200]})
        g["readings"] = g["readings"][-200:]
        if value_units == 0:
            g["status"] = "met"
            g["met_at"] = iso()
        series = [r.get("units_remaining") for r in g["readings"]]
        if cfg.get("plateau_days"):
            g["plateau"] = plateau_by_days(g["readings"], float(cfg["plateau_days"]))
        else:
            g["plateau"] = plateau(series, int(cfg.get("plateau_window", 5)))
        if g["plateau"] and not g.get("plateau_since"):
            g["plateau_since"] = iso()
        if not g["plateau"]:
            g.pop("plateau_since", None)
        if len(series) >= 3 and all(x is None for x in series[-3:]):
            g["status"] = "blocked"
        save_json(path(f), d)
    return g


def measure_due(f: Fleet) -> list[dict]:
    """Runner: read every active goal whose reading is stale (goals.measure_every_hours) or, for the cheap finish
    lines, whose number changed, and record it."""
    every = float(f.section("goals").get("measure_every_hours", 6))
    res = []
    for g in load(f)["goals"]:
        if g["status"] != "active":
            continue
        last = (g["readings"] or [{}])[-1]
        stale = not last or not parse_iso(last.get("at")) or (now() - parse_iso(last["at"])).total_seconds() >= every * 3600
        cheap = (g.get("predicate") or {}).get("type", "metric") != "metric"
        if not (stale or cheap):
            continue
        u, detail = units(f, g)
        if not stale and u == last.get("units_remaining"):
            continue
        g2 = record(f, g["id"], u, detail)
        res.append({"goal": g["id"], "units_remaining": u, "detail": detail, "status": g2["status"],
                    "plateau": g2["plateau"]})
    return res


def summary(f: Fleet) -> list[dict]:
    out = []
    for g in load(f)["goals"]:
        r = g["readings"][-1] if g["readings"] else {}
        u = r.get("units_remaining")
        out.append({"id": g["id"], "title": g["title"], "predicate": g.get("predicate"), "deadline": g["deadline"],
                    "status": g["status"], "plateau": g.get("plateau"), "units_remaining": u, "detail": r.get("detail"),
                    "overdue": g["status"] == "active" and str(g["deadline"]) < today() and u != 0,
                    "trend": [x.get("units_remaining") for x in g["readings"][-6:]]})
    return out
