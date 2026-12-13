"""The benchmark adapter: read [{"id", "input": {"text"}}] from the file named on the command line, print
{id: {"metres": value or null}}. The fleet runs this in a sandbox and compares the values with the references, which
this script never sees."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from quantities import parse_length  # noqa: E402

out = {}
for case in json.loads(Path(sys.argv[1]).read_text()):
    try:
        out[case["id"]] = {"metres": parse_length(case["input"]["text"])}
    except Exception:  # noqa: BLE001  (a case the library can't parse scores as a miss, not a crash)
        out[case["id"]] = {"metres": None}
print(json.dumps(out))
