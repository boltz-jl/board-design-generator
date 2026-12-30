"""Differential pairs routed as pairs: one search, two parallel tracks.

The grid router (:mod:`bdgen.layout.route`) routes one net at a time.  Its
older pair handling routed the second half of a pair with a surcharge for
leaving the partner's spacing, which is a preference and not a pair: measured
coupling was 11.8 % of routed pair length without it and 43-69 % with it, and
the two halves still crossed layers, separated round obstacles and arrived at
different lengths.

This module routes the pair as one object:

1. **Trunk.**  One lattice search for the pair's *leader* line, on one layer,
   where a cell is passable only if both tracks fit beside it -- P at ``+a``
   cells along the left normal of the direction of travel, N at ``-b`` (or the
   reverse), with ``a + b = n``, the pair pitch in cells, and every cell
   between them free of other copper.  P and N are then the leader offset by
   whole cells, with mitred corners, so the gap is constant by construction
   and both tracks are on the lattice the rest of the router reasons on.
2. **Breakouts.**  Each pad is joined to its track's end of the trunk by an
   ordinary single-net search (so a pad on the top layer may reach a trunk on
   an inner layer through a via; the two halves then each have one, a via
   pair).  The breakouts are the pair's uncoupled length, and are reported.
3. **Polarity.**  Which side P takes is voted by the two ends: each prefers
   the assignment that makes its breakouts shortest.  If they disagree the
   pair must cross over, which only a breakout on another layer can do; the
   breakout searches are allowed to, and the pair is reported as crossed.

The coupled run joins the two pads of each half that lie furthest apart.  A
half may have up to two more pads (a termination resistor at the receiver, a
test point): each is joined by a branch from that half's finished copper,
routed last and reported as ``branch_mm``.  Halves with different pad counts,
or a pair whose trunk finds no room, are returned as a failure with the
reason, and :func:`bdgen.layout.route.route` routes the halves the old way and
says so.

Intra-pair skew is not zero after this: each unbalanced corner of the trunk
gives the outer track ``2 x pitch`` more than the inner one, and breakouts
differ.  :mod:`bdgen.layout.lengthmatch` measures it and tunes it out.
"""
from __future__ import annotations

import heapq
import math
from dataclasses import dataclass, field

import numpy as np

#: pseudo net id for the leader search; owns no cell on the grid
LEADER_NID = -7


@dataclass
class PairInfo:
    """What happened to one pair."""
    name: str
    p: str
    n: str
    net_class: str = "default"
    coupled: bool = False
    reason: str = ""
    layer: str = ""
    pitch_cells: int = 0
    centre_mm: float = 0.0
    gap_mm: float = 0.0
    gap_wanted_mm: float = 0.0
    width_mm: float = 0.0
    trunk_mm: float = 0.0
    breakout_mm: float = 0.0
    #: copper to pads beyond the two ends (terminations), per half, mean
    branch_mm: float = 0.0
    vias: tuple = (0, 0)
    skew_mm: float = None
    skew_tol_mm: float = None
    skew_source: str = ""

    def as_dict(self) -> dict:
        d = dict(self.__dict__)
        d["vias"] = list(self.vias)
        return d


# --------------------------------------------------------------------------
# Which nets are pairs
# --------------------------------------------------------------------------

def inventory(design, nets, declared=()) -> dict:
    """``{pair name: (p_net, n_net)}`` among ``nets`` (both halves present).

    Three sources, in order of authority: the netlist's own tags
    (``Net.diff_pair`` / ``Net.polarity``, set by ``BoardBuilder.pair``), pairs
    the requirements file declares (``routing.pairs``), and nets named
    ``*_P``/``*_N`` whose partner exists -- the router's long-standing rule.
    Never a lone ``_N``: an active-low signal is not half of a pair
    (knowledge/routing_completion.md).
    """
    from bdgen.model import group_diff_pairs
    have = set(nets)
    out = {}
    taken = set()
    for name, halves in sorted(group_diff_pairs(design.nets.values()).items()):
        p, n = halves.get("P"), halves.get("N")
        if p is None or n is None:
            continue
        if p.name in have and n.name in have:
            out[name] = (p.name, n.name)
            taken.update((p.name, n.name))
    for p, n in declared or ():
        if p in have and n in have and p not in taken and n not in taken:
            base = _common_base(p, n)
            out[base] = (p, n)
            taken.update((p, n))
    for p in sorted(have):
        if p.endswith("_P") and p not in taken:
            n = p[:-2] + "_N"
            if n in have and n not in taken:
                out[p[:-2]] = (p, n)
                taken.update((p, n))
    return out


