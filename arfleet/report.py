"""The reporter's data and its send command. The human hears about three things only: what was researched, what was
newly built, and issues (decisions waiting, items blocked or in error, goals stalled, usage pauses, refused commands).

  data [--since ISO]     the numbers for a report (JSON), also in the reporter's context
  send <file>            send work/reports/<date>.md to report.to: by SMTP when report.smtp is set (password from the
                         private home), otherwise into the private outbox. The recipient is fixed in fleet.json; the
                         command takes no address. The file must have exactly the sections ## Researched, ## Built and
                         ## Issues, so a report can't turn into anything else.
  stats                  hours spent in each stage, from the item histories (where items wait, not where agents work)
"""
from __future__ import annotations

import re
import smtplib
import ssl
import statistics
from email.message import EmailMessage

from .config import Fleet
from .util import EM_DASH, iso, load_json, parse_iso, refuse

SECTIONS = ("Researched", "Built", "Issues")
BUILT_STAGES = ("READY", "APPROVED", "PR_OPEN", "MERGED", "DONE")


def data(f: Fleet, since: str | None = None) -> dict:
    from . import items as I, ledger, research, runner
    since = since or "0000"
    from . import lab
    researched = [{"insight": r["id"], "mode": r["mode"], "problem": r["problem"], "confidence": r["confidence"]}
                  for r in research.load_insights(f) if r.get("at", "") > since and r["classification"] != "duplicate"]
    for h in lab.hyps(f):
        if h.get("at", "") > since:
            researched.append({"hypothesis": h["id"], "claim": h["claim"], "status": h["status"]})
    for L in lab.cmd_list(f):
        c = L.get("closed") or {}
        if c.get("at", "") > since:
            researched.append({"lab": L["lab"], "claim": L["claim"], "verdict": c.get("verdict"), "runs": L["runs"]})
    cards = []
    for p in sorted((f.work / "research").rglob("*.md")) if (f.work / "research").exists() else []:
        if p.stat().st_mtime > (parse_iso(since).timestamp() if parse_iso(since) else 0) and p.name not in ("QUEUE.md",):
            cards.append(str(p.relative_to(f.root)))
    built, issues = [], []
    for st in I.all_items(f):
        moves = [h for h in st["history"] if h.get("at", "") > since]
        landed = [h for h in moves if h.get("to") in BUILT_STAGES]
        if landed:
            exp = st.get("experiment") or {}
            built.append({"item": st["id"], "title": st["title"], "stage": st["stage"], "by": landed[-1]["by"],
                          **({"experiment": f"{exp.get('metric')}: {exp.get('baseline')} -> {exp.get('best')}"}
                             if exp else {})})
        if st["stage"] in ("ERROR", "BLOCKED", "HUMAN") or (st["stage"] == "READY" and
                                                             not f.section("orchestrator_powers").get("approve_ready")):
            why = (st.get("park") or {}).get("reasons") or [(st.get("blocked") or {}).get("detail")] or []
            issues.append({"item": st["id"], "title": st["title"], "stage": st["stage"],
                           "why": "; ".join(x for x in why if x)[:300] or st["history"][-1].get("note", "")[:300],
                           "since": st.get("stage_since"), "commands": commands_for(st)})
    for g in ledger.summary(f):
        if g["status"] in ("blocked",) or g.get("plateau") or g.get("overdue"):
            why = "plateau" if g.get("plateau") else "overdue" if g.get("overdue") else g["status"]
            issues.append({"goal": g["id"], "title": g["title"], "why": why, "units_remaining": g["units_remaining"]})
    notices = []
    for p in sorted(f.outbox.glob("notice-*.md")) if f.outbox.exists() else []:
        if p.stat().st_mtime > (parse_iso(since).timestamp() if parse_iso(since) else 0):
            notices.append(p.read_text()[:300])
    issues += [{"notice": n} for n in notices]
    rr = runner.runs(f, since[:10] if since != "0000" else None)
    if rr["refused"]:
        issues.append({"refused_commands": rr["refused"], "examples": [c for r in rr["runs"] for c in r["refused_calls"]][:5]})
    return {"since": since, "researched": researched, "research_files": cards[:20], "built": built, "issues": issues,
            "goals": ledger.summary(f), "runs": len(rr["runs"]),
            "cost_usd": round(sum(r["cost_usd"] for r in rr["runs"]), 2)}


