"""The research lab: published science turned into tested ideas before anyone spends time building them.

    a research question (the orchestrator keeps 3 to 8 open, in work/research/QUESTIONS.md)
      -> papers: the researcher's cards end with a TESTABLE IDEA and any PUBLISHED VALUES for named inputs
      -> a HYPOTHESIS in the ledger (work/research/HYPOTHESES.json); published values become benchmark case leads
      -> a LAB: the spec writer (the modeller) builds the paper's method into a throwaway copy of the files it
         changes, and this script runs that copy and main on the same inputs, one change at a time
      -> a verdict in a written report: supported, refuted or inconclusive
      -> a supported result becomes an IDEA with the lab report as its evidence, ranked ahead of untested ideas. It
         still goes through spec, review, build and the held-out check: the lab is evidence, not approval.

  hyp-add --claim "..." --change "..." --expect "..." --evidence <file under work/research/> [--evidence ...]
          [--kind feature|fix|experiment|...] --by AGENT            a testable hypothesis from a card or a profile
  hyp-list [--status S]                                             the ledger
  hyp-drop <hid> --note "..." --by AGENT                            an open hypothesis not worth a lab
  case-lead --from <card> --text "<input, value, units, locator>" --by AGENT
                                                                    a published value: a line in the validator's
                                                                    work/validation/CASE-QUEUE.md
  new <hid> --slug S --file <target path> [--file ...]               copy those files from main into the lab to edit
  run <lab> --description "..." [--guard]                           main and the lab copy on the same inputs: the
                                                                    public benchmark, the paper's points, the samples
  status <lab>, list
  close <lab> --verdict supported|refuted|inconclusive               needs REPORT.md and at least one run

Each lab: work/research/lab/<L001-slug>/
  files/          the copies the modeller edits (the only part of the target it touches)
  POINTS.json     the modeller's: what the paper reports for named inputs, to check the prototype reproduces it
                  [{"name", "input": {...}, "output": "dotted.path", "paper": N, "tolerance_pct": 10, "source"}]
  REPORT.md       the modeller's: ## Hypothesis, ## Prototype, ## Results, ## Verdict, ## Next
  PLAN.json, runs/, results.tsv, RESULTS.md     written by this script only (the allowlists deny them to agents)

Safeguards: a lab copy runs sandboxed (no network, writes only to a temporary folder), never sees the holdout
(only public cases are used), never reaches the real target (a temporary tree of main plus the lab's files), and only
this script writes results. A supported verdict needs something measured: a benchmark case or a paper point the copy
gets right that main gets wrong, with no case made worse. A change with nothing to measure it against, however big,
is inconclusive.
"""
from __future__ import annotations

import re
import shutil
import statistics
import tempfile
from pathlib import Path

from .config import Fleet
from .locks import FleetLock
from .util import EM_DASH, inside, iso, load_json, refuse, save_json, slug

LAB_RE = re.compile(r"^L\d{3}-[a-z0-9-]{1,40}$")
HID_RE = re.compile(r"^h\d{3,4}$")
STATUSES = ("open", "lab", "supported", "refuted", "inconclusive", "idea", "dropped")
VERDICTS = ("supported", "refuted", "inconclusive")
REPORT_SECTIONS = ("## Hypothesis", "## Prototype", "## Results", "## Verdict", "## Next")
CARD_SECTIONS = ("## Testable idea", "## Published values")
HEADER = ("iteration\tat\tdescription\tbench_main\tbench_lab\tcases_better\tcases_worse\tpoints_lab\tpoints_main\t"
          "samples_moved\tsamples_median_change_pct\tguard\terror\n")


def cfg(f: Fleet) -> dict:
    return f.section("lab")


def research_dir(f: Fleet) -> Path:
    return f.work / "research"


def labs_dir(f: Fleet) -> Path:
    return research_dir(f) / "lab"


def hyp_file(f: Fleet) -> Path:
    return research_dir(f) / "HYPOTHESES.json"


def hyps(f: Fleet) -> list[dict]:
    return (load_json(hyp_file(f), {}) or {}).get("hypotheses") or []


def save_hyps(f: Fleet, hs: list[dict]) -> None:
    save_json(hyp_file(f), {"hypotheses": hs})
    lines = ["# Hypotheses", "", "Written by `arfleet lab`; edit through its commands only.", "",
             "| id | status | claim | lab | idea |", "|---|---|---|---|---|"]
    for h in hs:
        lines.append(f"| {h['id']} | {h['status']} | {h['claim'][:90]} | {h.get('lab') or ''} | {h.get('idea') or ''} |")
    (research_dir(f) / "HYPOTHESES.md").write_text("\n".join(lines) + "\n")


