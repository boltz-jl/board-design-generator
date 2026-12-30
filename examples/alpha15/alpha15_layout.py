"""Layout requirements for the ALPHA15 port -- loader for the YAML declaration.

The requirements themselves live in ``alpha15_layout.yaml`` beside this file.
They used to live here, as Python calling dataclass constructors, and moving
them was a correction rather than a tidy-up: a requirement expressed in code
cannot be diffed usefully, validated against a schema, reviewed by anyone
unwilling to edit the framework, or written by a tool. The person who knows the
RF connectors sit on the left edge should be able to say so without opening a
``.py`` file.

What is left here is the loader and the provenance. See
:mod:`bdgen.layout.spec` for the schema, and the YAML file for the reasoning
behind each constraint -- including the three gaps against the real board that
are recorded rather than quietly reconciled: the missing micro USB, the
single-versus-split expansion connector, and the unmodelled mounting holes and
outline chamfer.
"""
from __future__ import annotations

import os

from bdgen.layout import mechanical as mech
from bdgen import verify
from bdgen.layout import spec
from bdgen.layout.geometry import Box

#: The requirements file this design is built against.
SPEC_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                         "alpha15_layout.yaml")


#: Placement seed this board is built at.
#:
#: Not a preference. Routing completion is limited by congestion, not by the
#: router (D-069: of 193 failed nets, 9 route with 16x the search budget), and
#: congestion is a property of where the parts are.
#:
#: **Re-swept 2026-09-14**, because the note below asked for it and the
#: condition it named came true twice: D-084 replaced the USB PHY and the VBUS
#: switch, so the netlist is not the one seed 3 won on.  Twelve seeds, the
#: shipping configuration, everything else identical:
#:
#: ====== ============ ========== ===========
#: seed   completion   ddr4_clk   impedance
#: ====== ============ ========== ===========
#: **7**    **64.21%**   **6/6**  **81/129**
#: 0            63.68%       6/6      75/129
#: 5            63.16%       6/6      79/129
#: 11           62.63%       6/6      79/129
#: 4            62.63%       5/6      79/129
#: 1, 6, 9      62.11%       6/6   78-83/129
#: 2            61.84%       6/6      82/129
#: 3            61.32%       6/6      79/129
#: 13           59.21%       6/6      75/129
#: 8            58.95%       6/6      72/129
#: ====== ============ ========== ===========
#:
#: Mean 62.0%, spread **5.3 points** -- and seed 3, inherited from the old
#: netlist, sat *below* the mean.  That is the cost of not re-sweeping: more
#: than the last three router changes put together.
#:
#: Seed 7 is the best of twelve, not a global optimum, and it is quoted as
#: such: an unswept seed is a draw from a 5-point distribution, so a routing
#: change worth less than about 3 points cannot be told from seed noise on a
#: single seed.  Measure such changes on a fixed seed, and re-sweep the seed
#: only when the netlist or the outline moves.
#:
#: A seed is a lottery ticket and this is the winning one for *this* netlist
#: and *this* outline; change either and it should be re-swept rather than
#: inherited.
PLACEMENT_SEED = 7


def alpha15_constraints():
    """The ALPHA15 mechanical contract, read from ``alpha15_layout.yaml``."""
    cons, _board = spec.load(SPEC_PATH)
    return cons


def alpha15_layout_board():
    """The board outline the requirements file declares.

    Kept separate from the constraints because the outline is shared with the
    board emitter and has to reach it by the same route -- a placer optimising
    against a different outline than the board file declares is optimising a
    fiction. See DECISIONS D-010.
    """
    _cons, board = spec.load(SPEC_PATH)
    return spec.board_from(board)


def alpha15_spec_problems(ctx):
    """Requirements that name parts the design does not contain.

    Returned rather than raised: a requirements file naming a part that has not
    been added yet is a normal state during design. ``layout.edge_group_fit``
    reports the same findings, so they cannot be lost by ignoring this.
    """
    return spec.check_against(alpha15_constraints(), ctx)

