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
"""
from __future__ import annotations

import io
import os

from bdgen.layout.constraints import (Between, DomainSeparation, EDGES,
                                      EdgeGroup, LayoutConstraints,
                                      LengthGroup, MatchedDistance, Proximity,
                                      Region, RoutingRules)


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
        _check_keys(spec, ("refs", "box", "rotation", "note"), where)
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
        out.append(Region(
            name=str(name),
            refs=_as_tuple(spec.get("refs"), where + ".refs"),
            x0=vals[0], y0=vals[1], x1=vals[2], y1=vals[3],
            rotation=_as_float(spec.get("rotation", 0.0), where + ".rotation"),
            note=_note(spec),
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
        _check_keys(item, ("ref", "a", "b", "max_mm", "bias", "note"), where)
        for key in ("ref", "a", "b"):
            if key not in item:
                raise SpecError("%s is missing %r" % (where, key))
        bias = _as_float(item.get("bias", 0.5), where + ".bias")
        if not 0.0 <= bias <= 1.0:
            raise SpecError("%s.bias is a fraction along the segment and must "
                            "be between 0 and 1, got %r" % (where, bias))
        out.append(Between(
            ref=str(item["ref"]), a=str(item["a"]), b=str(item["b"]),
            max_mm=_as_float(item.get("max_mm", 5.0), where + ".max_mm"),
            bias=bias, note=_note(item)))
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
             "net_weights", "routing", "notes")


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

    cons = LayoutConstraints(
        edge_groups=groups,
        opposite=_opposite(doc),
        regions=_regions(doc),
        proximity=_anchor(doc),
        matched=_matched(doc),
        between=_between(doc),
        domain_separation=_domain_separation(doc),
        net_weights=_net_weights(doc),
        routing=_routing(doc),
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
