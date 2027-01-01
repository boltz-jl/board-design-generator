"""Block rules (bdgen.layout.block_rules): each block type expands into the right contracts with the table's limits and
an ID; the requirements file reads them; a finding from one quotes its block rule ID. Reuses the synthetic design of
tests/test_contracts.py."""
from __future__ import annotations

import os
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for p in (ROOT, HERE):
    if p not in sys.path:
        sys.path.insert(0, p)

from bdgen.layout import block_rules as B                     # noqa: E402
from bdgen.layout import spec                                 # noqa: E402
from bdgen.layout.constraints import LayoutConstraints, Proximity  # noqa: E402
from bdgen.rules import layout as L                           # noqa: E402
from test_contracts import _layout, _run, ctx                 # noqa: E402,F401  (ctx is a fixture)


def kinds(items):
    return [type(c).__name__ for c in items]


@pytest.mark.parametrize("value, mm", [("100n", 1.0), ("100nF", 1.0), (1e-7, 1.0), ("0.1u", 1.0), ("1u", 3.0),
                                       ("4u7", 5.0), ("10uF", 5.0), ("47u", 5.0), ("220µ", 5.0)])
def test_b1_limit_follows_the_value(value, mm):
    assert B.decoupling_limit(value) == mm
    assert B.decoupling_limit(value, bulk=True) == 15.0


def test_buck_expands_with_the_b2_limits_and_ids():
    crit, prox = B.expand({"type": "buck", "ic": "U3", "in_caps": ["C10", "C11"], "boot_cap": "C12",
                           "inductor": "L2", "fb": ["R5", "R6"], "rt": "R7"})
    assert prox == [] and kinds(crit) == ["Decoupling"] * 7
    by = {c.cap: c for c in crit}
    assert (by["C10"].max_mm, by["C10"].pin, by["C10"].edge) == (1.5, "VIN", True)         # first input cap is the closest
    assert (by["C11"].max_mm, by["C12"].max_mm, by["L2"].max_mm) == (2.5, 1.5, 3.5)   # + courtyard allowance
    assert (by["L2"].pin, by["R5"].pin, by["R7"].pin) == ("SW", "FB", "RT")
    assert all(c.part == "U3" and c.note.startswith("B2: ") for c in crit)


def test_overrides_and_pin_names():
    crit, _ = B.expand({"type": "buck", "ic": "U3", "inductor": "L2", "inductor_mm": 4.5, "pins": {"sw": "LX"}})
    assert (crit[0].max_mm, crit[0].pin) == (5.0, "LX") and "4.5 mm" in crit[0].note


def test_other_blocks_expand_to_their_contracts():
    def one(b):
        return B.expand(b)
    crit, prox = one({"type": "connector_esd", "tvs": "D1", "connector": "J1", "protected": "U2", "nets": ["DP"]})
    assert kinds(crit) == ["EsdFirst"] and crit[0].max_mm == 5.0 and crit[0].nets == ("DP",)
    assert prox == [Proximity("D1", "U2", 10.0, note=prox[0].note)] and prox[0].note.startswith("B9: ")
    assert kinds(one({"type": "crystal", "part": "Y1", "device": "U1"})[0]) == ["Crystal"]
    sep = one({"type": "analog_switching", "analog": ["U7"], "switching": ["L2", "U3"]})[0][0]
    assert (type(sep).__name__, sep.min_mm, sep.aggressors) == ("AnalogSeparation", 10.0, ("L2", "U3"))
    md = one({"type": "motor_driver", "ic": "U5", "vs_small": "C30", "vs_bulk": "C31", "charge_pump": ["C32"],
              "iref": "R33"})[0]
    assert [c.max_mm for c in md] == [1.5, 3.5, 2.0, 2.0] and md[2].pin == ""
    ef = one({"type": "efuse", "ic": "U6", "control": {"R40": "ILIM", "C41": "DVDT"}})[0]
    assert [(c.cap, c.pin, c.max_mm) for c in ef] == [("R40", "ILIM", 2.5), ("C41", "DVDT", 2.5)]
    cc = one({"type": "cc_resistors", "connector": "J3", "resistors": {"R50": "A5", "R51": "B5"}})[0]
    assert [(c.part, c.pin) for c in cc] == [("J3", "A5"), ("J3", "B5")]
    boost = one({"type": "boost", "ic": "U4", "out_caps": ["C20"], "in_caps": ["C21"], "inductor": "L3"})[0]
    assert [(c.cap, c.pin, c.max_mm) for c in boost] == [("C20", "VOUT", 1.5), ("C21", "VIN", 2.5),
                                                         ("L3", "SW", 3.5)]


