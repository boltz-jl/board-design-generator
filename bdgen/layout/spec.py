"""Read layout requirements from YAML.

Requirements are **data**, and until now they were code: a Python module calling
dataclass constructors.  That works and is expressive, but it is the wrong shape
for the job.  A requirement expressed in Python cannot be diffed usefully, cannot
be validated against a schema, cannot be reviewed by anyone unwilling to edit the
framework, and cannot be written by a tool.  A mechanical engineer who knows the
connectors sit on the left edge should be able to say so without opening a
``.py``.

So the same declaration now lives in a ``.yaml`` read at the start of the flow.
``pyyaml`` is already this project's only declared dependency, so nothing is
added for it.

What this module refuses to do is guess.  Every key is validated, unknown keys
are errors rather than silently ignored, and a reference designator that is not
in the design is reported.  A requirements file that quietly does nothing because
of a typo is worse than no file: the placer then optimises an objective the
author believes has a constraint in it.

Schema, with every field optional unless marked:

.. code-block:: yaml

    board:
      outline_mm: [113, 108]      # width, height
      margin_mm: 2.0

    edge_groups:                  # name -> spec
      rf_ports:
        edge: left                # required: left|right|top|bottom
        refs: [J2, J3]            # in the order they sit along the edge
        match: [sma]              # substring fallback, instead of/as well as refs
        pitch_mm: 15.0            # centre-to-centre; overrides spacing_mm
        spacing_mm: 1.0           # courtyard-to-courtyard gap
        rotation: 0               # degrees, applied to every member
        flush: true               # origin on the outline (end-launch parts)
        order: given              # given|ref
        inset: 0.02               # fraction of the edge left clear at each end
        note: free text

    opposite:                     # groups that must end up on opposite edges
      - [rf_ports, bulk_io]

    regions:                      # name -> interior rectangle, board fractions
      mezzanine:
        refs: [J10, J11]
        box: [0.68, 0.04, 0.74, 0.96]     # x0 y0 x1 y1
        rotation: 0
        pack: true                # default: members packed and locked (mechanics);
                                  # false: a functional region, members stay free inside
        max_height_mm: 3.0        # optional: no taller part may overlap it (layout.height_limit)
        side: both                # side the height limit applies to: top|bottom|both
        note: free text

    clusters:                     # parts kept together (layout.cluster)
      sensor_front_end:
        refs: [U3, R7, C9]
        max_size_mm: [15, 10]     # bounding size, either orientation; one number = square
        region: front_end_area    # optional: a region they must also sit in (layout.region)
        note: free text

    critical:                     # typed proximity rules
      - {kind: decoupling, cap: C4, part: U2, pin: "7", max_mm: 2.0, same_side: true}
      - {kind: esd, part: D1, connector: J1, max_mm: 3.0, nets: [USB_DP, USB_DM]}
      - {kind: crystal, part: Y1, device: U2, max_mm: 4.0, guard_mm: 0.5}
      - {kind: analog, parts: [U3], aggressors: [L1, U5], min_mm: 8.0}

    block_rules:                  # one line per circuit block; expands into critical and anchor
      - {type: buck, ic: U3, in_caps: [C10], inductor: L2, fb: [R5, R6]}   # entries with numbered
      - {type: decoupling, cap: C4, part: U2, pin: "7", value: 100n}       # limits (bdgen.layout.block_rules)

    envelopes:                    # 3D keep-outs, board-relative mm (layout.envelope)
      module_overhang:
        polygon_mm: [[10, 10], [40, 10], [40, 30], [10, 30]]   # or box_mm: [x0, y0, x1, y1]
        side: top                 # top|bottom|both
        z_mm: [3.0, 12.0]         # occupied from 3 mm above the board surface
        exempt: [J5]              # parts allowed inside (the module's own connector)
        note: free text

    matched_groups:               # parts placed alike (layout.matched_group)
      status_leds:
        kind: row                 # row: one rotation and side, aligned, at pitch
        refs: [D2, D3, D4, D5]
        axis: x                   # x|y|auto
        pitch_mm: 2.54            # optional; without it the pitch must be even
        tolerance_mm: 0.1
      input_pair:
        kind: mirror              # mirror pairs about one axis
        pairs: [[R1, R2], [C1, C2]]
        axis: vertical            # vertical|horizontal
        axis_mm: 30.0             # optional: where the axis is (board-relative mm)
        tolerance_mm: 0.1

    corridors:                    # room kept clear of parts for a bus (layout.corridor)
      fabric_bus:
        from: [U1, right]         # part and courtyard side: left|right|top|bottom
        to: [U2, left]            # (or box_mm: [x0, y0, x1, y1], board-relative mm)
        tracks: 32                # or width_mm: 4.0
        layers: [In1.Cu, In2.Cu]  # layers the bus runs on: width = ceil(tracks/layers) x pitch
        pitch_mm: 0.2             # optional; default 0.2
        nets: ["LVDS_*"]          # optional: the bus's own nets (globs)
        side: both                # parts on top|bottom|both sides kept out
        exempt: [R10]             # parts allowed inside
        note: free text

    anchor:                       # a must sit within max_mm of b
      - [U4, J2, 8.0]
      - {a: Y1, b: U5, max_mm: 10.0, note: jitter path}

    matched:                      # pairs whose separations must be equal
      - pairs: [[U4, J2], [U4, J3]]
        tolerance_mm: 1.0
        note: free text

    domain_separation:            # keep two functional domains apart
      - [analog, power, 15.0]

    net_weights:                  # what a millimetre costs on a net or class
      RF_DAC_OUT0: 60
      lvds: 4

    routing:                      # read by the route stage (pipeline.route_stage)
      pairs:                      # pairs the netlist does not tag (Net.diff_pair)
        - [USB_DP, USB_DM]        # [p_net, n_net]
      pair_skew_mm:               # intra-pair tolerance: pair name, class or default
        default: 0.10
        lvds: 0.15
      pair_gap_mm:                # edge-to-edge pair gap, same keys
        lvds: 0.13
      delay_ps_per_mm: 6.9        # optional: class skew_ps budget -> mm
      length_groups:              # name -> nets whose lengths must match
        bus_a:
          nets: [CLK_P, D0, D1]   # a pair half brings its pair, as one member
          match: ["DQ*"]          # globs over net names, as well as / instead of nets
          tolerance_mm: 0.5       # required: longest minus shortest, after tuning
          pair_skew_mm: 0.05      # optional override for the pairs in this group
          note: free text
      stitching:                  # optional: rule route.stitch-pitch (bdgen/route_rules.py)
        nets: ["GND*"]            # globs of the stitched nets (default GND*)
        max_freq_ghz: 5.0         # highest frequency of concern: pitch under lambda/20
        er_eff: 4.0               # effective dielectric constant (default 4.0)

    routability:                  # optional: rule layout.routability, bdgen routability
      congestion_ratio: 1.0       # warn on a region whose demand/supply peaks above this
      via_ratio: 1.0              # warn on a region needing more vias than this x its sites
      bga: true                   # warn on a ball-grid side that cannot escape
      min_cells: 1                # smallest region reported, cells
      min_overflow_mm: 5.0        # smallest congestion overflow reported, mm of track
      min_via_excess: 2.0         # smallest via excess reported
      cell_mm: 2.5                # map cell
      resolution_mm: 0.05         # raster under it
      p_layer_change: 0.5         # chance an SMD end of a longer connection takes a via
      short_mm: 2.0               # connections up to this long take no via
      placement_weight: 0         # > 0: the overflow is a placement objective (pipeline.run)
      escape_radius_mm: 1.5       # layout.escape_budget: via sites within this of an IC
      escape_min_pins: 8          # ... for ICs with at least this many signal pins
      escape_per_pin: 1.0         # ... sites needed per signal pin
      rules:                      # track and via geometry the estimate uses
        trace_mm: 0.10
        clearance_mm: 0.09
        via_pad_mm: 0.42
        via_drill_mm: 0.20
        hole_clearance_mm: 0.20
        hole_to_hole_mm: 0.50
        via_in_pad: false
"""
from __future__ import annotations

