"""Routability as a placement objective: a price field the placer descends.

:mod:`bdgen.layout.routability` says, from a placement, where routing will
run short: congestion (RUDY demand per MST edge against counted track
supply), via budget (vias needed against legal via sites) and BGA escape.
Read after placement it can only report.  This module turns it into a term
the global placer and the legaliser optimise, so a dense board is placed
routable rather than repaired late.

How it stays cheap
------------------

The full estimate rasterises every pad and costs a fraction of a second, too
much per move but fine every few iterations.  So the estimate is run
periodically (:meth:`Field.refresh`) and frozen into two **price maps** per
cell: congestion price ``clip(demand/supply - start, 0, cap)`` and via
price ``clip(needed/sites - start, 0, cap)``, smoothed so a price has a slope
outside the cell it sits in.  Between refreshes the term is evaluated against
the frozen prices, and that is incremental by construction: a part's cost
depends only on its own pads and the MST edges of its own nets, so a
legaliser candidate is scored from that part alone (:meth:`Field.part_cost`),
and the placer's gradient is a few vector operations over pads and edges.
When the legaliser accepts a move, :meth:`Field.commit` moves that part's
via need and its edges' demand to the new cells and re-derives the prices,
so the next part is priced with the move in it (parts leaving a hot cell
otherwise all pick the same cool neighbour).

The energy (lower is better, zero where nothing is near overflow):

* **edges**: each MST edge of a routed net pays its length times the mean
  congestion price over its RUDY box, which is exactly the price-weighted
  demand it adds in the estimate (the box integral comes from a summed-area
  table, so it is exact for the piecewise-constant map and O(1) per edge);
* **pads**: each pad pays the congestion price where it stands (a pad takes
  track supply), and each SMD pad on a plane net also pays the via price (it
  needs a via there);
* **escape budget**: around every IC whose via sites fall short of its
  escape budget (:func:`bdgen.layout.routability.escape_budget`), every
  other part's pads pay the depth they reach into the IC's ring, scaled by
  the IC's relative shortfall, which pushes support parts outwards.

Ball-grid parts carry no pad price of their own: their vias stand in their
own field and move with them, so pricing their pads would only push a BGA
away from the congestion it brings with it.  BGA over-capacity (signal balls
left unescaped) depends on the package and the layer count, not on where the
part is, so it is reported by the estimate and is not a placement term.

What it does not claim: the frozen map is a linearisation.  A part that
moves out of a hot cell lowers the price there for everyone, which the map
learns only at the next refresh; refreshing every ten iterations has been
enough on the bundled example (knowledge/placement.md records the numbers).
"""
from __future__ import annotations

import math
import time

import numpy as np

from bdgen.layout import routability as RA

#: Field defaults; the layout spec's ``routability:`` section and
#: :func:`bdgen.layout.pipeline.run` override them.
DEFAULTS = {
    #: congestion price starts at this demand/supply (a margin below 1.0, so
    #: parts are moved off a cell before it overflows, not after)
    "congestion_start": 0.8,
    #: via price starts at this needed/sites ratio
    "via_start": 0.8,
    #: price cap per cell (an infinite ratio -- no supply -- prices at this)
    "cap": 4.0,
    #: [1 2 1] smoothing passes over the price maps
    "smooth": 2,
    #: weight of a pad's congestion price (a pad takes supply) ...
    "block_weight": 0.25,
    #: ... and of a plane-net SMD pad's via price (it needs a via)
    "via_weight": 1.0,
    #: weight of the escape-budget push on support parts
    "escape_weight": 1.0,
    #: placer iterations between refreshes
    "every": 10,
    #: the legaliser's weight as a multiple of the placer's (0: the
    #: legaliser ignores the field). 0.25 on measurement: at 1.0 the
    #: legaliser's searches traded distance for price so freely that
    #: legalisation grew HPWL 15 % instead of 2 % (bundled example, seed 0,
    #: weight 2); at 0.25 it grew 2 % and the overflow still fell
    "legalize_scale": 0.25,
}

#: Finite-difference step for an edge's box integral, mm.
FD_MM = 0.05