def find_hyp(hs: list[dict], hid: str) -> dict:
    for h in hs:
        if h["id"] == hid:
            return h
    refuse(f"no hypothesis {hid}")


def clean(text, n=600) -> str:
    t = " ".join(str(text or "").split())
    if EM_DASH in t:
        refuse("house style: no em dashes")
    return t[:n]


def research_file(f: Fleet, path: str) -> Path:
    p = inside(f.root / path, research_dir(f))
    if not p or not p.is_file():
        refuse(f"{path}: must be a file under work/research/")
    return p


# ------------------------------------------------------------------ paper cards
def check_card(text: str) -> str | None:
    """A paper card ends in something testable: a testable idea (or 'none' with the reason) and the values it
    publishes for named inputs (or 'none')."""
    missing = [s for s in CARD_SECTIONS if not re.search(rf"^{re.escape(s)}\b", text, re.M)]
    if missing:
        return f"the card lacks {', '.join(missing)}: every card ends with a testable idea and any published values"
    for s in CARD_SECTIONS:
        m = re.search(rf"^{re.escape(s)}\s*\n(.*?)(?=^## |\Z)", text, re.S | re.M)
        if not m or not m.group(1).strip():
            return f"{s} is empty: write the idea or the values, or 'none' with the reason"
    if EM_DASH in text:
        return "house style: no em dashes in the card"
    if not re.search(r"https?://|\b10\.\d{4,9}/|arxiv:\s*\d", text, re.I):
        return "the card needs the paper's DOI, arXiv id or URL"
    return None


def cmd_card_check(f: Fleet, file: str) -> dict:
    p = research_file(f, file)
    why = check_card(p.read_text(errors="replace"))
    if why:
        refuse(why)
    return {"card": str(p.relative_to(f.root)), "ok": True}


def cmd_case_lead(f: Fleet, frm: str, text: str, by: str) -> dict:
    p = research_file(f, frm)
    t = clean(text, 400)
    if not re.search(r"\d", t):
        refuse("--text: the input, the published value with its units, and where in the paper (table, figure, page)")
    q = f.work / "validation" / "CASE-QUEUE.md"
    q.parent.mkdir(parents=True, exist_ok=True)
    line = f"- [ ] {t} (from {p.relative_to(f.root)}, by {by}, {iso()[:10]})\n"
    if q.exists() and t in q.read_text(errors="replace"):
        return {"queued": False, "note": "already in the case queue"}
    with q.open("a") as fh:
        fh.write(line)
    return {"queued": True, "queue": "work/validation/CASE-QUEUE.md"}


# ------------------------------------------------------------------ the hypothesis ledger
def cmd_hyp_add(f: Fleet, claim, change, expect, evidence, by, kind="feature") -> dict:
    from .items import KINDS
    if not evidence:
        refuse("--evidence: the paper card, study or profile it comes from (a file under work/research/)")
    ev = [str(research_file(f, e).relative_to(f.root)) for e in evidence]
    if kind not in KINDS:
        refuse(f"--kind must be one of {', '.join(KINDS)}")
    with FleetLock(f.work):
        hs = hyps(f)
        c = clean(claim, 400)
        if any(h["claim"].lower() == c.lower() for h in hs):
            refuse("that hypothesis is in the ledger already (arfleet lab hyp-list)")
        h = {"id": f"h{len(hs) + 1:03d}", "claim": c, "change": clean(change, 600), "expect": clean(expect, 400),
             "evidence": ev, "kind": kind, "status": "open", "by": by, "at": iso(), "lab": None, "idea": None,
             "history": [{"at": iso(), "by": by, "to": "open"}]}
        if not (h["claim"] and h["change"] and h["expect"]):
            refuse("--claim, --change and --expect are all needed: what the paper claims, what to change, what to expect")
        hs.append(h)
        save_hyps(f, hs)
    return {"hypothesis": h["id"], "status": "open"}


def cmd_hyp_drop(f: Fleet, hid: str, note: str, by: str) -> dict:
    with FleetLock(f.work):
        hs = hyps(f)
        h = find_hyp(hs, hid)
        if h["status"] not in ("open", "inconclusive"):
            refuse(f"{hid} is {h['status']}")
        h["history"].append({"at": iso(), "by": by, "from": h["status"], "to": "dropped", "note": clean(note, 300)})
        h["status"] = "dropped"
        save_hyps(f, hs)
    return {"hypothesis": hid, "status": "dropped"}