import io
import os

from bdgen.layout.constraints import (Between, DomainSeparation, EDGES,
                                      EdgeGroup, LayoutConstraints,
                                      LengthGroup, MatchedDistance, Proximity,
                                      Region, RoutingRules)
from bdgen.layout.contracts import (CORRIDOR_SIDES, AnalogSeparation,
                                    Cluster, Corridor, Crystal, Decoupling,
                                    Envelope, EsdFirst, MatchedGroup)


class SpecError(ValueError):
    """A requirements file that cannot be trusted to mean what it says."""


def _require_mapping(value, where: str) -> dict:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise SpecError("%s must be a mapping, got %s"
                        % (where, type(value).__name__))
    return value


def _check_keys(got, allowed, where: str) -> None:
    unknown = sorted(set(got) - set(allowed))
    if unknown:
        raise SpecError("%s: unknown key(s) %s; allowed are %s"
                        % (where, ", ".join(unknown), ", ".join(sorted(allowed))))


def _as_tuple(value, where: str) -> tuple:
    if value is None:
        return ()
    if isinstance(value, str):
        raise SpecError("%s must be a list, not a single string (%r)"
                        % (where, value))
    try:
        return tuple(str(v) for v in value)
    except TypeError:
        raise SpecError("%s must be a list of names" % where)


def _note(spec, key: str = "note") -> str:
    """Notes come from YAML block scalars, which keep a trailing newline.

    Stripped here so a note reads the same whether it was written inline or as
    a folded block -- otherwise the two forms compare unequal for no reason a
    reader would recognise.
    """
    return " ".join(str(spec.get(key, "")).split())


def _as_float(value, where: str) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        raise SpecError("%s must be a number, got %r" % (where, value))


# --------------------------------------------------------------------------
# Sections
# --------------------------------------------------------------------------

_EDGE_KEYS = ("edge", "refs", "match", "pitch_mm", "spacing_mm", "rotation",
              "flush", "order", "inset", "note")


def _edge_groups(doc) -> list:
    out = []
    section = _require_mapping(doc.get("edge_groups"), "edge_groups")
    for name, spec in section.items():
        where = "edge_groups.%s" % name
        spec = _require_mapping(spec, where)
        _check_keys(spec, _EDGE_KEYS, where)
        edge = str(spec.get("edge", "")).lower()
        if edge not in EDGES:
            raise SpecError("%s.edge must be one of %s, got %r"
                            % (where, ", ".join(EDGES), spec.get("edge")))
        refs = _as_tuple(spec.get("refs"), where + ".refs")
        match = _as_tuple(spec.get("match"), where + ".match")
        if not refs and not match:
            raise SpecError("%s names neither refs nor match, so it selects "
                            "nothing" % where)
        order = str(spec.get("order", "given"))
        if order not in ("given", "ref"):
            raise SpecError("%s.order must be given or ref, got %r"
                            % (where, order))
        out.append(EdgeGroup(
            name=str(name), edge=edge, refs=refs, match=match,
            pitch_mm=_as_float(spec.get("pitch_mm", 0.0), where + ".pitch_mm"),
            spacing_mm=_as_float(spec.get("spacing_mm", 1.0),
                                 where + ".spacing_mm"),
            rotation=_as_float(spec.get("rotation", 0.0), where + ".rotation"),
            flush=bool(spec.get("flush", False)),
            order=order,
            inset=_as_float(spec.get("inset", 0.02), where + ".inset"),
            note=_note(spec),
        ))
    return out


