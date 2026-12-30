"""Intra-pair skew and length-group matching on routed copper, in millimetres.

Runs after the router, on ``RouteResult.segments``.  Length is only ever
*added*, with serpentines (the bump rows of :mod:`bdgen.layout.serpentine`, the
same geometry ``tools/length_tune.py`` lays on a KiCad board), because a
router's path is already as short as it could find: the way to match is to
bring every member up to the longest.

Three operations, in the order the route stage applies them:

1. **Intra-pair skew.**  The shorter half of each pair gets bumps on the side
   away from its partner until the halves differ by no more than a quarter of
   the pair's tolerance (or 0.01 mm when none is declared).
2. **Group matching.**  Every member of a length group is brought up to the
   longest member.  A pair is one member (the mean of its halves) and is tuned
   with *coupled* bumps: one bump row on the pair's centreline, offset to both
   halves, so both gain the same length and stay at their gap.  Where no
   coupled bump fits, each half gets its own outward bumps and the pair is
   reported as tuned decoupled.
3. **Report.**  Skew per pair against its tolerance, spread per group against
   its tolerance; a member that is unrouted or could not be tuned leaves its
   group failed, and says so.

Every new piece of copper is checked before it is accepted, against every pad,
track, via and hole of other nets (:mod:`bdgen.layout.copper`), against the
net's own other tracks, and against the usable board area.  A bump that does
not fit is not laid; nothing here can add a rule violation.
"""
from __future__ import annotations

import fnmatch
import math
from dataclasses import dataclass, field

from bdgen.layout import copper
from bdgen.layout.model import Segment
from bdgen.layout.serpentine import (SQRT2, bump_gain, bump_height, bump_path,
                                     offset_polyline, path_len, seg_seg_dist)


@dataclass
class TuneOptions:
    #: single-ended leg pitch, centre to centre; at least 3 track widths
    gap_mm: float = 0.3
    #: largest bump height
    hmax_mm: float = 1.0
    #: straight track kept at each end of a tuned segment
    margin_mm: float = 0.3
    #: slide step when searching a free spot along a segment
    step_mm: float = 0.1
    #: rounds over a group (a partly tuned member is tried again)
    rounds: int = 3


@dataclass
class TuneLog:
    bumps: int = 0
    added_mm: float = 0.0
    short: dict = field(default_factory=dict)       # net -> mm not placed
    decoupled: list = field(default_factory=list)   # pairs tuned half by half


def net_lengths(res) -> dict:
    out = {}
    for s in res.segments:
        if s is not None:
            out[s.net] = out.get(s.net, 0.0) + s.length
    return out