# ------------------------------------------------------------------ labs
def lab_dir(f: Fleet, lab: str) -> Path:
    if not LAB_RE.match(str(lab or "")):
        refuse(f"not a lab id: {lab!r} (L<NNN>-<slug>)")
    d = labs_dir(f) / lab
    if not (d / "PLAN.json").exists():
        refuse(f"no lab {lab}")
    return d


def all_labs(f: Fleet) -> list[Path]:
    return sorted(p for p in labs_dir(f).glob("L*") if (p / "PLAN.json").exists()) if labs_dir(f).exists() else []


def cmd_new(f: Fleet, hid: str, name: str, files: list[str], by: str) -> dict:
    from . import repo
    if not files:
        refuse("--file: the target files the paper's method changes (copied from main into the lab)")
    forb = [re.compile(x) for x in f.section("target").get("forbidden_paths") or []]
    with FleetLock(f.work):
        hs = hyps(f)
        h = find_hyp(hs, hid)
        if h["status"] not in ("open", "inconclusive"):
            refuse(f"{hid} is {h['status']}; a lab starts from an open (or inconclusive) hypothesis")
        open_labs = [p.name for p in all_labs(f) if not load_json(p / "PLAN.json", {}).get("closed")]
        if len(open_labs) >= int(cfg(f).get("max_open", 2)):
            refuse(f"labs still open: {', '.join(open_labs)}. Close one first (a verdict and a report)")
        n = len(all_labs(f)) + 1
        lab = f"L{n:03d}-{slug(name, 30)}"
        d = labs_dir(f) / lab
        for rel_path in files:
            rp = str(rel_path).strip().lstrip("./")
            if ".." in rp.split("/") or any(r.search(rp) for r in forb):
                refuse(f"{rp}: not a file the lab may change")
            src = f.target / rp
            if not src.is_file():
                refuse(f"{rp} is not a file on main")
            dst = d / "files" / rp
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
        (d / "runs").mkdir(parents=True, exist_ok=True)
        save_json(d / "POINTS.json", [])
        save_json(d / "PLAN.json", {"lab": lab, "hypothesis": hid, "claim": h["claim"], "change": h["change"],
                                    "expect": h["expect"], "files": sorted(str(x).strip().lstrip("./") for x in files),
                                    "main_head": repo.main_status(f).get("head"), "by": by, "at": iso(), "closed": None})
        (d / "results.tsv").write_text(HEADER)
        h["history"].append({"at": iso(), "by": by, "from": h["status"], "to": "lab", "note": lab})
        h.update({"status": "lab", "lab": lab})
        save_hyps(f, hs)
    return {"lab": lab, "edit": f"work/research/lab/{lab}/files/", "points": f"work/research/lab/{lab}/POINTS.json",
            "next": f"build the paper's method into the files, add the paper's numbers to POINTS.json, then "
                    f"arfleet lab run {lab} --description \"...\""}


def lab_tree(f: Fleet, d: Path, plan: dict) -> Path:
    """A temporary copy of main with the lab's files laid over it. Never the target itself."""
    tmp = Path(tempfile.mkdtemp(prefix="arfleet-lab-"))
    tree = tmp / "tree"
    shutil.copytree(f.target, tree, ignore=shutil.ignore_patterns(".git", "__pycache__", "node_modules"))
    for rp in plan["files"]:
        src = d / "files" / rp
        if src.is_file():
            (tree / rp).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, tree / rp)
    return tree


def load_points(d: Path) -> list[dict]:
    pts = load_json(d / "POINTS.json", None)
    if pts is None:
        refuse("POINTS.json is not JSON (a list, empty if the paper reports nothing for named inputs)")
    if not isinstance(pts, list):
        refuse("POINTS.json must be a list")
    for i, p in enumerate(pts):
        miss = [k for k in ("name", "input", "output", "paper", "source") if k not in p]
        if miss:
            refuse(f"POINTS.json point {i}: missing {', '.join(miss)}")
        if not isinstance(p["paper"], (int, float)):
            refuse(f"POINTS.json point {i}: paper must be a number")
    return pts


def samples(f: Fleet) -> list[dict]:
    p = cfg(f).get("samples")
    if not p:
        return []
    s = load_json(f.root / p, []) or []
    return [x for x in s if isinstance(x, dict) and "id" in x and "input" in x and "output" in x]


