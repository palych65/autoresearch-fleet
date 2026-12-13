"""The static check of instructions against allowlists (rung 3 of the trust ladder), run by `arfleet config check`.

Every `arfleet ...` command an agent's INSTRUCTIONS.md names in backticks must be a real sub-command, allowed by that
agent's claude-settings.json, and not denied. A mismatch is a refusal waiting to happen in a live run.

The matching follows Claude Code's Bash rules: `Bash(prefix:*)` matches the prefix alone or followed by a space and
anything; `Bash(exact)` matches exactly. Deny rules win.
"""
from __future__ import annotations

import json
import re


def bash_rules(rules) -> list[tuple[str, bool]]:
    out = []
    for r in rules or []:
        m = re.fullmatch(r"Bash\((.*)\)", r)
        if m:
            body = m.group(1)
            out.append((body[:-2], True) if body.endswith(":*") else (body, False))
    return out


def matches(rule: tuple[str, bool], cmd: str) -> bool:
    prefix, wildcard = rule
    return (cmd == prefix or cmd.startswith(prefix + " ")) if wildcard else cmd == prefix


def instructed(text: str) -> list[str]:
    return sorted({re.sub(r"\s+", " ", m.group(1)).strip() for m in re.finditer(r"`(arfleet [^`]+)`", text)})


def probe(cmd: str) -> str:
    """A concrete command for a documented form: placeholders filled, optional parts dropped, options cut."""
    c = re.sub(r"\[.*?\]", "", cmd)
    c = re.sub(r"<[^>]+>", "x", c)
    c = re.split(r"\s--?[a-z]", c)[0]
    return " ".join(c.split())


def real_subcommand(cmd: str, parser) -> bool:
    words = cmd.split()[1:]
    sub = parser._subparsers._group_actions[0].choices
    if not words or words[0] not in sub:
        return False
    nested = [a for a in sub[words[0]]._actions if isinstance(getattr(a, "choices", None), dict)]
    if nested:
        return len(words) > 1 and words[1] in nested[0].choices
    return True


def check_commands(fleet, agents=None) -> list[str]:
    from .cli import build
    parser, problems = build(), []
    for a in agents or fleet.enabled_agents():
        ins, st = fleet.agents_dir / a / "INSTRUCTIONS.md", fleet.agents_dir / a / "claude-settings.json"
        if not (ins.exists() and st.exists()):
            continue
        try:
            perms = json.loads(st.read_text()).get("permissions") or {}
        except ValueError:
            continue
        allow, deny = bash_rules(perms.get("allow")), bash_rules(perms.get("deny"))
        for c in instructed(ins.read_text()):
            p = probe(c)
            if not real_subcommand(p, parser):
                problems.append(f"{a}: `{c}` is not an arfleet sub-command")
            elif not any(matches(r, p) for r in allow):
                problems.append(f"{a}: `{c}` is in its instructions but not in its allowlist")
            elif any(matches(r, p) for r in deny):
                problems.append(f"{a}: `{c}` is in its instructions but denied")
    return problems
