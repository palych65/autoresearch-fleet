"""The fleet's copy of the target repository, and the only way agents touch git.

  target/                 the clone, always on main and clean; only this module changes it
  worktrees/<id>/         one git worktree per item, on branch <prefix><id>; the engineer edits only there

Branches stay local until an item is approved. Then, for a target with a GitHub remote, `push` sends that one branch
and opens a pull request with a repo-scoped token from the private home; for a local target, `merge-local` merges it
into main. Nothing here force-pushes, deploys, tags a release or touches main on the remote except a merge of an
approved pull request whose checks passed, and only when the fleet allows the orchestrator that power (or the human
runs it). Git hooks are disabled for every git call, so a branch can't run code through a hook.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

from .config import Fleet
from .scan import has_secret
from .util import EM_DASH, refuse

MB = 1024 * 1024
API = "https://api.github.com"


def git(cwd, *args, check=True, timeout=600) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "GH_", "GITHUB_"))}
    env.update({"GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_NOSYSTEM": "1"})
    r = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", *map(str, args)],
                       cwd=str(cwd), capture_output=True, text=True, timeout=timeout, env=env)
    if check and r.returncode != 0:
        refuse(f"git {' '.join(map(str, args[:3]))} failed: {(r.stderr or r.stdout).strip()[-400:]}")
    return r.stdout.strip()


def tcfg(f: Fleet) -> dict:
    return f.section("target")


def main_branch(f: Fleet) -> str:
    return tcfg(f).get("main", "main")


def branch(f: Fleet, iid: str) -> str:
    return f"{tcfg(f).get('branch_prefix', 'fleet/')}{iid}"


def wt_path(f: Fleet, iid: str) -> Path:
    return f.worktrees / iid


def main_status(f: Fleet) -> dict:
    t = f.target
    if not (t / ".git").exists():
        return {"cloned": False}
    return {"cloned": True, "head": git(t, "rev-parse", "HEAD"), "branch": git(t, "rev-parse", "--abbrev-ref", "HEAD"),
            "clean": not git(t, "status", "--porcelain")}


def item_status(f: Fleet, iid: str) -> dict:
    t, p, b = f.target, wt_path(f, iid), branch(f, iid)
    if not (t / ".git").exists():
        return {"worktree": False, "branch_exists": False}
    exists = bool(git(t, "branch", "--list", b))
    s = {"branch": b, "branch_exists": exists, "worktree": (p / ".git").exists()}
    if exists:
        s["head"] = git(t, "rev-parse", b)
        s["ahead"] = int(git(t, "rev-list", "--count", f"{main_branch(f)}..{b}") or 0)
    if s["worktree"]:
        s["dirty"] = bool(git(p, "status", "--porcelain"))
    return s


def ensure_worktree(f: Fleet, iid: str) -> dict:
    t, p, b = f.target, wt_path(f, iid), branch(f, iid)
    if not (t / ".git").exists():
        refuse("the target is not set up yet (arfleet repo setup)")
    if (p / ".git").exists():
        return {"item": iid, "worktree": str(p), "branch": b, "created": False}
    f.worktrees.mkdir(parents=True, exist_ok=True)
    if git(t, "branch", "--list", b):
        git(t, "worktree", "add", str(p), b)
    else:
        git(t, "worktree", "add", "-b", b, str(p), main_branch(f))
    return {"item": iid, "worktree": str(p), "branch": b, "created": True}


def changed_files(f: Fleet, iid: str, base: str | None = None) -> list[str]:
    base = base or main_branch(f)
    return [x for x in git(f.target, "diff", "--name-only", f"{base}...{branch(f, iid)}").splitlines() if x]


def guard_paths(f: Fleet, files: list[str], cwd: Path) -> str | None:
    forb = [re.compile(x) for x in tcfg(f).get("forbidden_paths") or []]
    bad = [x for x in files if any(r.search(x) for r in forb)]
    if bad:
        return f"these paths are not the engineer's to change: {', '.join(bad[:8])}"
    locked = tcfg(f).get("locked_files") or []
    hit = [x for x in files if x in locked]
    if hit:
        return f"{', '.join(hit)} can only change with the human's word (dependencies, CI and release files)"
    lim = float(tcfg(f).get("max_file_mb", 5))
    for x in files:
        fp = Path(cwd) / x
        if fp.is_file() and fp.stat().st_size > lim * MB:
            return f"{x} is over {lim:g} MB"
    return None


def commit(f: Fleet, iid: str, message: str, allowed_stages=("BUILD", "EXPERIMENT")) -> dict:
    from .items import load_item
    st = load_item(f, iid)
    if st["stage"] not in allowed_stages:
        refuse(f"{iid} is at {st['stage']}; commits are made at {' or '.join(allowed_stages)}")
    p = wt_path(f, iid)
    if not (p / ".git").exists():
        refuse(f"no worktree: arfleet repo worktree {iid}")
    if git(p, "rev-parse", "--abbrev-ref", "HEAD") != branch(f, iid):
        refuse(f"the worktree is not on {branch(f, iid)}")
    msg = str(message or "").strip()
    if not msg or len(msg) > 2000:
        refuse("a commit needs a message (at most 2000 characters)")
    if EM_DASH in msg:
        refuse("house style: no em dash in the message")
    git(p, "add", "-A")
    merging = (p / ".git").is_file() and bool(git(p, "rev-parse", "-q", "--verify", "MERGE_HEAD", check=False))
    # concluding a merge of main: judge what the branch changes against main, not main's own changes
    staged = [x for x in git(p, "diff", "--cached", "--name-only", *([main_branch(f)] if merging else [])).splitlines()
              if x]
    if not staged:
        refuse("nothing to commit")
    why = guard_paths(f, staged, p)
    if not why and has_secret(git(p, "diff", "--cached", "--no-color", timeout=300)):
        why = "the change holds what looks like a token or key"
    if why:
        git(p, "reset", "-q")
        refuse(why)
    ident = tcfg(f).get("commit_identity") or {"name": f"{f.name} fleet", "email": "fleet@example.com"}
    git(p, "-c", f"user.name={ident['name']}", "-c", f"user.email={ident['email']}", "commit", "-q", "-m",
        f"{msg}\n\nItem: {iid}")
    return {"item": iid, "head": git(p, "rev-parse", "HEAD"), "files": staged}


def update(f: Fleet, iid: str) -> dict:
    """The engineer, at BUILD: merge main into the item's branch. Without conflicts the merge is committed at once;
    with conflicts it stays open: resolve the files in the worktree, then `repo commit` concludes it."""
    from .items import load_item
    st = load_item(f, iid)
    if st["stage"] != "BUILD":
        refuse(f"{iid} is at {st['stage']}; bring a branch up to date at BUILD")
    p = wt_path(f, iid)
    if not (p / ".git").exists():
        refuse(f"no worktree: arfleet repo worktree {iid}")
    if git(p, "status", "--porcelain"):
        refuse("commit or undo your changes first")
    ident = tcfg(f).get("commit_identity") or {"name": f"{f.name} fleet", "email": "fleet@example.com"}
    git(p, "-c", f"user.name={ident['name']}", "-c", f"user.email={ident['email']}", "merge", "--no-edit", "--no-ff",
        main_branch(f), check=False)
    conflicts = [x for x in git(p, "diff", "--name-only", "--diff-filter=U", check=False).splitlines() if x]
    if conflicts:
        return {"item": iid, "conflicts": conflicts,
                "next": "resolve the conflict markers in these files, run the tests, then arfleet repo commit "
                        f"{iid} -m \"Bring up to date with main\""}
    return {"item": iid, "updated": True, "head": git(p, "rev-parse", "HEAD")}


def reset_to(f: Fleet, iid: str, ref: str) -> str:
    """Experiments only: drop the last change (git reset --hard). Called by the experiment loop, never by an agent."""
    p = wt_path(f, iid)
    git(p, "reset", "-q", "--hard", ref)
    git(p, "clean", "-q", "-fd")
    return git(p, "rev-parse", "HEAD")


def diff(f: Fleet, iid: str, stat=False, path=None) -> str:
    args = ["diff", "--no-color", f"{main_branch(f)}...{branch(f, iid)}"]
    if stat:
        args.insert(1, "--stat")
    if path:
        args += ["--", path]
    txt = git(f.target, *args, timeout=300)
    return txt[:200_000] + ("\n[diff cut at 200 kB: use --path for one file]" if len(txt) > 200_000 else "")


def log(f: Fleet, iid: str) -> str:
    return git(f.target, "log", "--oneline", f"{main_branch(f)}..{branch(f, iid)}")


def setup(f: Fleet, url: str | None = None) -> dict:
    """Session or human, once: clone the target (or check a local one)."""
    t = f.target
    if (t / ".git").exists():
        return {"target": str(t), "existing": True, **main_status(f)}
    remote = tcfg(f).get("remote")
    src = url or (f"https://github.com/{remote}.git" if remote else None)
    if not src:
        refuse("no target: put a git repository at target.path, or set target.remote (owner/repo)")
    t.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "clone", "--quiet", src, str(t)], check=True, timeout=1800)
    return {"target": str(t), "cloned": True, **main_status(f)}


def prune(f: Fleet, iid: str) -> dict:
    p = wt_path(f, iid)
    if p.exists():
        git(f.target, "worktree", "remove", "--force", str(p))
    return {"item": iid, "pruned": True}


# ------------------------------------------------------------------ landing an approved item
def check_landable(f: Fleet, st: dict) -> dict:
    iid = st["id"]
    if st["stage"] not in ("APPROVED", "PR_OPEN"):
        refuse(f"{iid} is at {st['stage']}; only an approved item lands")
    if not st.get("approvals"):
        refuse("no approval is recorded on the item")
    s = item_status(f, iid)
    if not s.get("branch_exists"):
        refuse(f"no branch {branch(f, iid)}")
    if st.get("approved_head") and s.get("head") != st["approved_head"]:
        refuse(f"the branch moved after approval ({str(st['approved_head'])[:10]} -> {str(s.get('head'))[:10]}); it "
               f"goes back to review")
    return s


def merge_local(f: Fleet, st: dict) -> dict:
    """A target with no remote: merge the approved branch into main (a merge commit, so it can be reverted whole)."""
    check_landable(f, st)
    t = f.target
    if git(t, "rev-parse", "--abbrev-ref", "HEAD") != main_branch(f) or git(t, "status", "--porcelain"):
        refuse("the target clone must be on main and clean")
    ident = tcfg(f).get("commit_identity") or {"name": f"{f.name} fleet", "email": "fleet@example.com"}
    git(t, "-c", f"user.name={ident['name']}", "-c", f"user.email={ident['email']}", "merge", "--no-ff", "-q", "-m",
        f"Merge {branch(f, st['id'])}: {st['title'][:100]}", branch(f, st["id"]))
    return {"item": st["id"], "merged": git(t, "rev-parse", "HEAD")}


def github_token(f: Fleet) -> str | None:
    p = f.secrets / "github.env"
    if not p.exists():
        return None
    for ln in p.read_text().splitlines():
        if ln.startswith("GITHUB_TOKEN="):
            return ln.split("=", 1)[1].strip().strip("'\"") or None
    return None


def gh(f: Fleet, method: str, path: str, body=None, timeout=60):
    token = github_token(f)
    req = urllib.request.Request(API + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Accept": "application/vnd.github+json", "User-Agent": "autoresearch-fleet",
                                          **({"Authorization": f"Bearer {token}"} if token else {}),
                                          **({"Content-Type": "application/json"} if body is not None else {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"null")
        except ValueError:
            return e.code, None
    except (urllib.error.URLError, TimeoutError) as e:
        return 0, {"error": str(e)}


def push(f: Fleet, st: dict) -> dict:
    """An approved item with a GitHub remote: push its branch and open a pull request. Never main, never --force."""
    check_landable(f, st)
    remote = tcfg(f).get("remote")
    if not remote:
        refuse("this target has no remote; approved items merge locally")
    token = github_token(f)
    if not token:
        return {"item": st["id"], "waiting": "no GitHub token in the private home (secrets/github.env)"}
    b = branch(f, st["id"])
    tmpd = Path(tempfile.mkdtemp(prefix="arfleet-push-"))
    cred = tmpd / "cred"
    try:
        os.chmod(tmpd, 0o700)
        cred.write_text(f"https://x-access-token:{token}@github.com\n")
        os.chmod(cred, 0o600)
        r = subprocess.run(["git", "-c", "credential.helper=", "-c", f"credential.helper=store --file={cred}",
                            "-c", "core.hooksPath=/dev/null", "push", "--quiet", "--no-verify", "origin",
                            f"refs/heads/{b}:refs/heads/{b}"], cwd=str(f.target), capture_output=True, text=True,
                           timeout=600, env={**{k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "GH_"))},
                                             "GIT_TERMINAL_PROMPT": "0"})
    finally:
        shutil.rmtree(tmpd, ignore_errors=True)
    if r.returncode:
        return {"item": st["id"], "error": f"push failed: {(r.stderr or r.stdout).strip()[-300:]}"}
    spec = f.work / "specs" / st["id"] / "SPEC.md"
    summary = ""
    if spec.exists():
        m = re.search(r"^## Summary\s*\n(.*?)(?=^## |\Z)", spec.read_text(errors="replace"), re.S | re.M)
        summary = (m.group(1).strip() if m else "")[:3000]
    appr = st["approvals"][-1]
    body = (f"{summary or st['title']}\n\n---\nPrepared by an autonomous agent fleet: specified, reviewed, built and "
            f"checked. Approved by the {appr['by']} on {appr['at'][:10]}.\n\nItem: {st['id']}")
    code, pr = gh(f, "POST", f"/repos/{remote}/pulls", {"title": st["title"][:200], "head": b, "base": main_branch(f),
                                                          "body": body, "maintainer_can_modify": True})
    if code == 422:
        code, lst = gh(f, "GET", f"/repos/{remote}/pulls?head={remote.split('/')[0]}:{b}&state=open")
        pr = lst[0] if isinstance(lst, list) and lst else pr
        code = 201 if isinstance(lst, list) and lst else code
    if code not in (200, 201) or not isinstance(pr, dict) or not pr.get("number"):
        return {"item": st["id"], "error": f"pushed, but the pull request failed: HTTP {code} {str(pr)[:300]}"}
    return {"item": st["id"], "pr": {"number": pr["number"], "url": pr.get("html_url"),
                                     "opened": dt.datetime.now().isoformat(timespec="seconds")}}


def pr_state(f: Fleet, st: dict) -> dict:
    """open / merged / closed, the head, and whether every check run on the head passed."""
    remote = tcfg(f).get("remote")
    n = (st.get("pr") or {}).get("number")
    if not (remote and n):
        return {"state": None}
    code, pr = gh(f, "GET", f"/repos/{remote}/pulls/{n}")
    if code != 200 or not isinstance(pr, dict):
        return {"state": None, "error": f"HTTP {code}"}
    state = "merged" if pr.get("merged") else pr.get("state")
    head = (pr.get("head") or {}).get("sha")
    code, runs = gh(f, "GET", f"/repos/{remote}/commits/{head}/check-runs?per_page=100")
    runs = ((runs or {}).get("check_runs") or []) if code == 200 else []
    return {"state": state, "head": head, "ci": ci_verdict(runs, tcfg(f).get("required_checks") or []),
            "mergeable": pr.get("mergeable")}


def ci_verdict(runs: list[dict], required: list[str]) -> str:
    """success, pending, failure or none for the check runs on one commit. With target.required_checks, exactly
    those checks must have succeeded (others are ignored); otherwise every completed check must pass and at least one
    must exist. A merge never happens on 'none'."""
    if required:
        by = {r.get("name"): r for r in runs}
        if any(n not in by for n in required):
            return "pending"
        sel = [by[n] for n in required]
    else:
        sel = runs
    if not sel:
        return "none"
    if any(r.get("status") != "completed" for r in sel):
        return "pending"
    return "success" if all(r.get("conclusion") in ("success", "neutral", "skipped") for r in sel) else "failure"


def merge_pr(f: Fleet, st: dict) -> dict:
    """Squash-merge an approved pull request whose checks all passed and whose head is the approved head."""
    s = pr_state(f, st)
    if s.get("state") != "open":
        return {"item": st["id"], "waiting": f"pull request is {s.get('state')}"}
    if s.get("ci") != "success":
        return {"item": st["id"], "waiting": f"CI is {s.get('ci')}"}
    if st.get("approved_head") and s.get("head") != st["approved_head"]:
        return {"item": st["id"], "error": "the pull request's head is not the approved head"}
    code, r = gh(f, "PUT", f"/repos/{tcfg(f)['remote']}/pulls/{st['pr']['number']}/merge",
                 {"merge_method": "squash", "sha": s["head"]})
    if code != 200:
        return {"item": st["id"], "error": f"merge refused: HTTP {code} {str(r)[:200]}"}
    return {"item": st["id"], "merged": (r or {}).get("sha")}
