"""One headless Claude Code run on a subscription token, and the readings the runner brakes on.

Rules (docs/SUBSCRIPTION-TOKEN.md):
- only the official `claude` binary, pinned (claude.bin, claude.expected_version) with DISABLE_AUTOUPDATER=1;
- never --bare: bare mode ignores CLAUDE_CODE_OAUTH_TOKEN, so a bare run on a subscription fails to authenticate;
- ANTHROPIC_API_KEY and ANTHROPIC_AUTH_TOKEN outrank the token: the runner refuses to start while either is set;
- the agent's own CLAUDE_CONFIG_DIR, never your interactive ~/.claude;
- the token reaches claude through a pipe (CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR) by default, not the environment:
  on macOS another process of the same user can read a process's start-up environment;
- --permission-mode dontAsk and --permission-prompts none on every run: a run with no mode set can start in auto;
- stdin closed: claude -p appends piped stdin to the prompt.
--max-budget-usd is not passed: it isn't enforced on a subscription token, so the runner brakes instead (caps, usage
share, cooldowns).
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import signal
import subprocess
import time
from pathlib import Path

from .config import Fleet, model_family
from .util import load_json, now

TOKEN_VARS = ("CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN",
              "CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR", "CLAUDE_CODE_API_KEY_FILE_DESCRIPTOR")
OUTRANKING = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")
LIMIT_RE = re.compile(r"(hit your (session|weekly|opus|sonnet|fable)? ?limit|usage limit|rate limit reached|limit reached)",
                      re.I)
FAMILY_LIMIT_RE = re.compile(r"hit your (opus|sonnet|fable|haiku) limit", re.I)
RESET_RE = re.compile(r"resets?\s+(?:at\s+)?(?:(\w{3,9})\s+(\d{1,2}),?\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)?", re.I)
MONTHS = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov",
                                      "dec"), 1)}


def claude_bin(f: Fleet) -> str | None:
    b = (f.section("claude").get("bin") or "").strip()
    env = os.environ.get("ARFLEET_CLAUDE_BIN")
    for cand in (env, os.path.expanduser(b) if b else None, str(f.home / "bin" / "claude"), shutil.which("claude")):
        if cand and Path(cand).exists():
            return str(cand)
    return None


def read_token(f: Fleet) -> str | None:
    p = f.home / f.section("claude").get("token_file", "secrets/claude.env")
    if not p.exists():
        return None
    for ln in p.read_text().splitlines():
        if ln.strip().startswith("CLAUDE_CODE_OAUTH_TOKEN="):
            return ln.split("=", 1)[1].strip().strip("'\"") or None
    return None


def preflight(f: Fleet) -> str | None:
    """A reason not to start any Claude run, or None."""
    for v in OUTRANKING:
        if os.environ.get(v):
            return (f"{v} is set in the runner's environment: it would replace the subscription token. Unset it in the "
                    f"scheduler's job script")
    if "--bare" in (f.section("claude").get("extra_args") or []):
        return "claude.extra_args has --bare, which ignores the subscription token"
    exe = claude_bin(f)
    if not exe:
        return "the claude CLI was not found (claude.bin in fleet.json, or <private home>/bin/claude)"
    want = f.section("claude").get("expected_version")
    if want:
        got = cli_version(f, exe)
        if want not in (got or ""):
            return (f"the claude CLI is {got or 'unknown'}, not the pinned {want}: read the changelog, re-run the trust "
                    f"ladder's dry runs on the new version, then update claude.expected_version")
    return None


def cli_version(f: Fleet, exe: str) -> str | None:
    cache = f.home / "cli-version.json"
    d = load_json(cache, {}) or {}
    if d.get("exe") == exe and d.get("day") == now().date().isoformat():
        return d.get("version")
    try:
        r = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL,
                           env={**clean_env(f), "DISABLE_AUTOUPDATER": "1"})
        v = (r.stdout or r.stderr).strip()[:80]
    except (OSError, subprocess.TimeoutExpired):
        return None
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps({"exe": exe, "day": now().date().isoformat(), "version": v}))
    return v


def clean_env(f: Fleet) -> dict:
    env = {k: v for k, v in os.environ.items() if k not in TOKEN_VARS}
    env["CLAUDE_CONFIG_DIR"] = str(f.claude_config)
    env["DISABLE_AUTOUPDATER"] = "1"
    env.pop("CLAUDE_CODE_RETRY_WATCHDOG", None)      # retries 429s for ever under a hard timeout
    return env


def command(f: Fleet, agent: str, prompt: str, model: str | None = None, output="json", effort=True) -> list[str]:
    a = f.agent(agent)
    cmd = [claude_bin(f) or "claude", "-p", prompt, "--model", model or a.get("model", "claude-sonnet-5-5"),
           "--permission-mode", "dontAsk", "--permission-prompts", "none",
           "--settings", str(f.agents_dir / agent / "claude-settings.json"), "--output-format", output]
    if effort and a.get("effort"):
        cmd[5:5] = ["--effort", str(a["effort"])]
    if output == "stream-json":
        cmd.append("--verbose")
    extra = [x for x in (f.section("claude").get("extra_args") or []) if x != "--bare"]
    return cmd + extra + list(a.get("extra_args") or [])


def run(f: Fleet, agent: str, prompt: str, transcript: Path, env_extra: dict | None = None, timeout_s: int = 3600,
        model: str | None = None) -> dict:
    """Start claude -p, wait with a hard timeout (SIGINT, then SIGTERM, then SIGKILL), parse the JSON result.
    Returns {"code", "result" (parsed), "limit": {...} or None, "timed_out"}."""
    transcript.parent.mkdir(parents=True, exist_ok=True)
    env = {**clean_env(f), **(env_extra or {})}
    token, fds = read_token(f), ()
    if token:
        if f.section("claude").get("token_delivery", "fd") == "fd":
            r, w = os.pipe()
            os.write(w, token.encode())
            os.close(w)
            env["CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR"] = str(r)
            fds = (r,)
        else:
            env["CLAUDE_CODE_OAUTH_TOKEN"] = token
    cmd = command(f, agent, prompt, model)
    err = transcript.with_suffix(".err")
    timed_out = False
    with open(transcript, "w") as so, open(err, "w") as se:
        try:
            proc = subprocess.Popen(cmd, cwd=str(f.root), stdin=subprocess.DEVNULL, stdout=so, stderr=se,
                                    start_new_session=True, env=env, pass_fds=fds)
        finally:
            for fd in fds:
                os.close(fd)
        try:
            code = proc.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            timed_out = True
            for sig, wait in ((signal.SIGINT, 20), (signal.SIGTERM, 5), (signal.SIGKILL, 0)):
                if proc.poll() is not None:
                    break
                try:
                    os.killpg(proc.pid, sig)
                except ProcessLookupError:
                    break
                time.sleep(wait)
            code = -1
    if err.exists() and err.stat().st_size == 0:
        err.unlink()
    raw = transcript.read_text(errors="replace")
    res = load_json(transcript, None)
    if not isinstance(res, dict):
        res = {"result": raw[-2000:], "is_error": True}
    text = f"{res.get('result') or ''} {raw[-600:]}"
    lim = limit_info(text, code, res)
    return {"code": code, "result": res, "limit": lim, "timed_out": timed_out}


def limit_info(text: str, code: int, res: dict) -> dict | None:
    """A usage-limit stop: {"family": "all" | "opus" | ..., "until": iso}. None when the run was not stopped by a limit."""
    if not (code != 0 or res.get("is_error")) or not LIMIT_RE.search(text or ""):
        return None
    fam = FAMILY_LIMIT_RE.search(text)
    return {"family": fam.group(1).lower() if fam else "all", "until": parse_reset(text).isoformat(timespec="minutes")}


def parse_reset(text: str, ref: dt.datetime | None = None) -> dt.datetime:
    """'resets 3:45pm', 'resets at 10am', 'resets Dec 14, 9am' -> the next such time. An hour from now when unreadable."""
    ref = ref or now()
    m = RESET_RE.search(text or "")
    if not m:
        return ref + dt.timedelta(hours=1)
    mon, day, h, mi, ap = m.groups()
    h, mi = int(h), int(mi or 0)
    if ap:
        h = h % 12 + (12 if ap.lower() == "pm" else 0)
    if h > 23 or mi > 59:
        return ref + dt.timedelta(hours=1)
    if mon and mon[:3].lower() in MONTHS and day:
        t = ref.replace(month=MONTHS[mon[:3].lower()], day=int(day), hour=h, minute=mi, second=0, microsecond=0)
        if t < ref - dt.timedelta(days=1):
            t = t.replace(year=t.year + 1)
        return t
    t = ref.replace(hour=h, minute=mi, second=0, microsecond=0)
    return t if t > ref else t + dt.timedelta(days=1)


def probe_usage(f: Fleet) -> dict | None:
    """The account's usage windows, read the supported way: one word from a small model through the official binary
    with --output-format stream-json, whose rate_limit_event carries each window's utilization. None when unreadable."""
    probe_agent = next((a for a in f.agents() if f.agent(a).get("enabled")), None)
    if not probe_agent or not claude_bin(f):
        return None
    env = clean_env(f)
    token, fds = read_token(f), ()
    if token:
        r, w = os.pipe()
        os.write(w, token.encode())
        os.close(w)
        env["CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR"] = str(r)
        fds = (r,)
    cmd = command(f, probe_agent, "Reply with the single word OK.", f.section("fleet").get("usage_probe_model"),
                  output="stream-json", effort=False)
    try:
        p = subprocess.run(cmd + ["--max-turns", "1"], cwd=str(f.root), stdin=subprocess.DEVNULL, capture_output=True,
                           text=True, env=env, pass_fds=fds, timeout=180)
        lines = p.stdout.splitlines()
    except (OSError, subprocess.TimeoutExpired):
        lines = []
    finally:
        for fd in fds:
            os.close(fd)
    info = None
    for ln in lines:
        try:
            e = json.loads(ln)
        except ValueError:
            continue
        if isinstance(e, dict) and e.get("type") == "rate_limit_event":
            info = e.get("rate_limit_info") or {}
    if info is None:
        return None
    wins = {k: {"utilization": v.get("utilization"), "resetsAt": v.get("resetsAt")}
            for k, v in (info.get("unifiedWindows") or {}).items() if isinstance(v, dict)}
    if not wins and info.get("rateLimitType"):
        wins = {info["rateLimitType"]: {"utilization": info.get("utilization"), "resetsAt": info.get("resetsAt")}}
    return {"at": now().isoformat(timespec="seconds"), "status": info.get("status"), "windows": wins}


def over_share(reading: dict | None, limit: float, ref: dt.datetime | None = None) -> str | None:
    ref = ref or now()
    for name, w in ((reading or {}).get("windows") or {}).items():
        u, reset = w.get("utilization"), w.get("resetsAt")
        if u is None or float(u) < limit:
            continue
        when = dt.datetime.fromtimestamp(int(reset)) if reset else None
        if when and when <= ref:
            continue
        return (f"the account is at {float(u):.0%} of its {name.replace('_', '-')} limit; the fleet stops at {limit:.0%}"
                + (f" until {when:%a %H:%M}" if when else ""))
    return None


def family(f: Fleet, agent: str) -> str:
    return model_family(f.agent(agent).get("model"))
