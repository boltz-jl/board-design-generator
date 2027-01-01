#!/usr/bin/env python3
"""Move small two-pad parts out of the way of stuck ends: the part's own unlocked copper is taken up, the part goes
to a nearby site clear of other nets, and a router lays its nets again afterwards.

Run with KiCad's bundled Python (it has pcbnew and numpy):

    "<KiCad>/bin/python.exe" tools/move_reroute.py IN.kicad_pcb OUT.kicad_pcb --from-report RIP.json
        [--refs R1,C2,...] [--targets T.json] [--max-parts 20] [--r 3.0] [--step 0.1] [--decap-mm 2.0] [--report OUT.json]

knowledge/routing_completion.md, "Order of the passes". Which parts: --refs, or the parts whose pads blocked the via
sites of stuck ends in a tools/fanout_rip.py report ("blocking_parts" of its "no site" rows), most often first.
Every move needs an objective: a part is moved away from the stuck ends it blocked (from --from-report) or towards
its own target (--targets, a JSON object {"REF": [dx, dy]}: an offset in mm from where the part stands, as a
placement tool's routability relief suggests). A part with neither is left ("no objective"): without one the
search used to take the nearest legal site, a pointless move that still took up the part's copper. A part with
stuck ends ignores its target (clearing a site for a stuck end comes first). Without --refs, the parts tried are
the blocking parts of the report, most often first, then the parts of --targets.
Only two-pad parts whose reference matches --passive-re (R, C, L, FB) are moved, and only when the footprint is not
locked, no locked copper touches a pad, and no pad is on a net of a class matching --protect-class or on a half of
a differential pair (moving a pair's series part takes one half away from the other). By default only shunt parts
move, with one pad on a ground (--gnd-re) or supply (--supply-re) net: a series part sits inline on a route, and
moving one broke that route (--allow-series to move them anyway).

For each part, in turn:
- its own copper is taken up: unlocked tracks and vias reached from its pads through joints of two pieces only. The
  walk stops at another part's pad, a locked item and a via that carries other copper of the net; at a junction
  (three or more pieces meet) the piece up to the junction is taken and the junction stays (taking up less leaves a
  dangling stub where the pad's track met the junction);
- every site within --r mm (grid --step, the four rotations, the same side) is tested as tools/fit_part.py tests
  one: courtyard (grown by --crt) clear of other courtyards, each pad clear of other nets' copper (--clr), of holes
  (--hole-clr) and of the edge, pad centres inside the outline;
- a decoupling capacitor (a C with one pad on a ground net, --gnd-re, and one on a net that a pad of an IC,
  --ic-re, within --decap-search mm also has) stays within --decap-mm of the nearest such IC pad, pad edge to pad
  edge, or no further than it was;
- of the sites left, the one whose pads lie furthest from the stuck ends the part blocked wins (ties: nearest to
  where it was); a part whose best site is not at least 0.2 mm further from them than now is left. With a target,
  the site nearest the target wins (a rotation counts 0.05 mm against it), and the part is left unless that site
  closes at least half the distance to the target, and at least 0.2 mm. The moved
  part's pads then count as obstacles for the next part.

Nothing is routed here. Route the moved parts' nets (tools/hop_router.py, tools/fanout_rip.py) and judge the board
as a whole; keep the result only where the open count fell. The report lists every move (from, to, rotation,
copper taken up) so that a move can be undone by hand. --dry-run writes only the report.
"""
import argparse
import json
import math
import os
import re
import sys

import pcbnew

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _boardgeo as bg  # noqa: E402
import hop_router as H  # noqa: E402

F, MM = pcbnew.FromMM, pcbnew.ToMM


def uid(it):
    return it.m_Uuid.AsString()


