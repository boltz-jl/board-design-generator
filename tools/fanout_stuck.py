#!/usr/bin/env python3
"""Fan out the stuck ends of a board's open connections: a via at the nearest free site and a straight stub to it.

Run with KiCad's bundled Python (it has pcbnew and numpy):

    "<KiCad>/bin/python.exe" tools/fanout_stuck.py IN.kicad_pcb OUT.kicad_pcb [--report OUT.json] [options]
    "<KiCad>/bin/python.exe" tools/fanout_stuck.py IN.kicad_pcb OUT.kicad_pcb --remove-unused ADDED.json

knowledge/routing_completion.md, "Order of the passes" step 2. An end is stuck when its copper island (the pad and the
copper touching it, zones left out) holds no via and no through-hole pad: it cannot leave its layer, so no router on
the other layers reaches it. For each stuck end of an open connection (an SMD pad, or the free end of a track island
with no pad):

- the via: the nearest site on a --step grid (0.05 mm) out to --r mm (1.2) where the smallest of --small-via and
  --via (default: the net class via) fits: clear on every copper layer of other nets' pads, tracks and vias at the
  larger of the two nets' class clearances (or --clearance), of holes (--hole-clearance, and --hole-hole to other
  drills, own net too), of the board edge (the outline as a polygon, notches and cut-outs included, plus --edge mm),
  of rule areas that forbid vias, and --pad-gap mm (0.05) from the net's own SMD pads (no via in or touching a pad). Other nets' zone fills on
  the routing layers are obstacles unless the net matches --cross-pours REGEX (a supply pour on a signal layer refills
  round the via; check its islands afterwards); fills on plane layers never are (they clear round a via). Inside a
  --bga courtyard only the --bga-via is placed, at --bga-clearance, and only when it is given (where the board's
  rules allow it there);
- the stub: a straight track on the end's layer from the pad centre (or track end) to the via, at the net class width
  (--bga-width inside a --bga courtyard), clear of other nets' copper on that layer, of holes and of the edge.

Every via and stub goes into a group "fanout_stuck" and is listed with its uuid in the report, so that the fan-outs
a router pass did not use can be taken out again as one set (--remove-unused). Locked copper is never touched; this
tool only adds. Ends of nets matching --skip, of classes matching --skip-class, and halves of differential pairs (a
net whose partner exists; --pair-halves REGEX names ones to fan out anyway) are left alone. --nets REGEX restricts
the run; --from-report HOP.json (tools/hop_router.py --report) fans out only the ends that report lists as without
escape. --dry-run writes nothing but the report.

The report lists per end what was done, and for an end with no site how the candidate sites were blocked (pad of
another part, hole, fixed copper, movable copper, pour, edge, keep-out, own pad, BGA courtyard): a site blocked by
movable copper only is a rip-up problem, one blocked by pads a placement problem (via_site.py lists the blockers of
one site in full).

--remove-unused ADDED.json (a report of an earlier run) takes out each listed fan-out whose via is now used by
nothing but its own stub: no other track ends on it, no pad or via of its net touches it, and no filled zone of its
net covers it on a layer it joins. The via goes with its stub; locked items and items no longer on the board are left.
"""
import argparse
import json
import math
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hop_router as H  # noqa: E402

GROUP = "fanout_stuck"


def model_args(a):
    """the options hop_router's BoardModel reads, from ours"""
    return argparse.Namespace(plane_layer_re=a.plane_layer_re, plane_layers=a.plane_layers, layers=a.layers,
                              clearance=a.clearance, hole_clearance=a.hole_clearance, hole_hole=a.hole_hole,
                              bga=a.bga, keepout=[], tie_width=0.0, width=a.width, via=a.via, small_via=a.small_via)


