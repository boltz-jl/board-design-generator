"""Routing flow: add length to routed nets with serpentines (trombone bumps), for skew matching.

Run with KiCad's bundled Python (it has pcbnew):

    "<KiCad install>/bin/python.exe" tools/length_tune.py BOARD.kicad_pcb --add NET=MM [--add NET=MM ...]
        [--pair P,N=MM ...] [-o OUT.kicad_pcb] [--gap 0.3] [--hmax 1.0] [--clearance 0.10] [--hole-clearance 0.25]
        [--avoid U1,U2] [--layers In2.Cu,In4.Cu]

For each net, the straight tracks of the net (longest first; on --layers if given) are tried in turn; no bump
goes inside the courtyards of the --avoid footprints (BGA fields leave no room there). On a track a row of one-sided bumps
is laid on either side, its height solved so the net gains the asked length (to 0.01 mm), the row slid along
the track until no new segment comes nearer than --clearance to copper of another net (tracks, vias, pads,
zones on that layer) or nearer than --hole-clearance to a drilled hole. The first fit replaces the track.
A net that fits on no single track is split over several, longest first.

Geometry: legs --gap apart centre to centre (default 0.3 mm, three track widths of 0.10 mm: the usual rule
against a serpentine coupling to itself), corners mitred at 45 degrees, bump height at most --hmax.

A differential pair is tuned as a pair with --pair P,N=MM: both halves gain MM (their mean) from coupled bumps, one
bump row on the pair's centreline offset to both halves (bdgen/layout/serpentine.py coupled_path, the geometry of
the route stage's coupled tuning in bdgen/layout/lengthmatch.py), so the halves stay at their gap and keep their
coupling. Only stretches where the two halves run side by side on one layer (parallel, at most 1 mm apart) are used,
longest first; legs |e| + max(--gap, 3 widths) apart. Each half's new copper is checked as in the single-track
mode, and the N half against the new P half as well. Tuning one half of a pair alone with --add opens a gap in the
pair; use it for skew, a little at a time, where no coupled row fits.

Locked tracks are touched only with --locked (critical routes locked in routing step 1 are tuned as part of
that step); the new segments keep the lock. The input board is never overwritten (default output <board>_tuned.kicad_pcb).
Prints per net the length asked and added; the person checks the result in the DRC and the length report.
"""
import argparse
import math
import os
import sys

import importlib.util

import pcbnew

# The bump geometry is shared with the in-memory route stage (bdgen/layout/lengthmatch.py). Loaded by file path, so
# KiCad's Python needs nothing of board-design-generator but this one dependency-free module.
_SP = importlib.util.spec_from_file_location(
    "bdgen_serpentine", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                     "bdgen", "layout", "serpentine.py"))
_serp = importlib.util.module_from_spec(_SP)
_SP.loader.exec_module(_serp)
bump_path, path_len = _serp.bump_path, _serp.path_len

MM = pcbnew.FromMM


def mm(v):
    return pcbnew.ToMM(v)


def vec(x, y):
    return pcbnew.VECTOR2I(int(round(x)), int(round(y)))


class Obstacles:
    def __init__(self, board, layer, net, clearance, hole_clearance):
        self.items = []             # (bbox, shape, clearance, uuid): other nets, and the net's own tracks (a bump
        #                             must not run into another part of its own route); tracks carry their uuid
        for t in board.GetTracks():
            if t.IsOnLayer(layer):
                own = t.GetNetCode() == net
                if not own or t.GetClass() == "PCB_TRACK":
                    self.items.append((t.GetBoundingBox(), t.GetEffectiveShape(layer), clearance,
                                       t.m_Uuid.AsString() if t.GetClass() == "PCB_TRACK" else None))
            if t.GetClass() == "PCB_VIA":
                self.items.append((t.GetBoundingBox(), t.GetEffectiveHoleShape(), hole_clearance, None))
        for fp in board.GetFootprints():
            for p in fp.Pads():
                if p.IsOnLayer(layer) and p.GetNetCode() != net:
                    self.items.append((p.GetBoundingBox(), p.GetEffectiveShape(layer), clearance, None))
                if p.HasHole():
                    self.items.append((p.GetBoundingBox(), p.GetEffectiveHoleShape(), hole_clearance, None))
        for z in board.Zones():
            if z.IsOnLayer(layer) and (z.GetIsRuleArea() or z.GetNetCode() != net):
                self.items.append((z.GetBoundingBox(), z.GetEffectiveShape(layer), 0 if z.GetIsRuleArea() else clearance,
                                   None))

    def free(self, a, b, width, skip, boxes=(), extra=()):
        """the segment a-b of this width clears every obstacle but the tracks named in skip (a uuid or a set of
        them), the boxes, and the extra shapes (new copper of another net, at the clearance)"""
        skip = {skip} if isinstance(skip, str) else set(skip or ())
        seg = pcbnew.SHAPE_SEGMENT(a, b, width)
        lo_x, hi_x, lo_y, hi_y = min(a.x, b.x), max(a.x, b.x), min(a.y, b.y), max(a.y, b.y)
        for bb in boxes:
            if not (bb.GetRight() < lo_x or bb.GetLeft() > hi_x or bb.GetBottom() < lo_y or bb.GetTop() > hi_y):
                return False
        pad = width + MM(1)
        for shape, clr in extra:
            if shape.Collide(seg, clr):
                return False
        for bb, shape, clr, own in self.items:
            if own is not None and own in skip:
                continue
            if (bb.GetRight() < lo_x - pad or bb.GetLeft() > hi_x + pad or bb.GetBottom() < lo_y - pad
                    or bb.GetTop() > hi_y + pad):
                continue
            if shape.Collide(seg, clr):
                return False
        return True


