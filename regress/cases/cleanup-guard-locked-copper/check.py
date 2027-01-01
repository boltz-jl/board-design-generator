"""The clean-up guard puts back the nets whose locked copper an edit moved or removed, and only those."""
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parents[1] / "lib"), str(HERE.parents[2])]
from bdgen import cleanup_guard as cg  # noqa: E402
from case_util import fail  # noqa: E402

BEFORE = """(kicad_pcb (version 20241229) (generator "regress")
  (layers (0 "F.Cu" signal) (31 "B.Cu" signal))
  (net 0 "") (net 1 "A") (net 2 "B") (net 3 "C")
  (footprint "r" (layer "F.Cu") (at 0 0) (property "Reference" "R1")
    (pad "1" smd rect (at 0 0) (size 0.8 0.8) (layers "F.Cu") (net 1 "A"))
    (pad "2" smd rect (at 0 5) (size 0.8 0.8) (layers "F.Cu") (net 2 "B"))
    (pad "3" smd rect (at 0 10) (size 0.8 0.8) (layers "F.Cu") (net 3 "C")))
  (footprint "r" (layer "F.Cu") (at 10 0) (property "Reference" "R2")
    (pad "1" smd rect (at 0 0) (size 0.8 0.8) (layers "F.Cu") (net 1 "A"))
    (pad "2" smd rect (at 0 5) (size 0.8 0.8) (layers "F.Cu") (net 2 "B"))
    (pad "3" smd rect (at 0 10) (size 0.8 0.8) (layers "F.Cu") (net 3 "C")))
  (segment (start 0 0) (end 5 0) (width 0.2) (layer "F.Cu") (locked yes) (net 1) (uuid "a1"))
  (segment (start 5 0) (end 10 0) (width 0.2) (layer "F.Cu") (net 1) (uuid "a2"))
  (segment (start 0 5) (end 5 5) (width 0.2) (layer "F.Cu") (net 2) (uuid "b1"))
  (via (at 5 5) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (locked yes) (net 2) (uuid "b2"))
  (segment (start 5 5) (end 10 5) (width 0.2) (layer "F.Cu") (net 2) (uuid "b3"))
  (segment (start 0 10) (end 4 10) (width 0.2) (layer "F.Cu") (net 3) (uuid "c1"))
  (segment (start 4 10) (end 4.2 10.2) (width 0.2) (layer "F.Cu") (net 3) (uuid "c2"))
  (segment (start 4.2 10.2) (end 10 10) (width 0.2) (layer "F.Cu") (net 3) (uuid "c3"))
)
"""
# the tool: moved A's locked track (and the free one with it), removed B's locked via, tidied C's jog
AFTER = (BEFORE.replace("(start 0 0) (end 5 0)", "(start 0 0) (end 5 0.1)").replace("(start 5 0) (end 10 0)",
                                                                                      "(start 5 0.1) (end 10 0)")
         .replace('  (via (at 5 5) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (locked yes) (net 2) (uuid "b2"))\n',
                  "")
         .replace('  (segment (start 4 10) (end 4.2 10.2) (width 0.2) (layer "F.Cu") (net 3) (uuid "c2"))\n', "")
         .replace("(start 0 10) (end 4 10)", "(start 0 10) (end 10 10)")
         .replace('  (segment (start 4.2 10.2) (end 10 10) (width 0.2) (layer "F.Cu") (net 3) (uuid "c3"))\n', ""))
tmp = Path(tempfile.mkdtemp())
try:
    b, a = tmp / "b.kicad_pcb", tmp / "a.kicad_pcb"
    b.write_text(BEFORE, encoding="utf-8")
    a.write_text(AFTER, encoding="utf-8")
    rep = cg.enforce(b, a)
    kinds = sorted({p["kind"] for p in rep["problems"]})
    if kinds != ["locked"] or rep["reverted"] != ["A", "B"] or rep["undone"]:
        fail("cleanup-guard-locked-copper", "expected nets A and B reverted for locked copper", cg.text(rep))
    out = a.read_text(encoding="utf-8")
    sa, so = cg.snap(str(b)), cg.snap(str(a), out)
    for net in ("A", "B"):
        if sorted(x[0] for x in sa.copper[net]) != sorted(x[0] for x in so.copper[net]):
            fail("cleanup-guard-locked-copper", "net %s not put back as it was" % net, out)
    if '(via (at 5 5) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (locked yes) (net 2) (uuid "b2"))' not in out:
        fail("cleanup-guard-locked-copper", "the locked via was not written back with its net code", out)
    if len(so.copper["C"]) != 1 or cg.check(sa, so):
        fail("cleanup-guard-locked-copper", "net C's tidy was lost, or problems are left", out)
    print("ok:", cg.text(rep).replace("\n", " | "))
finally:
    shutil.rmtree(tmp, ignore_errors=True)