def candidates(r, step):
    """(dx, dy) on the grid within r, nearest first"""
    n = int(math.floor(r / step + 1e-9))
    out = []
    for i in range(-n, n + 1):
        for j in range(-n, n + 1):
            d = math.hypot(i, j) * step
            if d <= r + 1e-9:
                out.append((d, round(i * step, 6), round(j * step, 6)))
    out.sort()
    return out


class Sites:
    """the via and stub test against hop_router's BoardModel records (exact shapes, mm)"""

    def __init__(self, m, a):
        self.m, self.a = m, a
        self.cross = re.compile(a.cross_pours) if a.cross_pours else None
        self.bga_clr_used = False           # inside a BGA courtyard with --bga-clearance: that clearance for all
        self.p_clear_of_edge = True         # an end already nearer the edge than the rule: its stub is not tested

    def in_bga(self, p):
        return any(H.point_in_rings(rg, *p) for rg in self.m.bga_rings)

    def via_blocker(self, net, v, size, clr):
        """None when a via of size (d, h) fits at v, else what blocks it"""
        m, a = self.m, self.a
        vr, vhr = size[0] / 2, size[1] / 2
        if not H.point_in_rings(m.outline_rings, *v):
            return "edge"
        reach = max(clr, m.hole_clr, m.h2h) + vr + 1.0
        for Ls, sh, nt, nv in m.keepouts:
            if nv and H.shape_vs_seg(sh, v, v) < vr - H.EPS:
                return "keep-out"
        for r in m.idx.query(v[0] - reach, v[1] - reach, v[0] + reach, v[1] + reach):
            d = H.shape_vs_seg(r.shape, v, v)
            if r.kind == "edge":
                if d < a.edge + vr - H.EPS:
                    return "edge"
            elif r.kind == "hole":
                if d < m.h2h + vhr - H.EPS:
                    return "hole"
                if r.net != net and d < m.hole_clr + vr - H.EPS:
                    return "hole"
            elif r.net == net:
                if r.kind == "pad" and not (r.item is not None and r.item.HasHole()) and d < vr + a.pad_gap - H.EPS:
                    return "own pad"
            elif r.kind == "zone":
                if self.cross is not None and self.cross.search(r.net):
                    continue
                if d < max(clr, m.clr(r.net)) + vr - H.EPS:
                    return "pour"
            else:
                c2 = clr if self.bga_clr_used else max(clr, m.clr(r.net))
                if d < max(c2 + vr, m.hole_clr + vhr) - H.EPS:
                    if r.kind == "pad":
                        return "pad"
                    return "fixed" if r.locked else "movable"
        return None

    def stub_blocker(self, net, layer, p, v, w, clr):
        m, a = self.m, self.a
        if math.dist(p, v) < 1e-6:
            return None
        reach = max(clr, m.hole_clr) + w / 2 + 1.0
        x0, y0 = min(p[0], v[0]) - reach, min(p[1], v[1]) - reach
        x1, y1 = max(p[0], v[0]) + reach, max(p[1], v[1]) + reach
        for Ls, sh, nt, nv in m.keepouts:
            if nt and layer in Ls and H.shape_vs_seg(sh, p, v) < w / 2 - H.EPS:
                return "keep-out"
        for r in m.idx.query(x0, y0, x1, y1):
            if r.kind == "edge":
                if H.shape_vs_seg(r.shape, p, v) < a.edge + w / 2 - H.EPS and self.p_clear_of_edge:
                    return "edge"
                continue
            if r.kind == "hole":
                if layer not in r.layers:
                    continue                # a buried via's hole is only on its span
                if r.net != net and H.shape_vs_seg(r.shape, p, v) < m.hole_clr + w / 2 - H.EPS:
                    return "hole"
                continue
            if r.net == net or layer not in r.layers:
                continue
            if r.kind == "zone" and self.cross is not None and self.cross.search(r.net):
                continue
            c2 = clr if self.bga_clr_used else max(clr, m.clr(r.net))
            if H.shape_vs_seg(r.shape, p, v) < c2 + w / 2 - H.EPS:
                if r.kind in ("pad", "zone"):
                    return "pad" if r.kind == "pad" else "pour"
                return "fixed" if r.locked else "movable"
        return None

    def find(self, net, layer, p, width):
        """(site (x, y), via (d, h), stub width) or (None, {blocker: count}, None)"""
        m, a = self.m, self.a
        sizes = [a.via or m.via_size(net)]
        if a.small_via:
            sizes.append(a.small_via)
        sizes = sorted(set(sizes), key=lambda s: s[0])
        pin_bga = self.in_bga(p)
        self.p_clear_of_edge = not any(r.kind == "edge" and H.shape_vs_seg(r.shape, p, p) < a.edge + width / 2
                                       for r in m.idx.query(p[0] - 2, p[1] - 2, p[0] + 2, p[1] + 2))
        why = {}
        for _, dx, dy in candidates(a.r, a.step):
            v = (round(p[0] + dx, 4), round(p[1] + dy, 4))
            vbga = self.in_bga(v)
            if vbga and not a.bga_via:
                why["BGA courtyard"] = why.get("BGA courtyard", 0) + 1
                continue
            bga = vbga or pin_bga
            self.bga_clr_used = bool(bga and a.bga_clearance)
            clr = a.bga_clearance if self.bga_clr_used else m.clr(net)
            w = (a.bga_width or width) if bga else width
            blocker = None
            for size in ([a.bga_via] if vbga else sizes):
                blocker = self.via_blocker(net, v, size, clr)
                if blocker is None:
                    blocker = self.stub_blocker(net, layer, p, v, w, clr)
                    if blocker is None:
                        return v, size, w
            why[blocker] = why.get(blocker, 0) + 1
        return None, why, None


