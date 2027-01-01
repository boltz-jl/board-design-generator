"""Placement contracts: placement intent stated before placement, checked and costed by one measurement.

:mod:`bdgen.layout.constraints` holds what a design says about *where* things go: edge groups, regions,
anchors, matched separations, "between". This module adds the intent that a placement review checks
by eye and that nothing could state before:

``Cluster``
    parts that must stay together within a bounding size, optionally inside a named region
    (``regions:`` with ``pack: false``).
``Decoupling``
    a capacitor within a distance of the power pin it serves, pad to pad, on the same side unless
    allowed.
``EsdFirst``
    a protection part at its connector and the first part on every net it shares with it.
``Crystal``
    a crystal or oscillator within a distance of the pins it drives, with no unrelated part on the
    straight path between them and an optional guard band around it.
``AnalogSeparation``
    named sensitive parts at least a distance from named aggressors.
``Envelope``
    a 3D keep-out: a polygon on one side or both, occupied from ``z_mm[0]`` above the board surface.
    A part whose height (declared ``height_mm``, else the package table) reaches into it is a
    violation. A board-level height limit per region is ``regions: {..., max_height_mm: h}``
    (:class:`HeightLimit` wraps it).
``MatchedGroup``
    parts placed alike: a row (same rotation and side, aligned, equal or declared pitch) or mirror
    pairs about a common axis.
``Corridor``
    room for a bus kept clear of parts: a band from one part's side to another's (or a fixed box),
    a width or a track count wide. The routability estimate takes its tracks out of supply and its
    own nets' demand out of demand, so what is left is what the nets crossing the bus can use.

Every contract has one measurement, :meth:`findings`, which yields :class:`Finding` objects with the
excess over the bound (mm, or mm2 for envelopes and height limits). The rules in
:mod:`bdgen.rules.layout` turn findings into violations; :func:`cost` sums the excess for the placer,
the legaliser and the constraint repair. A rule and a cost that measure differently is the mistake the
``pcb-place-route`` skill warns about ("Never reimplement a rule's measurement"), so there is no
second implementation.

Coordinates: envelopes are board-relative millimetres (origin top-left of the outline, y down), the
frame :mod:`bdgen.layout.mechanical` uses; regions stay in usable-area fractions.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from bdgen.layout import geometry as geo
from bdgen.layout.model import BOTTOM, ROTATIONS, TOP, Placement

SIDES = ("top", "bottom", "both")

#: Excess charged for a discrete mismatch (wrong side, wrong rotation) in the cost, in mm-equivalents.
#: A position move cannot fix it, so it adds a constant: the term still scores the state worse, and the
#: rule reports it with what is wrong.
DISCRETE_EXCESS = 5.0

#: Areas below this (mm2) are taken as touching, not intruding.
AREA_TOL = 1e-6

#: Finite-difference step for the cost gradient, in mm.
FD_STEP = 0.05

#: Track pitch (trace plus clearance, mm) a corridor's ``tracks`` are converted to a width with when it
#: declares none: the routability estimate's default 0.10 mm trace and 0.09 mm clearance, rounded up.
CORRIDOR_PITCH_MM = 0.2

CORRIDOR_SIDES = ("left", "right", "top", "bottom")


# --------------------------------------------------------------------------
# Declarations
# --------------------------------------------------------------------------

@dataclass
class Cluster:
    """Parts that must stay together within ``max_size_mm`` (width, height; either orientation)."""
    name: str
    refs: tuple
    max_size_mm: tuple = None
    #: a region (``regions:``) the cluster's parts must also sit in; checked by ``layout.region``
    region: str = ""
    note: str = ""
    rule = "layout.cluster"

    def declared_refs(self):
        return tuple(self.refs)

    def involves(self, ref):
        return ref in self.refs

    def findings(self, view, only=None):
        if only is not None and not self.involves(only):
            return
        if not self.max_size_mm:
            return
        boxes = [(r, view.box(r)) for r in self.refs]
        boxes = [(r, b) for r, b in boxes if b is not None]
        if len(boxes) < 2:
            return
        x0 = min(b.x0 for _r, b in boxes)
        y0 = min(b.y0 for _r, b in boxes)
        x1 = max(b.x1 for _r, b in boxes)
        y1 = max(b.y1 for _r, b in boxes)
        w, h = x1 - x0, y1 - y0
        mw, mh = self.max_size_mm

        def over(a, b):
            return max(0.0, w - a) + max(0.0, h - b)
        excess = min(over(mw, mh), over(mh, mw))
        if excess <= 1e-9:
            return
        # the parts on the bounding box's edges are the ones to move in
        far = sorted({r for r, b in boxes if abs(b.x0 - x0) < 1e-6 or abs(b.x1 - x1) < 1e-6
                      or abs(b.y0 - y0) < 1e-6 or abs(b.y1 - y1) < 1e-6})
        yield Finding(
            self.rule, excess,
            "cluster %r spans %.1f x %.1f mm; declared limit %.1f x %.1f mm (%.1f mm over); outermost: %s"
            % (self.name, w, h, mw, mh, excess, ", ".join(far[:6])),
            refs=tuple(far) or tuple(r for r, _b in boxes),
            fix={"action": "pull_together", "cluster": self.name, "refs": list(self.refs),
                 "max_size_mm": [mw, mh]},
            data={"cluster": self.name, "span_mm": [round(w, 3), round(h, 3)],
                  "max_size_mm": [mw, mh], "excess_mm": round(excess, 3),
                  "box_mm": [round(v, 3) for v in (x0, y0, x1, y1)], "note": self.note})


@dataclass
class Decoupling:
    """``cap`` within ``max_mm`` of ``part``'s ``pin`` (number or name), pad to pad.

    With no ``pin``, the closest pad of ``part`` on a net the two share (ground excepted).
    ``same_side``: both on one side of the board (False allows a capacitor under the part).
    ``edge``: measure pad edge to pad edge (each pad's size and rotation) instead of pad centre to pad centre.
    """
    cap: str
    part: str
    max_mm: float
    pin: str = ""
    same_side: bool = True
    note: str = ""
    edge: bool = False
    rule = "layout.decoupling"

    def declared_refs(self):
        return (self.cap, self.part)

    def involves(self, ref):
        return ref in (self.cap, self.part)

    def _pins(self, view):
        """Pin numbers of ``part`` the capacitor serves, and the nets they are on."""
        nets_cap = view.nets_of(self.cap)
        nets_part = view.nets_of(self.part)
        if self.pin:
            inst = view.design.instances.get(self.part)
            numbers = {self.pin}
            if inst is not None:
                numbers |= {p.number for p in inst.part.pins if p.name == self.pin}
            out = {}
            for net, pins in nets_part.items():
                hit = [p for p in pins if p in numbers]
                if hit:
                    out[net] = hit
            return out, nets_cap
        shared = {n: pins for n, pins in nets_part.items()
                  if n in nets_cap and not _is_ground(view, n)}
        return shared, nets_cap

    def findings(self, view, only=None):
        if only is not None and not self.involves(only):
            return
        pc, pp = view.placement(self.cap), view.placement(self.part)
        if pc is None or pp is None:
            return
        target, nets_cap = self._pins(view)
        best = None
        for net, pins in sorted(target.items()):
            if net not in nets_cap:
                continue
            if self.edge:
                got = _closest_edge(view.pad_boxes(self.cap, nets_cap[net]), view.pad_boxes(self.part, pins))
            else:
                got = _closest(view.pads(self.cap, nets_cap[net]), view.pads(self.part, pins))
            if got is not None and (best is None or got[0] < best[0]):
                best = got + (net,)
        if best is None:
            if only is None:
                yield Finding(
                    self.rule, 0.0,
                    "%s is declared to decouple %s%s but shares no net with %s"
                    % (self.cap, self.part, (" pin %s" % self.pin) if self.pin else "",
                       ("that pin" if self.pin else "it")),
                    refs=(self.cap, self.part),
                    fix={"action": "fix_declaration", "cap": self.cap, "part": self.part},
                    data={"pin": self.pin, "note": self.note})
            return
        d, (pin_c, _xc, _yc), (pin_p, _xp, _yp), net = best
        how = "pad edge to pad edge" if self.edge else "pad to pad"
        excess = max(0.0, d - self.max_mm)
        side_bad = self.same_side and pc.side != pp.side
        if excess > 1e-9:
            yield Finding(
                self.rule, excess,
                "%s decouples %s pin %s (%s) %.2f mm away %s; declared maximum %.2f mm (%.2f mm over)"
                % (self.cap, self.part, pin_p, net, d, how, self.max_mm, excess),
                refs=(self.cap, self.part), nets=(net,),
                fix={"action": "move_closer", "refs": [self.cap, self.part], "pin": pin_p,
                     "max_mm": self.max_mm},
                data={"actual_mm": round(d, 3), "max_mm": self.max_mm, "pin": pin_p, "net": net,
                      "excess_mm": round(excess, 3), "note": self.note})
        if side_bad:
            yield Finding(
                self.rule, DISCRETE_EXCESS,
                "%s decouples %s but sits on the %s side and %s on the %s; declared same side"
                % (self.cap, self.part, pc.side, self.part, pp.side),
                refs=(self.cap, self.part), nets=(net,),
                fix={"action": "flip_side", "ref": self.cap, "side": pp.side},
                data={"cap_side": pc.side, "part_side": pp.side, "note": self.note})


@dataclass
class EsdFirst:
    """``part`` (ESD/TVS) within ``max_mm`` of ``connector`` and first on each net they share.

    "First" is measured pad to pad from the connector's pad on the net: no other part's pad on that
    net may be nearer the connector than the protection part's. ``nets`` limits the check to the
    named nets; ground nets are never checked.
    """
    part: str
    connector: str
    max_mm: float
    nets: tuple = ()
    note: str = ""
    rule = "layout.esd_first"

    def declared_refs(self):
        return (self.part, self.connector)

    def involves(self, ref):
        return ref in (self.part, self.connector)

    def findings(self, view, only=None):
        if only is not None and not self.involves(only):
            return
        if view.placement(self.part) is None or view.placement(self.connector) is None:
            return
        nets_p = view.nets_of(self.part)
        nets_j = view.nets_of(self.connector)
        shared = sorted(n for n in nets_p if n in nets_j and not _is_ground(view, n)
                        and (not self.nets or n in self.nets))
        for net in shared:
            jp = view.pads(self.connector, nets_j[net])
            got = _closest(view.pads(self.part, nets_p[net]), jp)
            if got is None:
                continue
            d = got[0]
            if d > self.max_mm + 1e-9:
                yield Finding(
                    self.rule, d - self.max_mm,
                    "%s protects %s on %s from %.2f mm (pad to pad); declared maximum %.2f mm (%.2f mm over)"
                    % (self.part, self.connector, net, d, self.max_mm, d - self.max_mm),
                    refs=(self.part, self.connector), nets=(net,),
                    fix={"action": "move_closer", "refs": [self.part, self.connector],
                         "max_mm": self.max_mm},
                    data={"actual_mm": round(d, 3), "max_mm": self.max_mm, "net": net,
                          "note": self.note})
            nearer = []
            for other, pins in view.net_members(net):
                if other in (self.part, self.connector) or view.placement(other) is None:
                    continue
                g = _closest(view.pads(other, pins), jp)
                if g is not None and g[0] < d - 1e-9:
                    nearer.append((g[0], other))
            if nearer:
                nearer.sort()
                dn, who = nearer[0]
                yield Finding(
                    self.rule, d - dn,
                    "%s is not first on %s: %s is %.2f mm from %s, %s %.2f mm (%.2f mm nearer)"
                    % (self.part, net, who, dn, self.connector, self.part, d, d - dn),
                    refs=(self.part, self.connector, who), nets=(net,),
                    fix={"action": "move_between", "ref": self.part, "a": self.connector,
                         "b": who},
                    data={"protection_mm": round(d, 3), "nearer": [[r, round(x, 3)] for x, r in nearer[:5]],
                          "net": net, "note": self.note})


@dataclass
class Crystal:
    """A crystal/oscillator within ``max_mm`` of ``device``'s pins it drives, nothing in between.

    Measured on the nets the two share (ground and power excepted): pad-to-pad distance against
    ``max_mm``; the straight path between the closest pads must not cross the courtyard of a part
    with no pad on those nets (same side as the crystal), reported as the length crossed; and with
    ``guard_mm`` no such part may come within that courtyard gap of the crystal. Load capacitors are
    on the crystal's nets, so they are allowed on the path and in the guard band.
    """
    part: str
    device: str
    max_mm: float
    guard_mm: float = 0.0
    note: str = ""
    rule = "layout.crystal"

    def declared_refs(self):
        return (self.part, self.device)

    def involves(self, ref):
        return ref in (self.part, self.device)

    def findings(self, view, only=None):
        if only is not None and not self.involves(only):
            return
        px, pd = view.placement(self.part), view.placement(self.device)
        if px is None or pd is None:
            return
        nets_x = view.nets_of(self.part)
        nets_d = view.nets_of(self.device)
        shared = sorted(n for n in nets_x if n in nets_d and not _is_ground(view, n)
                        and not _is_power(view, n))
        own = set()
        for net in nets_x:
            if _is_ground(view, net) or _is_power(view, net):
                continue
            own.update(r for r, _p in view.net_members(net))
        own.update((self.part, self.device))
        others = [r for r in view.refs() if r not in own
                  and view.placement(r) is not None and view.placement(r).side == px.side]
        for net in shared:
            got = _closest(view.pads(self.part, nets_x[net]), view.pads(self.device, nets_d[net]))
            if got is None:
                continue
            d, (_pa, ax, ay), (pin_b, bx, by) = got
            if d > self.max_mm + 1e-9:
                yield Finding(
                    self.rule, d - self.max_mm,
                    "%s is %.2f mm from %s pin %s on %s (pad to pad); declared maximum %.2f mm (%.2f mm over)"
                    % (self.part, d, self.device, pin_b, net, self.max_mm, d - self.max_mm),
                    refs=(self.part, self.device), nets=(net,),
                    fix={"action": "move_closer", "refs": [self.part, self.device],
                         "max_mm": self.max_mm},
                    data={"actual_mm": round(d, 3), "max_mm": self.max_mm, "net": net,
                          "note": self.note})
            for r in others:
                b = view.box(r)
                length = _segment_in_box(ax, ay, bx, by, b)
                if length > 1e-6:
                    yield Finding(
                        self.rule, length,
                        "%s sits on the path from %s to %s on %s (%.2f mm of it crosses %s's courtyard)"
                        % (r, self.part, self.device, net, length, r),
                        refs=(r, self.part, self.device), nets=(net,),
                        fix={"action": "clear_path", "ref": r, "between": [self.part, self.device]},
                        data={"crossed_mm": round(length, 3), "net": net, "intruder": r,
                              "note": self.note})
        if self.guard_mm > 0.0:
            bx_ = view.box(self.part)
            for r in others:
                g = _box_gap(bx_, view.box(r))
                if g < self.guard_mm - 1e-9:
                    yield Finding(
                        self.rule, self.guard_mm - g,
                        "%s is %.2f mm from %s; declared guard band %.2f mm (%.2f mm inside)"
                        % (r, g, self.part, self.guard_mm, self.guard_mm - g),
                        refs=(r, self.part),
                        fix={"action": "clear_guard", "ref": r, "crystal": self.part,
                             "guard_mm": self.guard_mm},
                        data={"gap_mm": round(g, 3), "guard_mm": self.guard_mm, "intruder": r,
                              "note": self.note})


@dataclass
class AnalogSeparation:
    """Every part in ``parts`` at least ``min_mm`` (courtyard gap) from every part in ``aggressors``."""
    parts: tuple
    aggressors: tuple
    min_mm: float
    note: str = ""
    rule = "layout.analog_separation"

    def declared_refs(self):
        return tuple(self.parts) + tuple(self.aggressors)

    def involves(self, ref):
        return ref in self.parts or ref in self.aggressors

    def findings(self, view, only=None):
        if only is not None and not self.involves(only):
            return
        for a in self.parts:
            ba = view.box(a)
            if ba is None:
                continue
            for g in self.aggressors:
                if only is not None and only not in (a, g):
                    continue
                bg = view.box(g)
                if bg is None:
                    continue
                d = _box_gap(ba, bg)
                if d < self.min_mm - 1e-9:
                    yield Finding(
                        self.rule, self.min_mm - d,
                        "%s is %.2f mm from aggressor %s; declared minimum %.2f mm (%.2f mm short)"
                        % (a, d, g, self.min_mm, self.min_mm - d),
                        refs=(a, g),
                        fix={"action": "separate", "refs": [a, g], "min_mm": self.min_mm},
                        data={"actual_mm": round(d, 3), "min_mm": self.min_mm,
                              "note": self.note})


@dataclass
class Envelope:
    """A 3D keep-out: ``polygon`` (board-relative mm) on ``side``, occupied from ``z_mm[0]`` up.

    A part placed on that side whose courtyard overlaps the polygon and whose height exceeds
    ``z_mm[0]`` is a violation; the excess is the overlap area (mm2), the message also gives the
    height over. ``z_mm[1]`` (the top of the envelope) is recorded for the reader: a part stands on
    the board, so only the bottom of the envelope decides. A part with no height data inside the
    polygon is reported as unchecked (a warning), never as passing.
    """
    name: str
    polygon: tuple
    z_mm: tuple = (0.0, 1e9)
    side: str = "both"
    exempt: tuple = ()
    note: str = ""
    rule = "layout.envelope"

    def declared_refs(self):
        return tuple(self.exempt)

    def involves(self, ref):
        return ref not in self.exempt

    def bbox(self):
        xs = [p[0] for p in self.polygon]
        ys = [p[1] for p in self.polygon]
        return geo.Box(min(xs), min(ys), max(xs), max(ys))

    def applies(self, side):
        return self.side == "both" or self.side == side

    def findings(self, view, only=None):
        bb = self.bbox()
        refs = [only] if only is not None else list(view.refs())
        for r in refs:
            if r in self.exempt:
                continue
            p = view.placement(r)
            if p is None or not self.applies(p.side):
                continue
            b = view.box(r)
            if not b.intersects(bb):
                continue
            area = _clip_area(self.polygon, b)
            if area <= AREA_TOL:
                continue
            h, src = view.height(r)
            if src == "unknown":
                if only is None:
                    yield Finding(
                        self.rule, 0.0,
                        "%s overlaps envelope %r by %.2f mm2 and has no height data; not checked"
                        % (r, self.name, area), refs=(r,), severity="warning",
                        fix={"action": "declare_height", "ref": r},
                        data={"overlap_mm2": round(area, 4), "envelope": self.name})
                continue
            if h <= self.z_mm[0] + 1e-9:
                continue
            yield Finding(
                self.rule, area,
                "%s (%.2f mm tall, %s) enters envelope %r on the %s side: %.2f mm2 under a volume "
                "that starts %.2f mm above the board (%.2f mm too tall)"
                % (r, h, src, self.name, p.side, area, self.z_mm[0], h - self.z_mm[0]),
                refs=(r,),
                fix={"action": "clear_envelope", "ref": r, "envelope": self.name,
                     "max_height_mm": self.z_mm[0]},
                data={"overlap_mm2": round(area, 4), "height_mm": round(h, 3),
                      "height_source": src, "z_mm": list(self.z_mm), "envelope": self.name,
                      "over_mm": round(h - self.z_mm[0], 3), "note": self.note})


@dataclass
class HeightLimit:
    """A region's ``max_height_mm``: no part taller than that may overlap the region on ``side``."""
    region: object
    rule = "layout.height_limit"

    def declared_refs(self):
        return ()

    def involves(self, ref):
        return True

    def findings(self, view, only=None):
        reg = self.region
        x0, y0, x1, y1 = reg.box(view.board)
        rbox = geo.Box(x0, y0, x1, y1)
        side = getattr(reg, "side", "both") or "both"
        limit = reg.max_height_mm
        refs = [only] if only is not None else list(view.refs())
        for r in refs:
            p = view.placement(r)
            if p is None or not (side == "both" or p.side == side):
                continue
            b = view.box(r)
            area = rbox.overlap(b)
            if area <= AREA_TOL:
                continue
            h, src = view.height(r)
            if src == "unknown":
                if only is None:
                    yield Finding(
                        self.rule, 0.0,
                        "%s overlaps region %r (height limit %.2f mm) and has no height data; not checked"
                        % (r, reg.name, limit), refs=(r,), severity="warning",
                        fix={"action": "declare_height", "ref": r},
                        data={"region": reg.name, "limit_mm": limit})
                continue
            if h <= limit + 1e-9:
                continue
            yield Finding(
                self.rule, area,
                "%s stands %.2f mm (%s) in region %r, limit %.2f mm (%.2f mm over, %.2f mm2 inside)"
                % (r, h, src, reg.name, limit, h - limit, area),
                refs=(r,),
                fix={"action": "lower_profile_or_relocate", "ref": r, "region": reg.name,
                     "limit_mm": limit},
                data={"height_mm": round(h, 3), "limit_mm": limit, "over_mm": round(h - limit, 3),
                      "overlap_mm2": round(area, 4), "region": reg.name, "height_source": src})


@dataclass
class MatchedGroup:
    """Parts placed alike.

    ``kind: row``: every part in ``refs`` on one side with one rotation, courtyard centres aligned
    across ``axis`` (x: a horizontal row, y: a vertical one, auto: the longer spread) within
    ``tolerance_mm``, and spaced at ``pitch_mm`` (or evenly, when no pitch is given).

    ``kind: mirror``: each pair in ``pairs`` mirrored about one axis. ``axis: vertical`` -- the two
    parts at one y, rotations mirrored (``b = 180 - a``), and every pair's midpoint at one x (at
    ``axis_mm`` when given); ``horizontal`` the same with x and y swapped (``b = -a``).
    """
    name: str
    kind: str = "row"
    refs: tuple = ()
    pairs: tuple = ()
    axis: str = "auto"
    pitch_mm: float = 0.0
    tolerance_mm: float = 0.1
    same_rotation: bool = True
    axis_mm: float = None
    note: str = ""
    rule = "layout.matched_group"

    def declared_refs(self):
        if self.kind == "mirror":
            return tuple(r for p in self.pairs for r in p)
        return tuple(self.refs)

    def involves(self, ref):
        return ref in self.declared_refs()

    def findings(self, view, only=None):
        if only is not None and not self.involves(only):
            return
        if self.kind == "mirror":
            yield from self._mirror(view)
        else:
            yield from self._row(view)

    def _f(self, excess, msg, refs, data):
        data = dict(data, group=self.name, note=self.note)
        return Finding(self.rule, excess, "matched group %r: %s" % (self.name, msg), refs=tuple(refs),
                       fix={"action": "align_group", "group": self.name, "refs": list(refs)},
                       data=data)

    def _row(self, view):
        pts = []
        for r in self.refs:
            p, b = view.placement(r), view.box(r)
            if p is None or b is None:
                continue
            pts.append((r, b.cx, b.cy, p.rotation % 360.0, p.side))
        if len(pts) < 2:
            return
        tol = self.tolerance_mm
        if self.same_rotation:
            rot0, side0 = pts[0][3], pts[0][4]
            bad = [r for r, _x, _y, rot, s in pts[1:] if abs(rot - rot0) > 1e-6 or s != side0]
            if bad:
                yield self._f(DISCRETE_EXCESS * len(bad),
                              "%s not at %s's rotation and side (%g deg, %s)"
                              % (", ".join(bad), pts[0][0], rot0, side0),
                              bad, {"rotation": rot0, "side": side0})
        axis = self.axis
        if axis == "auto":
            sx = max(q[1] for q in pts) - min(q[1] for q in pts)
            sy = max(q[2] for q in pts) - min(q[2] for q in pts)
            axis = "x" if sx >= sy else "y"
        along, across = (1, 2) if axis == "x" else (2, 1)
        acr = [q[across] for q in pts]
        spread = max(acr) - min(acr)
        if spread > tol + 1e-9:
            med = sorted(acr)[len(acr) // 2]
            worst = max(pts, key=lambda q: abs(q[across] - med))
            yield self._f(spread - tol,
                          "not aligned along %s: centres spread %.2f mm across the row, tolerance %.2f mm"
                          " (worst %s)" % (axis, spread, tol, worst[0]),
                          [worst[0]], {"misalign_mm": round(spread, 3), "axis": axis})
        order = sorted(pts, key=lambda q: q[along])
        gaps = [order[k + 1][along] - order[k][along] for k in range(len(order) - 1)]
        if self.pitch_mm:
            excess = sum(max(0.0, abs(g - self.pitch_mm) - tol) for g in gaps)
            if excess > 1e-9:
                yield self._f(excess,
                              "pitch %s mm, declared %.2f mm +/- %.2f"
                              % ("/".join("%.2f" % g for g in gaps), self.pitch_mm, tol),
                              [q[0] for q in order], {"pitch_mm": [round(g, 3) for g in gaps],
                                                      "declared_pitch_mm": self.pitch_mm})
        elif len(gaps) >= 2:
            sp = max(gaps) - min(gaps)
            if sp > tol + 1e-9:
                yield self._f(sp - tol,
                              "uneven pitch %s mm (spread %.2f mm, tolerance %.2f mm)"
                              % ("/".join("%.2f" % g for g in gaps), sp, tol),
                              [q[0] for q in order], {"pitch_mm": [round(g, 3) for g in gaps]})

    def _mirror(self, view):
        tol = self.tolerance_mm
        vertical = self.axis in ("vertical", "auto", "y")
        mids = []
        for a, b in self.pairs:
            pa, pb = view.placement(a), view.placement(b)
            if pa is None or pb is None:
                continue
            ba, bb = view.box(a), view.box(b)
            if pa.side != pb.side:
                yield self._f(DISCRETE_EXCESS, "%s and %s on different sides" % (a, b), [a, b],
                              {"sides": [pa.side, pb.side]})
            want = (180.0 - pa.rotation) % 360.0 if vertical else (-pa.rotation) % 360.0
            if abs(((pb.rotation % 360.0) - want + 180.0) % 360.0 - 180.0) > 1e-6:
                yield self._f(DISCRETE_EXCESS,
                              "%s at %g deg is not the mirror of %s at %g deg (want %g)"
                              % (b, pb.rotation, a, pa.rotation, want),
                              [b], {"rotation": pb.rotation, "want": want})
            off = abs(ba.cy - bb.cy) if vertical else abs(ba.cx - bb.cx)
            if off > tol + 1e-9:
                yield self._f(off - tol,
                              "%s and %s are %.2f mm apart %s, tolerance %.2f mm"
                              % (a, b, off, "in y" if vertical else "in x", tol),
                              [a, b], {"offset_mm": round(off, 3)})
            mids.append(((ba.cx + bb.cx) / 2.0 if vertical else (ba.cy + bb.cy) / 2.0, a, b))
        if not mids:
            return
        if self.axis_mm is not None:
            for m, a, b in mids:
                off = abs(m - self.axis_mm)
                if off > tol + 1e-9:
                    yield self._f(off - tol,
                                  "pair %s/%s is centred %.2f mm off the declared axis at %.2f mm"
                                  % (a, b, off, self.axis_mm), [a, b],
                                  {"axis_offset_mm": round(off, 3)})
        elif len(mids) >= 2:
            ms = [m for m, _a, _b in mids]
            sp = max(ms) - min(ms)
            if sp > tol + 1e-9:
                yield self._f(sp - tol,
                              "pairs do not share one mirror axis (midpoints spread %.2f mm, tolerance %.2f mm)"
                              % (sp, tol), [r for _m, a, b in mids for r in (a, b)],
                              {"axis_spread_mm": round(sp, 3)})


@dataclass
class Corridor:
    """Room for a bus, kept clear of parts: from ``a``'s ``a_side`` to ``b``'s ``b_side``, or ``box_mm``.

    Sides are in the board frame after placement (``top`` is the smaller y, the board's y runs down):
    the corridor runs between the midpoints of the two courtyard sides and is ``width_mm`` wide, or
    wide enough for ``tracks`` at ``pitch_mm`` spread over its ``layers``
    (``ceil(tracks / len(layers)) * pitch``). It is the axis-aligned box over the two midpoints grown
    by half the width; an L-shaped bus wants two corridors or a ``box_mm``. Any part other than
    ``a``, ``b`` and ``exempt`` whose courtyard overlaps the box on ``side`` is a violation; the excess
    is the overlap area (mm2). ``nets`` (globs) are the bus's own nets: the routability estimate counts
    their demand inside the corridor as carried by it.
    """
    name: str
    a: str = ""
    a_side: str = ""
    b: str = ""
    b_side: str = ""
    box_mm: tuple = None
    width_mm: float = 0.0
    tracks: int = 0
    pitch_mm: float = 0.0
    layers: tuple = ()
    nets: tuple = ()
    side: str = "both"
    exempt: tuple = ()
    note: str = ""
    rule = "layout.corridor"

    def declared_refs(self):
        return tuple(r for r in (self.a, self.b) if r)

    def involves(self, ref):
        return ref not in self.exempt and ref not in (self.a, self.b)

    def width(self, pitch: float = 0.0) -> float:
        if self.width_mm:
            return float(self.width_mm)
        p = self.pitch_mm or pitch or CORRIDOR_PITCH_MM
        return math.ceil(self.tracks / max(1, len(self.layers))) * p

    @staticmethod
    def _side_point(b, side):
        cx, cy = 0.5 * (b.x0 + b.x1), 0.5 * (b.y0 + b.y1)
        return {"left": (b.x0, cy), "right": (b.x1, cy),
                "top": (cx, b.y0), "bottom": (cx, b.y1)}[side]

    def box(self, view):
        """The corridor as a :class:`~bdgen.layout.geometry.Box` for the current placement, or None."""
        if self.box_mm:
            return geo.Box(*self.box_mm)
        ba, bb = view.box(self.a), view.box(self.b)
        if ba is None or bb is None:
            return None
        (ax, ay), (bx, by) = self._side_point(ba, self.a_side), self._side_point(bb, self.b_side)
        h = 0.5 * self.width()
        horiz = {self.a_side, self.b_side} <= {"left", "right"}
        vert = {self.a_side, self.b_side} <= {"top", "bottom"}
        gx = 0.0 if horiz else h
        gy = 0.0 if vert else h
        return geo.Box(min(ax, bx) - gx, min(ay, by) - gy, max(ax, bx) + gx, max(ay, by) + gy)

    def axis(self, view) -> str:
        """``h`` when the bus runs along x, ``v`` along y."""
        b = self.box(view)
        if b is None:
            return "h"
        if not self.box_mm and {self.a_side, self.b_side} <= {"left", "right"}:
            return "h"
        if not self.box_mm and {self.a_side, self.b_side} <= {"top", "bottom"}:
            return "v"
        return "h" if (b.x1 - b.x0) >= (b.y1 - b.y0) else "v"

    def applies(self, side):
        return self.side == "both" or self.side == side

    def findings(self, view, only=None):
        if only is not None and not self.involves(only):
            return
        cb = self.box(view)
        if cb is None or cb.x1 - cb.x0 <= 0 or cb.y1 - cb.y0 <= 0:
            return
        refs = [only] if only is not None else list(view.refs())
        for r in refs:
            if not self.involves(r):
                continue
            p = view.placement(r)
            if p is None or not self.applies(p.side):
                continue
            b = view.box(r)
            if b is None or not b.intersects(cb):
                continue
            area = (min(b.x1, cb.x1) - max(b.x0, cb.x0)) * (min(b.y1, cb.y1) - max(b.y0, cb.y0))
            if area <= AREA_TOL:
                continue
            yield Finding(
                self.rule, area,
                "%s sits in corridor %r (%.2f mm2 of a %.1f x %.1f mm band kept clear for a bus)"
                % (r, self.name, area, cb.x1 - cb.x0, cb.y1 - cb.y0),
                refs=(r,),
                fix={"action": "clear_corridor", "ref": r, "corridor": self.name,
                     "box_mm": [round(v, 3) for v in (cb.x0, cb.y0, cb.x1, cb.y1)]},
                data={"overlap_mm2": round(area, 4), "corridor": self.name,
                      "box_mm": [round(v, 3) for v in (cb.x0, cb.y0, cb.x1, cb.y1)],
                      "note": self.note})


@dataclass
class Finding:
    """One contract measurement over its bound. ``excess`` is what the cost sums (mm or mm2)."""
    rule: str
    excess: float
    message: str
    refs: tuple = ()
    nets: tuple = ()
    fix: dict = field(default_factory=dict)
    data: dict = field(default_factory=dict)
    severity: str = "error"


#: kind name in ``critical:`` -> class
CRITICAL_KINDS = {"decoupling": Decoupling, "esd": EsdFirst, "crystal": Crystal,
                  "analog": AnalogSeparation}


# --------------------------------------------------------------------------
# Views: the same measurement on a Layout or on the placer's arrays
# --------------------------------------------------------------------------

class _View:
    """What a contract may ask about a placement. Subclasses provide :meth:`placement`."""

    def __init__(self, ctx):
        self.ctx = ctx
        self.design = ctx.design
        self.board = ctx.board
        cache = getattr(ctx, "_contract_nets", None)
        if cache is None or cache[0] is not ctx.design:
            by_ref, by_net = {}, {}
            for name, net in ctx.design.nets.items():
                for c in net.connections:
                    by_ref.setdefault(c.ref, {}).setdefault(name, []).append(c.pin)
                    by_net.setdefault(name, {}).setdefault(c.ref, []).append(c.pin)
            cache = (ctx.design, by_ref, by_net)
            try:
                ctx._contract_nets = cache
            except AttributeError:
                pass
        self._by_ref, self._by_net = cache[1], cache[2]

    def placement(self, ref):
        raise NotImplementedError

    def refs(self):
        raise NotImplementedError

    def box(self, ref):
        p = self.placement(ref)
        if p is None or ref not in self.ctx.keepout:
            return None
        return self.ctx.keepout_box(p)

    def nets_of(self, ref):
        return self._by_ref.get(ref, {})

    def net_members(self, net):
        return sorted(self._by_net.get(net, {}).items())

    def pad_boxes(self, ref, pins):
        """``(pin, x, y, box)`` per pad: centre and the axis-aligned box of the pad as placed (its own rotation and
        the part's; a pad at an odd angle gets the box around it)."""
        p = self.placement(ref)
        if p is None:
            return []
        table = self.ctx.pads.get(ref, {})
        out = []
        for pin in pins:
            pad = table.get(pin)
            if pad is None:
                continue
            x, y = geo.transform(pad.x, pad.y, p.x, p.y, p.rotation, p.flipped)
            a = math.radians((p.rotation or 0.0) + (getattr(pad, "rotation", 0.0) or 0.0))
            hw, hh = pad.w / 2.0, pad.h / 2.0
            ex = abs(hw * math.cos(a)) + abs(hh * math.sin(a))
            ey = abs(hw * math.sin(a)) + abs(hh * math.cos(a))
            out.append((pin, x, y, geo.Box(x - ex, y - ey, x + ex, y + ey)))
        return out

    def pads(self, ref, pins):
        p = self.placement(ref)
        if p is None:
            return []
        table = self.ctx.pads.get(ref, {})
        out = []
        for pin in pins:
            pad = table.get(pin)
            if pad is None:
                continue
            x, y = geo.transform(pad.x, pad.y, p.x, p.y, p.rotation, p.flipped)
            out.append((pin, x, y))
        return out

    def height(self, ref):
        return self.ctx.height.get(ref, (0.0, "unknown"))


class LayoutView(_View):
    """A :class:`~bdgen.layout.model.Layout`, with optional per-ref placement overrides."""

    def __init__(self, ctx, layout, override=None):
        super().__init__(ctx)
        self.layout = layout
        self.override = override or {}

    def placement(self, ref):
        if ref in self.override:
            return self.override[ref]
        return self.layout.placements.get(ref)

    def refs(self):
        return list(self.layout.placements)


class StateView(_View):
    """A :class:`~bdgen.layout.cost.PlacementState`, read live from its arrays."""

    def __init__(self, st):
        super().__init__(st.ctx)
        self.st = st

    def placement(self, ref):
        st = self.st
        i = st.idx.get(ref)
        if i is None:
            return None
        return Placement(ref=ref, x=float(st.x[i]), y=float(st.y[i]),
                         rotation=ROTATIONS[int(st.rot[i]) % 4],
                         side=BOTTOM if st.side[i] else TOP, locked=bool(st.locked[i]))

    def refs(self):
        return list(self.st.refs)


# --------------------------------------------------------------------------
# Collecting contracts, and the cost term
# --------------------------------------------------------------------------

def items(cons) -> list:
    """Every contract a constraints object declares, height limits included."""
    if cons is None:
        return []
    out = list(getattr(cons, "clusters", ()) or ())
    out += list(getattr(cons, "critical", ()) or ())
    out += list(getattr(cons, "envelopes", ()) or ())
    out += list(getattr(cons, "matched_groups", ()) or ())
    out += list(getattr(cons, "corridors", ()) or ())
    for reg in getattr(cons, "regions", ()) or ():
        if getattr(reg, "max_height_mm", None) is not None:
            out.append(HeightLimit(reg))
    return out


def items_for_rule(cons, rule_id: str) -> list:
    return [c for c in items(cons) if c.rule == rule_id]


def findings(view, cons, only=None) -> list:
    out = []
    for c in items(cons):
        out.extend(c.findings(view, only=only))
    return out


def total_excess(view, cons, only=None) -> float:
    return sum(f.excess for f in findings(view, cons, only=only) if f.severity == "error")


def declared_refs(cons) -> set:
    """Parts named by a contract (exempt lists excepted): the repair's candidates."""
    out = set()
    for c in items(cons):
        if isinstance(c, (Envelope, HeightLimit, Corridor)):
            continue
        out.update(c.declared_refs())
    return out


def part_excess(ctx, layout, cons, ref, override=None) -> float:
    """Contract excess involving ``ref``, measured on a layout (the rules' measure)."""
    if not items(cons):
        return 0.0
    return total_excess(LayoutView(ctx, layout, override), cons, only=ref)


def cost(st, grad: bool = False):
    """The contract term for the placer and the legaliser: summed excess, one-sided.

    Reads ``st.ctx.constraints`` (set by the pipeline). Zero, with a zero gradient, when nothing is
    declared or every contract is met. The gradient is a central difference on each free part named
    by a finding over its bound -- a handful of parts, each scored only on the contracts it is in --
    because the measurements (pad to pad, polygon area, path crossings) have no closed-form gradient
    worth the risk of disagreeing with the rule.
    """
    import numpy as np
    cons = getattr(st.ctx, "constraints", None)
    cs = items(cons)
    if not cs:
        return (0.0, np.zeros(st.n), np.zeros(st.n)) if grad else 0.0
    view = StateView(st)
    found = [f for c in cs for f in c.findings(view) if f.severity == "error"]
    total = float(sum(f.excess for f in found))
    if not grad:
        return total
    gx = np.zeros(st.n)
    gy = np.zeros(st.n)
    movers = {r for f in found if f.excess > 0.0 for r in f.refs}
    h = FD_STEP
    for ref in sorted(movers):
        i = st.idx.get(ref)
        if i is None or st.locked[i]:
            continue
        for arr, g in ((st.x, gx), (st.y, gy)):
            keep = arr[i]
            arr[i] = keep + h
            up = sum(f.excess for c in cs for f in c.findings(view, only=ref) if f.severity == "error")
            arr[i] = keep - h
            dn = sum(f.excess for c in cs for f in c.findings(view, only=ref) if f.severity == "error")
            arr[i] = keep
            g[i] = (up - dn) / (2.0 * h)
    return total, gx, gy


# --------------------------------------------------------------------------
# Handing contracts to the placer
# --------------------------------------------------------------------------

def envelope_keepouts(ctx, cons) -> list:
    """Envelopes as :class:`bdgen.layout.mechanical.Keepout` boxes for the legaliser's containment.

    Each envelope becomes one keepout on its polygon's bounding box, applying only to parts whose
    height enters it (unknown heights included: kept out rather than guessed in). The bounding box
    over-estimates a non-rectangular polygon, the same deliberate choice the mechanical module makes
    for circles: the legaliser errs outwards, the rule measures the polygon exactly.
    """
    from bdgen.layout import mechanical as mech
    out = []
    for env in getattr(cons, "envelopes", ()) or ():
        tall = tuple(r for r in ctx.refs if r not in env.exempt
                     and (ctx.height.get(r, (0.0, "unknown"))[1] == "unknown"
                          or ctx.height[r][0] > env.z_mm[0] + 1e-9))
        if not tall:
            continue
        out.append(mech.Keepout(name="envelope:%s" % env.name, box=env.bbox(),
                                layers={"both": mech.LAYER_BOTH, "top": mech.LAYER_TOP,
                                        "bottom": mech.LAYER_BOTTOM}[env.side],
                                only=tall, note="3D envelope from z=%.2f mm" % env.z_mm[0]))
    return out


def corridor_keepouts(ctx, cons, layout) -> list:
    """Corridors as :class:`bdgen.layout.mechanical.Keepout` boxes, at the parts' current positions.

    For the legaliser, whose containment step pushes every part out of a keepout: called once the
    global placement has settled where the corridor's two parts are (they are usually large and move
    little in legalisation). The two end parts and ``exempt`` are allowed in.
    """
    from bdgen.layout import mechanical as mech
    out = []
    view = LayoutView(ctx, layout)
    for cor in getattr(cons, "corridors", ()) or ():
        b = cor.box(view)
        if b is None or b.x1 - b.x0 <= 0 or b.y1 - b.y0 <= 0:
            continue
        out.append(mech.Keepout(name="corridor:%s" % cor.name, box=b,
                                layers={"both": mech.LAYER_BOTH, "top": mech.LAYER_TOP,
                                        "bottom": mech.LAYER_BOTTOM}[cor.side],
                                exempt=tuple(r for r in (cor.a, cor.b) if r) + tuple(cor.exempt),
                                note="bus corridor"))
    return out


def region_boxes(ctx, cons) -> dict:
    """``{ref: (x0, y0, x1, y1)}`` for parts of unpacked regions (members and cluster parts)."""
    out = {}
    if cons is None:
        return out
    for reg in getattr(cons, "regions", ()) or ():
        if getattr(reg, "pack", True):
            continue
        box = reg.box(ctx.board)
        for r in cons.region_members(reg):
            if r in ctx.keepout:
                out[r] = tuple(box)
    return out


def attach(ctx, cons) -> dict:
    """Put the contracts where the placer and legaliser read them. Returns what was attached.

    Envelope keepouts are appended to ``ctx.keepouts`` (after :func:`bdgen.layout.mechanical.attach`,
    which replaces it), and unpacked-region parts are added to ``ctx.block_regions`` so the existing
    region term and the legaliser's free-space search hold them; a declared region overrides the
    floorplan's for the same part. Call after the floorplan is attached.
    """
    info = {"envelope_keepouts": 0, "region_parts": 0}
    if cons is None:
        return info
    env = envelope_keepouts(ctx, cons)
    if env:
        ctx.keepouts = tuple(getattr(ctx, "keepouts", ()) or ()) + tuple(env)
        info["envelope_keepouts"] = len(env)
    boxes = region_boxes(ctx, cons)
    if boxes:
        merged = dict(getattr(ctx, "block_regions", None) or {})
        merged.update(boxes)
        ctx.block_regions = merged
        info["region_parts"] = len(boxes)
    info["contracts"] = len(items(cons))
    return info


# --------------------------------------------------------------------------
# Geometry helpers
# --------------------------------------------------------------------------

def _is_ground(view, net) -> bool:
    from bdgen.layout.model import _looks_like_ground
    return _looks_like_ground(net)


def _is_power(view, net) -> bool:
    n = view.design.nets.get(net)
    return bool(n is not None and (n.is_power or n.net_class == "power"))


def _closest(pa, pb):
    """``(distance, (pin, x, y), (pin, x, y))`` of the closest pad pair, or None."""
    best = None
    for a in pa:
        for b in pb:
            d = math.hypot(a[1] - b[1], a[2] - b[2])
            if best is None or d < best[0]:
                best = (d, a, b)
    return best


def _closest_edge(pa, pb):
    """``(gap, (pin, x, y), (pin, x, y))`` of the pad pair with the smallest edge-to-edge gap, or None."""
    best = None
    for a in pa:
        for b in pb:
            d = _box_gap(a[3], b[3])
            if best is None or d < best[0]:
                best = (d, a[:3], b[:3])
    return best


def _box_gap(a, b) -> float:
    """Edge-to-edge distance between two boxes; 0 when they touch or overlap (``layout.proximity``'s)."""
    dx = max(a.x0 - b.x1, b.x0 - a.x1, 0.0)
    dy = max(a.y0 - b.y1, b.y0 - a.y1, 0.0)
    return math.hypot(dx, dy)


def _segment_in_box(ax, ay, bx, by, box) -> float:
    """Length of segment a-b inside ``box`` (Liang-Barsky)."""
    dx, dy = bx - ax, by - ay
    t0, t1 = 0.0, 1.0
    for p, q in ((-dx, ax - box.x0), (dx, box.x1 - ax), (-dy, ay - box.y0), (dy, box.y1 - ay)):
        if abs(p) < 1e-12:
            if q < 0.0:
                return 0.0
            continue
        t = q / p
        if p < 0.0:
            t0 = max(t0, t)
        else:
            t1 = min(t1, t)
        if t0 > t1:
            return 0.0
    return (t1 - t0) * math.hypot(dx, dy)


def _clip_area(poly, box) -> float:
    """Area of ``poly`` (any simple polygon) inside an axis-aligned ``box`` (Sutherland-Hodgman)."""
    pts = [(float(x), float(y)) for x, y in poly]

    def clip(pts, inside, cut):
        out = []
        n = len(pts)
        for k in range(n):
            cur, prev = pts[k], pts[k - 1]
            ci, pi = inside(cur), inside(prev)
            if ci:
                if not pi:
                    out.append(cut(prev, cur))
                out.append(cur)
            elif pi:
                out.append(cut(prev, cur))
        return out

    def cut_x(x):
        def f(p, q):
            t = (x - p[0]) / (q[0] - p[0])
            return (x, p[1] + t * (q[1] - p[1]))
        return f

    def cut_y(y):
        def f(p, q):
            t = (y - p[1]) / (q[1] - p[1])
            return (p[0] + t * (q[0] - p[0]), y)
        return f

    for inside, cut in ((lambda p: p[0] >= box.x0, cut_x(box.x0)),
                        (lambda p: p[0] <= box.x1, cut_x(box.x1)),
                        (lambda p: p[1] >= box.y0, cut_y(box.y0)),
                        (lambda p: p[1] <= box.y1, cut_y(box.y1))):
        if not pts:
            return 0.0
        pts = clip(pts, inside, cut)
    if len(pts) < 3:
        return 0.0
    a = 0.0
    for k in range(len(pts)):
        x0, y0 = pts[k - 1]
        x1, y1 = pts[k]
        a += x0 * y1 - x1 * y0
    return abs(a) / 2.0