def _regions(doc) -> list:
    out = []
    section = _require_mapping(doc.get("regions"), "regions")
    for name, spec in section.items():
        where = "regions.%s" % name
        spec = _require_mapping(spec, where)
        _check_keys(spec, ("refs", "box", "rotation", "note", "pack",
                           "max_height_mm", "side"), where)
        box = spec.get("box")
        if not isinstance(box, (list, tuple)) or len(box) != 4:
            raise SpecError("%s.box must be [x0, y0, x1, y1] in board "
                            "fractions, got %r" % (where, box))
        vals = [_as_float(v, where + ".box") for v in box]
        if not all(0.0 <= v <= 1.0 for v in vals):
            raise SpecError("%s.box values are board *fractions* and must be "
                            "between 0 and 1, got %r" % (where, vals))
        if vals[0] >= vals[2] or vals[1] >= vals[3]:
            raise SpecError("%s.box is empty or inverted: %r" % (where, vals))
        side = str(spec.get("side", "both")).lower()
        if side not in ("top", "bottom", "both"):
            raise SpecError("%s.side must be top, bottom or both, got %r"
                            % (where, spec.get("side")))
        mh = spec.get("max_height_mm")
        if mh is not None:
            mh = _as_float(mh, where + ".max_height_mm")
            if mh < 0:
                raise SpecError("%s.max_height_mm must not be negative" % where)
        out.append(Region(
            name=str(name),
            refs=_as_tuple(spec.get("refs"), where + ".refs"),
            x0=vals[0], y0=vals[1], x1=vals[2], y1=vals[3],
            rotation=_as_float(spec.get("rotation", 0.0), where + ".rotation"),
            note=_note(spec),
            pack=bool(spec.get("pack", True)),
            max_height_mm=mh, side=side,
        ))
    return out


def _anchor(doc) -> list:
    """``anchor`` entries become :class:`Proximity` constraints.

    Named ``anchor`` in the file rather than ``proximity`` because that is what
    it is for -- pinning a major device beside the connector it serves -- and a
    requirements file should read as intent.
    """
    out = []
    items = doc.get("anchor") or doc.get("proximity") or []
    if not isinstance(items, list):
        raise SpecError("anchor must be a list")
    for i, item in enumerate(items):
        where = "anchor[%d]" % i
        if isinstance(item, (list, tuple)):
            if len(item) != 3:
                raise SpecError("%s as a list must be [a, b, max_mm], got %r"
                                % (where, item))
            out.append(Proximity(str(item[0]), str(item[1]),
                                 _as_float(item[2], where)))
            continue
        item = _require_mapping(item, where)
        _check_keys(item, ("a", "b", "max_mm", "note"), where)
        for key in ("a", "b", "max_mm"):
            if key not in item:
                raise SpecError("%s is missing %r" % (where, key))
        out.append(Proximity(str(item["a"]), str(item["b"]),
                             _as_float(item["max_mm"], where + ".max_mm"),
                             note=_note(item)))
    return out


def _between(doc) -> list:
    out = []
    items = doc.get("between") or []
    if not isinstance(items, list):
        raise SpecError("between must be a list")
    for i, item in enumerate(items):
        where = "between[%d]" % i
        item = _require_mapping(item, where)
        _check_keys(item, ("ref", "a", "b", "max_mm", "bias", "fraction",
                           "note"), where)
        for key in ("ref", "a", "b"):
            if key not in item:
                raise SpecError("%s is missing %r" % (where, key))
        bias = _as_float(item.get("bias", 0.5), where + ".bias")
        if not 0.0 <= bias <= 1.0:
            raise SpecError("%s.bias is a fraction along the segment and must "
                            "be between 0 and 1, got %r" % (where, bias))
        fraction = None
        if "fraction" in item:
            fr = item["fraction"]
            if not isinstance(fr, (list, tuple)) or len(fr) != 2:
                raise SpecError("%s.fraction must be [lo, hi], fractions of the "
                                "path from a to b, got %r" % (where, fr))
            lo, hi = (_as_float(v, where + ".fraction") for v in fr)
            if not (0.0 <= lo <= hi <= 1.0):
                raise SpecError("%s.fraction must satisfy 0 <= lo <= hi <= 1, "
                                "got %r" % (where, fr))
            fraction = (lo, hi)
        out.append(Between(
            ref=str(item["ref"]), a=str(item["a"]), b=str(item["b"]),
            max_mm=_as_float(item.get("max_mm", 5.0), where + ".max_mm"),
            bias=bias, note=_note(item), fraction=fraction))
    return out


