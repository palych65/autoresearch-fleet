"""The pinned metric: the share of cases in a folder (bench case files) that parse_length gets right, in percent.

    python bench/accuracy.py <folder of case files>

Prints one line, "accuracy: <percent>". The experiment loop runs it on the public cases; the runner's held-out check
runs it on the hidden ones.
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from quantities import parse_length  # noqa: E402

cases = [json.loads(p.read_text()) for p in sorted(Path(sys.argv[1]).glob("*.json"))]
if not cases:
    sys.exit("no cases")
ok = 0
for c in cases:
    ref = c["reference"]
    try:
        v = parse_length(c["input"]["text"])
    except Exception:  # noqa: BLE001
        continue
    ok += abs(v - ref["value"]) <= abs(ref["value"]) * ref.get("tolerance_pct", 0.1) / 100
print(f"accuracy: {100 * ok / len(cases):.1f}")
