"""Research: an insight ledger with confidence by number of sources, saturation, and competitor profiles.

Insights (work/research/insights.jsonl): what the researcher learned, in a fixed shape, so duplicates can be found and
saturation measured instead of guessed.
  {"id", "at", "by", "run", "mode": literature|market, "category", "problem" (12 words at most), "mechanism",
   "sources": [URL, DOI or arXiv id], "confidence": HIGH (3+ independent sources) | MEDIUM (2) | LOW (1),
   "classification": new | extension (same problem, new mechanism)}
A duplicate (same problem and mechanism) is refused, and the sources are added to the existing insight instead.

Saturation (after uditgoenka/autoresearch's improve loop): when the last research.saturation_window runs of a mode each
added fewer than research.saturation_min_new new insights, that mode is saturated and its precheck idles until new
candidates arrive (a new scan) or the orchestrator queues a new question.

Competitor and market intelligence: one JSON profile per competitor (work/research/market/profiles/<slug>.json), every
"yes" or "partial" capability backed by a public URL; `market matrix` builds MATRIX.md from all of them.
Peer and competitor claims are evidence about the market, never ground truth about correctness.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from .config import Fleet
from .locks import FleetLock
from .util import iso, load_json, refuse, save_json, slug

CATEGORIES = ("user-need", "competitor-gap", "technique", "data", "risk", "trend", "benchmark")
SRC_RE = re.compile(r"^(https?://\S+|10\.\d{4,9}/\S+|arxiv:\S+)$", re.I)
CAP_VALUES = ("yes", "partial", "no", "unknown")


def insights_file(f: Fleet) -> Path:
    return f.work / "research" / "insights.jsonl"


def runs_file(f: Fleet) -> Path:
    return f.work / "research" / ".runs.json"


def norm(s: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", str(s).lower()))


def load_insights(f: Fleet) -> list[dict]:
    p = insights_file(f)
    if not p.exists():
        return []
    out = []
    for ln in p.read_text().splitlines():
        try:
            out.append(json.loads(ln))
        except ValueError:
            continue
    return out


def confidence(sources) -> str:
    hosts = {re.sub(r"^https?://(www\.)?", "", s).split("/")[0].lower() if s.lower().startswith("http") else s.lower()
             for s in sources}
    n = len(hosts)
    return "HIGH" if n >= 3 else "MEDIUM" if n == 2 else "LOW"


def cmd_add(f: Fleet, mode: str, category: str, problem: str, mechanism: str, sources: list[str], by: str,
            run: str | None = None) -> dict:
    if mode not in ("literature", "market"):
        refuse("--mode must be literature or market")
    if category not in CATEGORIES:
        refuse(f"--category must be one of {', '.join(CATEGORIES)}")
    words = str(problem).split()
    if not words or len(words) > 12:
        refuse("--problem: the problem in 12 words at most, in its plainest form")
    if not str(mechanism).strip():
        refuse("--mechanism: how it could be addressed, one or two sentences")
    srcs = [s.strip() for s in sources or [] if s.strip()]
    bad = [s for s in srcs if not SRC_RE.match(s)]
    if not srcs or bad:
        refuse("each --source must be a URL, a DOI (10.xxxx/...) or arxiv:<id>; at least one" +
               (f" (not: {bad[0][:80]})" if bad else ""))
    with FleetLock(f.work):
        rows = load_insights(f)
        np_, nm = norm(problem), norm(mechanism)
        for r in rows:
            if norm(r["problem"]) == np_ and norm(r["mechanism"]) == nm:
                r["sources"] = sorted(set(r["sources"]) | set(srcs))
                r["confidence"] = confidence(r["sources"])
                _rewrite(f, rows)
                return {"insight": r["id"], "classification": "duplicate", "confidence": r["confidence"],
                        "note": "already known: your sources were added to it"}
        cls = "extension" if any(norm(r["problem"]) == np_ for r in rows) else "new"
        row = {"id": f"n{len(rows) + 1:04d}", "at": iso(), "by": by, "run": run, "mode": mode, "category": category,
               "problem": " ".join(words), "mechanism": str(mechanism).strip()[:600], "sources": sorted(set(srcs)),
               "confidence": confidence(srcs), "classification": cls}
        p = insights_file(f)
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    return {"insight": row["id"], "classification": cls, "confidence": row["confidence"]}


def _rewrite(f: Fleet, rows: list[dict]) -> None:
    p = insights_file(f)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
    tmp.replace(p)


def record_run(f: Fleet, run: str, mode: str) -> dict:
    """Runner, after a researcher run: how many new insights it added (extensions count as new; duplicates don't)."""
    n = sum(1 for r in load_insights(f) if r.get("run") == run and r.get("classification") in ("new", "extension"))
    d = load_json(runs_file(f), {}) or {}
    d.setdefault(mode, []).append({"run": run, "at": iso(), "new": n})
    d[mode] = d[mode][-30:]
    save_json(runs_file(f), d)
    return {"run": run, "mode": mode, "new": n}


def saturated(f: Fleet, mode: str) -> bool:
    cfg = f.section("research")
    window, min_new = int(cfg.get("saturation_window", 3)), int(cfg.get("saturation_min_new", 2))
    runs = (load_json(runs_file(f), {}) or {}).get(mode) or []
    if len(runs) < window:
        return False
    return all(int(r.get("new", 0)) < min_new for r in runs[-window:])


def reset_saturation(f: Fleet, mode: str) -> None:
    d = load_json(runs_file(f), {}) or {}
    if d.get(mode):
        d[mode].append({"run": "reset", "at": iso(), "new": 99})
        save_json(runs_file(f), d)


# ------------------------------------------------------------------ competitor profiles and the matrix
def profiles_dir(f: Fleet) -> Path:
    return f.work / "research" / "market" / "profiles"


def check_profile(d: dict) -> list[str]:
    probs = []
    for k in ("name", "url", "kind", "checked", "capabilities", "evidence"):
        if k not in d:
            probs.append(f"missing {k}")
    if probs:
        return probs
    if d["kind"] not in ("open-source", "commercial", "research", "self"):
        probs.append("kind must be open-source, commercial, research or self")
    caps, ev = d.get("capabilities") or {}, d.get("evidence") or {}
    for cap, v in caps.items():
        if v not in CAP_VALUES:
            probs.append(f"capability {cap}: {v!r} is not one of {', '.join(CAP_VALUES)}")
        if v in ("yes", "partial") and not SRC_RE.match(str(ev.get(cap) or "")):
            probs.append(f"capability {cap} is {v} but has no public URL in evidence")
    return probs


def cmd_profile_check(f: Fleet, file: str) -> dict:
    p = Path(file) if Path(file).is_absolute() else f.root / file
    d = load_json(p, None)
    if d is None:
        refuse(f"{file}: missing or not JSON")
    probs = check_profile(d)
    if probs:
        refuse("; ".join(probs))
    return {"profile": d["name"], "ok": True, "capabilities": len(d["capabilities"])}


def build_matrix(f: Fleet) -> dict:
    profs = []
    for p in sorted(profiles_dir(f).glob("*.json")) if profiles_dir(f).exists() else []:
        d = load_json(p, None)
        if d and not check_profile(d):
            profs.append(d)
    profs.sort(key=lambda d: (d["kind"] != "self", d["name"].lower()))
    caps = sorted({c for d in profs for c in d["capabilities"]})
    mark = {"yes": "yes", "partial": "partial", "no": "no", "unknown": "?"}
    lines = ["# Comparison matrix", "", f"Built {iso()[:10]} from {len(profs)} profile(s) in "
             "work/research/market/profiles/. Every yes or partial links to its public evidence in the profile. "
             "Claims made by competitors about themselves are evidence about the market, not proof.", ""]
    if profs:
        lines.append("| Capability | " + " | ".join(d["name"] for d in profs) + " |")
        lines.append("|---|" + "---|" * len(profs))
        for c in caps:
            lines.append(f"| {c} | " + " | ".join(mark.get(d["capabilities"].get(c, "unknown"), "?") for d in profs) + " |")
        lines += ["", "## Gaps", ""]
        self_ = next((d for d in profs if d["kind"] == "self"), None)
        if self_:
            for c in caps:
                others = [d["name"] for d in profs if d is not self_ and d["capabilities"].get(c) == "yes"]
                if self_["capabilities"].get(c, "unknown") in ("no", "unknown") and others:
                    lines.append(f"- {c}: offered by {', '.join(others)}; not by us")
    out = f.work / "research" / "market" / "MATRIX.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines) + "\n")
    return {"matrix": str(out.relative_to(f.root)), "profiles": len(profs), "capabilities": len(caps)}


def profile_path(f: Fleet, name: str) -> Path:
    return profiles_dir(f) / f"{slug(name)}.json"
