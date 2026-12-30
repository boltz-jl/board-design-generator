"""hop_router.py's grid model: a route between two points on either side of an edge notch goes round the notch,
clear of it by the edge clearance; pair halves need their partner. Pure geometry: no KiCad needed (numpy is)."""
import importlib.util
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "lib"))
from case_util import TOOLS, fail  # noqa: E402

try:
    import numpy  # noqa: F401
except ImportError:
    print("ok: skipped, numpy is not installed in this Python")
    sys.exit(0)

spec = importlib.util.spec_from_file_location("hop_router", TOOLS / "hop_router.py")
hr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hr)

# 20 x 10 mm board, a 2 mm wide notch cut 7 mm in from the top edge at x 9..11
ring = [(0, 0), (9, 0), (9, 7), (11, 7), (11, 0), (20, 0), (20, 10), (0, 10)]
edges = hr.ring_edges([ring])
fr = hr.Frame(0, 0, 20, 10, 0.1)
edge, hw = 0.5, 0.1
blocked = hr.outline_blocked(fr, edges, edge + hw)
free = (~blocked).astype("uint8").tobytes()
a, b = fr.cell(5.0, 2.0), fr.cell(15.0, 2.0)
goal = bytearray(fr.cells)
goal[b] = 1
none = bytes(fr.cells)
path, _ = hr.astar([free], none, none, [bytes(goal)], fr.ny, fr.nx, [(0, a)], via_cost=10, turn=0.1)
if not path:
    fail("hop.no-route", "no route round the notch")
for _, c in path:
    x, y = fr.xy(c)
    inside = hr.point_in_rings([ring], x, y)
    d = min(hr.seg_dist_pt(e[0], e[1], e[2], e[3], x, y) for e in edges)
    if not inside or d < edge + hw - 1e-6:
        fail("hop.edge", f"route cell ({x:.2f}, {y:.2f}) outside the board or {d:.2f} mm from its edge")
if max(fr.xy(c)[1] for _, c in path) < 7.0 + edge:
    fail("hop.notch-crossed", "the route did not go round the notch's end")
pts = hr.simplify([c for _, c in path], fr.nx, free=free)
for p, q in zip(pts, pts[1:]):
    if hr.line_cells(p, q, fr.nx) is None:
        fail("hop.angle", "a run that is not 0/45/90 degrees")

pairs = hr.pair_halves({"CLK_P", "CLK_N", "RESET_N", "CS_N", "USB_DP", "USB_DM"})
if "RESET_N" in pairs or "CS_N" in pairs:
    fail("hop.pair-by-suffix", "an active-low net with no _P partner was taken for a pair half")
if pairs != {"CLK_P", "CLK_N", "USB_DP", "USB_DM"}:
    fail("hop.pair-missed", f"pairs found: {sorted(pairs)}")
print(f"ok: route round the notch in {len(pts) - 1} runs, clear of the edge; pairs need their partner")
