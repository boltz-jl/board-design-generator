"""Plain geometry for routed copper, shared by the routing checks. Standard library only, millimetres throughout.

One home for the definitions that ``tools/route_metrics.py`` (KiCad's Python), ``tools/route_audit.py`` and the
board practice rules (``bdgen/route_rules.py``, no KiCad) all use, so a jog or an unmitred corner means the same in
each. A track here is any object with ``net``, ``layer``, ``start`` and ``end`` (``(x, y)`` in mm) and ``locked``;
the callers adapt their own items (pcbnew tracks, parsed S-expressions) to that.

Style definitions (``knowledge/routing_practice.md``, rules ``route.jog``, ``route.odd-angle``,
``route.acute-corner``, ``route.right-angle-corner``):

* jog: a segment shorter than :data:`JOG_MM` whose two ends both join other track of its net only (neither end on a
  pad or via): staircase residue. A 45-degree leg of that length cutting a 90-degree corner (perpendicular runs on
  both sides) is a mitre leg, not a jog.
* odd angle: a segment longer than :data:`ODD_MIN_MM` more than :data:`ODD_TOL_DEG` off a multiple of 45 degrees.
* acute corner: two segments meeting (exactly two ends at one point) at under :data:`ACUTE_DEG`.
* right-angle corner: the same at :data:`ACUTE_DEG` to :data:`RIGHT_DEG` (an unmitred 90).
"""
from __future__ import annotations

import collections
import math

JOG_MM = 0.25
ODD_MIN_MM = 0.05
ODD_TOL_DEG = 1.0
ACUTE_DEG = 89.0
RIGHT_DEG = 91.0
MITRE_TOL = 0.02


def key(pt, nd=4):
    """A point as a dictionary key: coordinates rounded to ``nd`` decimals of a millimetre."""
    return (round(pt[0], nd), round(pt[1], nd))


def off45(dx, dy):
    """Degrees between the direction (dx, dy) and the nearest multiple of 45 degrees."""
    a = math.degrees(math.atan2(dy, dx)) % 45
    return min(a, 45 - a)


def angle_between(va, vb):
    """Angle in degrees between two vectors, or None when either has no length."""
    na, nb = math.hypot(*va), math.hypot(*vb)
    if na < 1e-6 or nb < 1e-6:
        return None
    c = (va[0] * vb[0] + va[1] * vb[1]) / (na * nb)
    return math.degrees(math.acos(max(-1.0, min(1.0, c))))


def corner_kind(angle):
    """``"acute"``, ``"right"`` or None for the angle between the two legs of a corner (180 is straight)."""
    if angle is None:
        return None
    if angle < ACUTE_DEG:
        return "acute"
    if angle < RIGHT_DEG:
        return "right"
    return None


def seg_point_dist(a, b, p):
    """Distance from point p to the segment a-b."""
    ax, ay = a
    dx, dy = b[0] - ax, b[1] - ay
    L2 = dx * dx + dy * dy
    if L2 <= 0:
        return math.hypot(p[0] - ax, p[1] - ay)
    t = max(0.0, min(1.0, ((p[0] - ax) * dx + (p[1] - ay) * dy) / L2))
    return math.hypot(p[0] - ax - t * dx, p[1] - ay - t * dy)


def segs_cross(a, b, c, d):
    """True when the segments a-b and c-d properly cross or touch."""
    def orient(p, q, r):
        v = (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
        return 0 if abs(v) < 1e-12 else (1 if v > 0 else -1)

    def on(p, q, r):
        return min(p[0], r[0]) - 1e-9 <= q[0] <= max(p[0], r[0]) + 1e-9 and \
            min(p[1], r[1]) - 1e-9 <= q[1] <= max(p[1], r[1]) + 1e-9
    o1, o2, o3, o4 = orient(a, b, c), orient(a, b, d), orient(c, d, a), orient(c, d, b)
    if o1 != o2 and o3 != o4:
        return True
    return (o1 == 0 and on(a, c, b)) or (o2 == 0 and on(a, d, b)) or \
        (o3 == 0 and on(c, a, d)) or (o4 == 0 and on(c, b, d))


def seg_seg_dist(a, b, c, d):
    """Shortest distance between the segments a-b and c-d."""
    if segs_cross(a, b, c, d):
        return 0.0
    return min(seg_point_dist(a, b, c), seg_point_dist(a, b, d), seg_point_dist(c, d, a), seg_point_dist(c, d, b))


def point_in_poly(p, poly):
    """Even-odd test of point p against a closed polygon given as a list of (x, y)."""
    x, y = p
    inside = False
    n = len(poly)
    j = n - 1
    for i in range(n):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def length_inside(a, b, poly, step=0.1):
    """Length of the segment a-b inside the polygon, by sampling every ``step`` mm (midpoints of the pieces)."""
    L = math.hypot(b[0] - a[0], b[1] - a[1])
    if L <= 0:
        return 0.0
    n = max(1, int(math.ceil(L / step)))
    inside = 0
    for i in range(n):
        t = (i + 0.5) / n
        if point_in_poly((a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])), poly):
            inside += 1
    return L * inside / n


