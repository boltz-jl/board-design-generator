"""route_audit.py dangling-end test: an end whose centre lies 0.1 mm outside its pad but whose round end (half the
0.25 mm width) overlaps it is joined, as KiCad joins it; a track touching nothing still has two dangling ends."""
import re
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "lib"))
from case_util import fail, run_tool, stage_board  # noqa: E402

with tempfile.TemporaryDirectory() as tmp:
    board = stage_board(tmp, HERE / "board.fake.json")
    r = run_tool("route_audit.py", str(board), "--show", "dangling end")
    if r.returncode:
        fail("route.audit-crashed", f"route_audit exited {r.returncode}", r.stdout + r.stderr)
    m = re.search(r"^dangling end\s+(\d+)", r.stdout, re.M)
    n = int(m.group(1)) if m else 0
    if "'SIG'" in r.stdout:
        fail("route.dangling-by-centre", "the SIG end overlapping its pad by its round end counted as dangling",
             r.stdout)
    if n != 2:
        fail("route.dangling-count", f"expected 2 dangling ends (the LOOSE track), got {n}", r.stdout)
print("ok: round-end join honoured; 2 real dangling ends found")
