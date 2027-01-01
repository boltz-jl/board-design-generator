"""Placement contracts (bdgen.layout.contracts): each declared object has a checker in the layout rules,
passes on a placement that meets it and fails on one that does not, and has a cost term the placer and
the legaliser see (a move that breaks it scores worse). Small synthetic designs with real KiCad
footprints; no pipeline run, no benchmark."""
from __future__ import annotations

import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from bdgen.layout import contracts as C                       # noqa: E402
from bdgen.layout import cost as K                            # noqa: E402
from bdgen.layout.constraints import Between, LayoutConstraints, Region  # noqa: E402
from bdgen.layout.model import BOTTOM, TOP, Board, Layout, LayoutContext, Placement  # noqa: E402
from bdgen.model import Design, Instance, Part, Pin, PinType  # noqa: E402
from bdgen.rules import RuleSet, apply_waivers                # noqa: E402
from bdgen.rules import layout as L                           # noqa: E402

QFN = "Package_DFN_QFN:QFN-24-1EP_4x4mm_P0.5mm_EP2.6x2.6mm"
R0402 = "Resistor_SMD:R_0402_1005Metric"
C0402 = "Capacitor_SMD:C_0402_1005Metric"
XTAL = "Crystal:Crystal_SMD_3225-4Pin_3.2x2.5mm"
HDR = "Connector_PinHeader_2.54mm:PinHeader_1x04_P2.54mm_Vertical"
SOT = "Package_TO_SOT_SMD:SOT-23"
IND = "Inductor_SMD:L_0805_2012Metric"


def _two(key, fp):
    return Part(key=key, mpn=key, footprint=fp,
                pins=[Pin("1", "~", PinType.PASSIVE), Pin("2", "~", PinType.PASSIVE)])


def _design():
    """A controller with decoupling, a crystal and load caps, a protected connector, a row of
    resistors, a mirror pair, a sensitive part and an aggressor. Generic names only."""
    names = {str(i): "IO%d" % i for i in range(1, 25)}
    names.update({"1": "DP", "2": "DN", "4": "VDD", "8": "VDD", "10": "XI", "11": "XO", "25": "GND"})
    ic = Part(key="mcu", mpn="MCU", footprint=QFN,
              pins=[Pin(n, v, PinType.POWER_IN if v == "VDD" else PinType.BIDIR) for n, v in names.items()])
    xtal = Part(key="xtal", mpn="XTAL", footprint=XTAL,
                pins=[Pin("1", "X1", PinType.PASSIVE), Pin("2", "GND", PinType.PASSIVE),
                      Pin("3", "X2", PinType.PASSIVE), Pin("4", "GND", PinType.PASSIVE)])
    hdr = Part(key="hdr", mpn="HDR", footprint=HDR,
               pins=[Pin(str(i), str(i), PinType.PASSIVE) for i in range(1, 5)])
    tvs = Part(key="tvs", mpn="TVS", footprint=SOT,
               pins=[Pin(str(i), str(i), PinType.PASSIVE) for i in range(1, 4)])
    d = Design("contracts")
    d.add_instance(Instance("U1", ic, footprint=QFN))
    d.connect("VDD", ("U1", "4"), ("U1", "8"))
    d.connect("GND", ("U1", "25"))
    d.connect("DP", ("U1", "1"))
    d.connect("DN", ("U1", "2"))
    d.connect("XI", ("U1", "10"))
    d.connect("XO", ("U1", "11"))
    d.nets["VDD"].is_power = True
    d.add_instance(Instance("C1", _two("C", C0402), value="100nF", footprint=C0402,
                            attributes={"decouples": "U1"}))
    d.connect("VDD", ("C1", "1"))
    d.connect("GND", ("C1", "2"))
    d.add_instance(Instance("Y1", xtal, footprint=XTAL))
    d.connect("XI", ("Y1", "1"))
    d.connect("XO", ("Y1", "3"))
    d.connect("GND", ("Y1", "2"), ("Y1", "4"))
    for ref, net in (("C2", "XI"), ("C3", "XO")):
        d.add_instance(Instance(ref, _two("C", C0402), value="10pF", footprint=C0402))
        d.connect(net, (ref, "1"))
        d.connect("GND", (ref, "2"))
    d.add_instance(Instance("J1", hdr, footprint=HDR))
    d.connect("DP", ("J1", "2"))
    d.connect("DN", ("J1", "3"))
    d.connect("GND", ("J1", "4"))
    d.add_instance(Instance("D1", tvs, footprint=SOT))
    d.connect("DP", ("D1", "1"))
    d.connect("DN", ("D1", "2"))
    d.connect("GND", ("D1", "3"))
    # R1 is on DP too (a series part); R2-R6 and R8-R10 are on nets of their own
    for k in range(1, 11):
        ref = "R%d" % k
        d.add_instance(Instance(ref, _two("R", R0402), value="1k", footprint=R0402))
        d.connect("DP" if k == 1 else "NA%d" % k, (ref, "1"))
        d.connect("NB%d" % k, (ref, "2"))
    d.add_instance(Instance("L1", _two("L", IND), value="1uH", footprint=IND))
    d.connect("SW", ("L1", "1"))
    d.connect("NL", ("L1", "2"))
    return d


