"""The automatic checks of a submitted build or a finished experiment, run by the runner (never by an agent) at CHECKS.
Every check is fixed code or a configured command, so every item is measured the same way.

  branch       the worktree is clean and the branch is where the engineer submitted it
  paths        nothing under forbidden or locked paths; no file over the size limit
  secrets      no token-like text in the added lines
  guard        every configured guard passes on the branch (sandboxed)
  holdout      experiments: the held-out metric did not get worse while the working metric improved (overfit check)
  bench        the benchmark gate (bench.compare): no score fell, nothing moved undeclared
  domains      new hosts named in changed files, classed by path: runtime hosts must be declared in the spec's
               new_domains, documentation hosts in doc_links (lesson: documentation links once counted as runtime calls)
  changelog    CHANGELOG.md changed (unless the target has none)
  house_style  no em dash in added documentation lines
"""
from __future__ import annotations

import re

from .config import Fleet
from .util import EM_DASH, iso

HOST_RE = re.compile(r"https?://([a-z0-9.-]+\.[a-z]{2,})", re.I)
NS_HOSTS = {"www.w3.org", "schemas.openxmlformats.org", "purl.org", "json-schema.org"}


def hosts_in(text: str) -> set[str]:
    return {h.lower().rstrip(".") for h in HOST_RE.findall(text or "")}


def path_class(f: Fleet, path: str) -> str:
    t = f.section("target")
    p = str(path).replace("\\", "/").lstrip("./")
    if any(re.search(x, p) for x in t.get("build_paths") or []):
        return "BUILD"
    if any(re.search(x, p) for x in t.get("doc_paths") or []):
        return "DOC"
    return "RUNTIME"


def is_known(host: str, known: set[str]) -> bool:
    return any(host == k or host.endswith("." + k) for k in known)


def domain_verdict(classes: dict, texts: dict, known: set, new_domains=(), doc_links=()) -> dict:
    """classes: {file: RUNTIME|BUILD|DOC}; texts: {file: text on the branch}. A new host is undeclared if it is in
    neither list, or only in doc_links while a runtime file names it."""
    nd = {str(x).lower() for x in new_domains or ()}
    dl = {str(x).lower() for x in doc_links or ()}
    found = {}
    for fn in sorted(texts):
        for h in sorted(hosts_in(texts[fn])):
            if not is_known(h, known):
                found.setdefault(h, {"RUNTIME": [], "BUILD": [], "DOC": []})[classes[fn]].append(fn)
    bad = []
    for h, w in sorted(found.items()):
        first = (w["RUNTIME"] + w["BUILD"] + w["DOC"])[0]
        if h in nd:
            continue
        if h in dl and not w["RUNTIME"]:
            continue
        why = "only in doc_links but named by a runtime file" if h in dl else "declared in neither new_domains nor doc_links"
        bad.append(f"{h} ({first}, {classes[first].lower()}): {why}")
    detail = "; ".join(bad) if bad else ("no new hosts" if not found else "new hosts declared: " + ", ".join(sorted(found)))
    return {"ok": not bad, "detail": detail, "hosts": found}


