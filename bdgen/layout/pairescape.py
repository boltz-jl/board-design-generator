"""Pair-aware escape from a fine-pitch ball grid: both balls' dogbones at once.

Why
---

:mod:`bdgen.layout.pairs` couples a pair by one trunk search plus a breakout
from each pad to its end of the trunk.  On a fine-pitch BGA the breakout is
the part that fails: the grid cannot express the escape between 0.8 mm balls
(:mod:`bdgen.layout.fanout` explains the arithmetic), so a ball either finds
no top-layer channel at the pair's width or no legal via site near it.
Measured on the bundled example before this module (seed 0): 15 of the 30
pairs that did not couple failed with "no breakout from <ball> to the trunk".

The per-ball fanout does not fix it for pairs either.  It gives each ball its
own outward dogbone, chosen ring by ring with no idea that two balls are one
signal: the two vias of a pair can land on opposite sides of their balls, a
pitch or more apart in the wrong direction, and the trunk then has to be
joined by two breakouts that diverge and cross.

What it does
------------

For one end of a pair whose two pads are balls of the same detected ball field
(:func:`bdgen.layout.fanout.detect_ball_fields`), this module chooses the two
escape vias *together*:

* **Candidates** are each ball's four half-pitch diagonal gap sites (the only
  points in the field a via fits, see fanout), plus via-in-pad when the field
  admits no dogbone or every dogbone is blocked and ``in_pad`` is allowed.
* **Pairs of sites** are ranked: both dogbones in the same direction first
  (parallel dogbones of equal length, so the escape adds no skew and the vias
  stand side by side, one pitch apart for orthogonal neighbour balls and
  sqrt(2) pitches for diagonal ones), then mirrored ones; within a rank, the
  direction that points the pair towards its other end and out of the field.
  Balls that are not neighbours get the best site each, still chosen and
  checked together.
* **Legality** is exact, in millimetres, as in the fanout: each via and each
  dogbone against every pad (declared shape, real layers), against the grid's
  routed copper and vias (the router's own via test with the pad-envelope term
  waived, as for an escape via), and the two halves against *each other*
  (via to via, via to the partner's dogbone, dogbone to dogbone).  A site no
  lattice cell clears is placed at the exact point with its keepout grown by a
  cell, the fanout's rule.
* **Reservation**: :func:`commit` puts both escapes on the grid under each
  net's own claims before the pair's trunk is searched, so the trunk is laid
  between them, neither half's breakout can take its partner's site, and a
  rip-up of the net gives everything back.  The trunk then launches from the
  midpoint of the two vias, and each breakout starts at its via on whatever
  layer the trunk is on.

The escape copper (dogbone at the grid's trace width, as the fanout draws it,
and the via) is carried on the pair's :class:`~bdgen.layout.route.NetRoute`
(``escape``) and emitted with the rest of the net.

Limits
------

* A ball grid must be axis-aligned and uniform (fanout's detector).
* Only the two coupled ends are escaped; termination pads are branches.
* Through-only boards get through escape vias; a board that declares a blind
  via from the top layer gets that (``grid.via_type_for``), as the fanout does.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from bdgen.layout import fanout as fo
from bdgen.layout.model import Segment, Via


@dataclass
class EscapeItem:
    """One ball's escape: the via, its dogbone (``None`` for via-in-pad)."""
    net: str
    ref: str
    pin: str
    via_xy: tuple
    cell: tuple                  # (gy, gx) the grid stands for it
    lo: int
    hi: int
    extra: int                   # keepout growth in cells (off-lattice via)
    ball_xy: tuple
    in_pad: bool = False

    def handoff(self) -> tuple:
        return tuple((L, self.cell[0], self.cell[1])
                     for L in range(self.lo, self.hi + 1))

    def geometry(self, grid):
        """``(segments, vias)`` for the board."""
        vx, vy = self.via_xy
        via = Via(self.net, round(vx, 4), round(vy, 4), grid.via_drill_mm,
                  grid.via_pad_mm, grid.layer_name[self.lo],
                  grid.layer_name[self.hi], "fanout")
        segs = []
        if not self.in_pad:
            bx, by = self.ball_xy
            segs.append(Segment(self.net, grid.layer_name[0], round(bx, 4),
                                round(by, 4), round(vx, 4), round(vy, 4),
                                grid.trace_mm))
        return segs, [via]


@dataclass
class EndEscape:
    """Both halves' escapes at one end of a pair."""
    p: EscapeItem
    n: EscapeItem
    kind: str = ""               # parallel / mirrored / single / in_pad


@dataclass
class _Index:
    fields: tuple = ()
    ball_of: dict = field(default_factory=dict)  # (ref, pin) -> (f, i, j)
    obs: object = None


