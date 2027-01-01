"""Pair-aware BGA escape (bdgen.layout.pairescape) on small synthetic BGAs.

An 8 x 8, 0.8 mm-pitch ball grid of 0.40 mm round balls (a footprint built in
memory, so no library is needed), pairs leaving it to 0402 resistors.  The
escape planner is checked on its own (orthogonal and diagonal neighbour balls,
an outer and an inner row, a partner whose best site is taken) and through
``pipeline.route_stage``.
"""
import math
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

np = pytest.importorskip("numpy")

from bdgen.builder import BoardBuilder                        # noqa: E402
from bdgen.library import standard_library                    # noqa: E402
from bdgen.layout import copper, pipeline                     # noqa: E402
from bdgen.layout import geometry as geo                      # noqa: E402
from bdgen.layout import pairescape                           # noqa: E402
from bdgen.layout import route as route_mod                   # noqa: E402
from bdgen.layout.model import Board, Layout                  # noqa: E402
from bdgen.model import Part, Pin                             # noqa: E402
from bdgen.stackup import Layer, Stackup                      # noqa: E402

FP = "bdgen-test:BGA64_P0.8"
PITCH = 0.8
ROWS = "ABCDEFGH"
WIDTH = 0.18
GAP = 0.13
STACK = Stackup("pe4", layers=[
    Layer("PE_TOP", "signal"),
    Layer("PE_GND", "plane", dielectric_mm=0.2, pour=("GND",)),
    Layer("PE_IN", "signal", dielectric_mm=0.2),
    Layer("PE_BOT", "signal", dielectric_mm=0.2)])
#: the escape planner's grid geometry: a 0.20 mm hole rule, as on the bundled
#: example's fabricator, so the 0.8 mm diagonal gap site clears a 0.40 mm ball
RULES = dict(hole_clearance_mm=0.20, hole_to_hole_mm=0.5)


def _bga_geom():
    pads = []
    for r, row in enumerate(ROWS):
        for c in range(8):
            pads.append(geo.Pad("%s%d" % (row, c + 1), (c - 3.5) * PITCH,
                                (r - 3.5) * PITCH, 0.40, 0.40, "circle"))
    box = geo.Box(-3.6, -3.6, 3.6, 3.6)
    return geo.FootprintGeom(FP, tuple(pads), courtyard=box, body=box)


def _library():
    lib = standard_library()
    pins = [Pin("%s%d" % (row, c + 1), "IO_%s%d" % (row, c + 1))
            for row in ROWS for c in range(8)]
    lib.add(Part("test_bga64", "TBGA64", footprint=FP, pins=pins))
    geo._CACHE[FP] = _bga_geom()
    return lib


def _design(balls):
    """``balls``: ``[(p_ball, n_ball)]``; each pair runs to two 0402s."""
    b = BoardBuilder("pe", _library())
    b.place("test_bga64", ref="U1")
    k = 1
    for i, (bp, bn) in enumerate(balls):
        b.resistor("100", "D%d_P" % i, "TP%d" % i, ref="R%d" % k)
        b.resistor("100", "D%d_N" % i, "TN%d" % i, ref="R%d" % (k + 1))
        b.wire("D%d_P" % i, ("U1", bp))
        b.wire("D%d_N" % i, ("U1", bn))
        k += 2
    d = b.build()
    for i in range(len(balls)):
        for pol in "PN":
            n = d.nets["D%d_%s" % (i, pol)]
            n.diff_pair, n.polarity, n.net_class = "D%d" % i, pol, "lvds"
    return d


def _setup(balls, far=(24.0, 10.0)):
    d = _design(balls)
    board = Board(30.0, 20.0)
    ctx = pipeline.context(d, board)
    lay = Layout(d.name, board)
    lay.place("U1", 8.0, 10.0)
    for i in range(len(balls)):
        y = far[1] - 2.0 * (len(balls) - 1) + 4.0 * i
        lay.place("R%d" % (2 * i + 1), far[0], y)
        lay.place("R%d" % (2 * i + 2), far[0], y + 1.0)
    return d, ctx, lay


def _grid(ctx, lay):
    return route_mod.RouteGrid(ctx, lay, STACK, **RULES)


def _terms(grid, ctx, p, n):
    tp = grid.terminal(p, next(x for x in ctx.net_pads[p] if x.ref == "U1"))
    tn = grid.terminal(n, next(x for x in ctx.net_pads[n] if x.ref == "U1"))
    return tp, tn


def _plan(balls, k=0, toward=(24.0, 10.0), block=None):
    d, ctx, lay = _setup(balls)
    grid = _grid(ctx, lay)
    if block is not None:
        block(grid, ctx, lay)
    p, n = "D%d_P" % k, "D%d_N" % k
    tp, tn = _terms(grid, ctx, p, n)
    e, why = pairescape.plan_end(grid, ctx, lay, p, n, tp, tn, toward)
    return e, why, grid, (tp, tn)


