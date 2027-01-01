#!/usr/bin/env python3
"""Fan out stuck ends through movable copper: a via and stub where the only blockers are other nets' unlocked tracks
and vias, which are taken up so that a router can lay them again.

Run with KiCad's bundled Python (it has pcbnew and numpy):

    "<KiCad>/bin/python.exe" tools/fanout_rip.py IN.kicad_pcb OUT.kicad_pcb [--from-report HOP.json]
        [--max-victims 0] [--protect-class REGEX] [--via-in-pad] [--neck-classes REGEX --neck-width 0.2
        --neck-max 1.5] [--limit N] [fanout_stuck options] [--report OUT.json]

knowledge/routing_completion.md, "Order of the passes" step 2. tools/fanout_stuck.py places a via only on a site
that nothing blocks, and counts sites blocked by movable copper as a rip-up problem. This tool takes the next step.
For each stuck end of an open connection (an SMD pad or a free track end whose copper island has no via; the same
ends as fanout_stuck, --from-report included), every candidate site within --r is tested with fanout_stuck's via and
stub checks, except that a blocker that is an unlocked track or via of another net is collected (a "victim")
instead of ending the test. Never victims: locked copper, nets of a class matching --protect-class, halves of
differential pairs (a net whose partner exists), pads, holes of pads, pours, the edge and keep-outs; a site with any
of these in the way is refused as in fanout_stuck. The site that takes up the fewest nets (at most --max-victims),
then the least track length, then the nearest, wins; the colliding tracks and vias of those nets are deleted and the
via and stub placed.

--max-victims 0 (the default) takes nothing up: the tool then places what fanout_stuck places, plus what
--via-in-pad and --neck-classes allow. Run that first. Taking victims in bulk and re-routing everything afterwards
made a dense board worse (more open connections: not every victim re-routed); take victims in small batches, each
re-routed and judged before the next.

--via-in-pad lets the via sit in or on the net's own SMD pad. It is for fabrication processes that fill and cap
vias in pads (via-in-pad plated over); without it the via keeps --pad-gap from them, as in fanout_stuck.

--neck-classes REGEX: ends of nets of these classes get a stub --neck-width wide and at most --neck-max long (a neck
between the pad and its via; the route beyond the via keeps the class width), for wide classes that cannot reach a
fine-pitch pin at their own width.

The taken-up nets are left open: route them again (tools/hop_router.py with --ripup, for instance) and judge the
board as a whole; keep the result only where the open count fell. Every via and stub goes into the group
"fanout_rip" and is listed in the report with the nets each end took up ("took_up"), so the unused ones can be taken
out with fanout_stuck.py --remove-unused (it reads the same report fields); OUT.took_up.txt lists the taken-up nets.
For an end with no site the report lists how its sites were blocked and, under "blocking_parts", the parts whose
pads blocked them (the input of tools/move_reroute.py).
"""
import argparse
import json
import math
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hop_router as H  # noqa: E402
import fanout_stuck as FS  # noqa: E402

GROUP = "fanout_rip"


