"""Routability estimate for a placement: BGA escape, congestion, via budget.

Placement problems on a dense board have been found in routing or after it:
a ball field that cannot escape on the layers the board has, a corridor that
forty nets cross, a pocket where the vias a part needs have nowhere to stand.
This module answers those three questions from a placement alone, in seconds,
per region and with locations, so the answer can be read before routing, fed
to a placer as a cost, or raised as a warning by a rule or a stage gate.

It runs on a placement in memory (``Layout`` and ``LayoutContext``) and on a
placed ``.kicad_pcb`` (:func:`load_board`); on a board it also takes the
copper already there that the router may not move: pours, locked tracks and
vias, and plane layers (a layer mostly covered by one zone).

The three estimates
-------------------

1. **BGA escape per ring and side** (:func:`bga_escape`).  For each ball grid
   the balls are split into the four sides (the nearest package edge) and
   into rings counted from the outside.  A ring's signals leave either
   directly (the outermost ring still to escape on a layer) or through the
   channels between the balls (outer layer) or between the escape vias (every
   other layer).  Channels per gap come from the rules:
   ``n = floor((pitch - 2 r + clearance) / (trace + clearance))`` with ``r``
   the ball's or the via's keep-out to a trace edge, the via's being the
   larger of its copper and its hole rule.  Rings are assigned to layers
   outside-in, each layer taking the outermost ring left plus whatever the
   channels behind it carry; the result is the number of layers each side
   needs against the signal layers the board has, and which rings are left
   over.  A differential pair counts as two traces that must share a channel:
   where a channel takes one trace the pair is counted as split.

2. **Congestion map** (:func:`estimate`, ``congestion``).  Demand is RUDY
   (Spindler and Johannes, DATE 2007) applied per minimum-spanning-tree edge
   of each routed net rather than per net bounding box, horizontal and
   vertical apart: an edge spreads its own ``|dx|`` and ``|dy|`` over its box.
   Supply is **counted, not modelled**: each signal layer is rasterised with
   every pad, hole, pour and locked track grown by the trace keep-out, and
   the tracks that fit across each cell are counted run by run along cut
   lines (a gap narrower than one track carries none; one just wide enough
   carries one).  Expected vias are taken out of supply on every layer; in a
   ball field they are drawn where they will stand (the outward gap site, or
   the ball with via-in-pad).  Ground floods are not obstacles.  This
   answers the defect recorded for the old estimator (``congest.py``), whose
   area-based supply ignored pads and vias and saturated.

3. **Via budget** (``vias``).  Vias needed per cell: one per SMD pad of a
   plane net, one per ball that escapes on an inner layer, and an expected
   ``p_layer_change`` per SMD end of every connection longer than
   ``short_mm``.  Via sites per cell: legal via-centre area (every pad, hole
   and locked item grown by the via keep-out, through all layers) over the
   area one via needs, and inside a ball field the legal gap sites (or the
   balls, with via-in-pad) counted one by one, because those sites are
   points with micrometres of margin that no raster resolves.

What it does not claim
----------------------

It is a screening estimate.  Across placements, aggregate congestion figures
have not ranked routing completion on the bundled example (its DECISIONS
D-075 and the measured-supply follow-up); what this adds is the *where*.
Its spatial agreement with a router's opens is measured, not assumed:
:func:`compare_opens` scores a report against the unconnected items of a
KiCad DRC report, and knowledge/routing_completion.md records what it found.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field

import numpy as np

from bdgen.layout import geometry as geo

TOP = "top"
BOTTOM = "bottom"

#: Largest raster per layer; a bigger board gets a coarser resolution
#: (about 16 MB a layer, a few layers at once).
MAX_PIXELS = 16_000_000

#: Default thresholds, overridden by the layout spec's ``routability:``
#: section (:func:`bdgen.layout.spec._routability`).
DEFAULT_THRESHOLDS = {
    #: congestion: warn on a region whose demand/supply peaks above this
    "congestion_ratio": 1.0,
    #: via budget: warn on a region needing more vias than this x its sites
    #: (1.0: they do not fit even packed at the minimum spacing; packed that
    #: tight they also wall off the channel, so 0.5 is the stricter choice)
    "via_ratio": 1.0,
    #: BGA: warn when a side needs more signal layers than the board has
    "bga": True,
    #: a hot region must have at least this many cells to be reported
    "min_cells": 1,
    #: ... and at least this much congestion overflow, mm of track
    "min_overflow_mm": 5.0,
    #: ... or this many vias over ``via_ratio`` of its sites
    "min_via_excess": 2.0,
}


# --------------------------------------------------------------------------
# Rules
# --------------------------------------------------------------------------

@dataclass
class Rules:
    """The routing resource: track and via geometry, and the signal layers.

    Defaults are :mod:`bdgen.layout.route`'s.  ``signal_layers`` lists the
    routing layers; ``top``/``bottom`` name the outer copper layers (SMD pads
    sit there whether or not they are routing layers).
    """
    trace_mm: float = 0.10
    clearance_mm: float = 0.09
    via_pad_mm: float = 0.42
    via_drill_mm: float = 0.20
    hole_clearance_mm: float = 0.254
    hole_to_hole_mm: float = 0.50
    signal_layers: tuple = ("F.Cu", "B.Cu")
    top: str = "F.Cu"
    bottom: str = "B.Cu"
    via_in_pad: bool = False
    #: chance that an SMD end of a connection longer than ``short_mm`` needs a
    #: via. An assumption, not a measurement: see compare_opens and the lesson
    #: in knowledge/routing_completion.md for what it was checked against.
    p_layer_change: float = 0.5
    short_mm: float = 2.0
    #: share of a layer's supply in its preferred and its other direction
    #: (layers alternate horizontal, vertical, as the router's do)
    preferred_share: float = 0.7

    @property
    def pitch(self) -> float:
        return self.trace_mm + self.clearance_mm

    @property
    def trace_keep(self) -> float:
        """Obstacle edge to trace centreline."""
        return self.clearance_mm + 0.5 * self.trace_mm

    @property
    def via_keep(self) -> float:
        """Via centre to trace edge: the larger of the copper and hole rule."""
        return max(0.5 * self.via_pad_mm + self.clearance_mm,
                   0.5 * self.via_drill_mm + self.hole_clearance_mm)

    @property
    def via_spacing(self) -> float:
        """Centre to centre of two vias of different nets."""
        return max(self.via_pad_mm + self.clearance_mm,
                   self.via_drill_mm + self.hole_to_hole_mm)

    def channel_tracks(self, pitch: float, keep: float) -> int:
        """Tracks between two obstacles ``pitch`` apart, each with ``keep``
        from its centre to the nearest trace edge."""
        span = pitch - 2.0 * keep
        if span < self.trace_mm - 1e-9:
            return 0
        return int(math.floor((span + self.clearance_mm) / self.pitch + 1e-9))

    @classmethod
    def from_stack(cls, stack, escape: dict = None, **kw) -> "Rules":
        """Signal layers from a :class:`bdgen.stackup.Stackup`, via and track
        geometry from an ``ESCAPE``-style dict (the example's), if given."""
        sig = tuple(l.name for l in stack.layers if l.kind == "signal")
        args = dict(signal_layers=sig, top=stack.layers[0].name,
                    bottom=stack.layers[-1].name)
        for k in GEOMETRY_KEYS:
            if escape and k in escape:
                args[k] = float(escape[k])
        args.update(kw)
        return cls(**args)

    def as_dict(self) -> dict:
        return {k: getattr(self, k) for k in (
            "trace_mm", "clearance_mm", "via_pad_mm", "via_drill_mm",
            "hole_clearance_mm", "hole_to_hole_mm", "via_in_pad",
            "p_layer_change", "short_mm", "preferred_share")} | {
            "signal_layers": list(self.signal_layers),
            "top": self.top, "bottom": self.bottom}


#: the track and via geometry keys a Rules takes from an ESCAPE-style dict
GEOMETRY_KEYS = ("trace_mm", "clearance_mm", "via_pad_mm", "via_drill_mm",
                 "hole_clearance_mm", "hole_to_hole_mm")


class _GridRules:
    """The four attributes :func:`fanout.detect_ball_fields` reads off a grid."""

    def __init__(self, r: Rules):
        self.via_pad_mm = r.via_pad_mm
        self.via_drill_mm = r.via_drill_mm
        self.clearance_mm = r.clearance_mm
        self.hole_clearance_mm = r.hole_clearance_mm


# --------------------------------------------------------------------------
# Pads and fixed copper
# --------------------------------------------------------------------------

@dataclass
class PadShape:
    """One pad in board millimetres (``w``/``h`` after rotation)."""
    ref: str
    pin: str
    x: float
    y: float
    w: float
    h: float
    through: bool
    side: str
    net: str = ""
    shape: str = "rect"
    drill: float = 0.0


@dataclass
class Fixed:
    """Copper on a board that routing may not move, in board coordinates.

    ``zones``: ``(layer, net, [(x, y), ...])`` outlines of pours that are not
    planes; ``planes``: layer names a single zone mostly covers (not routing
    layers); ``tracks``: ``(layer, net, x0, y0, x1, y1, width)``;
    ``vias``: ``(net, x, y, size, drill)``.
    """
    zones: list = field(default_factory=list)
    planes: set = field(default_factory=set)
    tracks: list = field(default_factory=list)
    vias: list = field(default_factory=list)


def _quarter(angle: float) -> bool:
    """True when ``angle`` turns a pad's width into its height."""
    return int(round(angle / 90.0)) % 2 == 1


def pads_of(ctx, layout) -> list:
    """Every pad of every placed part, in board coordinates, with its net.

    A context read from a board file (:mod:`bdgen.layout.benchmark`) has the
    board's own pads, whose angle in the file already includes the part's;
    a design's context has the library pads, whose angle does not.
    """
    netmap = {}
    for name, pads in getattr(ctx, "net_pads", {}).items():
        for pd in pads:
            netmap[(pd.ref, pd.pin)] = name
    rows = getattr(ctx, "rows", None)
    out = []
    for ref, p in sorted(layout.placements.items()):
        side = BOTTOM if p.flipped else TOP
        if rows is not None and ref in rows and rows[ref].node is not None:
            pads = []
            for node, bp in zip(_pad_nodes(rows[ref].node), rows[ref].pads):
                q = geo._pad_from_node(node)
                pads.append((q, q.rotation, bp.net))
        else:
            g = ctx.geom.get(ref)
            if g is None:
                continue
            pads = [(q, q.rotation + p.rotation, netmap.get((ref, q.number),
                                                            ""))
                    for q in g.pads]
        for q, angle, net in pads:
            if q.w <= 0 or q.h <= 0:
                continue
            x, y = geo.transform(q.x, q.y, p.x, p.y, p.rotation, p.flipped)
            w, h = (q.h, q.w) if _quarter(angle) else (q.w, q.h)
            through = q.kind in ("thru_hole", "np_thru_hole")
            pside = side
            if not through:
                cu = [l for l in q.layers if l.endswith(".Cu")]
                if cu and all(l.startswith("B.") for l in cu):
                    pside = TOP if side == BOTTOM else BOTTOM
            out.append(PadShape(ref, q.number, x, y, w, h, through, pside,
                                net or netmap.get((ref, q.number), ""),
                                q.shape, q.drill))
    return out


def _pad_nodes(node) -> list:
    from bdgen import sexpr
    return list(sexpr.children(node, "pad"))


# --------------------------------------------------------------------------
# Raster
# --------------------------------------------------------------------------

class _Raster:
    """A boolean raster over the cell grid, ``k`` pixels per cell side."""

    def __init__(self, x0, y0, ncx, ncy, cell, k):
        self.x0, self.y0 = x0, y0
        self.ncx, self.ncy = ncx, ncy
        self.cell = cell
        self.k = k
        self.res = cell / k
        self.nx, self.ny = ncx * k, ncy * k

    def new(self) -> np.ndarray:
        return np.zeros((self.ny, self.nx), dtype=bool)

    def _span(self, a0, a1, origin, n):
        i0 = int(math.floor((a0 - origin) / self.res + 0.5))
        i1 = int(math.ceil((a1 - origin) / self.res - 0.5))
        return max(0, i0), min(n, i1 + 1)

    def rect(self, m, x0, y0, x1, y1):
        i0, i1 = self._span(x0, x1, self.x0, self.nx)
        j0, j1 = self._span(y0, y1, self.y0, self.ny)
        if i0 < i1 and j0 < j1:
            m[j0:j1, i0:i1] = True

    def disc(self, m, x, y, r):
        i0, i1 = self._span(x - r, x + r, self.x0, self.nx)
        j0, j1 = self._span(y - r, y + r, self.y0, self.ny)
        if i0 >= i1 or j0 >= j1:
            return
        xs = self.x0 + (np.arange(i0, i1) + 0.5) * self.res - x
        ys = self.y0 + (np.arange(j0, j1) + 0.5) * self.res - y
        m[j0:j1, i0:i1] |= (ys[:, None] ** 2 + xs[None, :] ** 2) <= r * r

    def pad(self, m, pd: PadShape, grow: float):
        if pd.shape == "circle" or (pd.shape == "oval"
                                    and abs(pd.w - pd.h) < 1e-6):
            self.disc(m, pd.x, pd.y, 0.5 * max(pd.w, pd.h) + grow)
        else:
            self.rect(m, pd.x - 0.5 * pd.w - grow, pd.y - 0.5 * pd.h - grow,
                      pd.x + 0.5 * pd.w + grow, pd.y + 0.5 * pd.h + grow)

    def segment(self, m, x0, y0, x1, y1, r):
        """A track of half-width ``r`` (already grown), as discs along it."""
        n = max(1, int(math.ceil(math.hypot(x1 - x0, y1 - y0)
                                 / max(self.res, 0.5 * r))))
        for t in range(n + 1):
            f = t / n
            self.disc(m, x0 + f * (x1 - x0), y0 + f * (y1 - y0), r)

    def polygon(self, m, pts, grow: float = 0.0):
        """Even-odd scanline fill of ``pts``; ``grow`` adds a box margin."""
        if len(pts) < 3:
            return
        ys = self.y0 + (np.arange(self.ny) + 0.5) * self.res
        px = np.array([p[0] for p in pts])
        py = np.array([p[1] for p in pts])
        qx, qy = np.roll(px, -1), np.roll(py, -1)
        j0 = max(0, int((py.min() - grow - self.y0) / self.res))
        j1 = min(self.ny, int((py.max() + grow - self.y0) / self.res) + 1)
        for j in range(j0, j1):
            y = ys[j]
            hit = ((py <= y) & (qy > y)) | ((qy <= y) & (py > y))
            if not hit.any():
                continue
            xs = np.sort(px[hit] + (y - py[hit]) * (qx[hit] - px[hit])
                         / (qy[hit] - py[hit]))
            for a, b in zip(xs[0::2], xs[1::2]):
                i0, i1 = self._span(a - grow, b + grow, self.x0, self.nx)
                if i0 < i1:
                    m[j, i0:i1] = True

    def cell_sum(self, m) -> np.ndarray:
        k = self.k
        return m.reshape(self.ncy, k, self.ncx, k).sum(axis=(1, 3))


def _run_tracks(rows: np.ndarray, pitch_px: float) -> np.ndarray:
    """Per row of a boolean 2-D array: tracks its runs of True carry.

    A run of ``L`` legal centreline pixels carries ``floor(L / pitch) + 1``
    tracks: one where it is just wide enough, one more per pitch after.
    """
    r, n = rows.shape
    pad = np.zeros((r, n + 2), dtype=np.int8)
    pad[:, 1:-1] = rows
    d = np.diff(pad, axis=1)
    sr, sc = np.nonzero(d == 1)
    _er, ec = np.nonzero(d == -1)
    out = np.zeros(r)
    if len(sr):
        tracks = np.floor((ec - sc - 1) / pitch_px + 1e-9) + 1.0
        np.add.at(out, sr, tracks)
    return out


def _cut_capacity(legal: np.ndarray, ras: _Raster, pitch: float) -> tuple:
    """Tracks per cell that cross it horizontally and vertically.

    Horizontal tracks cross vertical cut lines: along each pixel column of a
    cell, count the tracks its legal runs carry, then average the cell's
    columns. Vertical likewise on rows.
    """
    k, ncx, ncy = ras.k, ras.ncx, ras.ncy
    pp = pitch / ras.res
    # columns within each cell row block: (ncy, k, nx) -> (ncy, nx, k)
    cols = legal.reshape(ncy, k, ras.nx).transpose(0, 2, 1).reshape(-1, k)
    h = _run_tracks(cols, pp).reshape(ncy, ncx, k).mean(axis=2)
    rows = legal.reshape(ras.ny, ncx, k).transpose(1, 0, 2)
    rows = rows.reshape(ncx, ncy, k, k).transpose(1, 0, 2, 3).reshape(-1, k)
    v = _run_tracks(rows, pp).reshape(ncy, ncx, k).mean(axis=2)
    return h, v


# --------------------------------------------------------------------------
# BGA escape
# --------------------------------------------------------------------------

def _side_of(f, i, j) -> str:
    d = {"left": i, "right": f.ni - 1 - i, "top": j, "bottom": f.nj - 1 - j}
    return min(("left", "right", "top", "bottom"), key=lambda s: (d[s], s))


def bga_escape(ctx, layout, rules: Rules, pads=None, plane_nets=(),
               pair_mate=None, max_pitch_mm: float = 1.27,
               min_balls: int = 36) -> list:
    """Escape capacity of every ball grid, per side and ring.

    Returns one dict per field (see the module docstring for the model).
    ``pair_mate`` maps a pair half to its partner.
    """
    from bdgen.layout import fanout as F
    opts = F.FanoutOptions(max_pitch_mm=max_pitch_mm, min_balls=min_balls)
    fields, notes = F.detect_ball_fields(ctx, layout, _GridRules(rules), opts)
    pads = pads if pads is not None else pads_of(ctx, layout)
    net_of = {(p.ref, p.pin): p.net for p in pads}
    routed = set(getattr(ctx, "routable_nets", ()))
    plane = set(plane_nets) | set(getattr(ctx, "plane_nets", ()))
    mate = pair_mate or {}
    out = []
    for f in fields:
        p = layout.placements[f.ref]
        mount = rules.bottom if p.flipped else rules.top
        sig = list(rules.signal_layers)
        order = ([mount] if mount in sig else []) + [l for l in sig
                                                     if l != mount]
        n_outer = rules.channel_tracks(f.pitch, f.ball_radius
                                       + rules.clearance_mm)
        n_inner = rules.channel_tracks(f.pitch, rules.via_keep)
        reach_inner = f.dogbone_ok or rules.via_in_pad
        sides = {}
        nets_here = {}
        for (i, j), (pin, bx, by) in f.balls.items():
            net = net_of.get((f.ref, pin), "")
            side = _side_of(f, i, j)
            ring = f.ring(i, j)
            s = sides.setdefault(side, {})
            r = s.setdefault(ring, {"signals": 0, "plane": 0, "nc": 0,
                                    "pair_halves": 0, "xs": [], "ys": [],
                                    "pins": []})
            r["xs"].append(bx)
            r["ys"].append(by)
            if not net:
                r["nc"] += 1
            elif net in plane:
                r["plane"] += 1
            elif net in routed:
                r["signals"] += 1
                r["pins"].append(pin)
                nets_here[net] = (side, ring)
                if net in mate:
                    r["pair_halves"] += 1
            else:
                r["nc"] += 1
        # a pair split across sides or rings still counts as a pair where
        # its first half is; that is what a designer would swap anyway
        rep = {"ref": f.ref, "pitch_mm": round(f.pitch, 3),
               "balls": len(f.balls), "grid": [f.ni, f.nj],
               "rings": max(f.ring(i, j) for i, j in f.balls),
               "mount_layer": mount, "dogbone": f.dogbone_ok,
               "dogbone_reason": f.reason, "via_in_pad": rules.via_in_pad,
               "tracks_per_channel": {"outer": n_outer, "inner": n_inner},
               "layers_available": len(order), "sides": []}
        worst = 0
        for side in ("left", "right", "top", "bottom"):
            if side not in sides:
                continue
            length = f.nj if side in ("left", "right") else f.ni
            rings = sorted(sides[side])
            remaining = {k: sides[side][k]["signals"] for k in rings}
            pairs_left = {k: sides[side][k]["pair_halves"] // 2
                          for k in rings}
            used = {k: {} for k in rings}
            split = 0
            layers_used = 0
            for li, layer in enumerate(order):
                n = n_outer if li == 0 and layer == mount else n_inner
                if li > 0 or layer != mount:
                    if not reach_inner:
                        continue
                live = [k for k in rings if remaining[k] > 0]
                if not live:
                    break
                r0 = live[0]
                took = remaining[r0]
                used[r0][layer] = took
                remaining[r0] = 0
                pairs_left[r0] = 0
                budget = {b: max(0, length - 2 * (b - 1) - 1) * n
                          for b in rings if b >= r0}
                for k in rings:
                    if k <= r0 or remaining[k] <= 0:
                        continue
                    room = min(budget[b] for b in rings if r0 <= b < k)
                    t = min(remaining[k], room)
                    if t <= 0:
                        break
                    if n < 2:
                        split += min(pairs_left[k], t // 2)
                    pairs_left[k] = max(0, pairs_left[k] - t // 2)
                    for b in rings:
                        if r0 <= b < k:
                            budget[b] -= t
                    remaining[k] -= t
                    used[k][layer] = t
                    took += t
                layers_used = li + 1
            left = sum(remaining.values())
            need = layers_used if not left else None
            rows = []
            for k in rings:
                r = sides[side][k]
                rows.append({
                    "ring": k, "signals": r["signals"],
                    "pairs": r["pair_halves"] // 2, "plane": r["plane"],
                    "layers": used[k], "unescaped": remaining[k],
                    "xy": [round(sum(r["xs"]) / len(r["xs"]), 3),
                           round(sum(r["ys"]) / len(r["ys"]), 3)]})
            sig_total = sum(r["signals"] for r in rows)
            if left:
                # how many more layers of the inner kind would take the rest:
                # each carries about one ring plus its channels
                per = max(1, (length - 1) * max(n_inner, 0) + length)
                extra = int(math.ceil(left / per)) if reach_inner else None
            else:
                extra = 0
            srep = {"side": side, "signals": sig_total,
                    "pairs": sum(r["pairs"] for r in rows),
                    "layers_needed": need, "unescaped": left,
                    "extra_layers": extra, "pairs_split": split,
                    "over_capacity": bool(left), "rings": rows}
            rep["sides"].append(srep)
            worst = max(worst, need if need is not None
                        else len(order) + (extra or 99))
        rep["layers_needed"] = worst
        rep["over_capacity"] = any(s["over_capacity"] for s in rep["sides"])
        rep["inner_escapes"] = sum(
            cnt for s in rep["sides"] for r in s["rings"]
            for layer, cnt in r["layers"].items() if layer != mount)
        out.append(rep)
    return out


# --------------------------------------------------------------------------
# The estimate
# --------------------------------------------------------------------------

def _mst_edges(pts: list) -> list:
    """Prim's minimum spanning tree over Manhattan distance."""
    n = len(pts)
    if n < 2:
        return []
    inside = [False] * n
    best = [math.inf] * n
    link = [-1] * n
    best[0] = 0.0
    edges = []
    for _ in range(n):
        u = min((i for i in range(n) if not inside[i]), key=lambda i: best[i])
        inside[u] = True
        if link[u] >= 0:
            edges.append((link[u], u))
        ux, uy = pts[u]
        for v in range(n):
            if not inside[v]:
                d = abs(pts[v][0] - ux) + abs(pts[v][1] - uy)
                if d < best[v]:
                    best[v] = d
                    link[v] = u
    return edges


def _overlap(a0, a1, origin, cell, n) -> tuple:
    """Cells ``[c0, c1)`` that ``[a0, a1]`` touches and the overlap of each."""
    c0 = max(0, int(math.floor((a0 - origin) / cell)))
    c1 = min(n, int(math.floor((a1 - origin) / cell)) + 1)
    if c0 >= c1:
        return c0, c0, np.zeros(0)
    edges = origin + np.arange(c0, c1 + 1) * cell
    ov = np.minimum(edges[1:], a1) - np.maximum(edges[:-1], a0)
    return c0, c1, np.clip(ov, 0.0, None)


def pair_mates(ctx) -> dict:
    """``{net: partner}`` for differential pairs among the routed nets."""
    nets = list(getattr(ctx, "routable_nets", ()))
    design = getattr(ctx, "design", None)
    if design is not None:
        from bdgen.layout import pairs as PM
        inv = PM.inventory(design, nets)
    else:
        have = set(nets)
        inv = {}
        for a in sorted(have):
            for sp, sn in (("_P", "_N"), ("+", "-"), ("_DP", "_DM")):
                if a.endswith(sp) and a[:-len(sp)] + sn in have:
                    inv[a[:-len(sp)]] = (a, a[:-len(sp)] + sn)
    out = {}
    for p, n in inv.values():
        out[p] = n
        out[n] = p
    return out


@dataclass
class Report:
    """The estimate: per-cell maps, hot regions, BGA escape, scalars."""
    cell_mm: float
    x0: float
    y0: float
    ncx: int
    ncy: int
    demand_h: np.ndarray
    demand_v: np.ndarray
    supply_h: np.ndarray
    supply_v: np.ndarray
    vias_needed: np.ndarray
    via_sites: np.ndarray
    bga: list = field(default_factory=list)
    rules: Rules = None
    thresholds: dict = field(default_factory=dict)
    #: board -> KiCad page offset, when the placement came from a board file
    origin: tuple = None
    nets_by_cell: dict = field(default_factory=dict)
    refs_by_cell: dict = field(default_factory=dict)
    notes: list = field(default_factory=list)
    seconds: float = 0.0
    #: pads per cell: the naive "dense is hard" baseline the estimate is
    #: scored against in compare_opens
    pad_count: np.ndarray = None

    # -- maps -------------------------------------------------------------
    @property
    def congestion(self) -> np.ndarray:
        """Worse of the two directions' demand/supply per cell."""
        with np.errstate(divide="ignore", invalid="ignore"):
            h = np.where(self.supply_h > 1e-9, self.demand_h / self.supply_h,
                         np.where(self.demand_h > 0, np.inf, 0.0))
            v = np.where(self.supply_v > 1e-9, self.demand_v / self.supply_v,
                         np.where(self.demand_v > 0, np.inf, 0.0))
        return np.maximum(h, v)

    @property
    def via_ratio(self) -> np.ndarray:
        with np.errstate(divide="ignore", invalid="ignore"):
            return np.where(self.via_sites > 1e-9,
                            self.vias_needed / self.via_sites,
                            np.where(self.vias_needed > 0.5, np.inf, 0.0))

    def overflow_mm(self) -> float:
        return float(np.clip(self.demand_h - self.supply_h, 0, None).sum()
                     + np.clip(self.demand_v - self.supply_v, 0, None).sum())

    def via_overflow(self) -> float:
        t = self.thresholds.get("via_ratio", DEFAULT_THRESHOLDS["via_ratio"])
        return float(np.clip(self.vias_needed - t * self.via_sites, 0,
                             None).sum())

    def cost(self) -> float:
        """One scalar for a placer: lower is better, 0 means nothing over.

        Congestion overflow as a share of demand, plus via overflow as a
        share of vias needed, plus for every ball grid the signal balls left
        unescaped as a share of its signal balls.  Each term is scale free.
        """
        dem = float(self.demand_h.sum() + self.demand_v.sum()) or 1.0
        need = float(self.vias_needed.sum()) or 1.0
        bga = 0.0
        for b in self.bga:
            sig = sum(s["signals"] for s in b["sides"]) or 1
            bga += sum(s["unescaped"] for s in b["sides"]) / sig
        return self.overflow_mm() / dem + self.via_overflow() / need + bga

    # -- regions ----------------------------------------------------------
    def _xy(self, cx, cy) -> tuple:
        return (self.x0 + (cx + 0.5) * self.cell_mm,
                self.y0 + (cy + 0.5) * self.cell_mm)

    def regions(self, values: np.ndarray, threshold: float,
                min_cells: int = 1) -> list:
        """Connected groups of cells over ``threshold`` (4-neighbour)."""
        hot = values > threshold
        seen = np.zeros_like(hot)
        out = []
        for cy in range(self.ncy):
            for cx in range(self.ncx):
                if not hot[cy, cx] or seen[cy, cx]:
                    continue
                stack = [(cy, cx)]
                seen[cy, cx] = True
                cells = []
                while stack:
                    a, b = stack.pop()
                    cells.append((a, b))
                    for da, db in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                        na, nb = a + da, b + db
                        if (0 <= na < self.ncy and 0 <= nb < self.ncx
                                and hot[na, nb] and not seen[na, nb]):
                            seen[na, nb] = True
                            stack.append((na, nb))
                if len(cells) >= min_cells:
                    out.append(cells)
        return out

    def _region_dict(self, cells, values, kind) -> dict:
        ys = [c[0] for c in cells]
        xs = [c[1] for c in cells]
        bx0 = self.x0 + min(xs) * self.cell_mm
        by0 = self.y0 + min(ys) * self.cell_mm
        bx1 = self.x0 + (max(xs) + 1) * self.cell_mm
        by1 = self.y0 + (max(ys) + 1) * self.cell_mm
        peak_cell = max(cells, key=lambda c: values[c])
        d = {"kind": kind, "cells": len(cells),
             "bbox": [round(bx0, 2), round(by0, 2), round(bx1, 2),
                      round(by1, 2)],
             "peak": _num(values[peak_cell]),
             "peak_xy": [round(v, 2) for v in self._xy(peak_cell[1],
                                                       peak_cell[0])]}
        if self.origin is not None:
            ox, oy = self.origin
            d["bbox_kicad"] = [round(bx0 + ox, 2), round(by0 + oy, 2),
                               round(bx1 + ox, 2), round(by1 + oy, 2)]
            d["peak_xy_kicad"] = [round(d["peak_xy"][0] + ox, 2),
                                  round(d["peak_xy"][1] + oy, 2)]
        refs = set()
        for c in cells:
            refs.update(self.refs_by_cell.get(c, ()))
        d["refs"] = sorted(refs)[:20]
        if kind == "congestion":
            over = 0.0
            for c in cells:
                over += max(0.0, self.demand_h[c] - self.supply_h[c])
                over += max(0.0, self.demand_v[c] - self.supply_v[c])
            d["overflow_mm"] = round(over, 1)
            tally = {}
            for c in cells:
                for net, mm in self.nets_by_cell.get(c, {}).items():
                    tally[net] = tally.get(net, 0.0) + mm
            d["nets"] = [n for n, _ in sorted(tally.items(),
                                              key=lambda kv: -kv[1])[:10]]
        else:
            d["vias_needed"] = round(float(sum(self.vias_needed[c]
                                               for c in cells)), 1)
            d["via_sites"] = round(float(sum(self.via_sites[c]
                                             for c in cells)), 1)
        return d

    def hot_regions(self) -> dict:
        t = dict(DEFAULT_THRESHOLDS)
        t.update(self.thresholds or {})
        mc = int(t.get("min_cells", 1))
        cong = self.congestion
        via = self.via_ratio
        c = [self._region_dict(cells, cong, "congestion")
             for cells in self.regions(cong, t["congestion_ratio"], mc)]
        c = [d for d in c if d["overflow_mm"] >= t["min_overflow_mm"]]
        v = [self._region_dict(cells, via, "vias")
             for cells in self.regions(via, t["via_ratio"], mc)]
        v = [d for d in v if d["vias_needed"] - t["via_ratio"]
             * d["via_sites"] >= t["min_via_excess"]]
        c.sort(key=lambda d: -d.get("overflow_mm", 0))
        v.sort(key=lambda d: -(d["vias_needed"] - d["via_sites"]
                               * t["via_ratio"]))
        return {"congestion": c, "vias": v}

    # -- output -----------------------------------------------------------
    def findings(self) -> list:
        """``(kind, message, data)`` for every region or field over its
        threshold -- what a rule or a gate reports."""
        t = dict(DEFAULT_THRESHOLDS)
        t.update(self.thresholds or {})
        out = []
        hot = self.hot_regions()
        for d in hot["congestion"]:
            out.append(("congestion",
                        "routing demand %s at (%.1f, %.1f), "
                        "%d cell(s), %.0f mm over; parts %s"
                        % ("%.2fx the channel" % d["peak"] if d["peak"] < 1e8
                           else "with no channel left", d["peak_xy"][0],
                           d["peak_xy"][1],
                           d["cells"], d["overflow_mm"],
                           ", ".join(d["refs"][:6]) or "none"), d))
        for d in hot["vias"]:
            out.append(("vias",
                        "%.0f via(s) needed against %.0f site(s) at "
                        "(%.1f, %.1f), %d cell(s); parts %s"
                        % (d["vias_needed"], d["via_sites"], d["peak_xy"][0],
                           d["peak_xy"][1], d["cells"],
                           ", ".join(d["refs"][:6]) or "none"), d))
        if t.get("bga", True):
            for b in self.bga:
                for s in b["sides"]:
                    if s.get("band_short"):
                        bd = s["band"]
                        out.append(("bga",
                                    "%s %s side: %d ball(s) escape on %s but "
                                    "only %d track(s) fit across the edge "
                                    "band (parts, pours or fixed copper "
                                    "crowd it)"
                                    % (b["ref"], s["side"], bd["needed"],
                                       bd["layer"], bd["tracks"]),
                                    {"ref": b["ref"], "side": s["side"],
                                     "band": bd,
                                     "xy": s["rings"][0]["xy"]}))
                    if not s["over_capacity"] and not s["pairs_split"]:
                        continue
                    bad = [r for r in s["rings"] if r["unescaped"]]
                    if s["over_capacity"]:
                        msg = ("%s %s side: %d of %d signal balls cannot "
                               "escape on %d signal layer(s) (rings %s)%s"
                               % (b["ref"], s["side"], s["unescaped"],
                                  s["signals"], b["layers_available"],
                                  ",".join(str(r["ring"]) for r in bad),
                                  "; about %d more inner layer(s)"
                                  % s["extra_layers"]
                                  if s["extra_layers"] else
                                  "; no via reaches the inner layers"
                                  if s["extra_layers"] is None else ""))
                    else:
                        msg = ("%s %s side: %d pair(s) must split across "
                               "two channels (one track per channel)"
                               % (b["ref"], s["side"], s["pairs_split"]))
                    out.append(("bga", msg, {"ref": b["ref"],
                                             "side": s["side"],
                                             "unescaped": s["unescaped"],
                                             "xy": (bad[0]["xy"] if bad
                                                    else s["rings"][0]["xy"]),
                                             "pairs_split":
                                                 s["pairs_split"]}))
        return out

    def summary(self) -> dict:
        cong = self.congestion
        finite = cong[np.isfinite(cong)]
        hot = self.hot_regions()
        return {
            "cells": [self.ncx, self.ncy], "cell_mm": self.cell_mm,
            "demand_mm": round(float(self.demand_h.sum()
                                     + self.demand_v.sum()), 1),
            "supply_mm": round(float(self.supply_h.sum()
                                     + self.supply_v.sum()), 1),
            "overflow_mm": round(self.overflow_mm(), 1),
            "congestion_peak": _num(finite.max() if finite.size else 0.0),
            "vias_needed": round(float(self.vias_needed.sum()), 1),
            "via_sites": round(float(self.via_sites.sum()), 1),
            "via_overflow": round(self.via_overflow(), 1),
            "congestion_regions": len(hot["congestion"]),
            "via_regions": len(hot["vias"]),
            "bga_over_capacity": [b["ref"] for b in self.bga
                                  if b["over_capacity"]],
            "cost": round(self.cost(), 4),
            "seconds": round(self.seconds, 2),
        }

    def to_dict(self, maps: bool = False) -> dict:
        d = {"summary": self.summary(),
             "rules": self.rules.as_dict() if self.rules else {},
             "thresholds": dict(DEFAULT_THRESHOLDS) | dict(self.thresholds),
             "grid": {"x0": self.x0, "y0": self.y0, "cell_mm": self.cell_mm,
                      "nx": self.ncx, "ny": self.ncy,
                      "frame": "board (outline top-left at 0,0)",
                      "kicad_offset": list(self.origin) if self.origin
                      else None},
             "bga": self.bga, "hot": self.hot_regions(),
             "findings": [m for _k, m, _d in self.findings()],
             "notes": self.notes}
        if maps:
            d["maps"] = {
                "congestion": _grid_list(self.congestion),
                "vias_needed": _grid_list(self.vias_needed),
                "via_sites": _grid_list(self.via_sites)}
        return d

    def to_json(self, maps: bool = False) -> str:
        return json.dumps(self.to_dict(maps), indent=1)

    def text(self) -> str:
        s = self.summary()
        rows = ["routability: congestion peak %.2f, overflow %.0f mm in %d "
                "region(s); vias %.0f needed / %.0f sites, %d region(s) over; "
                "BGA over capacity: %s; cost %.3f (%.1f s)"
                % (s["congestion_peak"], s["overflow_mm"],
                   s["congestion_regions"], s["vias_needed"], s["via_sites"],
                   s["via_regions"], ", ".join(s["bga_over_capacity"])
                   or "none", s["cost"], s["seconds"])]
        for b in self.bga:
            rows.append("  %s: %.2f mm pitch, %d rings, %d/%d tracks per "
                        "channel (outer/inner), dogbone %s; needs %s of %d "
                        "signal layers"
                        % (b["ref"], b["pitch_mm"], b["rings"],
                           b["tracks_per_channel"]["outer"],
                           b["tracks_per_channel"]["inner"],
                           "yes" if b["dogbone"] else "no",
                           b["layers_needed"], b["layers_available"]))
        for _k, m, _d in self.findings():
            rows.append("  WARN " + m)
        return "\n".join(rows)

    def png(self, path: str, title: str = "") -> bool:
        """Heat maps (congestion, via ratio) with BGA findings; False if
        matplotlib is not installed."""
        try:
            import matplotlib
            matplotlib.use("Agg")
            import matplotlib.pyplot as plt
        except Exception:
            return False
        ext = [self.x0, self.x0 + self.ncx * self.cell_mm,
               self.y0 + self.ncy * self.cell_mm, self.y0]
        fig, axes = plt.subplots(1, 2, figsize=(12, 5.6))
        for ax, data, name, t in (
                (axes[0], self.congestion, "congestion (demand / supply)",
                 self.thresholds.get("congestion_ratio", 1.0)),
                (axes[1], self.via_ratio, "vias needed / via sites",
                 self.thresholds.get("via_ratio", 0.5))):
            show = np.where(np.isfinite(data), data, np.nan)
            vmax = max(2.0 * t, float(np.nanmax(show)) if np.isfinite(
                np.nanmax(show)) else 2.0 * t)
            im = ax.imshow(show, extent=ext, cmap="magma", vmin=0,
                           vmax=min(vmax, 4.0 * t), interpolation="nearest")
            inf = ~np.isfinite(data)
            if inf.any():
                ys, xs = np.nonzero(inf)
                ax.scatter(self.x0 + (xs + 0.5) * self.cell_mm,
                           self.y0 + (ys + 0.5) * self.cell_mm, marker="x",
                           s=12, c="cyan", label="no supply")
            gx = self.x0 + (np.arange(self.ncx) + 0.5) * self.cell_mm
            gy = self.y0 + (np.arange(self.ncy) + 0.5) * self.cell_mm
            if (np.where(np.isfinite(data), data, 99.0) > t).any():
                ax.contour(gx, gy, np.where(np.isfinite(data), data, 99.0),
                           levels=[t], colors="white", linewidths=0.8)
            ax.set_title("%s, threshold %.2f" % (name, t), fontsize=10)
            ax.set_xlabel("x mm (board)")
            ax.set_ylabel("y mm (board)")
            fig.colorbar(im, ax=ax, shrink=0.8)
        for b in self.bga:
            for s in b["sides"]:
                for r in s["rings"]:
                    if r["unescaped"]:
                        axes[0].plot(*r["xy"], "o", mfc="none", mec="lime",
                                     ms=6)
        fig.suptitle(title or "routability estimate", fontsize=11)
        fig.tight_layout()
        fig.savefig(path, dpi=110)
        plt.close(fig)
        return True


def _num(v) -> float:
    v = float(v)
    return round(v, 3) if math.isfinite(v) else 1e9


def _grid_list(a) -> list:
    return [[_num(v) for v in row] for row in np.asarray(a)]


def estimate(ctx, layout, rules: Rules = None, *, cell_mm: float = 2.5,
             resolution_mm: float = 0.05, fixed: Fixed = None,
             thresholds: dict = None, origin: tuple = None,
             bga: bool = True, corridors=None) -> Report:
    """Estimate routability of ``layout`` (see the module docstring).

    ``fixed`` is copper the router may not move (from :func:`load_board`);
    ``origin`` the board-to-KiCad offset reported beside board coordinates.
    ``corridors`` are reserved bus corridors (:func:`corridor_reservations`):
    in the cells a corridor covers, its tracks are taken out of supply along
    its axis, and the demand of its own nets there is taken out of demand
    (the reservation carries them), so what is left is what the nets that
    cross the bus can use.
    """
    import time
    t0 = time.time()
    rules = rules or Rules()
    fixed = fixed or Fixed()
    u = layout.board.usable
    cell = float(cell_mm)
    notes = []
    if u.w * u.h / resolution_mm ** 2 > MAX_PIXELS:
        coarse = math.sqrt(u.w * u.h / MAX_PIXELS)
        notes.append("raster coarsened from %.3f to %.3f mm to stay under "
                     "%d pixels a layer" % (resolution_mm, coarse,
                                            MAX_PIXELS))
        resolution_mm = coarse
    k = max(4, int(round(cell / resolution_mm)))
    ncx = max(1, int(math.ceil(u.w / cell)))
    ncy = max(1, int(math.ceil(u.h / cell)))
    ras = _Raster(u.x0, u.y0, ncx, ncy, cell, k)

    pads = pads_of(ctx, layout)
    plane = set(getattr(ctx, "plane_nets", ()))
    routed = set(getattr(ctx, "routable_nets", ())) - plane
    sig = [l for l in rules.signal_layers if l not in fixed.planes]
    if fixed.planes & set(rules.signal_layers):
        notes.append("not routing layers (a zone covers most of the board): "
                     + ", ".join(sorted(fixed.planes
                                        & set(rules.signal_layers))))
    if not sig:
        raise ValueError("no signal layers to route on")

    # -- outside the usable area: nothing --------------------------------
    outside = ras.new()
    xs = ras.x0 + (np.arange(ras.nx) + 0.5) * ras.res
    ys = ras.y0 + (np.arange(ras.ny) + 0.5) * ras.res
    outside[:, xs > u.x1] = True
    outside[ys > u.y1, :] = True

    # -- obstacles per signal layer (trace keep-out) ----------------------
    tk = rules.trace_keep
    block = {l: outside.copy() for l in sig}
    vblock = outside.copy()        # via centres: union over all layers
    vgrow = 0.5 * rules.via_pad_mm + rules.clearance_mm
    for pd in pads:
        if pd.through:
            for l in sig:
                ras.pad(block[l], pd, tk)
            ras.pad(vblock, pd, vgrow)
            if pd.drill > 0:
                ras.disc(vblock, pd.x, pd.y, 0.5 * pd.drill
                         + rules.hole_to_hole_mm + 0.5 * rules.via_drill_mm)
        else:
            layer = rules.top if pd.side == TOP else rules.bottom
            if layer in block:
                ras.pad(block[layer], pd, tk)
            ras.pad(vblock, pd, vgrow)
    for layer, net, pts in fixed.zones:
        if layer in block:
            ras.polygon(block[layer], pts, tk)
    for layer, net, x0, y0, x1, y1, w in fixed.tracks:
        if layer in block:
            ras.segment(block[layer], x0, y0, x1, y1, 0.5 * w + tk)
        ras.segment(vblock, x0, y0, x1, y1, 0.5 * w + vgrow)
    for net, x, y, size, drill in fixed.vias:
        for l in sig:
            ras.disc(block[l], x, y, 0.5 * size + tk)
        ras.disc(vblock, x, y, max(0.5 * size + rules.via_pad_mm * 0.5
                                   + rules.clearance_mm,
                                   0.5 * drill + rules.hole_to_hole_mm
                                   + 0.5 * rules.via_drill_mm))

    # -- BGA escape --------------------------------------------------------
    mates = pair_mates(ctx)
    bga_rep = []
    field_mask = ras.new()
    field_sites = np.zeros((ncy, ncx))
    inner_pins = set()
    #: vias drawn into the raster where they will stand (ball fields)
    explicit = np.zeros((ncy, ncx))
    if bga:
        from bdgen.layout import fanout as F
        opts = F.FanoutOptions(max_pitch_mm=1.27, min_balls=36)
        fields, fnotes = F.detect_ball_fields(ctx, layout, _GridRules(rules),
                                              opts)
        notes += [n for n in fnotes if "skipped" in n]
        bga_rep = bga_escape(ctx, layout, rules, pads, plane, mates)
        by_ref = {b["ref"]: b for b in bga_rep}
        net_of = {(p.ref, p.pin): p.net for p in pads}
        for f in fields:
            rep = by_ref.get(f.ref)
            # the field's box, half a pitch outside the outer balls
            fx0 = f.x0 - 0.5 * f.pitch
            fy0 = f.y0 - 0.5 * f.pitch
            fx1 = f.x0 + (f.ni - 0.5) * f.pitch
            fy1 = f.y0 + (f.nj - 0.5) * f.pitch
            ras.rect(field_mask, fx0, fy0, fx1, fy1)
            sites = []
            if f.dogbone_ok:
                for si in range(f.ni - 1):
                    for sj in range(f.nj - 1):
                        sites.append(f.site_xy(si + 0.5, sj + 0.5))
            if rules.via_in_pad:
                sites += [(bx, by) for _pin, bx, by in f.balls.values()]
            for sx, sy in sites:
                cx = int((sx - u.x0) // cell)
                cy = int((sy - u.y0) // cell)
                if 0 <= cx < ncx and 0 <= cy < ncy:
                    field_sites[cy, cx] += 1
            # which signal balls go to an inner layer: per side and ring,
            # the outer-layer share first, the rest inner, in pin order
            if rep is None:
                continue
            mount = rep["mount_layer"]
            side_ring = {}
            for (i, j), (pin, _bx, _by) in f.balls.items():
                side_ring.setdefault((_side_of(f, i, j), f.ring(i, j)),
                                     []).append(pin)
            for s in rep["sides"]:
                for r in s["rings"]:
                    pins = [pn for pn in sorted(side_ring.get(
                        (s["side"], r["ring"]), ()))
                        if net_of.get((f.ref, pn), "") in routed]
                    on_outer = r["layers"].get(mount, 0)
                    inner_pins.update((f.ref, pn) for pn in pins[on_outer:])
            # The field's vias are known, so they go into the raster where
            # they will stand instead of being charged as an average: the
            # outward diagonal gap site of each ball (dogbone), or the ball
            # itself (via-in-pad), for every inner escape and plane ball.
            fcx = f.x0 + 0.5 * (f.ni - 1) * f.pitch
            fcy = f.y0 + 0.5 * (f.nj - 1) * f.pitch
            for (i, j), (pin, bx, by) in f.balls.items():
                net = net_of.get((f.ref, pin), "")
                if not ((f.ref, pin) in inner_pins or net in plane):
                    continue
                if f.dogbone_ok:
                    vx = bx + math.copysign(0.5 * f.pitch, bx - fcx)
                    vy = by + math.copysign(0.5 * f.pitch, by - fcy)
                elif rules.via_in_pad:
                    vx, vy = bx, by
                else:
                    continue
                for l in sig:
                    ras.disc(block[l], vx, vy, 0.5 * rules.via_pad_mm + tk)
                cx = int((bx - u.x0) // cell)
                cy = int((by - u.y0) // cell)
                if 0 <= cx < ncx and 0 <= cy < ncy:
                    explicit[cy, cx] += 1

    # -- via demand ---------------------------------------------------------
    need = np.zeros((ncy, ncx))

    def add_via(x, y, w=1.0):
        cx = int((x - u.x0) // cell)
        cy = int((y - u.y0) // cell)
        if 0 <= cx < ncx and 0 <= cy < ncy:
            need[cy, cx] += w

    pad_at = {(p.ref, p.pin): p for p in pads}
    for p in pads:
        if not p.through and p.net in plane:
            add_via(p.x, p.y)
        elif (p.ref, p.pin) in inner_pins:
            add_via(p.x, p.y)

    # -- reserved corridors: cell cover per corridor -----------------------
    res = []
    for cor in corridors or ():
        x0, y0, x1, y1 = cor["box"]
        c0, c1, ox = _overlap(x0, x1, u.x0, cell, ncx)
        r0, r1, oy = _overlap(y0, y1, u.y0, cell, ncy)
        cover = np.zeros((ncy, ncx))
        run = np.zeros((ncy, ncx))
        if c0 < c1 and r0 < r1:
            cover[r0:r1, c0:c1] = np.outer(oy / cell, ox / cell)
            # length of the corridor's own run inside each cell, along its
            # axis, wherever it covers the cell at all
            run[r0:r1, c0:c1] = (np.outer(np.ones(r1 - r0), ox)
                                 if cor["axis"] == "h"
                                 else np.outer(oy, np.ones(c1 - c0)))
        res.append((cor, cover, run))
    carried = {}
    for cor, cover, _run in res:
        for name in cor.get("nets", ()):
            carried[name] = np.maximum(carried.get(name, 0.0), cover)

    # -- routing demand (RUDY per MST edge) --------------------------------
    dem_h = np.zeros((ncy, ncx))
    dem_v = np.zeros((ncy, ncx))
    nets_by_cell = {}
    pitch = rules.pitch
    for name in sorted(routed):
        prefs = getattr(ctx, "net_pads", {}).get(name) or ()
        pts, ends = [], []
        for pd in prefs:
            q = pad_at.get((pd.ref, pd.pin))
            if q is None:
                pl = layout.placements.get(pd.ref)
                if pl is None:
                    continue
                x, y = ctx.pad_xy(pl, pd)
                pts.append((x, y))
                ends.append(None)
            else:
                pts.append((q.x, q.y))
                ends.append(q)
        for a, b in _mst_edges(pts):
            (xa, ya), (xb, yb) = pts[a], pts[b]
            dx, dy = abs(xb - xa), abs(yb - ya)
            if dx + dy > rules.short_mm:
                for e in (ends[a], ends[b]):
                    if (e is not None and not e.through
                            and (e.ref, e.pin) not in inner_pins
                            and not _in_field(e, bga_rep)):
                        add_via(e.x, e.y, rules.p_layer_change)
            w = max(dx, pitch)
            h = max(dy, pitch)
            bx0, bx1 = 0.5 * (xa + xb) - 0.5 * w, 0.5 * (xa + xb) + 0.5 * w
            by0, by1 = 0.5 * (ya + yb) - 0.5 * h, 0.5 * (ya + yb) + 0.5 * h
            c0, c1, ox = _overlap(bx0, bx1, u.x0, cell, ncx)
            r0, r1, oy = _overlap(by0, by1, u.y0, cell, ncy)
            if c0 >= c1 or r0 >= r1:
                continue
            frac = np.outer(oy / h, ox / w)
            if name in carried:
                frac = frac * (1.0 - carried[name][r0:r1, c0:c1])
            dem_h[r0:r1, c0:c1] += dx * frac
            dem_v[r0:r1, c0:c1] += dy * frac
            share = (dx + dy) * frac
            for (ry, rx) in zip(*np.nonzero(share > 0.05)):
                key = (r0 + ry, c0 + rx)
                dd = nets_by_cell.setdefault(key, {})
                dd[name] = dd.get(name, 0.0) + float(share[ry, rx])

    # -- BGA escape band: room on the mount layer just outside each side --
    if bga and bga_rep:
        _escape_bands(bga_rep, fields, block, ras, rules)

    # -- supply: tracks counted across each cell, per layer ---------------
    sup_h = np.zeros((ncy, ncx))
    sup_v = np.zeros((ncy, ncx))
    ps = rules.preferred_share
    for li, layer in enumerate(sig):
        legal = ~block[layer]
        th, tv = _cut_capacity(legal, ras, pitch)
        wh, wv = (ps, 1.0 - ps) if li % 2 == 0 else (1.0 - ps, ps)
        sup_h += th * cell * wh
        sup_v += tv * cell * wv
    # vias take channel on every layer: a via blocks a square of side
    # 2*via_keep + trace, i.e. that many / pitch tracks over that length
    side = 2.0 * rules.via_keep + rules.trace_mm
    via_cost = side * side / pitch * len(sig)
    rest = np.clip(need - explicit, 0.0, None)
    sup_h = np.clip(sup_h - 0.5 * rest * via_cost, 0.0, None)
    sup_v = np.clip(sup_v - 0.5 * rest * via_cost, 0.0, None)
    # a corridor's tracks belong to its bus: out of supply along its axis
    for cor, _cover, run in res:
        take = float(cor["tracks"]) * run
        if cor["axis"] == "h":
            sup_h = np.clip(sup_h - take, 0.0, None)
        else:
            sup_v = np.clip(sup_v - take, 0.0, None)

    # -- via sites ----------------------------------------------------------
    legal_v = ~(vblock | field_mask)
    area = ras.cell_sum(legal_v) * ras.res * ras.res
    sites = area / (rules.via_spacing ** 2) + field_sites

    # -- parts per cell, for naming regions -------------------------------
    refs_by_cell = {}
    for ref, p in layout.placements.items():
        b = ctx.keepout_box(p)
        c0, c1, _ = _overlap(b.x0, b.x1, u.x0, cell, ncx)
        r0, r1, _ = _overlap(b.y0, b.y1, u.y0, cell, ncy)
        for cy in range(r0, r1):
            for cx in range(c0, c1):
                refs_by_cell.setdefault((cy, cx), []).append(ref)

    pad_count = np.zeros((ncy, ncx))
    for p in pads:
        cx = int((p.x - u.x0) // cell)
        cy = int((p.y - u.y0) // cell)
        if 0 <= cx < ncx and 0 <= cy < ncy:
            pad_count[cy, cx] += 1
    th = dict(DEFAULT_THRESHOLDS)
    th.update(thresholds or {})
    rep = Report(cell, u.x0, u.y0, ncx, ncy, dem_h, dem_v, sup_h, sup_v,
                 need, sites, bga_rep, rules, th, origin, nets_by_cell,
                 refs_by_cell, notes)
    rep.pad_count = pad_count
    rep._raster = ras
    rep._legal_via = legal_v
    rep._block = block
    rep._pads = pads
    rep._field_sites = field_sites
    rep._inner_pins = inner_pins
    rep._plane = plane
    rep.seconds = time.time() - t0
    return rep


#: distances outside a ball field's edge (half a pitch past the outer balls)
#: at which the escape band is cut, mm; the narrowest cut counts
BAND_CUTS_MM = (0.3, 0.8, 1.5)


def _escape_bands(bga_rep, fields, block, ras, rules) -> None:
    """Tracks that fit across a cut just outside each side, on the layer
    the outer rings escape on, against the balls the model sends out there.

    The ring model looks inside the field only; a side whose outer rings
    have nowhere to go because parts, pours or locked copper crowd the edge
    is invisible to it. Writes ``band`` and ``band_short`` into each side.
    """
    by_ref = {f.ref: f for f in fields}
    pp = rules.pitch / ras.res
    for b in bga_rep:
        f = by_ref.get(b["ref"])
        mount = b["mount_layer"]
        if f is None or mount not in block:
            continue
        m = block[mount]
        h = 0.5 * f.pitch
        fx0, fx1 = f.x0 - h, f.x0 + (f.ni - 1) * f.pitch + h
        fy0, fy1 = f.y0 - h, f.y0 + (f.nj - 1) * f.pitch + h
        for srep in b["sides"]:
            side = srep["side"]
            demand = sum(r["layers"].get(mount, 0) for r in srep["rings"])
            caps = []
            for d in BAND_CUTS_MM:
                if side in ("left", "right"):
                    x = fx0 - d if side == "left" else fx1 + d
                    i = int((x - ras.x0) / ras.res)
                    j0 = int((fy0 - d - ras.y0) / ras.res)
                    j1 = int((fy1 + d - ras.y0) / ras.res) + 1
                    if not (0 <= i < ras.nx):
                        caps.append(0)
                        continue
                    line = ~m[max(0, j0):max(0, min(ras.ny, j1)), i]
                else:
                    y = fy0 - d if side == "top" else fy1 + d
                    j = int((y - ras.y0) / ras.res)
                    i0 = int((fx0 - d - ras.x0) / ras.res)
                    i1 = int((fx1 + d - ras.x0) / ras.res) + 1
                    if not (0 <= j < ras.ny):
                        caps.append(0)
                        continue
                    line = ~m[j, max(0, i0):max(0, min(ras.nx, i1))]
                caps.append(int(_run_tracks(line[None, :], pp)[0])
                            if line.size else 0)
            band = min(caps) if caps else 0
            srep["band"] = {"layer": mount, "tracks": band,
                            "needed": demand,
                            "cuts_mm": list(BAND_CUTS_MM)}
            srep["band_short"] = max(0, demand - band)


def _in_field(pad: PadShape, bga_rep) -> bool:
    """A ball of a grid the escape model already counts vias for."""
    return any(b["ref"] == pad.ref for b in bga_rep)


# --------------------------------------------------------------------------
# A placed board
# --------------------------------------------------------------------------

def _zone_rows(root, nets: dict) -> list:
    """``(layers, net, [(x, y)...], keepout)`` for each zone in a board."""
    from bdgen import sexpr
    out = []
    for node in root:
        if not isinstance(node, list) or sexpr.head(node) != "zone":
            continue
        net = str(sexpr.value(node, "net_name") or "")
        if not net:
            code = sexpr.value(node, "net")
            try:
                net = nets.get(int(float(code)), "")
            except (TypeError, ValueError):
                net = ""
        layers = []
        ly = sexpr.child(node, "layer")
        if ly is not None and len(ly) > 1:
            layers.append(str(ly[1]))
        lys = sexpr.child(node, "layers")
        if lys is not None:
            layers += [str(x) for x in lys[1:]]
        keepout = sexpr.child(node, "keepout") is not None
        poly = sexpr.child(node, "polygon")
        pts = []
        if poly is not None:
            ptsn = sexpr.child(poly, "pts") or []
            for xy in ptsn[1:]:
                if isinstance(xy, list) and sexpr.head(xy) == "xy":
                    pts.append((float(xy[1]), float(xy[2])))
        out.append((tuple(layers), net, pts, keepout))
    return out


def _layer_types(root) -> dict:
    """``{layer name: type}`` from a board's ``(layers ...)`` table."""
    from bdgen import sexpr
    out = {}
    for row in (sexpr.child(root, "layers") or [])[1:]:
        if isinstance(row, list) and len(row) > 2:
            out[str(row[1])] = str(row[2])
    return out


def _looks_like_ground(name: str) -> bool:
    from bdgen.layout.model import _looks_like_ground as g
    return bool(name) and g(name)


def _poly_area(pts) -> float:
    a = 0.0
    for (x0, y0), (x1, y1) in zip(pts, pts[1:] + pts[:1]):
        a += x0 * y1 - x1 * y0
    return abs(0.5 * a)


def _locked(node) -> bool:
    from bdgen import sexpr
    if any(str(t) == "locked" for t in node[1:] if not isinstance(t, list)):
        return True
    lk = sexpr.child(node, "locked")
    return lk is not None and (len(lk) < 2 or str(lk[1]) in ("yes", "true"))


def rules_from_project(pro_path: str) -> dict:
    """Escape geometry from a KiCad project's board design rules.

    The fabricator minimums (``min_track_width``, ``min_clearance``,
    ``min_via_diameter``, ``min_through_hole_diameter``,
    ``min_hole_clearance``, ``min_hole_to_hole``) are what a ball field is
    escaped at, so they are what the estimate uses. Empty if unreadable.
    """
    import os
    if not pro_path or not os.path.exists(pro_path):
        return {}
    try:
        with open(pro_path, encoding="utf-8") as fh:
            r = json.load(fh)["board"]["design_settings"]["rules"]
    except (OSError, ValueError, KeyError, TypeError):
        return {}
    out = {}
    for src, dst in (("min_track_width", "trace_mm"),
                     ("min_clearance", "clearance_mm"),
                     ("min_via_diameter", "via_pad_mm"),
                     ("min_through_hole_diameter", "via_drill_mm"),
                     ("min_hole_clearance", "hole_clearance_mm"),
                     ("min_hole_to_hole", "hole_to_hole_mm")):
        v = r.get(src)
        if isinstance(v, (int, float)) and v > 0:
            out[dst] = float(v)
    return out


def load_board(path: str, *, margin_mm: float = 0.5,
               include_tracks: bool = False, plane_cover: float = 0.6,
               signal_layers=None, rules: Rules = None) -> tuple:
    """``(ctx, layout, fixed, rules, origin)`` for a placed ``.kicad_pcb``.

    Routing layers come from the board: a layer the board's layer table
    types ``power`` is a plane; a board with no such types falls back to
    calling a layer one zone covers at least ``plane_cover`` of a plane.
    Pours on routing layers block routing, except ground floods, which
    refill around tracks; rule-area keep-outs always block.  Locked tracks
    and vias are fixed copper; with ``include_tracks`` every track and via
    is (the board as it stands, rather than the placement under it).
    Without ``rules`` the track and via geometry is read from the project
    file beside the board (:func:`rules_from_project`), else the defaults.
    """
    from bdgen import sexpr
    from bdgen.layout import benchmark as B
    bm = B.load_board(path, margin_mm=margin_mm)
    pcb, layout, ctx = bm.pcb, bm.layout, bm.ctx
    ox, oy = pcb.edge_box.x0, pcb.edge_box.y0
    usable = layout.board.usable
    fixed = Fixed()
    cu = list(pcb.copper_layers)
    types = _layer_types(pcb.root)
    zones = _zone_rows(pcb.root, pcb.nets)
    if any(types.get(l) in ("power", "mixed") for l in cu):
        # the board says which layers are planes; believe it
        fixed.planes = {l for l in cu if types.get(l) == "power"}
    else:
        for layers, net, pts, keepout in zones:
            bpts = [(x - ox, y - oy) for x, y in pts]
            for layer in layers:
                if (layer in cu and layer not in (cu[0], cu[-1])
                        and not keepout and _poly_area(bpts)
                        >= plane_cover * usable.area):
                    fixed.planes.add(layer)
    for layers, net, pts, keepout in zones:
        # A ground flood on a routing layer yields to tracks (it refills
        # around them); a rule-area keep-out and a supply pour do not.
        if not keepout and _looks_like_ground(net):
            continue
        bpts = [(x - ox, y - oy) for x, y in pts]
        for layer in layers:
            if layer in cu and layer not in fixed.planes:
                fixed.zones.append((layer, net, bpts))
    for node in pcb.root:
        if not isinstance(node, list):
            continue
        tag = sexpr.head(node)
        if tag in ("segment", "arc") and (include_tracks or _locked(node)):
            s = B._segment_row(node, pcb.nets, arc=(tag == "arc"))
            fixed.tracks.append((s.layer, s.net, s.x0 - ox, s.y0 - oy,
                                 s.x1 - ox, s.y1 - oy, s.width))
        elif tag == "via" and (include_tracks or _locked(node)):
            v = B._via_row(node, pcb.nets)
            fixed.vias.append((v.net, v.x - ox, v.y - oy, v.size, v.drill))
    sig = tuple(signal_layers) if signal_layers else tuple(
        l for l in cu if l not in fixed.planes)
    if rules is None:
        import os
        rules = Rules(**rules_from_project(os.path.splitext(path)[0]
                                           + ".kicad_pro"))
    base = rules
    r = Rules(**{**{k: getattr(base, k) for k in (
        "trace_mm", "clearance_mm", "via_pad_mm", "via_drill_mm",
        "hole_clearance_mm", "hole_to_hole_mm", "via_in_pad",
        "p_layer_change", "short_mm", "preferred_share")},
        "signal_layers": sig, "top": cu[0], "bottom": cu[-1]})
    return ctx, layout, fixed, r, (ox, oy)


def estimate_board(path: str, rules: Rules = None, **kw) -> Report:
    """:func:`estimate` on a placed ``.kicad_pcb``."""
    lb = {k: kw.pop(k) for k in ("margin_mm", "include_tracks",
                                 "plane_cover", "signal_layers")
          if k in kw}
    ctx, layout, fixed, r, origin = load_board(path, rules=rules, **lb)
    return estimate(ctx, layout, r, fixed=fixed, origin=origin, **kw)


# --------------------------------------------------------------------------
# Checking the estimate against a router's opens
# --------------------------------------------------------------------------

def opens_from_drc(path: str) -> list:
    """``(x, y, net)`` of both ends of each unconnected item in a KiCad DRC
    JSON report, in KiCad page coordinates."""
    d = json.load(open(path, encoding="utf-8"))
    out = []
    for item in d.get("unconnected_items", []):
        for it in item.get("items", []):
            desc = it.get("description", "")
            net = desc.split("[", 1)[1].split("]", 1)[0] if "[" in desc \
                else ""
            pos = it.get("pos") or {}
            out.append((float(pos.get("x", 0.0)), float(pos.get("y", 0.0)),
                        net))
    return out


def _spearman(a, b) -> float:
    a = np.asarray(a, float)
    b = np.asarray(b, float)
    if len(a) < 3 or a.std() == 0 or b.std() == 0:
        return float("nan")

    def rank(v):
        order = np.argsort(v, kind="mergesort")
        r = np.empty(len(v))
        r[order] = np.arange(len(v))
        # average ties
        for val in np.unique(v):
            m = v == val
            if m.sum() > 1:
                r[m] = r[m].mean()
        return r
    ra, rb = rank(a), rank(b)
    return float(np.corrcoef(ra, rb)[0, 1])


def compare_opens(rep: Report, opens: list, plane_nets=(),
                  origin: tuple = None) -> dict:
    """How well the report's hot cells predict where opens are.

    ``opens`` are ``(x, y, net)`` in KiCad coordinates when ``origin`` (or
    the report's own) is set, else board coordinates.  Reported per class
    (signal nets, plane nets): Spearman rho between each metric and the open
    ends per cell, and the share of open ends inside hot cells against the
    share of the board those cells cover (lift = the ratio; 1 is chance).
    """
    o = origin if origin is not None else rep.origin or (0.0, 0.0)
    plane = set(plane_nets)
    counts = {"signal": np.zeros((rep.ncy, rep.ncx)),
              "plane": np.zeros((rep.ncy, rep.ncx))}
    for x, y, net in opens:
        cx = int((x - o[0] - rep.x0) // rep.cell_mm)
        cy = int((y - o[1] - rep.y0) // rep.cell_mm)
        if 0 <= cx < rep.ncx and 0 <= cy < rep.ncy:
            counts["plane" if net in plane else "signal"][cy, cx] += 1
    cong = np.where(np.isfinite(rep.congestion), rep.congestion, 1e3)
    via = np.where(np.isfinite(rep.via_ratio), rep.via_ratio, 1e3)
    t = dict(DEFAULT_THRESHOLDS)
    t.update(rep.thresholds)
    out = {"cells": int(rep.ncx * rep.ncy)}
    for cls, cnt in counts.items():
        total = float(cnt.sum())
        row = {"open_ends": int(total)}
        for name, m, thr in (("congestion", cong, t["congestion_ratio"]),
                             ("vias", via, t["via_ratio"])):
            hot = m > thr
            cover = float(hot.mean())
            caught = float(cnt[hot].sum()) / total if total else float("nan")
            row[name] = {
                "rho": round(_spearman(m.ravel(), cnt.ravel()), 3),
                "hot_cells": int(hot.sum()),
                "area_share": round(cover, 3),
                "opens_share": round(caught, 3),
                "lift": round(caught / cover, 2) if cover > 0 and total
                else None}
            # the top decile of cells by the metric, whatever the threshold
            q = np.quantile(m, 0.9)
            top = m >= q
            row[name]["top10_opens_share"] = round(
                float(cnt[top].sum()) / total, 3) if total else None
            # Open ends sit on pads, so any map that follows pad density
            # "predicts" them. The fair test is the open rate per pad: are
            # the pads in hot cells left open more often than the others?
            if rep.pad_count is not None and total:
                pc = rep.pad_count
                ph, pr = float(pc[hot].sum()), float(pc[~hot].sum())
                rh = float(cnt[hot].sum()) / ph if ph else float("nan")
                rr = float(cnt[~hot].sum()) / pr if pr else float("nan")
                row[name]["open_rate_hot"] = round(rh, 4)
                row[name]["open_rate_rest"] = round(rr, 4)
                row[name]["rate_ratio"] = (round(rh / rr, 2)
                                           if rr and math.isfinite(rh)
                                           else None)
                dense = pc >= 4
                row[name]["rho_rate"] = round(_spearman(
                    m[dense], cnt[dense] / pc[dense]), 3)
        if rep.pad_count is not None:
            pc = rep.pad_count
            q = np.quantile(pc, 0.9)
            dense = pc >= 4
            row["baseline_pads"] = {
                "rho": round(_spearman(pc.ravel(), cnt.ravel()), 3),
                "rho_rate": round(_spearman(pc[dense], cnt[dense]
                                            / pc[dense]), 3) if total
                else None,
                "top10_opens_share": round(float(cnt[pc >= q].sum())
                                           / total, 3) if total else None}
        out[cls] = row
    return out


# --------------------------------------------------------------------------
# A placer's cost hook
# --------------------------------------------------------------------------

def cost_hook(ctx, rules: Rules = None, *, cell_mm: float = 3.0,
              resolution_mm: float = 0.1, fixed: Fixed = None,
              thresholds: dict = None):
    """``f(layout) -> float``: :meth:`Report.cost` at a coarse resolution.

    About a second per call on a 470-part board at the defaults, so a placer
    can afford it per candidate or per round, not per move.
    """
    def f(layout) -> float:
        return estimate(ctx, layout, rules, cell_mm=cell_mm,
                        resolution_mm=resolution_mm, fixed=fixed,
                        thresholds=thresholds).cost()
    return f


# --------------------------------------------------------------------------
# Reserved corridors, and the escape budget per IC
# --------------------------------------------------------------------------

def corridor_reservations(ctx, layout, cons, rules: Rules = None) -> list:
    """The declared ``corridors`` contracts as :func:`estimate` takes them.

    ``[{"name", "box", "axis", "tracks", "nets"}]``: the box from the parts'
    current positions (:meth:`bdgen.layout.contracts.Corridor.box`), its
    track count (declared, else its width over the track pitch) and its nets
    (declared globs matched against the routed nets).
    """
    import fnmatch
    from bdgen.layout import contracts as C
    out = []
    items = list(getattr(cons, "corridors", ()) or ()) if cons else []
    if not items:
        return out
    view = C.LayoutView(ctx, layout)
    pitch = (rules or Rules()).pitch
    routed = list(getattr(ctx, "routable_nets", ()))
    for cor in items:
        box = cor.box(view)
        if box is None:
            continue
        tracks = cor.tracks or int(math.floor(cor.width(pitch) / pitch))
        nets = sorted({n for g in cor.nets for n in routed
                       if fnmatch.fnmatchcase(n, g)})
        out.append({"name": cor.name,
                    "box": (box.x0, box.y0, box.x1, box.y1),
                    "axis": cor.axis(view), "tracks": int(tracks),
                    "nets": nets})
    return out


#: Defaults of the escape budget check (``routability:`` keys
#: ``escape_radius_mm``, ``escape_min_pins``, ``escape_per_pin``).
ESCAPE_DEFAULTS = {
    #: how far outside an IC's courtyard its via sites may be
    "escape_radius_mm": 1.5,
    #: ICs with fewer signal pins than this are not checked
    "escape_min_pins": 8,
    #: via sites each signal pin needs (1.0: one each, the stated budget)
    "escape_per_pin": 1.0,
}


def escape_budget(ctx, layout, rules: Rules = None, rep: Report = None, *,
                  radius_mm: float = None, min_pins: int = None,
                  per_pin: float = None, cons=None) -> list:
    """Via sites within reach of each IC against the vias it will need.

    For every part with at least ``min_pins`` pads on routed nets (an IC; a
    connector is skipped), the region is its courtyard grown by
    ``radius_mm``. Sites there are counted from the estimate's own legal
    via-centre raster (every pad grown by the via keep-out, the parts' own
    pads included) at the minimum via spacing, plus the ball-field sites of a
    ball grid. Needed: ``per_pin`` per signal pin, one per SMD pad of the IC
    on a plane net, and one per SMD plane pad of every *other* part in the
    region (its support parts compete for the same sites). A shortfall means
    the support parts packed round the IC have taken the room its escape
    needs, which routing cannot repair. Returns one dict per checked IC,
    worst first; ``shortfall`` is need minus sites (positive: short).
    """
    rules = rules or Rules()
    radius_mm = ESCAPE_DEFAULTS["escape_radius_mm"] if radius_mm is None \
        else float(radius_mm)
    min_pins = ESCAPE_DEFAULTS["escape_min_pins"] if min_pins is None \
        else int(min_pins)
    per_pin = ESCAPE_DEFAULTS["escape_per_pin"] if per_pin is None \
        else float(per_pin)
    if rep is None:
        rep = estimate(ctx, layout, rules, cell_mm=2.5, resolution_mm=0.05,
                       bga=True, corridors=corridor_reservations(
                           ctx, layout, cons, rules))
    ras = rep._raster
    legal = rep._legal_via
    plane = rep._plane
    routed = set(getattr(ctx, "routable_nets", ())) - plane
    design = getattr(ctx, "design", None)
    by_ref = {}
    for p in rep._pads:
        by_ref.setdefault(p.ref, []).append(p)
    spacing2 = rules.via_spacing ** 2
    out = []
    for ref, pl in sorted(layout.placements.items()):
        mine = by_ref.get(ref, ())
        sig = sum(1 for p in mine if p.net in routed)
        if sig < min_pins:
            continue
        if design is not None:
            from bdgen.layout.cost import _is_connector_ref
            if _is_connector_ref(design, ref):
                continue
        b = ctx.keepout_box(pl)
        x0, y0 = b.x0 - radius_mm, b.y0 - radius_mm
        x1, y1 = b.x1 + radius_mm, b.y1 + radius_mm
        # legal via-centre pixels inside the region
        i0 = max(0, int((x0 - ras.x0) / ras.res))
        i1 = min(ras.nx, int(math.ceil((x1 - ras.x0) / ras.res)))
        j0 = max(0, int((y0 - ras.y0) / ras.res))
        j1 = min(ras.ny, int(math.ceil((y1 - ras.y0) / ras.res)))
        area = float(legal[j0:j1, i0:i1].sum()) * ras.res * ras.res \
            if i1 > i0 and j1 > j0 else 0.0
        sites = area / spacing2
        # ball-field sites (counted per cell): the share of each cell inside
        c0, c1, ox = _overlap(x0, x1, rep.x0, rep.cell_mm, rep.ncx)
        r0, r1, oy = _overlap(y0, y1, rep.y0, rep.cell_mm, rep.ncy)
        if c0 < c1 and r0 < r1:
            frac = np.outer(oy, ox) / rep.cell_mm ** 2
            sites += float((rep._field_sites[r0:r1, c0:c1] * frac).sum())
        own_plane = sum(1 for p in mine if p.net in plane and not p.through)
        others, crowd = 0, set()
        for p in rep._pads:
            if (p.ref != ref and p.net in plane and not p.through
                    and x0 <= p.x <= x1 and y0 <= p.y <= y1):
                others += 1
                crowd.add(p.ref)
        need = per_pin * sig + own_plane + others
        out.append({"ref": ref, "signal_pins": sig, "plane_pads": own_plane,
                    "competing_vias": others, "sites": round(sites, 1),
                    "need": round(need, 1),
                    "shortfall": round(need - sites, 1),
                    "radius_mm": radius_mm,
                    "box": [round(v, 3) for v in (x0, y0, x1, y1)],
                    "crowding": sorted(crowd)})
    out.sort(key=lambda d: -d["shortfall"])
    return out


# --------------------------------------------------------------------------
# Command line: bdgen routability
# --------------------------------------------------------------------------

def add_arguments(p) -> None:
    p.add_argument("pcb", nargs="?", default="",
                   help="placed .kicad_pcb (or use --design)")
    p.add_argument("--design", default="",
                   help="design module: place it (pipeline.run to stage 5, "
                        "minutes) and estimate the placement in memory")
    p.add_argument("--seed", type=int, default=None)
    p.add_argument("--spec", default="",
                   help="layout spec YAML; its routability: section sets "
                        "thresholds and rules")
    p.add_argument("--json", default="", help="write the JSON report here")
    p.add_argument("--maps", action="store_true",
                   help="include the per-cell maps in the JSON")
    p.add_argument("--png", default="", help="write a heat map PNG here")
    p.add_argument("--cell", type=float, default=None, help="cell, mm")
    p.add_argument("--resolution", type=float, default=None,
                   help="raster resolution, mm")
    p.add_argument("--signal-layers", default="",
                   help="comma-separated routing layers (default: copper "
                        "layers that are not planes)")
    p.add_argument("--include-tracks", action="store_true",
                   help="treat every track and via on the board as fixed")
    p.add_argument("--drc", default="",
                   help="KiCad DRC JSON of the routed board: score the "
                        "estimate against its unconnected items")
    for k in ("trace", "clearance", "via-pad", "via-drill",
              "hole-clearance", "hole-to-hole"):
        p.add_argument("--" + k, type=float, default=None,
                       help="%s, mm" % k.replace("-", " "))
    p.add_argument("--via-in-pad", action="store_true")
    p.add_argument("--strict", action="store_true",
                   help="exit 1 when anything is over its threshold "
                        "(default: warnings only, exit 0)")


def _spec_section(path: str) -> dict:
    if not path:
        return {}
    from bdgen.layout import spec as layout_spec
    cons, _board = layout_spec.load(path)
    return dict(getattr(cons, "routability", {}) or {})


def run_cli(a) -> int:
    sec = _spec_section(a.spec)
    th = {k: sec[k] for k in DEFAULT_THRESHOLDS if k in sec}
    rk = dict(sec.get("rules", {}) or {})
    for k, attr in (("trace", "trace_mm"), ("clearance", "clearance_mm"),
                    ("via_pad", "via_pad_mm"), ("via_drill", "via_drill_mm"),
                    ("hole_clearance", "hole_clearance_mm"),
                    ("hole_to_hole", "hole_to_hole_mm")):
        v = getattr(a, k)
        if v is not None:
            rk[attr] = v
    if a.via_in_pad:
        rk["via_in_pad"] = True
    for k in ("p_layer_change", "short_mm"):
        if k in sec:
            rk[k] = sec[k]
    cell = a.cell or sec.get("cell_mm", 2.5)
    res = a.resolution or sec.get("resolution_mm", 0.05)
    sig = tuple(s for s in a.signal_layers.split(",") if s) or None
    if a.design:
        # the design-module contract: build(), stackup(), ESCAPE, and
        # optionally layout_board(), constraints(), mechanical(),
        # PLACEMENT_SEED (see the bundled example's example_board module)
        import importlib
        from bdgen.layout import pipeline
        mod = importlib.import_module(a.design)
        built = mod.build()
        design = built[0] if isinstance(built, tuple) else built
        stack = mod.stackup() if hasattr(mod, "stackup") else None
        board = mod.layout_board() if hasattr(mod, "layout_board") else None
        kw = {}
        if hasattr(mod, "constraints"):
            kw["constraints"] = mod.constraints()
        if hasattr(mod, "mechanical"):
            kw["mechanical"] = mod.mechanical()
        seed = a.seed if a.seed is not None else getattr(
            mod, "PLACEMENT_SEED", 0)
        layout, ctx, _g, _p = pipeline.run(design, board, seed=seed, **kw)
        geom = {k: v for k, v in dict(getattr(mod, "ESCAPE", {}) or {})
                .items() if k in GEOMETRY_KEYS}
        geom.update({k: v for k, v in rk.items() if k in GEOMETRY_KEYS})
        rest = {k: v for k, v in rk.items() if k not in GEOMETRY_KEYS}
        if getattr(layout.board, "via_in_pad", False):
            rest.setdefault("via_in_pad", True)
        rules = (Rules.from_stack(stack, geom, **rest) if stack is not None
                 else Rules(**geom, **rest))
        if sig:
            rules.signal_layers = sig
        rep = estimate(ctx, layout, rules, cell_mm=cell, resolution_mm=res,
                       thresholds=th)
        plane = ctx.plane_nets
    elif a.pcb:
        import os
        base = Rules(**{**rules_from_project(
            os.path.splitext(a.pcb)[0] + ".kicad_pro"), **rk})
        ctx, layout, fixed, rules, origin = load_board(
            a.pcb, include_tracks=a.include_tracks, signal_layers=sig,
            rules=base)
        rep = estimate(ctx, layout, rules, cell_mm=cell, resolution_mm=res,
                       fixed=fixed, thresholds=th, origin=origin)
        plane = ctx.plane_nets
    else:
        raise SystemExit("give a placed .kicad_pcb or --design MODULE")
    print(rep.text())
    d = rep.to_dict(maps=a.maps)
    if a.drc:
        d["vs_router"] = compare_opens(rep, opens_from_drc(a.drc), plane)
        print("vs router opens: " + json.dumps(d["vs_router"]))
    if a.json:
        with open(a.json, "w", encoding="utf-8") as fh:
            json.dump(d, fh, indent=1)
    if a.png:
        import os
        if not rep.png(a.png, title=os.path.basename(a.pcb) or a.design):
            print("PNG not written: matplotlib is not installed")
    return 1 if a.strict and rep.findings() else 0