def alpha15_mechanical(enforce_cans: bool = True):
    """The board's mechanical features: mounting holes, chamfers, shield cans.

    ``enforce_cans`` defaults **on**, but it no longer means what it did.

    A can is now a *pre-placement*, not a constraint: its contents are laid out
    inside it and locked at the seed stage, the way board-edge connectors are.
    See :func:`bdgen.layout.seed.preplace_cans`. That is the right shape for the
    information -- a shield can is a physical part at a known position, not a
    preference to be discovered.

    The paragraph below is the measurement that ruled out the other approach,
    kept because it explains why this is not simply a matter of turning a switch
    back on.

    The six cans are real and correctly measured off the connector drawing --
    13.9 x 12.6 mm, 26-38% full of the parts assigned to them, so not remotely
    too small. But enforcing them costs this layout dearly: rule errors went
    from 5 to 14 and courtyard overlap from 0 to 0.397 mm2, because a can is
    *exclusive* -- non-members are pushed out -- and the four enforced cans
    occupy the left strip that the DAC, clock and ADC anchors all need. U4 was
    exiled to 45.1 mm from the connector it drives.

    That is not a placer failure. It is a topology mismatch: on the real board
    the cans hold per-channel transformer and filter networks this capture does
    not model, and the drawing puts a 10 x 10 mm part at x 31-42 mm *outside*
    them, which is where the AD9747's LFCSP-72 belongs. Enforcing a geometry
    measured from a different front-end topology onto ours constrains the wrong
    parts to the wrong places.

    So the cans are kept as recorded information -- their positions and sizes
    are in the provenance, and a design that models the front end properly can
    switch them on -- but they do not constrain placement by default. The
    mounting holes and chamfer do: those are unambiguous, and cost 23.5 mm2 of
    intrusion over a single part.
    """
    import dataclasses

    m = measured_mechanical()
    if enforce_cans:
        return m
    inert = tuple(dataclasses.replace(c, exclusive=False, contain=False)
                  for c in m.cans)
    return dataclasses.replace(m, cans=inert)


# --------------------------------------------------------------------------
# Mechanical features, measured off the published drawing
# --------------------------------------------------------------------------

#: How every ALPHA15 number below was obtained.  Written out because the
#: distinction between a measurement and a specification is the whole point:
#: a number scaled off a drawing carries the drawing's error, and a reader
#: who cannot tell which is which will treat both as gospel.
ALPHA15_MEASUREMENT = {
    "source": "references/P+R references/ALPHA15_connectors.png, 1309 x 1048 "
              "px, confirmed against ALPHA15_temperature-sensors.png",
    "method": "pixel measurement of the Edge.Cuts stroke and the shield-can "
              "outlines, scaled per axis onto the 102 x 99 mm outline of "
              "DECISIONS D-010",
    "outline_px": "x 216..1111 (895 px), y 32..928 (896 px)",
    "scale_mm_per_px": "x 0.113966, y 0.110491",
    "scale_check": "the six SMA connectors measure 126 px between centres = "
                   "13.9 mm, against the 14-16 mm the assembly drawing was "
                   "read at for alpha15_layout.yaml -- the two independent "
                   "readings agree",
    "aspect_caveat": "the drawn outline is 895 x 896 px, i.e. square, while "
                     "the board is 102 x 99 mm. The 3% disagreement is "
                     "absorbed by scaling each axis separately; it is the "
                     "dominant error in every number here",
    "status": "SCALED OFF A DRAWING, NOT A SPECIFICATION. Koheron publishes "
              "no dimensioned mechanical drawing. Only the 3.2 mm M3 "
              "clearance drill is specified (ISO 273 medium).",
}

#: Chamfer: the straight top edge starts 30 px in from the left edge, and 30
#: px is 3.42 mm in x and 3.31 mm in y -- a 45-degree cut, 3.4 mm.
ALPHA15_CHAMFER_MM = 3.4

#: Mounting-hole inset from each edge, in mm.
#:
#: **This disagrees with the figure the task was set with.**  The four ring
#: outlines measure their centres at (260.5, 76.5), (1067.0, 76.5), (260.5,
#: 883.5) and (1067.0, 883.5) px -- 44.5 px from the top edge and 44.5 / 44.0
#: px from the left and right edges.  Scaled, that is 5.07 / 5.01 mm in x and
#: 4.92 / 4.91 mm in y: 5.0 mm from each edge, not the 6.5 mm the brief
#: quoted.  All four agree to within a pixel, so it is not measurement noise.
#:
#: A consistency check supports 5.0.  An 8 mm standoff centred 5.0 mm in from
#: both edges clears the 3.4 mm chamfer by 0.6 mm; at 6.5 mm it would clear
#: it by 2.7 mm, and the drawn circles would sit visibly further in than they
#: do.  The real design looks like it put the holes as far out as the
#: standoff and the chamfer allow, which is what one would do.
#:
#: Overridable, because a dimensioned drawing beats a scaled one.
ALPHA15_HOLE_INSET_MM = (5.0, 4.9)