class RipSites(FS.Sites):
    """fanout_stuck's checks, but movable copper is collected (self.hit, a set of records) instead of refusing the
    site"""

    def __init__(self, m, a, pairs=()):
        super().__init__(m, a)
        self.protect = re.compile(a.protect_class) if a.protect_class else None
        self.pairs = set(pairs)
        self.hit = set()
        self.pad_refs = {}
        self.vias_by_uuid = {}
        for r in m.idx.recs:
            if r.kind == "via" and r.uuid:
                self.vias_by_uuid.setdefault(r.uuid, []).append(r)

    def note_pad(self, r):
        fp = r.item.GetParentFootprint() if r.item is not None else None
        ref = fp.GetReference() if fp else "?"
        self.pad_refs[ref] = self.pad_refs.get(ref, 0) + 1

    def movable(self, r):
        if r.locked or r.kind not in ("track", "via") or r.item is None:
            return False
        if r.net in self.pairs:
            return False
        if self.protect is not None and self.protect.search(self.m.ncls.get(r.net, "Default")):
            return False
        return True

    def movable_hole(self, r):
        """a via's hole record: movable when its via is (the via is then collected)"""
        if r.uuid and r.net:
            for q in self.vias_by_uuid.get(r.uuid, ()):
                if self.movable(q):
                    self.hit.add(q)
                    return True
        return False

    def via_blocker(self, net, v, size, clr):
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
                if d < m.h2h + vhr - H.EPS or (r.net != net and d < m.hole_clr + vr - H.EPS):
                    if self.movable_hole(r):
                        continue
                    return "hole"
            elif r.net == net:
                if r.kind == "pad" and not (r.item is not None and r.item.HasHole()) and d < vr + a.pad_gap - H.EPS:
                    if a.via_in_pad:
                        continue                 # a filled, capped via in or on its own pad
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
                        self.note_pad(r)
                        return "pad"
                    if self.movable(r):
                        self.hit.add(r)
                        continue
                    return "fixed"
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
                if r.net != net and H.shape_vs_seg(r.shape, p, v) < m.hole_clr + w / 2 - H.EPS:
                    if self.movable_hole(r):
                        continue
                    return "hole"
                continue
            if r.net == net or layer not in r.layers:
                continue
            if r.kind == "zone" and self.cross is not None and self.cross.search(r.net):
                continue
            c2 = clr if self.bga_clr_used else max(clr, m.clr(r.net))
            if H.shape_vs_seg(r.shape, p, v) < c2 + w / 2 - H.EPS:
                if r.kind == "pad":
                    self.note_pad(r)
                    return "pad"
                if r.kind == "zone":
                    return "pour"
                if self.movable(r):
                    self.hit.add(r)
                    continue
                return "fixed"
        return None

    def find_rip(self, net, layer, p, width):
        """(site, via size, stub width, victim records) or (None, {blocker: count}, None, None)"""
        m, a = self.m, self.a
        sizes = [a.via or m.via_size(net)]
        if a.small_via:
            sizes.append(a.small_via)
        sizes = sorted(set(sizes), key=lambda s: s[0])
        pin_bga = self.in_bga(p)
        self.p_clear_of_edge = not any(r.kind == "edge" and H.shape_vs_seg(r.shape, p, p) < a.edge + width / 2
                                       for r in m.idx.query(p[0] - 2, p[1] - 2, p[0] + 2, p[1] + 2))
        why, best = {}, None
        self.pad_refs = {}
        for dist, dx, dy in FS.candidates(a.r, a.step):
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
                self.hit = set()
                blocker = self.via_blocker(net, v, size, clr)
                if blocker is None:
                    blocker = self.stub_blocker(net, layer, p, v, w, clr)
                if blocker is None:
                    nets = {r.net for r in self.hit}
                    if len(nets) > a.max_victims:
                        blocker = "movable"      # as fanout_stuck counts it: movable copper, more than allowed
                        continue
                    length = sum(rec_len(r) for r in self.hit)
                    key = (len(nets), round(length, 2), dist)
                    if best is None or key < best[0]:
                        best = (key, v, size, w, set(self.hit))
                    break
            if blocker is not None:
                why[blocker] = why.get(blocker, 0) + 1
            if best is not None and best[0][0] == 0:
                break                            # a free site, the nearest: nothing to take up
        if best is None:
            return None, why, None, None
        return best[1], best[2], best[3], best[4]


def rec_len(r):
    sh = r.shape
    if r.kind == "track" and sh and sh[0] == "s":
        return math.dist((sh[1], sh[2]), (sh[3], sh[4]))
    return 0.0


def own_group(b, pcbnew):
    for g in b.Groups():
        if g.GetName() == GROUP:
            return g
    g = pcbnew.PCB_GROUP(b)
    g.SetName(GROUP)
    b.Add(g)
    return g