def own_copper(board, fp):
    """unlocked tracks and vias that belong to this part alone: walked from its pads through two-piece joints"""
    pads = list(fp.Pads())
    nets = {p.GetNetCode() for p in pads if p.GetNetCode() > 0}
    tracks = [t for t in board.GetTracks() if t.GetNetCode() in nets]
    others = [p for f in board.GetFootprints() if uid(f) != uid(fp) for p in f.Pads() if p.GetNetCode() in nets]

    def touches_pad(pt, padlist, net):
        return [p for p in padlist if p.GetNetCode() == net and p.HitTest(pt, 0)]

    def pieces_at(pt, net, skip):
        out = []
        for t in tracks:
            if t.GetNetCode() != net or uid(t) in skip:
                continue
            if t.GetClass() == "PCB_VIA":
                if t.HitTest(pt, 0):
                    out.append(t)
            elif (t.GetStart() - pt).EuclideanNorm() <= t.GetWidth() // 2 or \
                    (t.GetEnd() - pt).EuclideanNorm() <= t.GetWidth() // 2:
                out.append(t)
        return out

    taken = {}
    for pad in pads:
        net = pad.GetNetCode()
        if net <= 0:
            continue
        start = [t for t in tracks if t.GetNetCode() == net and t.GetClass() != "PCB_VIA" and
                 (pad.HitTest(t.GetStart(), 0) or pad.HitTest(t.GetEnd(), 0))]
        start += [t for t in tracks if t.GetNetCode() == net and t.GetClass() == "PCB_VIA" and
                  pad.HitTest(t.GetPosition(), 0)]
        stack = [(t, pad) for t in start]
        while stack:
            t, came = stack.pop()
            if uid(t) in taken or t.IsLocked():
                continue
            if t.GetClass() == "PCB_VIA":
                # a via is the part's own only when nothing else of the net joins it
                more = [o for o in pieces_at(t.GetPosition(), net, set(taken) | {uid(t)})
                        if not (came is not pad and uid(o) == uid(came))]
                if more or touches_pad(t.GetPosition(), others, net):
                    continue
                taken[uid(t)] = t
                continue
            far = [q for q in (t.GetStart(), t.GetEnd()) if not (came is pad and pad.HitTest(q, 0))]
            if not far:
                taken[uid(t)] = t
                continue
            ok, junction, nxt = True, False, []
            for q in far:
                if touches_pad(q, others, net):
                    ok = False                   # reaches another part's pad: a real route, leave it
                    break
                ps = pieces_at(q, net, set(taken) | {uid(t)})
                if len(ps) > 1:
                    junction = True              # the piece up to a junction is ours; the junction stays
                    continue
                nxt += ps
            if not ok:
                continue
            taken[uid(t)] = t
            if not junction:
                stack += [(o, t) for o in nxt]
    return list(taken.values())


def pad_gap(a, b):
    """copper gap between two pads, mm (0 when they touch)"""
    sa = a.GetEffectiveShape(a.GetLayer() if a.GetLayer() >= 0 else pcbnew.F_Cu)
    sb = b.GetEffectiveShape(b.GetLayer() if b.GetLayer() >= 0 else pcbnew.F_Cu)
    if sa.Collide(sb, 0):
        return 0.0
    lo, hi = 0.0, 50.0
    for _ in range(20):
        mid = (lo + hi) / 2
        if sa.Collide(sb, F(mid)):
            hi = mid
        else:
            lo = mid
    return hi


def served_pin(board, fp, a):
    """(IC pad, gap now) for a decoupling capacitor, else None"""
    if not fp.GetReference().startswith("C"):
        return None
    pads = list(fp.Pads())
    gre = re.compile(a.gnd_re, re.I)
    gnd = [p for p in pads if p.GetNetname() and gre.search(p.GetNetname())]
    sig = [p for p in pads if p.GetNetname() and not gre.search(p.GetNetname())]
    if not gnd or len(sig) != 1:
        return None
    sp = sig[0]
    ic = re.compile(a.ic_re)
    best = None
    for f in board.GetFootprints():
        if not ic.search(f.GetReference()):
            continue
        for p in f.Pads():
            if p.GetNetCode() != sp.GetNetCode():
                continue
            d = MM((p.GetPosition() - sp.GetPosition()).EuclideanNorm())
            if d <= a.decap_search and (best is None or d < best[1]):
                best = (p, d)
    if best is None:
        return None
    return best[0], pad_gap(sp, best[0])


