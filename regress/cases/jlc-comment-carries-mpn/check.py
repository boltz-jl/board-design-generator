"""fab_outputs.py --vendor jlc: the Comment column (what JLC's matcher searches) carries the part number, not the value."""
import csv
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "lib"))
from case_util import fail, run_tool, stage_board  # noqa: E402

with tempfile.TemporaryDirectory() as tmp:
    board = stage_board(tmp, HERE / "board.fake.json")
    r = run_tool("fab_outputs.py", board, Path(tmp) / "out", "--vendor", "jlc", "--owner", "regress")
    if r.returncode:
        fail("fab.outputs-failed", f"fab_outputs exited {r.returncode}", r.stdout + r.stderr)
    rows = list(csv.DictReader(open(Path(tmp) / "out" / "board-jlc" / "bom-jlc.csv", encoding="utf-8")))
    bad = [r for r in rows if r["MPN"] and r["Comment"] != r["MPN"]]
    if bad:
        fail("fab.comment-without-mpn", "JLC Comment holds the value, not the part number: "
             + "; ".join(f"{r['Designator']} Comment={r['Comment']!r} MPN={r['MPN']!r}" for r in bad))
    if len(rows) != 2:
        fail("fab.bom-grouping", f"expected 2 BOM lines (C1,C2 grouped; R1), got {len(rows)}")
print("ok: Comment = MPN on", len(rows), "lines")