def _blur(m: np.ndarray, passes: int) -> np.ndarray:
    """Separable [1 2 1]/4 smoothing with the edge cells repeated."""
    for _ in range(max(0, int(passes))):
        p = np.pad(m, 1, mode="edge")
        m = 0.25 * p[1:-1, :-2] + 0.5 * p[1:-1, 1:-1] + 0.25 * p[1:-1, 2:]
        p = np.pad(m, 1, mode="edge")
        m = 0.25 * p[:-2, 1:-1] + 0.5 * p[1:-1, 1:-1] + 0.25 * p[2:, 1:-1]
    return m


class Field:
    """The routability price field for one placement context.

    ``rules`` is the routing resource (:class:`bdgen.layout.routability.Rules`);
    ``cons`` the layout constraints, for reserved corridors; ``escape`` the
    escape-budget keys of the ``routability:`` section.
    """

    def __init__(self, ctx, rules=None, *, cons=None, cell_mm: float = 2.5,
                 resolution_mm: float = 0.1, escape: dict = None, **kw):
        unknown = set(kw) - set(DEFAULTS)
        if unknown:
            raise TypeError("unknown Field option(s): %s"
                            % ", ".join(sorted(unknown)))
        self.ctx = ctx
        self.rules = rules or RA.Rules()
        self.cons = cons
        self.cell_mm = float(cell_mm)
        self.resolution_mm = float(resolution_mm)
        self.opt = dict(DEFAULTS, **kw)
        self.escape = dict(escape or {})
        self.every = max(1, int(self.opt["every"]))
        self.rep = None
        self.refreshes = 0
        self.seconds = 0.0
        self.history = []
        self._build_pads(ctx)

    # -- static tables ----------------------------------------------------
    def _build_pads(self, ctx) -> None:
        refs = list(ctx.refs)
        idx = {r: i for i, r in enumerate(refs)}
        plane = set(getattr(ctx, "plane_nets", ()))
        routed = [n for n in getattr(ctx, "routable_nets", ())
                  if n not in plane]
        rset = set(routed)
        owner, lx, ly, via, net_of, thru = [], [], [], [], [], []
        self.net_pads = {}
        for name in sorted(getattr(ctx, "net_pads", {})):
            for pd in ctx.net_pads[name]:
                i = idx.get(pd.ref)
                if i is None:
                    continue
                k = len(owner)
                owner.append(i)
                lx.append(pd.local_x)
                ly.append(pd.local_y)
                via.append(1.0 if (name in plane and not pd.through) else 0.0)
                net_of.append(name)
                thru.append(bool(pd.through))
                if name in rset:
                    self.net_pads.setdefault(name, []).append(k)
        self.n = len(refs)
        self.refs = refs
        self.owner = np.asarray(owner, dtype=np.int64)
        self.lx = np.asarray(lx, dtype=float)
        self.ly = np.asarray(ly, dtype=float)
        self.via_w = np.asarray(via, dtype=float)
        self.through = np.asarray(thru, dtype=bool)
        #: pad price applies (0 for ball-grid parts, set at refresh)
        self.pad_on = np.ones(len(owner))
        cnt = np.zeros(self.n)
        np.add.at(cnt, self.owner, 1.0)
        self.count = np.where(cnt == 0.0, 1.0, cnt)
        self.pads_of = [[] for _ in range(self.n)]
        for k, i in enumerate(owner):
            self.pads_of[i].append(k)
        self.pads_of = [np.asarray(p, dtype=np.int64) for p in self.pads_of]
        self.ea = np.zeros(0, dtype=np.int64)
        self.eb = np.zeros(0, dtype=np.int64)
        self.edges_of = [np.zeros(0, dtype=np.int64)] * self.n
        self.ics = []

    # -- geometry ---------------------------------------------------------
    def pad_xy(self, st, sel=None):
        """Board coordinates of the field's pads (all, or ``sel``)."""
        ca, sa, mirror = st._rot_terms()
        o = self.owner if sel is None else self.owner[sel]
        lx = self.lx if sel is None else self.lx[sel]
        ly = (self.ly if sel is None else self.ly[sel]) * mirror[o]
        return (st.x[o] + lx * ca[o] - ly * sa[o],
                st.y[o] + lx * sa[o] + ly * ca[o])

    @property
    def ready(self) -> bool:
        return self.rep is not None

    # -- refresh ----------------------------------------------------------
    def refresh(self, st) -> "RA.Report":
        """Run the full estimate on ``st`` and freeze its prices and MSTs."""
        from bdgen.layout.model import Layout
        t0 = time.time()
        ctx = self.ctx
        layout = Layout(getattr(getattr(ctx, "design", None), "name", "")
                        or "placement", ctx.board)
        st.store(layout)
        rep = RA.estimate(ctx, layout, self.rules, cell_mm=self.cell_mm,
                          resolution_mm=self.resolution_mm,
                          corridors=RA.corridor_reservations(
                              ctx, layout, self.cons, self.rules))
        # the raw maps, kept so a single move can be applied to them
        # (commit) without a full estimate
        self.dem_h = rep.demand_h.copy()
        self.dem_v = rep.demand_v.copy()
        self.sup_h = rep.supply_h
        self.sup_v = rep.supply_v
        self.need = rep.vias_needed.copy()
        self.sites = rep.via_sites
        self.x0, self.y0 = rep.x0, rep.y0
        self.ncx, self.ncy = rep.ncx, rep.ncy
        self._prices()

        # ball-grid parts: no pad price of their own
        bga = {self.refs.index(b["ref"]) for b in rep.bga
               if b["ref"] in self.refs}
        self.pad_on = np.where(np.isin(self.owner, list(bga)), 0.0, 1.0)

        # MST topology of every routed net at the current positions
        px, py = self.pad_xy(st)
        ea, eb = [], []
        for name, ks in self.net_pads.items():
            if len(ks) < 2:
                continue
            pts = [(px[k], py[k]) for k in ks]
            for a, b in RA._mst_edges(pts):
                ea.append(ks[a])
                eb.append(ks[b])
        self.ea = np.asarray(ea, dtype=np.int64)
        self.eb = np.asarray(eb, dtype=np.int64)
        inc = [[] for _ in range(self.n)]
        for e, (a, b) in enumerate(zip(ea, eb)):
            inc[self.owner[a]].append(e)
            if self.owner[b] != self.owner[a]:
                inc[self.owner[b]].append(e)
        self.edges_of = [np.asarray(v, dtype=np.int64) for v in inc]

        # ICs short of escape sites: their ring pushes support parts out
        self.ics = []
        if self.opt["escape_weight"] > 0:
            for d in RA.escape_budget(
                    ctx, layout, self.rules, rep, cons=self.cons,
                    radius_mm=self.escape.get("escape_radius_mm"),
                    min_pins=self.escape.get("escape_min_pins"),
                    per_pin=self.escape.get("escape_per_pin")):
                if d["shortfall"] > 0 and d["need"] > 0:
                    self.ics.append((self.refs.index(d["ref"]),
                                     d["radius_mm"],
                                     min(1.0, d["shortfall"] / d["need"])))
        self.rep = rep
        self.refreshes += 1
        dt = time.time() - t0
        self.seconds += dt
        s = rep.summary()
        self.history.append({"cost": round(rep.cost(), 4),
                             "overflow_mm": s["overflow_mm"],
                             "via_overflow": s["via_overflow"],
                             "escape_short": len(self.ics),
                             "seconds": round(dt, 2)})
        return rep

    def _prices(self) -> None:
        """Price maps and the congestion summed-area table from the raw maps."""
        o = self.opt
        cap = float(o["cap"])
        with np.errstate(divide="ignore", invalid="ignore"):
            h = np.where(self.sup_h > 1e-9, self.dem_h / self.sup_h,
                         np.where(self.dem_h > 0, np.inf, 0.0))
            v = np.where(self.sup_v > 1e-9, self.dem_v / self.sup_v,
                         np.where(self.dem_v > 0, np.inf, 0.0))
            vr = np.where(self.sites > 1e-9, self.need / self.sites,
                          np.where(self.need > 0.5, np.inf, 0.0))
        cong = np.maximum(h, v)
        cong = np.where(np.isfinite(cong), cong, o["congestion_start"] + cap)
        vr = np.where(np.isfinite(vr), vr, o["via_start"] + cap)
        self.pc = _blur(np.clip(cong - o["congestion_start"], 0.0, cap),
                        o["smooth"])
        self.pv = _blur(np.clip(vr - o["via_start"], 0.0, cap), o["smooth"])
        cum = np.zeros((self.ncy + 1, self.ncx + 1))
        cum[1:, 1:] = np.cumsum(np.cumsum(self.pc, axis=0), axis=1) \
            * self.cell_mm * self.cell_mm
        self.cum = cum

    def _rudy(self, xa, ya, xb, yb, sign: float) -> None:
        """Add (``sign`` +1) or remove (-1) edges' RUDY demand, as the
        estimate spreads it."""
        cell = self.cell_mm
        p = self.rules.pitch
        for k in range(len(xa)):
            dx, dy = abs(xb[k] - xa[k]), abs(yb[k] - ya[k])
            w, h = max(dx, p), max(dy, p)
            mx, my = 0.5 * (xa[k] + xb[k]), 0.5 * (ya[k] + yb[k])
            c0, c1, ox = RA._overlap(mx - 0.5 * w, mx + 0.5 * w, self.x0,
                                     cell, self.ncx)
            r0, r1, oy = RA._overlap(my - 0.5 * h, my + 0.5 * h, self.y0,
                                     cell, self.ncy)
            if c0 >= c1 or r0 >= r1:
                continue
            frac = np.outer(oy / h, ox / w)
            self.dem_h[r0:r1, c0:c1] += sign * dx * frac
            self.dem_v[r0:r1, c0:c1] += sign * dy * frac

    def _vias(self, px, py, w, sign: float) -> None:
        cx = ((np.asarray(px) - self.x0) // self.cell_mm).astype(np.int64)
        cy = ((np.asarray(py) - self.y0) // self.cell_mm).astype(np.int64)
        ok = (cx >= 0) & (cx < self.ncx) & (cy >= 0) & (cy < self.ncy) \
            & (w > 0)
        np.add.at(self.need, (cy[ok], cx[ok]), sign * w[ok])

    def _edge_vias(self, st, es, sign: float) -> None:
        """The estimate's expected layer change, ``p_layer_change`` at each
        SMD end of an edge longer than ``short_mm``, for edges ``es`` at the
        state's current positions (ball-grid ends excepted: their vias are
        in their field)."""
        a, b = self.ea[es], self.eb[es]
        ax, ay = self.pad_xy(st, a)
        bx, by = self.pad_xy(st, b)
        long_ = (np.abs(bx - ax) + np.abs(by - ay)) > self.rules.short_mm
        p = self.rules.p_layer_change
        for ends, x, y in ((a, ax, ay), (b, bx, by)):
            w = (long_ & ~self.through[ends]) * self.pad_on[ends] * p
            self._vias(x, y, w, sign)

    def commit(self, st, i: int, old_x: float, old_y: float) -> None:
        """Part ``i`` has moved from ``(old_x, old_y)`` to where ``st`` has
        it: move its plane-pad vias and its nets' MST-edge demand from the
        old cells to the new ones and re-derive the prices.

        This is the incremental update: only the cells the part's pads and
        its nets' edges touch change, and the next candidate is priced with
        this move in it -- without it, parts leaving a hot cell all pick the
        same cool neighbour and overload it.
        """
        if self.rep is None:
            return
        ks = self.pads_of[i]
        es = self.edges_of[i]
        if not len(ks):
            return
        nx, ny = st.x[i], st.y[i]
        wv = self.via_w[ks] * self.pad_on[ks]
        st.x[i], st.y[i] = old_x, old_y
        try:
            px, py = self.pad_xy(st, ks)
            self._vias(px, py, wv, -1.0)
            if len(es):
                ax, ay = self.pad_xy(st, self.ea[es])
                bx, by = self.pad_xy(st, self.eb[es])
                self._rudy(ax, ay, bx, by, -1.0)
                self._edge_vias(st, es, -1.0)
        finally:
            st.x[i], st.y[i] = nx, ny
        px, py = self.pad_xy(st, ks)
        self._vias(px, py, wv, 1.0)
        if len(es):
            ax, ay = self.pad_xy(st, self.ea[es])
            bx, by = self.pad_xy(st, self.eb[es])
            self._rudy(ax, ay, bx, by, 1.0)
            self._edge_vias(st, es, 1.0)
        np.clip(self.dem_h, 0.0, None, out=self.dem_h)
        np.clip(self.dem_v, 0.0, None, out=self.dem_v)
        np.clip(self.need, 0.0, None, out=self.need)
        self._prices()
        self.commits = getattr(self, "commits", 0) + 1

    # -- sampling ---------------------------------------------------------
    def _sample(self, m: np.ndarray, x, y):
        """Bilinear value and gradient of a cell-centred map at points."""
        fx = (np.asarray(x) - self.x0) / self.cell_mm - 0.5
        fy = (np.asarray(y) - self.y0) / self.cell_mm - 0.5
        fx = np.clip(fx, 0.0, self.ncx - 1.0)
        fy = np.clip(fy, 0.0, self.ncy - 1.0)
        i0 = np.minimum(np.floor(fx).astype(np.int64), max(self.ncx - 2, 0))
        j0 = np.minimum(np.floor(fy).astype(np.int64), max(self.ncy - 2, 0))
        i1 = np.minimum(i0 + 1, self.ncx - 1)
        j1 = np.minimum(j0 + 1, self.ncy - 1)
        tx = fx - i0
        ty = fy - j0
        a, b = m[j0, i0], m[j0, i1]
        c, d = m[j1, i0], m[j1, i1]
        v = (a * (1 - tx) + b * tx) * (1 - ty) + (c * (1 - tx) + d * tx) * ty
        gx = ((b - a) * (1 - ty) + (d - c) * ty) / self.cell_mm
        gy = ((c - a) * (1 - tx) + (d - b) * tx) / self.cell_mm
        return v, gx, gy

    def _cum_at(self, x, y):
        """Integral of the congestion price from the grid origin to (x, y)."""
        fx = np.clip((np.asarray(x) - self.x0) / self.cell_mm, 0.0, self.ncx)
        fy = np.clip((np.asarray(y) - self.y0) / self.cell_mm, 0.0, self.ncy)
        i0 = np.minimum(np.floor(fx).astype(np.int64), self.ncx - 1)
        j0 = np.minimum(np.floor(fy).astype(np.int64), self.ncy - 1)
        tx = fx - i0
        ty = fy - j0
        c = self.cum
        a, b = c[j0, i0], c[j0, i0 + 1]
        cc, d = c[j0 + 1, i0], c[j0 + 1, i0 + 1]
        return (a * (1 - tx) + b * tx) * (1 - ty) + (cc * (1 - tx) + d * tx) * ty

    def _edge_energy(self, xa, ya, xb, yb):
        """Length times mean congestion price over each edge's RUDY box."""
        p = self.rules.pitch
        dx = np.abs(xb - xa)
        dy = np.abs(yb - ya)
        w = np.maximum(dx, p)
        h = np.maximum(dy, p)
        mx = 0.5 * (xa + xb)
        my = 0.5 * (ya + yb)
        x0, x1 = mx - 0.5 * w, mx + 0.5 * w
        y0, y1 = my - 0.5 * h, my + 0.5 * h
        s = (self._cum_at(x1, y1) - self._cum_at(x0, y1)
             - self._cum_at(x1, y0) + self._cum_at(x0, y0))
        return (dx + dy) * s / (w * h)

    def _escape_terms(self, st, px, py, sel_owner, via_w, want_grad=True):
        """Escape-ring energy and gradient for pads at (px, py)."""
        e = np.zeros(len(px))
        gx = np.zeros(len(px))
        gy = np.zeros(len(px))
        if not self.ics:
            return e, gx, gy
        bx0, by0, bx1, by1 = st.courtyard_boxes()
        wt = self.opt["escape_weight"] * (1.0 + via_w)
        for k, rad, s in self.ics:
            other = sel_owner != k
            if not other.any():
                continue
            x0, y0, x1, y1 = bx0[k], by0[k], bx1[k], by1[k]
            qx = np.clip(px, x0, x1)
            qy = np.clip(py, y0, y1)
            ddx, ddy = px - qx, py - qy
            out_d = np.hypot(ddx, ddy)
            inside = out_d <= 1e-12
            # inside: distance to the nearest edge, and its outward normal
            el, er = px - x0, x1 - px
            et, eb = py - y0, y1 - py
            m = np.minimum(np.minimum(el, er), np.minimum(et, eb))
            sd = np.where(inside, -m, out_d)
            pen = np.clip(rad - sd, 0.0, None) * other
            e += s * wt * pen
            if not want_grad:
                continue
            with np.errstate(divide="ignore", invalid="ignore"):
                nx = np.where(inside, np.where(el == m, -1.0,
                                               np.where(er == m, 1.0, 0.0)),
                              ddx / np.where(out_d > 0, out_d, 1.0))
                ny = np.where(inside, np.where((et == m) & (nx == 0), -1.0,
                                               np.where((eb == m) & (nx == 0),
                                                        1.0, 0.0)),
                              ddy / np.where(out_d > 0, out_d, 1.0))
            act = (pen > 0).astype(float)
            gx -= s * wt * act * nx
            gy -= s * wt * act * ny
        return e, gx, gy

    # -- the placer's term ------------------------------------------------
    def gradient(self, st, grad: bool = True):
        """``(energy, gx, gy)`` per component (gradients averaged over each
        part's pads, as the wirelength term's are), or the energy alone."""
        if self.rep is None:
            z = np.zeros(st.n)
            return (0.0, z, z.copy()) if grad else 0.0
        o = self.opt
        px, py = self.pad_xy(st)
        vc, gcx, gcy = self._sample(self.pc, px, py)
        vv, gvx, gvy = self._sample(self.pv, px, py)
        wb = o["block_weight"] * self.pad_on
        wv = o["via_weight"] * self.via_w * self.pad_on
        e_pad = wb * vc + wv * vv
        e_esc, ex, ey = self._escape_terms(st, px, py, self.owner,
                                           self.via_w, grad)
        total = float(e_pad.sum() + e_esc.sum())
        gpx = wb * gcx + wv * gvx + ex
        gpy = wb * gcy + wv * gvy + ey
        if len(self.ea):
            a, b = self.ea, self.eb
            xa, ya, xb, yb = px[a], py[a], px[b], py[b]
            total += float(self._edge_energy(xa, ya, xb, yb).sum())
            if grad:
                h = FD_MM
                for arr_name, k in (("xa", a), ("ya", a), ("xb", b),
                                    ("yb", b)):
                    args = {"xa": xa, "ya": ya, "xb": xb, "yb": yb}
                    up = dict(args)
                    dn = dict(args)
                    up[arr_name] = args[arr_name] + h
                    dn[arr_name] = args[arr_name] - h
                    d = (self._edge_energy(up["xa"], up["ya"], up["xb"],
                                           up["yb"])
                         - self._edge_energy(dn["xa"], dn["ya"], dn["xb"],
                                             dn["yb"])) / (2.0 * h)
                    np.add.at(gpx if arr_name[0] == "x" else gpy, k, d)
        if not grad:
            return total
        gx = np.zeros(st.n)
        gy = np.zeros(st.n)
        np.add.at(gx, self.owner, gpx)
        np.add.at(gy, self.owner, gpy)
        return total, gx / self.count, gy / self.count

    def energy(self, st) -> float:
        return self.gradient(st, grad=False)

    # -- the legaliser's term ---------------------------------------------
    def part_cost(self, st, i: int, x: float = None, y: float = None) -> float:
        """Energy of part ``i``'s pads and its nets' edges with ``i`` at
        ``(x, y)`` (default: where it is), everything else where it is.

        Only that part's pads and incident MST edges are evaluated, so a
        legaliser can score each candidate position of one part cheaply.
        Never negative, so a search that stops once distance alone exceeds
        the best cost stays exact.
        """
        if self.rep is None:
            return 0.0
        ks = self.pads_of[i]
        if not len(ks):
            return 0.0
        ox, oy = st.x[i], st.y[i]
        if x is not None:
            st.x[i], st.y[i] = x, y
        try:
            o = self.opt
            px, py = self.pad_xy(st, ks)
            vc = self._sample(self.pc, px, py)[0]
            vv = self._sample(self.pv, px, py)[0]
            on = self.pad_on[ks]
            e = float((o["block_weight"] * on * vc
                       + o["via_weight"] * self.via_w[ks] * on * vv).sum())
            if self.ics:
                e += float(self._escape_terms(st, px, py, self.owner[ks],
                                              self.via_w[ks], False)[0].sum())
            es = self.edges_of[i]
            if len(es):
                ax, ay = self.pad_xy(st, self.ea[es])
                bx, by = self.pad_xy(st, self.eb[es])
                e += float(self._edge_energy(ax, ay, bx, by).sum())
            return e
        finally:
            st.x[i], st.y[i] = ox, oy

    def stats(self) -> dict:
        return {"refreshes": self.refreshes,
                "commits": getattr(self, "commits", 0),
                "seconds": round(self.seconds, 2),
                "history": list(self.history[-6:]),
                "options": dict(self.opt), "cell_mm": self.cell_mm,
                "resolution_mm": self.resolution_mm}