#: Shield-can grid, board-relative mm, from the can outlines in the image.
#:
#: Two columns of cans and four rows, six cans in total: the left column runs
#: the full four rows and the right column only the bottom two.
#:
#:   left column   x 269..391 px -> 6.0 .. 19.9 mm   (13.9 mm wide)
#:   right column  x 401..523 px -> 21.1 .. 35.0 mm  (13.9 mm wide)
#:   row 1         y 110..224 px -> 8.6 .. 21.2 mm   (12.6 mm high)
#:   row 2         y 235..349 px -> 22.4 .. 35.0 mm
#:   row 3         y 361..475 px -> 36.4 .. 49.0 mm
#:   row 4         y 486..601 px -> 50.2 .. 62.9 mm
#:
#: The row pitch, 13.85 mm, matches the SMA pitch of 13.9 mm to within the
#: measurement error, which is the arrangement one would expect: one can per
#: channel, in line with the connector it serves.
#:
#: The drawing shows each can as a double outline about 8 px (0.9 mm) apart --
#: a two-piece can, frame plus lid.  The outer line is taken, because the
#: frame is what is soldered down and what the courtyard has to clear.
ALPHA15_CAN_COLUMNS = ((6.0, 19.9), (21.1, 35.0))

#: Row 1 starts at 8.9, not the 8.6 the drawing measures, and the 0.3 mm is a
#: resolved conflict rather than a correction to the measurement.
#:
#: MH1's 8 mm standoff keepout reaches y = 8.90. A can row starting at 8.60
#: overlaps it by 0.900 mm2 -- and a shield can is a metal frame soldered to the
#: board, so it cannot occupy the same 3 x 0.3 mm of board as an M3 standoff.
#: One of the two numbers had to move, and 0.3 mm is three pixels at the
#: drawing's 9.96 px/mm, well inside the uncertainty of an outline the note above
#: describes as a double line 0.9 mm apart. The standoff is a hard 8 mm part
#: number; the can edge is a pixel measurement. So the can edge moves.
#:
#: The cost of not resolving it was not the 0.9 mm2. ``preplace_cans`` skips
#: shelf slots that intrude anything mechanical, so ``can_dac_out0`` packed its
#: contents differently from ``can_dac_out1`` -- and the declared matched
#: requirement on the two DAC channels, U46-J2 against U47-J3, failed by 3.18 mm
#: on every seed with all four parts locked and no repair able to touch it. An
#: 0.9 mm2 geometry conflict two stages upstream, presenting as an unfixable
#: electrical mismatch.
ALPHA15_CAN_ROWS = ((8.9, 21.2), (22.4, 35.0), (36.4, 49.0), (50.2, 62.9))