def index(grid, ctx, layout) -> _Index:
    """Ball fields and the exact pad geometry, built once per grid."""
    idx = getattr(grid, "_pair_escape_index", None)
    if idx is not None:
        return idx
    idx = _Index()
    fields, _notes = fo.detect_ball_fields(ctx, layout, grid,
                                           fo.FanoutOptions())
    idx.fields = fields
    for f in fields:
        for (i, j), (pin, _x, _y) in f.balls.items():
            idx.ball_of[(f.ref, pin)] = (f, i, j)
    if fields:
        idx.obs = fo._build_obstacles(grid, ctx, layout)
    grid._pair_escape_index = idx
    return idx


# --------------------------------------------------------------------------
# Candidate sites
# --------------------------------------------------------------------------

_DIAG = ((0.5, 0.5), (0.5, -0.5), (-0.5, 0.5), (-0.5, -0.5))


def site_pairs(f, iP, jP, iN, jN, toward):
    """Ranked ``[(rank, score, (dP, dN))]`` for two balls of field ``f``.

    ``dP``/``dN`` are half-pitch diagonal offsets, or ``None`` for
    via-in-pad.  ``toward`` is a board-mm unit vector: where the pair has to
    go.  Lower rank first; within a rank, higher score first.
    """
    ci, cj = 0.5 * (f.ni - 1), 0.5 * (f.nj - 1)
    mi, mj = 0.5 * (iP + iN), 0.5 * (jP + jN)
    out_v = (mi - ci, mj - cj)
    on = math.hypot(*out_v) or 1.0
    out_v = (out_v[0] / on, out_v[1] / on)
    tx, ty = toward
    # board frame: i along x, j along y (detect_ball_fields builds them so)
    adjacent = max(abs(iP - iN), abs(jP - jN)) == 1

    def dirscore(d):
        u = (d[0] / 0.7071, d[1] / 0.7071)
        return (u[0] * tx + u[1] * ty) + 0.5 * (u[0] * out_v[0]
                                               + u[1] * out_v[1])

    out = []
    for dP in _DIAG:
        for dN in _DIAG:
            sp = (iP + dP[0], jP + dP[1])
            sn = (iN + dN[0], jN + dN[1])
            if sp == sn:
                continue
            # a site that is also the partner ball's own diagonal is fine,
            # it is only the same point that two vias cannot share
            sep = math.hypot(sp[0] - sn[0], sp[1] - sn[1])
            if adjacent and dP == dN:
                rank = 0                    # parallel dogbones
            elif adjacent and (dP[0] == dN[0] or dP[1] == dN[1]):
                rank = 1                    # mirrored about the pair axis
            else:
                rank = 2
            score = dirscore(dP) + dirscore(dN) - 0.25 * sep
            out.append((rank, -score, (dP, dN)))
    out.sort()
    return [(r, -s, d) for r, s, d in out]


# --------------------------------------------------------------------------
# Exact legality, without touching the grid
# --------------------------------------------------------------------------

def _rules(grid, margin):
    vpad, vdrill = grid.via_pad_mm, grid.via_drill_mm
    clr, hclr, trace = grid.clearance_mm, grid.hole_clearance_mm, grid.trace_mm
    return {
        "via": max(0.5 * vpad + clr, 0.5 * vdrill + hclr) + margin,
        "dog": max(0.5 * trace + clr, 0.5 * trace + hclr - 0.5 * vdrill)
        + margin,
        # the router's via_pitch_cells rule, in millimetres: hole to hole is
        # measured edge to edge, as KiCad measures it
        "vv": max(vpad + clr, 0.5 * vpad + 0.5 * vdrill + hclr,
                  vdrill + grid.hole_to_hole_mm) + margin,
        "dv": max(0.5 * vpad + clr, 0.5 * vdrill + hclr) + 0.5 * trace
        + margin,
        "dd": trace + clr + margin,
    }


def _pads_ok(obs, nid, vx, vy, dog, rules, grid, margin) -> bool:
    vdrill, hclr = grid.via_drill_mm, grid.hole_clearance_mm
    for o in obs.near(obs.pads, vx, vy):
        if o.nid == nid:
            continue
        if o.dist_point(vx, vy) < rules["via"] + o.extra:
            return False
        if o.drill > 0.0 and math.hypot(o.x - vx, o.y - vy) < \
                max(0.5, 0.5 * vdrill + 0.5 * o.drill + hclr) + margin:
            return False
    if dog is not None:
        bx, by = dog
        for o in obs.near(obs.pads, bx, by, vx, vy):
            if o.nid == nid or 0 not in o.layers:
                continue
            if o.dist_seg(bx, by, vx, vy) < rules["dog"] + o.extra:
                return False
    return True


