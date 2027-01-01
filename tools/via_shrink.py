#!/usr/bin/env python3
"""Shrink unlocked vias to a smaller size where it changes nothing but their size, to free room for routing.

Run with KiCad's bundled Python (it has pcbnew):

    "<KiCad>/bin/python.exe" tools/via_shrink.py IN.kicad_pcb OUT.kicad_pcb --from 0.6/0.3 --to 0.45/0.2
        [--keep-class REGEX] [--keep-net REGEX] [--keep-box x0,y0,x1,y1;...] [--report OUT.json]

A via of size --from (pad/drill, mm) becomes --to when all of these hold:
- it is not locked, its net's class does not match --keep-class (power, RF and impedance classes, say) and its
  net does not match --keep-net;
- its centre is outside every --keep-box (shield cans, a via fence whose pitch was designed, a power stage);
- every item of its own net that touches it now (tracks anywhere along their length, pads, other vias) still
  touches it at the smaller size, on some shared layer (copper shapes and footprint copper graphics are not counted
  as contacts: a via joined only by one is left to DRC's connectivity check);
- its padstack is the normal one (a via with separate front, inner and back sizes is left). Routers end tracks on a via's ring as often as at its
  centre, and fan-out vias often overlap a pad edge: on a private 8-layer board, shrinking every eligible via
  without this test opened 72 connections; with it, none (knowledge/routing_completion.md).

A smaller via only moves its copper and its hole away from everything else, so it cannot create a clearance,
hole-clearance or hole-to-hole finding; the annular ring is (pad - drill) / 2 and must still meet the fab's minimum,
which the tool checks against --min-ring (default 0.125 mm). The fab's minimum hole and via diameter are not
checked here: DRC checks them against the board's rules. Zones refill round the smaller via. DRC still has the
last word: run it with zones refilled, with the .kicad_pro and .kicad_dru beside the output.
"""
import argparse
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _boardgeo as bg  # noqa: E402

import pcbnew  # noqa: E402

F, M = pcbnew.FromMM, pcbnew.ToMM


def size(s):
    d, h = (float(v) for v in s.split("/"))
    return d, h


def boxes(s):
    out = []
    for part in filter(None, (s or "").split(";")):
        x0, y0, x1, y1 = (float(v) for v in part.split(","))
        out.append((min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)))
    return out


def build_args(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("board")
    ap.add_argument("out")
    ap.add_argument("--from", dest="src", type=size, default=(0.6, 0.3), help="pad/drill of the vias to shrink, mm")
    ap.add_argument("--to", dest="dst", type=size, default=(0.45, 0.2), help="new pad/drill, mm")
    ap.add_argument("--tol", type=float, default=0.001, help="size match tolerance, mm")
    ap.add_argument("--keep-class", default="", help="regex: leave vias of nets in these classes")
    ap.add_argument("--keep-net", default="", help="regex: leave vias of these nets")
    ap.add_argument("--keep-box", default="", help="x0,y0,x1,y1;...: leave vias centred inside these boxes, mm")
    ap.add_argument("--min-ring", type=float, default=0.125, help="refuse a --to whose annular ring is below this, mm")
    ap.add_argument("--report", default="")
    ap.add_argument("--dry-run", action="store_true")
    return ap.parse_args(argv)


def main(argv=None):
    a = build_args(argv)
    (sd, sh), (dd, dh) = a.src, a.dst
    if dd > sd or dh > sh:
        sys.exit("--to must not be larger than --from")
    if (dd - dh) / 2 < a.min_ring - 1e-9:
        sys.exit("--to %.3f/%.3f has a %.3f mm ring, below --min-ring %.3f" % (dd, dh, (dd - dh) / 2, a.min_ring))
    b = pcbnew.LoadBoard(a.board)
    ns = b.GetDesignSettings().m_NetSettings
    kc = re.compile(a.keep_class) if a.keep_class else None
    kn = re.compile(a.keep_net) if a.keep_net else None
    kb = boxes(a.keep_box)
    cu = list(b.GetEnabledLayers().CuStack())
    by_net = {}
    for t in b.GetTracks():
        by_net.setdefault(t.GetNetCode(), []).append(t)
    for f in b.GetFootprints():
        for p in f.Pads():
            by_net.setdefault(p.GetNetCode(), []).append(p)

    def touching(v, r):
        c = pcbnew.SHAPE_CIRCLE(v.GetPosition(), F(r))
        me = v.m_Uuid.AsString()
        out = set()
        for it in by_net.get(v.GetNetCode(), []):
            if it.m_Uuid.AsString() == me:
                continue
            if any(it.IsOnLayer(L) and v.IsOnLayer(L) and it.GetEffectiveShape(L).Collide(c, 0) for L in cu):
                out.add(it.m_Uuid.AsString())
        return out

    def normal_padstack(v):
        try:
            return v.Padstack().Mode() == pcbnew.PADSTACK.MODE_NORMAL
        except AttributeError:               # KiCad without per-layer padstacks: always one size
            return True

    rows, counts = [], {"shrunk": 0, "locked": 0, "class": 0, "net": 0, "box": 0, "padstack": 0, "contact": 0}
    for v in b.GetTracks():
        if v.GetClass() != "PCB_VIA":
            continue
        if abs(M(v.GetWidth(pcbnew.F_Cu)) - sd) > a.tol or abs(M(v.GetDrillValue()) - sh) > a.tol:
            continue
        x, y = M(v.GetPosition().x), M(v.GetPosition().y)
        net = v.GetNetname()
        why = None
        if v.IsLocked():
            why = "locked"
        elif kc and kc.search(ns.GetEffectiveNetClass(net).GetName() or ""):
            why = "class"
        elif kn and kn.search(net):
            why = "net"
        elif any(x0 <= x <= x1 and y0 <= y <= y1 for x0, y0, x1, y1 in kb):
            why = "box"
        elif not normal_padstack(v):
            why = "padstack"
        elif touching(v, sd / 2) != touching(v, dd / 2):
            why = "contact"
        if why:
            counts[why] += 1
            continue
        if not a.dry_run:
            v.SetWidth(F(dd))
            v.SetDrill(F(dh))
        counts["shrunk"] += 1
        rows.append({"net": net, "x": round(x, 3), "y": round(y, 3)})
    print("vias %.2f/%.2f -> %.2f/%.2f: shrunk %d; left: locked %d, class %d, net %d, box %d, "
          "padstack %d, own-net copper touching the ring only %d" % (
              sd, sh, dd, dh, counts["shrunk"], counts["locked"], counts["class"], counts["net"], counts["box"],
              counts["padstack"], counts["contact"]) + (" (dry run)" if a.dry_run else ""))
    if a.report:
        with open(a.report, "w", encoding="utf-8") as fh:
            json.dump({"tool": "via_shrink", "counts": counts, "shrunk": rows}, fh, indent=1)
    if not a.dry_run:
        bg.save(b, a.board, a.out)
        print("wrote", a.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