def _matched(doc) -> list:
    out = []
    items = doc.get("matched") or []
    if not isinstance(items, list):
        raise SpecError("matched must be a list")
    for i, item in enumerate(items):
        where = "matched[%d]" % i
        item = _require_mapping(item, where)
        _check_keys(item, ("pairs", "tolerance_mm", "note"), where)
        pairs = item.get("pairs")
        if not isinstance(pairs, list) or len(pairs) < 2:
            raise SpecError("%s.pairs needs at least two [a, b] pairs -- a set "
                            "of one has nothing to match against, got %r"
                            % (where, pairs))
        got = []
        for p in pairs:
            if not isinstance(p, (list, tuple)) or len(p) != 2:
                raise SpecError("%s.pairs entries must be [a, b], got %r"
                                % (where, p))
            got.append((str(p[0]), str(p[1])))
        out.append(MatchedDistance(
            pairs=tuple(got),
            tolerance_mm=_as_float(item.get("tolerance_mm", 1.0),
                                   where + ".tolerance_mm"),
            note=_note(item),
        ))
    return out


def _domain_separation(doc) -> list:
    out = []
    items = doc.get("domain_separation") or []
    if not isinstance(items, list):
        raise SpecError("domain_separation must be a list")
    for i, item in enumerate(items):
        where = "domain_separation[%d]" % i
        if isinstance(item, (list, tuple)):
            if len(item) != 3:
                raise SpecError("%s as a list must be [a, b, min_mm], got %r"
                                % (where, item))
            out.append(DomainSeparation(str(item[0]), str(item[1]),
                                        _as_float(item[2], where)))
            continue
        item = _require_mapping(item, where)
        _check_keys(item, ("a", "b", "min_mm", "note"), where)
        out.append(DomainSeparation(
            str(item.get("a", "")), str(item.get("b", "")),
            _as_float(item.get("min_mm", 0.0), where + ".min_mm"),
            note=_note(item)))
    return out


def _positive(value, where: str, zero_ok: bool = False) -> float:
    x = _as_float(value, where)
    if x < 0 or (x == 0 and not zero_ok):
        raise SpecError("%s must be %s, got %r"
                        % (where, "zero or more" if zero_ok else "positive", value))
    return x


def _clusters(doc, region_names) -> list:
    out = []
    section = _require_mapping(doc.get("clusters"), "clusters")
    for name, spec in section.items():
        where = "clusters.%s" % name
        spec = _require_mapping(spec, where)
        _check_keys(spec, ("refs", "max_size_mm", "region", "note"), where)
        refs = _as_tuple(spec.get("refs"), where + ".refs")
        if len(refs) < 2:
            raise SpecError("%s needs at least two refs, got %r" % (where, refs))
        size = spec.get("max_size_mm")
        if size is not None:
            if isinstance(size, (list, tuple)):
                if len(size) != 2:
                    raise SpecError("%s.max_size_mm must be [w, h] or one "
                                    "number, got %r" % (where, size))
                size = tuple(_positive(v, where + ".max_size_mm") for v in size)
            else:
                v = _positive(size, where + ".max_size_mm")
                size = (v, v)
        region = str(spec.get("region", "") or "")
        if region and region not in region_names:
            raise SpecError("%s.region names %r, which is not a region; regions "
                            "are %s" % (where, region,
                                        ", ".join(sorted(region_names)) or "none"))
        if size is None and not region:
            raise SpecError("%s has neither max_size_mm nor region, so it "
                            "constrains nothing" % where)
        out.append(Cluster(name=str(name), refs=refs, max_size_mm=size,
                           region=region, note=_note(spec)))
    return out


_CRITICAL_KEYS = {
    "decoupling": (("cap", "part", "max_mm"), ("pin", "same_side", "edge")),
    "esd": (("part", "connector", "max_mm"), ("nets",)),
    "crystal": (("part", "device", "max_mm"), ("guard_mm",)),
    "analog": (("parts", "aggressors", "min_mm"), ()),
}


def _critical(doc) -> list:
    items = doc.get("critical") or []
    if not isinstance(items, list):
        raise SpecError("critical must be a list of {kind: ...} entries")
    out = []
    for i, item in enumerate(items):
        where = "critical[%d]" % i
        item = _require_mapping(item, where)
        kind = str(item.get("kind", ""))
        if kind not in _CRITICAL_KEYS:
            raise SpecError("%s.kind must be one of %s, got %r"
                            % (where, ", ".join(sorted(_CRITICAL_KEYS)), kind))
        need, opt = _CRITICAL_KEYS[kind]
        _check_keys(item, ("kind", "note") + need + opt, where)
        for k in need:
            if k not in item:
                raise SpecError("%s (%s) is missing %r" % (where, kind, k))
        note = _note(item)
        if kind == "decoupling":
            out.append(Decoupling(
                cap=str(item["cap"]), part=str(item["part"]),
                max_mm=_positive(item["max_mm"], where + ".max_mm"),
                pin=str(item.get("pin", "") or ""),
                same_side=bool(item.get("same_side", True)),
                edge=bool(item.get("edge", False)), note=note))
        elif kind == "esd":
            out.append(EsdFirst(
                part=str(item["part"]), connector=str(item["connector"]),
                max_mm=_positive(item["max_mm"], where + ".max_mm"),
                nets=_as_tuple(item.get("nets"), where + ".nets"), note=note))
        elif kind == "crystal":
            out.append(Crystal(
                part=str(item["part"]), device=str(item["device"]),
                max_mm=_positive(item["max_mm"], where + ".max_mm"),
                guard_mm=_positive(item.get("guard_mm", 0.0),
                                   where + ".guard_mm", zero_ok=True),
                note=note))
        else:
            parts = _as_tuple(item["parts"], where + ".parts")
            agg = _as_tuple(item["aggressors"], where + ".aggressors")
            if not parts or not agg:
                raise SpecError("%s needs parts and aggressors" % where)
            out.append(AnalogSeparation(
                parts=parts, aggressors=agg,
                min_mm=_positive(item["min_mm"], where + ".min_mm"),
                note=note))
    return out


