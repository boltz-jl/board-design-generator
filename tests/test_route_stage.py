"""The route stage: coupled pairs, intra-pair skew, length groups, the gate.

Small synthetic boards: point-to-point pairs between 0402 resistors, two
single-ended nets, a length group over both.  Placed by hand so the geometry
is known; routed by ``pipeline.route_stage``.
"""
import math
import os
import shutil
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
from bdgen import agent as _agent                             # noqa: E402
_agent._ensure_designs_on_path()   # the framework and the bundled example

np = pytest.importorskip("numpy")

from bdgen.builder import BoardBuilder                        # noqa: E402
from bdgen.library import standard_library                    # noqa: E402
from bdgen.layout import copper, lengthmatch, pipeline        # noqa: E402
from bdgen.layout import pairs as pairs_mod                   # noqa: E402
from bdgen.layout import route as route_mod                   # noqa: E402
from bdgen.layout import serpentine as sp                     # noqa: E402
from bdgen.layout import spec                                 # noqa: E402
from bdgen.layout.model import Board, Layout, Segment         # noqa: E402
from bdgen.stackup import Layer, Stackup                      # noqa: E402

WIDTH = 0.18
GAP = 0.13
STACK = Stackup("rs4", layers=[
    Layer("RS_TOP", "signal"),
    Layer("RS_GND", "plane", dielectric_mm=0.2, pour=("GND",)),
    Layer("RS_IN", "signal", dielectric_mm=0.2),
    Layer("RS_BOT", "signal", dielectric_mm=0.2)])


def _design(npairs=3):
    b = BoardBuilder("pairs", standard_library())
    k = 1
    for i in range(npairs):
        for pol in "PN":
            b.resistor("100", "SA%d%s" % (i, pol), "D%d_%s" % (i, pol),
                       ref="R%d" % k)
            k += 1
        for pol in "PN":
            b.resistor("100", "D%d_%s" % (i, pol), "TA%d%s" % (i, pol),
                       ref="R%d" % k)
            k += 1
    for i in range(2):
        b.resistor("100", "SS%d" % i, "S%d" % i, ref="R%d" % k)
        k += 1
        b.resistor("100", "S%d" % i, "ST%d" % i, ref="R%d" % k)
        k += 1
    d = b.build()
    for i in range(npairs):
        for pol in "PN":
            n = d.nets["D%d_%s" % (i, pol)]
            n.diff_pair, n.polarity, n.net_class = "D%d" % i, pol, "lvds"
    return d


def _place(d, board, npairs=3, jog=3.0, far_single=False):
    lay = Layout(d.name, board)
    k = 1
    for i in range(npairs):
        y = 5 + 4 * i
        lay.place("R%d" % k, 5, y)
        lay.place("R%d" % (k + 1), 5, y + 1.0)
        lay.place("R%d" % (k + 2), 30, y + jog)
        lay.place("R%d" % (k + 3), 30, y + jog + 1.0)
        k += 4
    for i in range(2):
        y = 5 + 4 * npairs + 3 * i
        lay.place("R%d" % k, 5, y)
        lay.place("R%d" % (k + 1), 25 + 3 * i, y + 1.5)
        k += 2
    if far_single:
        p = lay.placements["R%d" % (k - 1)]
        lay.place(p.ref, 36, p.y + 4)
    return lay


def _setup(far_single=False):
    d = _design()
    board = Board(40.0, 30.0)
    ctx = pipeline.context(d, board)
    return d, ctx, _place(d, board, far_single=far_single)


def _cons(text):
    return spec.loads(text)[0]


GROUP = """
routing:
  pair_skew_mm: {default: 0.05}
  length_groups:
    bus: {nets: [D0_P, D1_P, D2_P, S0, S1], tolerance_mm: 0.2}
"""


def _stage(ctx, lay, cons=None, **kw):
    return pipeline.route_stage(ctx, lay, STACK, constraints=cons,
                                class_widths={"lvds": WIDTH},
                                class_gaps={"lvds": GAP}, **kw)


