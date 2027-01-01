#!/usr/bin/env python3
"""Close a board's open connections one at a time, in the style of hand routing, around the copper already there.

Run with KiCad's bundled Python (it has pcbnew and numpy):

    "<KiCad>/bin/python.exe" tools/hop_router.py IN.kicad_pcb OUT.kicad_pcb [--vias] [--ripup] [options]

For boards that already carry hand-routed and locked copper, after the critical nets are done: it never moves or
deletes an existing item (with --ripup only unlocked tracks of slow nets, kept only where the board's open count
falls). Its new copper goes into a group named "hop_router", which `--strip-own` removes again.

Open connections: computed from pcbnew's connectivity (each net's copper clustered with
CONNECTIVITY_DATA.GetConnectedItems; clusters joined by a minimum spanning tree, as KiCad's ratsnest), so it works
on boards with more opens than kicad-cli's DRC report lists (about 500). `--drc REPORT.json` (kicad-cli pcb drc
--format json) restricts the run to the pairs that report names.

What it routes, in this order (board-design-generator's order of the passes): power nets (net class matching --power-classes, or a
name starting with "+"), then the other single-ended signals, longest first, then the pads of plane nets (a net
with a filled zone on a plane layer), each tied to its plane: to a via or through-hole pad of the plane's copper, or
through a new via dropped into the plane's fill. Left alone: a half of a differential pair whose partner net exists
(routed alone it loses coupling and impedance; `--pair-halves REGEX` routes named ones), nets matching --skip and
nets of classes matching --skip-class (impedance-controlled classes belong to a pair router or the person).

How it routes: 8-way A* on a --grid mm grid (0.05) in a window around the two ends (--win mm, retried 3x wider),
over the routing layers (--layers; default the outer layers and the inner layers that carry tracks, less plane
layers: KiCad "power" layers, names like GND/PWR/PLANE, or --plane-layers). The start and goal are the two clusters'
whole copper (pads, tracks, vias) inside the window, so a route may end anywhere on the other cluster's copper, and
the net's existing vias and through-hole pads are free layer changes. With --vias it may add a via (the net class's
size, or --via D/H; --small-via D/H is tried when that fails), never inside a --bga courtyard unless --bga-via D/H
gives a via the board's rules allow there (it is then placed at --bga-clearance; pins next to a BGA need it to
escape); a new via costs --via-cost mm of track. --buried-via D/H:LAYERA-LAYERB[,...] (inner layers only) lets a
change between two routing layers inside a declared span use a buried via of that size, whose copper and hole are
only on the span's layers (inclusive), so a pad on an outer layer does not block it; it costs --buried-via-cost
(default --via-cost) and is written where it is cheaper than a through via, or where a through via does not fit
(never inside a --bga courtyard, never as a plane drop). The tool does not change the board's rules: allow
blind/buried vias in the project (Board Setup > Constraints, `allow_blind_buried_vias`) or KiCad's DRC flags them.
Existing buried and blind vias are read with their own span. Style: 0/45/90 only, no acute corner, a --turn-cost per bend and --right-cost more for
an unmitred right angle, an optional preferred
direction per layer (--dir LAYER:h|v, --dir-cost), collinear grid steps merged into runs.

Clear of: every other net's tracks, vias and pads (the larger of the two nets' class clearances, or --clearance),
holes (--hole-clearance, --hole-hole for new vias), other nets' zone fills on the routing layers (they are kept
whole; --cross-pours REGEX lets a track cross the pours of those nets, which refill around it), rule areas that
forbid tracks or vias, --keepout LAYER:x0,y0,x1,y1 boxes, and the board edge: everything outside the board outline
(GetBoardPolygonOutlines: notches and cut-outs included) and within --edge mm of it. Inside a --bga courtyard tracks
are --bga-width wide at --bga-clearance (a neck-down rule). Each route is checked again against the exact shapes
(to 0.005 mm) before it is written; a route that fails is retried with a wider margin.

Afterwards: zones refilled, every net's open count compared with the start, and the new copper of any net that got
worse taken up again; zone islands holding a pad or via counted before and after: where a zone has more, the
route that cut it is found by bisection over this run's routes and taken up again. Writes OUT (the
input only when OUT is the input, after a copy to IN.bak) with the input's .kicad_pro and .kicad_dru beside it, and
prints a line per connection (closed, or why not) and the totals. --report FILE writes them as JSON; every
connection not closed also carries its two ends ("a", "b": x, y, layer, the item, ref.pad for a pad, and whether
its copper island holds a via or through hole: "escape"), the reason ("boxed in", "walled in", "no path", ...) and
which end is blocked, so a fan-out tool can act on the walled-in ends (tools/fanout_stuck.py --report).

--ripup routes each connection still open through unlocked tracks of slow nets, takes those up and routes them
again; with --rip-power also through unlocked tracks and vias of power nets (never plane nets, never locked copper),
re-laid at their class width and via. A trial is kept only when the board's open count falls, no taken-up net has
more open connections and no new dangling end is left; the pour-island guard below runs after it. Check the result with KiCad's DRC (zones refilled)
before keeping it: knowledge/routing_completion.md.
"""
import argparse
import heapq
import json
import math
import os
import re
import shutil
import sys
import time
from array import array

import numpy as np


def connected_items(conn, item):
    """CONNECTIVITY_DATA.GetConnectedItems across KiCad versions: KiCad 10 takes the item alone; KiCad 9 wants
    a list of item types, which its Python bindings cannot pass, so tracks (vias included) and pads instead."""
    try:
        return conn.GetConnectedItems(item)
    except TypeError:                     # KiCad 9: the types argument cannot be passed from Python
        return list(conn.GetConnectedTracks(item)) + list(conn.GetConnectedPads(item))

EPS = 1e-4
R2 = math.sqrt(2.0)
# moves: (di, dj, cost, direction 0..7)
MOVES = ((0, 1, 1.0, 0), (1, 1, R2, 1), (1, 0, 1.0, 2), (1, -1, R2, 3),
         (0, -1, 1.0, 4), (-1, -1, R2, 5), (-1, 0, 1.0, 6), (-1, 1, R2, 7))
NODIR = 8


# ---------------------------------------------------------------- pure geometry (no pcbnew; tests use these)

def seg_dist_pt(ax, ay, bx, by, px, py):
    dx, dy = bx - ax, by - ay
    L2 = dx * dx + dy * dy
    t = 0.0 if L2 == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / L2))
    return math.hypot(ax + t * dx - px, ay + t * dy - py)


def _cross(ax, ay, bx, by, cx, cy):
    return (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)


def seg_seg_dist(a, b, c, d):
    """distance between segments ab and cd (points as (x, y))"""
    d1, d2 = _cross(*a, *b, *c), _cross(*a, *b, *d)
    d3, d4 = _cross(*c, *d, *a), _cross(*c, *d, *b)
    if ((d1 > 0) != (d2 > 0)) and ((d3 > 0) != (d4 > 0)) and d1 * d2 < 0 and d3 * d4 < 0:
        return 0.0
    return min(seg_dist_pt(*a, *b, *c), seg_dist_pt(*a, *b, *d), seg_dist_pt(*c, *d, *a), seg_dist_pt(*c, *d, *b))


def point_in_rings(rings, x, y):
    """even-odd: inside the polygon whose outlines and holes are these rings"""
    ins = False
    for r in rings:
        n = len(r)
        for i in range(n):
            ax, ay = r[i]
            bx, by = r[(i + 1) % n]
            if (ay > y) != (by > y) and x < ax + (y - ay) * (bx - ax) / (by - ay):
                ins = not ins
    return ins


def points_inside(edges, P):
    """bool per point of P (n, 2): inside the polygon of these edges (even-odd)"""
    ins = np.zeros(len(P), bool)
    if not len(P):
        return ins
    x, y = P[:, 0], P[:, 1]
    for ax, ay, bx, by in edges:
        if ay == by:
            continue
        c = ((ay > y) != (by > y)) & (x < ax + (y - ay) * (bx - ax) / (by - ay))
        ins ^= c
    return ins


def ring_edges(rings):
    """(m, 4) array of the rings' edges ax, ay, bx, by"""
    e = []
    for r in rings:
        n = len(r)
        for i in range(n):
            e.append((r[i][0], r[i][1], r[(i + 1) % n][0], r[(i + 1) % n][1]))
    return np.array(e, float).reshape(-1, 4)


def rings_ext(rings):
    xs = [p[0] for r in rings for p in r]
    ys = [p[1] for r in rings for p in r]
    return (min(xs), min(ys), max(xs), max(ys))


def raster_inside(edges, x0, y0, nx, ny, g):
    """bool (ny, nx): cell centres x0 + j*g, y0 + i*g inside the polygon of these edges (even-odd, scanline)"""
    m = np.zeros((ny, nx), bool)
    if not len(edges):
        return m
    ax, ay, bx, by = edges[:, 0], edges[:, 1], edges[:, 2], edges[:, 3]
    lo, hi = min(ay.min(), by.min()), max(ay.max(), by.max())
    i0 = max(0, int(math.floor((lo - y0) / g)))
    i1 = min(ny - 1, int(math.ceil((hi - y0) / g)))
    dy = np.where(by == ay, 1.0, by - ay)
    for i in range(i0, i1 + 1):
        y = y0 + i * g
        sel = (ay <= y) != (by <= y)
        if not sel.any():
            continue
        xs = np.sort(ax[sel] + (y - ay[sel]) * (bx[sel] - ax[sel]) / dy[sel])
        for a, b in zip(xs[0::2], xs[1::2]):
            j0 = max(0, int(math.ceil((a - x0) / g - 1e-9)))
            j1 = min(nx - 1, int(math.floor((b - x0) / g + 1e-9)))
            if j0 <= j1:
                m[i, j0:j1 + 1] = True
    return m


def seg_dist_grid(ax, ay, bx, by, X, Y):
    dx, dy = bx - ax, by - ay
    L2 = dx * dx + dy * dy
    t = np.zeros_like(X) if L2 == 0 else np.clip(((X - ax) * dx + (Y - ay) * dy) / L2, 0, 1)
    return np.hypot(ax + t * dx - X, ay + t * dy - Y)


def edge_dist(edges, X, Y, upto):
    """distance from the cells (X, Y: a regular patch) to the nearest edge, exact up to upto (beyond it inf); only
    the edges near the patch are measured, each on the cells near it"""
    D = np.full(X.shape, np.inf)
    if not len(edges):
        return D
    g = (X[0, 1] - X[0, 0]) if X.shape[1] > 1 else ((Y[1, 0] - Y[0, 0]) if X.shape[0] > 1 else 1.0)
    px0, py0 = float(X[0, 0]), float(Y[0, 0])
    px1, py1 = float(X[0, -1]), float(Y[-1, 0])
    ex0 = np.minimum(edges[:, 0], edges[:, 2]) - upto
    ex1 = np.maximum(edges[:, 0], edges[:, 2]) + upto
    ey0 = np.minimum(edges[:, 1], edges[:, 3]) - upto
    ey1 = np.maximum(edges[:, 1], edges[:, 3]) + upto
    sel = np.flatnonzero((ex1 >= px0) & (ex0 <= px1) & (ey1 >= py0) & (ey0 <= py1))
    ny, nx = X.shape
    for q in sel:
        j0 = max(0, int(math.floor((ex0[q] - px0) / g)))
        j1 = min(nx, int(math.ceil((ex1[q] - px0) / g)) + 1)
        i0 = max(0, int(math.floor((ey0[q] - py0) / g)))
        i1 = min(ny, int(math.ceil((ey1[q] - py0) / g)) + 1)
        if i0 >= i1 or j0 >= j1:
            continue
        ax, ay, bx, by = edges[q]
        sub = D[i0:i1, j0:j1]
        np.minimum(sub, seg_dist_grid(ax, ay, bx, by, X[i0:i1, j0:j1], Y[i0:i1, j0:j1]), out=sub)
    return D


