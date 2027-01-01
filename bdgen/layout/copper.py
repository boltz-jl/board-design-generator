"""Exact-geometry clearance checks on routed copper, in millimetres.

The router decides on a lattice, and a lattice model of clearance is an
approximation (``route.py`` documents where it is optimistic).  Anything that
edits copper after the router -- the serpentines of :mod:`bdgen.layout.lengthmatch`
above all -- has no lattice to lean on, and anything that claims a stage left
no design-rule error of its own needs a measurement that is not the router's
own opinion of itself.  This module is that measurement: tracks, vias, pads and
drilled holes as real shapes, checked pairwise with the three rules the router
enforces (copper clearance, hole to copper, hole to hole between different
nets).

What it is not: KiCad's DRC.  Pads are rectangles (a rounded pad is checked
as its bounding rectangle, which errs safe), except a round pad, which is a
circle: a BGA escape via at the diagonal gap site between four 0.40 mm balls
clears each ball by tens of micrometres as a circle and fails it as a square
(the bounding square's corner is 83 um nearer), so a square model took up
every legal pair escape on a 0.8 mm field.  Zones are not modelled
(poured planes are on plane layers the router does not use), and the board
edge is the usable rectangle the router works inside.  Use it as the stage's
own gate and as a fast pre-check; the release check is still KiCad's DRC under
the fab's rule file (the ``design-check`` skill).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from bdgen.layout import geometry as geo
from bdgen.layout.serpentine import pt_seg_dist, seg_poly_dist, seg_seg_dist

#: Slack on every comparison.  Emitted coordinates are rounded to 0.1 um, and
#: KiCad's own DRC carries an epsilon of the same order, so a shortfall below
#: this is rounding, not a violation.
EPS_MM = 0.0005

_BUCKET = 2.0


@dataclass
class Item:
    kind: str                  # seg | via | pad
    net: str
    layers: frozenset          # signal-layer names the copper is on
    box: tuple                 # x0, y0, x1, y1 (copper extent)
    a: tuple = None            # seg ends / via or pad centre
    b: tuple = None
    r: float = 0.0             # seg half-width, via pad radius
    drill: float = 0.0         # hole diameter (via, through pad)
    poly: tuple = None         # pad outline
    extra: float = 0.0         # a pad's own clearance beyond the rule
    ref: str = ""              # pad: ref.pin; seg/via: index into the result
    tag: object = None


@dataclass
class Rules:
    clearance_mm: float
    hole_clearance_mm: float
    hole_to_hole_mm: float


@dataclass
class Index:
    """Copper on the board, bucketed for neighbourhood queries."""
    rules: Rules
    items: list = field(default_factory=list)
    buckets: dict = field(default_factory=dict)
    layer_names: tuple = ()
    max_extra: float = 0.0

    def add(self, it: Item) -> int:
        k = len(self.items)
        self.max_extra = max(self.max_extra, it.extra)
        self.items.append(it)
        for key in self._keys(it.box, 0.0):
            self.buckets.setdefault(key, []).append(k)
        return k

    def remove(self, k: int) -> None:
        self.items[k] = None

    def _keys(self, box, grow):
        x0, y0, x1, y1 = box
        for i in range(int(math.floor((x0 - grow) / _BUCKET)),
                       int(math.floor((x1 + grow) / _BUCKET)) + 1):
            for j in range(int(math.floor((y0 - grow) / _BUCKET)),
                           int(math.floor((y1 + grow) / _BUCKET)) + 1):
                yield (i, j)

    def near(self, box, grow):
        seen = set()
        for key in self._keys(box, grow):
            for k in self.buckets.get(key, ()):
                if k not in seen:
                    seen.add(k)
                    it = self.items[k]
                    if it is not None:
                        yield k, it

    # -- the one clearance test --------------------------------------------
    def shortfall(self, a: Item, b: Item):
        """``(kind, actual, required)`` of the worst rule ``a`` and ``b``
        break, or ``None``.  Same-net pairs never conflict."""
        if a.net and a.net == b.net:
            return None
        R = self.rules
        worst = None
        shared = a.layers & b.layers
        if shared:
            need = R.clearance_mm + max(a.extra, b.extra)
            gap = _copper_gap(a, b)
            if gap < need - EPS_MM:
                worst = ("clearance", gap, need)
        # a hole clears the other item's copper on any layer it passes
        for h, o in ((a, b), (b, a)):
            if h.drill > 0 and o.layers:
                gap = _hole_gap(h, o)
                if gap < R.hole_clearance_mm - EPS_MM:
                    if worst is None or gap - R.hole_clearance_mm < \
                            worst[1] - worst[2]:
                        worst = ("hole_clearance", gap, R.hole_clearance_mm)
        if a.drill > 0 and b.drill > 0:
            d = math.hypot(a.a[0] - b.a[0], a.a[1] - b.a[1])
            gap = d - 0.5 * (a.drill + b.drill)
            if gap < R.hole_to_hole_mm - EPS_MM:
                worst = ("hole_to_hole", gap, R.hole_to_hole_mm)
        return worst

    def conflicts(self, it: Item, skip=()):
        """Every indexed item ``it`` would break a rule against."""
        grow = (max(self.rules.clearance_mm, self.rules.hole_clearance_mm,
                    self.rules.hole_to_hole_mm)
                + max(it.extra, self.max_extra) + 0.01)
        out = []
        x0, y0, x1, y1 = it.box
        for k, other in self.near(it.box, grow):
            if k in skip:
                continue
            if it.net and it.net == other.net:
                continue
            bx0, by0, bx1, by1 = other.box
            # boxes further apart than any rule reaches cannot conflict
            if (bx0 - x1 > grow or x0 - bx1 > grow or by0 - y1 > grow
                    or y0 - by1 > grow):
                continue
            s = self.shortfall(it, other)
            if s is not None:
                out.append((k, s))
        return out


_RANK = {"seg": 0, "via": 1, "pad": 2}


def _copper_gap(a: Item, b: Item) -> float:
    if a.kind == "pad" and b.kind == "pad":
        return float("inf")          # placement's business, not routing's
    if _RANK[a.kind] > _RANK[b.kind]:
        a, b = b, a
    if a.kind == "seg":
        if b.kind == "seg":
            return seg_seg_dist(a.a, a.b, b.a, b.b) - a.r - b.r
        if b.kind == "via":
            return pt_seg_dist(b.a[0], b.a[1], a.a[0], a.a[1],
                               a.b[0], a.b[1]) - a.r - b.r
        if b.poly is None:               # a round pad
            return pt_seg_dist(b.a[0], b.a[1], a.a[0], a.a[1],
                               a.b[0], a.b[1]) - a.r - b.r
        return seg_poly_dist(a.a, a.b, b.poly) - a.r
    # a is a via
    if b.kind == "via" or b.poly is None:
        return math.hypot(a.a[0] - b.a[0], a.a[1] - b.a[1]) - a.r - b.r
    return seg_poly_dist(a.a, a.a, b.poly) - a.r


def _hole_gap(h: Item, o: Item) -> float:
    hr = 0.5 * h.drill
    x, y = h.a
    if o.kind == "seg":
        return pt_seg_dist(x, y, o.a[0], o.a[1], o.b[0], o.b[1]) - hr - o.r
    if o.kind == "via":
        if h is o:
            return float("inf")
        return math.hypot(x - o.a[0], y - o.a[1]) - hr - o.r
    if h.kind == "pad" and o.kind == "pad":
        return float("inf")
    if o.poly is None:                   # a round pad
        return math.hypot(x - o.a[0], y - o.a[1]) - hr - o.r
    return seg_poly_dist((x, y), (x, y), o.poly) - hr


# --------------------------------------------------------------------------
# building an index from a routed layout
# --------------------------------------------------------------------------

def seg_item(net, layer, a, b, width, tag=None) -> Item:
    r = 0.5 * width
    return Item("seg", net, frozenset((layer,)),
                (min(a[0], b[0]) - r, min(a[1], b[1]) - r,
                 max(a[0], b[0]) + r, max(a[1], b[1]) + r),
                a=tuple(a), b=tuple(b), r=r, tag=tag)


def via_item(v, layer_names, tag=None) -> Item:
    names = list(layer_names)
    try:
        lo, hi = names.index(v.from_layer), names.index(v.to_layer)
    except ValueError:
        lo, hi = 0, len(names) - 1
    if lo > hi:
        lo, hi = hi, lo
    r = 0.5 * v.pad_mm
    return Item("via", v.net, frozenset(names[lo:hi + 1]),
                (v.x - r, v.y - r, v.x + r, v.y + r), a=(v.x, v.y), r=r,
                drill=v.drill_mm, tag=tag)


def pad_items(ctx, layout, grid):
    """Every copper pad of every placed part, with its net and layers."""
    net_of = {}
    for name, net in ctx.design.nets.items():
        for c in net.connections:
            net_of[(c.ref, c.pin)] = name
    for ref, p in sorted(layout.placements.items()):
        g = ctx.geom.get(ref)
        if g is None:
            continue
        for pad in g.pads:
            if not pad.electrical and pad.drill <= 0.0:
                continue
            px, py = geo.transform(pad.x, pad.y, p.x, p.y, p.rotation,
                                   p.flipped)
            w, h = max(pad.w, pad.drill), max(pad.h, pad.drill)
            layers = frozenset(grid.layer_name[L]
                               for L in grid._layers_for(pad, p.side))
            extra = max(0.0, getattr(pad, "keepout", 0.0))
            if (getattr(pad, "shape", "") or "").lower() == "circle" and \
                    abs(w - h) < 1e-9:
                r = 0.5 * w
                yield Item("pad", net_of.get((ref, pad.number), ""), layers,
                           (px - r, py - r, px + r, py + r), a=(px, py), r=r,
                           drill=pad.drill if pad.drill > 0 else 0.0,
                           poly=None, extra=extra,
                           ref="%s.%s" % (ref, pad.number))
                continue
            rot = (pad.rotation + p.rotation) % 360.0
            q = int(round(rot / 90.0))
            if abs(rot - 90.0 * q) < 1e-6:
                if q % 2:
                    w, h = h, w
                poly = ((px - w / 2, py - h / 2), (px + w / 2, py - h / 2),
                        (px + w / 2, py + h / 2), (px - w / 2, py + h / 2))
            else:
                t = math.radians(rot)
                ct, st = math.cos(t), math.sin(t)
                poly = tuple((px + dx * ct - dy * st, py + dx * st + dy * ct)
                             for dx, dy in ((-w / 2, -h / 2), (w / 2, -h / 2),
                                            (w / 2, h / 2), (-w / 2, h / 2)))
            layers = frozenset(grid.layer_name[L]
                               for L in grid._layers_for(pad, p.side))
            xs = [v[0] for v in poly]
            ys = [v[1] for v in poly]
            yield Item("pad", net_of.get((ref, pad.number), ""), layers,
                       (min(xs), min(ys), max(xs), max(ys)), a=(px, py),
                       drill=pad.drill if pad.drill > 0 else 0.0, poly=poly,
                       extra=max(0.0, getattr(pad, "keepout", 0.0)),
                       ref="%s.%s" % (ref, pad.number))


def build(res, ctx, layout, grid, rules: Rules) -> Index:
    """Index of every pad, track and via of a routed layout.

    Tracks and vias carry ``tag = ("seg", i)`` / ``("via", i)``, their index in
    ``res.segments`` / ``res.vias``, so a finding can be traced to the copper
    that produced it.
    """
    idx = Index(rules, layer_names=tuple(grid.layer_name))
    for it in pad_items(ctx, layout, grid):
        idx.add(it)
    for i, s in enumerate(res.segments):
        idx.add(seg_item(s.net, s.layer, (s.x0, s.y0), (s.x1, s.y1),
                         s.width_mm, tag=("seg", i)))
    for i, v in enumerate(res.vias):
        idx.add(via_item(v, grid.layer_name, tag=("via", i)))
    return idx


def check(res, ctx, layout, grid, rules: Rules, nets=None) -> list:
    """Rule findings on routed copper (tracks and vias), each reported once.

    ``nets`` restricts the check to copper of those nets (against everything).
    Each finding is a dict: ``kind``, ``nets`` (the two), ``actual_mm``,
    ``required_mm``, ``at`` (a point), ``items`` (the two tags or pad names).
    """
    idx = build(res, ctx, layout, grid, rules)
    out = []
    seen = set()
    for k, it in enumerate(idx.items):
        if it is None or it.kind == "pad":
            continue
        if nets is not None and it.net not in nets:
            continue
        for j, s in idx.conflicts(it, skip=(k,)):
            key = (min(k, j), max(k, j))
            if key in seen:
                continue
            seen.add(key)
            other = idx.items[j]
            out.append({
                "kind": s[0], "nets": (it.net, other.net),
                "actual_mm": round(s[1], 4), "required_mm": round(s[2], 4),
                "at": tuple(round(v, 3) for v in it.a),
                "items": (it.tag, other.tag if other.kind != "pad"
                          else ("pad", other.ref)),
            })
    return out
