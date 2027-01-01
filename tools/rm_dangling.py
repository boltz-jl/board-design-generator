"""Remove the tracks and vias that KiCad's own DRC reports as dangling.

Run with KiCad's bundled Python (it has pcbnew):

    kicad-cli pcb drc --format json --output DRC.json IN.kicad_pcb
    "<KiCad install>/bin/python.exe" -X utf8 tools/rm_dangling.py IN.kicad_pcb OUT.kicad_pcb DRC.json [--nets GLOBS]

Each `track_dangling` or `via_dangling` item of the report is matched to one board item by kind, net, an
end point within 0.001 mm of the reported position and, for a track, the length in the description; one
item is removed per finding. KiCad's dangling test is the authority here, not a home-made connectivity
rule: deleting by a rule of our own removed live copper on a private design (knowledge/routing_practice.md).

Removing a dangling end exposes the next piece of a dead chain: run DRC and this tool again until the
report has no dangling items. Fan-out vias of nets that are not routed yet are reported dangling too and
are not debris: limit the run with --nets, or route those nets first. Locked tracks and vias are never removed
unless --include-locked is given. The input board is never overwritten.

KiCad's dangling test is about track ends, not connectivity: a track that runs past a T junction to a free end is
reported dangling although the T on its middle hangs on it, and removing it opens the net (measured on a private
board: supply nets with pours went from 0 to 8 opens; regress case cleanup-guard-rm-dangling-t). So every run (one
removal round) ends with the clean-up guard (bdgen/cleanup_guard.py): a net whose copper falls into more pieces
than before gets all its removed items back (per-net revert), and the guard says which. --no-guard skips it.
"""
import argparse
import fnmatch
import json
import math

import os
import sys

import pcbnew

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from bdgen import cleanup_guard  # noqa: E402

ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
ap.add_argument("inp")
ap.add_argument("out")
ap.add_argument("drc")
ap.add_argument("--nets", default="*", help="net globs, comma-separated")
ap.add_argument("--include-locked", action="store_true",
                help="also remove locked items (default: locked copper is the person's and is kept)")
cleanup_guard.add_args(ap)
A = ap.parse_args()
NG = [g for g in A.nets.split(",") if g]
b = pcbnew.LoadBoard(A.inp); M = pcbnew.ToMM; d = json.load(open(A.drc, encoding="utf-8"))
items = []
for t in b.GetTracks():
    net = str(t.GetNetname()).split("/")[-1]
    if not any(fnmatch.fnmatchcase(net, g) for g in NG): continue
    if t.IsLocked() and not A.include_locked: continue     # hand-routed or placed-by-script copper stays
    if t.GetClass() == "PCB_VIA":
        p = t.GetPosition(); items.append((t, "Via", net, [(M(p.x), M(p.y))], None))
    elif t.GetClass() == "PCB_TRACK":
        a, c = t.GetStart(), t.GetEnd(); items.append((t, "Track", net, [(M(a.x), M(a.y)), (M(c.x), M(c.y))], f"length {M(t.GetLength()):.4f}"))
kill, killed = [], set()      # by UUID: KiCad items compare equal by geometry (kicad_python.md)
for v in d.get("violations", []):
    if v["type"] not in ("track_dangling", "via_dangling"): continue
    it = v["items"][0]; x, y = it["pos"]["x"], it["pos"]["y"]; desc = it["description"]
    dnet = desc[desc.find("[") + 1:desc.find("]")].split("/")[-1]
    for t, kind, net, pts, ln in items:
        if desc.startswith(kind) and dnet == net and any(math.dist(p, (x, y)) < 1e-3 for p in pts) and (ln is None or ln in desc) and t.m_Uuid.AsString() not in killed:
            kill.append(t); killed.add(t.m_Uuid.AsString()); print(kind, net, desc[-25:]); break
for t in kill:
    g = t.GetParentGroup()
    if g: g.RemoveItem(t)
    b.Remove(t)
print("removed", len(kill)); b.Save(A.out)
cleanup_guard.run_for_tool(A.inp, A.out, A)