#: a placement that meets every contract below
BASE = {
    "U1": (30, 20, 0), "C1": (26, 20, 90), "Y1": (30, 27, 0), "C2": (26, 27, 90), "C3": (34, 27, 90),
    "J1": (5, 8, 0), "D1": (9, 11, 0), "R1": (20, 11, 0),
    "R2": (40, 5, 0), "R3": (42, 5, 0), "R4": (44, 5, 0),
    "R5": (20, 35, 0), "R6": (24, 35, 180),
    "R7": (50, 10, 0), "L1": (50, 30, 0), "R8": (40, 28, 0), "R9": (14, 30, 0),
    "R10": (25.5, 17, 0),
}


@pytest.fixture(scope="module")
def ctx():
    return LayoutContext(_design(), Board(60, 40))


def _layout(ctx, **moves):
    lay = Layout("contracts", ctx.board)
    pos = dict(BASE)
    pos.update(moves)
    for ref, v in pos.items():
        x, y, rot = v[:3]
        side = v[3] if len(v) > 3 else TOP
        lay.placements[ref] = Placement(ref, float(x), float(y), float(rot), side)
    for ref in ctx.refs:
        assert ref in lay.placements, ref
    return lay


def _run(rule, ctx, lay, cons):
    return RuleSet([rule]).run(ctx.design, {"layout": lay, "layout_ctx": ctx, "constraints": cons})


def _cost(ctx, lay, cons):
    ctx.constraints = cons
    try:
        return K.evaluate(K.PlacementState(ctx, lay))
    finally:
        ctx.constraints = None


CASES = {
    # name: (rule, constraints, a move that breaks it)
    "cluster": (L.ClusterExtent(),
                LayoutConstraints(clusters=[C.Cluster("row", ("R2", "R3", "R4"), max_size_mm=(8.0, 3.0))]),
                {"R4": (55, 5, 0)}),
    "decoupling": (L.DecouplingContract(),
                   LayoutConstraints(critical=[C.Decoupling("C1", "U1", 3.0, pin="VDD")]),
                   {"C1": (10, 30, 90)}),
    "esd": (L.EsdFirstContract(),
            LayoutConstraints(critical=[C.EsdFirst("D1", "J1", 6.0)]),
            {"D1": (16, 22, 0)}),
    "crystal": (L.CrystalContract(),
                LayoutConstraints(critical=[C.Crystal("Y1", "U1", 8.0, guard_mm=0.5)]),
                {"R9": (30, 23.6, 0)}),
    "analog": (L.AnalogSeparationContract(),
               LayoutConstraints(critical=[C.AnalogSeparation(("R7",), ("L1",), 10.0)]),
               {"L1": (50, 13, 0)}),
    "envelope": (L.EnvelopeContract(),
                 LayoutConstraints(envelopes=[C.Envelope(
                     "lid", ((36, 24), (46, 24), (46, 32), (41, 34), (36, 32)), z_mm=(2.0, 10.0), side="top")]),
                 {"J1": (40, 25, 0)}),
    "height_limit": (L.HeightLimitContract(),
                     LayoutConstraints(regions=[Region("low", (), 0.80, 0.70, 1.0, 1.0, pack=False,
                                                       max_height_mm=2.0, side="top")]),
                     {"J1": (54, 30, 0)}),
    "row": (L.MatchedGroupContract(),
            LayoutConstraints(matched_groups=[C.MatchedGroup("row", "row", refs=("R2", "R3", "R4"), axis="x",
                                                             pitch_mm=2.0, tolerance_mm=0.05)]),
            {"R3": (42, 5.6, 0)}),
    "mirror": (L.MatchedGroupContract(),
               LayoutConstraints(matched_groups=[C.MatchedGroup("pair", "mirror", pairs=(("R5", "R6"),),
                                                                axis="vertical", axis_mm=22.0,
                                                                tolerance_mm=0.05)]),
               {"R6": (24, 35.8, 180)}),
}