def _grid_ok(grid, nid, gy, gx, lo, hi, dog, vx, vy) -> bool:
    if not fo._cell_free(grid, nid, gy, gx):
        return False
    if not grid.via_legal(gy, gx, nid, in_pad=True, lo=lo, hi=hi):
        return False
    if dog is not None and not _dog_clear(grid, nid, dog[0], dog[1], vx, vy):
        return False
    return True


def _dog_clear(grid, nid, x0, y0, x1, y1) -> bool:
    """Whether a dogbone's top-layer envelope is free of *routed* copper.

    The fanout's ``_trace_clear`` asks the grid about pad envelopes too, and
    the grid keeps a round ball as a grown square: a diagonal dogbone between
    0.8 mm balls clips the corner of a neighbour's square on most balls of the
    field, depending only on where the lattice falls.  Pads are checked
    exactly by :func:`_pads_ok`, so here a cell that is only a pad envelope
    (``occ == base_occ``) is not an obstacle; routed copper, vias and
    through-hole courtyards are.
    """
    r = 0.5 * grid.trace_mm + grid.clearance_mm + 0.5 * grid.trace_mm
    ya, xa = grid.cell_of(min(x0, x1) - r, min(y0, y1) - r)
    yb, xb = grid.cell_of(max(x0, x1) + r, max(y0, y1) + r)
    for gy in range(max(0, ya), min(grid.ny - 1, yb) + 1):
        for gx in range(max(0, xa), min(grid.nx - 1, xb) + 1):
            cx, cy = grid.xy_of(gy, gx)
            if fo._pt_seg(cx, cy, x0, y0, x1, y1) > r + 1e-9:
                continue
            if grid.blocked[0, gy, gx]:
                return False
            o = grid.occ[0, gy, gx]
            if o in (-1, nid):
                continue
            if o == grid.base_occ[0, gy, gx]:
                continue                     # a pad envelope: checked exactly
            return False
    return True


def _options(grid, obs, net, nid, ref, pin, ball, site_xy, in_pad, rules,
             margin, lo, hi):
    """Every legal way to stand this ball's via near ``site_xy``: list of
    :class:`EscapeItem`, best first (on-lattice cells, then the exact point)."""
    vx0, vy0 = site_xy
    dog = None if in_pad else ball
    limit = (0.71 * grid.pitch + 1e-9) if in_pad else 0.5 * grid.via_pad_mm
    out = []
    for gy, gx in fo._cells_for(grid, vx0, vy0, limit):
        vx, vy = grid.xy_of(gy, gx)
        if not _pads_ok(obs, nid, vx, vy, dog, rules, grid, margin):
            continue
        if not _grid_ok(grid, nid, gy, gx, lo, hi, dog, vx, vy):
            continue
        out.append(EscapeItem(net, ref, pin, (vx, vy), (gy, gx), lo, hi, 0,
                              ball, in_pad))
        break
    if not out and not in_pad:
        cell = fo._via_cell(grid, nid, vx0, vy0)
        if cell is not None and _pads_ok(obs, nid, vx0, vy0, dog, rules,
                                         grid, margin) and \
                _grid_ok(grid, nid, cell[0], cell[1], lo, hi, dog, vx0, vy0):
            out.append(EscapeItem(net, ref, pin, (vx0, vy0), cell, lo, hi, 1,
                                  ball, False))
    return out


def _partners_ok(a: EscapeItem, b: EscapeItem, rules, grid) -> bool:
    """The two halves' escapes against each other, exactly, and on the
    grid: the two cells and their keepouts must not collide."""
    (ax, ay), (bx, by) = a.via_xy, b.via_xy
    if math.hypot(ax - bx, ay - by) < rules["vv"]:
        return False
    if a.cell == b.cell:
        return False
    # grid spacing of the two via cells: the router's own via pitch
    r = grid.via_pitch_cells
    if max(abs(a.cell[0] - b.cell[0]), abs(a.cell[1] - b.cell[1])) < r:
        if not (a.extra or b.extra):
            return False
    for v, d in ((a, b), (b, a)):
        if d.in_pad:
            continue
        if fo._pt_seg(v.via_xy[0], v.via_xy[1], d.ball_xy[0], d.ball_xy[1],
                      d.via_xy[0], d.via_xy[1]) < rules["dv"]:
            return False
    if not a.in_pad and not b.in_pad:
        if fo._seg_seg(a.ball_xy[0], a.ball_xy[1], a.via_xy[0], a.via_xy[1],
                       b.ball_xy[0], b.ball_xy[1], b.via_xy[0],
                       b.via_xy[1]) < rules["dd"]:
            return False
    return True