def _dir(item):
    return (item.via_xy[0] - item.ball_xy[0], item.via_xy[1] - item.ball_xy[1])


def _legal(e, grid):
    """Both escapes clear each other and every other pad, exactly."""
    rules = pairescape._rules(grid, 0.0)
    assert pairescape._partners_ok(e.p, e.n, rules, grid)
    idx = pairescape.index(grid, grid.ctx, grid.layout)
    for it in (e.p, e.n):
        nid = grid.net_id[it.net]
        dog = None if it.in_pad else it.ball_xy
        assert pairescape._pads_ok(idx.obs, nid, it.via_xy[0], it.via_xy[1],
                                   dog, rules, grid, 0.0)


# --------------------------------------------------------------------------
# the planner
# --------------------------------------------------------------------------

def test_orthogonal_neighbours_leave_on_parallel_dogbones():
    # D4/D5: P and N side by side in a row, inner balls
    e, why, grid, _t = _plan([("D4", "D5")])
    assert e is not None, why
    assert e.kind == "parallel"
    dp, dn = _dir(e.p), _dir(e.n)
    assert dp == pytest.approx(dn, abs=0.14)       # same direction
    # the two vias stand one ball pitch apart, side by side
    sep = math.dist(e.p.via_xy, e.n.via_xy)
    assert sep == pytest.approx(PITCH, abs=0.2)
    # and they head for the far end (+x)
    assert dp[0] > 0
    _legal(e, grid)


def test_diagonal_neighbours_leave_on_parallel_dogbones():
    e, why, grid, _t = _plan([("D4", "E5")])
    assert e is not None, why
    assert e.kind == "parallel"
    assert _dir(e.p) == pytest.approx(_dir(e.n), abs=0.14)
    # perpendicular to the pair's own diagonal: sqrt(2) pitches apart
    assert math.dist(e.p.via_xy, e.n.via_xy) == pytest.approx(
        math.sqrt(2) * PITCH, abs=0.2)
    _legal(e, grid)


def test_an_outer_row_pair_leaves_outward_and_an_inner_one_still_escapes():
    # outer column 8 (x max), heading +x: dogbones point out of the field
    e, why, grid, _t = _plan([("C8", "D8")])
    assert e is not None, why
    assert _dir(e.p)[0] > 0 and _dir(e.n)[0] > 0
    _legal(e, grid)
    # an inner pair, heading the same way, also escapes
    e2, why2, grid2, _t = _plan([("D3", "E3")])
    assert e2 is not None, why2
    assert e2.kind in ("parallel", "mirrored")
    _legal(e2, grid2)


def test_a_partner_whose_best_site_is_taken_gets_another_pair_of_sites():
    free, _w, grid0, _t = _plan([("D4", "D5")])
    best_n = free.n.cell

    def block(grid, ctx, lay):
        # another net's via standing on N's preferred site
        nid = grid.net_id["TP0"]
        grid.place_via_copper(best_n[0], best_n[1], nid)

    e, why, grid, _t = _plan([("D4", "D5")], block=block)
    assert e is not None, why
    assert e.n.cell != best_n and e.p.cell != best_n
    _legal(e, grid)
    # neither half lands within the blocker's via pitch
    for it in (e.p, e.n):
        assert max(abs(it.cell[0] - best_n[0]),
                   abs(it.cell[1] - best_n[1])) >= grid.via_pitch_cells - 1


def test_an_end_that_is_not_two_balls_of_one_grid_is_left_alone():
    d, ctx, lay = _setup([("D4", "D5")])
    grid = _grid(ctx, lay)
    tp = grid.terminal("D0_P", next(x for x in ctx.net_pads["D0_P"]
                                    if x.ref != "U1"))
    tn = grid.terminal("D0_N", next(x for x in ctx.net_pads["D0_N"]
                                    if x.ref != "U1"))
    e, why = pairescape.plan_end(grid, ctx, lay, "D0_P", "D0_N", tp, tn,
                                 (8.0, 10.0))
    assert e is None and why == ""


def test_a_committed_escape_is_given_back_by_a_rip_up():
    e, why, grid, _t = _plan([("D4", "D5")])
    before = grid.occ.copy(), grid.viak.copy(), grid.vctr.copy()
    for it in (e.p, e.n):
        pairescape.commit(grid, it)
    assert (grid.occ != before[0]).any()
    grid.rip_up("D0_P")
    grid.rip_up("D0_N")
    assert (grid.occ == before[0]).all()
    assert (grid.viak == before[1]).all()
    assert (grid.vctr == before[2]).all()


