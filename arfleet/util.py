"""Small helpers shared by every module: JSON files, time, refusals and output."""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import sys
from pathlib import Path

EM_DASH = "\u2014"


class Refused(SystemExit):
    """A command refused with a reason. Exit code 1 (or the given code); the reason goes to stderr."""

    def __init__(self, msg: str, code: int = 1):
        super().__init__(code)
        self.msg = msg


def refuse(msg: str, code: int = 1):
    raise Refused(msg, code)


def now() -> dt.datetime:
    fake = os.environ.get("ARFLEET_NOW")          # tests and replays pin the clock
    if fake:
        return dt.datetime.fromisoformat(fake)
    return dt.datetime.now().replace(microsecond=0)


def iso(t: dt.datetime | None = None) -> str:
    return (t or now()).isoformat(timespec="seconds")


def today() -> str:
    return now().date().isoformat()


def isoweek(d: dt.date | None = None) -> str:
    d = d or now().date()
    y, w, _ = d.isocalendar()
    return f"{y}-W{w:02d}"


def parse_iso(s: str | None) -> dt.datetime | None:
    if not s:
        return None
    try:
        return dt.datetime.fromisoformat(str(s))
    except ValueError:
        return None


def hhmm(s, default: str = "00:00") -> tuple[int, int]:
    try:
        h, m = map(int, str(s or default).split(":"))
        return h, m
    except ValueError:
        h, m = map(int, default.split(":"))
        return h, m


def load_json(p, default=None):
    try:
        return json.loads(Path(p).read_text())
    except (OSError, json.JSONDecodeError):
        return default


def save_json(p, data) -> None:
    """Write atomically: a reader never sees half a file."""
    p = Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + f".tmp{os.getpid()}")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    os.replace(tmp, p)


def out(obj) -> None:
    print(json.dumps(obj, indent=2, ensure_ascii=False))


def slug(s: str, n: int = 40) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", str(s).lower()).strip("-")
    return (s[:n].rstrip("-")) or "item"


def inside(path, base: Path) -> Path | None:
    """path (relative to base's parent root, or absolute) resolved, if it lies inside base; else None."""
    p = Path(path)
    try:
        p = p.resolve()
        b = Path(base).resolve()
    except OSError:
        return None
    return p if (p == b or b in p.parents) else None


def warn(msg: str) -> None:
    print(f"warning: {msg}", file=sys.stderr)