def build_args(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument("board")
    ap.add_argument("out")
    ap.add_argument("--from-report", default="", help="fanout_rip.py report (blocking_parts of its no-site rows)")
    ap.add_argument("--refs", default="", help="REF,REF: the parts to try, in this order")
    ap.add_argument("--skip-refs", default="", help="REF,REF: never move these")
    ap.add_argument("--max-parts", type=int, default=20)
    ap.add_argument("--r", type=float, default=3.0, help="search radius, mm")
    ap.add_argument("--step", type=float, default=0.1, help="search grid, mm")
    ap.add_argument("--clr", type=float, default=0.127, help="pad to other nets' copper, mm")
    ap.add_argument("--hole-clr", type=float, default=0.25, help="pad to holes, mm")
    ap.add_argument("--crt", type=float, default=0.05, help="courtyard growth, mm")
    ap.add_argument("--edge", type=float, default=None, help="copper to edge, mm (default: the board's, >= 0.3)")
    ap.add_argument("--decap-mm", type=float, default=2.0, help="a decoupling cap stays this close to its IC pad")
    ap.add_argument("--decap-search", type=float, default=4.0, help="IC pads this near a cap make it a decap, mm")
    ap.add_argument("--ic-re", default=r"^U\d", help="regex: references of ICs a cap may decouple")
    ap.add_argument("--gnd-re", default=r"(^|/)(A|D|P)?GND", help="regex: ground nets")
    ap.add_argument("--supply-re", default=r"(^|/)\+|VCC|VDD|VBUS|VBAT", help="regex: supply nets")
    ap.add_argument("--allow-series", action="store_true",
                    help="also move series parts (no pad on ground or a supply); off by default")
    ap.add_argument("--passive-re", default=r"^(R|C|L|FB)\d+$", help="regex: references that may be moved")
    ap.add_argument("--protect-class", default="", help="regex: parts with a pad on these classes stay")
    ap.add_argument("--targets", default="",
                    help='JSON {"REF": [dx, dy]}: move each part towards this offset from where it stands, mm')
    ap.add_argument("--report", default="")
    ap.add_argument("--dry-run", action="store_true")
    return ap.parse_args(argv)


def main(argv=None):
    a = build_args(argv)
    b = pcbnew.LoadBoard(a.board)
    cu = list(b.GetEnabledLayers().CuStack())
    fps = {f.GetReference(): f for f in b.GetFootprints()}
    prot = re.compile(a.protect_class) if a.protect_class else None
    passive = re.compile(a.passive_re)
    skip = set(filter(None, a.skip_refs.split(",")))
    pairs = H.pair_halves({p.GetNetname() for f in b.GetFootprints() for p in f.Pads() if p.GetNetname()}
                          | {t.GetNetname() for t in b.GetTracks() if t.GetNetname()})

    blocked = {}                                 # ref -> [stuck end points]
    targets = {}
    if a.targets:
        for ref, off in json.load(open(a.targets, encoding="utf-8")).items():
            targets[ref] = (float(off[0]), float(off[1]))
    order = [r for r in a.refs.split(",") if r] if a.refs else []
    if a.from_report:
        rows = json.load(open(a.from_report, encoding="utf-8")).get("rows", [])
        count = {}
        for row in rows:
            if row.get("result") != "no site":
                continue
            for ref, n in (row.get("blocking_parts") or {}).items():
                count[ref] = count.get(ref, 0) + n
                blocked.setdefault(ref, []).append((row["x"], row["y"]))
        if not a.refs:
            order = [r for r, _ in sorted(count.items(), key=lambda kv: -kv[1])]
    if not a.refs:                               # parts with a target only are tried after the blocking parts
        order += [r for r in targets if r not in order]

    gre, sre = re.compile(a.gnd_re, re.I), re.compile(a.supply_re, re.I)

    def why_not(ref):
        f = fps.get(ref)
        if f is None:
            return "not on the board"
        if ref in skip or not passive.match(ref) or len(list(f.Pads())) != 2:
            return "not a two-pad part to move"
        if f.IsLocked():
            return "locked"
        for p in f.Pads():
            ni = p.GetNet()
            if ni is None or not p.GetNetname():
                continue
            if p.GetNetname() in pairs:
                return "on a differential pair"
            if prot is not None and prot.search(ni.GetNetClassName() or ""):
                return "protected class"
        for t in b.GetTracks():
            if t.IsLocked() and any(p.GetNetCode() == t.GetNetCode() and
                                    (p.HitTest(t.GetStart(), 0) or (t.GetClass() != "PCB_VIA" and
                                                                    p.HitTest(t.GetEnd(), 0)))
                                    for p in f.Pads()):
                return "locked copper on a pad"
        if not a.allow_series and not any(gre.search(p.GetNetname() or "") or sre.search(p.GetNetname() or "")
                                          for p in f.Pads()):
            return "a series part (no pad on ground or a supply)"
        if ref not in blocked and ref not in targets:
            return "no objective (no stuck ends from --from-report, no --targets entry)"
        return None

    cands, moves = [], []
    for ref in order:
        w = why_not(ref)
        if w is None:
            cands.append(ref)
        else:
            moves.append({"ref": ref, "result": "left", "why": w})
    cands = cands[: a.max_parts]
    edge = bg.edge_clearance(b, a.edge)
    rings = bg.outline_rings(b)
    edges = [pcbnew.SHAPE_SEGMENT(pcbnew.VECTOR2I(F(p[0]), F(p[1])), pcbnew.VECTOR2I(F(q[0]), F(q[1])), 0)
             for r in rings for p, q in zip(r, r[1:] + r[:1])] if rings else []
    for ref in cands:
        fp = fps[ref]
        side_crt = pcbnew.B_CrtYd if fp.IsFlipped() else pcbnew.F_CrtYd
        x0, y0 = MM(fp.GetPosition().x), MM(fp.GetPosition().y)
        rot0 = fp.GetOrientationDegrees()
        sv = served_pin(b, fp, a)
        taken = own_copper(b, fp)
        tk = {uid(t) for t in taken}
        R = a.r + 3
        win = pcbnew.BOX2I(pcbnew.VECTOR2I(F(x0 - R), F(y0 - R)), pcbnew.VECTOR2I(F(2 * R), F(2 * R)))
        cop, holes, crt = [], [], []
        for t in b.GetTracks():
            if uid(t) in tk or not t.GetBoundingBox().Intersects(win):
                continue
            if t.GetClass() == "PCB_VIA":
                cop += [(t.GetNetname(), L, t.GetEffectiveShape(L)) for L in cu if t.IsOnLayer(L)]
                holes.append(pcbnew.SHAPE_CIRCLE(t.GetPosition(), int(t.GetDrillValue() / 2)))
            else:
                cop.append((t.GetNetname(), t.GetLayer(), t.GetEffectiveShape(t.GetLayer())))
        for f in b.GetFootprints():
            if uid(f) == uid(fp):
                continue
            c = f.GetCourtyard(side_crt)
            if c.OutlineCount() and c.BBox().Intersects(win):
                crt.append(c.BBox())
            for p in f.Pads():
                if not p.GetBoundingBox().Intersects(win):
                    continue
                d = p.GetDrillSize()
                if d.x:
                    holes.append(pcbnew.SHAPE_CIRCLE(p.GetPosition(), int(max(d.x, d.y) / 2)))
                cop += [(p.GetNetname(), L, p.GetEffectiveShape(L)) for L in cu if p.IsOnLayer(L) and p.FlashLayer(L)]
        ends = blocked.get(ref, [])
        tgt = (x0 + targets[ref][0], y0 + targets[ref][1]) if ref in targets and not ends else None
        d0 = math.hypot(x0 - tgt[0], y0 - tgt[1]) if tgt else 0.0

        def far_from_ends():
            return min((math.dist((MM(p.GetPosition().x), MM(p.GetPosition().y)), e) for p in fp.Pads()
                        for e in ends), default=0.0)

        far0 = far_from_ends()
        best = None
        n = int(a.r / a.step)
        for rot in (rot0, rot0 + 90, rot0 + 180, rot0 + 270):
            fp.SetOrientationDegrees(rot % 360)
            for i in range(-n, n + 1):
                for j in range(-n, n + 1):
                    dx, dy = i * a.step, j * a.step
                    if math.hypot(dx, dy) > a.r + 1e-9 or (i == 0 and j == 0 and rot == rot0):
                        continue
                    X, Y = x0 + dx, y0 + dy
                    fp.SetPosition(pcbnew.VECTOR2I(F(X), F(Y)))
                    fp.BuildCourtyardCaches()
                    mb = fp.GetCourtyard(side_crt).BBox()
                    mb.Inflate(F(a.crt))
                    if any(mb.Intersects(c) for c in crt):
                        continue
                    ok = True
                    for p in fp.Pads():
                        own = p.GetNetname()
                        for L in cu:
                            if not (p.IsOnLayer(L) and p.FlashLayer(L)):
                                continue
                            s = p.GetEffectiveShape(L)
                            if any(L == ol and (not own or nn != own) and o.Collide(s, F(a.clr))
                                   for nn, ol, o in cop):
                                ok = False
                                break
                        if not ok:
                            break
                        s = p.GetEffectiveShape(fp.GetLayer())
                        q = p.GetPosition()
                        if any(s.Collide(h, F(a.hole_clr)) for h in holes) or \
                                any(s.Collide(e, F(edge)) for e in edges) or \
                                (rings and not bg.inside_rings(rings, MM(q.x), MM(q.y))):
                            ok = False
                            break
                    if not ok:
                        continue
                    if sv is not None:
                        sp = next(p for p in fp.Pads() if p.GetNetCode() == sv[0].GetNetCode())
                        if pad_gap(sp, sv[0]) > max(a.decap_mm, sv[1]) + 1e-6:
                            continue
                    far = far_from_ends() if ends else 0.0
                    if tgt:                              # nearer the target is better; a turn costs a little
                        far = -math.hypot(X - tgt[0], Y - tgt[1]) - (0.05 if rot % 360 != rot0 % 360 else 0.0)
                    key = (-round(far, 2), round(math.hypot(dx, dy), 2))
                    if best is None or key < best[0]:
                        best = (key, X, Y, rot % 360)
        # restore, then apply the chosen move
        fp.SetOrientationDegrees(rot0)
        fp.SetPosition(pcbnew.VECTOR2I(F(x0), F(y0)))
        fp.BuildCourtyardCaches()
        if best is None:
            moves.append({"ref": ref, "result": "no site"})
            print(f"  {ref:8s} no site")
            continue
        _, X, Y, rot = best
        if tgt and best[0][0] > d0 - max(0.2, 0.5 * d0):
            moves.append({"ref": ref, "result": "no better site"})
            print(f"  {ref:8s} no better site (target {d0:.2f} mm away now, best site {best[0][0]:.2f})")
            continue
        if ends and -best[0][0] <= far0 + 0.2:
            moves.append({"ref": ref, "result": "no better site"})
            print(f"  {ref:8s} no better site (pads {far0:.2f} mm from the ends now, best {-best[0][0]:.2f})")
            continue
        if not a.dry_run:
            for t in taken:
                g = t.GetParentGroup()
                if g is not None:
                    g.RemoveItem(t)
                b.Delete(t)
            fp.SetOrientationDegrees(rot)
            fp.SetPosition(pcbnew.VECTOR2I(F(X), F(Y)))
            fp.BuildCourtyardCaches()
        dpin = (sv[0].GetParentFootprint().GetReference() + "." + sv[0].GetNumber()) if sv else None
        moves.append({"ref": ref, "result": "moved", "from": [round(x0, 3), round(y0, 3), rot0],
                      "to": [round(X, 3), round(Y, 3), rot], "copper_taken_up": len(taken), "decap_pin": dpin,
                      **({"target_mm": [round(d0, 2), round(math.hypot(X - tgt[0], Y - tgt[1]), 2)]} if tgt else
                         {"pads_from_ends": [round(far0, 2), -best[0][0]]})})
        print(f"  {ref:8s} moved ({x0:.2f}, {y0:.2f}, {rot0:g}) -> ({X:.2f}, {Y:.2f}, {rot:g}), "
              f"{len(taken)} items taken up" + (f", decap of {dpin}" if dpin else ""))
    print(f"parts tried {len(cands)}: moved {sum(1 for m in moves if m['result'] == 'moved')}"
          + (" (dry run: nothing written)" if a.dry_run else ""))
    if a.report:
        with open(a.report, "w", encoding="utf-8") as fh:
            json.dump({"tool": "move_reroute", "board": os.path.basename(a.board), "moves": moves}, fh, indent=1)
    if not a.dry_run:
        bg.save(b, a.board, a.out)
        print(f"wrote {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
