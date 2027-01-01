"""Emitted copper has stable uuids; a uuid-less board and its first KiCad save differ by nothing."""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parents[1] / "lib"), str(HERE.parents[2])]
from bdgen import pcb_diff, sexpr  # noqa: E402
from bdgen.backends.kicad_pcb import _route_nodes  # noqa: E402
from bdgen.layout.model import RouteResult, Segment, Via  # noqa: E402
from case_util import fail  # noqa: E402

routes = RouteResult(segments=[Segment("SIG", "F.Cu", 0, 0, 5, 0), Segment("SIG", "F.Cu", 5, 0, 5, 5)],
                     vias=[Via("SIG", 5, 5)])
cu = [(0, "F.Cu", "signal", "F.Cu"), (31, "B.Cu", "signal", "B.Cu")]
nodes = _route_nodes(routes, cu, {"SIG": 1}, {})
uuids = [sexpr.value(n, "uuid", 1, None) for n in nodes]
if None in uuids or len(set(uuids)) != len(uuids):
    fail("route-stage-board-uuids", "emitted copper without a (unique) uuid: %r" % uuids)
if uuids != [sexpr.value(n, "uuid", 1, None) for n in _route_nodes(routes, cu, {"SIG": 1}, {})]:
    fail("route-stage-board-uuids", "the uuids are not stable from one emit to the next")

EMITTED = """(kicad_pcb (version 20241229) (net 0 "") (net 1 "SIG")
  (segment (start 0 0) (end 5 0) (width 0.15) (layer "F.Cu") (net 1))
  (segment (start 5 0) (end 5 5) (width 0.15) (layer "F.Cu") (net 1))
  (via (at 5 5) (size 0.45) (drill 0.2) (layers "F.Cu" "B.Cu") (net 1))
)"""
SAVED = """(kicad_pcb (version 20260206)
  (segment (start 0 0) (end 5 0) (width 0.15) (layer "F.Cu") (net "SIG") (uuid "6f1c-1"))
  (segment (start 5 0) (end 5 5) (width 0.15) (layer "F.Cu") (net "SIG") (uuid "6f1c-2"))
  (via (at 5 5) (size 0.45) (drill 0.2) (layers "F.Cu" "B.Cu") (net "SIG") (uuid "6f1c-3"))
)"""
ch = pcb_diff.diff_items(pcb_diff.board_items(EMITTED), pcb_diff.board_items(SAVED))
if ch:
    fail("route-stage-board-uuids", "a first save shows as %d change(s): %s" % (len(ch), pcb_diff.summarize(ch)))
moved = SAVED.replace("(end 5 5)", "(end 5 6)")
ch = pcb_diff.diff_items(pcb_diff.board_items(EMITTED), pcb_diff.board_items(moved))
if pcb_diff.summarize(ch) != {"track:add": 1, "track:remove": 1}:
    fail("route-stage-board-uuids", "a real move is not seen: %s" % pcb_diff.summarize(ch))
print("ok: emitted uuids", len(uuids), "; first save: no change; a moved track: seen")
