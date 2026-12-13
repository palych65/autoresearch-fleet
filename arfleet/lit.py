"""Keyless literature search for the researcher. Plain Python, no Claude, no accounts or keys.

Sources: OpenAlex, arXiv and Crossref. Polite use: one request a second, a User-Agent that names the project and no
e-mail address, and a stop at the first 429 or 403.

  search <openalex|arxiv|crossref> "<query>" [--since YYYY-MM-DD] [--max N]
  doi <doi>              the record behind a DOI (Crossref), exit 1 when it does not resolve
  scan                   runner: the configured queries (research.literature.queries) since the last scan; new
                         candidates to work/research/literature/_candidates/<date>.json
  done <id> [--card F]   researcher: a candidate handled (carded, or screened out)
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

from .config import Fleet
from .util import iso, load_json, now, refuse, save_json, today

UA = "autoresearch-fleet/0.1 (open-source agent fleet; keyless literature scan)"
_last = [0.0]


def get(url: str, timeout=30) -> bytes:
    wait = 1.0 - (time.time() - _last[0])
    if wait > 0:
        time.sleep(wait)
    _last[0] = time.time()
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json, application/xml"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        if e.code in (403, 429):
            raise RuntimeError(f"{urllib.parse.urlparse(url).netloc} said {e.code}: stopping for now") from e
        raise


def search(source: str, query: str, since: str | None = None, max_n: int = 8) -> list[dict]:
    q = urllib.parse.quote(query)
    out = []
    if source == "openalex":
        flt = f"&filter=from_publication_date:{since}" if since else ""
        d = json.loads(get(f"https://api.openalex.org/works?search={q}&per-page={max_n}&sort=publication_date:desc{flt}"))
        for w in d.get("results") or []:
            doi = (w.get("doi") or "").replace("https://doi.org/", "")
            oa = (w.get("open_access") or {}).get("oa_url")
            out.append({"id": doi or w.get("id"), "title": w.get("title"), "date": w.get("publication_date"),
                        "venue": ((w.get("primary_location") or {}).get("source") or {}).get("display_name"),
                        "open_access": oa, "source": "openalex"})
    elif source == "arxiv":
        x = get(f"http://export.arxiv.org/api/query?search_query=all:{q}&sortBy=submittedDate&sortOrder=descending"
                f"&max_results={max_n}")
        ns = {"a": "http://www.w3.org/2005/Atom"}
        for e in ET.fromstring(x).findall("a:entry", ns):
            aid = (e.findtext("a:id", "", ns) or "").rsplit("/abs/", 1)[-1]
            date = (e.findtext("a:published", "", ns) or "")[:10]
            if since and date and date < since:
                continue
            out.append({"id": f"arxiv:{aid}", "title": " ".join((e.findtext("a:title", "", ns) or "").split()),
                        "date": date, "venue": "arXiv", "open_access": f"https://arxiv.org/abs/{aid}", "source": "arxiv",
                        "abstract": " ".join((e.findtext("a:summary", "", ns) or "").split())[:600]})
    elif source == "crossref":
        flt = f"&filter=from-pub-date:{since}" if since else ""
        d = json.loads(get(f"https://api.crossref.org/works?query={q}&rows={max_n}&sort=published&order=desc{flt}"))
        for w in (d.get("message") or {}).get("items") or []:
            parts = ((w.get("published") or {}).get("date-parts") or [[None]])[0]
            out.append({"id": w.get("DOI"), "title": (w.get("title") or [""])[0], "source": "crossref",
                        "date": "-".join(f"{p:02d}" if i else str(p) for i, p in enumerate(parts) if p),
                        "venue": (w.get("container-title") or [""])[0], "open_access": None})
    else:
        refuse("source must be openalex, arxiv or crossref")
    return out


def doi(d: str) -> dict:
    d = re.sub(r"^https?://(dx\.)?doi\.org/", "", d.strip())
    try:
        r = json.loads(get(f"https://api.crossref.org/works/{urllib.parse.quote(d)}"))
    except urllib.error.HTTPError:
        refuse(f"{d} does not resolve")
    m = r.get("message") or {}
    return {"doi": d, "title": (m.get("title") or [""])[0], "venue": (m.get("container-title") or [""])[0],
            "year": (((m.get("published") or {}).get("date-parts") or [[None]])[0] or [None])[0]}


def lit_dir(f: Fleet):
    return f.work / "research" / "literature"


def scan(f: Fleet) -> dict:
    cfg = f.section("research").get("literature") or {}
    st = load_json(lit_dir(f) / ".scan.json", {}) or {}
    since = st.get("last") or (now().date().replace(day=1)).isoformat()
    seen = set(st.get("seen") or [])
    new, errors = [], []
    for q in cfg.get("queries") or []:
        query, sources = (q, ["openalex"]) if isinstance(q, str) else (q.get("q"), q.get("sources") or ["openalex"])
        for s in sources:
            try:
                for c in search(s, query, since, int(cfg.get("per_query", 8))):
                    if c.get("id") and c["id"] not in seen:
                        seen.add(c["id"])
                        new.append({**c, "query": query})
            except Exception as e:  # noqa: BLE001  (one unreachable source must not lose the others' results)
                errors.append(f"{s}: {type(e).__name__}: {str(e)[:120]}")
    if new:
        save_json(lit_dir(f) / "_candidates" / f"{today()}.json", new)
        from . import research
        research.reset_saturation(f, "literature")
    save_json(lit_dir(f) / ".scan.json", {"last": today(), "at": iso(), "seen": sorted(seen)[-5000:]})
    return {"since": since, "new": len(new), "errors": errors}


def scan_if_due(f: Fleet) -> dict:
    cfg = f.section("research").get("literature") or {}
    if not cfg.get("queries"):
        return {"skipped": "no literature queries configured"}
    st = load_json(lit_dir(f) / ".scan.json", {}) or {}
    if st.get("last") == today() or now().isoweekday() not in cfg.get("days", [1, 4]):
        return {"skipped": "not due"}
    return scan(f)


def pending(f: Fleet) -> list[dict]:
    done = set((load_json(lit_dir(f) / ".done.json", {}) or {}).get("done") or [])
    out = []
    for p in sorted((lit_dir(f) / "_candidates").glob("*.json")) if (lit_dir(f) / "_candidates").exists() else []:
        out += [c for c in load_json(p, []) or [] if c.get("id") not in done]
    return out


def mark_done(f: Fleet, cid: str, card: str | None = None) -> dict:
    p = lit_dir(f) / ".done.json"
    d = load_json(p, {}) or {}
    d.setdefault("done", []).append(cid)
    if card:
        d.setdefault("cards", {})[cid] = card
    save_json(p, d)
    return {"done": cid, "pending": len(pending(f))}