def stuck_ends(m, a, pairs):
    """[(net, kind, layer, point, label, width)]: one per stuck island of a net with open connections"""
    T = m.T
    cid, members, cnet = m.clusters()
    by_net = {}
    for k, n in enumerate(cnet):
        by_net.setdefault(n, []).append(k)
    want = None
    if a.from_report:
        rows = json.load(open(a.from_report, encoding="utf-8")).get("results", [])
        want = set()
        for row in rows:
            for e in (row.get("a"), row.get("b")):
                if e and not e.get("plane") and e.get("escape") is False:
                    want.add(e.get("pad") or (round(e["x"], 3), round(e["y"], 3)))
    out = []
    for n, ks in by_net.items():
        if len(ks) < 2:
            continue
        cls = m.ncls.get(n, "Default")
        if a.nets and not re.search(a.nets, n):
            continue
        if a.skip and re.search(a.skip, n):
            continue
        if a.skip_class and re.search(a.skip_class, cls):
            continue
        if n in pairs and not (a.pair_halves and re.search(a.pair_halves, n)):
            continue
        for k in ks:
            grp = members[k]
            if any(it.GetClass() == "PCB_VIA" or (it.GetClass() == "PAD" and it.HasHole() and
                                                   it.GetDrillSize().x > 0) for it in grp):
                continue
            pads = [it for it in grp if it.GetClass() == "PAD"]
            if pads:
                for p in pads:
                    fp = p.GetParentFootprint()
                    label = f"{fp.GetReference() if fp else '?'}.{p.GetNumber()}"
                    q = p.GetPosition()
                    pt = (round(T(q.x), 4), round(T(q.y), 4))
                    if want is not None and label not in want and (round(pt[0], 3), round(pt[1], 3)) not in want:
                        continue
                    layer = next((L for L in m.cu if p.IsOnLayer(L) and p.FlashLayer(L)), None)
                    if layer is None:
                        continue
                    out.append((n, layer, pt, label, m.width(n, "signal")))
                    break                       # one fan-out per island is enough
                continue
            # a track island with no pad: its free end (an end that touches no other piece of the island)
            tracks = [it for it in grp if it.GetClass() == "PCB_TRACK"]
            ends = []
            for t in tracks:
                tu = H.uid(t)                   # by uuid: pcbnew hands out a new proxy per call, so `is` fails
                for q in (t.GetStart(), t.GetEnd()):
                    pt = (round(T(q.x), 4), round(T(q.y), 4))
                    touch = sum(1 for o in tracks if H.uid(o) != tu and
                                min(math.dist(pt, (T(o.GetStart().x), T(o.GetStart().y))),
                                    math.dist(pt, (T(o.GetEnd().x), T(o.GetEnd().y)))) < T(o.GetWidth()) / 2)
                    if not touch:
                        ends.append((pt, t))
            if not ends:
                continue
            pt, t = ends[0]
            if want is not None and (round(pt[0], 3), round(pt[1], 3)) not in want:
                continue
            out.append((n, t.GetLayer(), pt, f"track end {m.lname.get(t.GetLayer())}", T(t.GetWidth())))
    return out