class Frame:
    """a grid window: cell (i, j) has its centre at (x0 + j*g, y0 + i*g)"""

    def __init__(self, x0, y0, x1, y1, g):
        self.g = g
        self.x0 = math.floor(x0 / g) * g
        self.y0 = math.floor(y0 / g) * g
        self.nx = int(round((x1 - self.x0) / g)) + 1
        self.ny = int(round((y1 - self.y0) / g)) + 1

    @property
    def cells(self):
        return self.nx * self.ny

    def patch(self, ext, pad):
        """(slice i, slice j, X, Y) of the cells within pad of ext, or None"""
        g = self.g
        i0 = max(0, int(math.floor((ext[1] - pad - self.y0) / g)))
        i1 = min(self.ny, int(math.ceil((ext[3] + pad - self.y0) / g)) + 1)
        j0 = max(0, int(math.floor((ext[0] - pad - self.x0) / g)))
        j1 = min(self.nx, int(math.ceil((ext[2] + pad - self.x0) / g)) + 1)
        if i0 >= i1 or j0 >= j1:
            return None
        Y, X = np.mgrid[i0:i1, j0:j1]
        return slice(i0, i1), slice(j0, j1), self.x0 + X * g, self.y0 + Y * g

    def xy(self, c):
        i, j = divmod(c, self.nx)
        return (round(self.x0 + j * self.g, 6), round(self.y0 + i * self.g, 6))

    def cell(self, x, y):
        return int(round((y - self.y0) / self.g)) * self.nx + int(round((x - self.x0) / self.g))


def near_mask(fr, shape, reach):
    """(slice, slice, bool patch) of the cells whose centre is nearer than reach to the shape's copper edge (inside
    counts as nearer); reach may be a scalar or (mask, reach where mask, reach elsewhere) with a full (ny, nx)
    bool mask. None when nothing is near"""
    kind = shape[0]
    rmax = max(reach[1], reach[2]) if isinstance(reach, tuple) else float(reach)
    if kind == "c":
        _, x, y, r = shape
        pt = fr.patch((x - r, y - r, x + r, y + r), rmax + fr.g)
        if pt is None:
            return None
        si, sj, X, Y = pt
        D = np.hypot(X - x, Y - y) - r
    elif kind == "s":
        _, ax, ay, bx, by, hw = shape
        pt = fr.patch((min(ax, bx) - hw, min(ay, by) - hw, max(ax, bx) + hw, max(ay, by) + hw), rmax + fr.g)
        if pt is None:
            return None
        si, sj, X, Y = pt
        D = seg_dist_grid(ax, ay, bx, by, X, Y) - hw
    else:                                   # "p": (kind, edges, ext)
        _, edges, ext = shape
        pt = fr.patch(ext, rmax + fr.g)
        if pt is None:
            return None
        si, sj, X, Y = pt
        D = edge_dist(edges, X, Y, rmax + fr.g)
        D[raster_inside(edges, float(X[0, 0]), float(Y[0, 0]), X.shape[1], X.shape[0], fr.g)] = -1.0
    if isinstance(reach, tuple):
        rw = np.where(reach[0][si, sj], reach[1], reach[2])
    else:
        rw = reach
    return si, sj, D < rw - EPS


def inside_mask(fr, shape, depth=0.01):
    """cells inside a shape's copper by at least depth (where a track end is joined to it)"""
    kind = shape[0]
    if kind == "c":
        _, x, y, r = shape
        pt = fr.patch((x - r, y - r, x + r, y + r), fr.g)
        if pt is None:
            return None
        si, sj, X, Y = pt
        return si, sj, np.hypot(X - x, Y - y) <= r - depth
    if kind == "s":
        _, ax, ay, bx, by, hw = shape
        pt = fr.patch((min(ax, bx) - hw, min(ay, by) - hw, max(ax, bx) + hw, max(ay, by) + hw), fr.g)
        if pt is None:
            return None
        si, sj, X, Y = pt
        return si, sj, seg_dist_grid(ax, ay, bx, by, X, Y) <= hw - depth
    _, edges, ext = shape
    pt = fr.patch(ext, fr.g)
    if pt is None:
        return None
    si, sj, X, Y = pt
    ins = raster_inside(edges, float(X[0, 0]), float(Y[0, 0]), X.shape[1], X.shape[0], fr.g)
    if depth > 0 and ins.any():
        ins &= edge_dist(edges, X, Y, depth + fr.g) >= depth
    return si, sj, ins


def outline_blocked(fr, edges, clearance):
    """cells outside the board outline (edges of all its rings: notches and cut-outs count) or nearer than
    clearance to it"""
    out = ~raster_inside(edges, fr.x0, fr.y0, fr.nx, fr.ny, fr.g)
    for e in edges:
        r = near_mask(fr, ("s", e[0], e[1], e[2], e[3], 0.0), clearance)
        if r is not None:
            si, sj, m = r
            out[si, sj] |= m
    return out


def astar(frees, viafree, freevia, goals, H, W, starts, via_cost, drop=None, box=None, turn=0.0, pref=None,
          pref_cost=0.0, free_via_cost=0.1, right=0.0, bvias=None):
    """8-way maze search over layers, no corner cutting and no acute corner.

    frees[k], goals[k]: bytes-like (H*W) per layer, 1 = free / goal. viafree: a new via may stand at the cell
    (cost via_cost, in cells); freevia: an existing via or through hole of the net (cost free_via_cost), one
    bytes-like per layer (a change of layer is free only where it has copper on both layers) or one for all.
    drop: bytes-like or None, a new via at a free via cell also ends the route (into a plane). box: (i0, j0, i1,
    j1) around the goals for the heuristic (None: Dijkstra). turn: cost per 45 degrees of bend, right: extra for
    a 90-degree corner (unmitred), all in cells. pref[k]: None, "h"
    or "v": moves across that direction cost (1 + pref_cost). starts: [(layer, cell)]. bvias: None or
    [(bytes-like H*W, set of layer indices, cost in cells)]: a buried via may stand at the cell for a change between
    two layers of that set (taken over a new through via only when cheaper). Returns ([(layer, cell), ...], dropped) or (None, False)."""
    N = H * W
    K = len(frees)
    END = K * N
    fvk = freevia if isinstance(freevia, (list, tuple)) else [freevia] * K
    INF = 1e30
    dist = array("d", [INF]) * (K * N + 1)
    came = array("i", [-1]) * (K * N + 1)
    dirs = bytearray([NODIR]) * (K * N)
    pq = []
    if box is not None:
        bi0, bj0, bi1, bj1 = box
    else:
        bi0, bj0, bi1, bj1 = -1, -1, H + W, H + W      # every cell inside: h = 0
    K1 = R2 - 1
    bvias = [bv for bv in (bvias or ()) if len(bv[1]) > 1]
    bany = None
    if bvias:
        bany = bytearray(N)
        for msk, _, _ in bvias:
            bany = bytearray(x | y for x, y in zip(bany, msk))

    def h(c):
        i, j = divmod(c, W)
        di = bi0 - i if i < bi0 else (i - bi1 if i > bi1 else 0)
        dj = bj0 - j if j < bj0 else (j - bj1 if j > bj1 else 0)
        return di + K1 * dj if di > dj else dj + K1 * di
    for k, c in starts:
        if frees[k][c]:
            s = k * N + c
            dist[s] = 0.0
            heapq.heappush(pq, (h(c), 0.0, s))
    # per layer: the moves with their step cost (preferred direction); per (previous, next) direction: the bend
    # cost, None for an acute corner
    moves = []
    for p in (pref or [None] * K):
        cy = (1.0 + pref_cost) if p == "h" else 1.0       # a vertical step on a horizontal layer
        cx = (1.0 + pref_cost) if p == "v" else 1.0
        moves.append([(di, dj, cost * (cy if di and not dj else cx if dj and not di else (cx + cy) / 2), dr)
                      for di, dj, cost, dr in MOVES])
    bend = []
    for pd in range(NODIR + 1):
        for dr in range(8):
            q = (dr - pd) % 8
            q = min(q, 8 - q)
            bend.append(0.0 if pd == NODIR else (None if q > 2 else turn * q + (right if q == 2 else 0.0)))
    push, pop = heapq.heappush, heapq.heappop
    settled = 0
    while pq:
        f, d, s = pop(pq)
        if d > dist[s]:
            continue
        settled += 1
        if s == END:
            path = []
            s = came[END]
            while s >= 0:
                path.append(divmod(s, N))
                s = came[s]
            return path[::-1], True
        k, c = divmod(s, N)
        if goals[k][c]:
            path = []
            while s >= 0:
                path.append(divmod(s, N))
                s = came[s]
            return path[::-1], False
        fr = frees[k]
        i, j = divmod(c, W)
        pb = dirs[s] * 8
        base = k * N
        for di, dj, step, dr in moves[k]:
            ii = i + di
            jj = j + dj
            if ii < 0 or jj < 0 or ii >= H or jj >= W:
                continue
            n = ii * W + jj
            if not fr[n]:
                continue
            if di and dj and not (fr[i * W + jj] and fr[ii * W + j]):
                continue
            bc = bend[pb + dr]
            if bc is None:
                continue                          # acute corner
            nd = d + step + bc
            t = base + n
            if nd < dist[t]:
                dist[t] = nd
                came[t] = s
                dirs[t] = dr
                hi = bi0 - ii if ii < bi0 else (ii - bi1 if ii > bi1 else 0)
                hj = bj0 - jj if jj < bj0 else (jj - bj1 if jj > bj1 else 0)
                push(pq, (nd + (hi + K1 * hj if hi > hj else hj + K1 * hi), nd, t))
        nv = viafree[c]
        ov = fvk[k][c]
        bv = bany is not None and bany[c]
        if nv or ov or bv:
            for k2 in range(K):
                if k2 != k and frees[k2][c]:
                    if ov and fvk[k2][c]:
                        vc = free_via_cost
                    else:
                        vc = via_cost if nv else None
                        if bv:
                            for msk, ks, bc in bvias:
                                if msk[c] and k in ks and k2 in ks and (vc is None or bc < vc):
                                    vc = bc
                        if vc is None:
                            continue
                    nd = d + vc
                    t = k2 * N + c
                    if nd < dist[t]:
                        dist[t] = nd
                        came[t] = s
                        dirs[t] = NODIR
                        heapq.heappush(pq, (nd + h(c), nd, t))
            if drop is not None and drop[c] and nv:
                nd = d + via_cost
                if nd < dist[END]:
                    dist[END] = nd
                    came[END] = s
                    heapq.heappush(pq, (nd, nd, END))
    astar.settled = settled
    return None, False


def line_cells(a, b, W):
    """cells from cell a to cell b along an octilinear line (inclusive); None if a-b is not octilinear"""
    ai, aj = divmod(a, W)
    bi, bj = divmod(b, W)
    di, dj = bi - ai, bj - aj
    if di and dj and abs(di) != abs(dj):
        return None
    n = max(abs(di), abs(dj))
    if n == 0:
        return [a]
    si, sj = (di > 0) - (di < 0), (dj > 0) - (dj < 0)
    return [(ai + si * t) * W + aj + sj * t for t in range(n + 1)]


def simplify(cells, W, free=None, flag=None):
    """corner cells of a one-layer cell path: collinear steps merged; with free (bytes-like), a corner is dropped
    where the octilinear line past it is free (and, with flag, on one side of the flag only)"""
    if len(cells) <= 2:
        return list(cells)

    def d(a, b):
        ai, aj = divmod(a, W)
        bi, bj = divmod(b, W)
        return ((bi > ai) - (bi < ai), (bj > aj) - (bj < aj))
    pts = [cells[0]]
    for t in range(1, len(cells) - 1):
        if d(cells[t - 1], cells[t]) != d(cells[t], cells[t + 1]) or \
                (flag is not None and flag[cells[t]] != flag[cells[t + 1]]):
            pts.append(cells[t])
    pts.append(cells[-1])
    if free is None:
        return pts

    def sgn(v):
        return (v > 0) - (v < 0)

    def direc(a, b):
        ai, aj = divmod(a, W)
        bi, bj = divmod(b, W)
        return (sgn(bi - ai), sgn(bj - aj))

    def bend(d1, d2):
        """angle between two directions in 45-degree steps"""
        k1 = DIRS.index(d1)
        k2 = DIRS.index(d2)
        q = (k2 - k1) % 8
        return min(q, 8 - q)

    def leg_ok(a, b):
        lc = line_cells(a, b, W)
        if lc is None or not all(free[c] for c in lc):
            return False
        if flag is not None and len({flag[c] for c in lc[1:-1]}) > 1:
            return False
        for c1, c2 in zip(lc, lc[1:]):          # no diagonal step past an obstacle's corner
            i1, j1 = divmod(c1, W)
            i2, j2 = divmod(c2, W)
            if i1 != i2 and j1 != j2 and not (free[i1 * W + j2] and free[i2 * W + j1]):
                return False
        return True

    def elbows(a, b):
        ai, aj = divmod(a, W)
        bi, bj = divmod(b, W)
        di, dj = bi - ai, bj - aj
        if di == 0 or dj == 0 or abs(di) == abs(dj):
            return []
        q = min(abs(di), abs(dj))
        return [(ai + sgn(di) * q) * W + aj + sgn(dj) * q, (bi - sgn(di) * q) * W + bj - sgn(dj) * q]

    # greedy pull: from each corner, the farthest later corner reached by one octilinear line or by two legs (a
    # straight and a 45-degree leg), with no acute corner against the incoming run
    out = [pts[0]]
    din = None
    t = 0
    n = len(pts)
    while t < n - 1:
        a = pts[t]
        step = [pts[t + 1]]
        for u in range(n - 1, t + 1, -1):
            b = pts[u]
            if leg_ok(a, b) and (din is None or bend(din, direc(a, b)) <= 2):
                step = [b]
                break
            found = None
            for e in elbows(a, b):
                if leg_ok(a, e) and leg_ok(e, b) and (din is None or bend(din, direc(a, e)) <= 2):
                    found = [e, b]
                    break
            if found:
                step = found
                break
        for q in step:
            din = direc(out[-1], q)
            out.append(q)
        t = pts.index(step[-1], t + 1)
    return out


