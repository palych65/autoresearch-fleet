"""Secret and personal-data scanner. Used on every commit an agent makes and before anything is published.

  arfleet scan <path> [--pii] [--deny-file F] [--json]

Secrets: API keys and tokens of the common providers, private keys, credentials in URLs, .env assignments.
PII (with --pii): email addresses, phone numbers, home-folder paths, and any word in a deny file (one per line: the
names of people, hosts, companies or clients that must never appear). Exit 0 when clean, 1 when something was found.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

SECRET_PATTERNS = {
    "anthropic key": r"\bsk-ant-[A-Za-z0-9_-]{8,}",
    "openai key": r"\bsk-(?:proj-)?[A-Za-z0-9]{20,}",
    "github token": r"\bgh[pousr]_[A-Za-z0-9]{20,}|\bgithub_pat_[A-Za-z0-9_]{20,}",
    "aws key id": r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b",
    "google api key": r"\bAIza[0-9A-Za-z_-]{35}\b",
    "slack token": r"\bxox[abprs]-[A-Za-z0-9-]{10,}",
    "stripe key": r"\b[rs]k_live_[A-Za-z0-9]{16,}",
    "private key": r"-----BEGIN (?:[A-Z]+ )*PRIVATE KEY-----",
    "credential in url": r"[a-z][a-z0-9+.-]*://[^/\s:@'\"]+:[^/\s@'\"]{6,}@",
    "oauth token assignment": r"\b(?i:CLAUDE_CODE_OAUTH_TOKEN|ANTHROPIC_API_KEY|GITHUB_TOKEN|AWS_SECRET_ACCESS_KEY|"
                              r"SMTP_PASSWORD)\s*=\s*['\"]?[A-Za-z0-9_./+=-]{12,}",
    "jwt": r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}",
    "long hex id": r"\b[0-9a-f]{32}\b",
}
PII_PATTERNS = {
    "email address": r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}",
    # a separator or a leading + is required, so timestamps and ids are not phone numbers
    "phone number": r"(?<![\w.])(?:\+\d{1,3}[\s-]?\(?\d{2,4}\)?[\s-]?\d{3,4}[\s-]?\d{3,4}|\(?0\d{2,4}\)?[\s-]\d{3,4}[\s-]\d{3,4})(?![\w.])",
    "home path": r"/Users/[A-Za-z0-9._-]+|/home/[A-Za-z0-9._-]+|C:\\\\Users\\\\[A-Za-z0-9._-]+",
}
# Placeholders that look like PII but are not (documentation examples). Matched case-insensitively.
ALLOW = ("you@example.com", "human@example.com", "fleet@example.com", "noreply@example.com", "name@example.com",
         "/Users/you", "/home/you", "/Users/<you>", "/home/<you>", "noreply@anthropic.com", "git@github.com",
         "x-access-token:{token}@")
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".mypy_cache", ".pytest_cache"}
TEXT_LIMIT = 2 * 1024 * 1024

SECRET_RE = re.compile("|".join(f"(?:{p})" for k, p in SECRET_PATTERNS.items() if k != "long hex id"))


def has_secret(text: str) -> bool:
    return bool(SECRET_RE.search(text or ""))


def files_under(root: Path):
    root = Path(root)
    if root.is_file():
        yield root
        return
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for fn in filenames:
            yield Path(dirpath) / fn


def scan(root, pii: bool = False, deny_words=(), allow=ALLOW) -> list[dict]:
    pats = dict(SECRET_PATTERNS)
    if pii:
        pats.update(PII_PATTERNS)
    compiled = {k: re.compile(v) for k, v in pats.items()}
    deny = [w for w in (x.strip() for x in deny_words) if w and not w.startswith("#")]
    deny_re = [(w, re.compile(r"(?<![A-Za-z0-9])" + re.escape(w) + r"(?![A-Za-z0-9])", re.I)) for w in deny]
    allow_l = [a.lower() for a in allow]
    found = []
    root = Path(root)
    for p in files_under(root):
        try:
            if p.stat().st_size > TEXT_LIMIT:
                continue
            text = p.read_text(errors="strict")
        except (UnicodeDecodeError, OSError):
            continue
        relp = str(p.relative_to(root)) if root.is_dir() else p.name
        for i, line in enumerate(text.splitlines(), 1):
            for k, rx in compiled.items():
                for m in rx.finditer(line):
                    s = m.group(0)
                    if any(s.lower() in a or a in s.lower() for a in allow_l):
                        continue
                    if k == "long hex id" and re.search(r"sha|commit|hash|digest", line, re.I):
                        continue
                    found.append({"file": relp, "line": i, "kind": k, "match": redact(s)})
            for w, rx in deny_re:
                if rx.search(line):
                    found.append({"file": relp, "line": i, "kind": "deny-list word", "match": redact(w)})
    return found


def redact(s: str) -> str:
    s = str(s)
    return s if len(s) <= 8 else s[:4] + "..." + s[-2:]