def _coupled_fraction(res, p, n, centre):
    """Share of P's length that has N on the same layer at exactly the pair's
    centre spacing, sampled every 0.05 mm."""
    ps = [s for s in res.segments if s.net == p]
    ns = [s for s in res.segments if s.net == n]
    tot = near = 0.0
    for s in ps:
        k = max(1, int(s.length / 0.05))
        for i in range(k):
            t = (i + 0.5) / k
            x = s.x0 + (s.x1 - s.x0) * t
            y = s.y0 + (s.y1 - s.y0) * t
            tot += s.length / k
            d = min((sp.pt_seg_dist(x, y, o.x0, o.y0, o.x1, o.y1)
                     for o in ns if o.layer == s.layer), default=1e9)
            if abs(d - centre) < 0.01:
                near += s.length / k
    return near / tot if tot else 0.0


# --------------------------------------------------------------------------
# the spec
# --------------------------------------------------------------------------

def test_the_spec_declares_pairs_groups_and_tolerances():
    cons = _cons("""
routing:
  pairs: [[USB_DP, USB_DM]]
  pair_skew_mm: {default: 0.1, lvds: 0.15}
  pair_gap_mm: {lvds: 0.13}
  delay_ps_per_mm: 6.9
  length_groups:
    bus_a: {nets: [CLK_P, D0], match: ["DQ*"], tolerance_mm: 0.5,
            pair_skew_mm: 0.05}
""")
    r = cons.routing
    assert r.pairs == [("USB_DP", "USB_DM")]
    assert r.pair_skew_mm == {"default": 0.1, "lvds": 0.15}
    assert r.pair_gap_mm == {"lvds": 0.13}
    assert r.delay_ps_per_mm == 6.9
    g = r.length_groups[0]
    assert (g.name, g.nets, g.match, g.tolerance_mm, g.pair_skew_mm) == \
        ("bus_a", ("CLK_P", "D0"), ("DQ*",), 0.5, 0.05)
    # a design without the section gets empty rules, not None
    assert _cons("notes: x").routing.length_groups == []


@pytest.mark.parametrize("bad", [
    "routing: {length_groups: {g: {nets: [A]}}}",            # no tolerance
    "routing: {length_groups: {g: {tolerance_mm: 1}}}",      # selects nothing
    "routing: {pairs: [[A]]}",
    "routing: {pairs: [[A, A]]}",
    "routing: {skew: 1}",                                    # unknown key
    "routing: {pair_skew_mm: {default: -1}}",
])
def test_the_spec_refuses_a_routing_section_it_cannot_trust(bad):
    with pytest.raises(spec.SpecError):
        _cons(bad)


def test_tolerances_come_from_the_spec_in_order_or_are_unchecked():
    from bdgen.layout.constraints import LengthGroup, RoutingRules
    r = RoutingRules(pair_skew_mm={"D0": 0.02, "lvds": 0.07, "default": 0.3})
    assert lengthmatch.pair_tolerance("D0", "lvds", r)[0] == 0.02
    assert lengthmatch.pair_tolerance("D1", "lvds", r)[0] == 0.07
    assert lengthmatch.pair_tolerance("D1", "sgmii", r)[0] == 0.3
    g = LengthGroup("g", nets=("D0_P",), tolerance_mm=1.0, pair_skew_mm=0.01)
    assert lengthmatch.pair_tolerance("D0", "lvds", r, g)[0] == 0.01
    # a class skew budget in ps becomes mm only with a stated delay
    r2 = RoutingRules(delay_ps_per_mm=5.0)
    assert lengthmatch.pair_tolerance("X", "lvds", r2)[0] == pytest.approx(2.0)
    assert lengthmatch.pair_tolerance("X", "lvds", RoutingRules())[0] is None


# --------------------------------------------------------------------------
# geometry shared with tools/length_tune.py
# --------------------------------------------------------------------------

def test_bump_gain_is_what_the_bump_path_adds():
    for h, c, k, s in ((0.5, 0.05, 1, 0.3), (1.0, 0.05, 3, 0.4),
                       (0.2, 0.08, 2, 0.6)):
        pts = sp.bump_path((0.0, 0.0), (1.0, 0.0), (0.0, 1.0), s, h, k, c)
        assert sp.path_len(pts) - 2 * s * k == pytest.approx(
            k * sp.bump_gain(h, c), abs=1e-9)
        assert sp.bump_height(sp.bump_gain(h, c), c) == pytest.approx(h)