def _common_base(a: str, b: str) -> str:
    i = 0
    while i < min(len(a), len(b)) and a[i] == b[i]:
        i += 1
    base = a[:i].rstrip("_+-")
    return base or "%s/%s" % (a, b)


def mates(pairs: dict) -> dict:
    out = {}
    for p, n in pairs.values():
        out[p] = n
        out[n] = p
    return out


# --------------------------------------------------------------------------
# The trunk search
# --------------------------------------------------------------------------

def pair_pitch_cells(grid, width_mm: float, gap_mm: float) -> int:
    """Centre-to-centre spacing in whole cells: the pitch nearest to
    ``width + gap``, raised to the first one that clears the rule.

    Same quantisation as the older coupling mask (``route._pair_mask``): a pair
    one cell closer than the rule allows is a clearance error, not a tighter
    coupling, so the gap the board gets is the lattice's and is reported.
    """
    want = width_mm + gap_mm
    n = max(1, int(round(want / grid.pitch)))
    while n * grid.pitch < width_mm + grid.clearance_mm - 1e-9:
        n += 1
    return n


def _shift(a: np.ndarray, dy: int, dx: int) -> np.ndarray:
    """``out[y, x] = a[y + dy, x + dx]``, False outside."""
    out = np.zeros_like(a)
    h, w = a.shape
    ys0, ys1 = max(0, -dy), min(h, h - dy)
    xs0, xs1 = max(0, -dx), min(w, w - dx)
    if ys0 < ys1 and xs0 < xs1:
        out[ys0:ys1, xs0:xs1] = a[ys0 + dy:ys1 + dy, xs0 + dx:xs1 + dx]
    return out


def _trunk_masks(fb: np.ndarray, raw: np.ndarray, a: int, b: int):
    """Leader cells legal for horizontal and for vertical travel.

    For horizontal travel the normal is vertical: tracks at ``y + a`` and
    ``y - b`` (either way round, since the side is chosen afterwards), and the
    cells between them free of other copper.
    """
    def along(axis_y: bool):
        m = np.ones_like(fb)
        for side in ((a, -b), (b, -a)):
            s = np.ones_like(fb)
            for k in side:
                s &= _shift(fb, k, 0) if axis_y else _shift(fb, 0, k)
            for k in range(-max(a, b) + 1, max(a, b)):
                s &= _shift(raw, k, 0) if axis_y else _shift(raw, 0, k)
            m &= s
        return m
    return along(True), along(False)


_DIRS = ((0, -1), (0, 1), (-1, 0), (1, 0))     # (dy, dx): left right up down