DIRS = [(0, 1), (1, 1), (1, 0), (1, -1), (0, -1), (-1, -1), (-1, 0), (-1, 1)]


PAIR_SUFFIXES = (("_P", "_N"), ("_N", "_P"), ("P", "N"), ("N", "P"), ("+", "-"), ("-", "+"), ("_DP", "_DM"),
                 ("_DM", "_DP"), ("DP", "DM"), ("DM", "DP"), ("_H", "_L"), ("_L", "_H"))


def pair_halves(names):
    """nets whose differential partner exists among names (a name suffix alone is not enough: an active-low
    signal ending in _N has no _P partner)"""
    names = set(names)
    out = set()
    for n in names:
        base = n.split("/")[-1]
        pre = n[:len(n) - len(base)]
        for x, y in PAIR_SUFFIXES:
            m = re.match(rf"^(.*){re.escape(x)}(\d*|_[A-Za-z0-9]+)$", base)
            if m and m.group(1) and pre + m.group(1) + y + m.group(2) in names:
                out.add(n)
                break
    return out


def mst_edges(anchors):
    """anchors: one (n_i, 2) array per cluster. Returns [(ca, cb, pa, pb, dist)]: a minimum spanning tree of the
    clusters by their nearest anchor pair (Prim)"""
    K = len(anchors)
    if K < 2:
        return []
    P = np.concatenate(anchors)
    lab = np.concatenate([np.full(len(a), k) for k, a in enumerate(anchors)])
    starts = np.cumsum([0] + [len(a) for a in anchors])[:-1]
    best = np.full(K, np.inf)
    bfrom = np.zeros(K, int)             # index into P of the tree's nearest anchor
    bto = np.zeros(K, int)               # index into P of the cluster's anchor nearest the tree
    intree = np.zeros(K, bool)
    out = []
    cur = 0
    for _ in range(K - 1):
        intree[cur] = True
        A = anchors[cur]
        D = np.full(len(P), np.inf)
        arg = np.zeros(len(P), int)
        for q in range(len(A)):
            dq = np.hypot(P[:, 0] - A[q, 0], P[:, 1] - A[q, 1])
            better = dq < D
            D[better] = dq[better]
            arg[better] = starts[cur] + q
        per = np.minimum.reduceat(D, starts)
        idx = np.array([starts[k] + int(np.argmin(D[starts[k]:starts[k] + len(anchors[k])])) for k in range(K)])
        upd = (~intree) & (per < best)
        best[upd] = per[upd]
        bto[upd] = idx[upd]
        bfrom[upd] = arg[idx[upd]]
        cand = np.where(intree, np.inf, best)
        nxt = int(np.argmin(cand))
        out.append((int(lab[bfrom[nxt]]), nxt, tuple(P[bfrom[nxt]]), tuple(P[bto[nxt]]), float(best[nxt])))
        cur = nxt
    return out


# ---------------------------------------------------------------- board model (pcbnew)

class Rec:
    """one copper item (or hole, or edge) in mm"""
    __slots__ = ("kind", "net", "layers", "shape", "ext", "locked", "alive", "item", "uuid", "cluster", "new")

    def __init__(self, kind, net, layers, shape, ext, locked=True, item=None, uuid=""):
        self.kind, self.net, self.layers, self.shape, self.ext = kind, net, layers, shape, ext
        self.locked, self.item, self.uuid = locked, item, uuid
        self.alive, self.cluster, self.new = True, -1, False


class Index:
    def __init__(self, bucket=2.0):
        self.b = bucket
        self.cells = {}
        self.recs = []

    def add(self, r):
        self.recs.append(r)
        b = self.b
        for i in range(int(math.floor(r.ext[0] / b)), int(math.floor(r.ext[2] / b)) + 1):
            for j in range(int(math.floor(r.ext[1] / b)), int(math.floor(r.ext[3] / b)) + 1):
                self.cells.setdefault((i, j), []).append(r)
        return r

    def query(self, x0, y0, x1, y1):
        b = self.b
        seen = set()
        out = []
        for i in range(int(math.floor(x0 / b)), int(math.floor(x1 / b)) + 1):
            for j in range(int(math.floor(y0 / b)), int(math.floor(y1 / b)) + 1):
                for r in self.cells.get((i, j), ()):
                    if id(r) not in seen and r.alive:
                        seen.add(id(r))
                        if not (r.ext[2] < x0 or r.ext[0] > x1 or r.ext[3] < y0 or r.ext[1] > y1):
                            out.append(r)
        return out


def shape_vs_seg(shape, a, b):
    """distance from segment ab (centre line) to a shape's copper edge (0 when they overlap)"""
    k = shape[0]
    if k == "c":
        return max(0.0, seg_dist_pt(*a, *b, shape[1], shape[2]) - shape[3])
    if k == "s":
        return max(0.0, seg_seg_dist(a, b, (shape[1], shape[2]), (shape[3], shape[4])) - shape[5])
    edges = shape[1]
    d = min(seg_seg_dist(a, b, (e[0], e[1]), (e[2], e[3])) for e in edges)
    if d > 0:
        # wholly inside?
        ins = False
        x, y = a
        for ax, ay, bx, by in edges:
            if (ay > y) != (by > y) and x < ax + (y - ay) * (bx - ax) / (by - ay):
                ins = not ins
        if ins:
            return 0.0
    return d


def polyset_rings(ps):
    """[ring, ...] (mm) of a SHAPE_POLY_SET: every outline and hole (for even-odd tests)"""
    import pcbnew
    T = pcbnew.ToMM
    out = []
    for i in range(ps.OutlineCount()):
        chains = [ps.Outline(i)] + [ps.Hole(i, h) for h in range(ps.HoleCount(i))]
        for ch in chains:
            pts = [(T(ch.CPoint(q).x), T(ch.CPoint(q).y)) for q in range(ch.PointCount())]
            if len(pts) >= 3:
                out.append(pts)
    return out


def polyset_islands(ps):
    """[[outline, hole, ...], ...] per outline of a SHAPE_POLY_SET"""
    import pcbnew
    T = pcbnew.ToMM
    out = []
    for i in range(ps.OutlineCount()):
        chains = [ps.Outline(i)] + [ps.Hole(i, h) for h in range(ps.HoleCount(i))]
        rings = []
        for ch in chains:
            pts = [(T(ch.CPoint(q).x), T(ch.CPoint(q).y)) for q in range(ch.PointCount())]
            if len(pts) >= 3:
                rings.append(pts)
        if rings:
            out.append(rings)
    return out


def poly_shape(rings):
    return ("p", ring_edges(rings), rings_ext(rings))


def item_rings(item, layer, outside=True):
    import pcbnew
    ps = pcbnew.SHAPE_POLY_SET()
    item.TransformShapeToPolygon(ps, layer, 0, pcbnew.FromMM(0.005),
                                 pcbnew.ERROR_OUTSIDE if outside else pcbnew.ERROR_INSIDE)
    return polyset_rings(ps)


def uid(it):
    return it.m_Uuid.AsString()