def own_group(b, pcbnew):
    for g in b.Groups():
        if g.GetName() == GROUP:
            return g
    g = pcbnew.PCB_GROUP(b)
    g.SetName(GROUP)
    b.Add(g)
    return g


def fan_out(a):
    import pcbnew
    b = pcbnew.LoadBoard(a.board)
    if not a.no_fill:
        pcbnew.ZONE_FILLER(b).Fill(b.Zones())
    m = H.BoardModel(b, model_args(a))
    pairs = H.pair_halves(m.netinfo)
    ends = stuck_ends(m, a, pairs)
    S = Sites(m, a)
    F = m.F
    grp = None
    rows, done, none = [], 0, 0
    for net, layer, p, label, width in ends:
        site, size, w = S.find(net, layer, p, width)
        row = {"net": net, "end": label, "layer": m.lname[layer], "x": p[0], "y": p[1]}
        if site is None:
            none += 1
            row["result"] = "no site"
            row["blocked_by"] = dict(sorted(size.items(), key=lambda kv: -kv[1]))
            rows.append(row)
            continue
        done += 1
        row.update({"result": "fanned out", "via": [site[0], site[1], size[0], size[1]], "stub_width": w,
                    "distance": round(math.dist(p, site), 4)})
        if not a.dry_run:
            if grp is None:
                grp = own_group(b, pcbnew)
            ni = m.netinfo[net]
            v = pcbnew.PCB_VIA(b)
            v.SetViaType(pcbnew.VIATYPE_THROUGH)
            v.SetPosition(pcbnew.VECTOR2I(F(site[0]), F(site[1])))
            v.SetWidth(F(size[0]))
            v.SetDrill(F(size[1]))
            v.SetNet(ni)
            b.Add(v)
            grp.AddItem(v)
            row["via_uuid"] = H.uid(v)
            for r in m.add_via_rec(v, net, new=True):     # later ends see this via
                r.cluster = -1
            if math.dist(p, site) > 1e-6:
                t = pcbnew.PCB_TRACK(b)
                t.SetStart(pcbnew.VECTOR2I(F(p[0]), F(p[1])))
                t.SetEnd(pcbnew.VECTOR2I(F(site[0]), F(site[1])))
                t.SetWidth(F(w))
                t.SetLayer(layer)
                t.SetNet(ni)
                b.Add(t)
                grp.AddItem(t)
                row["stub_uuid"] = H.uid(t)
                m.add_track_rec(t, net, new=True)
        else:
            # a dry run still reserves the site, so that two ends do not take one site
            m.idx.add(H.Rec("via", net, frozenset(m.cu), ("c", site[0], site[1], size[0] / 2),
                            (site[0] - size[0] / 2, site[1] - size[0] / 2, site[0] + size[0] / 2,
                             site[1] + size[0] / 2)))
            m.idx.add(H.Rec("hole", net, frozenset(m.cu), ("c", site[0], site[1], size[1] / 2),
                            (site[0] - size[1] / 2, site[1] - size[1] / 2, site[0] + size[1] / 2,
                             site[1] + size[1] / 2)))
        rows.append(row)
    print(f"stuck ends {len(ends)}: fanned out {done}, no site {none}"
          + (" (dry run: nothing written)" if a.dry_run else ""))
    for row in rows:
        extra = (f"via ({row['via'][0]:.3f}, {row['via'][1]:.3f}) {row['via'][2]}/{row['via'][3]}, "
                 f"{row['distance']:.2f} mm") if row["result"] == "fanned out" else \
            ", ".join(f"{k} {v}" for k, v in row["blocked_by"].items())
        print(f"  {row['net']:28s} {row['end']:14s} {row['result']}: {extra}")
    if a.report:
        with open(a.report, "w", encoding="utf-8") as fh:
            json.dump({"tool": "fanout_stuck", "board": os.path.basename(a.board), "ends": len(ends),
                       "fanned_out": done, "no_site": none, "rows": rows}, fh, indent=1)
    if not a.dry_run:
        import _boardgeo as bg
        bg.save(b, a.board, a.out)
        print(f"wrote {a.out}")
    return 0


