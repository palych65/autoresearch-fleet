"""Wake-up schedules. The scheduler only wakes an agent; the precheck decides whether there is work, so a wake with
nothing to do costs nothing. Each agent wakes every schedule.wake_minutes at its own minute offset, so they don't all
start together; the tick runs every 15 minutes.

  schedule print [--kind launchd|systemd|cron]   show what would be installed
  schedule write [--kind ...] [--dir D]          write the files (launchd: ~/Library/LaunchAgents by default)
Installing (launchctl bootstrap, systemctl --user enable) is a step you run yourself: see docs/SCHEDULING.md.
"""
from __future__ import annotations

import shlex
import sys
from pathlib import Path

from .config import Fleet

JOB_SH = """#!/bin/bash
# Started by the scheduler. launchd and systemd jobs get no shell profile: everything they need is set here.
set -u
export HOME="{home}"
export PATH="{bindir}:/usr/local/bin:/usr/bin:/bin"
export ARFLEET_ROOT={root}
export ARFLEET_HOME={phome}
export DISABLE_AUTOUPDATER=1
# The subscription token is read by the runner from the private home; nothing may outrank it.
unset ANTHROPIC_API_KEY ANTHROPIC_AUTH_TOKEN CLAUDE_CODE_OAUTH_TOKEN
cd "$ARFLEET_ROOT" || exit 0
exec "{bindir}/arfleet" "$@"
"""


def minutes(wake: int, offset: int) -> list[int]:
    if wake >= 60 or 60 % wake:
        return [offset % 60]
    return sorted({(offset + k * wake) % 60 for k in range(60 // wake)})


def jobs(f: Fleet) -> list[dict]:
    out = [{"name": "tick", "args": ["tick"], "minutes": [0, 15, 30, 45], "every": 15}]
    for i, a in enumerate(f.enabled_agents()):
        sched = f.agent(a).get("schedule") or {}
        wake = int(sched.get("wake_minutes", 60))
        off = int(sched.get("offset_minutes", (7 + 11 * i) % 60))
        out.append({"name": a, "args": ["run", a], "minutes": minutes(wake, off), "every": wake})
    return out


def label(f: Fleet, name: str) -> str:
    return f"org.arfleet.{f.name}.{name}"


def launchd(f: Fleet, job: dict, script: Path) -> str:
    cal = "".join(f"\n      <dict><key>Minute</key><integer>{m}</integer></dict>" for m in job["minutes"])
    if job["every"] > 60 or 60 % job["every"]:
        timing = f"<key>StartInterval</key><integer>{job['every'] * 60}</integer>"
    else:
        timing = f"<key>StartCalendarInterval</key>\n    <array>{cal}\n    </array>"
    args = "".join(f"\n      <string>{x}</string>" for x in [str(script), *job["args"]])
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
  <dict>
    <key>Label</key><string>{label(f, job['name'])}</string>
    <key>ProgramArguments</key>
    <array>{args}
    </array>
    {timing}
    <key>RunAtLoad</key><false/>
    <key>ProcessType</key><string>Background</string>
    <key>LowPriorityIO</key><true/>
    <key>Nice</key><integer>5</integer>
    <key>StandardOutPath</key><string>{f.logs}/launchd-{job['name']}.out</string>
    <key>StandardErrorPath</key><string>{f.logs}/launchd-{job['name']}.err</string>
  </dict>
</plist>
"""


def systemd(f: Fleet, job: dict, script: Path) -> dict:
    name = f"arfleet-{f.name}-{job['name']}"
    cal = ",".join(f"{m:02d}" for m in job["minutes"])
    service = (f"[Unit]\nDescription=arfleet {f.name} {job['name']}\n\n[Service]\nType=oneshot\n"
               f"ExecStart={shlex.quote(str(script))} {' '.join(job['args'])}\nNice=5\nIOSchedulingClass=idle\n")
    timer = (f"[Unit]\nDescription=arfleet {f.name} {job['name']} timer\n\n[Timer]\nOnCalendar=*-*-* *:{cal}:00\n"
             f"Persistent=false\n\n[Install]\nWantedBy=timers.target\n")
    return {f"{name}.service": service, f"{name}.timer": timer}


def cron(f: Fleet, job: dict, script: Path) -> str:
    return f"{','.join(map(str, job['minutes']))} * * * * {shlex.quote(str(script))} {' '.join(job['args'])} >/dev/null 2>&1"


def render(f: Fleet, kind: str | None = None) -> dict:
    kind = kind or ("launchd" if sys.platform == "darwin" else "systemd")
    script = f.home / "bin" / "run_job.sh"
    files = {str(script): JOB_SH.format(home=str(Path.home()), bindir=str(Path(sys.executable).parent),
                                        root=shlex.quote(str(f.root)), phome=shlex.quote(str(f.home)))}
    js = jobs(f)
    if kind == "launchd":
        for j in js:
            files[f"~/Library/LaunchAgents/{label(f, j['name'])}.plist"] = launchd(f, j, script)
    elif kind == "systemd":
        for j in js:
            for k, v in systemd(f, j, script).items():
                files[f"~/.config/systemd/user/{k}"] = v
    elif kind == "cron":
        files["crontab (add these lines with crontab -e)"] = "\n".join(cron(f, j, script) for j in js) + "\n"
    else:
        raise SystemExit("kind must be launchd, systemd or cron")
    return files


def write(f: Fleet, kind: str | None = None, dest: str | None = None) -> list[str]:
    written = []
    for name, text in render(f, kind).items():
        if name.startswith("crontab"):
            continue
        p = Path(name).expanduser()
        if dest and not name.endswith("run_job.sh"):
            p = Path(dest).expanduser() / p.name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        if p.name == "run_job.sh":
            p.chmod(0o755)
        written.append(str(p))
    return written