def _envelopes(doc) -> list:
    out = []
    section = _require_mapping(doc.get("envelopes"), "envelopes")
    for name, spec in section.items():
        where = "envelopes.%s" % name
        spec = _require_mapping(spec, where)
        _check_keys(spec, ("polygon_mm", "box_mm", "side", "z_mm", "exempt",
                           "note"), where)
        if ("polygon_mm" in spec) == ("box_mm" in spec):
            raise SpecError("%s needs exactly one of polygon_mm or box_mm" % where)
        if "box_mm" in spec:
            b = spec["box_mm"]
            if not isinstance(b, (list, tuple)) or len(b) != 4:
                raise SpecError("%s.box_mm must be [x0, y0, x1, y1], got %r"
                                % (where, b))
            x0, y0, x1, y1 = (_as_float(v, where + ".box_mm") for v in b)
            if x0 >= x1 or y0 >= y1:
                raise SpecError("%s.box_mm is empty or inverted: %r" % (where, b))
            poly = ((x0, y0), (x1, y0), (x1, y1), (x0, y1))
        else:
            pts = spec["polygon_mm"]
            if not isinstance(pts, (list, tuple)) or len(pts) < 3:
                raise SpecError("%s.polygon_mm needs at least three [x, y] "
                                "points, got %r" % (where, pts))
            poly = []
            for p in pts:
                if not isinstance(p, (list, tuple)) or len(p) != 2:
                    raise SpecError("%s.polygon_mm entries must be [x, y], got "
                                    "%r" % (where, p))
                poly.append((_as_float(p[0], where + ".polygon_mm"),
                             _as_float(p[1], where + ".polygon_mm")))
            poly = tuple(poly)
        side = str(spec.get("side", "both")).lower()
        if side not in ("top", "bottom", "both"):
            raise SpecError("%s.side must be top, bottom or both, got %r"
                            % (where, spec.get("side")))
        if "z_mm" not in spec:
            raise SpecError("%s has no z_mm: an envelope's height range decides "
                            "which parts it excludes" % where)
        z = spec["z_mm"]
        if not isinstance(z, (list, tuple)) or len(z) != 2:
            raise SpecError("%s.z_mm must be [bottom, top] above the board "
                            "surface, got %r" % (where, z))
        z0, z1 = (_as_float(v, where + ".z_mm") for v in z)
        if z0 < 0 or z1 <= z0:
            raise SpecError("%s.z_mm must satisfy 0 <= bottom < top, got %r"
                            % (where, z))
        out.append(Envelope(name=str(name), polygon=poly, z_mm=(z0, z1),
                            side=side,
                            exempt=_as_tuple(spec.get("exempt"), where + ".exempt"),
                            note=_note(spec)))
    return out


def _matched_groups(doc) -> list:
    out = []
    section = _require_mapping(doc.get("matched_groups"), "matched_groups")
    for name, spec in section.items():
        where = "matched_groups.%s" % name
        spec = _require_mapping(spec, where)
        _check_keys(spec, ("kind", "refs", "pairs", "axis", "axis_mm",
                           "pitch_mm", "tolerance_mm", "same_rotation", "note"),
                    where)
        kind = str(spec.get("kind", "row"))
        tol = _positive(spec.get("tolerance_mm", 0.1), where + ".tolerance_mm",
                        zero_ok=True)
        axis_mm = spec.get("axis_mm")
        if axis_mm is not None:
            axis_mm = _as_float(axis_mm, where + ".axis_mm")
        if kind == "row":
            refs = _as_tuple(spec.get("refs"), where + ".refs")
            if len(refs) < 2:
                raise SpecError("%s (row) needs at least two refs" % where)
            axis = str(spec.get("axis", "auto"))
            if axis not in ("x", "y", "auto"):
                raise SpecError("%s.axis for a row must be x, y or auto, got %r"
                                % (where, axis))
            out.append(MatchedGroup(
                name=str(name), kind="row", refs=refs, axis=axis,
                pitch_mm=_positive(spec.get("pitch_mm", 0.0), where + ".pitch_mm",
                                   zero_ok=True),
                tolerance_mm=tol,
                same_rotation=bool(spec.get("same_rotation", True)),
                note=_note(spec)))
        elif kind == "mirror":
            pairs = spec.get("pairs")
            if not isinstance(pairs, list) or not pairs:
                raise SpecError("%s (mirror) needs pairs: [[a, b], ...]" % where)
            got = []
            for p in pairs:
                if not isinstance(p, (list, tuple)) or len(p) != 2:
                    raise SpecError("%s.pairs entries must be [a, b], got %r"
                                    % (where, p))
                got.append((str(p[0]), str(p[1])))
            axis = str(spec.get("axis", "vertical"))
            if axis not in ("vertical", "horizontal"):
                raise SpecError("%s.axis for a mirror must be vertical or "
                                "horizontal, got %r" % (where, axis))
            out.append(MatchedGroup(
                name=str(name), kind="mirror", pairs=tuple(got), axis=axis,
                axis_mm=axis_mm, tolerance_mm=tol, note=_note(spec)))
        else:
            raise SpecError("%s.kind must be row or mirror, got %r" % (where, kind))
    return out