def remove_unused(a):
    """take out the listed fan-outs whose via joins nothing but its own stub"""
    import pcbnew
    b = pcbnew.LoadBoard(a.board)
    if not a.no_fill:
        pcbnew.ZONE_FILLER(b).Fill(b.Zones())
    T = pcbnew.ToMM
    rows = json.load(open(a.remove_unused, encoding="utf-8")).get("rows", [])
    tracks = {H.uid(t): t for t in b.GetTracks()}
    cu = list(b.GetEnabledLayers().CuStack())
    pads = [p for f in b.GetFootprints() for p in f.Pads()]
    zones = [z for z in b.Zones() if not z.GetIsRuleArea()]
    removed, kept, gone = [], 0, 0
    kill = []
    for row in rows:
        vu = row.get("via_uuid")
        v = tracks.get(vu) if vu else None
        if v is None:
            gone += row.get("result") == "fanned out"
            continue
        if v.IsLocked():
            kept += 1
            continue
        su = row.get("stub_uuid")
        net = v.GetNetCode()
        c = v.GetPosition()
        vr = v.GetWidth(pcbnew.F_Cu) / 2
        used = False
        for t in b.GetTracks():
            if H.uid(t) in (vu, su) or t.GetNetCode() != net:      # by uuid: pcbnew hands out a new proxy per call
                continue
            if t.GetClass() == "PCB_VIA":
                if math.hypot(t.GetPosition().x - c.x, t.GetPosition().y - c.y) < vr + t.GetWidth(pcbnew.F_Cu) / 2:
                    used = True
                    break
                continue
            if not v.IsOnLayer(t.GetLayer()):
                continue
            hw = t.GetWidth() / 2
            if min(math.hypot(q.x - c.x, q.y - c.y) for q in (t.GetStart(), t.GetEnd())) < vr + hw or \
                    H.seg_dist_pt(T(t.GetStart().x), T(t.GetStart().y), T(t.GetEnd().x), T(t.GetEnd().y),
                                  T(c.x), T(c.y)) < T(hw):
                used = True
                break
        if not used:
            for p in pads:
                if p.GetNetCode() == net and any(p.IsOnLayer(L) and v.IsOnLayer(L) and
                                                 p.GetEffectiveShape(L).Collide(pcbnew.SHAPE_CIRCLE(c, int(vr)), 0)
                                                 for L in cu):
                    used = True
                    break
        if not used:
            for z in zones:
                if z.GetNetCode() == net and any(z.IsOnLayer(L) and v.IsOnLayer(L) and z.HasFilledPolysForLayer(L)
                                                 and z.HitTestFilledArea(L, c) for L in cu):
                    used = True
                    break
        if used:
            kept += 1
            continue
        kill.append(v)
        s = tracks.get(su) if su else None
        if s is not None and not s.IsLocked():
            kill.append(s)
        removed.append(row)
    for it in kill:
        g = it.GetParentGroup()
        if g is not None:
            g.RemoveItem(it)
        b.Delete(it)
    print(f"fan-outs listed {len([r for r in rows if r.get('result') == 'fanned out'])}: removed {len(removed)} "
          f"(via used by nothing but its stub), kept {kept}, no longer on the board {gone}"
          + (" (dry run: nothing written)" if a.dry_run else ""))
    if a.report:
        with open(a.report, "w", encoding="utf-8") as fh:
            json.dump({"tool": "fanout_stuck --remove-unused", "removed": removed, "kept": kept, "gone": gone}, fh,
                      indent=1)
    if not a.dry_run:
        import _boardgeo as bg
        bg.save(b, a.board, a.out)
        print(f"wrote {a.out}")
    return 0