class BoardModel:
    def __init__(self, b, a):
        import pcbnew
        self.pcbnew = pcbnew
        self.b, self.a = b, a
        T = pcbnew.ToMM
        self.T, self.F = T, pcbnew.FromMM
        ds = b.GetDesignSettings()
        ns = ds.m_NetSettings
        self.cu = list(b.GetEnabledLayers().CuStack())
        self.lname = {L: b.GetLayerName(L) for L in self.cu}
        self.lid = {v: k for k, v in self.lname.items()}
        # routing and plane layers
        plane_re = re.compile(a.plane_layer_re, re.I)
        used = {t.GetLayer() for t in b.GetTracks() if t.GetClass() in ("PCB_TRACK", "PCB_ARC")}
        if a.plane_layers:
            planes = {self.lid[n] for n in a.plane_layers.split(",") if n}
        else:
            planes = {L for L in self.cu if L not in (pcbnew.F_Cu, pcbnew.B_Cu) and
                      (b.GetLayerType(L) == pcbnew.LT_POWER or plane_re.search(self.lname[L]))}
        if a.layers:
            self.route = [self.lid[n] for n in a.layers.split(",") if n]
        else:
            self.route = [L for L in self.cu if L not in planes and (L in (pcbnew.F_Cu, pcbnew.B_Cu) or L in used)]
        self.planes = [L for L in self.cu if L not in self.route]
        # rules
        dflt = ns.GetDefaultNetclass()
        self.clr0 = a.clearance if a.clearance else max(T(ds.m_MinClearance), T(dflt.GetClearance()))
        self.hole_clr = a.hole_clearance if a.hole_clearance else T(ds.m_HoleClearance)
        self.h2h = a.hole_hole if a.hole_hole else T(ds.m_HoleToHoleMin)
        self.minw = T(ds.m_TrackMinWidth)
        self.netinfo = {}
        self.ncls = {}
        for name, ni in b.GetNetsByName().items():
            n = str(name)
            if ni.GetNetCode() <= 0:
                continue
            self.netinfo[n] = ni
            self.ncls[n] = ni.GetNetClassName()
        self.cls = {}
        for cname, nc in list(ns.GetNetclasses().items()) + [("Default", dflt)]:
            self.cls[str(cname)] = (T(nc.GetTrackWidth()), T(nc.GetClearance()), T(nc.GetViaDiameter()),
                                    T(nc.GetViaDrill()))
        # board outline
        ps = pcbnew.SHAPE_POLY_SET()
        b.GetBoardPolygonOutlines(ps, True)
        self.outline_rings = polyset_rings(ps)
        self.outline_edges = ring_edges(self.outline_rings)
        # BGA courtyards
        self.bga = []
        self.bga_rings = []
        for ref in filter(None, a.bga.split(",")):
            f = b.FindFootprintByReference(ref)
            if f is None:
                print(f"warning: --bga {ref}: no such footprint")
                continue
            cy = f.GetCourtyard(pcbnew.B_CrtYd if f.IsFlipped() else pcbnew.F_CrtYd)
            rings = polyset_rings(cy)
            if not rings:
                bb = f.GetBoundingBox(False)
                rings = [[(T(bb.GetX()), T(bb.GetY())), (T(bb.GetRight()), T(bb.GetY())),
                          (T(bb.GetRight()), T(bb.GetBottom())), (T(bb.GetX()), T(bb.GetBottom()))]]
            self.bga.append(poly_shape(rings))
            self.bga_rings.append(rings)
        # keep-outs: (layer ids or None for all, shape, tracks?, vias?)
        self.keepouts = []
        for spec in a.keepout:
            L, box = spec.split(":", 1)
            x0, y0, x1, y1 = map(float, box.split(","))
            rings = [[(x0, y0), (x1, y0), (x1, y1), (x0, y1)]]
            self.keepouts.append(({self.lid[L]}, poly_shape(rings), True, True))
        zones = list(b.Zones()) + [z for f in b.GetFootprints() for z in f.Zones()]
        for z in zones:
            if not z.GetIsRuleArea():
                continue
            nt, nv = z.GetDoNotAllowTracks(), z.GetDoNotAllowVias()
            if not (nt or nv):
                continue
            rings = polyset_rings(z.Outline())
            if rings:
                self.keepouts.append(({L for L in self.cu if z.IsOnLayer(L)}, poly_shape(rings), nt, nv))
        self.zones = [z for z in zones if not z.GetIsRuleArea()]
        self.buried = parse_buried(getattr(a, "buried_via", "") or "", self.cu, self.lid)
        self.idx = Index()
        self.build_records()

    # --- per net values
    def cls_of(self, net):
        return self.cls.get(self.ncls.get(net, "Default"), self.cls["Default"])

    def clr(self, net):
        return max(self.clr0, self.cls_of(net)[1])

    def width(self, net, kind):
        a = self.a
        if kind == "plane" and a.tie_width:
            return max(a.tie_width, self.minw)
        w = self.cls_of(net)[0]
        return max(w if w > 0 else (a.width or self.minw), self.minw)

    def via_size(self, net, small=False):
        a = self.a
        if small:
            return a.small_via
        if a.via:
            return a.via
        _, _, d, h = self.cls_of(net)
        return (d, h)

    # --- records
    def build_records(self):
        pcbnew, T = self.pcbnew, self.T
        b = self.b
        allcu = frozenset(self.cu)
        for t in b.GetTracks():
            c = t.GetClass()
            net = t.GetNetname()
            if c == "PCB_VIA":
                self.add_via_rec(t, net)
            elif c in ("PCB_TRACK", "PCB_ARC"):
                self.add_track_rec(t, net)
        for f in b.GetFootprints():
            for p in f.Pads():
                net = p.GetNetname()
                layers = [L for L in self.cu if p.IsOnLayer(L) and p.FlashLayer(L)]
                for L in layers:
                    rings = item_rings(p, L)
                    if rings:
                        sh = poly_shape(rings)
                        r = self.idx.add(Rec("pad", net, frozenset([L]), sh, sh[2], True, p, uid(p)))
                if p.HasHole() and p.GetDrillSize().x > 0:
                    q = p.GetPosition()
                    hr = T(max(p.GetDrillSize().x, p.GetDrillSize().y)) / 2
                    x, y = T(q.x), T(q.y)
                    self.idx.add(Rec("hole", net, allcu, ("c", x, y, hr), (x - hr, y - hr, x + hr, y + hr),
                                     True, p, uid(p)))
        for e in self.outline_edges:
            ext = (min(e[0], e[2]), min(e[1], e[3]), max(e[0], e[2]), max(e[1], e[3]))
            self.idx.add(Rec("edge", "", allcu, ("s", e[0], e[1], e[2], e[3], 0.0), ext))
        self.load_fills()

    def load_fills(self):
        """zone fills: other nets' pours on routing layers (obstacles), each net's islands on plane layers"""
        for r in self.idx.recs:
            if r.kind == "zone":
                r.alive = False
        self.plane_islands = {}             # net -> [(layer, rings)]
        for z in self.zones:
            net = z.GetNetname()
            for L in self.cu:
                if not z.IsOnLayer(L) or not z.HasFilledPolysForLayer(L):
                    continue
                fill = z.GetFilledPolysList(L)
                for rings in polyset_islands(fill):
                    sh = poly_shape(rings)
                    if L in self.route:
                        self.idx.add(Rec("zone", net, frozenset([L]), sh, sh[2], True, z, uid(z)))
                    else:
                        self.plane_islands.setdefault(net, []).append((L, rings, sh))

    def add_track_rec(self, t, net, new=False):
        T = self.T
        L = t.GetLayer()
        hw = T(t.GetWidth()) / 2
        if t.GetClass() == "PCB_ARC":
            pts = [t.GetStart(), t.GetMid(), t.GetEnd()]
            recs = []
            for p, q in zip(pts, pts[1:]):
                ax, ay, bx, by = T(p.x), T(p.y), T(q.x), T(q.y)
                # an arc's chord pieces: grow the half width by the sagitta bound
                sh = ("s", ax, ay, bx, by, hw + 0.05)
                recs.append(self.idx.add(Rec("track", net, frozenset([L]), sh, (min(ax, bx) - hw, min(ay, by) - hw,
                                             max(ax, bx) + hw, max(ay, by) + hw), t.IsLocked(), t, uid(t))))
            return recs
        ax, ay, bx, by = T(t.GetStart().x), T(t.GetStart().y), T(t.GetEnd().x), T(t.GetEnd().y)
        r = self.idx.add(Rec("track", net, frozenset([L]), ("s", ax, ay, bx, by, hw),
                             (min(ax, bx) - hw, min(ay, by) - hw, max(ax, bx) + hw, max(ay, by) + hw),
                             t.IsLocked(), t, uid(t)))
        r.new = new
        return [r]

    def add_via_rec(self, v, net, new=False):
        T = self.T
        q = v.GetPosition()
        x, y = T(q.x), T(q.y)
        hr = T(v.GetDrillValue()) / 2
        # a buried or blind via: copper and hole only on its span; a through via: hole on every layer
        span = frozenset(L for L in self.cu if v.IsOnLayer(L))
        hole = frozenset(self.cu) if v.GetViaType() == self.pcbnew.VIATYPE_THROUGH or not span else span
        rr = T(v.GetWidth(min(span, key=self.cu.index) if span else self.pcbnew.F_Cu)) / 2
        layers = frozenset(L for L in span if v.FlashLayer(L))
        r1 = self.idx.add(Rec("via", net, layers, ("c", x, y, rr), (x - rr, y - rr, x + rr, y + rr), v.IsLocked(),
                              v, uid(v)))
        r2 = self.idx.add(Rec("hole", net, hole, ("c", x, y, hr), (x - hr, y - hr, x + hr, y + hr),
                              v.IsLocked(), v, uid(v)))
        r1.new = r2.new = new
        return [r1, r2]

    # --- connectivity
    def clusters(self, nets=None):
        """uuid -> cluster id, cluster -> [items], cluster -> net, for the nets given (all by default)"""
        b = self.b
        b.BuildConnectivity()
        conn = b.GetConnectivity()
        items = [p for f in b.GetFootprints() for p in f.Pads()] + list(b.GetTracks())
        cid, members, cnet = {}, [], []
        for it in items:
            if it.GetNetCode() <= 0:
                continue
            net = it.GetNetname()
            if nets is not None and net not in nets:
                continue
            u = uid(it)
            if u in cid:
                continue
            k = len(members)
            cid[u] = k
            grp = [it]
            for o in connected_items(conn, it):
                if o.GetClass() == "ZONE":
                    continue
                uo = uid(o)
                if uo not in cid:
                    cid[uo] = k
                    grp.append(o)
            members.append(grp)
            cnet.append(net)
        return cid, members, cnet

    def anchors(self, grp):
        T = self.T
        pts = []
        for it in grp:
            c = it.GetClass()
            if c in ("PCB_TRACK", "PCB_ARC"):
                pts += [(T(it.GetStart().x), T(it.GetStart().y)), (T(it.GetEnd().x), T(it.GetEnd().y))]
            else:
                q = it.GetPosition()
                pts.append((T(q.x), T(q.y)))
        return np.array(pts, float).reshape(-1, 2)

    def unconnected(self):
        self.b.BuildConnectivity()
        return self.b.GetConnectivity().GetUnconnectedCount(False)


# ---------------------------------------------------------------- the router