def test_a_balanced_bump_adds_the_same_length_to_both_offsets():
    """Why coupled tuning keeps the pair matched: the turns of a bump cancel,
    so a parallel copy on either side gains what the centreline gains."""
    cl = [(-0.5, 0.0)] + sp.bump_path((0.0, 0.0), (1.0, 0.0), (0.0, 1.0),
                                      0.8, 0.9, 2, 0.11) + [(3.7, 0.0)]
    a = sp.offset_polyline(cl, 0.135)
    b = sp.offset_polyline(cl, -0.135)
    assert a is not None and b is not None
    assert sp.path_len(a) == pytest.approx(sp.path_len(cl), abs=1e-9)
    assert sp.path_len(b) == pytest.approx(sp.path_len(cl), abs=1e-9)
    # and a mitre too short for the offset is refused, not folded
    assert sp.offset_polyline([(0, 0), (0.05, 0), (0.1, 0.05)], 0.3) is None


# --------------------------------------------------------------------------
# pairs
# --------------------------------------------------------------------------

def test_pairs_come_from_the_netlist_the_spec_and_complete_names_only():
    d = _design(npairs=1)
    d.connect("RESET_N", ("R5", "1"))          # an active-low net, alone
    inv = pairs_mod.inventory(d, list(d.nets),
                              declared=[("SS0", "SS1")])
    assert inv["D0"] == ("D0_P", "D0_N")
    assert ("SS0", "SS1") in inv.values()
    assert not any("RESET_N" in v for v in inv.values())


def test_pairs_are_routed_as_coupled_pairs():
    d, ctx, lay = _setup()
    rep = _stage(ctx, lay, tune=False)
    res = lay.routes
    assert rep["pairs_declared"] == 3
    assert rep["pairs_coupled"] == 3, rep["pairs"]
    for name, info in rep["pairs"].items():
        assert info["coupled"], (name, info)
        # one gap, the lattice's nearest legal one to the plan's
        assert info["centre_mm"] >= WIDTH + route_mod.DEFAULT_CLEARANCE_MM \
            - 1e-9
        assert abs(info["gap_mm"] - GAP) < res.grid.pitch
        # same number of vias on both halves: they change layer as a pair
        assert info["vias"][0] == info["vias"][1]
        p, n = "%s_P" % name, "%s_N" % name
        # the trunk runs at exactly the pair spacing on one layer
        trunk_layers = {s.layer for s in res.segments if s.net == p
                        and s.length > 2.0}
        assert len(trunk_layers) == 1
        frac = _coupled_fraction(res, p, n, info["centre_mm"])
        assert frac >= 0.75, (name, frac)
    # The router's default (no coupled pairs, no surcharge) on the same
    # board, for scale: its halves never sit at the pair spacing.  (With the
    # old surcharge they run side by side, but 0.40 mm apart where the plan
    # asks 0.31: the grid's wide-net reservation forbids the nearer cell.)
    d2, ctx2, lay2 = _setup()
    old = route_mod.route(ctx2, lay2, STACK, class_widths={"lvds": WIDTH},
                          class_gaps={"lvds": GAP})
    assert not old.pairs
    old_frac = min(_coupled_fraction(old, "D%d_P" % i, "D%d_N" % i,
                                     rep["pairs"]["D%d" % i]["centre_mm"])
                   for i in range(3))
    assert old_frac < 0.75


def test_intra_pair_skew_is_tuned_within_tolerance():
    d, ctx, lay = _setup()
    raw = _stage(ctx, lay, tune=False)
    assert raw["max_skew_mm"] > 0.05, "nothing to tune: the test proves nothing"
    d, ctx, lay = _setup()
    rep = _stage(ctx, lay, _cons(GROUP))
    assert rep["max_skew_mm"] <= 0.05 + 1e-6, rep["pairs"]
    for name, info in rep["pairs"].items():
        assert info["skew_ok"] is True, (name, info)
        assert info["skew_tol_mm"] == 0.05
    assert rep["skew_failed"] == [] and rep["skew_unchecked"] == []


def test_skew_with_no_declared_tolerance_is_unchecked_not_passed():
    d, ctx, lay = _setup()
    rep = _stage(ctx, lay, None)
    assert sorted(rep["skew_unchecked"]) == ["D0", "D1", "D2"]
    assert all(v["skew_ok"] is None for v in rep["pairs"].values())


