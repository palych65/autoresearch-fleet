"""Running commands the fleet does not trust: code from an agent's branch, the metric, the guard, the tests.

Every such command is named in fleet.json `commands` (agents can't edit it, so they can't introduce a new command), is
run without a shell, and runs sandboxed: no network, writes only to a temporary folder (and any folder the caller names),
no reads of the fleet's private home (secrets, the holdout, logs), the user's SSH keys or git credentials.

  macOS: sandbox-exec (deprecated by Apple but still shipped and working; it is what the reference fleet used)
  Linux: bubblewrap (bwrap) when installed
  sandbox "none" in fleet.json runs unsandboxed, for a trusted target only; "auto" refuses when no sandbox exists.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from .util import refuse

ALWAYS_DENY_READ = ("~/.ssh", "~/.aws", "~/.config/gh", "~/.git-credentials", "~/.netrc", "~/.gnupg", "~/.claude")


def kind(setting: str = "auto") -> str:
    if setting == "none":
        return "none"
    if sys.platform == "darwin" and Path("/usr/bin/sandbox-exec").exists():
        return "macos"
    if shutil.which("bwrap"):
        return "bwrap"
    if setting in ("macos", "bwrap"):
        refuse(f"sandbox '{setting}' is not available on this machine")
    refuse("no sandbox available (sandbox-exec on macOS, bwrap on Linux). Install one, or set \"sandbox\": \"none\" "
           "in fleet.json if you trust the target's code and every branch an agent writes")


def _q(p) -> str:
    p = Path(os.path.expanduser(str(p)))
    try:
        p = p.resolve()
    except OSError:
        pass
    return '"' + str(p).replace("\\", "\\\\").replace('"', '\\"') + '"'


def macos_profile(tmp: Path, writable=(), deny_read=(), allow_read=()) -> str:
    w = " ".join(f"(subpath {_q(p)})" for p in [tmp, *writable])
    r = " ".join(f"(subpath {_q(p)})" for p in deny_read)
    a = " ".join(f"(subpath {_q(p)})" for p in allow_read)
    prof = ["(version 1)", "(allow default)", "(deny network*)", "(deny file-write*)",
            f'(allow file-write* {w} (literal "/dev/null") (literal "/dev/zero") (literal "/dev/dtracehelper") '
            f'(regex #"^/dev/fd/") (regex #"^/dev/tty"))']
    if r:
        prof.append(f"(deny file-read* {r})")
    if a:                       # later rules win: a holdout folder inside the denied private home
        prof.append(f"(allow file-read* {a})")
    return "\n".join(prof) + "\n"


def bwrap_args(tmp: Path, writable=(), deny_read=(), allow_read=()) -> list[str]:
    args = ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--unshare-net", "--die-with-parent",
            "--bind", str(tmp), str(tmp)]
    for p in writable:
        args += ["--bind", str(p), str(p)]
    for p in deny_read:
        p = Path(os.path.expanduser(str(p)))
        if p.exists() and p.is_dir():
            args += ["--tmpfs", str(p)]
    for p in allow_read:
        args += ["--ro-bind", str(p), str(p)]
    return args


def run(argv: list[str], cwd, setting="auto", timeout=1800, writable=(), deny_read=(), allow_read=(),
        env_extra=None, stdin: str | None = None) -> tuple[int, str, str]:
    """Run argv sandboxed. Returns (exit code, stdout, stderr); 124 on timeout."""
    k = kind(setting)
    tmp = Path(tempfile.mkdtemp(prefix="arfleet-sbx-"))
    env = {"PATH": os.environ.get("ARFLEET_SANDBOX_PATH", f"{Path(sys.executable).parent}:/usr/local/bin:/usr/bin:/bin"),
           "HOME": str(tmp), "TMPDIR": str(tmp) + "/", "LANG": "en_GB.UTF-8", "NO_COLOR": "1",
           "PYTHONDONTWRITEBYTECODE": "1", **(env_extra or {})}
    deny = [*ALWAYS_DENY_READ, *deny_read]
    try:
        if k == "macos":
            prof = tmp / "profile.sb"
            prof.write_text(macos_profile(tmp, writable, deny, allow_read))
            cmd = ["/usr/bin/sandbox-exec", "-f", str(prof), *map(str, argv)]
        elif k == "bwrap":
            cmd = [*bwrap_args(tmp, writable, deny, allow_read), *map(str, argv)]
        else:
            cmd = list(map(str, argv))
        r = subprocess.run(cmd, cwd=str(cwd), input=stdin, capture_output=True, text=True, timeout=timeout, env=env)
        return r.returncode, r.stdout, r.stderr
    except subprocess.TimeoutExpired as e:
        so = e.stdout if isinstance(e.stdout, str) else ""
        return 124, so, f"timed out after {timeout} s"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ------------------------------------------------------------------ named commands (fleet.json "commands")
def expand(argv: list[str], subs: dict) -> list[str]:
    return [re.sub(r"\{(\w+)\}", lambda m: str(subs.get(m.group(1), m.group(0))), a) for a in argv]


def parse_value(text: str, how: str = "last_number"):
    """The number a metric command printed: 'last_number' (the last number on stdout), 'json:<a.b.c>' (a key in JSON on
    stdout), or 'line:<prefix>' (the number after a line's prefix, e.g. 'line:val_bpb:')."""
    how = how or "last_number"
    if how.startswith("json:"):
        import json
        try:
            v = json.loads(text)
        except ValueError:
            return None
        for k in how[5:].split("."):
            v = v.get(k) if isinstance(v, dict) else None
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None
    if how.startswith("line:"):
        pre = how[5:]
        for ln in reversed(text.splitlines()):
            if ln.strip().startswith(pre):
                m = re.search(r"-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?", ln.strip()[len(pre):])
                return float(m.group(0)) if m else None
        return None
    nums = re.findall(r"-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?", text)
    return float(nums[-1]) if nums else None


def run_named(fleet, name: str, cwd, holdout: bool = False, writable=(), subs_extra=None) -> dict:
    """One configured command in the sandbox. {"ok", "code", "value", "tail", "stdout"}; value is the parsed number
    when the command has a "parse" rule. The fleet's private home is unreadable, except the holdout folder when
    holdout=True (only the runner's checks pass holdout=True; no agent command does)."""
    c = (fleet.section("commands") or {}).get(name)
    if not c:
        refuse(f"no command {name!r} in fleet.json commands")
    subs = {"python": sys.executable, "cwd": str(cwd), "work": str(fleet.work),
            "holdout": str(fleet.holdout) if holdout else "/nonexistent-holdout", **(subs_extra or {})}
    argv = expand(c["argv"], subs)
    allow = [fleet.holdout] if holdout and fleet.holdout.exists() else []
    code, so, se = run(argv, cwd, fleet.cfg.get("sandbox", "auto"), int(c.get("timeout", 900)), writable=writable,
                       deny_read=[fleet.home], allow_read=allow, env_extra=c.get("env") or {})
    value = parse_value(so, c.get("parse")) if c.get("parse") else None
    ok = code == 0 and (value is not None or not c.get("parse"))
    return {"ok": ok, "code": code, "value": value, "stdout": so,
            "tail": (so[-1200:] + ("\n" + se[-800:] if se.strip() else ""))}