class Router:
    def __init__(self, m, a):
        self.m, self.a = m, a
        self.g = a.grid
        self.vc = a.via_cost / a.grid
        self.turn = a.turn_cost / a.grid
        self.pref = {m.lid[s.split(":")[0]]: s.split(":")[1] for s in a.dir}
        self.group = None
        self.made = {}                  # uuid -> item: this run's new copper
        self.route_of = {}              # uuid -> number of the route that made it
        self.nroutes = 0

    def window(self, pts, win):
        x0 = min(p[0] for p in pts) - win
        y0 = min(p[1] for p in pts) - win
        x1 = max(p[0] for p in pts) + win
        y1 = max(p[1] for p in pts) + win
        return Frame(x0, y0, x1, y1, self.g)

    def route(self, net, kind, start_cl, goal_cl, pts, win, width, allow_vias, via, margin, soft=False,
              plane_drop=False):
        """route from cluster start_cl to cluster goal_cl (cluster ids of Rec.cluster) in a window round pts.
        Returns (runs [(layer, [(x, y), ...], [widths])], new vias [(x, y)], hits) or a reason string"""
        m, a, g = self.m, self.a, self.g
        fr = self.window(pts, win)
        if fr.cells > a.max_cells:
            return "window too big"
        layers = list(m.route)
        K = len(layers)
        ny, nx = fr.ny, fr.nx
        inbga = np.zeros((ny, nx), bool)
        for sh in m.bga:
            r = inside_mask(fr, sh, depth=0.0)
            if r is not None:
                inbga[r[0], r[1]] |= r[2]
        anybga = bool(inbga.any())
        bw = a.bga_width if a.bga_width else width
        bclr = a.bga_clearance if a.bga_clearance else None
        my = m.clr(net)
        vd, vh = via
        vr, vhr = vd / 2, vh / 2
        edge_block_t = outline_blocked(fr, m.outline_edges, a.edge + width / 2 + margin)
        blocked = [edge_block_t.copy() for _ in layers]
        # new vias: (via radius, hole radius, clearance or None for the nets' own) per kind of site. Outside the
        # BGA courtyards the net's via; inside them none, or the --bga-via at the BGA clearance where it is given
        # a site kind: (via radius, hole radius, clearance or None, copper layers it is on or None for all)
        vkinds = [(vr, vhr, None, None)]
        if a.bga_via and anybga:
            vkinds.append((a.bga_via[0] / 2, a.bga_via[1] / 2, bclr, None))
        lk = {L: k for k, L in enumerate(layers)}
        bspans = []                     # (index in vkinds, span, routing layer indices in the span)
        if allow_vias:
            for sp in m.buried:
                ks = {lk[L] for L in sp[4] if L in lk}
                if len(ks) > 1:
                    bspans.append((len(vkinds), sp, ks))
                    vkinds.append((sp[0] / 2, sp[1] / 2, None, sp[4]))
        voks = []
        for kvr, _, _, _ in vkinds:
            voks.append(~outline_blocked(fr, m.outline_edges, a.edge + kvr + margin) if allow_vias
                        else np.zeros((ny, nx), bool))

        def via_block(shape, reach_of, on=None):
            """clear the via sites near a shape on copper layers `on` (None: all); reach_of(via radius, hole
            radius, clearance) -> reach. A buried kind is cleared only where its span meets `on`."""
            if not allow_vias:
                return
            for q, (kvr, kvhr, kclr, span) in enumerate(vkinds):
                if span is not None and on is not None and not (span & on):
                    continue
                nm = near_mask(fr, shape, reach_of(kvr, kvhr, kclr) + margin)
                if nm is not None:
                    voks[q][nm[0], nm[1]] &= ~nm[2]
        for Ls, sh, nt, nv in m.keepouts:
            r = inside_mask(fr, sh, depth=0.0)
            if r is None:
                continue
            si, sj, ins = r
            rt = near_mask(fr, sh, width / 2 + margin)
            for k, L in enumerate(layers):
                if L in Ls and nt and rt is not None:
                    blocked[k][rt[0], rt[1]] |= rt[2]
            if nv:
                via_block(sh, lambda kvr, kvhr, kclr: kvr, frozenset(Ls))
        x0, y0 = fr.x0, fr.y0
        x1, y1 = x0 + nx * g, y0 + ny * g
        recs = m.idx.query(x0 - 1, y0 - 1, x1 + 1, y1 + 1)
        startm = [np.zeros((ny, nx), bool) for _ in layers]
        goalm = [np.zeros((ny, nx), bool) for _ in layers]
        freevia = [np.zeros((ny, nx), bool) for _ in layers]
        soft_recs = []
        cross = re.compile(a.cross_pours) if a.cross_pours else None
        for r in recs:
            if r.kind == "edge":
                continue
            if r.net == net and r.kind != "hole":
                if r.kind == "zone":
                    continue
                # own copper: start, goal, free layer changes; no new via in an SMD pad or on a via
                ins = inside_mask(fr, r.shape)
                if ins is not None:
                    si, sj, msk = ins
                    thru = r.kind == "via" or (r.kind == "pad" and r.item is not None and r.item.HasHole())
                    rc = self.find(r.cluster) if r.cluster != -1 else -1
                    for L in r.layers:
                        k = lk.get(L)
                        if k is None:
                            continue
                        if rc == start_cl:
                            startm[k][si, sj] |= msk
                        elif rc == goal_cl:
                            goalm[k][si, sj] |= msk
                        if thru:
                            freevia[k][si, sj] |= msk       # copper on this layer: a free layer change
                if r.kind == "pad":
                    via_block(r.shape, lambda kvr, kvhr, kclr: kvr, r.layers)   # no new via in or touching an own pad
                continue
            if r.kind == "hole":
                if soft and r.item is not None and r.item.GetClass() == "PCB_VIA" and self.movable(r):
                    continue                    # a movable via's hole: its via record stands for it
                # holes: tracks keep the hole clearance; a new via keeps hole to hole (own net too)
                own = r.net == net
                via_block(r.shape, lambda kvr, kvhr, kclr: m.h2h + kvhr if own else
                          max(m.h2h + kvhr, m.hole_clr + kvr), r.layers)
                if r.net != net:
                    nm = near_mask(fr, r.shape, m.hole_clr + width / 2 + margin)
                    if nm is not None:
                        for k, L in enumerate(layers):
                            if L in r.layers:               # a buried via's hole is only on its span
                                blocked[k][nm[0], nm[1]] |= nm[2]
                continue
            if r.kind == "zone":
                if cross is not None and cross.search(r.net):
                    continue
            if soft and r.kind in ("track", "via") and self.movable(r):
                soft_recs.append(r)
                continue
            c2 = max(my, m.clr(r.net)) if r.net else my
            reach = (inbga, (bclr if bclr is not None else c2) + bw / 2 + margin, c2 + width / 2 + margin) \
                if anybga else c2 + width / 2 + margin
            on = [k for k, L in enumerate(layers) if L in r.layers]
            if on:
                nm = near_mask(fr, r.shape, reach)
                if nm is not None:
                    for k in on:
                        blocked[k][nm[0], nm[1]] |= nm[2]
            if r.kind != "zone":
                via_block(r.shape, lambda kvr, kvhr, kclr: max((kclr if kclr is not None else c2) + kvr,
                                                               m.hole_clr + kvhr), r.layers)
        via_ok = voks[0] & ~inbga
        if a.bga_via and anybga:
            via_ok |= voks[1] & inbga
        bok = [(voks[q] & ~inbga, sp, ks) for q, sp, ks in bspans]      # buried vias: outside BGA courtyards
        # tracks inside a BGA courtyard are written narrow; a clearance halo was drawn for that width there
        drop = None
        if plane_drop and allow_vias:
            dm = np.zeros((ny, nx), bool)
            for L, rings, sh in m.plane_islands.get(net, ()):
                if sh[2][2] < x0 or sh[2][0] > x1 or sh[2][3] < y0 or sh[2][1] > y1:
                    continue
                if not self.island_ok(net, L, sh):
                    continue
                r = inside_mask(fr, sh, depth=vr + 0.05)
                if r is not None:
                    dm[r[0], r[1]] |= r[2]
            drop = (dm & via_ok).astype(np.uint8).tobytes() if dm.any() else None
        frees = []
        for k in range(K):
            f = ~blocked[k]
            frees.append(f)
        st = [(k, int(c)) for k in range(K) for c in np.flatnonzero(startm[k] & frees[k])]
        if not st:
            return "start end boxed in (no free cell on its copper)"
        gl_any = any((goalm[k] & frees[k]).any() for k in range(K))
        if not gl_any and drop is None:
            return "goal end boxed in (no free cell on its copper)"
        # the start's own cells are not goals
        gbytes = [(goalm[k] & frees[k] & ~startm[k]).astype(np.uint8).tobytes() for k in range(K)]
        box = None
        if drop is None:
            ii, jj = np.nonzero(np.any([goalm[k] & frees[k] for k in range(K)], axis=0))
            box = (int(ii.min()), int(jj.min()), int(ii.max()), int(jj.max()))
        fb = [f.astype(np.uint8).tobytes() for f in frees]
        vf = via_ok.astype(np.uint8).tobytes()
        fv = [f.astype(np.uint8).tobytes() for f in freevia]
        pref = [self.pref.get(L) for L in layers]
        bvc = (a.buried_via_cost if getattr(a, "buried_via_cost", None) is not None else a.via_cost) / g
        bv = [(msk.astype(np.uint8).tobytes(), ks, bvc) for msk, _, ks in bok if msk.any()] or None
        path, dropped = astar(fb, vf, fv, gbytes, ny, nx, st, self.vc, drop=drop, box=box, turn=self.turn,
                              pref=pref, pref_cost=a.dir_cost, right=a.right_cost / g, bvias=bv)
        if not path:
            reach_s = astar.settled
            back, _ = astar(fb, vf, fv, [(startm[k] & frees[k]).astype(np.uint8).tobytes() for k in range(K)], ny,
                            nx, [(k, int(c)) for k in range(K) for c in np.flatnonzero(goalm[k] & frees[k])][:20000],
                            self.vc, bvias=bv) if gl_any else (None, False)
            reach_g = astar.settled if gl_any else 0
            if a.debug:
                fx = [int((goalm[k] & frees[k]).sum()) for k in range(K)]
                print(f"    {net}: grid {nx}x{ny}x{K}, start cells {len(st)}, goal cells {fx}, via sites "
                      f"{int(via_ok.sum())}, reached {astar.settled} states; start at "
                      f"{[fr.xy(c) for _, c in st[:1]]} on {[m.lname[layers[k]] for k in {k for k, _ in st}]}",
                      flush=True)
            if gl_any and min(reach_s, reach_g) < 0.05 * K * nx * ny:
                return f"walled in at the {'start' if reach_s <= reach_g else 'goal'} end " \
                       f"({min(reach_s, reach_g)} cells reachable)"
            return "no path in the window"
        # runs per layer
        runs, new_vias = [], []
        cur, cells = path[0][0], []
        for k, c in path:
            if k != cur:
                if len(cells) >= 1:
                    runs.append((cur, cells))
                if not (fv[cur][c] and fv[k][c]):
                    # the via the search used: through unless a buried one in a span holding both layers is cheaper
                    # (or the only one that fits)
                    pick = None
                    if bv:
                        i_, j_ = divmod(c, nx)
                        for msk, sp, ks in bok:
                            if msk[i_, j_] and cur in ks and k in ks and (not vf[c] or bvc < self.vc):
                                if pick is None or len(sp[4]) < len(pick[4]):
                                    pick = sp
                    new_vias.append(BVia(fr.xy(c), pick) if pick is not None else fr.xy(c))
                cur, cells = k, [c]
            else:
                cells.append(c)
        runs.append((cur, cells))
        if dropped:
            new_vias.append(fr.xy(path[-1][1]))
        flag = inbga.ravel()
        out = []
        for k, cells in runs:
            if len(cells) < 2:
                continue
            pts_ = simplify(cells, nx, free=fb[k], flag=flag)
            seg = []
            for p, q in zip(pts_, pts_[1:]):
                lc = line_cells(p, q, nx) or [p, q]
                seg.append(bw if any(flag[c] for c in lc) else width)
            out.append((layers[k], [fr.xy(c) for c in pts_], seg))
        hits = []
        if soft:
            hits = self.hits(soft_recs, out, new_vias, net, width, via, margin)
        return out, new_vias, hits

    def movable(self, r):
        """an unlocked track of a slow net (not a plane, power, pair, skipped or new-run net); with --rip-power also
        an unlocked track or via of a power net (never a plane net's)"""
        if r.locked or r.new or not r.net:
            return False
        k = self.kind_of.get(r.net)
        if r.kind == "track" and k == "signal":
            return True
        return bool(self.a.rip_power) and k == "power" and r.kind in ("track", "via", "hole")

    def in_bga(self, p):
        return any(point_in_rings(rg, *p) for rg in self.m.bga_rings)

    def via_at(self, p, via):
        """the size of a new via at p: a buried via's own, --bga-via inside a --bga courtyard (when given), else via"""
        if isinstance(p, BVia):
            return p.span[0], p.span[1]
        if self.a.bga_via and self.in_bga(p):
            return self.a.bga_via
        return via

    def hits(self, soft_recs, runs, vias, net, width, via, margin):
        m = self.m
        out = []
        for r in soft_recs:
            c2 = max(m.clr(net), m.clr(r.net))
            bad = False
            for L, pts, ws in runs:
                if L not in r.layers:
                    continue
                for (p, q), w in zip(zip(pts, pts[1:]), ws):
                    if shape_vs_seg(r.shape, p, q) < c2 + w / 2 - EPS:
                        bad = True
                        break
                if bad:
                    break
            if not bad:
                for v in vias:
                    if isinstance(v, BVia) and not (v.span[4] & r.layers):
                        continue                # a buried via clears copper only on its span
                    vd, vh = self.via_at(v, via)
                    # a new via clears copper on every layer, and a movable via's hole too
                    if shape_vs_seg(r.shape, v, v) < max(c2 + vd / 2, m.hole_clr + vh / 2) - EPS:
                        bad = True
                        break
            if bad:
                out.append(r)
        return out

    def island_ok(self, net, L, sh):
        """a plane island that holds copper of the net's main cluster (a via or through hole into it)"""
        key = (net, L, id(sh))
        if key in self.island_cache:
            return self.island_cache[key]
        main = self.main_cluster.get(net)
        ok = False
        ext = sh[2]
        for r in self.m.idx.query(*ext):
            if r.net == net and (r.kind == "via" or (r.kind == "pad" and r.item is not None and r.item.HasHole())):
                if main is not None and self.find(r.cluster) != self.find(main):
                    continue
                x = (r.ext[0] + r.ext[2]) / 2
                y = (r.ext[1] + r.ext[3]) / 2
                ins = False
                for ax, ay, bx, by in sh[1]:
                    if (ay > y) != (by > y) and x < ax + (y - ay) * (bx - ax) / (by - ay):
                        ins = not ins
                if ins:
                    ok = True
                    break
        self.island_cache[key] = ok
        return ok

    def exact_ok(self, net, runs, vias, via, margin_used):
        """every new piece against the exact shapes: other nets' copper (class clearance, BGA neck-down), holes,
        the edge"""
        m, a = self.m, self.a
        my = m.clr(net)
        in_bga = self.in_bga
        for L, pts, ws in runs:
            for (p, q), w in zip(zip(pts, pts[1:]), ws):
                bga = in_bga(p) or in_bga(q) or in_bga(((p[0] + q[0]) / 2, (p[1] + q[1]) / 2))
                ext = (min(p[0], q[0]) - 1, min(p[1], q[1]) - 1, max(p[0], q[0]) + 1, max(p[1], q[1]) + 1)
                for r in m.idx.query(*ext):
                    if r.kind == "edge":
                        if shape_vs_seg(r.shape, p, q) < a.edge + w / 2 - EPS:
                            return f"edge at ({p[0]:.2f}, {p[1]:.2f})"
                        continue
                    if r.kind == "hole":
                        if L not in r.layers:
                            continue            # a buried via's hole is only on its span
                        if r.net != net and shape_vs_seg(r.shape, p, q) < m.hole_clr + w / 2 - EPS:
                            return f"hole at ({p[0]:.2f}, {p[1]:.2f})"
                        continue
                    if r.net == net or L not in r.layers:
                        continue
                    if r.kind == "zone" and a.cross_pours and re.search(a.cross_pours, r.net):
                        continue
                    c2 = max(my, m.clr(r.net)) if r.net else my
                    if bga and a.bga_clearance:
                        c2 = a.bga_clearance
                    if shape_vs_seg(r.shape, p, q) < c2 + w / 2 - EPS:
                        return f"{r.kind} of {r.net or 'no net'} on {m.lname[L]} at ({p[0]:.2f}, {p[1]:.2f})"
                if not point_in_rings(m.outline_rings, *p):
                    return f"outside the outline at ({p[0]:.2f}, {p[1]:.2f})"
        for v in vias:
            vd, vh = self.via_at(v, via)
            vr, vhr = vd / 2, vh / 2
            span = v.span[4] if isinstance(v, BVia) else None
            vbga = span is None and a.bga_via and in_bga(v)
            ext = (v[0] - 1.5, v[1] - 1.5, v[0] + 1.5, v[1] + 1.5)
            if not point_in_rings(m.outline_rings, *v):
                return "via outside the outline"
            if span is not None:
                if in_bga(v):
                    return "buried via inside a BGA courtyard"
                for Ls, sh, nt, nv in m.keepouts:
                    if nv and Ls & span and shape_vs_seg(sh, v, v) < vr - EPS:
                        return "buried via in a keep-out"
            for r in m.idx.query(*ext):
                if span is not None and r.kind != "edge" and not (r.layers & span):
                    continue                    # a buried via: copper and hole only on its span
                d = shape_vs_seg(r.shape, v, v)
                if r.kind == "edge":
                    if d < a.edge + vr - EPS:
                        return "via near the edge"
                elif r.kind == "hole":
                    if d < m.h2h + vhr - EPS:
                        return "via hole to hole"
                    if r.net != net and d < m.hole_clr + vr - EPS:
                        return "via to hole"
                elif r.net != net and r.kind != "zone":
                    c2 = max(my, m.clr(r.net)) if r.net else my
                    if vbga and a.bga_clearance:
                        c2 = a.bga_clearance
                    if d < max(c2 + vr, m.hole_clr + vhr) - EPS:
                        return f"via to {r.kind} of {r.net or 'no net'}"
        return None

    # --- writing
    def own_group(self):
        if self.group is None:
            pcbnew = self.m.pcbnew
            for g in self.m.b.Groups():
                if g.GetName() == "hop_router":
                    self.group = g
                    break
            else:
                self.group = pcbnew.PCB_GROUP(self.m.b)
                self.group.SetName("hop_router")
                self.m.b.Add(self.group)
        return self.group

    def write(self, net, runs, vias, via, cluster):
        m = self.m
        pcbnew, F = m.pcbnew, m.F
        b = m.b
        ni = m.netinfo[net]
        g = self.own_group()
        made = []
        self.nroutes += 1
        for L, pts, ws in runs:
            for (p, q), w in zip(zip(pts, pts[1:]), ws):
                t = pcbnew.PCB_TRACK(b)
                t.SetStart(pcbnew.VECTOR2I(F(p[0]), F(p[1])))
                t.SetEnd(pcbnew.VECTOR2I(F(q[0]), F(q[1])))
                t.SetWidth(F(w))
                t.SetLayer(L)
                t.SetNet(ni)
                b.Add(t)
                g.AddItem(t)
                made.append(t)
                self.made[uid(t)] = t
                self.route_of[uid(t)] = self.nroutes
                for r in m.add_track_rec(t, net, new=True):
                    r.cluster = cluster
        for v in vias:
            vd, vh = self.via_at(v, via)
            o = pcbnew.PCB_VIA(b)
            o.SetPosition(pcbnew.VECTOR2I(F(v[0]), F(v[1])))
            if isinstance(v, BVia):
                o.SetViaType(pcbnew.VIATYPE_BURIED)
                o.SetLayerPair(v.span[2], v.span[3])
            else:
                o.SetViaType(pcbnew.VIATYPE_THROUGH)
            o.SetWidth(F(vd))
            o.SetDrill(F(vh))
            o.SetNet(ni)
            b.Add(o)
            g.AddItem(o)
            made.append(o)
            self.made[uid(o)] = o
            self.route_of[uid(o)] = self.nroutes
            for r in m.add_via_rec(o, net, new=True):
                r.cluster = cluster
        return made

    def delete(self, items):
        """take items off the board for good (group.RemoveItem then board.Delete; board.Remove corrupts the board
        object in KiCad 10). Their records die."""
        m = self.m
        dead = {uid(it) for it in items}
        for u in dead:
            self.made.pop(u, None)
        for r in m.idx.recs:
            if r.uuid in dead and r.kind in ("track", "via", "hole"):
                r.alive = False
        for it in items:
            grp = it.GetParentGroup()
            if grp is not None:
                grp.RemoveItem(it)
            m.b.Delete(it)

    # --- union-find over cluster ids
    def find(self, c):
        p = self.parent
        while p.get(c, c) != c:
            p[c] = p.get(p[c], p[c])
            c = p[c]
        return c

    def union(self, a_, b_):
        ra, rb = self.find(a_), self.find(b_)
        if ra != rb:
            self.parent[ra] = rb
        return rb