def rel_change(a, b):
    if a is None or b is None:
        return None
    if a == b:
        return 0.0
    return abs(b - a) / abs(a) * 100 if a else 100.0


def cmd_run(f: Fleet, lab: str, description: str, guard: bool = False) -> dict:
    from . import bench, sandbox
    d = lab_dir(f, lab)
    plan = load_json(d / "PLAN.json", {})
    if plan.get("closed"):
        refuse(f"{lab} is closed ({plan['closed'].get('verdict')}); start a new lab to try again")
    runs = sorted((d / "runs").glob("*.json"))
    limit = int(cfg(f).get("max_runs", 12))
    if len(runs) >= limit:
        refuse(f"{lab} has had {len(runs)} runs (at most {limit}): write the report and close it")
    desc = clean(description, 300)
    if not desc:
        refuse("--description: the one change this run tries")
    points = load_points(d)
    cases = bench.load_cases(f, holdout=False)          # the public cases only: never the holdout
    smp = samples(f)
    inputs = ([{"id": f"case:{c['id']}", "input": c["input"]} for c in cases]
              + [{"id": f"point:{i}", "input": p["input"]} for i, p in enumerate(points)]
              + [{"id": f"sample:{s['id']}", "input": s["input"]} for s in smp])
    base = bench.run_target(f, f.target, inputs) if inputs else {}
    if base.get("_error"):
        refuse(f"main did not run: {base['_error']}")
    tree = lab_tree(f, d, plan)
    try:
        labr = bench.run_target(f, tree, inputs) if inputs else {}
        g = None
        if guard:
            names = sorted({x.get("command") for x in f.section("guards").values() if x.get("command")})
            rs = {n: sandbox.run_named(f, n, tree) for n in names}
            g = {"ok": all(r["ok"] for r in rs.values()), "failed": [n for n, r in rs.items() if not r["ok"]]}
    finally:
        shutil.rmtree(tree.parent, ignore_errors=True)
    res = {"lab": lab, "iteration": len(runs) + 1, "at": iso(), "description": desc, "error": labr.get("_error"),
           "guard": g}
    if not res["error"]:
        better, worse, rows = [], [], []
        for c in cases:
            vm = bench.extract(base.get(f"case:{c['id']}"), c["output"])
            vl = bench.extract(labr.get(f"case:{c['id']}"), c["output"])
            pm, pl = bench.judge(c, vm), bench.judge(c, vl)
            rows.append({"case": c["id"], "group": c["group"], "main": vm, "lab": vl, "main_pass": pm, "lab_pass": pl})
            if pl and not pm:
                better.append(c["id"])
            if pm and not pl:
                worse.append(c["id"])
        pts = []
        for i, p in enumerate(points):
            vm = bench.extract(base.get(f"point:{i}"), p["output"])
            vl = bench.extract(labr.get(f"point:{i}"), p["output"])
            tol = abs(float(p["paper"])) * float(p.get("tolerance_pct", 10)) / 100
            pts.append({"name": p["name"], "paper": p["paper"], "main": vm, "lab": vl, "source": p["source"],
                        "main_matches": vm is not None and abs(vm - p["paper"]) <= tol,
                        "lab_matches": vl is not None and abs(vl - p["paper"]) <= tol})
        moves = []
        for s in smp:
            vm = bench.extract(base.get(f"sample:{s['id']}"), s["output"])
            vl = bench.extract(labr.get(f"sample:{s['id']}"), s["output"])
            ch = rel_change(vm, vl)
            moves.append({"sample": s["id"], "main": vm, "lab": vl, "change_pct": None if ch is None else round(ch, 2)})
        known = [m["change_pct"] for m in moves if m["change_pct"] is not None]
        moved = [x for x in known if x > 0]
        n = len(rows) or 1
        res.update({"bench": {"main_pass_pct": round(100 * sum(r["main_pass"] for r in rows) / n, 1) if rows else None,
                              "lab_pass_pct": round(100 * sum(r["lab_pass"] for r in rows) / n, 1) if rows else None,
                              "better": better, "worse": worse, "rows": rows},
                    "points": pts, "samples": {"moved": len(moved), "of": len(moves),
                                               "median_change_pct": round(statistics.median(moved), 2) if moved else 0.0,
                                               "rows": moves}})
    save_json(d / "runs" / f"run-{res['iteration']:02d}.json", res)
    b = res.get("bench") or {}
    s = res.get("samples") or {}
    pl = sum(p["lab_matches"] for p in res.get("points") or [])
    pm = sum(p["main_matches"] for p in res.get("points") or [])
    with (d / "results.tsv").open("a") as fh:
        fh.write("\t".join(str(x) for x in (
            res["iteration"], res["at"], desc.replace("\t", " "), b.get("main_pass_pct"), b.get("lab_pass_pct"),
            len(b.get("better") or []), len(b.get("worse") or []), pl, pm, s.get("moved"), s.get("median_change_pct"),
            "" if g is None else ("pass" if g["ok"] else "FAIL"), (res["error"] or "")[:80].replace("\t", " "))) + "\n")
    write_results_md(d, plan, res)
    return {k: v for k, v in res.items() if k not in ("bench", "samples")} | {
        "bench": {k: b.get(k) for k in ("main_pass_pct", "lab_pass_pct", "better", "worse")},
        "points": [{k: p[k] for k in ("name", "paper", "main", "lab", "lab_matches", "main_matches")}
                   for p in res.get("points") or []],
        "samples": {k: s.get(k) for k in ("moved", "of", "median_change_pct")},
        "results": f"work/research/lab/{lab}/RESULTS.md"}


