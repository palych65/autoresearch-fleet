"""The fleet's configuration (fleet.json at the fleet root) and the checks that catch a bad one before it runs.

One fleet = one root folder (the shared area agents work in) plus one private home outside it (secrets, the hidden
holdout, locks, logs, the agents' Claude config). Agents can read the root, never the private home.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

from .util import load_json, refuse

ROLES = ("orchestrator", "researcher", "spec-writer", "reviewer", "engineer", "validator", "reporter")

DEFAULTS = {
    "fleet": {
        "max_parallel": 1,               # Claude runs at once across the fleet (run slots)
        "max_runs_per_day": 24,          # must equal the sum of the agents' caps (see check_caps)
        "weekly_budget_usd": 0,          # notional: the sum of total_cost_usd estimates; 0 = no weekly brake
        "max_account_utilization": 0.75, # idle while any usage window of the account is at or over this share
        "usage_probe_minutes": 20,
        "usage_probe_model": "claude-haiku-5-5",
        "max_review_rounds": 3,
        "stuck_tries": 3,
        "max_ideas_per_agent_per_day": 10,
        "max_backlog": 40,               # open ideas (IDEA + LATER) before agents' new ideas are refused
        "human_change_pct": 25,          # a MEASURED benchmark move beyond this waits for the human
        "human_change_abs": 0,           # ... and only if it also moves more than this in absolute terms
        "undeclared_move_pct": 10,
        "score_drop_tolerance": 0.0,
        "stuck_days": {"IDEA": 7, "SPEC": 7, "SPEC_REVIEW": 3, "BUILD": 7, "EXPERIMENT": 3, "CHECKS": 1,
                       "VALIDATION": 3, "CODE_REVIEW": 3, "READY": 3, "APPROVED": 2, "PR_OPEN": 7, "BLOCKED": 3,
                       "ERROR": 2, "HUMAN": 7},
    },
    "pipeline": {"spec_review": True, "validation": True, "code_review": True, "dependency_ready": "MERGED",
                 "human_final_kinds": [], "spec_sections": ["Summary", "Change", "Evidence", "Method",
                                                            "Expected effect", "Test plan", "Gates", "References"]},
    # decide_gates: gates the orchestrator decides at DECIDE instead of the human: any of new_dependency,
    # changes_public_interface, measured_change, review_deadlock, validation_concern. Never a licence, a paid service,
    # an account or a key.
    "orchestrator_powers": {"set_goals": True, "approve_ready": False, "merge_when_ci_passes": False,
                            "decide_gates": []},
    "experiment": {"iterations_per_run": 8, "budget": 25, "plateau_after": 5, "max_plateaus": 2,
                   "min_improvement": 0.0},
    "goals": {"measure_every_hours": 6, "plateau_window": 5},
    "target": {"path": "target", "main": "main", "remote": None, "branch_prefix": "fleet/",
               "forbidden_paths": ["^\\.github/", "(^|/)node_modules/", "^bench/"], "max_file_mb": 5,
               "doc_paths": ["^docs/", "\\.md$", "^README", "^LICENSE", "^CHANGELOG"], "build_paths": ["^scripts/"],
               "known_hosts": ["github.com", "doi.org"]},
    "sandbox": "auto",
    "claude": {"bin": None, "expected_version": None, "token_file": "secrets/claude.env", "token_delivery": "fd",
               "extra_args": []},
    "commands": {},
    "metrics": {},
    "guards": {},
    "checks": ["branch", "paths", "secrets", "guard", "bench", "domains", "house_style"],
    "research": {"literature": {"days": [1, 4], "queries": [], "per_query": 8, "papers_per_run": 6},
                 "market": {"competitors_per_run": 1}, "saturation_window": 3,
                 "saturation_min_new": 2,
                 # standing research questions the orchestrator keeps open in work/research/QUESTIONS.md; between
                 # literature scans the researcher takes turns between competitors and one question, at most every
                 # between_hours, searching papers from the last lookback_years
                 "questions_min": 3, "questions_max": 8, "lookback_years": 3, "between_hours": 3},
    # the research lab (arfleet/lab.py): samples is a JSON list of {"id", "input", "output"} the lab compares on
    "lab": {"max_runs": 12, "max_open": 2, "min_report_chars": 600, "samples": None},
    "report": {"to": None, "every_hours": 24, "at": "18:00", "smtp": None},
    "agents": {},
}

# Powers an orchestrator can never be given, whatever the config says (checked by check_config and by the code).
NEVER_POWERS = ("deploy", "release", "publish", "spend", "money", "keys", "credentials", "licence", "license",
                "accounts", "sign_up", "change_gates")


def deep_merge(base: dict, over: dict) -> dict:
    outd = dict(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(outd.get(k), dict):
            outd[k] = deep_merge(outd[k], v)
        else:
            outd[k] = v
    return outd


def model_family(model: str | None) -> str:
    m = str(model or "").lower()
    for fam in ("fable", "opus", "sonnet", "haiku"):
        if fam in m:
            return fam
    return m or "unknown"


class Fleet:
    """Paths and settings of one fleet. root = the folder holding fleet.json."""

    def __init__(self, root: str | os.PathLike | None = None):
        root = root or os.environ.get("ARFLEET_ROOT") or Path.cwd()
        self.root = Path(root).resolve()
        self.file = self.root / "fleet.json"
        raw = load_json(self.file, None)
        if raw is None:
            refuse(f"no fleet.json in {self.root} (run: arfleet init <folder>, or set ARFLEET_ROOT)")
        self.raw = raw
        self.cfg = deep_merge(DEFAULTS, raw)
        ph = os.environ.get("ARFLEET_HOME") or self.cfg.get("private_home") or f"~/.arfleet/{self.name}"
        self.home = Path(os.path.expanduser(ph)).resolve()

    # ---------------------------------------------------------------- names and settings
    @property
    def name(self) -> str:
        return str(self.raw.get("name") or self.root.name)

    def section(self, key: str) -> dict:
        return self.cfg.get(key) or {}

    def agent(self, name: str) -> dict:
        return (self.cfg.get("agents") or {}).get(name) or {}

    def agents(self) -> list[str]:
        return list((self.cfg.get("agents") or {}).keys())

    def enabled_agents(self) -> list[str]:
        return [a for a in self.agents() if self.agent(a).get("enabled")]

    def role(self, name: str) -> str:
        return self.agent(name).get("role") or name

    # ---------------------------------------------------------------- the shared area (agents may read)
    @property
    def work(self) -> Path:
        return self.root / "work"

    @property
    def items_dir(self) -> Path:
        return self.work / "items"

    @property
    def target(self) -> Path:
        return (self.root / self.section("target").get("path", "target")).resolve()

    @property
    def worktrees(self) -> Path:
        return self.root / "worktrees"

    @property
    def agents_dir(self) -> Path:
        return self.root / "agents"

    # ---------------------------------------------------------------- the private home (agents may not read)
    @property
    def state_file(self) -> Path:
        return self.home / "state.json"

    @property
    def locks(self) -> Path:
        return self.home / "locks"

    @property
    def logs(self) -> Path:
        return self.home / "logs"

    @property
    def holdout(self) -> Path:
        return self.home / "holdout"

    @property
    def secrets(self) -> Path:
        return self.home / "secrets"

    @property
    def claude_config(self) -> Path:
        return self.home / "claude-config"

    @property
    def outbox(self) -> Path:
        return self.home / "outbox"


# -------------------------------------------------------------------- checks
def check_caps(cfg: dict) -> list[str]:
    """The per-agent daily caps of the enabled agents must add up to the fleet's cap. Lesson: raising the fleet cap alone
    did nothing, because every agent still stopped at its own cap. Returns problems (empty = fine)."""
    fleet_cap = int((cfg.get("fleet") or {}).get("max_runs_per_day", 0))
    agents = cfg.get("agents") or {}
    caps = {a: int(v.get("max_runs_per_day", 1)) for a, v in agents.items() if v.get("enabled")}
    total = sum(caps.values())
    if not caps:
        return []
    if total < fleet_cap:
        return [f"the enabled agents' daily caps add up to {total}, below the fleet cap of {fleet_cap}: the fleet can never "
                f"use its cap. Raise the agents' caps (or lower the fleet's) so they add up to {fleet_cap}"]
    if total > fleet_cap:
        return [f"the enabled agents' daily caps add up to {total}, above the fleet cap of {fleet_cap}: the agents that "
                f"wake first will starve the others. Make them add up to {fleet_cap}"]
    return []


def check_settings_file(path: Path) -> list[str]:
    """An agent's claude-settings.json: dontAsk, no Bash(*), no apiKeyHelper, Write and Edit rules in pairs."""
    probs = []
    d = load_json(path, None)
    if d is None:
        return [f"{path}: missing or not JSON"]
    if "apiKeyHelper" in d:
        probs.append(f"{path}: apiKeyHelper would replace the subscription token; remove it")
    perms = d.get("permissions") or {}
    if perms.get("defaultMode") != "dontAsk":
        probs.append(f"{path}: permissions.defaultMode must be dontAsk")
    allow, deny = perms.get("allow") or [], perms.get("deny") or []
    for rule in allow:
        if rule in ("Bash", "Bash(*)", "Bash(:*)") or rule.startswith("Bash(* "):
            probs.append(f"{path}: '{rule}' allows any command; allow by sub-command")
        if "--bare" in rule:
            probs.append(f"{path}: '{rule}' names --bare, which ignores the subscription token")
    for lst, name in ((allow, "allow"), (deny, "deny")):
        writes = {r[6:-1] for r in lst if r.startswith("Write(") and r.endswith(")")}
        edits = {r[5:-1] for r in lst if r.startswith("Edit(") and r.endswith(")")}
        for w in sorted(writes ^ edits):
            probs.append(f"{path}: {name} has Write or Edit for {w} without its twin")
    return probs


