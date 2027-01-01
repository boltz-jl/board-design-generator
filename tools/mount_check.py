"""Can the soldered mounting hardware really be soldered? Checks the copper, not the drawing layers.

Run with KiCad's bundled Python (it has pcbnew):

    "<KiCad install>/bin/python.exe" -X utf8 tools/mount_check.py BOARD.kicad_pcb [options]

A soldered standoff, nut or spacer needs copper, a mask opening and, when it is soldered into the board, a plated hole.
A hole drawn on the board edge layer, an unplated pad, or a ring that exists only on a drawing, silk or courtyard
layer looks right in every picture and passes DRC, netlist parity and the mechanical clash check, and the part cannot
be soldered. This check looks at the pads.

Which parts: references matching --solder, and parts whose footprint name or value says soldered hardware (SMTSO...,
"solder nut", "solder standoff", "SMT spacer" and the like; --no-auto turns this off). Other makers name their parts
otherwise, so name those with --solder and state --expect.

Findings (exit 1):
    missing part       --expect N: another number of soldered hardware parts than N (a hole drawn as a plain cut-out is
                       no part at all, so state the number)
    no soldered hardware found   no part matched and no --expect was given (a check that finds nothing passes nothing)
    no solder land     no pad of the part has copper on the solder side, or none round one of its holes
    unplated hole      an unplated hole with no copper land round it
    narrow ring        the copper round a hole is narrower than --min-ring on the solder side. Measured hole by hole
                       on the pad's real copper (drill offset and custom shapes included): a pad that encloses the
                       hole gives its narrowest width; separate lands beside the hole (within 2 mm) each give their
                       radial width and the narrowest counts
    no mask opening    a land round a hole (or any land of a part with no hole) is covered with solder mask
Information (never fails):
    cut-out            circles on the board edge layer with a diameter of --cutout-min to --cutout-max mm: a screw can
                       pass, nothing can be soldered there

Options:
    --solder GLOBS     references of soldered hardware, comma-separated (default: only the automatic ones)
    --expect N         the number of soldered hardware parts the assembly has
    --min-ring MM      (0.5)
    --side SIDE        solder side: part (the footprint's own side, default), top, bottom or any
    --cutout-min MM    (1.8)   --cutout-max MM   (8.0)
    --no-auto          only the parts named by --solder
"""
import argparse
import fnmatch
import math
import re
import sys

import pcbnew

AUTO = re.compile(r"SMTSO|(?:solder|smt|smd)[ _-]*(?:nut|stand-?off|spacer)|(?:nut|stand-?off|spacer)[ _-]*(?:solder|smt|smd)",
                  re.I)


REACH = 2.0e6                                   # a land beside a hole counts when it starts within 2 mm of the hole


def mm(v):
    return v / 1e6


def copper(pad, layer):
    """The pad's copper on one layer as a polygon set: offset shape, custom primitives and all."""
    ps = pcbnew.SHAPE_POLY_SET()
    pad.TransformShapeToPolygon(ps, layer, 0, 2000, pcbnew.ERROR_INSIDE)
    return ps


def chains(ps):
    """(outline, [holes]) of each polygon, as lists of (x, y)."""
    def pts(ch):
        return [(ch.CPoint(i).x, ch.CPoint(i).y) for i in range(ch.PointCount())]
    return [(pts(ps.Outline(i)), [pts(ps.Hole(i, k)) for k in range(ps.HoleCount(i))]) for i in range(ps.OutlineCount())]


def seg_dist(c, a, b):
    ax, ay, bx, by = a[0] - c[0], a[1] - c[1], b[0] - c[0], b[1] - c[1]
    dx, dy = bx - ax, by - ay
    t = 0.0 if dx == dy == 0 else max(0.0, min(1.0, -(ax * dx + ay * dy) / (dx * dx + dy * dy)))
    return math.hypot(ax + t * dx, ay + t * dy)


def edge_dist(c, pts):
    return min(seg_dist(c, pts[i - 1], pts[i]) for i in range(len(pts))) if pts else math.inf