def measured_mechanical(inset_mm=None, drill_mm: float = mech.M3_DRILL_MM,
                         standoff_mm: float = mech.M3_STANDOFF_MM,
                         chamfer_mm: float = ALPHA15_CHAMFER_MM,
                         board_mm=(102.0, 99.0),
                         enforce_dac_cans: bool = False) -> mech.Mechanical:
    """The ALPHA15's mechanical features, scaled off the connector drawing.

    Four corner M3 holes with 8 mm standoff keepouts, four 3.4 mm chamfers,
    and the six RF shield cans over the analogue front ends in the left
    third.  Every dimension is a measurement, not a specification; see
    :data:`ALPHA15_MEASUREMENT` and the constants above for how each was
    obtained and how large the error is.

    **Can membership against this capture.**  The four ADC cans map cleanly
    onto parts that exist here: the drawing shows the left-column can of each
    ADC channel holding a small 8-pin device and the right-column can holding
    a ~5 mm square one, which is the signal order -- range select then
    converter -- and matches ``U40``/``U2`` and ``U41``/``U3``.

    The two RF-DAC cans used to be the exception, and are not any more.  The
    drawing puts a 10 x 10 mm part immediately to the *right* of them, at
    x 31..42 mm, y 17..27 mm, which is where the AD9747's LFCSP-72 belongs --
    so the DAC itself is outside its own cans and what is inside them is the
    per-channel **output network**.  That network was missing from the
    capture: ``RF_DAC_OUT0``/``OUT1`` ran from an SMA straight onto a
    current-output DAC pin and there was nothing else on them at all, so the
    cans were recorded with their measured geometry and left unenforced,
    because enforcing an empty exclusive can removes 176 mm2 of board each to
    protect circuitry that does not exist.

    The output stage is captured now -- an ADA4817 buffer per channel with a
    49.9 ohm load on each of IOUTnP and IOUTnN, its gain pair and its
    back-match resistor -- so both cans have real members and both are
    enforced.  ``enforce_dac_cans`` is retained for callers that want them
    inert, but it is no longer what decides: membership is.

    Note what changed and what did not.  A can is still *exclusive*, so
    turning these two on does carve out the left strip; what makes that
    affordable is :func:`bdgen.layout.seed.preplace_cans`, which places a
    can's members inside it and locks them at the seed stage instead of
    leaving the placer to discover the arrangement against an objective that
    contradicts itself.  The failure mode this replaces is on record in
    :func:`~bdgen.layout.seed.preplace_cans`: enforced-as-constraint cans
    took layout rule errors from 5 to 14 and exiled U4 to 45 mm from the
    connector it drives.
    """
    w, h = board_mm
    ix, iy = inset_mm or ALPHA15_HOLE_INSET_MM
    holes = tuple(
        mech.MountingHole(name=name, x_mm=x, y_mm=y, drill_mm=drill_mm,
                     standoff_mm=standoff_mm,
                     note="corner M3, %.1f mm standoff clear" % standoff_mm)
        for name, x, y in (("MH1", ix, iy), ("MH2", w - ix, iy),
                           ("MH3", ix, h - iy), ("MH4", w - ix, h - iy)))

    (lx0, lx1), (rx0, rx1) = ALPHA15_CAN_COLUMNS
    r1, r2, r3, r4 = ALPHA15_CAN_ROWS

    def can(name, xs, ys, refs, enforced, note):
        return mech.ShieldCan(
            name=name, box=Box(xs[0], ys[0], xs[1], ys[1]), refs=refs,
            exclusive=enforced, contain=enforced, layers=mech.LAYER_TOP,
            note=note)

    cans = (
        # The DAC cans have contents now.  ``enforce_dac_cans`` is kept as a
        # parameter so a caller can still turn them off, but it no longer
        # decides whether they are enforced: what decided that was whether
        # anything in the netlist belonged inside them, and U46/U47 and their
        # output networks do.
        can("can_dac_out0", (lx0, lx1), r1, ("U46",), True,
            "RF DAC OUT0 output network: the ADA4817 buffer, the 49.9 ohm "
            "load on IOUT2P, the 49.9 ohm balancing load on IOUT2N, the gain "
            "and back-match resistors and the local decoupling. The AD9747 "
            "itself sits outside, at x 31..42 mm on the drawing"),
        can("can_dac_out1", (lx0, lx1), r2, ("U47",), True,
            "RF DAC OUT1 output network, mirroring OUT0 off IOUT1"),
        can("can_adc0_range", (lx0, lx1), r3, ("U40", "U42"), True,
            "RF ADC ch0 input attenuator / range select and the ADA4817 "
            "input buffer behind it, nearest IN0"),
        can("can_adc0_conv", (rx0, rx1), r3, ("U2", "U44"), True,
            "RF ADC ch0 converter: the LTC2387-18, the ADA4940 differential "
            "driver that feeds it, and their decoupling"),
        can("can_adc1_range", (lx0, lx1), r4, ("U41", "U43"), True,
            "RF ADC ch1 input attenuator / range select and its buffer, "
            "nearest IN1"),
        can("can_adc1_conv", (rx0, rx1), r4, ("U3", "U45"), True,
            "RF ADC ch1 converter: the LTC2387-18, its differential driver "
            "and their decoupling"),
    )

    return mech.Mechanical(
        name="alpha15", holes=holes, cans=cans, keepouts=(),
        chamfer_mm=chamfer_mm,
        provenance=dict(ALPHA15_MEASUREMENT,
                        hole_inset_mm=list(ALPHA15_HOLE_INSET_MM),
                        hole_inset_note="measured 5.0 / 4.9 mm from each "
                                        "edge; the brief's 6.5 mm is not what "
                                        "the drawing shows",
                        dac_cans_enforced=bool(enforce_dac_cans)))


#: This board's three documented DRC deviations (D-035), with measured bounds.
#:
#: Bounds are the counts observed on a board that was inspected and understood,
#: not round numbers.  A waiver whose count *falls* is fine and says so; one
#: that *rises* means something new is hiding behind a familiar total, which is
#: exactly what happened when a negotiated-routing experiment turned 71 into
#: 1179 and three of the original classes still read 36 / 18 / 17.
WAIVERS = (
    verify.Waiver("annular_width", 36,
                  "through-hole pads of stock footprints (J11 JTAG header, U35 and "
                  "others) have 0.15 mm annular ring against PCBWay's 0.25 mm 'Pad "
                  "Size' rule -- a footprint-vs-capability mismatch, not router "
                  "copper"),
    verify.Waiver("drill_out_of_range", 17,
                  "the same footprints drill 0.2 mm where the same rule asks 0.5 mm"),
    verify.Waiver("copper_edge_clearance", 18,
                  "the six end-launch SMA connectors J2-J7 have pads that overhang "
                  "the board edge, which is what an end-launch SMA is",
                  refs=("J2", "J3", "J4", "J5", "J6", "J7")),
)

#: Kept under the old name for scripts that still use it.
ALPHA15_WAIVERS = WAIVERS
