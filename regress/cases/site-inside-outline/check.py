"""The inside-outline and edge-clearance test that fit_part.py and stitch_pads.py share (tools/_boardgeo.py), on a
10 x 10 mm board with a 2 mm wide notch cut 6 mm in from the top edge; and both tools must use it."""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "lib"))
from case_util import TOOLS, fail  # noqa: E402

sys.path.insert(0, str(TOOLS))
import _boardgeo as bg  # noqa: E402

RING = [(0, 0), (4, 0), (4, 6), (6, 6), (6, 0), (10, 0), (10, 10), (0, 10)]
R = [RING]

if bg.on_board(R, (5.0, 3.0), half_width=0.3, edge=0.3):
    fail("site.in-notch", "a via wholly inside the notch (touching no edge line) was accepted")
if bg.on_board(R, (9.47, 5.0), half_width=0.3, edge=0.3):
    fail("site.near-edge", "a 0.6 mm via 0.23 mm from the edge was accepted with a 0.3 mm edge clearance")
if not bg.on_board(R, (2.0, 3.0), half_width=0.3, edge=0.3):
    fail("site.good-refused", "a via 2 mm inside the board was refused")
if bg.on_board(R, (3.0, 3.0), (7.0, 3.0), half_width=0.15, edge=0.3):
    fail("site.track-across-notch", "a track across the notch was accepted")
if bg.inside_rings(R, 5.0, 3.0) or not bg.inside_rings(R, 5.0, 8.0):
    fail("site.inside-test", "inside_rings wrong for the notch or the board body")
if not bg.on_board([], (100.0, 100.0)):
    fail("site.no-outline", "no outline must not refuse every site")

src = {t: (TOOLS / t).read_text(encoding="utf-8") for t in ("fit_part.py", "stitch_pads.py")}
if "bg.outline_rings(" not in src["fit_part.py"] or "bg.inside_rings(" not in src["fit_part.py"]:
    fail("site.fit-part-unchecked", "fit_part.py does not test pad centres against the board outline")
if "bg.outline_rings(" not in src["stitch_pads.py"] or "bg.on_board(" not in src["stitch_pads.py"]:
    fail("site.stitch-unchecked", "stitch_pads.py does not test its via against the board outline and edge")
print("ok: notch, edge band and track across the notch refused; both tools use the outline test")