@pytest.mark.parametrize("name", sorted(CASES))
def test_contract_passes_and_fails(ctx, name):
    rule, cons, move = CASES[name]
    ok = _run(rule, ctx, _layout(ctx), cons)
    assert not ok.errors, [str(v) for v in ok.errors]
    bad = _run(rule, ctx, _layout(ctx, **move), cons)
    assert bad.errors, name
    v = bad.errors[0]
    assert v.rule == rule.id
    assert v.data.get("excess", 0) > 0          # by how much
    assert v.refs                               # and where


@pytest.mark.parametrize("name", sorted(CASES))
def test_cost_sees_the_contract(ctx, name):
    """The placer's and legaliser's cost (cost.evaluate) scores the breaking move worse, and the contract
    term is zero on the placement that meets it."""
    _rule, cons, move = CASES[name]
    good = _cost(ctx, _layout(ctx), cons)
    bad = _cost(ctx, _layout(ctx, **move), cons)
    assert good["contracts"] == pytest.approx(0.0, abs=1e-9)
    assert bad["contracts"] > 0.0
    # the same move with no contract declared changes the cost by less than the contract adds
    plain_good = _cost(ctx, _layout(ctx), LayoutConstraints())
    plain_bad = _cost(ctx, _layout(ctx, **move), LayoutConstraints())
    assert (bad["cost"] - good["cost"]) > (plain_bad["cost"] - plain_good["cost"])


def test_gradient_points_back(ctx):
    """The legaliser's constraint gradient includes the contract term, and a step against it shrinks
    the excess."""
    from bdgen.layout import legalize as LG
    _rule, cons, move = CASES["decoupling"]
    ctx.constraints = cons
    try:
        st = K.PlacementState(ctx, _layout(ctx, **move))
        v0, gx, gy = K.contract_cost(st, grad=True)
        i = st.idx["C1"]
        assert abs(gx[i]) + abs(gy[i]) > 0
        lgx, lgy = LG._constraint_gradient(st, K.Weights())
        assert abs(lgx[i]) + abs(lgy[i]) > 0
        n = (gx[i] ** 2 + gy[i] ** 2) ** 0.5
        st.x[i] -= 1.0 * gx[i] / n
        st.y[i] -= 1.0 * gy[i] / n
        assert K.contract_cost(st) < v0
    finally:
        ctx.constraints = None


def test_repair_penalty_uses_the_contract(ctx):
    """The constraint repair's true penalty (stage 5) counts a broken contract."""
    from bdgen.layout import feasibility as F
    _rule, cons, move = CASES["analog"]
    assert F.true_penalty(ctx.design, ctx, _layout(ctx), cons, "L1") == pytest.approx(0.0)
    assert F.true_penalty(ctx.design, ctx, _layout(ctx, **move), cons, "L1") > 0.0
    assert "L1" in F._constrained_refs(cons)


def test_legalise_moves_a_decap_back(ctx):
    """legalize() follows the contract while it separates: the excess after is below the excess before."""
    from bdgen.layout import legalize as LG
    _rule, cons, move = CASES["decoupling"]
    lay = _layout(ctx, C1=(18, 22, 90))
    view = C.LayoutView(ctx, lay)
    before = C.total_excess(view, cons)
    ctx.constraints = cons
    try:
        LG.legalize(ctx, lay)
    finally:
        ctx.constraints = None
    after = C.total_excess(C.LayoutView(ctx, lay), cons)
    assert before > 0 and after < before


def test_decoupling_side_and_unconnected(ctx):
    cons = LayoutConstraints(critical=[C.Decoupling("C1", "U1", 3.0, pin="4")])
    rep = _run(L.DecouplingContract(), ctx, _layout(ctx, C1=(26, 20, 90, BOTTOM)), cons)
    assert any("side" in v.message for v in rep.errors)
    ok = LayoutConstraints(critical=[C.Decoupling("C1", "U1", 3.0, pin="4", same_side=False)])
    assert not _run(L.DecouplingContract(), ctx, _layout(ctx, C1=(26, 20, 90, BOTTOM)), ok).errors
    wrong = LayoutConstraints(critical=[C.Decoupling("C1", "U1", 3.0, pin="10")])
    rep = _run(L.DecouplingContract(), ctx, _layout(ctx), wrong)
    assert rep.errors and "shares no net" in rep.errors[0].message


