"""Serpentine (trombone) geometry and the small plane geometry it needs.

Pure Python, no numpy and no pcbnew, so the same code serves the in-memory
route stage (:mod:`bdgen.layout.lengthmatch`) and ``tools/length_tune.py``,
which runs under KiCad's own Python.  Units are whatever the caller uses
(millimetres in board-design-generator, nanometres in pcbnew); every function is scale-free.

A bump row is ``k`` one-sided bumps laid along a straight run: out along the
normal by ``h``, across by ``s``, back, across by ``s``.  Every corner is cut
at 45 degrees by ``c``, so the row has no right angle.  Each bump adds
``2 (h - 2c) + 4c (sqrt2 - 1)`` over the straight length ``2 s`` it replaces,
which :func:`bump_height` inverts.
"""
from __future__ import annotations

import math

SQRT2 = math.sqrt(2.0)


def bump_path(a, u, n, s, h, k, c):
    """Points of ``k`` one-sided bumps from ``a`` along unit ``u``, out along
    unit ``n`` by ``h``, legs ``s`` apart, corners mitred by ``c``."""
    pts = [a]
    p = a
    for _ in range(k):
        for (dx, dy) in ((u[0] * c + n[0] * c, u[1] * c + n[1] * c),
                         (n[0] * (h - 2 * c), n[1] * (h - 2 * c)),
                         (u[0] * c + n[0] * c, u[1] * c + n[1] * c),
                         (u[0] * (s - 2 * c), u[1] * (s - 2 * c)),
                         (u[0] * c - n[0] * c, u[1] * c - n[1] * c),
                         (-n[0] * (h - 2 * c), -n[1] * (h - 2 * c)),
                         (u[0] * c - n[0] * c, u[1] * c - n[1] * c),
                         (u[0] * (s - 2 * c), u[1] * (s - 2 * c))):
            p = (p[0] + dx, p[1] + dy)
            pts.append(p)
    return pts


def bump_gain(h, c):
    """Length one bump of height ``h`` adds over the ``2 s`` it replaces."""
    return 2.0 * (h - 2.0 * c) + 4.0 * c * SQRT2 - 4.0 * c


def bump_height(per, c):
    """Height for which one bump adds ``per``: the inverse of :func:`bump_gain`."""
    return (per - 4.0 * c * SQRT2 + 4.0 * c) / 2.0 + 2.0 * c


def coupled_mitre(s, e, cmin):
    """Mitre for a coupled row of leg pitch ``s`` on a pair whose halves are
    ``e`` apart: long enough to survive the offset (at a 45 degree corner the
    inner half loses ``|e| tan(22.5)`` of each mitre leg), at least ``cmin``
    and at most a quarter of the pitch."""
    return min(s / 4.0, max(cmin, 0.4 * abs(e)))


def coupled_path(c0, u, nb, e, s, h, k, c, lead):
    """One coupled bump row for a pair: a centreline of ``lead`` straight,
    ``k`` bumps from ``c0`` along unit ``u``, out along unit ``nb`` (the left
    normal of ``u`` or its opposite), ``lead`` straight again; offset to both
    halves.  ``e`` is the signed offset from the first half (P) to the second
    (N) along the left normal of ``u``.  Returns ``(centre, P, N)`` point
    lists, or ``None`` when an offset folds back (a corner too tight for the
    pair's gap)."""
    span = 2.0 * s * k
    start = (c0[0] - u[0] * lead, c0[1] - u[1] * lead)
    end = (c0[0] + u[0] * (span + lead), c0[1] + u[1] * (span + lead))
    cpts = [start] + bump_path(c0, u, nb, s, h, k, c) + [end]
    pP = offset_polyline(cpts, -e / 2.0)
    pN = offset_polyline(cpts, e / 2.0)
    if pP is None or pN is None:
        return None
    return cpts, pP, pN


def path_len(pts):
    return sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(pts, pts[1:]))