AWAY = 1000.0      # mm: where items taken up for a trial wait (net cleared and moved: connectivity ignores neither alone)


def classify(m, a, net, pairs):
    """'skip:<why>', 'pair', 'plane', 'power' or 'signal'"""
    cls = m.ncls.get(net, "Default")
    if a.only and not re.search(a.only, net):
        return "skip:not --only"
    if a.skip and re.search(a.skip, net):
        return "skip:--skip"
    if a.skip_class and re.search(a.skip_class, cls):
        return f"skip:class {cls}"
    if net in pairs and not (a.pair_halves and re.search(a.pair_halves, net)):
        return "pair"
    if net in m.plane_nets:
        return "plane"
    if re.search(a.power_classes, cls, re.I) or net.split("/")[-1].startswith("+"):
        return "power"
    return "signal"


def zone_islands(b):
    """(net, layer name) -> number of filled zone islands that hold a pad or via of the zone's net. A track or
    a via's clearance can cut a pour in two while the open count barely moves (knowledge/routing_completion.md)."""
    import pcbnew
    T = pcbnew.ToMM
    pts = {}
    for t in b.GetTracks():
        if t.GetClass() == "PCB_VIA":
            pts.setdefault((t.GetNetname(), None), []).append((T(t.GetPosition().x), T(t.GetPosition().y)))
    for f in b.GetFootprints():
        for p in f.Pads():
            for L in b.GetEnabledLayers().CuStack():
                if p.IsOnLayer(L):
                    pts.setdefault((p.GetNetname(), L), []).append((T(p.GetPosition().x), T(p.GetPosition().y)))
    out = {}
    for z in b.Zones():
        if z.GetIsRuleArea():
            continue
        net = z.GetNetname()
        for L in b.GetEnabledLayers().CuStack():
            if not z.IsOnLayer(L) or not z.HasFilledPolysForLayer(L):
                continue
            P = np.array(pts.get((net, None), []) + pts.get((net, L), []), float).reshape(-1, 2)
            for rings in polyset_islands(z.GetFilledPolysList(L)):
                x0, y0, x1, y1 = rings_ext(rings)
                Q = P[(P[:, 0] >= x0) & (P[:, 0] <= x1) & (P[:, 1] >= y0) & (P[:, 1] <= y1)]
                if len(Q) and points_inside(ring_edges(rings), Q).any():
                    key = (net, b.GetLayerName(L))
                    out[key] = out.get(key, 0) + 1
    return out


