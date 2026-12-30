"""board-design-generator's board writer puts the footprint attribute dnp on a do-not-populate part and on no other."""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parents[1] / "lib"), str(HERE.parents[2])]
from bdgen import sexpr  # noqa: E402
from bdgen.backends import kicad_pcb  # noqa: E402
from bdgen.layout import geometry  # noqa: E402
from bdgen.model import Design, Instance, Part  # noqa: E402
from bdgen.stackup import Layer, Stackup  # noqa: E402
from case_util import fail  # noqa: E402

# one library footprint with an attr line and one without, so no KiCad library is needed
for name, attr in (("T:Attr", "(attr smd)"), ("T:Bare", "")):
    geometry._NODE_CACHE[name] = sexpr.parse_one(
        '(footprint "%s" (layer "F.Cu") %s (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu")))' % (name[2:], attr))
design = Design("regress")
for ref, name, dnp in (("C1", "T:Attr", True), ("C2", "T:Attr", False), ("C3", "T:Bare", True), ("C4", "T:Bare", False)):
    design.add_instance(Instance(ref, Part(key="C", mpn="", footprint=name), dnp=dnp))
stack = Stackup("two", [Layer("F.Cu", "signal", dielectric_mm=1.5), Layer("B.Cu", "signal")])
board, _ = kicad_pcb.build_pcb(design, stack, {r: (10.0 * i, 10.0, 0) for i, r in enumerate(design.instances, 1)}, pour=False)
got = {}
for f in sexpr.children(board, "footprint"):
    ref = next(p[2] for p in sexpr.children(f, "property") if p[1] == "Reference")
    if ref in design.instances:
        got[ref] = sorted(str(x) for a in sexpr.children(f, "attr") for x in a[1:])
want = {"C1": ["dnp", "smd"], "C2": ["smd"], "C3": ["dnp"], "C4": []}
if got != want:
    fail("pcb.dnp-dropped", f"footprint attributes on the board: {got}, expected {want}")
print("ok: dnp on the board for C1 and C3 only")