def test_esd_first_names_the_nearer_part(ctx):
    cons = LayoutConstraints(critical=[C.EsdFirst("D1", "J1", 20.0)])
    rep = _run(L.EsdFirstContract(), ctx, _layout(ctx, R1=(6.5, 11.5, 90)), cons)
    assert rep.errors and "R1" in rep.errors[0].refs and "not first" in rep.errors[0].message


def test_envelope_exempt_and_low_parts(ctx):
    _rule, cons, _move = CASES["envelope"]
    # R8 (0.5 mm) sits under the lid at z = 2 mm: allowed
    assert not _run(L.EnvelopeContract(), ctx, _layout(ctx, R8=(41, 28, 0)), cons).errors
    env = cons.envelopes[0]
    ex = LayoutConstraints(envelopes=[C.Envelope(env.name, env.polygon, env.z_mm, env.side, exempt=("J1",))])
    assert not _run(L.EnvelopeContract(), ctx, _layout(ctx, J1=(40, 25, 0)), ex).errors
    # on the other side the lid does not apply
    assert not _run(L.EnvelopeContract(), ctx, _layout(ctx, J1=(40, 25, 0, BOTTOM)), cons).errors


def test_envelope_keepout_for_the_legaliser(ctx):
    _rule, cons, _move = CASES["envelope"]
    ks = C.envelope_keepouts(ctx, cons)
    assert len(ks) == 1 and "J1" in ks[0].only and "R8" not in ks[0].only


def test_between_fraction_band(ctx):
    """A series part between driver and receiver, within the first quarter of the path."""
    cons = LayoutConstraints(between=[Between("R10", "U1", "J1", max_mm=1.5, fraction=(0.0, 0.25))])
    ub = ctx.keepout_box(_layout(ctx).placements["U1"])
    jb = ctx.keepout_box(_layout(ctx).placements["J1"])

    def at(t):
        rb = ctx.keepout["R10"]
        x = ub.cx + t * (jb.cx - ub.cx) - rb.cx
        y = ub.cy + t * (jb.cy - ub.cy) - rb.cy
        return (x, y, 0)
    assert not _run(L.BetweenRule(), ctx, _layout(ctx, R10=at(0.15)), cons).errors
    rep = _run(L.BetweenRule(), ctx, _layout(ctx, R10=at(0.7)), cons)
    assert rep.errors and "0.00-0.25" in rep.errors[0].message
    # without the band the same position is between (the old meaning)
    plain = LayoutConstraints(between=[Between("R10", "U1", "J1", max_mm=1.5)])
    assert not _run(L.BetweenRule(), ctx, _layout(ctx, R10=at(0.5)), plain).errors


def test_cluster_region_is_checked_by_layout_region(ctx):
    reg = Region("corner", (), 0.6, 0.0, 1.0, 0.3, pack=False)
    cons = LayoutConstraints(regions=[reg], clusters=[C.Cluster("row", ("R2", "R3", "R4"), region="corner")])
    assert cons.region_members(reg) == ("R2", "R3", "R4")
    assert not _run(L.RegionContainment(), ctx, _layout(ctx), cons).errors
    rep = _run(L.RegionContainment(), ctx, _layout(ctx, R4=(10, 30, 0)), cons)
    assert rep.errors and rep.errors[0].refs == ("R4",)
    # an unpacked region is not packed and locked by the seed stage, and feeds the region term
    from bdgen.layout import constraints as cmod
    planned, _p = cmod.plan(ctx, cons)
    assert not planned
    assert set(C.region_boxes(ctx, cons)) == {"R2", "R3", "R4"}


def test_waivers_apply_to_contract_rules(ctx):
    from bdgen.verify import Waiver
    rule, cons, move = CASES["analog"]
    rep = _run(rule, ctx, _layout(ctx, **move), cons)
    assert rep.errors
    res = apply_waivers(rep, [Waiver("layout.analog_separation", 1, "shielded by can", refs=("L1",))],
                        prefix="layout.")
    assert res["waived"] == {"layout.analog_separation": 1} and not rep.errors
    rep = _run(rule, ctx, _layout(ctx, **move), cons)
    res = apply_waivers(rep, [Waiver("layout.analog_separation", 1, "")], prefix="layout.")
    assert res["refused"] and rep.errors


