#!/usr/bin/env python3
"""A stand-in for the claude CLI in tests and in the README's first dry runs. It never calls a model.

FAKE_CLAUDE_MODE: ok (default) | limit | opus-limit | denied. --version prints a version. With
--output-format stream-json it prints a rate_limit_event (FAKE_CLAUDE_UTIL, default 0.2).
It records its arguments and selected environment in FAKE_CLAUDE_LOG when set.
"""
import json
import os
import sys

args = sys.argv[1:]
if "--version" in args:
    print("2.1.999 (Claude Code)")
    sys.exit(0)
log = os.environ.get("FAKE_CLAUDE_LOG")
if log:
    with open(log, "a") as fh:
        fh.write(json.dumps({"args": args, "agent": os.environ.get("ARFLEET_AGENT"),
                             "token_fd": os.environ.get("CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR"),
                             "token_env": bool(os.environ.get("CLAUDE_CODE_OAUTH_TOKEN")),
                             "api_key": bool(os.environ.get("ANTHROPIC_API_KEY")),
                             "config_dir": os.environ.get("CLAUDE_CONFIG_DIR")}) + "\n")
fmt = args[args.index("--output-format") + 1] if "--output-format" in args else "text"
if fmt == "stream-json":
    u = float(os.environ.get("FAKE_CLAUDE_UTIL", "0.2"))
    print(json.dumps({"type": "system", "subtype": "init"}))
    print(json.dumps({"type": "rate_limit_event", "rate_limit_info": {"status": "allowed", "unifiedWindows": {
        "five_hour": {"utilization": u, "resetsAt": 4102444800}, "seven_day": {"utilization": 0.1, "resetsAt": 4102444800}}}}))
    print(json.dumps({"type": "result", "result": "OK", "is_error": False, "total_cost_usd": 0.0}))
    sys.exit(0)
mode = os.environ.get("FAKE_CLAUDE_MODE", "ok")
if mode == "limit":
    print(json.dumps({"type": "result", "is_error": True, "result": "You've hit your session limit · resets 3:45pm",
                      "total_cost_usd": 0.0, "num_turns": 1}))
    sys.exit(1)
if mode == "opus-limit":
    print(json.dumps({"type": "result", "is_error": True, "result": "You've hit your Opus limit · resets 11pm",
                      "total_cost_usd": 0.0, "num_turns": 1}))
    sys.exit(1)
den = [{"tool_name": "Bash", "tool_input": {"command": "git push"}}] if mode == "denied" else []
print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "Handled nothing; fake run.",
                  "total_cost_usd": 0.42, "num_turns": 3, "permission_denials": den, "session_id": "fake"}))