# --------------------------------------------------------------------------
# through the route stage
# --------------------------------------------------------------------------

BALLS = [("C4", "C5"), ("E4", "F5"), ("D7", "E7"), ("B8", "C8"),
         ("G6", "G7"), ("A5", "A6")]


def _mirror(ball):
    """The ball facing ``ball`` on a second package turned to face the
    first: the same row, the column mirrored."""
    return ball[0] + str(9 - int(ball[1:]))


def _stage(escape=True):
    """Six pairs (orthogonal and diagonal neighbours, inner and outer rows)
    from one ball grid to another 14 mm away: both ends are escapes."""
    b = BoardBuilder("pe2", _library())
    b.place("test_bga64", ref="U1")
    b.place("test_bga64", ref="U2")
    for i, (bp, bn) in enumerate(BALLS):
        b.wire("D%d_P" % i, ("U1", bp), ("U2", _mirror(bp)))
        b.wire("D%d_N" % i, ("U1", bn), ("U2", _mirror(bn)))
    d = b.build()
    for i in range(len(BALLS)):
        for pol in "PN":
            n = d.nets["D%d_%s" % (i, pol)]
            n.diff_pair, n.polarity, n.net_class = "D%d" % i, pol, "lvds"
    board = Board(30.0, 20.0)
    ctx = pipeline.context(d, board)
    lay = Layout(d.name, board)
    lay.place("U1", 8.0, 10.0)
    lay.place("U2", 22.0, 10.0)
    rep = pipeline.route_stage(ctx, lay, STACK, class_widths={"lvds": WIDTH},
                               class_gaps={"lvds": GAP},
                               pair_escape=escape, **RULES)
    return d, ctx, lay, rep


def test_pairs_leave_the_ball_grid_coupled_through_their_escapes():
    d, ctx, lay, rep = _stage()
    res = lay.routes
    assert rep["pairs_coupled"] == len(BALLS), rep["pairs"]
    assert rep["completion"] == 1.0
    kinds = [k for info in rep["pairs"].values() for k in info["escape"]]
    # every end is two balls of a grid; nearly all leave on planned escapes
    # (an end whose sites earlier pairs' copper has taken says "none" and
    # breaks out from the balls, as before)
    assert all(kinds) and sum(k != "none" for k in kinds) >= len(kinds) - 2
    assert kinds.count("parallel") >= len(BALLS)
    for name, info in rep["pairs"].items():
        # a via pair: the halves change layer together, unless the pads'
        # order differs at the two ends (a crossed pair needs one more)
        if not info["reason"].startswith("crossed"):
            assert info["vias"][0] == info["vias"][1], (name, info)
    esc = [v for v in res.vias if v.kind == "fanout"]
    assert len(esc) == 2 * sum(k != "none" for k in kinds)
    # every escape has its dogbone, ball to via, at the grid's trace width
    for v in esc:
        assert any(s.net == v.net and s.layer == res.grid.layer_name[0]
                   and math.isclose(s.x1, v.x, abs_tol=1e-3)
                   and math.isclose(s.y1, v.y, abs_tol=1e-3)
                   for s in res.segments), v
    assert rep["gate"]["remaining"] == 0 and rep["gate"]["found"] == 0
    rules = copper.Rules(route_mod.DEFAULT_CLEARANCE_MM,
                         RULES["hole_clearance_mm"], RULES["hole_to_hole_mm"])
    assert copper.check(res, ctx, lay, res.grid, rules) == []


def test_without_the_pair_escape_fewer_pairs_couple():
    """The A/B: the same board with breakouts from the balls themselves."""
    _d, _c, _l, on = _stage(True)
    _d, _c, _l, off = _stage(False)
    assert on["pairs_coupled"] > off["pairs_coupled"], (on["pairs"],
                                                        off["pairs"])


# --------------------------------------------------------------------------
# trunk corners
# --------------------------------------------------------------------------

def test_a_trunk_turn_is_refused_where_the_outer_track_corner_is_blocked():
    from bdgen.layout import pairs as pairs_mod
    fb = np.ones((20, 20), dtype=bool)
    # travelling +x (direction 1), turning to +y (direction 3) at (10, 10)
    offs = (2, -1, 1, -2)
    assert pairs_mod._corner_fits(fb, 10, 10, 1, 3, offs)
    # the k = 2 track's mitre corner, two cells along both normals
    n1, n2 = (1, 0), (0, -1)
    fb[10 + 2 * (n1[0] + n2[0]), 10 + 2 * (n1[1] + n2[1])] = False
    assert not pairs_mod._corner_fits(fb, 10, 10, 1, 3, offs)
    # the same blocked cell is no obstacle to a pair that only offsets by 1
    assert pairs_mod._corner_fits(fb, 10, 10, 1, 3, (1, -1))