def try_track(board, t, add, args, boxes, obstacles_by_layer):
    """lay bumps on t adding `add` (nm); returns the length added (nm) or 0"""
    a, b = t.GetStart(), t.GetEnd()
    S = math.hypot(b.x - a.x, b.y - a.y)
    w = t.GetWidth()
    s, c = MM(args.gap), MM(min(args.gap / 4, 0.05))
    margin = MM(args.margin)
    room = S - 2 * margin
    if room < 2 * s:
        return 0
    u = ((b.x - a.x) / S, (b.y - a.y) / S)
    kmax = int(room // (2 * s))
    hmax, hmin = MM(args.hmax), 2 * c + w
    layer = t.GetLayer()
    if layer not in obstacles_by_layer:
        obstacles_by_layer[layer] = {}
    obs = obstacles_by_layer[layer].get(t.GetNetCode())
    if obs is None:
        obs = obstacles_by_layer[layer][t.GetNetCode()] = Obstacles(board, layer, t.GetNetCode(), MM(args.clearance),
                                                                     MM(args.hole_clearance))
    for k in range(1, kmax + 1):
        # bumps add 2(h - 2c) + 4c*sqrt2 - 4c per bump over the straight run of 2s; solve h
        per = add / k
        h = _serp.bump_height(per, c)
        if h > hmax:
            continue
        if h < hmin:
            break
        span = 2 * s * k
        steps = max(1, int((room - span) // MM(0.1)))
        for side in (1, -1):
            n = (-u[1] * side, u[0] * side)
            for i in range(steps + 1):
                # from the middle outwards
                off = (room - span) / 2 + ((i + 1) // 2) * MM(0.1) * (1 if i % 2 else -1)
                if off < 0 or off > room - span:
                    continue
                start = (a.x + u[0] * (margin + off), a.y + u[1] * (margin + off))
                pts = bump_path(start, u, n, s, h, k, c)
                vs = [vec(*p) for p in pts]
                me = t.m_Uuid.AsString()
                if all(obs.free(p, q, w, me, boxes) for p, q in zip(vs, vs[1:])):
                    added = path_len(pts) - span
                    lay(board, t, a, b, vs)
                    return added
    return 0


def obstacles_for(board, layer, net, args, cache):
    obs = cache.setdefault(layer, {}).get(net)
    if obs is None:
        obs = cache[layer][net] = Obstacles(board, layer, net, MM(args.clearance), MM(args.hole_clearance))
    return obs


def pair_spans(board, pnet, nnet, args, layers):
    """(tP, tN, u, nl, e, t0, t1) for every stretch where the pair's halves run side by side on one layer: u the
    direction of P's track, nl its left normal, e the signed offset from P's line to N's along nl, [t0, t1] the
    shared extent along u from P's start; longest first"""
    def tracks(code):
        return [t for t in board.GetTracks() if t.GetClass() == "PCB_TRACK" and t.GetNetCode() == code
                and (args.locked or not t.IsLocked()) and (not layers or t.GetLayer() in layers)
                and t.GetLength() > 0]
    out = []
    for tp in tracks(pnet):
        a, b = tp.GetStart(), tp.GetEnd()
        L = math.hypot(b.x - a.x, b.y - a.y)
        u = ((b.x - a.x) / L, (b.y - a.y) / L)
        nl = (-u[1], u[0])
        for tn in tracks(nnet):
            if tn.GetLayer() != tp.GetLayer():
                continue
            c, d = tn.GetStart(), tn.GetEnd()
            Ln = math.hypot(d.x - c.x, d.y - c.y)
            v = ((d.x - c.x) / Ln, (d.y - c.y) / Ln)
            if abs(u[0] * v[1] - u[1] * v[0]) > 1e-6:
                continue
            e = (c.x - a.x) * nl[0] + (c.y - a.y) * nl[1]
            if abs(e) < 1 or abs(e) > MM(1.0):
                continue
            ta = (c.x - a.x) * u[0] + (c.y - a.y) * u[1]
            tb = (d.x - a.x) * u[0] + (d.y - a.y) * u[1]
            t0, t1 = max(0.0, min(ta, tb)), min(L, max(ta, tb))
            if t1 - t0 > 0:
                out.append((tp, tn, u, nl, e, t0, t1))
    out.sort(key=lambda r: -(r[6] - r[5]))
    return out


def try_pair(board, row, add, args, boxes, cache):
    """lay one coupled bump row on a side-by-side stretch adding about `add` (nm) to each half; returns the
    (P gain, N gain) in nm, or None"""
    tp, tn, u, nl, e, t0, t1 = row
    w = max(tp.GetWidth(), tn.GetWidth())
    lead = MM(0.05) + abs(e)
    sp = abs(e) + max(MM(args.gap), 3.0 * w)
    margin = MM(args.margin)
    room = (t1 - t0) - 2 * margin - 2 * lead
    if room < 2 * sp:
        return None
    a = tp.GetStart()
    C = (a.x + nl[0] * e / 2, a.y + nl[1] * e / 2)
    kmax = int(room // (2 * sp))
    c = _serp.coupled_mitre(sp, e, MM(0.05))
    hmax = MM(args.hmax)
    obsP = obstacles_for(board, tp.GetLayer(), tp.GetNetCode(), args, cache)
    obsN = obstacles_for(board, tn.GetLayer(), tn.GetNetCode(), args, cache)
    skip = {tp.m_Uuid.AsString(), tn.m_Uuid.AsString()}
    # the halves keep the gap they had (a pair's gap may be below the board clearance), less rounding
    gap_pn = max(0, min(MM(args.clearance), abs(e) - (tp.GetWidth() + tn.GetWidth()) / 2) - MM(0.002))
    n_fwd = (tn.GetEnd().x - tn.GetStart().x) * u[0] + (tn.GetEnd().y - tn.GetStart().y) * u[1] > 0
    for k in range(1, kmax + 1):
        h = _serp.bump_height(add / k, c)
        if h > hmax:
            continue
        if h < 2 * c + abs(e) + w:          # the inner half's legs must stay a track and a gap apart
            break
        span = 2 * sp * k
        steps = max(1, int((room - span) // MM(0.1)))
        for side in (1, -1):
            nb = (nl[0] * side, nl[1] * side)
            for j in range(steps + 1):
                off = (room - span) / 2 + ((j + 1) // 2) * MM(0.1) * (1 if j % 2 else -1)
                if off < 0 or off > room - span:
                    continue
                ts = t0 + margin + lead + off
                got = _serp.coupled_path((C[0] + u[0] * ts, C[1] + u[1] * ts), u, nb, e, sp, h, k, c, lead)
                if got is None:
                    continue
                _, pP, pN = got
                vP = [vec(*q) for q in pP]
                vN = [vec(*q) for q in (pN if n_fwd else pN[::-1])]
                # the new copper only: the straight runs from the track's ends to the row lie on the track as it
                # was (as in the single-track mode)
                if not all(obsP.free(p, q, tp.GetWidth(), skip, boxes) for p, q in zip(vP, vP[1:])
                           if p.x != q.x or p.y != q.y):
                    continue
                # N against the other nets and its own route, and against P's new copper
                newP = [(pcbnew.SHAPE_SEGMENT(p, q, tp.GetWidth()), gap_pn)
                        for p, q in zip(vP, vP[1:]) if p.x != q.x or p.y != q.y]
                if not all(obsN.free(p, q, tn.GetWidth(), skip, boxes, newP) for p, q in zip(vN, vN[1:])
                           if p.x != q.x or p.y != q.y):
                    continue
                gP = path_len(pP) - (span + 2 * lead)
                gN = path_len(pN) - (span + 2 * lead)
                lay(board, tp, tp.GetStart(), tp.GetEnd(), vP)
                lay(board, tn, tn.GetStart(), tn.GetEnd(), vN)
                return gP, gN
    return None


def tune_pair(board, spec, args, boxes, layers):
    """--pair P,N=MM: coupled rows until both halves gained MM (their mean); returns (asked, P gain, N gain) nm"""
    names, val = spec.rsplit("=", 1)
    pn, nn = [x.strip() for x in names.split(",")]
    want = MM(float(val))
    P, N = board.FindNet(pn), board.FindNet(nn)
    if not P or not N:
        return None
    left, gP, gN = want, 0.0, 0.0
    for _round in range(20):
        if left < MM(0.01):
            break
        got = None
        cache = {}                          # obstacles stay valid until a row is laid
        for row in pair_spans(board, P.GetNetCode(), N.GetNetCode(), args, layers):
            got = try_pair(board, row, left, args, boxes, cache)
            if not got:
                for frac in (0.75, 0.5, 0.25):
                    got = try_pair(board, row, left * frac, args, boxes, cache)
                    if got:
                        break
            if got:
                break                       # tracks changed: scan the stretches again
        if not got:
            break
        gP += got[0]
        gN += got[1]
        left -= 0.5 * (got[0] + got[1])
    return want, gP, gN


def lay(board, t, a, b, vs):
    """replace t by a -> vs[0], the bumps, vs[-1] -> b"""
    chain = [a] + vs + [b]
    for p, q in zip(chain, chain[1:]):
        if p.x == q.x and p.y == q.y:
            continue
        n = pcbnew.PCB_TRACK(board)
        n.SetStart(p)
        n.SetEnd(q)
        n.SetWidth(t.GetWidth())
        n.SetLayer(t.GetLayer())
        n.SetNetCode(t.GetNetCode())
        n.SetLocked(t.IsLocked())
        board.Add(n)
    t.SetEnd(t.GetStart())          # zero length; deleted after the run (Remove() breaks the board object)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("board")
    ap.add_argument("--add", action="append", default=[], help="NET=MM: length to add to the net")
    ap.add_argument("--pair", action="append", default=[], metavar="P,N=MM",
                    help="length to add to both halves of a differential pair, with coupled bumps")
    ap.add_argument("-o", "--out")
    ap.add_argument("--gap", type=float, default=0.3, help="leg pitch, centre to centre, mm")
    ap.add_argument("--hmax", type=float, default=1.0, help="largest bump height, mm")
    ap.add_argument("--margin", type=float, default=0.3, help="kept straight at each end of a track, mm")
    ap.add_argument("--clearance", type=float, default=0.10)
    ap.add_argument("--hole-clearance", type=float, default=0.25)
    ap.add_argument("--avoid", default="", help="footprints (comma separated) whose courtyards get no bumps")
    ap.add_argument("--locked", action="store_true", help="tune locked tracks too")
    ap.add_argument("--layers", default="", help="layers (comma separated KiCad or user names) to tune on")
    a = ap.parse_args()
    src = os.path.abspath(a.board)
    out = os.path.abspath(a.out or src.replace(".kicad_pcb", "_tuned.kicad_pcb"))
    if out == src:
        sys.exit("refusing to overwrite the input board")
    board = pcbnew.LoadBoard(src)
    boxes = []
    for ref in filter(None, a.avoid.split(",")):
        fp = board.FindFootprintByReference(ref)
        if fp:
            boxes.append(fp.GetCourtyard(pcbnew.F_CrtYd if not fp.IsFlipped() else pcbnew.B_CrtYd).BBox())
    layers = {board.GetLayerID(L) for L in filter(None, a.layers.split(","))}
    obstacles = {}
    worst = 0.0
    for spec in a.add:
        name, val = spec.rsplit("=", 1)
        want = MM(float(val))
        net = board.FindNet(name)
        if not net:
            print("%-28s no such net" % name)
            continue
        cands = [t for t in board.GetTracks() if t.GetClass() == "PCB_TRACK" and t.GetNetCode() == net.GetNetCode()
                 and (a.locked or not t.IsLocked()) and (not layers or t.GetLayer() in layers)]
        cands.sort(key=lambda t: -t.GetLength())
        left = want
        for t in cands:
            if left < MM(0.01):
                break
            got = try_track(board, t, left, a, boxes, obstacles)
            if not got:
                # split: as much as this track takes, in steps of a quarter
                for frac in (0.75, 0.5, 0.25):
                    got = try_track(board, t, left * frac, a, boxes, obstacles)
                    if got:
                        break
            if got:
                left -= got
                obstacles.clear()           # new copper of this net: other nets' obstacle sets are stale
        print("%-28s asked %6.2f mm, added %6.2f mm%s" % (name, mm(want), mm(want - left),
                                                        "" if left < MM(0.01) else "  SHORT by %.2f" % mm(left)))
        worst = max(worst, mm(left))
    for spec in a.pair:
        res = tune_pair(board, spec, a, boxes, layers)
        if res is None:
            print("%-28s no such net" % spec.rsplit("=", 1)[0])
            worst = max(worst, 1.0)
            continue
        want, gP, gN = res
        short = mm(want - 0.5 * (gP + gN))
        print("%-28s asked %6.2f mm, added P %6.2f mm, N %6.2f mm (coupled)%s"
              % (spec.rsplit("=", 1)[0], mm(want), mm(gP), mm(gN), "" if short < 0.01 else "  SHORT by %.2f" % short))
        worst = max(worst, short)
    for t in [t for t in board.GetTracks() if t.GetClass() == "PCB_TRACK" and t.GetLength() == 0]:
        board.Delete(t)
    board.Save(out)
    print("written", out)
    return 1 if worst >= 0.01 else 0


if __name__ == "__main__":
    sys.exit(main())