def _corridors(doc) -> list:
    out = []
    section = _require_mapping(doc.get("corridors"), "corridors")
    for name, spec in section.items():
        where = "corridors.%s" % name
        spec = _require_mapping(spec, where)
        _check_keys(spec, ("from", "to", "box_mm", "width_mm", "tracks",
                           "pitch_mm", "layers", "nets", "side", "exempt",
                           "note"), where)
        ends = {}
        if "box_mm" in spec:
            if "from" in spec or "to" in spec:
                raise SpecError("%s takes either box_mm or from/to, not both"
                                % where)
            b = spec["box_mm"]
            if not isinstance(b, (list, tuple)) or len(b) != 4:
                raise SpecError("%s.box_mm must be [x0, y0, x1, y1], got %r"
                                % (where, b))
            box = tuple(_as_float(v, where + ".box_mm") for v in b)
            if box[0] >= box[2] or box[1] >= box[3]:
                raise SpecError("%s.box_mm is empty or inverted: %r"
                                % (where, b))
        else:
            box = None
            for key in ("from", "to"):
                v = spec.get(key)
                if (not isinstance(v, (list, tuple)) or len(v) != 2
                        or str(v[1]) not in CORRIDOR_SIDES):
                    raise SpecError("%s.%s must be [ref, side] with side one "
                                    "of %s, got %r" % (
                                        where, key, ", ".join(CORRIDOR_SIDES),
                                        v))
                ends[key] = (str(v[0]), str(v[1]))
        width = _positive(spec.get("width_mm", 0.0), where + ".width_mm",
                          zero_ok=True)
        tracks = spec.get("tracks", 0)
        if not isinstance(tracks, int) or isinstance(tracks, bool) \
                or tracks < 0:
            raise SpecError("%s.tracks must be a whole number, got %r"
                            % (where, tracks))
        if not width and not tracks:
            raise SpecError("%s needs width_mm or tracks: a corridor of no "
                            "width keeps nothing clear" % where)
        side = str(spec.get("side", "both")).lower()
        if side not in ("top", "bottom", "both"):
            raise SpecError("%s.side must be top, bottom or both, got %r"
                            % (where, spec.get("side")))
        a, a_side = ends.get("from", ("", ""))
        b, b_side = ends.get("to", ("", ""))
        out.append(Corridor(
            name=str(name), a=a, a_side=a_side, b=b, b_side=b_side,
            box_mm=box, width_mm=width, tracks=tracks,
            pitch_mm=_positive(spec.get("pitch_mm", 0.0), where + ".pitch_mm",
                               zero_ok=True),
            layers=_as_tuple(spec.get("layers"), where + ".layers"),
            nets=_as_tuple(spec.get("nets"), where + ".nets"),
            side=side, exempt=_as_tuple(spec.get("exempt"), where + ".exempt"),
            note=_note(spec)))
    return out


def _net_weights(doc) -> dict:
    section = _require_mapping(doc.get("net_weights"), "net_weights")
    return {str(k): _as_float(v, "net_weights.%s" % k)
            for k, v in section.items()}


def _opposite(doc) -> list:
    items = doc.get("opposite") or []
    if not isinstance(items, list):
        raise SpecError("opposite must be a list of [group_a, group_b] pairs")
    out = []
    for i, item in enumerate(items):
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            raise SpecError("opposite[%d] must be [group_a, group_b], got %r"
                            % (i, item))
        out.append((str(item[0]), str(item[1])))
    return out


_ROUTING_KEYS = ("pairs", "pair_skew_mm", "pair_gap_mm", "delay_ps_per_mm",
                 "length_groups", "stitching")
_STITCH_KEYS = ("nets", "max_freq_ghz", "er_eff")
_GROUP_KEYS = ("nets", "match", "tolerance_mm", "pair_skew_mm", "note")


def _mm_table(value, where: str) -> dict:
    section = _require_mapping(value, where)
    out = {}
    for k, v in section.items():
        x = _as_float(v, "%s.%s" % (where, k))
        if x < 0:
            raise SpecError("%s.%s must not be negative, got %r"
                            % (where, k, v))
        out[str(k)] = x
    return out


_ROUTABILITY_KEYS = ("congestion_ratio", "via_ratio", "bga", "min_cells",
                     "min_overflow_mm", "min_via_excess", "cell_mm",
                     "resolution_mm", "p_layer_change", "short_mm", "rules",
                     "placement_weight", "escape_radius_mm",
                     "escape_min_pins", "escape_per_pin", "note")
_ROUTABILITY_RULES = ("trace_mm", "clearance_mm", "via_pad_mm",
                      "via_drill_mm", "hole_clearance_mm", "hole_to_hole_mm",
                      "via_in_pad")


def _routability(doc) -> dict:
    """The ``routability`` section: thresholds of the routability estimate
    (:mod:`bdgen.layout.routability`) and the geometry it assumes. Empty when
    the section is absent; the rule then uses the module's defaults."""
    if doc.get("routability") is None:
        return {}
    sec = _require_mapping(doc.get("routability"), "routability")
    _check_keys(sec, _ROUTABILITY_KEYS, "routability")
    out = {}
    for k, v in sec.items():
        where = "routability.%s" % k
        if k == "bga":
            if not isinstance(v, bool):
                raise SpecError("%s must be true or false, got %r" % (where, v))
            out[k] = v
        elif k == "note":
            out[k] = str(v)
        elif k == "rules":
            r = _require_mapping(v, where)
            _check_keys(r, _ROUTABILITY_RULES, where)
            rules = {}
            for rk, rv in r.items():
                if rk == "via_in_pad":
                    if not isinstance(rv, bool):
                        raise SpecError("%s.via_in_pad must be true or false"
                                        % where)
                    rules[rk] = rv
                else:
                    x = _as_float(rv, "%s.%s" % (where, rk))
                    if x <= 0:
                        raise SpecError("%s.%s must be positive, got %r"
                                        % (where, rk, rv))
                    rules[rk] = x
            out[k] = rules
        else:
            x = _as_float(v, where)
            if x < 0 or (k in ("cell_mm", "resolution_mm") and x <= 0):
                raise SpecError("%s must be positive, got %r" % (where, v))
            if k == "p_layer_change" and x > 1:
                raise SpecError("%s is a probability, got %r" % (where, v))
            out[k] = x
    return out