def _direction(t, frm):
    """Unit vector along track t leaving the end at key ``frm``, or None for a track of no length."""
    a, z = (t.start, t.end) if key(t.start) == frm else (t.end, t.start)
    dx, dy = z[0] - a[0], z[1] - a[1]
    n = math.hypot(dx, dy)
    return (dx / n, dy / n) if n > 1e-9 else None


def end_index(tracks):
    """``{(net, layer, key(point)): [tracks]}`` over both ends of every track."""
    ends = collections.defaultdict(list)
    for t in tracks:
        ends[(t.net, t.layer, key(t.start))].append(t)
        ends[(t.net, t.layer, key(t.end))].append(t)
    return ends


def is_mitre_leg(t, ends):
    """A short 45-degree leg cutting a 90-degree corner: one other track at each end, the two perpendicular."""
    ds = []
    for pt in (t.start, t.end):
        o = [x for x in ends[(t.net, t.layer, key(pt))] if x is not t]
        if len(o) != 1:
            return False
        d = _direction(o[0], key(pt))
        if d is None:
            return False
        ds.append(d)
    (ax, ay), (bx, by) = ds
    u = _direction(t, key(t.start))
    if u is None or abs(ax * bx + ay * by) > MITRE_TOL:
        return False
    return all(abs(abs(u[0] * dx + u[1] * dy) - math.sqrt(0.5)) < MITRE_TOL for dx, dy in ds)


def style_findings(tracks, on_anchor, include_locked=False):
    """The style findings of ``tracks``: a list of ``(kind, track or None, point, extra)``.

    ``kind`` is ``"odd angle"``, ``"jog"``, ``"mitre leg"``, ``"short pad/via exit"``, ``"acute corner"`` or
    ``"right-angle corner"``. ``on_anchor(track, point)`` says whether that end lies on a pad or via of the track's
    net. Locked tracks (and corners with a locked leg) are left out unless ``include_locked``; the finding's track
    (for a corner, its first leg) carries ``locked`` so a caller can label it. ``extra``: the angle off 45 for an
    odd angle, the length for a short piece, the corner angle for a corner.
    """
    out = []
    ends = end_index(tracks)
    for t in tracks:
        if t.locked and not include_locked:
            continue
        s, e = t.start, t.end
        dx, dy = e[0] - s[0], e[1] - s[1]
        L = math.hypot(dx, dy)
        if L > ODD_MIN_MM:
            off = off45(dx, dy)
            if off > ODD_TOL_DEG:
                out.append(("odd angle", t, s, round(off, 1)))
        if L < JOG_MM:
            if on_anchor(t, s) or on_anchor(t, e):
                out.append(("short pad/via exit", t, s, round(L, 3)))
            else:
                out.append(("mitre leg" if is_mitre_leg(t, ends) else "jog", t, s, round(L, 3)))
    for (net, layer, xy), ts in ends.items():
        if len(ts) != 2 or (not include_locked and any(x.locked for x in ts)):
            continue
        vs = []
        for t in ts:
            a, z = key(t.start), key(t.end)
            far = z if a == xy else a
            vs.append((far[0] - xy[0], far[1] - xy[1]))
        ang = angle_between(*vs)
        kind = corner_kind(ang)
        if kind:
            lead = next((x for x in ts if x.locked), ts[0])
            out.append((kind + ("-angle corner" if kind == "right" else " corner"), lead, xy, round(ang, 1)))
    return out


def touch_runs(items):
    """Connected runs of tracks on one layer: groups of indices into ``items`` (each with ``start``, ``end`` and
    ``width`` in mm). Two tracks join when they share an end point or an end of one lies within half the sum of
    their widths of the other (a T-junction or an overlap, as KiCad joins them)."""
    par = {}

    def fnd(x):
        while par.setdefault(x, x) != x:
            par[x] = par[par[x]]
            x = par[x]
        return x
    for i, t in enumerate(items):
        a, c = key(t.start, 3), key(t.end, 3)
        par[fnd(("t", i))] = fnd(a)
        par[fnd(c)] = fnd(a)
        for j, o in enumerate(items[:i]):
            reach = (o.width + t.width) / 2
            if any(seg_point_dist(o.start, o.end, e) <= reach for e in (t.start, t.end)) or \
                    any(seg_point_dist(t.start, t.end, e) <= reach for e in (o.start, o.end)):
                par[fnd(("t", i))] = fnd(("t", j))
    groups = collections.defaultdict(list)
    for i in range(len(items)):
        groups[fnd(("t", i))].append(i)
    return list(groups.values())