def write_results_md(d: Path, plan: dict, res: dict) -> None:
    b, s = res.get("bench") or {}, res.get("samples") or {}
    L = [f"# {plan['lab']}: results (written by arfleet lab; do not edit)", "",
         f"Hypothesis {plan['hypothesis']}: {plan['claim']}", f"Expected: {plan['expect']}", "",
         f"## Run {res['iteration']} ({res['at'][:16]}): {res['description']}", ""]
    if res.get("error"):
        L += [f"The lab copy did not run: {res['error'][:400]}", ""]
    else:
        L += [f"- Public benchmark: main {b.get('main_pass_pct')}% of cases pass, lab {b.get('lab_pass_pct')}%; "
              f"better: {', '.join(b.get('better') or []) or 'none'}; worse: {', '.join(b.get('worse') or []) or 'none'}."]
        pts = res.get("points") or []
        if pts:
            L.append(f"- The paper's own numbers: the lab matches {sum(p['lab_matches'] for p in pts)} of {len(pts)}, "
                     f"main {sum(p['main_matches'] for p in pts)}.")
            for p in pts:
                L.append(f"  - {p['name']}: paper {p['paper']}, main {p['main']}, lab {p['lab']} ({p['source']})")
        else:
            L.append("- No points in POINTS.json: add what the paper reports for named inputs, with its locator.")
        L.append(f"- Samples: {s.get('moved')} of {s.get('of')} moved, median change {s.get('median_change_pct')}%.")
        if res.get("guard") is not None:
            L.append(f"- Guard on the lab copy: {'pass' if res['guard']['ok'] else 'FAIL: ' + ', '.join(res['guard']['failed'])}.")
    rp = d / "RESULTS.md"
    prev = rp.read_text() if rp.exists() else ""
    head = prev.split("\n## Run ", 1)[1] if "\n## Run " in prev else ""
    rp.write_text("\n".join(L) + "\n" + (("\n## Run " + head) if head else ""))


def measured_support(res: dict) -> str | None:
    """Why a run can't support the hypothesis, or None. Something must be measured: a benchmark case or a paper point
    the lab gets right that main gets wrong, with no benchmark case made worse and the guard (if run) passing."""
    if res.get("error"):
        return "the last run did not complete"
    b = res.get("bench") or {}
    if b.get("worse"):
        return f"the lab makes benchmark cases worse: {', '.join(b['worse'][:5])}"
    if res.get("guard") is not None and not res["guard"]["ok"]:
        return "the guard failed on the lab copy"
    pts = res.get("points") or []
    gained = bool(b.get("better")) or sum(p["lab_matches"] for p in pts) > sum(p["main_matches"] for p in pts)
    if not gained:
        moved = (res.get("samples") or {}).get("median_change_pct") or 0
        return ("nothing measured supports it: no benchmark case and no paper point is closer than on main"
                + (f", although the samples moved a median {moved}%. A big change with nothing to measure it against is "
                   f"inconclusive" if moved else ""))
    return None