def test_a_length_group_is_matched_within_its_tolerance():
    # one single-ended member far longer than the rest, so the pairs
    # themselves have to be lengthened -- with coupled bumps
    d, ctx, lay = _setup(far_single=True)
    rep = _stage(ctx, lay, _cons(GROUP))
    g = rep["groups"][0]
    assert g["ok"], g
    assert g["spread_mm"] <= 0.2
    assert g["unrouted"] == []
    assert rep["tuning"]["decoupled"] == [], rep["tuning"]
    assert rep["tuning"]["added_mm"] > 20
    # tuning kept every pair within its skew tolerance and coupled
    assert rep["max_skew_mm"] <= 0.05 + 1e-6
    res = lay.routes
    for i in range(3):
        info = rep["pairs"]["D%d" % i]
        assert _coupled_fraction(res, "D%d_P" % i, "D%d_N" % i,
                                 info["centre_mm"]) >= 0.6
    # the summary carries it
    s = pipeline.summary(lay)
    assert s["length_groups"][0]["ok"] and s["pairs_coupled"] == 3
    assert s["max_intra_pair_skew_mm"] <= 0.05 + 1e-6
    assert s["unrouted_nets"] == []


def test_a_group_that_cannot_be_matched_is_reported_failed():
    d, ctx, lay = _setup(far_single=True)
    # no bump may be taller than its own mitres: nothing can be added
    rep = _stage(ctx, lay, _cons(GROUP),
                 tune_options=lengthmatch.TuneOptions(hmax_mm=0.05))
    g = rep["groups"][0]
    assert g["ok"] is False
    assert g["spread_mm"] > g["tolerance_mm"]
    assert rep["tuning"]["short"], rep["tuning"]
    assert pipeline.summary(lay)["length_groups"][0]["ok"] is False


def test_an_unrouted_member_fails_its_group():
    d, ctx, lay = _setup()
    cons = _cons(GROUP)
    cons.routing.length_groups[0].nets += ("SA0P",)   # a one-pad net
    rep = _stage(ctx, lay, cons)
    g = rep["groups"][0]
    assert g["ok"] is False and g["unrouted"] == ["SA0P"]


# --------------------------------------------------------------------------
# the gate
# --------------------------------------------------------------------------

def test_the_stage_leaves_no_rule_finding_on_its_own_copper():
    d, ctx, lay = _setup(far_single=True)
    rep = _stage(ctx, lay, _cons(GROUP))
    assert rep["gate"]["remaining"] == 0
    res = lay.routes
    rules = copper.Rules(route_mod.DEFAULT_CLEARANCE_MM,
                         route_mod.DEFAULT_HOLE_CLEARANCE_MM,
                         route_mod.DEFAULT_HOLE_TO_HOLE_MM)
    assert copper.check(res, ctx, lay, res.grid, rules) == []


def test_the_geometric_check_measures_each_rule_both_ways_round():
    from bdgen.layout.model import Via
    rules = copper.Rules(0.09, 0.254, 0.5)
    idx = copper.Index(rules)
    seg = copper.seg_item("A", "L1", (0, 0), (10, 0), 0.1)
    # 0.40 mm from the track: copper clears (0.14 mm), the hole does not
    via = copper.via_item(Via("B", 5, 0.4, 0.2, 0.42, "L1", "L2"),
                          ["L1", "L2"])
    for a, b in ((via, seg), (seg, via)):
        kind, actual, need = idx.shortfall(a, b)
        assert kind == "hole_clearance"
        assert actual == pytest.approx(0.25) and need == 0.254
    far = copper.via_item(Via("B", 5, 0.41, 0.2, 0.42, "L1", "L2"),
                          ["L1", "L2"])
    assert idx.shortfall(far, seg) is None
    # same net never conflicts; another layer has no copper clash
    assert idx.shortfall(copper.seg_item("A", "L1", (0, 0.1), (1, 0.1), 0.1),
                         seg) is None
    assert idx.shortfall(copper.seg_item("C", "L2", (0, 0), (10, 0), 0.1),
                         seg) is None
    # two different-net holes closer than the hole-to-hole rule
    v2 = copper.via_item(Via("C", 5.6, 0.4, 0.2, 0.42, "L1", "L2"),
                         ["L1", "L2"])
    assert idx.shortfall(via, v2)[0] == "hole_to_hole"