def check_config(fleet: Fleet) -> dict:
    """Errors stop the runner; warnings are printed. Run by `arfleet config check` and before every run."""
    cfg, errors, warnings = fleet.cfg, [], []
    warnings += check_caps(cfg)
    agents = cfg.get("agents") or {}
    fam = {a: model_family(v.get("model")) for a, v in agents.items()}
    by_role = {}
    for a, v in agents.items():
        by_role.setdefault(v.get("role") or a, []).append(a)
    for rv in by_role.get("reviewer", []):
        for producer_role in ("engineer", "spec-writer"):
            for p in by_role.get(producer_role, []):
                if agents[rv].get("enabled") and agents[p].get("enabled") and fam[rv] == fam[p]:
                    errors.append(f"{rv} and {p} are both on the {fam[rv]} family: the reviewer must be on another "
                                  f"model family to be independent")
    for a, v in agents.items():
        if a not in ("_note",) and not re.fullmatch(r"[a-z][a-z0-9-]{1,30}", a):
            errors.append(f"agent name {a!r}: lower case letters, digits and dashes")
        role = v.get("role") or a
        if role not in ROLES:
            errors.append(f"{a}: role {role!r} is not one of {', '.join(ROLES)}")
        if v.get("enabled"):
            d = fleet.agents_dir / a
            for f in ("INSTRUCTIONS.md", "prompt.md", "claude-settings.json"):
                if not (d / f).exists():
                    errors.append(f"{a}: {d / f} is missing")
            if (d / "claude-settings.json").exists():
                errors += check_settings_file(d / "claude-settings.json")
        if model_family(v.get("model")) == "fable":
            warnings.append(f"{a}: a Fable model; probe it headless first (arfleet doctor): some accounts ask a consent "
                            f"question nobody can answer in a headless run, and an old pinned CLI warns about the name")
        if not str(v.get("model") or "").startswith("claude-") and v.get("enabled"):
            warnings.append(f"{a}: pin a full model id (claude-...), not an alias")
    for p, on in (cfg.get("orchestrator_powers") or {}).items():
        if on and p != "decide_gates" and any(n in p.lower() for n in NEVER_POWERS):
            errors.append(f"orchestrator_powers.{p}: deploy, money, keys, accounts, licences and gate changes are never "
                          f"an agent's power")
    dg = (cfg.get("orchestrator_powers") or {}).get("decide_gates") or []
    allowed_dg = {"new_dependency", "changes_public_interface", "measured_change", "review_deadlock", "validation_concern"}
    for g in dg:
        if g not in allowed_dg:
            errors.append(f"orchestrator_powers.decide_gates: {g!r} is not a gate the orchestrator may decide "
                          f"({', '.join(sorted(allowed_dg))}; never a licence, a paid service, an account or a key)")
    if "--bare" in (cfg.get("claude") or {}).get("extra_args", []):
        errors.append("claude.extra_args: --bare ignores the subscription token; never use it")
    from .lint import check_commands
    errors += check_commands(fleet)
    cmds = cfg.get("commands") or {}
    for kind in ("metrics", "guards"):
        for name, m in (cfg.get(kind) or {}).items():
            for key in ("command", "holdout_command"):
                if m.get(key) and m[key] not in cmds:
                    errors.append(f"{kind}.{name}.{key}: no command {m[key]!r} in commands")
    for name, c in cmds.items():
        argv = c.get("argv")
        if not isinstance(argv, list) or not argv or not all(isinstance(x, str) for x in argv):
            errors.append(f"commands.{name}.argv must be a list of strings (no shell)")
    return {"ok": not errors, "errors": errors, "warnings": warnings}


def load(root=None) -> Fleet:
    return Fleet(root)


def dump(cfg: dict) -> str:
    return json.dumps(cfg, indent=2, ensure_ascii=False) + "\n"
