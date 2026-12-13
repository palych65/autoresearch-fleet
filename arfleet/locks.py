"""Three locks, all mkdir-based (atomic on every local file system) with the holder's pid inside, so a lock left by a
dead process is cleared instead of blocking the fleet for ever.

  AgentLock   never two runs of the same agent
  RunSlot     at most N Claude runs at once across the fleet
  FleetLock   one writer at a time on the items (the state machine)
"""
from __future__ import annotations

import os
import shutil
import time
from pathlib import Path

from .util import refuse


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:          # someone else's live process
        return True
    except OSError:
        return False


class DirLock:
    """mkdir lock. acquire() returns True or False; a stale lock (dead pid, or no pid after `grace` seconds) is removed."""

    def __init__(self, path: Path, grace: float = 30.0):
        self.dir = Path(path)
        self.held = False
        self.grace = grace

    def acquire(self) -> bool:
        self.dir.parent.mkdir(parents=True, exist_ok=True)
        for _ in range(2):
            try:
                self.dir.mkdir()
            except FileExistsError:
                pid_file = self.dir / "pid"
                try:
                    pid = int(pid_file.read_text())
                except (OSError, ValueError):
                    try:
                        age = time.time() - self.dir.stat().st_mtime
                    except OSError:
                        continue
                    if age < self.grace:          # being created right now
                        return False
                    shutil.rmtree(self.dir, ignore_errors=True)
                    continue
                if _alive(pid):
                    return False
                shutil.rmtree(self.dir, ignore_errors=True)
                continue
            (self.dir / "pid").write_text(str(os.getpid()))
            self.held = True
            return True
        return False

    def release(self) -> None:
        if self.held:                    # a skipped start must never remove the running holder's lock
            shutil.rmtree(self.dir, ignore_errors=True)
            self.held = False

    def __enter__(self):
        return self if self.acquire() else None

    def __exit__(self, *exc):
        self.release()


class AgentLock(DirLock):
    def __init__(self, locks: Path, agent: str):
        super().__init__(Path(locks) / f"agent-{agent}")


class RunSlot:
    """One of `n` slots; waits up to `wait_s` seconds, polling every `poll_s`. acquire() -> bool."""

    def __init__(self, locks: Path, n: int, wait_s: float = 1800, poll_s: float = 30):
        self.locks, self.n, self.wait_s, self.poll_s = Path(locks), max(1, int(n)), wait_s, poll_s
        self.held: DirLock | None = None

    def acquire(self) -> bool:
        t0 = time.time()
        while True:
            for i in range(self.n):
                lk = DirLock(self.locks / f"slot-{i}")
                if lk.acquire():
                    self.held = lk
                    return True
            if time.time() - t0 >= self.wait_s:
                return False
            time.sleep(self.poll_s)

    def release(self) -> None:
        if self.held:
            self.held.release()
            self.held = None


class FleetLock(DirLock):
    """The items' write lock. Waits up to `wait_s` seconds, then refuses (exit 3)."""

    def __init__(self, work: Path, wait_s: float = 120):
        super().__init__(Path(work) / ".fleet-lock")
        self.wait_s = wait_s

    def __enter__(self):
        t0 = time.time()
        while not self.acquire():
            if time.time() - t0 > self.wait_s:
                refuse("the items are locked by another process; try again shortly", 3)
            time.sleep(0.2)
        return self
