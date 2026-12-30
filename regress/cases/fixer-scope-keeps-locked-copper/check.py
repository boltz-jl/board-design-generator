"""A fixer result that moves a locked track is refused, though DRC improved; the board is not touched."""
import shutil
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))
from bdgen import fixers as fx  # noqa: E402

BOARD = """(kicad_pcb (version 20241229) (generator "regress")
  (net 0 "") (net 1 "SIG")
  (segment (start 0 0) (end 5 0) (width 0.2) (layer "F.Cu") (locked yes) (net 1) (uuid "locked-1"))
  (segment (start 5 0) (end 5.1 0.1) (width 0.2) (layer "F.Cu") (net 1) (uuid "free-1"))
)
"""


def snap(ctx):                                  # straightens the chain by moving the locked track's end too
    t = ctx.before.read_text(encoding="utf-8")
    ctx.after.write_text(t.replace("(end 5 0)", "(end 5.1 0.1)").replace("(start 5 0)", "(start 5.1 0.1)"),
                         encoding="utf-8")
    return True, "snapped"


design = Path(tempfile.mkdtemp())
try:
    (design / "b.kicad_pcb").write_text(BOARD, encoding="utf-8")
    before = {"unconnected": 1, "errors": 1, "warnings": 0, "types": {"clearance": 1}, "json": None}
    better = {"unconnected": 0, "errors": 0, "warnings": 0, "types": {}, "json": None}
    fixer = fx.Fixer("snap", ("route.jog",), 0.9, frozenset({"track:change"}), "test", "test", snap, None)
    res = fx.run_fixer("snap", design, "b.kicad_pcb", fixer=fixer,
                       counts=lambda p: before if Path(p).parent.name == "before" else better)
    untouched = (design / "b.kicad_pcb").read_text(encoding="utf-8") == BOARD
    ok = res["outcome"] == "refused" and any("locked track" in p for p in res["problems"]) and untouched
    print("ok" if ok else "WRONG", res["outcome"], res["problems"])
finally:
    shutil.rmtree(design, ignore_errors=True)
sys.exit(0 if ok else 1)