def cmd_close(f: Fleet, lab: str, verdict: str, by: str) -> dict:
    from . import items as I
    if verdict not in VERDICTS:
        refuse(f"the verdict is one of {', '.join(VERDICTS)}")
    d = lab_dir(f, lab)
    with FleetLock(f.work):
        plan = load_json(d / "PLAN.json", {})
        if plan.get("closed"):
            refuse(f"{lab} is closed already")
        runs = sorted((d / "runs").glob("*.json"))
        if not runs:
            refuse("run the lab at least once before closing it")
        rp = d / "REPORT.md"
        if not rp.exists():
            refuse(f"write work/research/lab/{lab}/REPORT.md first ({', '.join(REPORT_SECTIONS)})")
        text = rp.read_text(errors="replace")
        miss = [s for s in REPORT_SECTIONS if not re.search(rf"^{re.escape(s)}\b", text, re.M)]
        if miss:
            refuse(f"REPORT.md lacks {', '.join(miss)}")
        if len(text) < int(cfg(f).get("min_report_chars", 600)):
            refuse("REPORT.md is too short to judge")
        if EM_DASH in text:
            refuse("house style: no em dashes in REPORT.md")
        last = load_json(runs[-1], {})
        if verdict == "supported":
            why = measured_support(last)
            if why:
                refuse(f"not supported: {why}. Close it as inconclusive (say what would settle it), or run again")
        plan["closed"] = {"at": iso(), "by": by, "verdict": verdict, "run": last.get("iteration")}
        save_json(d / "PLAN.json", plan)
        hs = hyps(f)
        h = find_hyp(hs, plan["hypothesis"])
        h["history"].append({"at": iso(), "by": by, "from": h["status"], "to": verdict, "note": lab})
        h["status"] = verdict
        idea = None
        if verdict == "supported":
            # the evidence becomes an idea at once, marked as lab-tested so the orchestrator ranks it ahead of
            # untested ideas; it still goes through spec, review, build and the held-out check
            body = (f"Lab {lab} supported hypothesis {h['id']}: {h['claim']}\n\nChange: {h['change']}\nExpected: "
                    f"{h['expect']}\n\nEvidence: work/research/lab/{lab}/REPORT.md, RESULTS.md and runs/ "
                    f"(run {last.get('iteration')}); sources: {', '.join(h['evidence'])}.\n\n{text[:6000]}")
            st, _ = I.new_item(f, f"Lab-tested: {h['claim'][:100]}", h.get("kind", "feature"), body, by,
                               {"type": "lab", "ref": lab}, evidence={"lab": lab, "report": str(rp.relative_to(f.root)),
                                                                     "hypothesis": h["id"]})
            idea = st["id"]
            h["status"], h["idea"] = "idea", idea
            h["history"].append({"at": iso(), "by": "lab", "from": "supported", "to": "idea", "note": idea})
        save_hyps(f, hs)
    nxt = {"supported": f"filed as idea {idea}, ahead of untested ideas; it still goes through spec, review and build",
           "refuted": "nothing to build: the report is the record",
           "inconclusive": "the report says what evidence would settle it (cases, data, a paper)"}[verdict]
    return {"lab": lab, "verdict": verdict, "hypothesis": plan["hypothesis"], "idea": idea, "next": nxt}


def lab_status(f: Fleet, d: Path) -> dict:
    plan = load_json(d / "PLAN.json", {})
    runs = sorted((d / "runs").glob("*.json"))
    return {"lab": d.name, "hypothesis": plan.get("hypothesis"), "claim": plan.get("claim"), "files": plan.get("files"),
            "runs": len(runs), "max_runs": int(cfg(f).get("max_runs", 12)), "report": (d / "REPORT.md").exists(),
            "closed": plan.get("closed"), "dir": f"work/research/lab/{d.name}"}


def cmd_status(f: Fleet, lab: str) -> dict:
    d = lab_dir(f, lab)
    st = lab_status(f, d)
    tsv = (d / "results.tsv").read_text().splitlines()[-8:] if (d / "results.tsv").exists() else []
    return {**st, "results_tail": tsv}


def cmd_list(f: Fleet) -> list[dict]:
    return [lab_status(f, d) for d in all_labs(f)]


def open_lab(f: Fleet) -> dict | None:
    for d in all_labs(f):
        if not load_json(d / "PLAN.json", {}).get("closed"):
            return lab_status(f, d)
    return None


def questions(f: Fleet) -> list[str]:
    p = research_dir(f) / "QUESTIONS.md"
    if not p.exists():
        return []
    return [ln[6:].strip() for ln in p.read_text(errors="replace").splitlines() if ln.startswith("- [ ] ")]
