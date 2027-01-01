"""Routability as a placement objective (bdgen/layout/routefield.py), bus
corridors (contracts.Corridor) and the escape budget per IC
(routability.escape_budget), on small synthetic placements."""
from __future__ import annotations

import numpy as np
import pytest

from bdgen.layout import contracts as C
from bdgen.layout import cost as K
from bdgen.layout import geometry as geo
from bdgen.layout import routability as RA
from bdgen.layout import routefield as RF
from bdgen.layout.geometry import Box, Pad
from bdgen.layout.model import Board, Layout, PadRef


class _Geom:
    def __init__(self, pads, keepout):
        self.pads = pads
        self.keepout = keepout
        self.smd_only = all(p.kind == "smd" for p in pads)


class _Design:
    """What the contract views read off a design: nets and instances."""

    def __init__(self):
        self.name = "synth"
        self.nets = {}
        self.instances = {}


class Ctx:
    """The parts of LayoutContext the estimate, the field, the placement
    state and the contracts read, without a real Design."""

    def __init__(self, board):
        self.design = _Design()
        self.board = board
        self.refs = []
        self.geom = {}
        self.keepout = {}
        self.pads = {}
        self.height = {}
        self.net_pads = {}
        self.plane_nets = set()
        self.routable_nets = []
        self.signal_nets = []
        self.keepouts = ()

    def part(self, ref, pads, keepout=None):
        if keepout is None:
            xs = [p.x for p in pads]
            ys = [p.y for p in pads]
            keepout = Box(min(xs) - 0.4, min(ys) - 0.4, max(xs) + 0.4,
                          max(ys) + 0.4)
        self.geom[ref] = _Geom(pads, keepout)
        self.keepout[ref] = keepout
        self.pads[ref] = {p.number: p for p in pads}
        self.refs = sorted(self.geom)

    def connect(self, net, *ends, plane=False):
        out = []
        for ref, pin in ends:
            q = self.pads[ref][pin]
            out.append(PadRef(ref, pin, q.x, q.y, q.through, q.w, q.h))
        self.net_pads.setdefault(net, []).extend(out)
        if plane:
            self.plane_nets.add(net)
        else:
            if net not in self.routable_nets:
                self.routable_nets.append(net)
                self.signal_nets.append(net)

    def keepout_box(self, p):
        return geo.rotated_box(self.keepout[p.ref], p.x, p.y, p.rotation,
                               p.flipped)

    def pad_xy(self, p, pad):
        return geo.transform(pad.local_x, pad.local_y, p.x, p.y, p.rotation,
                             p.flipped)


def _two_pin(w=0.3):
    return [Pad("1", -0.25, 0.0, w, w), Pad("2", 0.25, 0.0, w, w)]


def _ic(n_side=8, pitch=0.5):
    """A square IC with ``n_side`` pads per side (a QFN-like ring)."""
    pads, k = [], 1
    half = (n_side - 1) * pitch / 2
    edge = half + 0.6
    for i in range(n_side):
        off = -half + i * pitch
        for x, y, w, h in ((-edge, off, 0.6, 0.25), (edge, off, 0.6, 0.25),
                           (off, -edge, 0.25, 0.6), (off, edge, 0.25, 0.6)):
            pads.append(Pad(str(k), x, y, w, h))
            k += 1
    return pads


def _cap_cluster(pitch, n=48):
    """``n`` decoupling caps (both pads on GND, a plane) packed at
    ``pitch`` round an IC whose 32 pins each go to a far resistor."""
    ctx = Ctx(Board(60.0, 60.0, margin_mm=1.0))
    lay = Layout("synth", ctx.board)
    ctx.part("U1", _ic())
    lay.place("U1", 30.0, 30.0)
    ends = []
    for k in range(n):
        ref = "C%d" % k
        ctx.part(ref, _two_pin())
        ang = 2 * np.pi * k / n
        r = 4.0 + pitch * (k % 3)
        lay.place(ref, 30.0 + r * np.cos(ang), 30.0 + r * np.sin(ang))
        ends += [(ref, "1"), (ref, "2")]
    ctx.connect("GND", *ends, plane=True)
    for k, q in enumerate(ctx.geom["U1"].pads):
        ref = "R%d" % k
        ctx.part(ref, _two_pin())
        ang = 2 * np.pi * k / 32
        lay.place(ref, 30.0 + 24.0 * np.cos(ang), 30.0 + 24.0 * np.sin(ang))
        ctx.connect("S%d" % k, ("U1", q.number), (ref, "1"))
    rules = RA.Rules(signal_layers=("F.Cu", "B.Cu"))
    return ctx, lay, rules