def build_args(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("board")
    ap.add_argument("out")
    ap.add_argument("--report", help="write what was done per end as JSON (the input of --remove-unused)")
    ap.add_argument("--remove-unused", metavar="ADDED.json", help="take out unused fan-outs of an earlier run")
    ap.add_argument("--from-report", metavar="HOP.json", help="only the ends a hop_router report lists without "
                                                              "escape")
    ap.add_argument("--nets", default="", help="only nets matching this regex")
    ap.add_argument("--skip", default="", help="leave nets matching this regex alone")
    ap.add_argument("--skip-class", default="", help="leave nets of net classes matching this regex alone")
    ap.add_argument("--pair-halves", default="", help="fan out these pair halves anyway (regex)")
    ap.add_argument("--r", type=float, default=1.2, help="search radius, mm")
    ap.add_argument("--pad-gap", type=float, default=0.05,
                    help="copper gap from the via to the net's own SMD pads, mm (no via in or touching a pad)")
    ap.add_argument("--step", type=float, default=0.05, help="search grid, mm")
    ap.add_argument("--via", type=H.parse_via, default=None, metavar="D/H", help="via size (default: net class)")
    ap.add_argument("--small-via", type=H.parse_via, default=None, metavar="D/H",
                    help="a smaller via the rules allow; the smallest that fits is placed")
    ap.add_argument("--bga", default="", help="REF,REF: BGA courtyards (no via inside unless --bga-via)")
    ap.add_argument("--bga-via", type=H.parse_via, default=None, metavar="D/H")
    ap.add_argument("--bga-width", type=float, default=0.0, help="stub width inside a BGA courtyard")
    ap.add_argument("--bga-clearance", type=float, default=0.0)
    ap.add_argument("--cross-pours", default="", help="regex: nets whose pours on routing layers are not obstacles")
    ap.add_argument("--width", type=float, default=0.0, help="stub width where the net class gives none")
    ap.add_argument("--clearance", type=float, default=0.0, help="board clearance (default: the project's)")
    ap.add_argument("--hole-clearance", type=float, default=0.0)
    ap.add_argument("--hole-hole", type=float, default=0.0)
    ap.add_argument("--edge", type=float, default=0.5, help="copper to board edge, mm")
    ap.add_argument("--layers", default="", help="routing layers (their other-net pours are obstacles)")
    ap.add_argument("--plane-layers", default="")
    ap.add_argument("--plane-layer-re", default=r"gnd|pwr|power|plane|vcc|vdd|vss")
    ap.add_argument("--no-fill", action="store_true", help="do not refill zones first")
    ap.add_argument("--dry-run", action="store_true")
    return ap.parse_args(argv)


def main(argv=None):
    a = build_args(argv)
    if a.remove_unused:
        return remove_unused(a)
    return fan_out(a)


if __name__ == "__main__":
    sys.exit(main())