def _routing(doc) -> RoutingRules:
    """The ``routing`` section: extra pairs, skew tolerances, length groups.

    Every tolerance must be stated: a length group without ``tolerance_mm`` is
    an error rather than a default, because a group that passes against a
    tolerance nobody chose says nothing.
    """
    sec = _require_mapping(doc.get("routing"), "routing")
    _check_keys(sec, _ROUTING_KEYS, "routing")
    pairs = []
    items = sec.get("pairs") or []
    if not isinstance(items, list):
        raise SpecError("routing.pairs must be a list of [p_net, n_net]")
    for i, item in enumerate(items):
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            raise SpecError("routing.pairs[%d] must be [p_net, n_net], got %r"
                            % (i, item))
        if str(item[0]) == str(item[1]):
            raise SpecError("routing.pairs[%d] names one net twice: %r"
                            % (i, item))
        pairs.append((str(item[0]), str(item[1])))
    groups = []
    gsec = _require_mapping(sec.get("length_groups"), "routing.length_groups")
    for name, spec in gsec.items():
        where = "routing.length_groups.%s" % name
        spec = _require_mapping(spec, where)
        _check_keys(spec, _GROUP_KEYS, where)
        nets = _as_tuple(spec.get("nets"), where + ".nets")
        match = _as_tuple(spec.get("match"), where + ".match")
        if not nets and not match:
            raise SpecError("%s names neither nets nor match, so it selects "
                            "nothing" % where)
        if "tolerance_mm" not in spec:
            raise SpecError("%s has no tolerance_mm: a length group matched "
                            "against a tolerance nobody chose proves nothing"
                            % where)
        tol = _as_float(spec["tolerance_mm"], where + ".tolerance_mm")
        if tol <= 0:
            raise SpecError("%s.tolerance_mm must be positive, got %r"
                            % (where, spec["tolerance_mm"]))
        skew = spec.get("pair_skew_mm")
        groups.append(LengthGroup(
            name=str(name), nets=nets, match=match, tolerance_mm=tol,
            pair_skew_mm=(None if skew is None
                          else _as_float(skew, where + ".pair_skew_mm")),
            note=_note(spec)))
    delay = _as_float(sec.get("delay_ps_per_mm", 0.0),
                      "routing.delay_ps_per_mm")
    if delay < 0:
        raise SpecError("routing.delay_ps_per_mm must not be negative")
    st = _require_mapping(sec.get("stitching"), "routing.stitching")
    _check_keys(st, _STITCH_KEYS, "routing.stitching")
    stitching = {}
    if st:
        if "max_freq_ghz" not in st:
            raise SpecError("routing.stitching has no max_freq_ghz: the stitching "
                            "pitch is a fraction of the wavelength at it")
        f = _as_float(st["max_freq_ghz"], "routing.stitching.max_freq_ghz")
        er = _as_float(st.get("er_eff", 4.0), "routing.stitching.er_eff")
        if f <= 0 or er < 1:
            raise SpecError("routing.stitching needs max_freq_ghz > 0 and "
                            "er_eff >= 1, got %r and %r" % (f, er))
        stitching = {"nets": _as_tuple(st.get("nets"), "routing.stitching.nets")
                     or ("GND*",), "max_freq_ghz": f, "er_eff": er}
    return RoutingRules(
        stitching=stitching,
        pairs=pairs, length_groups=groups,
        pair_skew_mm=_mm_table(sec.get("pair_skew_mm"), "routing.pair_skew_mm"),
        pair_gap_mm=_mm_table(sec.get("pair_gap_mm"), "routing.pair_gap_mm"),
        delay_ps_per_mm=delay)


# --------------------------------------------------------------------------
# Entry points
# --------------------------------------------------------------------------

_TOP_KEYS = ("board", "edge_groups", "opposite", "regions", "anchor",
             "proximity", "matched", "between", "domain_separation",
             "net_weights", "routing", "routability", "notes", "clusters",
             "critical", "envelopes", "matched_groups", "corridors", "block_rules")


