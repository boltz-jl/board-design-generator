"""Routing that reads as drawn by a person: style metrics on unlocked copper (KiCad's Python). Read-only.

    python.exe route_metrics.py BOARD.kicad_pcb [--json OUT.json] [--fail]

--json writes {"board", "counts"} (the input of the harness adapter "bdgen-route-metrics"); --fail exits 1 when a
jog, odd angle, acute or right-angle corner is counted, so the metrics can be a routing gate.

Targets for a finished board: 0 jogs, 0 odd angles, 0 acute corners, 0 right-angle (unmitred) corners.
The definitions:
jog: a segment < 0.25 mm whose both ends join other track of its net only (not a pad or via) -- staircase residue;
a 45-degree leg of that length cutting a 90-degree corner (perpendicular runs on both sides) is a "mitre leg", not a jog.
odd: segment angle not a multiple of 45 deg.  acute: corner < 90 deg between consecutive segments.
right: 90 deg corner (unmitred).  vias per net, and tracks shorter than 0.25 mm that end on a pad (pad exits, fine)."""
import collections, importlib.util, math, os, sys
import pcbnew
# The definitions are shared with the board practice rules (bdgen/route_rules.py): loaded by file path, so KiCad's
# Python needs nothing of board-design-generator but this one dependency-free module.
_SP = importlib.util.spec_from_file_location(
    "bdgen_routegeo", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bdgen", "routegeo.py"))
rg = importlib.util.module_from_spec(_SP); _SP.loader.exec_module(rg)
b = pcbnew.LoadBoard(sys.argv[1]); T = pcbnew.ToMM
tr = [t for t in b.GetTracks() if t.Type() == pcbnew.PCB_TRACE_T]
vias = collections.defaultdict(list)
for v in b.GetTracks():
    if v.Type() == pcbnew.PCB_VIA_T: vias[v.GetNetname()].append((T(v.GetPosition().x), T(v.GetPosition().y), T(v.GetWidth(pcbnew.F_Cu)) / 2))
pads = collections.defaultdict(list)
for p in b.GetPads(): pads[p.GetNetname()].append(p)
class Tr:
    """A pcbnew track as routegeo sees it (mm), keeping the item for the pad hit test."""
    __slots__ = ("net", "layer", "start", "end", "locked", "item")
    def __init__(self, t):
        self.net, self.layer, self.locked, self.item = t.GetNetname(), t.GetLayer(), t.IsLocked(), t
        self.start = (T(t.GetStart().x), T(t.GetStart().y)); self.end = (T(t.GetEnd().x), T(t.GetEnd().y))
def on_anchor(t, pt):
    x, y = pt
    if any(math.hypot(x - a, y - c) <= r + 1e-3 for a, c, r in vias[t.net]): return True
    src = t.item.GetStart() if pt == t.start else t.item.GetEnd()
    return any(p.IsOnLayer(t.layer) and p.HitTest(src) for p in pads[t.net])
c = collections.Counter(kind for kind, *_ in rg.style_findings([Tr(t) for t in tr], on_anchor))
print(dict(c), "unlocked tracks", sum(1 for t in tr if not t.IsLocked()), "vias", sum(len(v) for v in vias.values()))
if "--json" in sys.argv:
    import json
    with open(sys.argv[sys.argv.index("--json") + 1], "w", encoding="utf-8") as fh:
        json.dump({"board": sys.argv[1], "counts": dict(c)}, fh, indent=1)
if "--fail" in sys.argv and any(c[k] for k in ("jog", "odd angle", "acute corner", "right-angle corner")):
    sys.exit(1)
