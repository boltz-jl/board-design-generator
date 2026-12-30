"""fab_ready.py parts check: an all-digit part number ending in a letter (Wurth 9774025243R) is a part number, while
value-like entries (4700R, 10uF) are still placeholders."""
import json
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "lib"))
from case_util import fail, run_tool, stage_board  # noqa: E402

with tempfile.TemporaryDirectory() as tmp:
    board = stage_board(tmp, HERE / "board.fake.json")
    js = Path(tmp) / "ready.json"
    r = run_tool("fab_ready.py", board, "--json", js)
    if not js.exists():
        fail("fab.ready-crashed", f"fab_ready wrote no JSON (exit {r.returncode})", r.stdout + r.stderr)
    parts = next((c for c in json.loads(js.read_text(encoding="utf-8")) if c["check"] == "parts"), None)
    if parts is None:
        fail("fab.ready-no-parts-check", "no parts check in the result", r.stdout)
    items = sorted(parts["items"])
    if any(i.startswith("H1=") for i in items):
        fail("fab.numeric-pn-read-as-value", f"9774025243R taken for a value: {items}")
    if items != ["C1=10uF", "R1=4700R"]:
        fail("fab.value-pn-not-caught", f"expected C1=10uF and R1=4700R as placeholders, got {items}")
print("ok: 9774025243R accepted; 4700R and 10uF flagged")
