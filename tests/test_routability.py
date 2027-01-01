"""Routability estimate (bdgen/layout/routability.py) on small synthetic
placements: a ball grid with too few channels, a dense corner, a via-starved
region, and the plumbing around them (spec section, rule, board reader)."""
from __future__ import annotations

import numpy as np
import pytest

from bdgen.layout import geometry as geo
from bdgen.layout import routability as RA
from bdgen.layout.geometry import Box, Pad
from bdgen.layout.model import Board, Layout, PadRef


class _Geom:
    def __init__(self, pads, keepout):
        self.pads = pads
        self.keepout = keepout
        self.smd_only = all(p.kind == "smd" for p in pads)


class SynthCtx:
    """The parts of LayoutContext the estimate reads, without a Design."""

    def __init__(self):
        self.design = None
        self.geom = {}
        self.keepout = {}
        self.net_pads = {}
        self.plane_nets = set()
        self.routable_nets = []

    def part(self, ref, pads, keepout=None):
        if keepout is None:
            xs = [p.x for p in pads]
            ys = [p.y for p in pads]
            keepout = Box(min(xs) - 0.5, min(ys) - 0.5, max(xs) + 0.5,
                          max(ys) + 0.5)
        self.geom[ref] = _Geom(pads, keepout)
        self.keepout[ref] = keepout

    def connect(self, net, *ends, plane=False):
        out = []
        for ref, pin in ends:
            q = next(p for p in self.geom[ref].pads if p.number == pin)
            out.append(PadRef(ref, pin, q.x, q.y, q.through, q.w, q.h))
        self.net_pads.setdefault(net, []).extend(out)
        if plane:
            self.plane_nets.add(net)
        elif net not in self.routable_nets:
            self.routable_nets.append(net)

    def keepout_box(self, p):
        return geo.rotated_box(self.keepout[p.ref], p.x, p.y, p.rotation,
                               p.flipped)

    def pad_xy(self, p, pad):
        return geo.transform(pad.local_x, pad.local_y, p.x, p.y, p.rotation,
                             p.flipped)


def _bga(n, pitch=0.8, ball=0.4):
    pads = []
    for i in range(n):
        for j in range(n):
            pads.append(Pad("%s%d" % (chr(65 + j), i + 1),
                            (i - (n - 1) / 2) * pitch,
                            (j - (n - 1) / 2) * pitch, ball, ball,
                            shape="circle"))
    return pads


def _two_pin():
    return [Pad("1", -0.5, 0.0, 0.5, 0.5), Pad("2", 0.5, 0.0, 0.5, 0.5)]


