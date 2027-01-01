"""Helpers shared by the board-editing tools that need shapely inside KiCad's Python.

KiCad's bundled Python has pcbnew but not shapely, and it ignores PYTHONPATH. Install shapely for that Python's
version into a folder of your own and name it with --pylib DIR or the BDGEN_PYLIB environment variable:

    "<KiCad>/bin/python.exe" -m pip install --target C:/kpylib shapely

(If pip is missing in KiCad's Python, download the shapely and numpy wheels for its version and unzip them into
the folder.) use_pylib() puts that folder on sys.path before shapely is imported.

The board-outline helpers (outline_rings, edge_clearance, inside_rings, on_board) need no shapely: a site is on the
board when it lies inside the outline polygon, notches and cut-outs included, and the edge clearance from it.
"""
import os
import sys


def use_pylib():
    d = None
    if "--pylib" in sys.argv:
        i = sys.argv.index("--pylib")
        d = sys.argv[i + 1]
        del sys.argv[i:i + 2]
    d = d or os.environ.get("BDGEN_PYLIB")
    if d:
        sys.path.insert(0, d)
    try:
        import shapely  # noqa: F401
    except ImportError:
        sys.exit("shapely is not importable in this Python: install it into a folder and pass --pylib DIR "
                 "(or set BDGEN_PYLIB); see tools/_boardgeo.py")


def signal_layers(b, spec=""):
    """Copper layers that carry tracks: the outer layers and every inner layer with at least one track, or the
    layers named in spec ("F.Cu,In2.Cu,B.Cu"). The others are planes: they clear round a new via when refilled, so
    their fills are not obstacles."""
    import pcbnew
    if spec:
        return [b.GetLayerID(n) for n in spec.split(",") if n]
    used = {t.GetLayer() for t in b.GetTracks() if t.Type() == pcbnew.PCB_TRACE_T}
    return [l for l in range(pcbnew.PCB_LAYER_ID_COUNT)
            if pcbnew.IsCopperLayer(l) and b.IsLayerEnabled(l) and (l in (pcbnew.F_Cu, pcbnew.B_Cu) or l in used)]


def poly(item, layer):
    """shapely polygon of a board item's copper on a layer (None if it has none there)"""
    import pcbnew
    from shapely.geometry import Polygon
    from shapely.ops import unary_union
    T, F = pcbnew.ToMM, pcbnew.FromMM
    ps = pcbnew.SHAPE_POLY_SET()
    item.TransformShapeToPolygon(ps, layer, 0, F(0.005), pcbnew.ERROR_INSIDE)
    out = []
    for i in range(ps.OutlineCount()):
        o = ps.Outline(i)
        pts = [(T(o.CPoint(j).x), T(o.CPoint(j).y)) for j in range(o.PointCount())]
        if len(pts) >= 3:
            out.append(Polygon(pts).buffer(0))
    return unary_union(out) if out else None


def save(b, src, out, check_nets=True):
    """Save a board and copy the source board's .kicad_pro and .kicad_dru beside the output. pcbnew.SaveBoard
    writes the project file from the board as loaded; loaded without its .kicad_pro, that is KiCad's default
    rules, and every later DRC of the output then runs against rules nobody chose.

    Saving also lets KiCad give a track or via the net of the copper it touches: a via placed on net A that
    touches only net B's copper is saved on net B (KiCad 10, both board.Save and pcbnew.SaveBoard), so no DRC
    can see the short and the intended connection is silently lost (knowledge/kicad_python.md). With
    ``check_nets`` every track and via whose net changed during the save is printed as a "NET CHANGED on save"
    warning on stderr; the list of (uuid, net before, net after) is returned."""
    import os
    import shutil
    import sys
    import pcbnew
    before = {t.m_Uuid.AsString(): t.GetNetname() for t in b.GetTracks()} if check_nets else {}
    pcbnew.SaveBoard(out, b)
    changed = []
    if check_nets:
        for t in b.GetTracks():
            u = t.m_Uuid.AsString()
            if u in before and before[u] != t.GetNetname():
                changed.append((u, before[u], t.GetNetname()))
        for u, was, now in changed[:20]:
            print("NET CHANGED on save: %s %s -> %s (likely: it touches only that net's copper)" % (u[:8], was, now),
                  file=sys.stderr)
        if len(changed) > 20:
            print("NET CHANGED on save: %d more" % (len(changed) - 20), file=sys.stderr)
    for ext in (".kicad_pro", ".kicad_dru"):
        s, d = os.path.splitext(src)[0] + ext, os.path.splitext(out)[0] + ext
        if os.path.exists(s) and os.path.abspath(s) != os.path.abspath(d):
            shutil.copyfile(s, d)
    return changed


def outline_rings(b):
    """The board outline as rings of (x, y) mm: every outline and cut-out of GetBoardPolygonOutlines, so notches
    and holes in the outline count. Empty when KiCad cannot build an outline."""
    import pcbnew
    T = pcbnew.ToMM
    ps = pcbnew.SHAPE_POLY_SET()
    if not b.GetBoardPolygonOutlines(ps, True):
        return []
    out = []
    for i in range(ps.OutlineCount()):
        for ch in [ps.Outline(i)] + [ps.Hole(i, h) for h in range(ps.HoleCount(i))]:
            pts = [(T(ch.CPoint(q).x), T(ch.CPoint(q).y)) for q in range(ch.PointCount())]
            if len(pts) >= 3:
                out.append(pts)
    return out


def edge_clearance(b, given=None, floor=0.3):
    """Copper-to-edge clearance to use: the value given, else the larger of floor and the board's own setting."""
    import pcbnew
    if given is not None:
        return given
    return max(floor, pcbnew.ToMM(b.GetDesignSettings().m_CopperEdgeClearance))


def _seg_pt(ax, ay, bx, by, px, py):
    import math
    dx, dy = bx - ax, by - ay
    L2 = dx * dx + dy * dy
    t = 0.0 if L2 == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / L2))
    return math.hypot(ax + t * dx - px, ay + t * dy - py)


def _seg_seg(a, b, c, d):
    def cr(p, q, r):
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
    d1, d2, d3, d4 = cr(a, b, c), cr(a, b, d), cr(c, d, a), cr(c, d, b)
    if d1 * d2 < 0 and d3 * d4 < 0:
        return 0.0
    return min(_seg_pt(*a, *b, *c), _seg_pt(*a, *b, *d), _seg_pt(*c, *d, *a), _seg_pt(*c, *d, *b))


def inside_rings(rings, x, y):
    """even-odd: (x, y) inside the outline these rings make"""
    ins = False
    for r in rings:
        n = len(r)
        for i in range(n):
            (ax, ay), (bx, by) = r[i], r[(i + 1) % n]
            if (ay > y) != (by > y) and x < ax + (y - ay) * (bx - ax) / (by - ay):
                ins = not ins
    return ins


def on_board(rings, a, b=None, half_width=0.0, edge=0.3):
    """True when a point (b None) or a segment a-b of half_width (a via radius, half a track width) lies inside the
    board outline and at least edge from it. A site wholly inside a notch touches no edge line, so a test against
    the edge lines alone passes it: the inside test catches it. No outline (rings empty): True."""
    if not rings:
        return True
    b = a if b is None else b
    if not inside_rings(rings, *a):
        return False
    need = half_width + edge
    for r in rings:
        n = len(r)
        for i in range(n):
            if _seg_seg(a, b, r[i], r[(i + 1) % n]) < need - 1e-6:
                return False
    return True