def loads(text: str, source: str = "<string>") -> tuple:
    """Parse YAML requirements.  Returns ``(LayoutConstraints, board_dict)``.

    The board section is returned separately rather than folded into the
    constraints, because the outline is shared with the board emitter and has
    to reach it by the same route -- see ``kicad_pcb.DEFAULT_OUTLINE_MM``.
    """
    import yaml

    try:
        doc = yaml.safe_load(text)
    except Exception as exc:
        raise SpecError("%s is not valid YAML: %s" % (source, exc))
    doc = _require_mapping(doc, source)
    _check_keys(doc, _TOP_KEYS, source)

    groups = _edge_groups(doc)
    names = {g.name for g in groups}
    for a, b in _opposite(doc):
        for n in (a, b):
            if n not in names:
                raise SpecError("opposite names %r, which is not an edge "
                                "group; groups are %s"
                                % (n, ", ".join(sorted(names)) or "none"))

    regions = _regions(doc)
    from bdgen.layout.block_rules import BlockRuleError, expand_all
    try:
        block_crit, block_prox = expand_all(doc.get("block_rules"))
    except BlockRuleError as exc:
        raise SpecError(str(exc))
    cons = LayoutConstraints(
        edge_groups=groups,
        opposite=_opposite(doc),
        regions=regions,
        clusters=_clusters(doc, {r.name for r in regions}),
        critical=_critical(doc) + block_crit,
        envelopes=_envelopes(doc),
        matched_groups=_matched_groups(doc),
        corridors=_corridors(doc),
        proximity=_anchor(doc) + block_prox,
        matched=_matched(doc),
        between=_between(doc),
        domain_separation=_domain_separation(doc),
        net_weights=_net_weights(doc),
        routing=_routing(doc),
        routability=_routability(doc),
        notes=_note(doc, "notes"),
    )

    board = _require_mapping(doc.get("board"), "board")
    _check_keys(board, ("outline_mm", "margin_mm", "origin_note", "layers",
                        "via_in_pad"), "board")
    if "layers" in board:
        n = int(_as_float(board["layers"], "board.layers"))
        if n < 1 or n % 2:
            raise SpecError(
                "board.layers must be a positive even count, got %r -- an odd "
                "stack is unbalanced and warps" % board["layers"])
        board["layers"] = n
    if "outline_mm" in board:
        o = board["outline_mm"]
        if not isinstance(o, (list, tuple)) or len(o) != 2:
            raise SpecError("board.outline_mm must be [width, height], got %r"
                            % (o,))
        board["outline_mm"] = (_as_float(o[0], "board.outline_mm[0]"),
                               _as_float(o[1], "board.outline_mm[1]"))
    return cons, dict(board)


def load(path: str) -> tuple:
    """Read a requirements file.  Returns ``(LayoutConstraints, board_dict)``."""
    if not os.path.exists(path):
        raise SpecError("no requirements file at %s" % path)
    with io.open(path, encoding="utf-8") as fh:
        return loads(fh.read(), source=path)


def board_from(spec_board: dict, default_note: str = ""):
    """Build a :class:`~bdgen.layout.model.Board` from the ``board`` section."""
    from bdgen.backends.kicad_pcb import DEFAULT_OUTLINE_MM
    from bdgen.layout.model import Board

    w, h = spec_board.get("outline_mm", DEFAULT_OUTLINE_MM)
    # Until `layers` was accepted here the requirements file had no way to say
    # how many copper layers the board has, so every design loaded from YAML
    # silently took `Board`'s default of four -- including the monolithic
    # board, whose own stackup module declares ten. `fab.layer_count` found it
    # by comparing the two.
    kw = {}
    if spec_board.get("layers"):
        kw["layers"] = int(spec_board["layers"])
    if "via_in_pad" in spec_board:
        kw["via_in_pad"] = bool(spec_board["via_in_pad"])
    return Board(w, h,
                 margin_mm=float(spec_board.get("margin_mm", 2.0)),
                 origin_note=" ".join(
                     str(spec_board.get("origin_note", default_note)).split()),
                 **kw)


def check_against(cons: LayoutConstraints, ctx) -> list:
    """Problems that need a design to detect: unknown refs, double claims.

    Returned rather than raised, because a requirements file naming a part that
    has not been added yet is a normal state during design, not a fatal one.
    The ``layout.edge_group_fit`` rule reports the same findings so they cannot
    be lost by a caller that ignores this.
    """
    out = ["edge group %r names %s, which is not in the design" % (g, r)
           for g, r in cons.missing(ctx)]
    out += ["%s is claimed by both %r and %r" % d for d in cons.duplicates(ctx)]
    known = set(ctx.design.instances)
    for reg in cons.regions:
        out += ["region %r names %s, which is not in the design"
                % (reg.name, r) for r in reg.refs if r not in known]
    for pr in cons.proximity:
        out += ["anchor %s-%s names %s, which is not in the design"
                % (pr.a, pr.b, r) for r in (pr.a, pr.b) if r not in known]
    for md in cons.matched:
        for a, b in md.pairs:
            out += ["matched pair %s-%s names %s, which is not in the design"
                    % (a, b, r) for r in (a, b) if r not in known]
    from bdgen.layout import contracts as _contracts
    for c in _contracts.items(cons):
        label = getattr(c, "name", "") or c.rule
        out += ["%s %s names %s, which is not in the design" % (c.rule, label, r)
                for r in c.declared_refs() if r not in known]
    nets = set(ctx.design.nets)
    from bdgen.layout.cost import DEFAULT_NET_WEIGHTS
    for name in cons.net_weights:
        if name not in nets and name not in DEFAULT_NET_WEIGHTS:
            out.append("net_weights names %r, which is neither a net in the "
                       "design nor a known net class -- a typo here silently "
                       "does nothing" % name)
    rr = getattr(cons, "routing", None)
    if rr is not None:
        for p, n in rr.pairs:
            out += ["routing pair %s/%s names %s, which is not a net in the "
                    "design" % (p, n, x) for x in (p, n) if x not in nets]
        import fnmatch
        for g in rr.length_groups:
            out += ["length group %r names %s, which is not a net in the "
                    "design" % (g.name, x) for x in g.nets if x not in nets]
            for pat in g.match:
                if not any(fnmatch.fnmatchcase(n, pat) for n in nets):
                    out.append("length group %r pattern %r matches no net"
                               % (g.name, pat))
    return out