def dedupe(pts, eps=1e-9):
    """Drop consecutive duplicates and collinear interior points."""
    out = []
    for p in pts:
        if out and abs(p[0] - out[-1][0]) < eps and abs(p[1] - out[-1][1]) < eps:
            continue
        out.append(p)
    i = 1
    while i < len(out) - 1:
        a, b, c = out[i - 1], out[i], out[i + 1]
        cr = (b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0])
        dt = (b[0] - a[0]) * (c[0] - b[0]) + (b[1] - a[1]) * (c[1] - b[1])
        if abs(cr) < eps and dt > 0:
            del out[i]
        else:
            i += 1
    return out


def offset_polyline(pts, d):
    """Parallel copy of an open polyline at signed distance ``d`` (left of the
    direction of travel for ``d > 0``, in a frame where left is ``(-uy, ux)``),
    with mitre joins.  Returns ``None`` when the copy folds back on itself -- a
    run shorter than the offset needs at an inside corner -- because a folded
    copy is not a parallel track."""
    pts = dedupe(pts)
    if len(pts) < 2:
        return None
    normals = []
    for a, b in zip(pts, pts[1:]):
        L = math.hypot(b[0] - a[0], b[1] - a[1])
        ux, uy = (b[0] - a[0]) / L, (b[1] - a[1]) / L
        normals.append((-uy, ux))
    out = [(pts[0][0] + d * normals[0][0], pts[0][1] + d * normals[0][1])]
    for i in range(1, len(pts) - 1):
        n1, n2 = normals[i - 1], normals[i]
        dot = n1[0] * n2[0] + n1[1] * n2[1]
        if dot < -0.5:              # sharper than 120 degrees: no sane mitre
            return None
        f = d / (1.0 + dot)
        out.append((pts[i][0] + f * (n1[0] + n2[0]),
                    pts[i][1] + f * (n1[1] + n2[1])))
    out.append((pts[-1][0] + d * normals[-1][0], pts[-1][1] + d * normals[-1][1]))
    for (a, b), (p, q) in zip(zip(pts, pts[1:]), zip(out, out[1:])):
        if (b[0] - a[0]) * (q[0] - p[0]) + (b[1] - a[1]) * (q[1] - p[1]) <= 1e-12:
            return None
    return out


# --------------------------------------------------------------------------
# distances
# --------------------------------------------------------------------------

def pt_seg_dist(px, py, ax, ay, bx, by):
    vx, vy = bx - ax, by - ay
    l2 = vx * vx + vy * vy
    t = 0.0 if l2 <= 0 else max(0.0, min(1.0, ((px - ax) * vx + (py - ay) * vy) / l2))
    return math.hypot(px - (ax + t * vx), py - (ay + t * vy))


def _orient(ax, ay, bx, by, cx, cy):
    return (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)


def segs_cross(a, b, c, d):
    o1 = _orient(a[0], a[1], b[0], b[1], c[0], c[1])
    o2 = _orient(a[0], a[1], b[0], b[1], d[0], d[1])
    o3 = _orient(c[0], c[1], d[0], d[1], a[0], a[1])
    o4 = _orient(c[0], c[1], d[0], d[1], b[0], b[1])
    return (o1 * o2 < 0) and (o3 * o4 < 0)


def seg_seg_dist(a, b, c, d):
    if segs_cross(a, b, c, d):
        return 0.0
    return min(pt_seg_dist(a[0], a[1], c[0], c[1], d[0], d[1]),
               pt_seg_dist(b[0], b[1], c[0], c[1], d[0], d[1]),
               pt_seg_dist(c[0], c[1], a[0], a[1], b[0], b[1]),
               pt_seg_dist(d[0], d[1], a[0], a[1], b[0], b[1]))


def point_in_poly(x, y, poly):
    inside = False
    j = len(poly) - 1
    for i in range(len(poly)):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / ((yj - yi) or 1e-300) + xi:
            inside = not inside
        j = i
    return inside


def seg_poly_dist(a, b, poly):
    """Distance from segment ``a``-``b`` to a closed polygon (0 if they touch)."""
    if point_in_poly(a[0], a[1], poly) or point_in_poly(b[0], b[1], poly):
        return 0.0
    best = float("inf")
    for i in range(len(poly)):
        p, q = poly[i], poly[(i + 1) % len(poly)]
        best = min(best, seg_seg_dist(a, b, p, q))
        if best <= 0.0:
            return 0.0
    return best