def _leader_astar(mh, mv, starts, goals, turn, off_axis, axis_pref,
                  max_expansions):
    """Single-layer 4-way A* over the window masks.

    ``starts`` / ``goals``: ``{(y, x): entry cost}``.  A move along x needs
    ``mh`` at the cell entered, along y needs ``mv``; a turn needs both at the
    corner, so the corner itself fits the pair either way.
    """
    if not starts or not goals:
        return None
    h, w = mh.shape
    gy = [p[0] for p in goals]
    gx = [p[1] for p in goals]
    ty0, ty1, tx0, tx1 = min(gy), max(gy), min(gx), max(gx)

    def heur(y, x):
        dx = tx0 - x if x < tx0 else (x - tx1 if x > tx1 else 0)
        dy = ty0 - y if y < ty0 else (y - ty1 if y > ty1 else 0)
        return dx + dy

    best = {}
    came = {}
    heap = []
    for (y, x), c in starts.items():
        for d in range(4):
            ok = mh[y, x] if d < 2 else mv[y, x]
            if not ok:
                continue
            node = (y, x, d)
            if c < best.get(node, math.inf):
                best[node] = c
                came[node] = None
                heapq.heappush(heap, (c + heur(y, x), c, node))
    done = None
    exp = 0
    while heap:
        f, g, node = heapq.heappop(heap)
        if g > best.get(node, math.inf):
            continue
        y, x, d = node
        if (y, x) in goals:
            tot = g + goals[(y, x)]
            if done is None or tot < done[0]:
                done = (tot, node)
            # goals carry their own cost; keep searching only while cheaper
            # paths may exist
            if heap and heap[0][0] >= done[0]:
                break
        exp += 1
        if exp > max_expansions:
            break
        for nd, (dy, dx) in enumerate(_DIRS):
            if nd == (d ^ 1):           # no reversal
                continue
            ny, nx = y + dy, x + dx
            if not (0 <= ny < h and 0 <= nx < w):
                continue
            if nd < 2:
                if not mh[ny, nx]:
                    continue
            elif not mv[ny, nx]:
                continue
            step = 1.0
            if nd != d:
                if not (mh[y, x] and mv[y, x]):
                    continue
                step += turn
            if (0 if nd < 2 else 1) != axis_pref:
                step += off_axis
            ng = g + step
            nn = (ny, nx, nd)
            if ng < best.get(nn, math.inf):
                best[nn] = ng
                came[nn] = node
                heapq.heappush(heap, (ng + heur(ny, nx), ng, nn))
    if done is None:
        return None
    path = []
    node = done[1]
    while node is not None:
        path.append((node[0], node[1]))
        node = came[node]
    path.reverse()
    return path


def _corners(path):
    """Cells where the direction changes, with both ends."""
    if len(path) < 2:
        return list(path)
    out = [path[0]]
    for i in range(1, len(path) - 1):
        d0 = (path[i][0] - path[i - 1][0], path[i][1] - path[i - 1][1])
        d1 = (path[i + 1][0] - path[i][0], path[i + 1][1] - path[i][1])
        if d0 != d1:
            out.append(path[i])
    out.append(path[-1])
    return out


def _offset_corners(corners, k):
    """The rectilinear corner list (cells as ``(y, x)``) moved ``k`` cells
    along the left normal of travel, with mitre corners; ``None`` if a run
    would fold back (a run shorter than the offset at an inside corner)."""
    if len(corners) < 2:
        return None
    dirs = []
    for (y0, x0), (y1, x1) in zip(corners, corners[1:]):
        dy = (y1 > y0) - (y1 < y0)
        dx = (x1 > x0) - (x1 < x0)
        dirs.append((dy, dx))
    # left normal of (dx, dy) in x-y is (-dy, dx); as (y, x) that is (dx, -dy)
    nrm = [(dx, -dy) for dy, dx in dirs]
    out = [(corners[0][0] + k * nrm[0][0], corners[0][1] + k * nrm[0][1])]
    for i in range(1, len(corners) - 1):
        n1, n2 = nrm[i - 1], nrm[i]
        out.append((corners[i][0] + k * (n1[0] + n2[0]),
                    corners[i][1] + k * (n1[1] + n2[1])))
    out.append((corners[-1][0] + k * nrm[-1][0], corners[-1][1] + k * nrm[-1][1]))
    for (dy, dx), (p, q) in zip(dirs, zip(out, out[1:])):
        if (q[0] - p[0]) * dy + (q[1] - p[1]) * dx <= 0:
            return None
    return out