def commands_for(st: dict) -> list[str]:
    i = st["id"]
    if st["stage"] == "READY":
        return [f"arfleet human {i} approve --note \"<why>\"", f"arfleet human {i} decline --note \"<why>\""]
    if st["stage"] == "HUMAN":
        nxt = (st.get("park") or {}).get("on_approve")
        return [f"arfleet human {i} approve --note \"<why>\"" + (f"   (goes to {nxt})" if nxt else ""),
                f"arfleet human {i} decline --note \"<why>\"", f"arfleet human {i} resume --to <STAGE> --note \"<why>\""]
    if st["stage"] == "BLOCKED":
        return [f"arfleet human {i} unblock --note \"<what you did>\"", f"arfleet human {i} done --note \"<how>\""]
    return [f"arfleet items show {i}"]


def check_report(text: str) -> str | None:
    heads = re.findall(r"^## (.+?)\s*$", text, re.M)
    if [h.strip() for h in heads] != list(SECTIONS):
        return "a report has exactly three sections, in order: ## Researched, ## Built, ## Issues"
    if EM_DASH in text:
        return "house style: no em dashes"
    if len(text.splitlines()) > 150:
        return "keep the report under 150 lines: link to files for detail"
    return None


def send(f: Fleet, file: str) -> dict:
    p = (f.root / file).resolve()
    rep = (f.work / "reports").resolve()
    if rep not in p.parents or not p.is_file():
        refuse("the report must be a file under work/reports/")
    text = p.read_text(errors="replace")
    why = check_report(text)
    if why:
        refuse(why)
    cfg = f.section("report")
    subject = (text.splitlines() or [f"{f.name} report"])[0].lstrip("# ").strip()[:120]
    smtp = cfg.get("smtp")
    if not (smtp and cfg.get("to")):
        f.outbox.mkdir(parents=True, exist_ok=True)
        dst = f.outbox / f"report-{p.stem}.md"
        dst.write_text(text)
        return {"sent": False, "outbox": str(dst), "note": "no report.smtp or report.to: kept in the private outbox"}
    env = {}
    sp = f.secrets / "smtp.env"
    for ln in (sp.read_text().splitlines() if sp.exists() else []):
        if "=" in ln and not ln.strip().startswith("#"):
            k, v = ln.split("=", 1)
            env[k.strip()] = v.strip().strip("'\"")
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = subject, smtp.get("from") or env.get("SMTP_USER"), cfg["to"]
    msg.set_content(text)
    ctx = ssl.create_default_context()
    with smtplib.SMTP(smtp["host"], int(smtp.get("port", 587)), timeout=60) as s:
        s.starttls(context=ctx)
        if env.get("SMTP_USER"):
            s.login(env["SMTP_USER"], env.get("SMTP_PASSWORD", ""))
        s.send_message(msg)
    sent = load_json(f.home / "sent.json", []) or []
    sent.append({"at": iso(), "file": str(p.relative_to(f.root)), "to": "report.to"})
    from .util import save_json
    save_json(f.home / "sent.json", sent[-200:])
    return {"sent": True, "subject": subject}


def stage_times(f: Fleet) -> dict:
    """Hours each item spent in each stage, from its history: medians and totals per stage. Lesson: agent stages took
    about 1% of the lead time; the rest was queues and waiting for the human."""
    from . import items as I
    per: dict[str, list[float]] = {}
    for st in I.all_items(f):
        h = st["history"]
        for a, b in zip(h, h[1:] + [{"at": iso(), "from": st["stage"]}]):
            t0, t1 = parse_iso(a.get("at")), parse_iso(b.get("at"))
            if t0 and t1 and a.get("to"):
                per.setdefault(a["to"], []).append((t1 - t0).total_seconds() / 3600)
    total = sum(sum(v) for v in per.values()) or 1
    return {s: {"items": len(v), "median_hours": round(statistics.median(v), 1), "total_hours": round(sum(v), 1),
                "share": f"{100 * sum(v) / total:.0f}%"} for s, v in sorted(per.items(), key=lambda kv: -sum(kv[1]))}