@pytest.mark.parametrize("block, why", [
    ({"type": "magnet", "ic": "U1"}, "type must be one of"),
    ({"type": "buck", "in_caps": ["C1"]}, "missing 'ic'"),
    ({"type": "buck", "ic": "U1"}, "names no parts"),
    ({"type": "buck", "ic": "U1", "inductor": "L1", "inductr_mm": 2}, "unknown key"),
    ({"type": "decoupling", "cap": "C1", "part": "U1", "value": "lots"}, "cannot read capacitance"),
    ({"type": "efuse", "ic": "U1", "control": ["R1"], "max_mm": -1}, "must not be negative"),
    ({"type": "decoupling", "cap": "C1", "part": "U1", "max_mm": "abc"}, "must be a number"),
    ({"type": "decoupling", "cap": "C1", "part": "U1", "max_mm": -1}, "must not be negative"),
    ({"type": "buck", "ic": "U1", "inductor": "L1", "pins": ["SW"]}, "must be a mapping"),
    ({"type": "buck", "ic": "U1", "inductor": "L1", "pins": {"swx": "LX"}}, "unknown role"),
])
def test_bad_blocks_are_spec_errors(block, why):
    import yaml
    with pytest.raises(spec.SpecError, match=why):
        spec.loads(yaml.safe_dump({"block_rules": [block]}))


def test_spec_reads_block_rules_into_critical_and_anchor():
    cons, _ = spec.loads("""
critical:
  - {kind: decoupling, cap: C1, part: U1, pin: VDD, max_mm: 3.0}
anchor:
  - [U1, J1, 30]
block_rules:
  - {type: decoupling, cap: C1, part: U1, pin: VDD, value: 100n}
  - {type: connector_esd, tvs: D1, connector: J1, protected: U1}
""")
    assert kinds(cons.critical) == ["Decoupling", "Decoupling", "EsdFirst"]
    assert [p.max_mm for p in cons.proximity] == [30.0, 10.0]


def test_a_finding_from_a_block_rule_quotes_its_id(ctx):
    crit, prox = B.expand({"type": "decoupling", "cap": "C1", "part": "U1", "pin": "VDD", "value": "100n"})
    cons = LayoutConstraints(critical=crit, proximity=prox)
    far = _run(L.DecouplingContract(), ctx, _layout(ctx, C1=(24, 20, 90)), cons)   # moved out: pad gap > 1.5 mm
    assert far.errors and "[block rule B1]" in far.errors[0].message, far.errors
    assert not _run(L.DecouplingContract(), ctx, _layout(ctx), cons).errors          # base layout: within the limit
    assert "pad edge to pad edge" in far.errors[0].message
    plain = _run(L.DecouplingContract(), ctx, _layout(ctx),
                 LayoutConstraints(critical=[type(crit[0])("C1", "U1", 1.0, pin="VDD")]))
    assert plain.errors and "[block rule" not in plain.errors[0].message       # a hand-written contract: no tag


def test_pad_boxes_follow_rotation_and_flip(ctx):
    """The pad box of C1's pad 1 (0402: about 0.54 x 0.64 mm pad) as placed, against its centre: a 90-degree turn
    swaps the extents, a flip does not change them, 180 equals 0."""
    from bdgen.layout import contracts as C
    from bdgen.layout.model import BOTTOM

    def ext(**move):
        (_pin, x, y, b), = C.LayoutView(ctx, _layout(ctx, **move)).pad_boxes("C1", ["1"])
        return round(b.x1 - x, 3), round(b.y1 - y, 3), round(x - b.x0, 3), round(y - b.y0, 3)
    e0, e90, e180 = ext(C1=(26, 20, 0)), ext(C1=(26, 20, 90)), ext(C1=(26, 20, 180))
    assert e0[0] == e0[2] and e0[1] == e0[3] and e0[0] != e0[1]           # centred, not square
    assert e90 == (e0[1], e0[0], e0[3], e0[2])                          # turned: extents swap
    assert e180 == e0
    assert ext(C1=(26, 20, 0, BOTTOM)) == e0                            # flipped: same extents


def test_hand_written_decoupling_can_ask_for_edge():
    cons, _ = spec.loads("critical:\n  - {kind: decoupling, cap: C1, part: U1, pin: VDD, max_mm: 1.5, edge: true}\n")
    assert cons.critical[0].edge is True