def plan_end(grid, ctx, layout, p: str, n: str, tp, tn, toward,
             in_pad: bool = True, margin: float = fo.DEFAULT_MARGIN_MM):
    """Choose both escapes at one end.  ``tp``/``tn`` are the pads'
    :class:`~bdgen.layout.route.Terminal` objects; ``toward`` a board point
    the pair heads for.  Returns ``(EndEscape, "")``, or ``(None, reason)``
    when the end is not two balls of one field (reason empty) or no legal
    pair of sites exists.  Nothing is committed."""
    idx = index(grid, ctx, layout)
    if not idx.fields:
        return None, ""
    a = idx.ball_of.get((tp.ref, tp.pin))
    b = idx.ball_of.get((tn.ref, tn.pin))
    if a is None or b is None or a[0] is not b[0]:
        return None, ""
    if (tp.ref, tp.pin) in grid.escape or (tn.ref, tn.pin) in grid.escape:
        return None, ""             # the fanout stage escaped them already
    f, iP, jP = a
    _f, iN, jN = b
    nidP, nidN = grid.net_id.get(p), grid.net_id.get(n)
    if nidP is None or nidN is None:
        return None, ""
    bP = f.balls[(iP, jP)][1:]
    bN = f.balls[(iN, jN)][1:]
    mx, my = 0.5 * (bP[0] + bN[0]), 0.5 * (bP[1] + bN[1])
    tx, ty = toward[0] - mx, toward[1] - my
    tl = math.hypot(tx, ty) or 1.0
    lo, hi = grid.via_type_for(0, min(1, grid.nl - 1))
    rules = _rules(grid, margin)
    obs = idx.obs
    cache = {}

    def opts(net, nid, ref, pin, ball, i, j, d):
        key = (net, d)
        if key not in cache:
            if d is None:
                cache[key] = _options(grid, obs, net, nid, ref, pin, ball,
                                      ball, True, rules, margin, lo, hi)
            else:
                cache[key] = _options(grid, obs, net, nid, ref, pin, ball,
                                      f.site_xy(i + d[0], j + d[1]), False,
                                      rules, margin, lo, hi)
        return cache[key]

    tried = []
    if f.dogbone_ok:
        tried = site_pairs(f, iP, jP, iN, jN, (tx / tl, ty / tl))
    if in_pad:
        tried = tried + [(3, 0.0, (None, None))]
        if f.dogbone_ok:
            # one half in its pad, the other on a dogbone, last
            tried += [(4, 0.0, (None, d)) for d in _DIAG]
            tried += [(4, 0.0, (d, None)) for d in _DIAG]
    for rank, _s, (dP, dN) in tried:
        for ep in opts(p, nidP, tp.ref, tp.pin, bP, iP, jP, dP):
            for en in opts(n, nidN, tn.ref, tn.pin, bN, iN, jN, dN):
                if _partners_ok(ep, en, rules, grid):
                    kind = ("parallel", "mirrored", "separate", "in_pad",
                            "mixed")[rank]
                    return EndEscape(ep, en, kind), ""
    return None, ("no legal pair of escape sites at %s.%s/%s.%s"
                  % (tp.ref, tp.pin, tn.ref, tn.pin))


# --------------------------------------------------------------------------
# On the grid
# --------------------------------------------------------------------------

def commit(grid, item: EscapeItem) -> None:
    """Claim one escape under its net's own claims, so a rip-up of the net
    gives it back (unlike the fanout stage's locked copper)."""
    nid = grid.net_id[item.net]
    claimed = grid.claims.setdefault(item.net, ([], []))
    grid.place_via_copper(item.cell[0], item.cell[1], nid, claimed,
                          lo=item.lo, hi=item.hi, extra=item.extra)
    if item.in_pad:
        return
    x0, y0 = item.ball_xy
    x1, y1 = item.via_xy
    r = 0.5 * grid.trace_mm + grid.clearance_mm + 0.5 * grid.trace_mm
    ya, xa = grid.cell_of(min(x0, x1) - r, min(y0, y1) - r)
    yb, xb = grid.cell_of(max(x0, x1) + r, max(y0, y1) + r)
    for gy in range(max(0, ya), min(grid.ny - 1, yb) + 1):
        for gx in range(max(0, xa), min(grid.nx - 1, xb) + 1):
            cx, cy = grid.xy_of(gy, gx)
            if fo._pt_seg(cx, cy, x0, y0, x1, y1) > r + 1e-9:
                continue
            if grid.occ[0, gy, gx] in (-1, nid):
                grid.occ[0, gy, gx] = nid
                claimed[0].append((0, gy, gx))