class Tuner:
    """Adds length to routed nets in place, never at the cost of a rule."""

    def __init__(self, res, ctx, layout, grid, rules: copper.Rules,
                 opts: TuneOptions = None):
        self.res = res
        self.grid = grid
        self.rules = rules
        self.opts = opts or TuneOptions()
        self.idx = copper.build(res, ctx, layout, grid, rules)
        self.seg_item = {}            # res.segments index -> index item id
        for k, it in enumerate(self.idx.items):
            if it is not None and it.tag and it.tag[0] == "seg":
                self.seg_item[it.tag[1]] = k
        u = layout.board.usable
        self.bounds = (grid.x0, grid.y0, grid.x0 + grid.nx * grid.pitch,
                       grid.y0 + grid.ny * grid.pitch)
        self.bounds = (max(self.bounds[0], u.x0), max(self.bounds[1], u.y0),
                       min(self.bounds[2], u.x0 + u.w),
                       min(self.bounds[3], u.y0 + u.h))
        self.log = TuneLog()

    # -- bookkeeping ---------------------------------------------------------
    def segs_of(self, net):
        return [(i, s) for i, s in enumerate(self.res.segments)
                if s is not None and s.net == net]

    def _replace(self, i, pts):
        s = self.res.segments[i]
        self.res.segments[i] = None
        self.idx.remove(self.seg_item.pop(i))
        for p, q in zip(pts, pts[1:]):
            if math.hypot(q[0] - p[0], q[1] - p[1]) < 1e-6:
                continue
            j = len(self.res.segments)
            self.res.segments.append(Segment(
                s.net, s.layer, round(p[0], 4), round(p[1], 4),
                round(q[0], 4), round(q[1], 4), s.width_mm))
            ns = self.res.segments[j]
            self.seg_item[j] = self.idx.add(copper.seg_item(
                ns.net, ns.layer, (ns.x0, ns.y0), (ns.x1, ns.y1),
                ns.width_mm, tag=("seg", j)))

    def finish(self) -> None:
        """Compact the segment list and refresh per-net lengths."""
        self.res.segments = [s for s in self.res.segments if s is not None]
        lens = net_lengths(self.res)
        for n in list(self.res.net_length):
            if n in lens:
                self.res.net_length[n] = round(lens[n], 3)

    # -- the fit test --------------------------------------------------------
    def fits(self, s, pts, skip, extra=()):
        """Whether the polyline ``pts`` (replacing segments ``skip``) clears
        everything: other nets, the net's own other copper, the board."""
        r = 0.5 * s.width_mm
        x0, y0, x1, y1 = self.bounds
        for x, y in pts:
            if not (x0 + r <= x <= x1 - r and y0 + r <= y <= y1 - r):
                return False
        skip_items = {self.seg_item[i] for i in skip if i in self.seg_item}
        own = [(i, o) for i, o in self.segs_of(s.net)
               if i not in skip and o.layer == s.layer]
        ends = set()
        for i in skip:
            o = self.res.segments[i]
            if o is not None:
                ends.add((round(o.x0, 3), round(o.y0, 3)))
                ends.add((round(o.x1, 3), round(o.y1, 3)))
        self_gap = s.width_mm + self.rules.clearance_mm
        new = [(p, q) for p, q in zip(pts, pts[1:])
               if math.hypot(q[0] - p[0], q[1] - p[1]) >= 1e-6]
        for p, q in new:
            it = copper.seg_item(s.net, s.layer, p, q, s.width_mm)
            if any(True for _ in self.idx.conflicts(it, skip=skip_items)):
                return False
            for e in extra:
                if self.idx.shortfall(it, e) is not None:
                    return False
            lx, hx = min(p[0], q[0]) - self_gap, max(p[0], q[0]) + self_gap
            ly, hy = min(p[1], q[1]) - self_gap, max(p[1], q[1]) + self_gap
            for _i, o in own:
                if (max(o.x0, o.x1) < lx or min(o.x0, o.x1) > hx
                        or max(o.y0, o.y1) < ly or min(o.y0, o.y1) > hy):
                    continue
                touch = {(round(o.x0, 3), round(o.y0, 3)),
                         (round(o.x1, 3), round(o.y1, 3))} & ends
                if touch:
                    continue
                if seg_seg_dist(p, q, (o.x0, o.y0), (o.x1, o.y1)) < \
                        self_gap - copper.EPS_MM:
                    return False
        return True

    # -- single-ended --------------------------------------------------------
    def _try_segment(self, i, add, side_order):
        s = self.res.segments[i]
        a, b = (s.x0, s.y0), (s.x1, s.y1)
        S = s.length
        o = self.opts
        sp = max(o.gap_mm, 3.0 * s.width_mm)
        room = S - 2 * o.margin_mm
        if room < 2 * sp or add < 1e-3:
            return 0.0
        u = ((b[0] - a[0]) / S, (b[1] - a[1]) / S)
        kmax = int(room // (2 * sp))
        for k in range(1, kmax + 1):
            per = add / k
            c = min(sp / 4.0, 0.05)
            if per < bump_gain(2 * c, c):
                # Too little to add for a full bump: a shallower mitre makes
                # the smallest bump add exactly ``per``.
                c = per / (4.0 * (SQRT2 - 1.0))
                if c < 0.002:
                    return 0.0
            h = bump_height(per, c)
            if h > o.hmax_mm:
                continue
            if h < 2 * c - 1e-9:
                break
            span = 2 * sp * k
            steps = max(1, int((room - span) // o.step_mm))
            for side in side_order(i, u):
                n = (-u[1] * side, u[0] * side)
                for j in range(steps + 1):
                    off = (room - span) / 2 + ((j + 1) // 2) * o.step_mm * \
                        (1 if j % 2 else -1)
                    if off < 0 or off > room - span:
                        continue
                    st = (a[0] + u[0] * (o.margin_mm + off),
                          a[1] + u[1] * (o.margin_mm + off))
                    pts = bump_path(st, u, n, sp, h, k, c)
                    full = [a] + pts + [b]
                    if self.fits(s, full, skip=(i,)):
                        self._replace(i, full)
                        self.log.bumps += k
                        got = path_len(pts) - span
                        self.log.added_mm += got
                        return got
        return 0.0

    def add_length(self, net, add, away_from=None):
        """Add ``add`` mm to ``net``.  Returns what was added.

        ``away_from``: a partner net whose side the bumps avoid (tried second,
        not forbidden: the fit test still has the last word)."""
        def side_order(i, u):
            if not away_from:
                return (1, -1)
            s = self.res.segments[i]
            mx, my = (s.x0 + s.x1) / 2, (s.y0 + s.y1) / 2
            n = (-u[1], u[0])
            best = []
            for side in (1, -1):
                px, py = mx + n[0] * side * 0.4, my + n[1] * side * 0.4
                d = min((math.hypot(px - (o.x0 + o.x1) / 2,
                                    py - (o.y0 + o.y1) / 2)
                         for _j, o in self.segs_of(away_from)
                         if o.layer == s.layer), default=1e9)
                best.append((-d, side))
            return tuple(sd for _d, sd in sorted(best))
        left = add
        for _round in range(2):
            cands = sorted(self.segs_of(net), key=lambda t: -t[1].length)
            for i, _s in cands:
                if left < 0.005:
                    break
                got = self._try_segment(i, left, side_order)
                if not got:
                    for frac in (0.75, 0.5, 0.25):
                        got = self._try_segment(i, left * frac, side_order)
                        if got:
                            break
                left -= got
            if left < 0.005:
                break
        if left >= 0.005:
            self.log.short[net] = round(left, 3)
        return add - left

    # -- coupled -------------------------------------------------------------
    def _coupled_spans(self, p, n):
        """``(iP, iN, u, P0, e, t0, t1)`` for every parallel stretch where the
        two halves run side by side on one layer: P0 a point on P's line, u its
        direction, e the signed offset to N along the left normal, [t0, t1]
        the shared extent along u from P0."""
        out = []
        for ip, sp in self.segs_of(p):
            L = sp.length
            if L < 1e-6:
                continue
            u = ((sp.x1 - sp.x0) / L, (sp.y1 - sp.y0) / L)
            nl = (-u[1], u[0])
            for iN, sn in self.segs_of(n):
                if sn.layer != sp.layer or sn.length < 1e-6:
                    continue
                v = ((sn.x1 - sn.x0) / sn.length, (sn.y1 - sn.y0) / sn.length)
                if abs(u[0] * v[1] - u[1] * v[0]) > 1e-6:
                    continue
                e = (sn.x0 - sp.x0) * nl[0] + (sn.y0 - sp.y0) * nl[1]
                if abs(e) < 1e-6 or abs(e) > 1.0:
                    continue
                ta = (sn.x0 - sp.x0) * u[0] + (sn.y0 - sp.y0) * u[1]
                tb = (sn.x1 - sp.x0) * u[0] + (sn.y1 - sp.y0) * u[1]
                t0, t1 = max(0.0, min(ta, tb)), min(L, max(ta, tb))
                if t1 - t0 > 0:
                    out.append((ip, iN, u, (sp.x0, sp.y0), e, t0, t1))
        out.sort(key=lambda r: -(r[6] - r[5]))
        return out

    def _try_coupled(self, p, n, add, span_row):
        ip, iN, u, P0, e, t0, t1 = span_row
        sp_, sn_ = self.res.segments[ip], self.res.segments[iN]
        o = self.opts
        w = max(sp_.width_mm, sn_.width_mm)
        # straight centreline before and after the row, long enough that the
        # offset of the first and last mitre stays on it
        lead = 0.05 + abs(e)
        sp = abs(e) + max(o.gap_mm, 3.0 * w)
        room = (t1 - t0) - 2 * o.margin_mm - 2 * lead
        if room < 2 * sp:
            return 0.0
        nl = (-u[1], u[0])
        C = (P0[0] + nl[0] * e / 2, P0[1] + nl[1] * e / 2)

        def at(base, t):
            return (base[0] + u[0] * t, base[1] + u[1] * t)
        kmax = int(room // (2 * sp))
        # The mitre has to be long enough to survive the offset: at a 45
        # degree corner the inner half loses ``|e| tan(22.5)`` of each mitre
        # leg, so a 0.05 mm mitre folds back on a 0.27 mm pair.
        c = min(sp / 4.0, max(0.05, 0.4 * abs(e)))
        for k in range(1, kmax + 1):
            per = add / k
            h = bump_height(per, c)
            if h > o.hmax_mm:
                continue
            # the inner half's legs must stay a track and a gap apart
            if h < 2 * c + abs(e) + w:
                break
            span = 2 * sp * k
            steps = max(1, int((room - span) // o.step_mm))
            for side in (1, -1):
                nb = (nl[0] * side, nl[1] * side)
                for j in range(steps + 1):
                    off = (room - span) / 2 + ((j + 1) // 2) * o.step_mm * \
                        (1 if j % 2 else -1)
                    if off < 0 or off > room - span:
                        continue
                    ts = t0 + o.margin_mm + lead + off
                    cs = at(C, ts)
                    cpts = [at(C, ts - lead)] + bump_path(cs, u, nb, sp, h,
                                                          k, c) \
                        + [at(C, ts + span + lead)]
                    pP = offset_polyline(cpts, -e / 2)
                    pN = offset_polyline(cpts, e / 2)
                    if pP is None or pN is None:
                        continue
                    fullP = [(sp_.x0, sp_.y0)] + pP + [(sp_.x1, sp_.y1)]
                    # N may run either way along u
                    if (sn_.x1 - sn_.x0) * u[0] + (sn_.y1 - sn_.y0) * u[1] > 0:
                        fullN = [(sn_.x0, sn_.y0)] + pN + [(sn_.x1, sn_.y1)]
                    else:
                        fullN = [(sn_.x0, sn_.y0)] + pN[::-1] + \
                            [(sn_.x1, sn_.y1)]
                    if not self.fits(sp_, fullP, skip=(ip, iN)):
                        continue
                    newP = [copper.seg_item(p, sp_.layer, a, b, sp_.width_mm)
                            for a, b in zip(fullP, fullP[1:])
                            if math.hypot(b[0] - a[0], b[1] - a[1]) >= 1e-6]
                    if not self.fits(sn_, fullN, skip=(ip, iN), extra=newP):
                        continue
                    gP = path_len(pP) - (span + 2 * lead)
                    gN = path_len(pN) - (span + 2 * lead)
                    self._replace(ip, fullP)
                    self._replace(iN, fullN)
                    self.log.bumps += 2 * k
                    self.log.added_mm += gP + gN
                    return 0.5 * (gP + gN)
        return 0.0

    def add_length_pair(self, p, n, add):
        """Add ``add`` mm to both halves with coupled bumps.  Returns what
        was added (the mean of the two halves' gains)."""
        left = add
        for _round in range(2):
            for row in self._coupled_spans(p, n):
                if left < 0.005:
                    break
                got = self._try_coupled(p, n, left, row)
                if not got:
                    for frac in (0.75, 0.5, 0.25):
                        got = self._try_coupled(p, n, left * frac, row)
                        if got:
                            break
                if got:
                    left -= got
                    break               # segment indices moved: re-scan
            if left < 0.005:
                break
        return add - left


# --------------------------------------------------------------------------
# Tolerances and groups
# --------------------------------------------------------------------------

def pair_tolerance(name, net_class, routing, group=None):
    """``(mm or None, source)`` for a pair's intra-pair skew tolerance.

    Order: the pair's length group, ``routing.pair_skew_mm`` by pair name, by
    net class, ``default``; then the class's ``skew_ps`` budget
    (:data:`bdgen.rules.integrity.NET_CLASSES`) over
    ``routing.delay_ps_per_mm``.  ``None`` when nothing declares one -- then
    the skew is reported unchecked, never passed.
    """
    if group is not None and group.pair_skew_mm is not None:
        return group.pair_skew_mm, "length group %s" % group.name
    table = getattr(routing, "pair_skew_mm", {}) or {}
    for key, src in ((name, "pair"), (net_class, "net class"),
                     ("default", "default")):
        if key in table:
            return table[key], "routing.pair_skew_mm[%s] (%s)" % (key, src)
    delay = getattr(routing, "delay_ps_per_mm", 0.0) or 0.0
    if delay > 0:
        from bdgen.rules.integrity import NET_CLASSES
        ps = NET_CLASSES.get(net_class, {}).get("skew_ps")
        if ps:
            return ps / delay, ("%s skew_ps %g over %g ps/mm"
                                % (net_class, ps, delay))
    return None, "none declared"


def group_members(group, nets, pair_of) -> list:
    """Members of a length group: ``("net", name)`` or ``("pair", name)``."""
    chosen = []
    for n in list(group.nets) + sorted(
            x for x in nets if any(fnmatch.fnmatchcase(x, g)
                                   for g in group.match)):
        if n in pair_of:
            m = ("pair", pair_of[n])
        else:
            m = ("net", n)
        if m not in chosen:
            chosen.append(m)
    return chosen


def tune(res, ctx, layout, grid, rules, pairs: dict, routing,
         opts: TuneOptions = None) -> dict:
    """Skew-compensate every routed pair, then match every length group.

    ``pairs``: ``{pair name: (p, n)}`` of the pairs to treat; ``routing``: a
    :class:`~bdgen.layout.constraints.RoutingRules` (or ``None``).
    Returns the report the route stage prints.
    """
    t = Tuner(res, ctx, layout, grid, rules, opts)
    groups = list(getattr(routing, "length_groups", ()) or ())
    pair_of = {}
    for name, (p, n) in pairs.items():
        pair_of[p] = name
        pair_of[n] = name
    routed = set(res.routed_nets)
    all_nets = set(ctx.design.nets)
    group_of_pair = {}
    for g in groups:
        for kind, name in group_members(g, all_nets, pair_of):
            if kind == "pair":
                group_of_pair.setdefault(name, g)

    tol = {}
    for name, (p, n) in pairs.items():
        net = ctx.design.nets.get(p)
        cls = (net.net_class if net else "") or "default"
        tol[name] = pair_tolerance(name, cls, routing, group_of_pair.get(name))

    def compensate():
        lens = net_lengths(res)
        for name, (p, n) in sorted(pairs.items()):
            if p not in routed or n not in routed:
                continue
            tl = tol[name][0]
            target = 0.25 * tl if tl else 0.01
            d = lens.get(p, 0.0) - lens.get(n, 0.0)
            if abs(d) <= target:
                continue
            short, other = (n, p) if d > 0 else (p, n)
            t.add_length(short, abs(d), away_from=other)
            lens = net_lengths(res)

    compensate()
    group_rows = []
    for g in groups:
        members = group_members(g, all_nets, pair_of)
        for _round in range(max(1, t.opts.rounds)):
            lens = net_lengths(res)
            ml = {}
            for kind, name in members:
                if kind == "net":
                    if name in routed:
                        ml[(kind, name)] = lens.get(name, 0.0)
                else:
                    p, n = pairs[name]
                    if p in routed and n in routed:
                        ml[(kind, name)] = 0.5 * (lens.get(p, 0.0)
                                                  + lens.get(n, 0.0))
            if not ml:
                break
            target = max(ml.values())
            eps = min(0.25 * g.tolerance_mm, 0.05)
            todo = [(m, target - L) for m, L in ml.items() if target - L > eps]
            if not todo:
                break
            for (kind, name), need in todo:
                if kind == "net":
                    t.add_length(name, need)
                else:
                    p, n = pairs[name]
                    got = t.add_length_pair(p, n, need)
                    if need - got > eps:
                        rest = need - got
                        a = t.add_length(p, rest, away_from=n)
                        b = t.add_length(n, rest, away_from=p)
                        if a or b:
                            t.log.decoupled.append(name)
        # skew again: decoupled tuning can leave the halves apart
        compensate()
        group_rows.append(_group_row(g, members, res, pairs, routed))
    t.finish()

    pair_rows = {}
    lens = net_lengths(res)
    for name, (p, n) in sorted(pairs.items()):
        tl, src = tol[name]
        if p in routed and n in routed:
            sk = abs(lens.get(p, 0.0) - lens.get(n, 0.0))
            pair_rows[name] = {
                "skew_mm": round(sk, 4), "tolerance_mm": tl, "source": src,
                "ok": (None if tl is None else sk <= tl + 1e-6),
                "p_mm": round(lens.get(p, 0.0), 3),
                "n_mm": round(lens.get(n, 0.0), 3)}
        else:
            pair_rows[name] = {"skew_mm": None, "tolerance_mm": tl,
                               "source": src, "ok": False,
                               "unrouted": [x for x in (p, n)
                                            if x not in routed]}
    return {"pairs": pair_rows, "groups": group_rows,
            "bumps": t.log.bumps, "added_mm": round(t.log.added_mm, 3),
            "short": dict(t.log.short),
            "decoupled": sorted(set(t.log.decoupled))}


def _group_row(g, members, res, pairs, routed) -> dict:
    lens = net_lengths(res)
    ml = {}
    unrouted = []
    for kind, name in members:
        if kind == "net":
            if name in routed:
                ml[name] = lens.get(name, 0.0)
            else:
                unrouted.append(name)
        else:
            p, n = pairs[name]
            if p in routed and n in routed:
                ml[name] = 0.5 * (lens.get(p, 0.0) + lens.get(n, 0.0))
            else:
                unrouted.append(name)
    spread = (max(ml.values()) - min(ml.values())) if len(ml) > 1 else 0.0
    return {"name": g.name, "members": len(members),
            "lengths_mm": {k: round(v, 3) for k, v in sorted(ml.items())},
            "spread_mm": round(spread, 4), "tolerance_mm": g.tolerance_mm,
            "unrouted": unrouted,
            "ok": bool(ml) and not unrouted and spread <= g.tolerance_mm + 1e-6}
