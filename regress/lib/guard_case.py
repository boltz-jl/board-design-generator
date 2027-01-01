"""Shared body of the clean-up guard regression cases (standard library only, no KiCad).

Each case folder holds ``before.kicad_pcb`` (a small synthetic board) and ``old_tool.kicad_pcb``: what the clean-up
tool wrote from it before the guard existed (KiCad 10, measured when the case was written). The case runs
:func:`bdgen.cleanup_guard.enforce` on the pair, as every clean-up tool now does on its own output, and checks that
the guard names the problem, reverts exactly the expected nets and leaves a board the guard has nothing against.
On the code before the guard the case fails (no bdgen.cleanup_guard). The tools' own fixes are tested by running
them in KiCad (tests/test_cleanup_guard.py, skipped without KiCad).
"""
import shutil
import sys
import tempfile
from pathlib import Path

LIB = Path(__file__).resolve().parent
sys.path.insert(0, str(LIB.parents[1]))
from bdgen import cleanup_guard as cg  # noqa: E402
from case_util import fail  # noqa: E402


def run(case_dir, vid, kinds, reverted, routing=None):
    case_dir = Path(case_dir)
    tmp = Path(tempfile.mkdtemp())
    try:
        before, out = tmp / "before.kicad_pcb", tmp / "out.kicad_pcb"
        shutil.copyfile(case_dir / "before.kicad_pcb", before)
        shutil.copyfile(case_dir / "old_tool.kicad_pcb", out)
        o = cg.Options(routing=routing)
        rep = cg.enforce(before, out, o)
        got = sorted({p["kind"] for p in rep["problems"]})
        if got != sorted(kinds):
            fail(vid, "guard found %s, expected %s" % (got, sorted(kinds)), cg.text(rep))
        if rep["undone"] or rep["reverted"] != sorted(reverted):
            fail(vid, "guard reverted %s (undone %s), expected %s" % (rep["reverted"], rep["undone"],
                                                                       sorted(reverted)), cg.text(rep))
        a, b = cg.snap(str(before)), cg.snap(str(out))
        left = cg.check(a, b, o)
        if left:
            fail(vid, "problems left after the revert: " + "; ".join(p.message for p in left))
        for net in reverted:
            if sorted(x[0] for x in a.copper.get(net, ())) != sorted(x[0] for x in b.copper.get(net, ())):
                fail(vid, "net %s was not put back as it was" % net)
        old = cg.snap(str(case_dir / "old_tool.kicad_pcb"))
        for net in set(old.copper) - set(reverted):
            if sorted(x[0] for x in old.copper[net]) != sorted(x[0] for x in b.copper.get(net, ())):
                fail(vid, "net %s was changed although it had no problem" % net)
        print("ok:", cg.text(rep).replace("\n", " | "))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