def inside(c, pts):
    x, y, n, hit = c[0], c[1], len(pts), False
    for i in range(n):
        (x1, y1), (x2, y2) = pts[i - 1], pts[i]
        if (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
            hit = not hit
    return hit


def ring_round(c, r, pad, layer):
    """Narrowest copper round a hole of radius r at c that this pad gives on layer: ('ring', width) when the pad's
    copper encloses the hole, ('segment', radial width) when it lies beside the hole within reach of a land, None when
    it is too far away to be part of one."""
    best = None
    for outer, holes in chains(copper(pad, layer)):
        if not outer:
            continue
        if inside(c, outer):
            inner = r
            limit = edge_dist(c, outer)
            for h in holes:
                if inside(c, h):                # a ring-shaped land: the copper starts at its own hole's edge
                    inner = max(inner, max(math.dist(c, q) for q in h))
                else:
                    limit = min(limit, edge_dist(c, h))
            w = limit - inner
            if best is None or best[0] != "ring" or w > best[1]:
                best = ("ring", w)
        elif best is None or best[0] != "ring":
            near = max(r, edge_dist(c, outer))
            if near <= r + REACH:
                w = max(math.dist(c, q) for q in outer) - near
                if best is None or w < best[1]:
                    best = ("segment", w)
    return best


def sides(fp, side):
    if side == "any":
        return [(pcbnew.F_Cu, pcbnew.F_Mask), (pcbnew.B_Cu, pcbnew.B_Mask)]
    bottom = fp.IsFlipped() if side == "part" else side == "bottom"
    return [(pcbnew.B_Cu, pcbnew.B_Mask) if bottom else (pcbnew.F_Cu, pcbnew.F_Mask)]


def side_findings(pads, cu, mask, min_ring):
    """Findings of one part on one solder side, judged hole by hole on the copper round each hole."""
    land = [p for p in pads if p.GetAttribute() != pcbnew.PAD_ATTRIB_NPTH and p.IsOnLayer(cu)]
    drills = [p for p in pads if p.GetDrillSize().x > 0]
    if not land:
        unplated = drills and all(p.GetAttribute() == pcbnew.PAD_ATTRIB_NPTH for p in drills)
        return ["unplated hole" if unplated else "no solder land"]
    out = []
    if not drills:                              # a surface part with no hole: every land must be open
        if not all(p.IsOnLayer(mask) for p in land):
            out.append("no mask opening")
        return out
    for h in drills:
        c = (h.GetPosition().x, h.GetPosition().y)
        r = max(h.GetDrillSize().x, h.GetDrillSize().y) / 2
        found = [(p, ring_round(c, r, p, cu)) for p in land]
        rings = [(p, g[1]) for p, g in found if g and g[0] == "ring"]
        used = rings or [(p, g[1]) for p, g in found if g]
        where = "hole at %.2f, %.2f" % (mm(c[0]), mm(c[1]))
        if not used:
            out.append(("unplated hole, no land round the %s" if h.GetAttribute() == pcbnew.PAD_ATTRIB_NPTH
                        else "no solder land round the %s") % where)
            continue
        # enclosing copper: the widest ring counts; separate lands beside the hole: the narrowest counts
        width = max(w for _, w in rings) if rings else min(w for _, w in used)
        if width < min_ring * 1e6 - 1:
            out.append("narrow ring (%.2f mm) round the %s" % (mm(width), where))
        if not all(p.IsOnLayer(mask) for p, _ in used):
            out.append("no mask opening on the land round the %s" % where)
    return out


def part_findings(fp, side, min_ring):
    """Findings of one part: the best solder side counts (with --side any)."""
    pads = list(fp.Pads())
    best = None
    for cu, mask in sides(fp, side):
        out = side_findings(pads, cu, mask, min_ring)
        if best is None or len(out) < len(best):
            best = out
    return best


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("board")
    ap.add_argument("--solder", default="")
    ap.add_argument("--expect", type=int)
    ap.add_argument("--min-ring", type=float, default=0.5)
    ap.add_argument("--side", choices=("part", "top", "bottom", "any"), default="part")
    ap.add_argument("--cutout-min", type=float, default=1.8)
    ap.add_argument("--cutout-max", type=float, default=8.0)
    ap.add_argument("--no-auto", action="store_true")
    a = ap.parse_args()
    board = pcbnew.LoadBoard(a.board)
    globs = [g.strip() for g in a.solder.split(",") if g.strip()]

    def wanted(fp):
        if any(fnmatch.fnmatchcase(fp.GetReference(), g) for g in globs):
            return True
        return not a.no_auto and bool(AUTO.search(fp.GetFPIDAsString() + " " + fp.GetValue()))

    parts = sorted((f for f in board.GetFootprints() if wanted(f)), key=lambda f: f.GetReference())
    bad = 0
    for fp in parts:
        found = part_findings(fp, a.side, a.min_ring)
        bad += bool(found)
        p = fp.GetPosition()
        print("%-4s %-8s at %.2f, %.2f  %s" % ("FAIL" if found else "ok", fp.GetReference(), mm(p.x), mm(p.y),
                                               "; ".join(found) or "plated or surface land, open mask"))
    if a.expect is None and not parts:
        bad += 1
        print("FAIL no soldered hardware found: name it with --solder, or state --expect 0 if the board has none")
    if a.expect is not None and len(parts) != a.expect:
        bad += 1
        print("FAIL missing part: %d soldered hardware parts on the board, %d expected" % (len(parts), a.expect))
    shapes = list(board.GetDrawings()) + [g for f in board.GetFootprints() for g in f.GraphicalItems()]
    cut = [s for s in shapes if s.GetLayer() == pcbnew.Edge_Cuts and hasattr(s, "GetShape")
           and s.GetShape() == pcbnew.SHAPE_T_CIRCLE and a.cutout_min <= 2 * mm(s.GetRadius()) <= a.cutout_max]
    for s in cut:
        c = s.GetCenter()
        print("info cut-out of %.2f mm at %.2f, %.2f: nothing can be soldered here" % (2 * mm(s.GetRadius()), mm(c.x), mm(c.y)))
    print("RESULT: %s (%d soldered hardware parts, %d findings, %d round cut-outs)"
          % ("FAIL" if bad else "PASS", len(parts), bad, len(cut)))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