def _vias_clear(grid, path, partner: str, extra: int) -> bool:
    """Whether every layer change on ``path`` clears the partner's copper.

    The partner is reserved narrower than its width while breakouts search
    (see ``tspan`` in :func:`_try_layer`); a track is checked against that
    exactly, but the via test in ``RouteGrid.via_window`` assumes routed copper
    already carries its own half-span.  So a via is re-checked here against
    the partner's cells grown by the ``extra`` half-span they are missing.
    Without it a breakout via landed inside a wide partner's clearance on a
    dense board, and the route stage's gate had to take the pair up again.
    """
    pid = grid.net_id.get(partner)
    if pid is None:
        return True
    r = grid.via_radius + max(0, extra)
    for k in range(1, len(path)):
        if path[k - 1][1:] != path[k][1:] or path[k - 1][0] == path[k][0]:
            continue
        gy, gx = path[k][1], path[k][2]
        ya, yb = max(gy - r, 0), min(gy + r, grid.ny - 1)
        xa, xb = max(gx - r, 0), min(gx + r, grid.nx - 1)
        if (grid.occ[:, ya:yb + 1, xa:xb + 1] == pid).any():
            return False
    return True


def _raster(corners):
    out = [corners[0]]
    for (y0, x0), (y1, x1) in zip(corners, corners[1:]):
        dy = (y1 > y0) - (y1 < y0)
        dx = (x1 > x0) - (x1 < x0)
        y, x = y0, x0
        while (y, x) != (y1, x1):
            y += dy
            x += dx
            out.append((y, x))
    return out


# --------------------------------------------------------------------------
# One pair
# --------------------------------------------------------------------------

@dataclass
class PairResult:
    p_route: object = None
    n_route: object = None
    info: PairInfo = None
    trunk: dict = field(default_factory=dict)


def route_pair(grid, ctx, name: str, p: str, n: str, *, width_mm: float,
               gap_mm: float, pref_layer: int = -1, cost=None,
               window_mm: float = 10.0, window_scale=(1.0, 4.0),
               max_expansions: int = 250000, launch_mm=(2.0, 4.0),
               obstacle_span: bool = True):
    """Route pair ``p``/``n`` coupled.  Returns ``(PairResult, None)`` with two
    :class:`~bdgen.layout.route.NetRoute` objects ready to commit, or
    ``(None, reason)``.  The grid is left as it was found either way."""
    from bdgen.layout import route as R
    cost = cost or R.RouteCost()
    net = ctx.design.nets.get(p)
    info = PairInfo(name, p, n, (net.net_class if net else "") or "default",
                    width_mm=width_mm, gap_wanted_mm=gap_mm)
    pp, pn = ctx.net_pads.get(p, []), ctx.net_pads.get(n, [])
    if len(pp) < 2 or len(pn) < 2 or len(pp) != len(pn) or len(pp) > 4:
        return None, ("pair halves with %d and %d pads: coupled routing "
                      "takes 2 to 4 pads a half, the same on both"
                      % (len(pp), len(pn)))
    allP = [grid.terminal(p, x) for x in pp]
    allN = [grid.terminal(n, x) for x in pn]
    if not all(t.ok for t in allP + allN):
        return None, "a pad of the pair has no reachable grid cell"
    # The coupled run joins the two P pads furthest apart; each end's N pad
    # is the nearest one.  Any other pad (a termination, a test point) is a
    # branch off the finished half, routed last.
    i0, i1 = max(((i, j) for i in range(len(allP))
                  for j in range(i + 1, len(allP))),
                 key=lambda ij: math.hypot(allP[ij[0]].x - allP[ij[1]].x,
                                           allP[ij[0]].y - allP[ij[1]].y))
    tP = [allP[i0], allP[i1]]
    rest = list(range(len(allN)))
    tN = []
    for t in tP:
        k = min(rest, key=lambda j: math.hypot(allN[j].x - t.x,
                                               allN[j].y - t.y))
        rest.remove(k)
        tN.append(allN[k])
    extraP = [allP[i] for i in range(len(allP)) if i not in (i0, i1)]
    extraN = [allN[j] for j in rest]
    mid = [((tP[i].x + tN[i].x) / 2, (tP[i].y + tN[i].y) / 2) for i in (0, 1)]

    npc = pair_pitch_cells(grid, width_mm, gap_mm)
    a, b = npc // 2, npc - npc // 2
    sw = grid.half_span(width_mm)
    osw = grid.half_span_obstacle(width_mm) if obstacle_span else -1
    nidP = grid.net_id.get(p, R.NO_NET)
    nidN = grid.net_id.get(n, R.NO_NET)
    info.pitch_cells = npc
    info.centre_mm = round(npc * grid.pitch, 4)
    info.gap_mm = round(npc * grid.pitch - width_mm, 4)

    layers = []
    if 0 <= pref_layer < grid.nl:
        layers.append(pref_layer)
    for L in list(tP[0].layers) + list(range(grid.nl)):
        if L not in layers:
            layers.append(L)

    why = "no trunk found"
    for L in layers:
        for scale in window_scale:
            got, why = _try_layer(grid, ctx, info, L, tP, tN, mid, a, b, sw,
                                  osw, nidP, nidN, cost, window_mm * scale,
                                  max_expansions, launch_mm, window_scale,
                                  extraP, extraN)
            if got is not None:
                return got, None
    return None, why