def _crossing(spread):
    """60 two-pin nets between two columns of parts on one layer; packed
    into a corner, or spread over the board."""
    ctx = Ctx(Board(50.0, 50.0, margin_mm=1.0))
    lay = Layout("synth", ctx.board)
    for k in range(60):
        a, b = "A%d" % k, "B%d" % k
        ctx.part(a, [Pad("1", -0.5, 0, 0.5, 0.5), Pad("2", 0.5, 0, 0.5, 0.5)])
        ctx.part(b, [Pad("1", -0.5, 0, 0.5, 0.5), Pad("2", 0.5, 0, 0.5, 0.5)])
        if spread:
            lay.place(a, 4.0, 2.0 + k * 0.75)
            lay.place(b, 46.0, 2.0 + ((k * 7) % 60) * 0.75)
        else:
            lay.place(a, 3.0 + (k % 6) * 1.4, 2.0 + (k // 6) * 0.9)
            lay.place(b, 13.0 + (k % 6) * 1.4,
                      2.0 + ((k * 7) % 60 // 6) * 0.9)
        ctx.connect("N%d" % k, (a, "2"), (b, "1"))
    return ctx, lay, RA.Rules(signal_layers=("F.Cu",), top="F.Cu",
                              bottom="B.Cu")


# -- 1. the field --------------------------------------------------------

def test_field_prices_a_packed_cap_cluster_and_not_a_spread_one():
    ctx, lay, rules = _cap_cluster(0.9)
    st = K.PlacementState(ctx, lay)
    f = RF.Field(ctx, rules, resolution_mm=0.05)
    assert not f.ready and f.energy(st) == 0.0
    f.refresh(st)
    packed = f.energy(st)
    assert packed > 0
    assert f.history[-1]["via_overflow"] > 0
    ctx2, lay2, _r = _cap_cluster(0.9, n=8)
    st2 = K.PlacementState(ctx2, lay2)
    f2 = RF.Field(ctx2, rules, resolution_mm=0.05)
    f2.refresh(st2)
    assert f2.energy(st2) < packed


def test_part_cost_is_the_exact_change_in_the_field_energy():
    """The legaliser's incremental score must agree with the full term: a
    part's cost difference between two spots equals the energy difference,
    because nothing else in the energy depends on that part."""
    ctx, lay, rules = _cap_cluster(0.9)
    st = K.PlacementState(ctx, lay)
    f = RF.Field(ctx, rules, resolution_mm=0.05)
    f.refresh(st)
    for ref in ("C3", "C17", "R5"):
        i = st.idx[ref]
        a = (st.x[i], st.y[i])
        b = (a[0] + 7.3, a[1] - 4.1)
        e_a = f.energy(st)
        c_a = f.part_cost(st, i)
        st.x[i], st.y[i] = b
        e_b = f.energy(st)
        st.x[i], st.y[i] = a
        c_b = f.part_cost(st, i, *b)
        assert (st.x[i], st.y[i]) == a            # part_cost restores it
        assert c_a >= 0 and c_b >= 0
        assert e_a - e_b == pytest.approx(c_a - c_b, abs=1e-6)


def test_gradient_points_downhill():
    ctx, lay, rules = _cap_cluster(0.9)
    st = K.PlacementState(ctx, lay)
    f = RF.Field(ctx, rules, resolution_mm=0.05)
    f.refresh(st)
    e0, gx, gy = f.gradient(st)
    assert e0 == pytest.approx(f.energy(st))
    moved = 0
    for i in np.argsort(-np.hypot(gx, gy))[:5]:
        g = np.hypot(gx[i], gy[i])
        if g < 1e-9:
            continue
        x, y = st.x[i], st.y[i]
        step = 0.05 / g
        assert (f.part_cost(st, i, x - step * gx[i], y - step * gy[i])
                < f.part_cost(st, i, x, y)), st.refs[i]
        moved += 1
    assert moved


def test_edge_energy_is_price_weighted_rudy_demand():
    """An edge's energy is its length times the mean price over its box:
    on a uniform price it is length times that price."""
    ctx, lay, rules = _crossing(spread=False)
    st = K.PlacementState(ctx, lay)
    f = RF.Field(ctx, rules, resolution_mm=0.05)
    f.refresh(st)
    f.pc = np.full_like(f.pc, 0.5)
    cum = np.zeros((f.ncy + 1, f.ncx + 1))
    cum[1:, 1:] = np.cumsum(np.cumsum(f.pc, 0), 1) * f.cell_mm ** 2
    f.cum = cum
    e = f._edge_energy(np.array([10.0]), np.array([10.0]),
                       np.array([20.0]), np.array([14.0]))
    assert e[0] == pytest.approx(0.5 * 14.0, rel=1e-6)


def test_descending_the_field_lowers_the_estimates_overflow():
    """A few hundred plain steps down the field's gradient, refreshed as the
    placer does, unpack a dense corner: the estimate's own overflow falls."""
    ctx, lay, rules = _crossing(spread=False)
    st = K.PlacementState(ctx, lay)
    before = RA.estimate(ctx, lay, rules, cell_mm=2.5, resolution_mm=0.1)
    f = RF.Field(ctx, rules, resolution_mm=0.1, every=10)
    for it in range(60):
        if it % f.every == 0:
            f.refresh(st)
        _e, gx, gy = f.gradient(st)
        g = np.hypot(gx, gy)
        scale = np.where(g > 1e-12, 0.3 * np.tanh(g / max(np.median(g[g > 0])
                                                          if (g > 0).any()
                                                          else 1.0, 1e-12))
                         / np.where(g > 1e-12, g, 1.0), 0.0)
        st.x -= scale * gx
        st.y -= scale * gy
        u = ctx.board.usable
        st.x = np.clip(st.x, u.x0 + 1.0, u.x1 - 1.0)
        st.y = np.clip(st.y, u.y0 + 1.0, u.y1 - 1.0)
    after_lay = Layout("synth", ctx.board)
    st.store(after_lay)
    after = RA.estimate(ctx, after_lay, rules, cell_mm=2.5, resolution_mm=0.1)
    assert after.overflow_mm() < before.overflow_mm()
    assert f.refreshes == 6


def test_field_rejects_unknown_options():
    ctx, _lay, rules = _crossing(spread=False)
    with pytest.raises(TypeError):
        RF.Field(ctx, rules, evry=3)


def test_weights_route_is_off_by_default():
    assert K.Weights().route == 0.0


# -- 2. corridors --------------------------------------------------------

def _two_ics_and_a_passive(px=30.0, py=30.0):
    ctx = Ctx(Board(60.0, 60.0, margin_mm=1.0))
    lay = Layout("synth", ctx.board)
    big = [Pad(str(k), -2.0 + (k % 9) * 0.5, -2.0 + (k // 9) * 0.5, 0.3, 0.3)
           for k in range(81)]
    ctx.part("U1", big)
    ctx.part("U2", big)
    ctx.part("R1", _two_pin())
    lay.place("U1", 10.0, 30.0)
    lay.place("U2", 50.0, 30.0)
    lay.place("R1", px, py)
    for k in range(16):
        ctx.connect("BUS%d" % k, ("U1", str(k)), ("U2", str(k)))
    return ctx, lay


def test_corridor_box_runs_between_the_named_sides():
    ctx, lay = _two_ics_and_a_passive()
    cor = C.Corridor("bus", a="U1", a_side="right", b="U2", b_side="left",
                     tracks=16, layers=("In1", "In2"))
    view = C.LayoutView(ctx, lay)
    b = cor.box(view)
    u1, u2 = view.box("U1"), view.box("U2")
    assert b.x0 == pytest.approx(u1.x1) and b.x1 == pytest.approx(u2.x0)
    assert b.y1 - b.y0 == pytest.approx(8 * C.CORRIDOR_PITCH_MM)
    assert cor.axis(view) == "h"
    vert = C.Corridor("v", a="U1", a_side="bottom", b="U2", b_side="bottom",
                      width_mm=2.0)
    assert vert.axis(view) == "v" or vert.box(view).h < vert.box(view).w


def test_a_part_in_a_corridor_is_a_finding_and_the_cost_pushes_it_out():
    ctx, lay = _two_ics_and_a_passive()
    cor = C.Corridor("bus", a="U1", a_side="right", b="U2", b_side="left",
                     width_mm=3.0)
    from bdgen.layout.constraints import LayoutConstraints
    cons = LayoutConstraints(corridors=[cor])
    ctx.constraints = cons
    view = C.LayoutView(ctx, lay)
    found = list(cor.findings(view))
    assert [f.refs for f in found] == [("R1",)]
    assert found[0].excess > 0 and found[0].rule == "layout.corridor"
    # the end parts themselves are never findings
    assert not list(cor.findings(view, only="U1"))
    st = K.PlacementState(ctx, lay)
    i = st.idx["R1"]
    st.y[i] += 1.2          # across the band edge, so the way out is defined
    total, gx, gy = C.cost(st, grad=True)
    assert total > 0
    before = total
    st.y[i] -= 0.5 * np.sign(gy[i])
    assert C.cost(st) < before
    # clear of the band: nothing
    ctx2, lay2 = _two_ics_and_a_passive(py=50.0)
    assert not list(cor.findings(C.LayoutView(ctx2, lay2)))


def test_corridor_keepout_moves_an_intruder_in_the_legaliser():
    from bdgen.layout import legalize as L
    from bdgen.layout.constraints import LayoutConstraints
    ctx, lay = _two_ics_and_a_passive(py=30.5)
    cons = LayoutConstraints(corridors=[C.Corridor(
        "bus", a="U1", a_side="right", b="U2", b_side="left",
        width_mm=3.0)])
    ko = C.corridor_keepouts(ctx, cons, lay)
    assert len(ko) == 1 and set(ko[0].exempt) == {"U1", "U2"}
    ctx.keepouts = tuple(ko)
    st = K.PlacementState(ctx, lay)
    free = ~st.locked
    u1 = (st.x[st.idx["U1"]], st.y[st.idx["U1"]])
    for _ in range(5):
        L._contain(st, ctx.board, free)
    out = Layout("synth", ctx.board)
    st.store(out)
    assert not list(cons.corridors[0].findings(C.LayoutView(ctx, out)))
    assert (st.x[st.idx["U1"]], st.y[st.idx["U1"]]) == u1


def test_corridor_spec_is_parsed_and_validated():
    from bdgen.layout import spec
    cons, _b = spec.loads(
        "corridors:\n  bus:\n    from: [U1, right]\n    to: [U2, left]\n"
        "    tracks: 32\n    layers: [In1.Cu, In2.Cu]\n"
        "    nets: ['LVDS_*']\n    exempt: [R9]\n")
    (cor,) = cons.corridors
    assert (cor.a, cor.a_side, cor.b, cor.b_side) == ("U1", "right", "U2",
                                                      "left")
    assert cor.tracks == 32 and cor.width() == pytest.approx(16 * 0.2)
    assert cor.nets == ("LVDS_*",) and cor.exempt == ("R9",)
    assert C.items(cons) == [cor]
    cons, _b = spec.loads("corridors:\n  b:\n    box_mm: [1, 2, 30, 4]\n"
                          "    width_mm: 2\n")
    assert cons.corridors[0].box_mm == (1.0, 2.0, 30.0, 4.0)
    for bad in ("corridors:\n  b:\n    from: [U1, east]\n    to: [U2, left]\n"
                "    tracks: 4\n",
                "corridors:\n  b:\n    from: [U1, right]\n    to: [U2, left]\n",
                "corridors:\n  b:\n    box_mm: [1, 2, 3, 4]\n"
                "    from: [U1, right]\n    width_mm: 1\n",
                "corridors:\n  b:\n    box_mm: [1, 2, 3, 4]\n    tracks: 2.5\n"):
        with pytest.raises(spec.SpecError):
            spec.loads(bad)


def test_the_supply_model_honours_a_corridor():
    """Inside a corridor its tracks leave supply along its axis and its own
    nets' demand is carried by it; outside, nothing changes."""
    ctx, lay = _two_ics_and_a_passive(py=50.0)
    rules = RA.Rules(signal_layers=("F.Cu", "In1", "In2", "B.Cu"))
    plain = RA.estimate(ctx, lay, rules, cell_mm=2.5, resolution_mm=0.1)
    from bdgen.layout.constraints import LayoutConstraints
    cons = LayoutConstraints(corridors=[C.Corridor(
        "bus", a="U1", a_side="right", b="U2", b_side="left", tracks=16,
        layers=("In1", "In2"), nets=("BUS*",))])
    res = RA.corridor_reservations(ctx, lay, cons, rules)
    assert res[0]["axis"] == "h" and res[0]["tracks"] == 16
    assert res[0]["nets"] == sorted("BUS%d" % k for k in range(16))
    held = RA.estimate(ctx, lay, rules, cell_mm=2.5, resolution_mm=0.1,
                       corridors=res)
    cy = int((30.0 - held.y0) // held.cell_mm)
    cx = int((30.0 - held.x0) // held.cell_mm)
    assert held.supply_h[cy, cx] < plain.supply_h[cy, cx]
    assert held.supply_v[cy, cx] == pytest.approx(plain.supply_v[cy, cx])
    assert held.demand_h[cy, cx] < plain.demand_h[cy, cx]
    far = (int((55.0 - held.y0) // held.cell_mm), cx)
    assert held.supply_h[far] == pytest.approx(plain.supply_h[far])


# -- 3. escape budget ----------------------------------------------------

def test_escape_budget_flags_an_ic_walled_in_by_its_caps():
    ctx, lay, rules = _cap_cluster(0.6, n=72)
    for k in range(72):       # pack the caps right against the IC
        ang = 2 * np.pi * k / 72
        r = 3.6 + 0.7 * (k % 2)
        lay.place("C%d" % k, 30.0 + r * np.cos(ang), 30.0 + r * np.sin(ang))
    tight = RA.escape_budget(ctx, lay, rules, radius_mm=1.5)
    (u1,) = [d for d in tight if d["ref"] == "U1"]
    assert u1["signal_pins"] == 32
    assert u1["competing_vias"] > 0 and u1["crowding"]
    ctx2, lay2, _r = _cap_cluster(0.6, n=72)
    for k in range(72):       # the same caps, a few millimetres out
        ang = 2 * np.pi * k / 72
        lay2.place("C%d" % k, 30.0 + 9.0 * np.cos(ang),
                   30.0 + 9.0 * np.sin(ang))
    loose = [d for d in RA.escape_budget(ctx2, lay2, rules, radius_mm=1.5)
             if d["ref"] == "U1"][0]
    assert loose["competing_vias"] == 0
    assert loose["shortfall"] < u1["shortfall"]
    assert u1["shortfall"] > 0 >= loose["shortfall"]
    # only ICs: the two-pin parts are below escape_min_pins
    assert {d["ref"] for d in tight} == {"U1"}


def test_escape_budget_rule_warns_with_the_crowding_parts():
    from bdgen.rules import layout as L
    from bdgen.layout import spec
    ctx, lay, rules = _cap_cluster(0.6, n=72)
    for k in range(72):
        ang = 2 * np.pi * k / 72
        r = 3.6 + 0.7 * (k % 2)
        lay.place("C%d" % k, 30.0 + r * np.cos(ang), 30.0 + r * np.sin(ang))
    cons, _b = spec.loads("routability:\n  escape_radius_mm: 1.5\n")
    out = list(L.EscapeBudget().check(None, {
        "layout": lay, "layout_ctx": ctx, "constraints": cons,
        "routability_rules": rules}))
    assert out and out[0].refs[0] == "U1"
    assert out[0].severity.value == "warning"
    assert out[0].data["shortfall"] > 0
    assert any(r.startswith("C") for r in out[0].refs[1:])


def test_field_pushes_support_parts_out_of_a_short_ics_ring():
    ctx, lay, rules = _cap_cluster(0.6, n=72)
    for k in range(72):
        ang = 2 * np.pi * k / 72
        r = 3.6 + 0.7 * (k % 2)
        lay.place("C%d" % k, 30.0 + r * np.cos(ang), 30.0 + r * np.sin(ang))
    st = K.PlacementState(ctx, lay)
    f = RF.Field(ctx, rules, resolution_mm=0.05,
                 escape={"escape_radius_mm": 1.5})
    f.refresh(st)
    assert f.ics and f.ics[0][0] == st.idx["U1"]
    i = st.idx["C0"]          # on the +x side of the IC
    near = f.part_cost(st, i)
    far = f.part_cost(st, i, st.x[i] + 3.0, st.y[i])
    assert far < near


# -- wiring: the pipeline on the bundled example ---------------------------

def test_pipeline_runs_the_routability_objective_when_asked():
    """``route_weight`` attaches a field the global placer and the legaliser
    refresh; the result is still legal. Off by default: no field, no term."""
    import os
    import sys
    ex = os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "examples", "alpha15")
    if ex not in sys.path:
        sys.path.insert(0, ex)
    from example_board import build, example_layout_board
    from bdgen.layout import pipeline
    design = build(package="FCVG784")[0]
    layout, ctx, _g, _p = pipeline.run(
        design, example_layout_board(), iterations=30, ns_pairs=200, seed=1,
        stop_after="legal", route_weight=1.0,
        route_rules=RA.Rules(signal_layers=("F.Cu", "In1.Cu", "In2.Cu",
                                            "B.Cu")))
    assert layout.provenance["route_objective"]["weight"] == 1.0
    g = layout.provenance["global_route_field"]
    assert g["refreshes"] >= 2 and g["history"]
    assert layout.provenance["legalize"]["route_field"]["refreshes"] >= 2
    assert layout.metrics["overlap_mm2"] < 1e-6
    assert not layout.provenance["legalize"]["still_overlapping"]
    off, ctx_off, _g, _p = pipeline.run(
        design, example_layout_board(), iterations=4, ns_pairs=50, seed=1,
        stop_after="global")
    assert getattr(ctx_off, "route_field", None) is None
    assert "route_objective" not in off.provenance


def test_route_relief_steps_parts_off_hot_cells_and_stays_legal():
    """Every accepted move is to a legal spot, so the overlap count cannot
    rise, and the field's energy falls."""
    from bdgen.layout import legalize as L
    ctx, lay, rules = _cap_cluster(0.9)
    st = K.PlacementState(ctx, lay)
    f = RF.Field(ctx, rules, resolution_mm=0.05)
    f.refresh(st)
    before = f.energy(st)
    clashes = len(L._overlapping_pairs(st, 0.1))
    out = L._route_relief(st, ctx.board, 0.1, (f, 1.0), passes=1)
    assert out["moved"] > 0 and out["gained"] > 0
    assert f.energy(st) < before
    assert len(L._overlapping_pairs(st, 0.1)) <= clashes


def test_commit_updates_the_maps_as_a_fresh_estimate_would():
    """After one part moves, the incremental update of via need and RUDY
    demand matches what a full estimate gives for the new placement."""
    ctx, lay, rules = _cap_cluster(0.9)
    st = K.PlacementState(ctx, lay)
    f = RF.Field(ctx, rules, resolution_mm=0.05)
    f.refresh(st)
    for ref, dx, dy in (("C3", 9.0, 7.0), ("R5", -6.0, 4.0)):
        i = st.idx[ref]
        x0, y0 = st.x[i], st.y[i]
        st.x[i], st.y[i] = x0 + dx, y0 + dy
        f.commit(st, i, x0, y0)
        need, dem_h, dem_v = f.need.copy(), f.dem_h.copy(), f.dem_v.copy()
        g = RF.Field(ctx, rules, resolution_mm=0.05)
        g.refresh(st)
        assert need == pytest.approx(g.need, abs=1e-9)
        assert dem_h == pytest.approx(g.dem_h, abs=1e-6)
        assert dem_v == pytest.approx(g.dem_v, abs=1e-6)
    assert f.stats()["commits"] == 2