def _bga_board(n, layers, rules_kw=None, pairs=False):
    """An n x n ball grid in the middle, every ball a net to a small part
    near the board edge (so it has to escape)."""
    ctx = SynthCtx()
    lay = Layout("synth", Board(60.0, 60.0, margin_mm=1.0))
    ctx.part("U1", _bga(n))
    lay.place("U1", 30.0, 30.0)
    k = 0
    for q in ctx.geom["U1"].pads:
        ref = "R%d" % k
        ctx.part(ref, _two_pin())
        ang = 2 * np.pi * k / (n * n)
        lay.place(ref, 30.0 + 25.0 * np.cos(ang), 30.0 + 25.0 * np.sin(ang))
        name = "S%d" % k
        if pairs:
            name = "D%d_%s" % (k // 2, "P" if k % 2 == 0 else "N")
        ctx.connect(name, ("U1", q.number), (ref, "1"))
        k += 1
    sig = tuple("L%d" % i for i in range(1, layers + 1))
    rules = RA.Rules(signal_layers=sig, top="L1", bottom="L%d" % layers,
                     **(rules_kw or {}))
    return ctx, lay, rules


# -- channel arithmetic --------------------------------------------------

def test_channel_tracks_matches_the_hole_rule_arithmetic():
    # 0.8 mm pitch, 0.42/0.20 via: PCBWay's 0.254 mm hole clearance leaves
    # no trace between two vias; 0.20 mm leaves one (the example's D-083)
    r = RA.Rules(hole_clearance_mm=0.254)
    assert r.channel_tracks(0.8, r.via_keep) == 0
    r = RA.Rules(hole_clearance_mm=0.20)
    assert r.channel_tracks(0.8, r.via_keep) == 1
    # between 0.4 mm balls: one 0.10 mm track
    assert r.channel_tracks(0.8, 0.2 + r.clearance_mm) == 1
    # 1.27 mm pitch, 0.6 mm balls: 0.49 mm of span takes three 0.10 mm
    # tracks with two 0.09 mm gaps (0.48 mm)
    assert r.channel_tracks(1.27, 0.3 + r.clearance_mm) == 3


def test_run_tracks_counts_whole_tracks_per_run():
    row = np.zeros((1, 40), dtype=bool)
    row[0, 2:3] = True          # one pixel: just room for one track
    # 20 legal centre pixels span 19 px between the first and last centre:
    # at a 4 px pitch that is 4 more tracks after the first
    row[0, 10:30] = True
    assert RA._run_tracks(row, 4.0)[0] == 1 + 5


# -- 1. a ball grid with too few channels --------------------------------

def test_bga_with_too_few_layers_is_over_capacity_where_the_deep_rings_are():
    ctx, lay, rules = _bga_board(16, 2, {"hole_clearance_mm": 0.20})
    rep = RA.estimate(ctx, lay, rules, cell_mm=2.5, resolution_mm=0.1)
    (b,) = rep.bga
    assert b["layers_available"] == 2
    assert b["over_capacity"]
    assert b["tracks_per_channel"] == {"outer": 1, "inner": 1}
    for s in b["sides"]:
        assert s["over_capacity"]
        # the outer rings escape, the deepest do not
        assert s["rings"][0]["unescaped"] == 0
        assert s["rings"][-1]["unescaped"] > 0
        assert s["extra_layers"] >= 1
    kinds = [k for k, _m, _d in rep.findings()]
    assert "bga" in kinds
    assert rep.cost() > 0


def test_more_layers_or_a_kinder_hole_rule_lets_the_same_grid_escape():
    worst = None
    for layers in (2, 4, 8):
        ctx, lay, rules = _bga_board(12, layers, {"hole_clearance_mm": 0.20})
        b = RA.estimate(ctx, lay, rules, resolution_mm=0.1).bga[0]
        left = sum(s["unescaped"] for s in b["sides"])
        assert worst is None or left <= worst
        worst = left
    assert worst == 0
    # with no trace between vias the inner layers take one ring each, so
    # the same 8 layers escape less
    ctx, lay, rules = _bga_board(12, 4, {"hole_clearance_mm": 0.254})
    tight = RA.estimate(ctx, lay, rules, resolution_mm=0.1).bga[0]
    ctx, lay, rules = _bga_board(12, 4, {"hole_clearance_mm": 0.20})
    kind = RA.estimate(ctx, lay, rules, resolution_mm=0.1).bga[0]
    assert (sum(s["unescaped"] for s in tight["sides"])
            > sum(s["unescaped"] for s in kind["sides"]))


def test_a_ball_grid_without_a_dogbone_site_or_via_in_pad_cannot_reach_inner():
    ctx = SynthCtx()
    lay = Layout("synth", Board(30.0, 30.0, margin_mm=1.0))
    ctx.part("U1", [Pad(p.number, p.x * 0.625, p.y * 0.625, 0.25, 0.25,
                        shape="circle") for p in _bga(8)])   # 0.5 mm pitch
    lay.place("U1", 15.0, 15.0)
    for k, q in enumerate(ctx.geom["U1"].pads):
        ctx.part("R%d" % k, _two_pin())
        lay.place("R%d" % k, 3.0 + (k % 12) * 2.0, 3.0 + (k // 12) * 4.0)
        ctx.connect("S%d" % k, ("U1", q.number), ("R%d" % k, "1"))
    rules = RA.Rules(signal_layers=("F.Cu", "In1.Cu", "In2.Cu", "B.Cu"))
    b = RA.estimate(ctx, lay, rules, resolution_mm=0.1).bga[0]
    assert not b["dogbone"]
    assert b["over_capacity"]
    assert all(s["extra_layers"] is None for s in b["sides"]
               if s["over_capacity"])
    rules.via_in_pad = True
    b2 = RA.estimate(ctx, lay, rules, resolution_mm=0.1).bga[0]
    assert (sum(s["unescaped"] for s in b2["sides"])
            <= sum(s["unescaped"] for s in b["sides"]))


def test_pairs_count_as_pairs_and_split_where_a_channel_takes_one_track():
    ctx, lay, rules = _bga_board(10, 4, {"hole_clearance_mm": 0.20},
                                 pairs=True)
    b = RA.estimate(ctx, lay, rules, resolution_mm=0.1).bga[0]
    assert sum(s["pairs"] for s in b["sides"]) > 0
    assert sum(s["pairs_split"] for s in b["sides"]) > 0


# -- 2. a dense corner -----------------------------------------------------

def _crossing(spread):
    """60 two-pin nets between two columns of parts; ``spread`` False packs
    both columns into the top-left corner, True spreads them over the
    board."""
    ctx = SynthCtx()
    lay = Layout("synth", Board(50.0, 50.0, margin_mm=1.0))
    for k in range(60):
        a, b = "A%d" % k, "B%d" % k
        ctx.part(a, _two_pin())
        ctx.part(b, _two_pin())
        if spread:
            lay.place(a, 4.0, 2.0 + k * 0.75)
            lay.place(b, 46.0, 2.0 + ((k * 7) % 60) * 0.75)
        else:
            lay.place(a, 3.0 + (k % 6) * 1.4, 2.0 + (k // 6) * 0.9)
            lay.place(b, 13.0 + (k % 6) * 1.4, 2.0 + ((k * 7) % 60 // 6)
                      * 0.9)
        ctx.connect("N%d" % k, (a, "2"), (b, "1"))
    rules = RA.Rules(signal_layers=("F.Cu",), top="F.Cu", bottom="B.Cu")
    return ctx, lay, rules


def test_a_dense_corner_is_a_congestion_region_in_that_corner():
    ctx, lay, rules = _crossing(spread=False)
    rep = RA.estimate(ctx, lay, rules, cell_mm=2.5, resolution_mm=0.05)
    hot = rep.hot_regions()["congestion"]
    assert hot, rep.text()
    x0, y0, x1, y1 = hot[0]["bbox"]
    assert x1 <= 25.0 and y1 <= 15.0       # the corner, not the board
    assert hot[0]["overflow_mm"] > 0
    assert hot[0]["nets"] and hot[0]["refs"]
    # the same nets spread over the board, on the same one layer, do not
    ctx, lay, rules = _crossing(spread=True)
    rep2 = RA.estimate(ctx, lay, rules, cell_mm=2.5, resolution_mm=0.05)
    assert rep2.overflow_mm() < 0.5 * rep.overflow_mm()
    assert rep2.cost() < rep.cost()


def test_pads_take_supply_out_of_their_own_layer_only():
    ctx = SynthCtx()
    lay = Layout("synth", Board(20.0, 20.0, margin_mm=0.0))
    ctx.part("U1", [Pad(str(i), (i % 10) * 0.5, (i // 10) * 0.5, 0.3, 0.3)
                    for i in range(100)])
    lay.place("U1", 7.5, 7.5)
    rules = RA.Rules(signal_layers=("F.Cu", "B.Cu"))
    rep = RA.estimate(ctx, lay, rules, cell_mm=5.0, resolution_mm=0.05)
    empty = RA.estimate(SynthCtx(), Layout("e", lay.board), rules,
                        cell_mm=5.0, resolution_mm=0.05)
    c = (1, 1)   # the cell under the part
    assert rep.supply_h[c] < empty.supply_h[c]
    # top pads only: the bottom layer still carries its share
    assert rep.supply_h[c] > 0.25 * empty.supply_h[c]


# -- 3. a via-starved region ---------------------------------------------

def _plane_cluster(pitch):
    """64 small ground pads (a cap field) at ``pitch``: each needs a via."""
    ctx = SynthCtx()
    lay = Layout("synth", Board(40.0, 40.0, margin_mm=1.0))
    ends = []
    for k in range(64):
        ref = "C%d" % k
        ctx.part(ref, [Pad("1", -0.25, 0.0, 0.3, 0.3),
                       Pad("2", 0.25, 0.0, 0.3, 0.3)])
        lay.place(ref, 6.0 + (k % 8) * pitch, 6.0 + (k // 8) * pitch * 0.6)
        ends.append((ref, "1"))
        ends.append((ref, "2"))
    ctx.connect("GND", *ends, plane=True)
    return ctx, lay, RA.Rules(signal_layers=("F.Cu", "B.Cu"))


def test_a_via_starved_cluster_is_a_via_region_and_spreading_it_clears_it():
    ctx, lay, rules = _plane_cluster(0.9)
    rep = RA.estimate(ctx, lay, rules, cell_mm=2.5, resolution_mm=0.05)
    assert rep.vias_needed.sum() == pytest.approx(128)
    hot = rep.hot_regions()["vias"]
    assert hot, rep.text()
    assert hot[0]["vias_needed"] > hot[0]["via_sites"]
    assert hot[0]["bbox"][0] < 15.0 and hot[0]["bbox"][1] < 15.0
    assert any(k == "vias" for k, _m, _d in rep.findings())
    ctx, lay, rules = _plane_cluster(4.0)
    rep2 = RA.estimate(ctx, lay, rules, cell_mm=2.5, resolution_mm=0.05)
    assert not rep2.hot_regions()["vias"]


# -- outputs and wiring -----------------------------------------------------

def test_report_serialises_and_draws(tmp_path):
    ctx, lay, rules = _bga_board(10, 2, {"hole_clearance_mm": 0.20})
    rep = RA.estimate(ctx, lay, rules, resolution_mm=0.1)
    d = rep.to_dict(maps=True)
    import json
    json.dumps(d)
    assert d["summary"]["bga_over_capacity"] == ["U1"]
    assert len(d["maps"]["congestion"]) == rep.ncy
    png = tmp_path / "r.png"
    pytest.importorskip("matplotlib")
    assert rep.png(str(png))
    assert png.stat().st_size > 1000


def test_cost_hook_is_a_callable_over_layouts():
    ctx, lay, rules = _crossing(spread=False)
    f = RA.cost_hook(ctx, rules)
    dense = f(lay)
    ctx2, lay2, _r = _crossing(spread=True)
    assert RA.cost_hook(ctx2, rules)(lay2) < dense


def test_compare_opens_scores_hits_against_area():
    ctx, lay, rules = _crossing(spread=False)
    rep = RA.estimate(ctx, lay, rules, cell_mm=2.5, resolution_mm=0.05)
    peak = rep.hot_regions()["congestion"][0]["peak_xy"]
    opens = [(peak[0], peak[1], "N1")] * 5 + [(45.0, 45.0, "N2")]
    c = RA.compare_opens(rep, opens, origin=(0.0, 0.0))
    assert c["signal"]["open_ends"] == 6
    assert c["signal"]["congestion"]["lift"] > 1.0


def test_spec_routability_section_is_validated():
    from bdgen.layout import spec
    cons, _b = spec.loads("routability:\n  congestion_ratio: 0.8\n"
                          "  via_ratio: 0.5\n  rules:\n    trace_mm: 0.1\n"
                          "    via_in_pad: true\n")
    assert cons.routability["congestion_ratio"] == 0.8
    assert cons.routability["rules"]["via_in_pad"] is True
    with pytest.raises(spec.SpecError):
        spec.loads("routability:\n  congestion: 1.0\n")
    with pytest.raises(spec.SpecError):
        spec.loads("routability:\n  p_layer_change: 2\n")
    assert spec.loads("board: {}\n")[0].routability == {}


def test_rule_files_warnings_with_locations():
    from bdgen.layout import spec
    from bdgen.rules import layout as L
    ctx, lay, rules = _bga_board(14, 2, {"hole_clearance_mm": 0.20})
    cons, _b = spec.loads("routability:\n  resolution_mm: 0.1\n")
    out = list(L.Routability().check(None, {
        "layout": lay, "layout_ctx": ctx, "constraints": cons,
        "routability_rules": rules}))
    assert out
    assert all(v.severity.value == "warning" for v in out)
    bga = [v for v in out if v.data.get("kind") == "bga"]
    assert bga and bga[0].refs == ("U1",)
    assert bga[0].fix["at_mm"]


def test_board_reader_takes_kicad10_net_names():
    from bdgen import sexpr
    from bdgen.layout import benchmark as B
    new = sexpr.parse_one('(pad "1" smd rect (at 0 0) (size 1 1) '
                          '(layers "F.Cu") (net "GND"))')
    old = sexpr.parse_one('(pad "1" smd rect (at 0 0) (size 1 1) '
                          '(layers "F.Cu") (net 3 "VCC"))')
    trk = sexpr.parse_one('(segment (start 0 0) (end 1 0) (width 0.1) '
                          '(layer "F.Cu") (net 3))')
    assert B._pad_row(new, {}).net == "GND"
    assert B._pad_row(old, {}).net == "VCC"
    assert B._segment_row(trk, {3: "VCC"}).net == "VCC"


def test_cli_design_path_uses_the_module_contract(monkeypatch, tmp_path,
                                                  capsys):
    import sys
    import types
    from bdgen import cli
    from bdgen.layout import pipeline
    ctx, lay, _rules = _bga_board(12, 2)
    mod = types.ModuleType("synth_design_for_routability")
    mod.build = lambda: ("design", None, None)

    class _L:
        def __init__(self, name, kind):
            self.name, self.kind = name, kind

    class _S:
        layers = [_L("F.Cu", "signal"), _L("In1.Cu", "plane"),
                  _L("B.Cu", "signal")]
    mod.stackup = lambda: _S()
    mod.ESCAPE = {"hole_clearance_mm": 0.20, "fab": "any"}
    monkeypatch.setitem(sys.modules, mod.__name__, mod)
    monkeypatch.setattr(pipeline, "run",
                        lambda design, board, **kw: (lay, ctx, None, None))
    out = tmp_path / "r.json"
    rc = cli.main(["routability", "--design", mod.__name__, "--resolution",
                   "0.1", "--json", str(out), "--strict"])
    import json
    d = json.loads(out.read_text())
    assert d["rules"]["signal_layers"] == ["F.Cu", "B.Cu"]
    assert d["rules"]["hole_clearance_mm"] == 0.20
    assert d["summary"]["bga_over_capacity"] == ["U1"]
    assert rc == 1          # --strict: something is over its threshold
    assert "routability:" in capsys.readouterr().out