def _try_layer(grid, ctx, info, L, tP, tN, mid, a, b, sw, osw, nidP, nidN,
               cost, margin_mm, max_expansions, launch_mm, window_scale,
               extraP=(), extraN=()):
    from bdgen.layout import route as R
    width_mm = info.width_mm
    m = int(math.ceil(margin_mm / grid.pitch))
    cy = [grid.cell_of(x, y) for x, y in mid]
    ya = max(min(c[0] for c in cy) - m, 0)
    yb = min(max(c[0] for c in cy) + m, grid.ny - 1)
    xa = max(min(c[1] for c in cy) - m, 0)
    xb = min(max(c[1] for c in cy) + m, grid.nx - 1)
    win = (ya, xa, yb, xb)
    fP, rawP = R._layer_free(grid, nidP, L, win, sw, osw, -1, False)
    fN, rawN = R._layer_free(grid, nidN, L, win, sw, osw, -1, False)
    # Cells either track may occupy: free for both nets, which also keeps the
    # trunk off both nets' own pads (the breakouts reach those).
    fb = fP & fN & rawP & rawN
    fb &= (grid.base_occ[L, ya:yb + 1, xa:xb + 1] == -1)
    raw = rawP & rawN & (grid.occ[L, ya:yb + 1, xa:xb + 1] == -1)
    mh, mv = _trunk_masks(fb, raw, a, b)

    def ends(i):
        out = {}
        for r_mm in launch_mm:
            rc = int(math.ceil(r_mm / grid.pitch))
            gy0, gx0 = grid.cell_of(*mid[i])
            for y in range(max(gy0 - rc, ya), min(gy0 + rc, yb) + 1):
                for x in range(max(gx0 - rc, xa), min(gx0 + rc, xb) + 1):
                    wy, wx = y - ya, x - xa
                    if not (mh[wy, wx] or mv[wy, wx]):
                        continue
                    cx, cyy = grid.xy_of(y, x)
                    dist = math.hypot(cx - mid[i][0], cyy - mid[i][1])
                    if dist <= r_mm:
                        # a launch further out is uncoupled length: charge it
                        out[(wy, wx)] = 1.5 * dist / grid.pitch
            if out:
                break
        return out

    st, gl = ends(0), ends(1)
    if not st or not gl:
        return None, ("no room for the pair's trunk on %s within %.1f mm of "
                      "its pads" % (grid.layer_name[L].strip(), launch_mm[-1]))
    path = _leader_astar(mh, mv, st, gl, max(cost.turn, 1.0) * 2.0,
                         cost.off_axis, grid.pref_axis[L], max_expansions)
    if path is None or len(path) < 2:
        return None, "no trunk path on %s" % grid.layer_name[L].strip()
    path = [(y + ya, x + xa) for y, x in path]
    corners = _corners(path)

    # Polarity: which side P takes.  Each end votes for the assignment that
    # makes its two breakouts shortest; when the ends disagree the pair has to
    # cross somewhere, which only a breakout on another layer can do -- the
    # breakout searches below get to try, and the pair is marked crossed.
    cA = _offset_corners(corners[:2], 1)
    cB = _offset_corners(corners[-2:], 1)

    def vote(end_cell, nrm_cell, pt_p, pt_n):
        ey, ex = end_cell
        ny_, nx_ = nrm_cell[0] - ey, nrm_cell[1] - ex       # unit normal, cells
        plus = grid.xy_of(ey + a * ny_, ex + a * nx_)
        minus = grid.xy_of(ey - b * ny_, ex - b * nx_)
        keep = math.dist(pt_p, plus) + math.dist(pt_n, minus)
        swap = math.dist(pt_p, minus) + math.dist(pt_n, plus)
        return keep - swap        # < 0: P on the + side
    vA = vote(corners[0], cA[0], (tP[0].x, tP[0].y), (tN[0].x, tN[0].y))
    vB = vote(corners[-1], cB[-1], (tP[1].x, tP[1].y), (tN[1].x, tN[1].y))
    crossed = (vA < -1e-9 < vB) or (vB < -1e-9 < vA)
    side = 1 if vA + vB <= 0 else -1
    oP, oN = (a, -b) if side > 0 else (-b, a)
    cP = _offset_corners(corners, oP)
    cN = _offset_corners(corners, oN)
    if cP is None or cN is None:
        return None, "trunk has a run shorter than the pair pitch"
    trunkP = _raster(cP)
    trunkN = _raster(cN)
    # verify every trunk cell exactly, against each net's own free mask
    for cells, f in ((trunkP, fP), (trunkN, fN)):
        for y, x in cells:
            if not (ya <= y <= yb and xa <= x <= xb) or not f[y - ya, x - xa]:
                return None, "trunk corner does not fit on %s" % \
                    grid.layer_name[L].strip()
    trunkP = [(L, y, x) for y, x in trunkP]
    trunkN = [(L, y, x) for y, x in trunkN]

    # breakouts, with both trunks committed so neither crosses the other
    pname, nname = info.p, info.n
    orders = (((pname, 0), (nname, 0), (pname, 1), (nname, 1)),
              ((nname, 0), (pname, 0), (nname, 1), (pname, 1)))
    term = {(pname, 0): tP[0], (pname, 1): tP[1],
            (nname, 0): tN[0], (nname, 1): tN[1]}
    tend = {(pname, 0): trunkP[0], (pname, 1): trunkP[-1],
            (nname, 0): trunkN[0], (nname, 1): trunkN[-1]}
    last = "breakout failed"
    # While the breakouts search, the pair's copper (trunks and the breakouts
    # already found) is reserved only as wide as the
    # *other* half's erosion leaves short of the rule: a breakout eroded by
    # its own half-span ``sw`` then stops exactly ``m`` cells from the trunk
    # centreline, ``m`` the legal centre spacing.  Reserving the full ``sw``
    # (the grid's convention for two wide nets) would forbid the breakout the
    # very cells beside its own trunk end, and it reaches it with a hook.
    m_cells = int(math.ceil((width_mm + grid.clearance_mm) / grid.pitch - 1e-9))
    tspan = max(0, m_cells - sw - 1)
    other = {pname: nname, nname: pname}
    for order in orders:
        grid.commit(pname, trunkP, [], span=tspan)
        grid.commit(nname, trunkN, [], span=tspan)
        paths = {}
        vias = {pname: {}, nname: {}}
        ok = True
        for key in order:
            net, end = key
            nid = grid.net_id.get(net, R.NO_NET)
            t = term[key]
            goal = [tend[key]]
            path = None
            for scale in window_scale:
                win = R._window(grid, t.cells, goal, 3.0 * scale)
                path, _e = R._astar(grid, nid, t.cells, goal, win, cost,
                                    max_expansions, span=sw,
                                    own_vias=set(vias[net]), obs_span=osw)
                if path is not None:
                    break
            if path is not None and not _vias_clear(grid, path, other[net],
                                                    sw - tspan):
                path = None
            if path is None:
                ok = False
                last = "no breakout from %s.%s to the trunk" % (t.ref, t.pin)
                break
            vs = []
            for k in range(1, len(path)):
                if path[k - 1][1:] == path[k][1:] and path[k - 1][0] != path[k][0]:
                    lo, hi = sorted((path[k - 1][0], path[k][0]))
                    vs.append((path[k][1], path[k][2]))
                    have = vias[net].get((path[k][1], path[k][2]))
                    vias[net][(path[k][1], path[k][2])] = (
                        (lo, hi) if have is None
                        else (min(have[0], lo), max(have[1], hi)))
            paths[key] = path
            grid.commit(net, path,
                        [(gy, gx) + grid.via_type_for(*vias[net][(gy, gx)])
                         for gy, gx in vs], span=tspan)
        # extra pads: a branch from each half's own copper, like the
        # spanning-tree growth of an ordinary multi-pin net
        branches = {pname: [], nname: []}
        if ok:
            for net, extras in ((pname, extraP), (nname, extraN)):
                nid = grid.net_id.get(net, R.NO_NET)
                for t in extras:
                    tree = [c for c in grid.claims.get(net, ([], []))[0]
                            if grid.occ[c] == nid]
                    tree += list(term[(net, 0)].cells) + \
                        list(term[(net, 1)].cells)
                    for bp in branches[net]:
                        tree += bp
                    path = None
                    for scale in window_scale:
                        win = R._window(grid, tree, t.cells, 3.0 * scale)
                        path, _e = R._astar(grid, nid, tree, t.cells, win,
                                            cost, max_expansions, span=sw,
                                            own_vias=set(vias[net]),
                                            obs_span=osw)
                        if path is not None:
                            break
                    if path is not None and not _vias_clear(
                            grid, path, other[net], sw - tspan):
                        path = None
                    if path is None:
                        ok = False
                        last = "no branch to %s.%s" % (t.ref, t.pin)
                        break
                    vs = []
                    for k in range(1, len(path)):
                        if (path[k - 1][1:] == path[k][1:]
                                and path[k - 1][0] != path[k][0]):
                            lo, hi = sorted((path[k - 1][0], path[k][0]))
                            vs.append((path[k][1], path[k][2]))
                            have = vias[net].get((path[k][1], path[k][2]))
                            vias[net][(path[k][1], path[k][2])] = (
                                (lo, hi) if have is None
                                else (min(have[0], lo), max(have[1], hi)))
                    branches[net].append(path)
                    grid.commit(net, path, [
                        (gy, gx) + grid.via_type_for(*vias[net][(gy, gx)])
                        for gy, gx in vs], span=tspan)
                if not ok:
                    break
        grid.rip_up(pname)
        grid.rip_up(nname)
        if ok:
            break
    if not ok:
        return None, last

    def net_route(net, trunk, k0, k1):
        nr = R.NetRoute(net)
        bA = paths[k0]
        bB = paths[k1]
        nr.paths = [bA, trunk, list(reversed(bB))] + branches[net]
        seen = set()
        extra_cells = [c for bp in branches[net] for c in bp]
        for c in list(term[k0].cells) + bA + trunk + bB + \
                list(term[k1].cells) + extra_cells:
            if c not in seen:
                seen.add(c)
                nr.cells.append(c)
        nr.vias = [(gy, gx, lo, hi)
                   for (gy, gx), (lo, hi) in sorted(vias[net].items())]
        return nr

    rp = net_route(pname, trunkP, (pname, 0), (pname, 1))
    rn = net_route(nname, trunkN, (nname, 0), (nname, 1))

    def plen(cells):
        return grid.pitch * sum(abs(c1[1] - c0[1]) + abs(c1[2] - c0[2])
                                for c0, c1 in zip(cells, cells[1:])
                                if c0[0] == c1[0])
    info.coupled = True
    info.layer = grid.layer_name[L].strip()
    info.trunk_mm = round(0.5 * (plen(trunkP) + plen(trunkN)), 3)
    info.breakout_mm = round(0.5 * sum(plen(pth) for pth in paths.values()), 3)
    info.branch_mm = round(0.5 * sum(plen(bp) for v in branches.values()
                                     for bp in v), 3)
    info.vias = (len(rp.vias), len(rn.vias))
    info.reason = ("crossed: the pads' order differs at the two ends, so one "
                   "breakout crosses the other on another layer"
                   if crossed else "")
    return PairResult(rp, rn, info, {"layer": L, "leader": corners,
                                     "offsets": (oP, oN)}), None