def test_the_gate_takes_up_a_net_that_breaks_a_rule():
    d, ctx, lay = _setup()
    _stage(ctx, lay, None, gate=False, tune=False)
    res = lay.routes
    rules = copper.Rules(route_mod.DEFAULT_CLEARANCE_MM,
                         route_mod.DEFAULT_HOLE_CLEARANCE_MM,
                         route_mod.DEFAULT_HOLE_TO_HOLE_MM)
    assert copper.check(res, ctx, lay, res.grid, rules) == []
    # a stray S0 track straight across the D0 pair
    p = next(s for s in res.segments if s.net == "D0_P" and s.length > 5)
    res.segments.append(Segment("S0", p.layer, (p.x0 + p.x1) / 2, p.y0 - 1,
                                (p.x0 + p.x1) / 2, p.y0 + 1, 0.1))
    found = copper.check(res, ctx, lay, res.grid, rules)
    assert {f["kind"] for f in found} == {"clearance"}
    assert {"S0", "D0_P"} <= {n for f in found for n in f["nets"]}
    out = pipeline._route_gate(res, ctx, lay, res.grid, rules,
                               {"D0": ("D0_P", "D0_N")},
                               first={"D0_P", "D0_N"})
    # the less critical net goes, the pair stays
    assert out["removed_nets"] == ["S0"] and out["remaining"] == 0
    assert "S0" in res.failed_nets and "D0_P" in res.routed_nets
    assert not any(s.net == "S0" for s in res.segments)


# --------------------------------------------------------------------------
# the pipeline
# --------------------------------------------------------------------------

def test_route_is_a_pipeline_stage():
    d = _design(npairs=2)
    board = Board(40.0, 30.0)
    with pytest.raises(ValueError):
        pipeline.run(d, board, seed=0, iterations=10, stop_after="route")
    cons = _cons("routing: {pair_skew_mm: {default: 0.1}}")
    layout, ctx, _g, _p = pipeline.run(
        d, board, seed=0, iterations=20, stop_after="route", stack=STACK,
        constraints=cons, route_options={"class_widths": {"lvds": WIDTH}})
    assert layout.stage == "routed" and layout.routes is not None
    assert "route" in layout.provenance["stage_seconds"]
    s = pipeline.summary(layout)
    for key in ("pairs_routed", "pairs_coupled", "max_intra_pair_skew_mm",
                "length_groups", "unrouted_nets", "route_gate_remaining"):
        assert key in s, key
    assert s["pairs_declared"] == 2
    assert s["route_gate_remaining"] == 0


def test_kicad_drc_finds_nothing_on_the_stage_copper(tmp_path):
    """The gate's own geometry is not the last word: KiCad's DRC under the
    fab's rule file, on the tuned board, finds no copper finding and nothing
    unconnected."""
    import json
    from bdgen.backends import kicad as kicad_mod
    try:
        kicad_mod.find_cli()
    except Exception:
        pytest.skip("kicad-cli not installed")
    from bdgen.backends import kicad_pcb
    from example_board import ESCAPE
    d, ctx, lay = _setup(far_single=True)
    _stage(ctx, lay, _cons(GROUP))
    base = str(tmp_path / "rs")
    kicad_pcb.write_project(d, STACK, base + ".kicad_pro", [], ESCAPE,
                            outline_mm=(40.0, 30.0))
    shutil.copy(os.path.join(ROOT, "references", "PCBWay_finest_tier.kicad_dru"),
                base + ".kicad_dru")
    kicad_pcb.write_pcb(d, STACK, base + ".kicad_pcb",
                        placement=pipeline.to_placement(lay),
                        outline_mm=(40.0, 30.0), routes=lay.routes,
                        fill=False, stamped_at="2026-01-01T00:00:00Z")
    out = base + ".drc.json"
    kicad_mod.run_cli("pcb", "drc", "--format", "json", "--severity-all",
                      "--output", out, base + ".kicad_pcb")
    with open(out, encoding="utf-8") as fh:
        drc = json.load(fh)
    bad = [v for v in drc["violations"]
           if v["type"] in ("clearance", "shorting_items", "hole_clearance",
                            "hole_to_hole", "track_dangling", "via_dangling",
                            "copper_edge_clearance", "tracks_crossing")]
    assert bad == [], bad
    assert drc.get("unconnected_items", []) == []