def guard_islands(R, m, b, base, rounds=10):
    """while a zone has more islands holding a pad or via than at the start: find, by bisection over this run's
    routes with copper inside that zone's box, a route whose removal lowers the count, and take it up again.
    Returns [(net, route number)] of the routes taken up"""
    import pcbnew
    taken = []

    def detach(items):
        store = {}
        for it in items:
            store[uid(it)] = it.GetNetCode()
            it.SetNetCode(0)
            it.Move(pcbnew.VECTOR2I(pcbnew.FromMM(AWAY), 0))
        return store

    def attach(items, store):
        for it in items:
            it.Move(pcbnew.VECTOR2I(-pcbnew.FromMM(AWAY), 0))
            it.SetNetCode(store[uid(it)])

    def count(key):
        pcbnew.ZONE_FILLER(b).Fill(b.Zones())
        return zone_islands(b).get(key, 0)
    for _ in range(rounds):
        now = zone_islands(b)
        split = sorted(k for k, v in now.items() if v > base.get(k, 0))
        if not split:
            break
        key = split[0]
        net, lname = key
        L = m.lid[lname]
        boxes = [z.GetBoundingBox() for z in b.Zones() if z.GetNetname() == net and z.IsOnLayer(L)]
        cand = {}
        for it in R.made.values():
            if it.GetNetname() == net or not (it.GetClass() == "PCB_VIA" or it.GetLayer() == L):
                continue
            if any(bx.Intersects(it.GetBoundingBox()) for bx in boxes):
                cand.setdefault(R.route_of.get(uid(it), 0), []).append(it)
        nets = sorted(cand)
        cur = now[key]
        culprit = None
        while nets:
            if len(nets) == 1:
                items = cand[nets[0]]
                st = detach(items)
                if count(key) < cur:
                    culprit = nets[0]
                attach(items, st)
                break
            half = nets[:len(nets) // 2]
            items = [it for n in half for it in cand[n]]
            st = detach(items)
            ok = count(key) < cur
            attach(items, st)
            nets = half if ok else nets[len(nets) // 2:]
        if culprit is None:
            print(f"zone islands of {net} on {lname}: {base.get(key, 0)} -> {now[key]}; no single route lowers it "
                  f"(left for a person)")
            break
        who = cand[culprit][0].GetNetname()
        print(f"zone islands of {net} on {lname}: {base.get(key, 0)} -> {now[key]}; a new route of {who} cut it "
              f"and is taken up again")
        R.delete([it for u, it in list(R.made.items()) if R.route_of.get(u) == culprit])   # the whole route
        taken.append((who, culprit))
    pcbnew.ZONE_FILLER(b).Fill(b.Zones())
    return taken


def opens_by_net(m, cid=None):
    cid, members, cnet = m.clusters() if cid is None else cid
    out = {}
    for n in cnet:
        out[n] = out.get(n, 0) + 1
    return {n: k - 1 for n, k in out.items()}


def end_summaries(m, members, ks):
    """cluster -> (points (n, 2), [end record per point], escape) for the clusters ks, taken before routing (items
    taken up later are deleted, and a deleted pcbnew item must not be touched again). An end record names what the
    end is: a pad (ref.pad) with its copper layers, a track end with its layer, or a via; escape is whether the
    cluster holds a via or a through-hole pad (an island without one is stuck on its layer)"""
    T = m.T
    out = {}
    for k in ks:
        pts, recs, escape = [], [], False
        for it in members[k]:
            c = it.GetClass()
            if c == "PAD":
                q = it.GetPosition()
                fp = it.GetParentFootprint()
                thru = it.HasHole() and it.GetDrillSize().x > 0
                escape |= thru
                pts.append((T(q.x), T(q.y)))
                recs.append({"item": "pad", "pad": f"{fp.GetReference() if fp else '?'}.{it.GetNumber()}",
                             "layer": [m.lname[L] for L in m.cu if it.IsOnLayer(L)] if thru else
                             [m.lname[L] for L in m.cu if it.IsOnLayer(L) and it.FlashLayer(L)]})
            elif c == "PCB_VIA":
                q = it.GetPosition()
                escape = True
                pts.append((T(q.x), T(q.y)))
                recs.append({"item": "via", "layer": [m.lname[L] for L in m.cu if it.IsOnLayer(L)]})
            elif c in ("PCB_TRACK", "PCB_ARC"):
                for q in (it.GetStart(), it.GetEnd()):
                    pts.append((T(q.x), T(q.y)))
                    recs.append({"item": "track", "layer": [m.lname.get(it.GetLayer(), str(it.GetLayer()))]})
        out[k] = (np.array(pts, float).reshape(-1, 2), recs, escape)
    return out


def end_record(summ, k, p):
    """the end of cluster k nearest point p, as a JSON-ready dict (pads preferred within 0.01 mm)"""
    if k not in summ:
        return None
    P, recs, escape = summ[k]
    rec = {"x": round(float(p[0]), 4), "y": round(float(p[1]), 4), "escape": bool(escape)}
    if len(P):
        d = np.hypot(P[:, 0] - p[0], P[:, 1] - p[1])
        near = np.flatnonzero(d <= d.min() + 0.01)
        q = next((int(i) for i in near if recs[i]["item"] == "pad"), int(near[0]))
        rec.update(recs[q])
    return rec


def reason_of(msg):
    """(reason category, blocked end 'a' / 'b' / None) of a result line; the start of a route is end a"""
    blocked = None
    if "boxed in" in msg or "walled in" in msg:
        blocked = "a" if "start" in msg else ("b" if "goal" in msg else None)
    for key, cat in (("boxed in", "boxed in"), ("walled in", "walled in"), ("no path", "no path"),
                     ("exact check", "exact check"), ("window too big", "window too big"),
                     ("time limit", "time limit"), ("cut a pour", "taken up: cut a pour"),
                     ("net worse", "taken up: net worse"), ("joined by", "joined"), ("closed", "closed"),
                     ("left alone", "left alone")):
        if key in msg:
            return cat, blocked
    return msg.split(":")[0], blocked


def parse_via(s):
    d, h = s.split("/")
    return (float(d), float(h))


class BVia(tuple):
    """a new buried via at (x, y): .span = (d, h, top layer id, bottom layer id, frozenset of copper layer ids)"""

    def __new__(cls, xy, span):
        o = tuple.__new__(cls, xy)
        o.span = span
        return o


def parse_buried(spec, cu, lid):
    """'D/H:LA-LB[,...]' -> [(d, h, top, bottom, frozenset of copper layers in the span)]; cu: the copper stack
    (top to bottom), lid: layer name -> id. Layer names may hold '-': every split is tried."""
    out = []
    for part in filter(None, (x.strip() for x in spec.split(","))):
        size, names = part.split(":", 1)
        d, h = parse_via(size)
        pair = None
        for i, ch in enumerate(names):
            if ch == "-" and names[:i] in lid and names[i + 1:] in lid:
                pair = (lid[names[:i]], lid[names[i + 1:]])
                break
        if pair is None:
            raise SystemExit(f"--buried-via {part}: want D/H:LAYERA-LAYERB with two copper layer names")
        ia, ib = sorted(cu.index(L) for L in pair)
        if ia == ib:
            raise SystemExit(f"--buried-via {part}: the two layers are the same")
        if ia == 0 or ib == len(cu) - 1:
            raise SystemExit(f"--buried-via {part}: a span that reaches an outer layer is a blind via (not supported)")
        out.append((d, h, cu[ia], cu[ib], frozenset(cu[ia:ib + 1])))
    return out


def build_args(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("board")
    ap.add_argument("out")
    ap.add_argument("--drc", help="kicad-cli DRC JSON: route only the open pairs it lists")
    ap.add_argument("--layers", default="", help="routing layers, comma separated names (default: see above)")
    ap.add_argument("--plane-layers", default="", help="layers that are planes (no new tracks)")
    ap.add_argument("--plane-layer-re", default=r"gnd|pwr|power|plane|vcc|vdd|vss",
                    help="inner layer names that mark a plane layer (default %(default)s)")
    ap.add_argument("--plane-nets", default="", help="regex of plane nets (default: a filled zone on a plane layer)")
    ap.add_argument("--kinds", default="power,signal,plane", help="what to route, in this order")
    ap.add_argument("--only", default="", help="route only nets matching this regex")
    ap.add_argument("--skip", default="", help="leave nets matching this regex alone")
    ap.add_argument("--skip-class", default="", help="leave nets of net classes matching this regex alone")
    ap.add_argument("--pair-halves", default="", help="route these pair halves alone (regex)")
    ap.add_argument("--power-classes", default=r"pow|pwr|supply|rail", help="net classes routed as power")
    ap.add_argument("--width", type=float, default=0.0, help="track width where the net class gives none")
    ap.add_argument("--tie-width", type=float, default=0.2, help="plane-pad tie width (0: the class width)")
    ap.add_argument("--clearance", type=float, default=0.0, help="board clearance (default: the project's)")
    ap.add_argument("--hole-clearance", type=float, default=0.0)
    ap.add_argument("--hole-hole", type=float, default=0.0)
    ap.add_argument("--edge", type=float, default=0.5, help="copper to board edge, mm")
    ap.add_argument("--bga", default="", help="REF,REF: BGA courtyards (neck-down inside, no new vias)")
    ap.add_argument("--bga-width", type=float, default=0.0)
    ap.add_argument("--bga-clearance", type=float, default=0.0)
    ap.add_argument("--bga-via", type=parse_via, default=None, metavar="D/H",
                    help="allow new vias of this size inside the --bga courtyards, at --bga-clearance (only where "
                         "the board's rules allow that via there)")
    ap.add_argument("--keepout", action="append", default=[], metavar="LAYER:x0,y0,x1,y1",
                    help="no new track on that layer and no new via in the box (repeatable)")
    ap.add_argument("--cross-pours", default="", help="regex: nets whose pours on routing layers a track may cross")
    ap.add_argument("--vias", action="store_true", help="allow new vias (layer changes, plane drops)")
    ap.add_argument("--via", type=parse_via, default=None, metavar="D/H", help="new via size (default: net class)")
    ap.add_argument("--small-via", type=parse_via, default=None, metavar="D/H", help="tried when --via fails")
    ap.add_argument("--via-cost", type=float, default=1.5, help="mm of track a new via is worth")
    ap.add_argument("--buried-via", default="", metavar="D/H:LAYERA-LAYERB[,...]",
                    help="allow buried vias of that size between these inner layers (the board's rules must allow "
                         "blind/buried vias; the tool does not change them)")
    ap.add_argument("--buried-via-cost", type=float, default=None,
                    help="mm of track a new buried via is worth (default --via-cost)")
    ap.add_argument("--turn-cost", type=float, default=0.1, help="mm per 45 degrees of bend")
    ap.add_argument("--right-cost", type=float, default=0.3, help="extra mm for a 90-degree (unmitred) corner")
    ap.add_argument("--dir", action="append", default=[], metavar="LAYER:h|v", help="preferred direction")
    ap.add_argument("--dir-cost", type=float, default=0.3, help="extra cost of a move across the preferred direction")
    ap.add_argument("--grid", type=float, default=0.05)
    ap.add_argument("--margin", type=float, default=0.02, help="mm over the clearances, for the grid")
    ap.add_argument("--win", type=float, default=2.0, help="search window round the ends, mm (retried 3x)")
    ap.add_argument("--tie-win", type=float, default=3.0, help="window round a plane pad for its tie, mm")
    ap.add_argument("--max", type=float, default=50.0, help="longest open connection to try, mm")
    ap.add_argument("--min", type=float, default=0.0)
    ap.add_argument("--max-cells", type=float, default=2.5e6, help="largest search window, cells")
    ap.add_argument("--neck", type=float, default=0.0, metavar="W",
                    help="a power route with no path at its class width is tried W wide (listed)")
    ap.add_argument("--neck-max", type=float, default=3.0, help="--neck only up to this length, mm")
    ap.add_argument("--ripup", action="store_true",
                    help="then route each still-open signal through unlocked slow-net tracks, take those up and "
                         "route them again; kept only where the board's open count falls")
    ap.add_argument("--rip-power", action="store_true",
                    help="with --ripup: unlocked tracks and vias of power nets (not plane nets) may be taken up "
                         "too, and power connections may be ripped for; re-laid at their class width and via, kept "
                         "only where the open count falls and no taken-up net has more opens")
    ap.add_argument("--rip-tracks", type=int, default=8)
    ap.add_argument("--rip-nets", type=int, default=2)
    ap.add_argument("--strip-own", action="store_true", help="first remove the copper of earlier runs (its group)")
    ap.add_argument("--no-fill", action="store_true", help="do not refill zones first and last")
    ap.add_argument("--time-limit", type=float, default=0.0, help="stop starting new routes after this many s")
    ap.add_argument("--report", help="write the per-connection results as JSON")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--debug", action="store_true")
    return ap.parse_args(argv)


def main(argv=None):
    a = build_args(argv)
    t0 = time.time()
    import pcbnew
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import _boardgeo as bg
    b = pcbnew.LoadBoard(a.board)
    if a.strip_own:
        for g in list(b.Groups()):
            if g.GetName() == "hop_router":
                items = list(g.GetItems())
                for it in items:
                    g.RemoveItem(it)
                    b.Delete(it)
                print(f"strip-own: removed {len(items)} items of earlier runs")
    if not a.no_fill:
        pcbnew.ZONE_FILLER(b).Fill(b.Zones())
    m = BoardModel(b, a)
    R = Router(m, a)
    print(f"routing layers: {', '.join(m.lname[L] for L in m.route)}; planes: "
          f"{', '.join(m.lname[L] for L in m.planes) or 'none'}; clearance {m.clr0:.3f}, hole {m.hole_clr:.3f}, "
          f"hole-hole {m.h2h:.3f}, edge {a.edge:.3f} mm")
    for d, h, top, bot, _ in m.buried:
        print(f"buried vias {d:.2f}/{h:.2f} mm between {m.lname[top]} and {m.lname[bot]} (the board's rules must "
              f"allow blind/buried vias; this tool does not change them)")
    # plane nets
    if a.plane_nets:
        m.plane_nets = {n for n in m.netinfo if re.search(a.plane_nets, n)}
    else:
        m.plane_nets = {n for n in m.plane_islands}
    pairs = pair_halves(m.netinfo)
    R.kind_of = {n: classify(m, a, n, pairs) for n in m.netinfo}
    # clusters and open connections
    cid, members, cnet = m.clusters()
    before_k = m.unconnected()
    islands0 = zone_islands(b)
    before_net = opens_by_net(m, (cid, members, cnet))
    for r in m.idx.recs:
        if r.uuid in cid and r.kind in ("track", "via", "pad", "hole"):
            r.cluster = cid[r.uuid]
    # a net with a fill on a plane layer is a plane net only when its largest cluster (the plane's) holds at least
    # half its copper; a supply with a local pour and most of its pads still apart is routed as power
    if not a.plane_nets:
        size = {}
        big = {}
        for k, n in enumerate(cnet):
            size[n] = size.get(n, 0) + len(members[k])
            big[n] = max(big.get(n, 0), len(members[k]))
        for n in list(m.plane_nets):
            if n in size and big[n] < 0.5 * size[n]:
                m.plane_nets.discard(n)
                k = classify(m, a, n, pairs)
                R.kind_of[n] = "power" if k == "signal" else k
    R.plane_alt = {}
    R.parent = {}
    R.island_cache = {}
    R.main_cluster = {}
    by_net = {}
    for k, n in enumerate(cnet):
        by_net.setdefault(n, []).append(k)
    edges = []
    want = None
    if a.drc:
        want = set()
        d = json.load(open(a.drc, encoding="utf-8"))
        for v in d.get("unconnected_items", []):
            us = [cid.get(i.get("uuid", "")) for i in v.get("items", [])]
            if len(us) == 2 and None not in us and us[0] != us[1]:
                want.add(frozenset(us))
    for n, ks in by_net.items():
        if len(ks) < 2:
            continue
        kind = R.kind_of.get(n, "signal")
        anc = [m.anchors(members[k]) for k in ks]
        if kind == "plane":
            # star to the cluster with the plane (the one with most items holding a via or through hole)
            main = max(ks, key=lambda k: len(members[k]))
            R.main_cluster[n] = main
            allp = np.concatenate(anc)
            lab = np.concatenate([np.full(len(x), q) for q, x in enumerate(anc)])
            for q, k in enumerate(ks):
                if k == main:
                    continue
                pa = tuple(anc[q][0])
                edges.append((n, kind, k, main, pa, pa, 0.0))
                # the fallback when no tie to the plane is found: a hop to the nearest other copper of the net
                dd = np.full(len(allp), np.inf)
                for x, y in anc[q]:
                    dd = np.minimum(dd, np.hypot(allp[:, 0] - x, allp[:, 1] - y))
                dd[lab == q] = np.inf
                if np.isfinite(dd).any():
                    i = int(np.argmin(dd))
                    near = min(anc[q], key=lambda p: math.dist(p, allp[i]))
                    R.plane_alt[k] = (ks[int(lab[i])], tuple(near), tuple(allp[i]), float(dd[i]))
        else:
            for ca, cb, pa, pb, dd in mst_edges(anc):
                edges.append((n, kind, ks[ca], ks[cb], pa, pb, dd))
    if want is not None:
        edges = [e for e in edges if frozenset((e[2], e[3])) in want or e[1] == "plane" and
                 any(e[2] in w for w in want)]
    order = [k for k in a.kinds.split(",") if k]
    rank = {k: i for i, k in enumerate(order)}
    todo = [e for e in edges if e[1] in rank and a.min <= e[6] <= a.max]
    todo.sort(key=lambda e: (rank[e[1]], -e[6]))
    left = {}
    left_edges = []
    for e in edges:
        if e[1] not in rank:
            left[e[1]] = left.get(e[1], 0) + 1
            left_edges.append((e, e[1]))
        elif not (a.min <= e[6] <= a.max):
            left["length outside --min/--max"] = left.get("length outside --min/--max", 0) + 1
            left_edges.append((e, "length outside --min/--max"))
    # what each end is (pad, layer, escape), for the report: read now, before any item is taken up and deleted
    summ = end_summaries(m, members, {k for e in edges for k in (e[2], e[3])}) if a.report else {}
    ends = {}                                    # line in results -> (ca, cb, pa, pb, plane)
    print(f"open connections: KiCad {before_k}, clusters {sum(before_net.values())}; to route {len(todo)}; "
          f"left alone {dict(sorted(left.items()))}")
    results = []
    rid_at = {}                                  # route number -> its line in results
    failed = []
    stats = {"closed": 0, "vias": 0, "buried": 0, "length": 0.0}
    necked = []
    for n, kind, ca, cb, pa, pb, dd in todo:
        ends[len(results)] = (ca, cb, pa, pb, kind == "plane")
        if a.time_limit and time.time() - t0 > a.time_limit:
            results.append((n, kind, dd, "not tried: time limit"))
            continue
        if R.find(ca) == R.find(cb):
            results.append((n, kind, dd, "joined by an earlier route"))
            continue
        res, how = route_edge(R, m, a, n, kind, ca, cb, pa, pb, dd, necked)
        if isinstance(res, str) and kind == "plane" and ca in R.plane_alt:
            cb2, pa2, pb2, d2 = R.plane_alt[ca]
            if d2 <= a.max and R.find(cb2) != R.find(ca):
                res2, how2 = route_edge(R, m, a, n, "planehop", ca, cb2, pa2, pb2, d2, necked)
                if not isinstance(res2, str):
                    res, how, cb = res2, how2 + ", a hop to the net's nearest copper (no plane tie)", cb2
        if isinstance(res, str):
            failed.append((n, kind, ca, cb, pa, pb, dd, len(results)))
            results.append((n, kind, dd, "no route: " + res))
            if a.debug:
                print(f"  open {n} {dd:.1f} mm: {res}", flush=True)
            continue
        runs, vias, via, w = res
        R.union(R.find(ca), R.find(cb))
        R.write(n, runs, vias, via, ca)          # in memory also on a dry run: later routes see it
        rid_at[R.nroutes] = len(results)
        L = sum(math.dist(p, q) for _, pts, _ in runs for p, q in zip(pts, pts[1:]))
        stats["closed"] += 1
        stats["vias"] += len(vias)
        nb = sum(1 for v in vias if isinstance(v, BVia))
        stats["buried"] += nb
        stats["length"] += L
        results.append((n, kind, dd, f"closed: {L:.2f} mm, {len(vias)} new via(s)"
                        + (f" ({nb} buried)" if nb else "") + how))
        if a.debug:
            print(f"  closed {n} {dd:.1f} mm: {L:.2f} mm{how}", flush=True)
    ripped = None
    if a.ripup and failed:
        ripped = ripup_pass(R, m, a, failed, results)
    worse = {}
    taken = []                                   # nets whose new copper was all taken up
    cut = []                                     # (net, route number) taken up for cutting a pour
    if not a.no_fill:
        pcbnew.ZONE_FILLER(b).Fill(b.Zones())
        cut = guard_islands(R, m, b, islands0)      # first: a cut pour also makes its own net worse
    # no net may get worse
    for _round in range(5):
        now = opens_by_net(m)
        worse = {n: (before_net.get(n, 0), k) for n, k in now.items() if k > before_net.get(n, 0)}
        if not worse:
            break
        kill = [it for it in R.made.values() if it.GetNetname() in worse]
        print(f"nets worse than before: {sorted(worse)}: their new copper ({len(kill)} items) taken up again")
        taken += sorted(worse)
        R.delete(kill)
        if not a.no_fill:
            pcbnew.ZONE_FILLER(b).Fill(b.Zones())
    after_k = m.unconnected()
    islands1 = zone_islands(b)
    split = {k: (islands0.get(k, 0), v) for k, v in islands1.items() if v > islands0.get(k, 0)}
    if split:
        print("zone islands holding a pad or via, more than before (a pour cut by new copper; check it):",
              {f"{n} on {L}": f"{x} -> {y}" for (n, L), (x, y) in sorted(split.items())})
    else:
        print("zone islands holding a pad or via: none more than before")
    # report
    gone = set(taken)
    cut_at = {rid_at[r] for _, r in cut if r in rid_at}
    results = [(n, k, dd, ("taken up again (cut a pour): " if i in cut_at else "taken up again (net worse): ") + msg
                if (n in gone or i in cut_at) and msg.startswith("closed") else msg)
               for i, (n, k, dd, msg) in enumerate(results)]
    for n, kind, dd, msg in results:
        print(f"{n:32s} {kind:6s} {dd:6.2f} mm  {msg}")
    for n, at, L, w in necked:
        print(f"  necked {n} at ({at[0]:.2f}, {at[1]:.2f}): {L:.2f} mm at {w:.2f} mm")
    why = {}
    for _, _, _, msg in results:
        k = msg.split(":")[0] if msg.startswith(("closed", "taken")) else msg.split(" (")[0]
        why[k] = why.get(k, 0) + 1
    print("outcomes:", dict(sorted(why.items(), key=lambda kv: -kv[1])))
    if ripped:
        print(f"rip-up: {ripped[0]} of {ripped[1]} closed")
    if taken or cut:
        print(f"new copper taken up again: nets worse than before {sorted(set(taken))}; routes that cut a pour "
              f"{sorted(n for n, _ in cut)}")
    kept = sum(1 for *_, msg in results if msg.startswith("closed"))
    print(f"closed {kept} of {len(todo)} tried; new vias {stats['vias']}"
          + (f" ({stats['buried']} buried)" if m.buried else "") + "; new track "
          f"{stats['length']:.1f} mm; KiCad unconnected {before_k} -> {after_k}"
          + ("" if not a.dry_run else " (dry run: nothing written)") + f"; {time.time() - t0:.0f} s")
    if a.report:
        rows = []
        for i, (n, k, dd, msg) in enumerate(results):
            row = {"net": n, "kind": k, "length": round(dd, 3), "result": msg}
            if i in ends and not msg.startswith(("closed", "joined")):
                ca, cb, pa, pb, plane = ends[i]
                row["reason"], row["blocked"] = reason_of(msg)
                row["a"] = end_record(summ, ca, pa)
                row["b"] = {"plane": True} if plane else end_record(summ, cb, pb)
            rows.append(row)
        for (n, k, ca, cb, pa, pb, dd), why_left in left_edges:
            rows.append({"net": n, "kind": k, "length": round(dd, 3), "result": "left alone: " + why_left,
                         "reason": "left alone", "blocked": None, "a": end_record(summ, ca, pa),
                         "b": {"plane": True} if k == "plane" else end_record(summ, cb, pb)})
        with open(a.report, "w", encoding="utf-8") as fh:
            json.dump({"before": before_k, "after": after_k, "results": rows}, fh, indent=1)
    if not a.dry_run:
        out = a.out
        if os.path.abspath(out) == os.path.abspath(a.board):
            shutil.copyfile(a.board, a.board + ".bak")
        bg.save(b, a.board, out)
        print(f"wrote {out}")
    return 0


def route_edge(R, m, a, n, kind, ca, cb, pa, pb, dd, necked, soft=False):
    """try one open connection: window, then 3x window; via size, then small via; neck-down for power"""
    width = m.width(n, "plane" if kind == "planehop" else kind)
    plane = kind == "plane"
    pts = [pa] if plane else [pa, pb]
    wins = [a.tie_win] if plane else [a.win, a.win * 3]
    vias = [m.via_size(n)] + ([m.via_size(n, True)] if a.small_via else [])
    widths = [width] + ([a.neck] if a.neck and kind in ("power", "plane", "planehop") and dd <= a.neck_max else [])
    last = "no try"
    for w in widths:
        for win in wins:
            for via in vias:
                for margin in (a.margin, a.margin + a.grid / 2):
                    res = R.route(n, kind, R.find(ca), R.find(cb), pts, win, w, a.vias, via, margin, soft=soft,
                                  plane_drop=plane)
                    if isinstance(res, str):
                        last = res
                        break           # a wider margin will not find what a narrower did not
                    runs, nv, hits = res
                    bad = None if soft else R.exact_ok(n, runs, nv, via, margin)
                    if bad:
                        last = "exact check: " + bad
                        continue
                    how = ""
                    if w != width:
                        how = f", necked to {w:.2f} mm"
                        necked.append((n, pa, sum(math.dist(p, q) for _, ps, _ in runs for p, q in zip(ps, ps[1:])),
                                       w))
                    if soft:
                        return (runs, nv, via, w, hits), how
                    return (runs, nv, via, w), how
            if last.startswith(("start", "goal", "walled")):
                break                   # a wider window will not open a walled end
    return last, ""


def dangling(b, nets):
    """tracks of these nets with an end that joins nothing (KiCad's own test); None if the test is missing"""
    b.BuildConnectivity()
    conn = b.GetConnectivity()
    n = 0
    try:
        for t in b.GetTracks():
            if t.GetClass() == "PCB_TRACK" and t.GetNetname() in nets and conn.TestTrackEndpointDangling(t, False):
                n += 1
    except (AttributeError, TypeError):
        return None
    return n


def ripup_pass(R, m, a, failed, results):
    """for each still-open signal connection: a route through other slow nets' unlocked tracks (at most
    --rip-tracks of at most --rip-nets nets); those are taken up, their nets routed again; kept only when the
    board's unconnected count falls, else everything goes back"""
    pcbnew, F = m.pcbnew, m.F
    closed = 0
    tried = 0
    gone = []
    why = {}

    def note(k):
        why[k] = why.get(k, 0) + 1
    for n, kind, ca, cb, pa, pb, dd, at in failed:
        if kind != "signal" and not (a.rip_power and kind == "power"):
            continue
        if R.find(ca) == R.find(cb):
            continue
        res, _ = route_edge(R, m, a, n, kind, ca, cb, pa, pb, dd, [], soft=True)
        if isinstance(res, str):
            note("no route even through unlocked copper")
            continue
        runs, nv, via, w, hits = res
        items = []
        seen = set()
        for r in hits:
            if r.uuid not in seen:
                seen.add(r.uuid)
                items.append(r.item)
        nets = {r.net for r in hits}
        if not hits:
            note("route found, nothing in the way")
            continue
        if len(items) > a.rip_tracks or len(nets) > a.rip_nets:
            note("too much in the way")
            continue
        tried += 1
        base = m.unconnected()
        dang0 = dangling(m.b, nets | {n})
        open0 = opens_by_net(m, m.clusters(nets))
        # every record of a taken-up item dies with it (a via has a hole record too)
        dead = [r for r in m.idx.recs if r.uuid in seen and r.alive] if any(r.kind == "via" for r in hits) \
            else list(hits)
        store = {}
        for it in items:
            store[uid(it)] = it.GetNetCode()
            it.SetNetCode(0)
            it.Move(pcbnew.VECTOR2I(F(AWAY), 0))
        for r in dead:
            r.alive = False
        made = R.write(n, runs, nv, via, ca)
        ok = True
        # route the taken-up nets again, each at its own class width and via: their new open connections
        for n2 in nets:
            cid, members, cnet = m.clusters({n2})
            for r in m.idx.recs:
                if r.net == n2 and r.uuid in cid:
                    r.cluster = cid[r.uuid] + 10_000_000 * (tried + 1)
            ks = list(range(len(members)))
            if len(ks) < 2:
                continue
            anc = [m.anchors(members[k]) for k in ks]
            k2 = R.kind_of.get(n2, "signal")
            for c1, c2, p1, p2, d2 in mst_edges(anc):
                r2, _ = route_edge(R, m, a, n2, k2 if k2 in ("signal", "power") else "signal",
                                   c1 + 10_000_000 * (tried + 1), c2 + 10_000_000 * (tried + 1), p1, p2, d2, [])
                if isinstance(r2, str):
                    ok = False
                    break
                made += R.write(n2, r2[0], r2[1], r2[2], c1 + 10_000_000 * (tried + 1))
            if not ok:
                break
        now = m.unconnected()
        open1 = opens_by_net(m, m.clusters(nets)) if ok else {}
        if not ok:
            reason = "a taken-up net could not be routed again"
        elif now >= base:
            reason = "no gain in the unconnected count"
        elif any(open1.get(x, 0) > open0.get(x, 0) for x in nets):
            reason = "a taken-up net has more open connections"
        else:
            d1 = dangling(m.b, nets | {n})
            reason = "a taken-up net left a dangling end" if dang0 is not None and d1 is not None and d1 > dang0 \
                else None
        if reason is None:
            closed += 1
            gone += items
            R.union(R.find(ca), R.find(cb))
            results[at] = (n, kind, dd, "closed by rip-up")
            note("closed")
            continue
        note(reason)
        R.delete(made)
        for it in items:
            it.Move(pcbnew.VECTOR2I(-F(AWAY), 0))
            it.SetNetCode(store[uid(it)])
        for r in dead:
            r.alive = True
    for it in gone:
        grp = it.GetParentGroup()
        if grp is not None:
            grp.RemoveItem(it)
        m.b.Delete(it)
    print("rip-up outcomes:", why)
    return closed, tried


if __name__ == "__main__":
    sys.exit(main())