def test_declared_decoupling_leaves_the_guideline(ctx):
    from bdgen.rules.decoupling import DecapDistance
    lay = _layout(ctx, C1=(10, 30, 90))
    assert _run(DecapDistance(), ctx, lay, LayoutConstraints()).warnings
    cons = LayoutConstraints(critical=[C.Decoupling("C1", "U1", 30.0)])
    assert not _run(DecapDistance(), ctx, lay, cons).warnings


SPEC = """
regions:
  low:
    box: [0.8, 0.7, 1.0, 1.0]
    pack: false
    max_height_mm: 2.0
    side: top
clusters:
  row: {refs: [R2, R3, R4], max_size_mm: [8, 3], region: low}
critical:
  - {kind: decoupling, cap: C1, part: U1, pin: VDD, max_mm: 3.0}
  - {kind: esd, part: D1, connector: J1, max_mm: 6.0}
  - {kind: crystal, part: Y1, device: U1, max_mm: 8.0, guard_mm: 0.5}
  - {kind: analog, parts: [R7], aggressors: [L1], min_mm: 10}
envelopes:
  lid: {box_mm: [36, 24, 46, 32], side: top, z_mm: [2.0, 10.0]}
matched_groups:
  row: {kind: row, refs: [R2, R3, R4], axis: x, pitch_mm: 2.0}
  pair: {kind: mirror, pairs: [[R5, R6]], axis: vertical}
between:
  - {ref: R10, a: U1, b: J1, max_mm: 1.5, fraction: [0.0, 0.25]}
"""


def test_spec_reads_every_contract(ctx):
    from bdgen.layout import spec
    cons, _board = spec.loads(SPEC)
    assert len(cons.clusters) == 1 and cons.clusters[0].region == "low"
    assert [type(c).__name__ for c in cons.critical] == ["Decoupling", "EsdFirst", "Crystal",
                                                         "AnalogSeparation"]
    assert cons.envelopes[0].polygon[2] == (46.0, 32.0)
    assert [g.kind for g in cons.matched_groups] == ["row", "mirror"]
    assert cons.between[0].band() == (0.0, 0.25)
    assert not cons.regions[0].pack and cons.regions[0].max_height_mm == 2.0
    assert len(C.items(cons)) == 9          # 1 cluster + 4 critical + 1 envelope + 2 groups + 1 height limit
    assert spec.check_against(cons, ctx) == []


@pytest.mark.parametrize("bad, why", [
    ("critical:\n  - {kind: decoupling, cap: C1, part: U1}\n", "missing"),
    ("critical:\n  - {kind: magnet, part: U1}\n", "kind"),
    ("clusters:\n  c: {refs: [R1, R2], region: nowhere}\n", "not a region"),
    ("envelopes:\n  e: {box_mm: [0, 0, 1, 1]}\n", "z_mm"),
    ("matched_groups:\n  g: {kind: mirror, pairs: [[R1, R2]], axis: x}\n", "vertical"),
    ("between:\n  - {ref: R1, a: U1, b: J1, fraction: [0.5, 0.2]}\n", "fraction"),
])
def test_spec_refuses_what_it_cannot_trust(bad, why):
    from bdgen.layout import spec
    with pytest.raises(spec.SpecError, match=why):
        spec.loads(bad)


def test_existing_example_spec_still_loads():
    from bdgen import agent
    from bdgen.layout import spec
    agent._ensure_designs_on_path()
    from example_board import SPEC_PATH
    cons, _board = spec.load(SPEC_PATH)
    assert not C.items(cons)                # nothing new declared, nothing new enforced


def test_constraint_repair_fixes_a_contract(ctx):
    """Stage 5's per-part repair, gated on the full layout ruleset, clears a broken contract."""
    from bdgen.layout import feasibility as F
    from bdgen.rules import standard_ruleset
    _rule, cons, move = CASES["analog"]
    lay = _layout(ctx, **move)
    rs = RuleSet([r for r in standard_ruleset().rules if r.id.startswith("layout.")])
    ctx.constraints = cons
    try:
        out = F.enforce_parts(ctx, lay, cons, design=ctx.design, ruleset=rs)
    finally:
        ctx.constraints = None
    assert out["moved"], out
    assert C.total_excess(C.LayoutView(ctx, lay), cons) == pytest.approx(0.0)
