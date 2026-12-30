"""Mechanical features: keepouts, mounting holes, shield cans, chamfers.

Everything else in :mod:`bdgen.layout` reasons about *parts* -- their pads,
their courtyards, the nets between them.  None of it knows that a board is a
physical object that gets screwed into an enclosure and has metal boxes
soldered over its analogue front end.  Those features do not appear in a
netlist and cannot be derived from one, and they are not preferences either:
a mounting hole is a hole, and a component placed on it does not exist.

Three primitives, and the reason each is a separate kind of thing:

``Keepout``
    A region no courtyard may enter.  The board outline already works this
    way -- :func:`bdgen.layout.cost.outside_area` measures courtyard area
    outside the usable region -- and a keepout is the same statement made
    about an interior region instead of the exterior one.

``MountingHole``
    A drill plus the annular clearance its standoff needs.  Kept as one
    object rather than two because the two numbers belong together: the
    drill is what the fabricator makes and the standoff diameter is what
    the assembler needs clear, and separating them is how a board ends up
    with a correct 3.2 mm hole that no screw can be reached.

``ShieldCan``
    A region a *named* set of parts must sit inside and everything else must
    stay outside.  Both halves are needed and they are not the same
    constraint: an RF front end has to be under the can for the can to do
    anything, and nothing else may be under it because the can is a metal
    box soldered to the board.  A ``Keepout`` alone expresses only the
    second half; a region assignment (see
    :class:`bdgen.layout.constraints.Region`) expresses only the first.

Coordinates are millimetres, **board-relative**, origin at the top-left of
the outline, y down -- the same frame :class:`bdgen.layout.model.Layout`
uses, so a keepout and a placement can be compared without a transform.
The emitter adds ``kicad_pcb.BOARD_ORIGIN_MM`` on the way out; see the note
on that constant, and on :func:`bdgen.layout.pipeline.to_placement`.

How the placer learns about them
--------------------------------

:func:`attach` puts the resolved features on the
:class:`~bdgen.layout.model.LayoutContext`, which is the same route
``ctx.net_weights``, ``ctx.ownership`` and ``ctx.matched`` already take.
The gradient in :mod:`bdgen.layout.analytic` and the containment step in
:mod:`bdgen.layout.legalize` both read ``ctx.keepouts`` through
``getattr``, so a design that declares nothing pays nothing and no existing
caller changes.

Provenance: what is measured and what is specified
--------------------------------------------------

A design's mechanical numbers belong to the design, not to this module, and
each should say where it came from.  When a vendor publishes no dimensioned
drawing, numbers scaled off a picture are acceptable only if every one is
stated with its measurement (source image, pixel extents, scale, error), so a
later, better source can replace it knowingly rather than by accident.  The
bundled example does exactly this in its layout module.  Standard values such
as the 3.2 mm M3 clearance drill below are specifications, not measurements.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from bdgen.layout.geometry import Box
from bdgen.layout.model import BOTTOM, TOP

#: Layer sets a mechanical feature can apply to.
LAYER_TOP, LAYER_BOTTOM, LAYER_BOTH = "top", "bottom", "both"
LAYER_SETS = (LAYER_TOP, LAYER_BOTTOM, LAYER_BOTH)

#: Standoff clear diameter for an M3 screw, in mm.  An M3 hex standoff is
#: 5.5 mm across the flats and 6.35 mm across the corners, and a nut driver
#: needs to get over it; 8 mm is the number board shops and enclosure
#: designers use for M3 and it is what the four corners of this board are
#: sized for.  Not a measurement -- a convention.
M3_STANDOFF_MM = 8.0

#: Clearance drill for an M3 screw.  Specified, not measured: ISO 273
#: "medium" for M3 is 3.2 mm.
M3_DRILL_MM = 3.2


# --------------------------------------------------------------------------
# Primitives
# --------------------------------------------------------------------------

@dataclass
class Keepout:
    """A region a courtyard may not occupy, in board-relative millimetres.

    ``shape`` and ``diameter_mm`` describe what the feature physically *is*,
    which is what the board emitter and any human reading a report need.
    ``box`` is what the placer, the legaliser and the rule all use, and it is
    the only geometry any of them see.

    **A circular keepout is enforced as its circumscribed square.**  That is
    a deliberate over-estimate of about 27% in area, and the reason is the
    lesson recorded in :func:`bdgen.layout.geometry.load_node`: the placer
    legalises against one geometry and KiCad checks another, so any
    disagreement between the cost term, the legaliser and the rule is
    invisible until a board fails for no visible reason.  Rectangle-circle
    intersection has a closed form, but its gradient does not have a simple
    one, and a metric whose gradient is an approximation of a different
    shape is exactly that failure mode.  Erring outwards on a standoff
    clearance costs a few millimetres of board and cannot cause a clash.

    ``exempt`` names parts allowed inside anyway -- the members of a shield
    can, for its exclusion half.  ``only`` restricts the keepout to a named
    set, which with ``invert`` gives containment: "these parts, and only
    these, must be inside this box".
    """
    name: str
    box: Box
    shape: str = "rect"
    #: for ``shape == "circle"``: the diameter the box circumscribes
    diameter_mm: float = 0.0
    layers: str = LAYER_BOTH
    #: parts allowed inside despite the keepout
    exempt: tuple = ()
    #: when non-empty, the keepout applies to these parts only
    only: tuple = ()
    #: True: the named parts must be *inside* the box rather than outside it
    invert: bool = False
    note: str = ""

    def __post_init__(self):
        if self.layers not in LAYER_SETS:
            raise ValueError(
                "Keepout %r: layers must be one of %s, got %r"
                % (self.name, ", ".join(LAYER_SETS), self.layers))
        if self.invert and not self.only:
            raise ValueError(
                "Keepout %r: an inverted keepout with no `only` set would "
                "require every part on the board inside one box" % self.name)

    def applies_to(self, ref: str, side: str = TOP) -> bool:
        """Does this keepout constrain ``ref`` placed on ``side``?"""
        if self.layers != LAYER_BOTH:
            want = LAYER_BOTTOM if side == BOTTOM else LAYER_TOP
            if self.layers != want:
                return False
        if self.only:
            return ref in self.only
        return ref not in self.exempt

    @property
    def area(self) -> float:
        return self.box.area

    def as_dict(self) -> dict:
        d = {"name": self.name, "shape": self.shape,
             "box_mm": [round(v, 3) for v in self.box.as_tuple()],
             "layers": self.layers, "invert": self.invert,
             "area_mm2": round(self.box.area, 2)}
        if self.diameter_mm:
            d["diameter_mm"] = self.diameter_mm
        if self.only:
            d["only"] = list(self.only)
        if self.exempt:
            d["exempt"] = len(self.exempt)
        if self.note:
            d["note"] = self.note
        return d


@dataclass
class MountingHole:
    """A drill and the standoff clearance around it.

    ``x_mm``/``y_mm`` are the hole *centre*, board-relative.  ``plated`` is
    recorded but not acted on here: whether the hole is tied to ground
    changes the copper, not the placement, and the placement is all this
    module decides.
    """
    name: str
    x_mm: float
    y_mm: float
    drill_mm: float = M3_DRILL_MM
    standoff_mm: float = M3_STANDOFF_MM
    plated: bool = False
    note: str = ""

    @property
    def clear_mm(self) -> float:
        """Diameter that has to stay clear of courtyards."""
        return max(self.standoff_mm, self.drill_mm)

    def keepout(self) -> Keepout:
        r = 0.5 * self.clear_mm
        return Keepout(
            name=self.name,
            box=Box(self.x_mm - r, self.y_mm - r,
                    self.x_mm + r, self.y_mm + r),
            shape="circle", diameter_mm=self.clear_mm,
            layers=LAYER_BOTH,
            note=self.note or ("%.1f mm standoff clearance around a %.1f mm "
                               "drill" % (self.clear_mm, self.drill_mm)))

    def spec(self) -> dict:
        """What the board emitter needs, as a plain mapping."""
        return {"name": self.name, "x_mm": round(self.x_mm, 4),
                "y_mm": round(self.y_mm, 4), "drill_mm": self.drill_mm,
                "plated": self.plated}

    def as_dict(self) -> dict:
        d = self.spec()
        d["standoff_mm"] = self.standoff_mm
        if self.note:
            d["note"] = self.note
        return d


@dataclass
class ShieldCan:
    """A rectangular can: named parts inside it, everything else outside.

    ``refs`` is the declaration.  ``members`` is what :meth:`Mechanical.
    resolve` fills in, and it is the declaration plus every support part the
    design records as belonging to a declared member -- because a shield can
    contains a device *and its local decoupling*, and a term that pulls a
    decoupling capacitor to its parent's supply pad while a keepout pushes it
    out of the can the parent is in is two constraints fighting over the same
    0402.

    ``exclusive`` and ``contain`` are separate switches so a can whose
    contents this capture does not model can still be *recorded* without
    carving a hole in the board to protect circuitry that is not there (for
    example, RF cans over an output network the capture does not yet model).
    """
    name: str
    box: Box
    refs: tuple = ()
    #: non-members must stay out
    exclusive: bool = True
    #: members must stay in
    contain: bool = True
    layers: str = LAYER_TOP
    note: str = ""
    #: filled by :meth:`Mechanical.resolve`; equals ``refs`` until then
    members: tuple = ()

    @property
    def enforced(self) -> bool:
        return bool(self.exclusive or self.contain)

    def resolved(self) -> tuple:
        return self.members or self.refs

    def keepouts(self) -> list:
        """The one or two :class:`Keepout` objects this can implies."""
        out = []
        mem = self.resolved()
        if self.exclusive:
            out.append(Keepout(
                name=self.name + ":exclusion", box=self.box, shape="rect",
                layers=self.layers, exempt=tuple(mem),
                note="under shield can %r: %s" % (self.name, self.note)))
        if self.contain and mem:
            out.append(Keepout(
                name=self.name + ":containment", box=self.box, shape="rect",
                layers=self.layers, only=tuple(mem), invert=True,
                note="must sit under shield can %r" % self.name))
        return out

    def as_dict(self) -> dict:
        d = {"name": self.name,
             "box_mm": [round(v, 3) for v in self.box.as_tuple()],
             "size_mm": [round(self.box.w, 2), round(self.box.h, 2)],
             "declared_refs": list(self.refs),
             "members": list(self.resolved()),
             "exclusive": self.exclusive, "contain": self.contain,
             "layers": self.layers}
        if self.note:
            d["note"] = self.note
        return d


@dataclass
class Mechanical:
    """Every mechanical feature of one board, as one declarable object.

    ``chamfer_mm`` is the 45-degree corner cut, 0 for a square outline.  It
    lives here rather than on :class:`~bdgen.layout.model.Board` because the
    placer does not model it: the usable region is still the rectangle inset
    by ``margin_mm``, and the corners are kept clear by the standoff
    keepouts, which on this board comfortably cover the chamfers.  A board
    with a chamfer and no corner mounting holes would need the outline
    itself modelled as four triangular keepouts, and that is honestly not
    implemented -- see :func:`chamfer_keepouts` for the one line it would
    take and why it is off by default.
    """
    name: str = ""
    holes: tuple = ()
    cans: tuple = ()
    #: keepouts that are neither a hole nor a can -- a connector's mating
    #: envelope, a heatsink footprint, a label area
    keepouts: tuple = ()
    chamfer_mm: float = 0.0
    provenance: dict = field(default_factory=dict)

    # -- membership -------------------------------------------------------
    def resolve(self, ctx=None) -> "Mechanical":
        """Expand each can's declared refs with the support parts they own.

        Uses ``Instance.attributes["decouples"]``, the design's own record of
        which part serves which -- the same source
        :func:`bdgen.layout.pipeline.ownership_pairs` uses, and for the same
        reason (DECISIONS D-009): a stated owner is better evidence than a
        derived one.  Idempotent, and a no-op without a context.
        """
        design = getattr(ctx, "design", None)
        for can in self.cans:
            mem = list(can.refs)
            if design is not None:
                declared = set(can.refs)
                for ref, inst in sorted(design.instances.items()):
                    owner = inst.attributes.get("decouples")
                    if owner in declared and ref not in declared:
                        mem.append(ref)
                mem = [r for r in mem if r in design.instances]
            can.members = tuple(mem)
        return self

    # -- flattening -------------------------------------------------------
    def hole_keepouts(self) -> list:
        return [h.keepout() for h in self.holes]

    def placement_keepouts(self) -> tuple:
        """Every keepout the cost model, legaliser and rule should see."""
        out = list(self.hole_keepouts()) + list(self.keepouts)
        for can in self.cans:
            out.extend(can.keepouts())
        return tuple(out)

    def hole_specs(self) -> list:
        return [h.spec() for h in self.holes]

    def outline_boxes(self) -> list:
        """``(name, x0, y0, x1, y1)`` for every can, for documentation."""
        return [(c.name,) + c.box.as_tuple() for c in self.cans]

    def as_dict(self) -> dict:
        return {
            "name": self.name,
            "chamfer_mm": self.chamfer_mm,
            "holes": [h.as_dict() for h in self.holes],
            "cans": [c.as_dict() for c in self.cans],
            "keepouts": [k.as_dict() for k in self.keepouts],
            "keepout_area_mm2": round(
                sum(k.area for k in self.placement_keepouts()
                    if not k.invert), 1),
            "provenance": dict(self.provenance),
        }


def chamfer_keepouts(mech: Mechanical, board) -> list:
    """The four corner triangles a chamfer removes, as bounding squares.

    Off by default and not called from :func:`attach`, because a bounding
    square around a 3.4 mm triangle is twice the area it should exclude and
    on this board the standoff keepouts already cover the corners.  It is
    here so that a board with a chamfer and no corner holes has an answer
    other than "not modelled".
    """
    c = mech.chamfer_mm
    if c <= 0.0:
        return []
    w, h = board.width_mm, board.height_mm
    corners = [("chamfer_tl", 0.0, 0.0), ("chamfer_tr", w - c, 0.0),
               ("chamfer_bl", 0.0, h - c), ("chamfer_br", w - c, h - c)]
    return [Keepout(name=n, box=Box(x, y, x + c, y + c), shape="rect",
                    layers=LAYER_BOTH,
                    note="bounding square of a %.1f mm 45-degree chamfer; "
                         "twice the area actually removed" % c)
            for n, x, y in corners]


# --------------------------------------------------------------------------
# Handing the features to the placer
# --------------------------------------------------------------------------

def attach(ctx, mech: Mechanical) -> Mechanical:
    """Put resolved mechanical features on a layout context.

    Sets ``ctx.keepouts`` (what the cost model and legaliser read),
    ``ctx.shield_cans`` and ``ctx.mechanical`` (what the rule reads).  The
    same route ``ctx.net_weights``, ``ctx.ownership`` and ``ctx.matched``
    take, and for the same reason: those are inputs a *design* owns, and the
    context is where every stage agrees on them.

    Call this before global placement.  Attaching after legalisation records
    the constraint without ever enforcing it, which is the failure mode
    ``spec.load()`` exists to prevent on the requirements side.
    """
    mech.resolve(ctx)
    ctx.keepouts = mech.placement_keepouts()
    ctx.shield_cans = tuple(mech.cans)
    ctx.mechanical = mech
    return mech


def detach(ctx) -> None:
    """Remove the features again -- used to measure a before/after."""
    for attr in ("keepouts", "shield_cans", "mechanical"):
        if hasattr(ctx, attr):
            delattr(ctx, attr)


# --------------------------------------------------------------------------
# Reporting
# --------------------------------------------------------------------------

def report(ctx, layout, mech: Mechanical, limit: int = 8) -> dict:
    """What the mechanical features cost this layout, as real numbers.

    Reports the intruding courtyard area both with and without locked
    placements, for the reason :func:`bdgen.layout.cost.outside_area` gives:
    a locked part is a placement *input*, so counting it measures the
    declaration rather than the placer, and the placer could not act on the
    result either way.  It is still shown, because a locked connector
    sitting on a mounting hole is a mechanical clash the declaration got
    wrong and the loudest possible place for it is a report.

    Does not require :func:`attach` to have been called -- a report on a
    layout the features were never applied to is exactly the "before"
    measurement.
    """
    from bdgen.layout import cost as K

    mech.resolve(ctx)
    kos = mech.placement_keepouts()
    st = K.PlacementState(ctx, layout)

    blocked = tuple(k for k in kos if not k.invert)
    contain = tuple(k for k in kos if k.invert)

    # Reported separately, because they are not comparable quantities.
    # Intrusion area is what it says.  A containment "area", the courtyard
    # falling outside its can, saturates at the courtyard's own area the
    # moment the part is fully clear of the can -- the same property
    # ``outside_area`` has against the board -- so summing the two would let
    # one part 40 mm from its can swamp every real intrusion on the board.
    free_area = K.keepout_area(st, blocked)
    intrusion, intrusions = K.keepout_area(st, blocked, per_part=True,
                                           include_locked=True)
    escape, escapes = K.keepout_area(st, contain, per_part=True,
                                     include_locked=True)

    unfittable = []
    for can in mech.cans:
        if not can.contain:
            continue
        for ref in can.resolved():
            g = ctx.keepout.get(ref)
            if g is None:
                continue
            if g.w > can.box.w + 1e-9 or g.h > can.box.h + 1e-9:
                unfittable.append(
                    "%s courtyard %.2f x %.2f does not fit can %s (%.2f x "
                    "%.2f)" % (ref, g.w, g.h, can.name, can.box.w,
                               can.box.h))

    out = {
        "board_mm": [layout.board.width_mm, layout.board.height_mm],
        "chamfer_mm": mech.chamfer_mm,
        "mounting_holes": len(mech.holes),
        "hole_drill_mm": sorted({h.drill_mm for h in mech.holes}),
        "hole_standoff_mm": sorted({h.standoff_mm for h in mech.holes}),
        "hole_centres_mm": [[round(h.x_mm, 2), round(h.y_mm, 2)]
                            for h in mech.holes],
        "shield_cans": len(mech.cans),
        "shield_cans_enforced": sum(1 for c in mech.cans if c.enforced),
        "can_members": {c.name: list(c.resolved()) for c in mech.cans
                        if c.resolved()},
        "keepouts_enforced": len(blocked),
        "containments_enforced": len(contain),
        "blocked_area_mm2": round(sum(k.area for k in blocked), 1),
        "blocked_fraction_of_board": round(
            sum(k.area for k in blocked)
            / max(layout.board.usable.area, 1e-9), 4),
        "keepout_mm2": round(free_area, 3),
        "keepout_incl_locked_mm2": round(intrusion, 3),
        "can_escape_mm2": round(escape, 3),
        "parts_intruding": len({r for r, _n, _a in intrusions}),
        "parts_intruding_locked": sorted(
            {r for r, _n, _a in intrusions
             if layout.placements[r].locked}),
        "worst_intrusions": [
            {"ref": r, "keepout": n, "mm2": round(a, 3)}
            for r, n, a in sorted(intrusions, key=lambda t: -t[2])[:limit]],
        "can_members_outside": [
            {"ref": r, "can": n.split(":")[0], "outside_mm2": round(a, 3)}
            for r, n, a in sorted(escapes, key=lambda t: -t[2])[:limit]],
        "can_members_outside_count": len({r for r, _n, _a in escapes}),
        "members_too_big_for_their_can": unfittable,
        "provenance": dict(mech.provenance),
    }
    return out


def summary_line(rep: dict) -> str:
    """One line, for a caller that wants a number rather than a dict."""
    return ("keepout %.1f mm2 over %d part(s); %d can member(s) outside; "
            "%d/%d cans enforced; %.1f%% of the usable board blocked"
            % (rep["keepout_incl_locked_mm2"], rep["parts_intruding"],
               rep["can_members_outside_count"],
               rep["shield_cans_enforced"], rep["shield_cans"],
               100.0 * rep["blocked_fraction_of_board"]))


def outline_points(width_mm: float, height_mm: float,
                   chamfer_mm: float = 0.0, origin=(0.0, 0.0)) -> list:
    """Corner points of a rectangular outline with 45-degree chamfers.

    Returned anticlockwise-on-paper from the top-left, ready to be joined
    into a closed polygon.  ``chamfer_mm <= 0`` gives the four square
    corners, so the caller has one code path.  Lives here rather than in the
    emitter because it is geometry, and the emitter should not be the only
    thing that knows the shape of the board.
    """
    ox, oy = origin
    w, h = width_mm, height_mm
    c = max(0.0, min(chamfer_mm, 0.5 * min(w, h)))
    if c <= 0.0:
        return [(ox, oy), (ox + w, oy), (ox + w, oy + h), (ox, oy + h)]
    return [
        (ox + c, oy), (ox + w - c, oy),
        (ox + w, oy + c), (ox + w, oy + h - c),
        (ox + w - c, oy + h), (ox + c, oy + h),
        (ox, oy + h - c), (ox, oy + c),
    ]


def chamfer_clearance_mm(mech: Mechanical, board) -> float:
    """Closest approach of the usable region's corner to a chamfer.

    A sanity check with a purpose: the placer's usable area is the outline
    inset by ``margin_mm``, which is a rectangle, so nothing in the placer
    knows the corners have been cut off.  If this comes back at or below the
    project's ``min_copper_edge_clearance`` of 0.3 mm, the margin is not
    protecting the chamfer and the corners need real keepouts -- see
    :func:`chamfer_keepouts`.
    """
    c = mech.chamfer_mm
    if c <= 0.0:
        return float("inf")
    m = board.margin_mm
    # the chamfer is the line x + y = c; the nearest usable corner is (m, m)
    return (2.0 * m - c) / math.sqrt(2.0)