def run_all(f: Fleet, st: dict) -> dict:
    from . import bench, repo, sandbox
    from .scan import has_secret
    iid, checks = st["id"], []
    wanted = f.cfg.get("checks") or []

    def add(name, ok, detail=""):
        checks.append({"name": name, "ok": bool(ok), "detail": str(detail)[:1500]})

    s = repo.item_status(f, iid)
    p = repo.wt_path(f, iid)
    files = repo.changed_files(f, iid) if s.get("branch_exists") else []
    gates = st.get("gates") or {}
    if "branch" in wanted:
        add("branch", s.get("worktree") and not s.get("dirty") and int(s.get("ahead") or 0) >= 1
            and (not st.get("built_head") or s.get("head") == st.get("built_head")),
            f"ahead {s.get('ahead')}, dirty {s.get('dirty')}, head {str(s.get('head'))[:10]}, submitted "
            f"{str(st.get('built_head'))[:10]}")
    if "paths" in wanted:
        why = repo.guard_paths(f, files, p) if files else "no changed files"
        add("paths", not why, why or f"{len(files)} file(s) changed")
    patch = repo.git(f.target, "diff", "--no-color", f"{repo.main_branch(f)}...{repo.branch(f, iid)}", timeout=300) \
        if files else ""
    added = "\n".join(x[1:] for x in patch.splitlines() if x.startswith("+") and not x.startswith("+++"))
    if "secrets" in wanted:
        add("secrets", not has_secret(added), "token-like text added" if has_secret(added) else "none")
    if "guard" in wanted:
        names = sorted({g.get("command") for g in f.section("guards").values() if g.get("command")})
        res = [(n, sandbox.run_named(f, n, p)) for n in names]
        add("guard", all(r["ok"] for _, r in res),
            "; ".join(f"{n}: {'ok' if r['ok'] else 'FAIL ' + r['tail'][-300:]}" for n, r in res) or "no guards configured")
    exp = st.get("experiment") or {}
    if exp:
        m = f.section("metrics").get(exp.get("metric")) or {}
        hc = m.get("holdout_command")
        if hc and not any(f.holdout.glob("**/*.json")) and m.get("require_holdout", True):
            add("holdout", False, "the held-out set is empty, so the overfit check would be blind: seed it by hand "
                                  "(docs/EXPERIMENT-LOOP.md), or set require_holdout false on this metric")
        elif hc:
            base = sandbox.run_named(f, hc, f.target, holdout=True)
            br = sandbox.run_named(f, hc, p, holdout=True)
            tol = float(m.get("holdout_tolerance", 0.0))
            if not (base["ok"] and br["ok"]):
                add("holdout", False, f"the held-out metric did not run (main exit {base['code']}, branch exit {br['code']})")
            else:
                hi = exp["direction"] == "higher"
                worse = (br["value"] < base["value"] - tol) if hi else (br["value"] > base["value"] + tol)
                gained = (exp.get("best") or 0) != (exp.get("baseline") or 0)
                flat = gained and br["value"] == base["value"] and m.get("holdout_must_improve", True)
                note = ("; worse on the held-out set: likely overfit to the public cases" if worse else
                        "; the working metric rose but the held-out metric did not move: likely overfit to the public "
                        "cases" if flat else "")
                add("holdout", not (worse or flat),
                    f"held-out {exp['metric']}: main {base['value']}, branch {br['value']} (working metric "
                    f"{exp.get('baseline')} -> {exp.get('best')}){note}")
    bench_res = None
    if "bench" in wanted and f.section("bench").get("command"):
        bench_res = bench.compare(f, iid, gates)
        add("bench", bench_res.get("ok"), bench_res.get("summary"))
    if "domains" in wanted:
        known = set(f.section("target").get("known_hosts") or []) | NS_HOSTS
        try:
            main_text = repo.git(f.target, "grep", "-h", "-I", "-o", "-E", r"https?://[A-Za-z0-9.-]+", check=False,
                                 timeout=300)
            known |= hosts_in(main_text)
        except Exception:  # noqa: BLE001  (a grep failure only makes the check stricter)
            pass
        texts = {fn: repo.git(f.target, "show", f"{repo.branch(f, iid)}:{fn}", check=False, timeout=120)
                 for fn in files if not fn.endswith((".png", ".jpg", ".gif", ".pdf", ".zip", ".gz", ".ico", ".woff2"))}
        v = domain_verdict({fn: path_class(f, fn) for fn in texts}, texts, known, gates.get("new_domains") or [],
                           gates.get("doc_links") or [])
        add("domains", v["ok"], v["detail"])
    if "changelog" in wanted and (f.target / "CHANGELOG.md").exists():
        add("changelog", "CHANGELOG.md" in files, "updated" if "CHANGELOG.md" in files else "CHANGELOG.md not changed")
    if "house_style" in wanted:
        doc_added = "\n".join(x[1:] for fn in files if path_class(f, fn) == "DOC" for x in
                              repo.git(f.target, "diff", "--no-color", f"{repo.main_branch(f)}...{repo.branch(f, iid)}",
                                       "--", fn).splitlines() if x.startswith("+") and not x.startswith("+++"))
        add("house_style", EM_DASH not in doc_added, "em dash in added documentation" if EM_DASH in doc_added else "ok")
    return {"item": iid, "ok": all(c["ok"] for c in checks), "head": s.get("head"), "checks": checks, "at": iso(),
            "bench": bench_res}