def run(a):
    import pcbnew
    b = pcbnew.LoadBoard(a.board)
    if not a.no_fill:
        pcbnew.ZONE_FILLER(b).Fill(b.Zones())
    m = H.BoardModel(b, FS.model_args(a))
    pairs = H.pair_halves(m.netinfo)
    ends = FS.stuck_ends(m, a, pairs)
    S = RipSites(m, a, pairs)
    F = m.F
    grp = None
    rows, done, none, taken = [], 0, 0, set()
    neck = re.compile(a.neck_classes) if a.neck_classes else None
    for net, layer, p, label, width in ends[: a.limit or None]:
        r0 = a.r
        if neck is not None and neck.search(m.ncls.get(net, "Default")):
            width = min(width, a.neck_width)     # a neck stub: narrow only between the pad and its via
            a.r = min(a.r, a.neck_max)
        site, size, w, victims = S.find_rip(net, layer, p, width)
        a.r = r0
        row = {"net": net, "end": label, "layer": m.lname[layer], "x": p[0], "y": p[1]}
        if site is None:
            none += 1
            row["result"] = "no site"
            row["blocked_by"] = dict(sorted(size.items(), key=lambda kv: -kv[1]))
            row["blocking_parts"] = dict(sorted(S.pad_refs.items(), key=lambda kv: -kv[1])[:6])
            rows.append(row)
            continue
        done += 1
        vnets = sorted({r.net for r in victims})
        taken |= set(vnets)
        row.update({"result": "fanned out", "via": [site[0], site[1], size[0], size[1]], "stub_width": w,
                    "distance": round(math.dist(p, site), 4), "took_up": vnets, "took_up_items": len(victims)})
        if a.dry_run:
            # reserve the site, so that two ends do not take one site
            m.idx.add(H.Rec("via", net, frozenset(m.cu), ("c", site[0], site[1], size[0] / 2),
                            (site[0] - size[0] / 2, site[1] - size[0] / 2, site[0] + size[0] / 2,
                             site[1] + size[0] / 2)))
            m.idx.add(H.Rec("hole", net, frozenset(m.cu), ("c", site[0], site[1], size[1] / 2),
                            (site[0] - size[1] / 2, site[1] - size[1] / 2, site[0] + size[1] / 2,
                             site[1] + size[1] / 2)))
            rows.append(row)
            continue
        # take up the victims' colliding items; their records (via, hole, one per layer) die with them
        items, seen = [], set()
        for r in victims:
            if r.uuid in seen:
                continue
            seen.add(r.uuid)
            items.append(r.item)
        for r in m.idx.recs:
            if r.uuid in seen:
                r.alive = False
        for it in items:
            g = it.GetParentGroup()
            if g is not None:
                g.RemoveItem(it)
            b.Delete(it)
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
            if r.kind == "via":
                S.vias_by_uuid.setdefault(r.uuid, []).append(r)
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
        rows.append(row)
    print(f"stuck ends {len(ends)}: fanned out {done} (taking up {len(taken)} nets), no site {none}"
          + (" (dry run: nothing written)" if a.dry_run else ""))
    for row in rows:
        if row["result"] == "fanned out":
            extra = (f"via ({row['via'][0]:.3f}, {row['via'][1]:.3f}) {row['via'][2]}/{row['via'][3]}, "
                     f"{row['distance']:.2f} mm, took up {', '.join(row['took_up']) or 'nothing'}")
        else:
            extra = ", ".join(f"{k} {v}" for k, v in row["blocked_by"].items())
        print(f"  {row['net']:28s} {row['end']:14s} {row['result']}: {extra}")
    if a.report:
        with open(a.report, "w", encoding="utf-8") as fh:
            json.dump({"tool": "fanout_rip", "board": os.path.basename(a.board), "ends": len(ends),
                       "fanned_out": done, "no_site": none, "took_up": sorted(taken), "rows": rows}, fh, indent=1)
    if not a.dry_run:
        import _boardgeo as bg
        bg.save(b, a.board, a.out)
        print(f"wrote {a.out}")
        with open(os.path.splitext(a.out)[0] + ".took_up.txt", "w", encoding="utf-8") as fh:
            fh.write("".join(n + "\n" for n in sorted(taken)))
    return 0


def build_args(argv=None):
    """our options, then fanout_stuck's (all of them apply)"""
    argv = list(sys.argv[1:] if argv is None else argv)
    ap = argparse.ArgumentParser(add_help=False, allow_abbrev=False)    # --via is not --via-in-pad
    ap.add_argument("--max-victims", type=int, default=0,
                    help="most other nets one fan-out may take up (default 0: only free sites)")
    ap.add_argument("--protect-class", default="", help="regex: nets of these classes are never taken up")
    ap.add_argument("--via-in-pad", action="store_true",
                    help="the via may sit in or on its own SMD pad (processes that fill and cap vias in pads)")
    ap.add_argument("--neck-classes", default="", help="regex: classes whose stub is a narrow neck")
    ap.add_argument("--neck-width", type=float, default=0.2, help="neck stub width, mm")
    ap.add_argument("--neck-max", type=float, default=1.5, help="longest neck stub (search radius for them), mm")
    ap.add_argument("--limit", type=int, default=0, help="only the first N stuck ends (0: all)")
    if "-h" in argv or "--help" in argv:
        print(__doc__)
        print("fanout_rip options:")
        print(ap.format_help().split("\n", 1)[1])
        print("fanout_stuck options (all apply):")
    mine, rest = ap.parse_known_args(argv)
    a = FS.build_args(rest)
    if a.remove_unused:
        raise SystemExit("fanout_rip: use fanout_stuck.py --remove-unused with this tool's report")
    for k, v in vars(mine).items():
        setattr(a, k, v)
    return a


def main(argv=None):
    return run(build_args(argv))


if __name__ == "__main__":
    sys.exit(main())
