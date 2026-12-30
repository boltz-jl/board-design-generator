"""Routing practice as rules: what a finished route looks like, checked on the ``.kicad_pcb`` itself.

KiCad's DRC checks clearances, connectivity and the fab's limits. It does not check whether a route reads as drawn
by a person or follows the practice in ``knowledge/routing_practice.md``: jogs, odd angles, unmitred corners, a via
pair hopping one track, a plane-net pad with no via of its own, a signal cutting a power pour, a pair's skew or gap
against what the requirements declare. Those statements were guidance, or a count from a tool you had to remember to
run (``tools/route_metrics.py``, ``tools/route_audit.py``). Here each is a rule with a stable id, a severity, a
message that says what and where, and a waiver with a reason, run by :func:`bdgen.verify.verify_board` (``practice=``)
and by ``tools/route_rules.py``. Plain Python (no KiCad): the board is read as S-expressions.

Severities: every rule here is a ``warning``. None of them is a fabrication or connectivity defect: those are KiCad's
DRC findings, which ``verify_board`` already judges (dangling copper, unconnected items, edge clearance). Locked
copper is reported like the rest but labelled ``[locked]`` (``data["locked"]``): it was laid on purpose, often a copy
of a proven cell, and is changed only by whoever owns it.

Rules (the inventory of what is checked where, and what stays guidance: ``knowledge/routing_rules.md``):

=========================  ==================================================================================
``route.jog``              piece under 0.25 mm between two bends, not at a pad or via (``bdgen.routegeo``)
``route.odd-angle``        segment more than 1 degree off a multiple of 45 degrees
``route.acute-corner``     two segments meeting at under 89 degrees
``route.right-angle-corner`` unmitred 90-degree corner
``route.redundant-track``  zero-length segment, or a second copy of a segment
``route.width-per-class``  a net class carrying more than one track width on one layer (neck-downs at pads apart)
``route.via-hop``          a via pair taking a net to another layer for a short run, only to cross other tracks
``route.plane-pad-via``    an SMD pad on a plane net with no via of its own (in the pad or at the end of its stub)
``route.track-through-pour`` a signal track running more than a notch inside another net's (non-ground) pour
``route.pair-exit``        a fine-pitch pair leaving its pads in parallel at a gap other than the declared one
``route.pair-skew``        intra-pair length difference over the declared tolerance (``routing:``)
``route.pair-gap``         a pair coupled at a gap off the declared ``routing.pair_gap_mm``
``route.length-group``     a length group's spread over its ``tolerance_mm``
``route.outer-run``        a signal run on an outer layer longer than 5 mm, on a board with inner signal layers
``route.stitch-pitch``     a stitching via farther than lambda/20 from the next, where a frequency is declared
=========================  ==================================================================================

Rules that need a declaration (``pair-skew``, ``pair-gap``, ``length-group``, ``stitch-pitch``) are listed as
skipped, never as passed, when the board's requirements declare nothing for them.

    from bdgen import route_rules
    rep = route_rules.check_board("hw/board.kicad_pcb", route_rules.Options(routing=constraints.routing))
    print(rep.text())
"""
from __future__ import annotations

import collections
import fnmatch
import json
import math
import os
from dataclasses import dataclass, field

from bdgen import pcb_diff
from bdgen import routegeo as rg
from bdgen.model import Severity
from bdgen.rules import Report, Violation

GROUND = ("GND*", "*GND", "*GND_*", "VSS*")
POWER = ("+*", "GND*", "VDD*", "VCC*", "*VTT*")      # tools/route_audit.py --power default
C_MM_PER_NS = 299.792458


@dataclass
class Options:
    """Thresholds and declarations. Defaults are the numbers in knowledge/routing_practice.md."""
    #: the requirements' ``routing:`` section (:class:`bdgen.layout.constraints.RoutingRules`), or None
    routing: object = None
    rules: tuple = ()                   # run only these ids (default: all)
    exclude: tuple = ()                 # ids not to run
    neckdown_mm: float = 2.0            # a narrower piece at a pad up to this long is a neck-down, not a width
    hop_max_mm: float = 5.0             # longest run between the two vias of a hop
    notch_mm: float = 3.0               # length inside another net's pour allowed (an escape notch)
    pour_skip: tuple = GROUND           # pours a signal may cross (ground floods refill round the track)
    outer_max_mm: float = 5.0
    power_nets: tuple = POWER           # exempt from the outer-layer limit
    fine_pitch_mm: float = 0.65         # pad centre distance under which a pair's exits are checked
    gap_tol_mm: float = 0.02            # a pair gap within max(this, gap_tol_frac x gap) of the declared one is met
    gap_tol_frac: float = 0.10
    gap_min_off_mm: float = 0.5         # coupled length off the gap before it is reported


@dataclass
class Track:
    net: str
    layer: str
    start: tuple
    end: tuple
    width: float
    locked: bool = False
    uuid: str = ""
    mid: tuple = None                   # arcs only


@dataclass
class Via:
    net: str
    at: tuple
    size: float
    layers: tuple
    locked: bool = False
    uuid: str = ""


@dataclass
class Pad:
    ref: str
    num: str
    net: str
    at: tuple
    size: tuple
    angle: float
    shape: str
    kind: str
    layers: tuple
    rratio: float = 0.0                 # roundrect corner radius over the smaller side


@dataclass
class Zone:
    net: str
    layers: tuple
    poly: list
    keepout: bool = False


@dataclass
class Board:
    path: str = ""
    copper: list = field(default_factory=list)          # copper layer names, top to bottom
    layer_type: dict = field(default_factory=dict)      # name -> signal | power | mixed | jumper
    tracks: list = field(default_factory=list)          # segments
    arcs: list = field(default_factory=list)
    vias: list = field(default_factory=list)
    pads: list = field(default_factory=list)
    zones: list = field(default_factory=list)
    classes: dict = field(default_factory=dict)         # net -> net class (from the .kicad_pro)

    @property
    def outer(self):
        return {self.copper[0], self.copper[-1]} if self.copper else set()

    def nets(self):
        return {x.net for x in self.tracks + self.arcs + self.vias + self.pads if x.net}

    def net_class(self, net):
        return self.classes.get(net, "Default")


# ------------------------------------------------------------------------------------------------ reading a board

def _f(node, tag, i=1, default=None):
    c = pcb_diff._child(node, tag)
    return float(c[i]) if c is not None and len(c) > i else default


def _xy(node, tag):
    c = pcb_diff._child(node, tag)
    return (float(c[1]), float(c[2])) if c is not None and len(c) > 2 else None


def _uuid(node):
    c = pcb_diff._child(node, "uuid") or pcb_diff._child(node, "tstamp")
    return str(c[1]) if c is not None and len(c) > 1 else ""


def _layers_of(names, copper):
    """KiCad layer names (``*.Cu``, ``F&B.Cu`` included) -> the copper layers they name, in stack order."""
    out = set()
    for n in names:
        n = str(n)
        if n == "*.Cu":
            out.update(copper)
        elif n == "F&B.Cu":
            out.update((copper[0], copper[-1]) if copper else ())
        elif n in copper:
            out.add(n)
    return tuple(c for c in copper if c in out)


def _net_of(node, nets):
    c = pcb_diff._child(node, "net")
    if c is None or len(c) < 2:
        return ""
    if len(c) > 2:
        return str(c[2])
    v = str(c[1])
    return nets.get(v, "" if v == "0" else v) if isinstance(c[1], pcb_diff.Atom) else v


def _netclasses(pcb_path):
    """``{net: class}`` from the board's .kicad_pro (assignments, then patterns); {} without one."""
    pro = os.path.splitext(pcb_path)[0] + ".kicad_pro"
    if not os.path.exists(pro):
        return {}, []
    try:
        ns = json.load(open(pro, encoding="utf-8")).get("net_settings") or {}
    except (OSError, ValueError):
        return {}, []
    out = {}
    for net, cls in (ns.get("netclass_assignments") or {}).items():
        out[net] = cls[0] if isinstance(cls, list) and cls else cls
    pats = [(p.get("pattern", ""), p.get("netclass", "")) for p in ns.get("netclass_patterns") or []]
    return out, pats


def load(pcb_path) -> Board:
    """Read the copper of a .kicad_pcb: tracks, arcs, vias, pads (absolute), zones, copper layers, net classes."""
    root = pcb_diff.parse(open(pcb_path, encoding="utf-8").read())
    b = Board(path=pcb_path)
    lay = pcb_diff._child(root, "layers")
    for L in (lay[1:] if lay else []):
        if isinstance(L, list) and len(L) > 2 and str(L[1]).endswith(".Cu"):
            b.copper.append(str(L[1]))
            b.layer_type[str(L[1])] = str(L[2])
    # stack order: F.Cu, In1..InN, B.Cu (KiCad 9 numbers B.Cu 2, older files 31)
    inner = sorted((c for c in b.copper if c.startswith("In")), key=lambda c: int(c[2:-3]) if c[2:-3].isdigit() else 0)
    b.copper = [c for c in ("F.Cu",) if c in b.copper] + inner + [c for c in ("B.Cu",) if c in b.copper]
    nets = {}
    for x in root:
        if pcb_diff._head(x) == "net" and len(x) > 2:
            nets[str(x[1])] = str(x[2])
    for x in root:
        h = pcb_diff._head(x)
        if h in ("segment", "arc"):
            lc = pcb_diff._child(x, "layer")
            t = Track(_net_of(x, nets), str(lc[1]) if lc else "", _xy(x, "start"), _xy(x, "end"),
                      _f(x, "width", default=0.0), pcb_diff.is_locked(x), _uuid(x), _xy(x, "mid"))
            if t.start and t.end:
                (b.tracks if h == "segment" else b.arcs).append(t)
        elif h == "via":
            lc = pcb_diff._child(x, "layers")
            names = [str(n) for n in lc[1:]] if lc else ["F.Cu", "B.Cu"]
            span = _layers_of(names, b.copper)
            if len(span) == 2 and b.copper:          # a via names its two end layers; it spans what lies between
                i, j = b.copper.index(span[0]), b.copper.index(span[1])
                span = tuple(b.copper[i:j + 1])
            b.vias.append(Via(_net_of(x, nets), _xy(x, "at"), _f(x, "size", default=0.0), span,
                              pcb_diff.is_locked(x), _uuid(x)))
        elif h == "footprint":
            at = pcb_diff._child(x, "at")
            fx, fy = float(at[1]), float(at[2])
            fr = math.radians(float(at[3])) if len(at) > 3 else 0.0
            ref = pcb_diff._ref(x)
            for p in pcb_diff._children(x, "pad"):
                pa = pcb_diff._child(p, "at")
                if pa is None:
                    continue
                px, py = float(pa[1]), float(pa[2])
                ang = float(pa[3]) if len(pa) > 3 else 0.0
                sz = pcb_diff._child(p, "size")
                lc = pcb_diff._child(p, "layers")
                b.pads.append(Pad(
                    ref, str(p[1]), _net_of(p, nets),
                    (fx + px * math.cos(fr) + py * math.sin(fr), fy - px * math.sin(fr) + py * math.cos(fr)),
                    (float(sz[1]), float(sz[2])) if sz is not None and len(sz) > 2 else (0.0, 0.0),
                    ang, str(p[3]) if len(p) > 3 else "rect", str(p[2]) if len(p) > 2 else "smd",
                    _layers_of([str(n) for n in lc[1:]] if lc else [], b.copper),
                    _f(p, "roundrect_rratio", default=0.25) if len(p) > 3 and str(p[3]) == "roundrect" else 0.0))
        elif h == "zone":
            net = ""
            nn = pcb_diff._child(x, "net_name")
            if nn is not None and len(nn) > 1:
                net = str(nn[1])
            else:
                net = _net_of(x, nets)
            lc = pcb_diff._child(x, "layers") or pcb_diff._child(x, "layer")
            layers = _layers_of([str(n) for n in lc[1:]] if lc else [], b.copper)
            pg = pcb_diff._child(x, "polygon")
            pts = pcb_diff._child(pg, "pts") if pg is not None else None
            poly = [(float(q[1]), float(q[2])) for q in (pts[1:] if pts else []) if pcb_diff._head(q) == "xy"]
            if poly:
                b.zones.append(Zone(net, layers, poly, pcb_diff._child(x, "keepout") is not None))
    assign, pats = _netclasses(pcb_path)
    for n in b.nets():
        if n in assign:
            b.classes[n] = assign[n]
        else:
            for pat, cls in pats:
                if pat and fnmatch.fnmatchcase(n, pat):
                    b.classes[n] = cls
                    break
    return b


# ------------------------------------------------------------------------------------------------ geometry helpers

def pad_hit(pad, pt, r=0.0):
    """True when the point (grown by r) touches the pad's copper (rect, roundrect, oval, circle; other shapes as
    their bounding rectangle). A point exactly on the outline is outside, as KiCad's hit test on a board in
    nanometres finds it."""
    dx, dy = pt[0] - pad.at[0], pt[1] - pad.at[1]
    a = math.radians(pad.angle)
    lx, ly = dx * math.cos(a) - dy * math.sin(a), dx * math.sin(a) + dy * math.cos(a)
    w, h = pad.size[0] / 2, pad.size[1] / 2
    r -= 1e-6
    if pad.shape == "circle":
        return math.hypot(lx, ly) <= w + r
    if pad.shape == "oval":
        if w >= h:
            return rg.seg_point_dist((-(w - h), 0), (w - h, 0), (lx, ly)) <= h + r
        return rg.seg_point_dist((0, -(h - w)), (0, h - w), (lx, ly)) <= w + r
    rr = pad.rratio * 2 * min(w, h) if pad.shape == "roundrect" else 0.0
    if rr > 0:
        qx, qy = max(abs(lx) - (w - rr), 0.0), max(abs(ly) - (h - rr), 0.0)
        return math.hypot(qx, qy) <= rr + r
    return abs(lx) <= w + r and abs(ly) <= h + r


def track_length(t):
    if t.mid is None:
        return math.hypot(t.end[0] - t.start[0], t.end[1] - t.start[1])
    (x1, y1), (x2, y2), (x3, y3) = t.start, t.mid, t.end         # arc through three points
    d = 2 * (x1 * (y2 - y3) + x2 * (y3 - y1) + x3 * (y1 - y2))
    if abs(d) < 1e-12:
        return math.hypot(x3 - x1, y3 - y1)
    ux = ((x1 ** 2 + y1 ** 2) * (y2 - y3) + (x2 ** 2 + y2 ** 2) * (y3 - y1) + (x3 ** 2 + y3 ** 2) * (y1 - y2)) / d
    uy = ((x1 ** 2 + y1 ** 2) * (x3 - x2) + (x2 ** 2 + y2 ** 2) * (x1 - x3) + (x3 ** 2 + y3 ** 2) * (x2 - x1)) / d
    R = math.hypot(x1 - ux, y1 - uy)
    a1, a2, a3 = (math.atan2(y - uy, x - ux) for x, y in (t.start, t.mid, t.end))
    sweep = (a3 - a1) % (2 * math.pi)
    if not ((a2 - a1) % (2 * math.pi) <= sweep):
        sweep = 2 * math.pi - sweep
    return R * sweep


def _bbox(pts, grow=0.0):
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return (min(xs) - grow, min(ys) - grow, max(xs) + grow, max(ys) + grow)


def _overlap(a, b):
    return a[0] <= b[2] and b[0] <= a[2] and a[1] <= b[3] and b[1] <= a[3]


class _Ctx:
    """Indexes the rules share."""

    def __init__(self, b: Board, opts: Options):
        self.b, self.o = b, opts
        self.pads_by_net = collections.defaultdict(list)
        for p in b.pads:
            if p.net:
                self.pads_by_net[p.net].append(p)
        self.vias_by_net = collections.defaultdict(list)
        for v in b.vias:
            self.vias_by_net[v.net].append(v)
        self.tracks_by_net = collections.defaultdict(list)
        for t in b.tracks:
            self.tracks_by_net[t.net].append(t)
        self.ends = rg.end_index(b.tracks)
        self._pairs = None

    def on_via(self, net, pt, layer=None):
        return next((v for v in self.vias_by_net[net]
                     if (layer is None or layer in v.layers)
                     and math.hypot(pt[0] - v.at[0], pt[1] - v.at[1]) <= v.size / 2 + 1e-3), None)

    def on_pad(self, net, pt, layer, r=0.0):
        return next((p for p in self.pads_by_net[net] if layer in p.layers and pad_hit(p, pt, r)), None)

    def on_anchor(self, t, pt):
        return self.on_via(t.net, pt) is not None or self.on_pad(t.net, pt, t.layer) is not None

    def pairs(self):
        """``{name: (p, n)}``: pairs the requirements declare, and ``*_P``/``*_N`` nets whose partner exists
        (bdgen.layout.pairs.inventory, with no netlist tags on a board)."""
        if self._pairs is None:
            from bdgen.layout.pairs import inventory

            class _NoTags:
                nets = {}
            declared = getattr(self.o.routing, "pairs", ()) if self.o.routing else ()
            self._pairs = inventory(_NoTags(), self.b.nets(), declared)
        return self._pairs

    def net_length(self, net):
        return sum(track_length(t) for t in self.tracks_by_net[net]) + \
            sum(track_length(t) for t in self.b.arcs if t.net == net)


def _where(layer, xy):
    return "at (%.3f, %.3f) on %s" % (xy[0], xy[1], layer) if xy else "on %s" % layer


def _v(rule, msg, *, nets=(), refs=(), pins=(), layer="", xy=None, locked=False, fix=None, **data):
    d = {"layer": layer, "xy": [round(xy[0], 4), round(xy[1], 4)] if xy else None, "locked": bool(locked)}
    d.update(data)
    return Violation(rule, Severity.WARNING, msg + (" [locked]" if locked else ""), refs=tuple(refs),
                     nets=tuple(n for n in nets if n), pins=tuple(pins), fix=fix or {}, data=d)


# ------------------------------------------------------------------------------------------------ the rules

STYLE = {"jog": ("route.jog", "a %.3f mm piece between two bends (staircase residue)"),
         "odd angle": ("route.odd-angle", "a segment %.1f degrees off a multiple of 45"),
         "acute corner": ("route.acute-corner", "an acute corner of %.1f degrees"),
         "right-angle corner": ("route.right-angle-corner", "an unmitred corner of %.1f degrees")}
TIDY = {"action": "tidy_pipeline", "tool": "tools/tidy_pipeline.sh"}


def r_style(c: _Ctx, rule):
    kinds = [k for k, (rid, _) in STYLE.items() if rid == rule]
    for kind, t, pt, extra in rg.style_findings(c.b.tracks, c.on_anchor, include_locked=True):
        if kind in kinds:
            rid, text = STYLE[kind]
            yield _v(rid, "%s %s (net %s)" % (text % extra, _where(t.layer, pt), t.net), nets=(t.net,),
                     layer=t.layer, xy=pt, locked=t.locked, fix=TIDY, value=extra, uuid=t.uuid)


def r_redundant(c: _Ctx):
    seen = collections.Counter()
    for t in c.b.tracks:
        a, z = rg.key(t.start, 3), rg.key(t.end, 3)
        if a == z:
            yield _v("route.redundant-track", "a zero-length segment %s (net %s)" % (_where(t.layer, t.start), t.net),
                     nets=(t.net,), layer=t.layer, xy=t.start, locked=t.locked, uuid=t.uuid,
                     fix={"action": "tidy_routes", "passes": "snap"})
            continue
        k = (t.net, t.layer, tuple(sorted((a, z))))
        seen[k] += 1
        if seen[k] > 1:
            yield _v("route.redundant-track", "a second copy of the segment %s (net %s)" % (_where(t.layer, t.start),
                     t.net), nets=(t.net,), layer=t.layer, xy=t.start, locked=t.locked, uuid=t.uuid,
                     fix={"action": "tidy_routes", "passes": "snap"})


def r_width(c: _Ctx):
    by = collections.defaultdict(lambda: collections.defaultdict(float))   # (class, layer) -> width -> length
    pieces = collections.defaultdict(list)                                    # (class, layer, net, width) -> tracks
    for t in c.b.tracks:
        if not t.net:
            continue
        cl = c.b.net_class(t.net)
        w = round(t.width, 4)
        by[(cl, t.layer)][w] += track_length(t)
        pieces[(cl, t.layer, t.net, w)].append(t)
    for (cl, layer), widths in sorted(by.items()):
        if len(widths) < 2:
            continue
        main = max(widths.items(), key=lambda kv: (kv[1], -kv[0]))[0]
        for (cl2, l2, net, w), ts in sorted(pieces.items()):
            if cl2 != cl or l2 != layer or w == main:
                continue
            rest = [t for t in ts if not (w < main and track_length(t) <= c.o.neckdown_mm
                                          and (c.on_pad(net, t.start, layer, w / 2) or c.on_pad(net, t.end, layer, w / 2)))]
            if not rest:
                continue
            L = sum(track_length(t) for t in rest)
            yield _v("route.width-per-class",
                     "net %s (class %s) has %.2f mm of %.3f mm track on %s, where the class runs at %.3f mm"
                     % (net, cl, L, w, layer, main), nets=(net,), layer=layer, xy=rest[0].start,
                     locked=all(t.locked for t in rest), net_class=cl, width_mm=w, class_width_mm=main,
                     length_mm=round(L, 3))


def _via_layers(c: _Ctx, v):
    """{layer: [tracks of the via's net with an end on the via]}, and whether a pad of the net sits on it."""
    out = collections.defaultdict(list)
    for t in c.tracks_by_net[v.net]:
        if t.layer not in v.layers:
            continue
        for e in (t.start, t.end):
            if math.hypot(e[0] - v.at[0], e[1] - v.at[1]) <= max(v.size / 2, t.width / 2) + 1e-3:
                out[t.layer].append(t)
                break
    pad = any(set(p.layers) & set(v.layers) and pad_hit(p, v.at) for p in c.pads_by_net[v.net])
    return out, pad


def r_via_hop(c: _Ctx):
    info = {}
    for v in c.b.vias:
        if v.net:
            info[id(v)] = _via_layers(c, v)
    done = set()
    for v1 in c.b.vias:
        if id(v1) not in info:
            continue
        lay, pad = info[id(v1)]
        if pad or len(lay) != 2:
            continue
        for B in lay:
            A = next(x for x in lay if x != B)
            if len(lay[B]) != 1:
                continue
            # walk the single chain on B from v1 to wherever it ends
            t, run, L, ok = lay[B][0], [], 0.0, True
            d0 = math.hypot(t.start[0] - v1.at[0], t.start[1] - v1.at[1])
            d1 = math.hypot(t.end[0] - v1.at[0], t.end[1] - v1.at[1])
            far = t.end if d0 <= d1 else t.start
            while True:
                run.append(t)
                L += track_length(t)
                if L > c.o.hop_max_mm:
                    ok = False
                    break
                if c.on_via(v1.net, far, B) is not None or c.on_pad(v1.net, far, B):
                    break
                nxt = [x for x in c.ends[(v1.net, B, rg.key(far))] if x is not t]
                if len(nxt) != 1:
                    ok = False
                    break
                t = nxt[0]
                far = t.end if rg.key(t.start) == rg.key(far) else t.start
            pt = far
            if not ok:
                continue
            v2 = c.on_via(v1.net, pt, B)
            if v2 is None or v2 is v1 or id(v2) not in info:
                continue
            lay2, pad2 = info[id(v2)]
            if pad2 or set(lay2) != {A, B} or len(lay2[B]) != 1:
                continue
            pair = tuple(sorted((id(v1), id(v2))))
            if pair in done:
                continue
            done.add(pair)
            box = _bbox([v1.at, v2.at])
            crossed = {t.net for t in c.b.tracks if t.layer == A and t.net != v1.net
                       and _overlap(box, _bbox([t.start, t.end])) and rg.segs_cross(v1.at, v2.at, t.start, t.end)}
            if not crossed:
                continue
            yield _v("route.via-hop",
                     "net %s leaves %s for %.2f mm on %s through two vias at (%.3f, %.3f) and (%.3f, %.3f) to cross "
                     "%d other net(s) (%s): route it on one layer, or move the crossing net"
                     % (v1.net, A, L, B, v1.at[0], v1.at[1], v2.at[0], v2.at[1], len(crossed),
                        ", ".join(sorted(crossed)[:3])), nets=(v1.net,), layer=B, xy=v1.at,
                     locked=v1.locked or v2.locked or any(t.locked for t in run), crossed=sorted(crossed),
                     run_mm=round(L, 3))


def plane_nets(b: Board):
    """Nets with a pour on an inner layer or a power layer: their SMD pads reach the plane through a via."""
    inner = set(b.copper[1:-1])
    return {z.net for z in b.zones if z.net and not z.keepout
            and any(L in inner or b.layer_type.get(L) == "power" for L in z.layers)}


def r_plane_pad(c: _Ctx):
    planes = plane_nets(c.b)
    for p in c.b.pads:
        if p.net not in planes or p.kind != "smd" or len(p.layers) != 1:
            continue
        L = p.layers[0]
        if any(L in v.layers and pad_hit(p, v.at) for v in c.vias_by_net[p.net]):
            continue                                         # via in pad
        if any(L in z.layers and not z.keepout and rg.point_in_poly(p.at, z.poly)
               for z in c.b.zones if z.net == p.net):
            continue                                         # joined to its own pour on the pad's layer
        start = [t for t in c.tracks_by_net[p.net] if t.layer == L
                 and (pad_hit(p, t.start, t.width / 2) or pad_hit(p, t.end, t.width / 2))]
        found, seen, todo = False, set(), list(start)
        while todo and not found:
            t = todo.pop()
            if id(t) in seen:
                continue
            seen.add(id(t))
            for e in (t.start, t.end):
                if c.on_via(p.net, e, L) is not None or any(
                        q.kind == "thru_hole" and pad_hit(q, e) for q in c.pads_by_net[p.net] if L in q.layers):
                    found = True
                    break
                other = c.on_pad(p.net, e, L, t.width / 2)
                if other is not None and other is not p:
                    continue                                 # the stub ran into another pad: not this pad's own
                todo.extend(x for x in c.ends[(p.net, L, rg.key(e))] if id(x) not in seen)
        if found:
            continue
        why = ("has no track or via at all" if not start else
               "reaches no via without passing another pad first")
        yield _v("route.plane-pad-via",
                 "pad %s.%s on plane net %s %s: give it its own stub and via to the plane (tools/stitch_pads.py) %s"
                 % (p.ref, p.num, p.net, why, _where(L, p.at)), nets=(p.net,), refs=(p.ref,),
                 pins=("%s.%s" % (p.ref, p.num),), layer=L, xy=p.at,
                 fix={"action": "stitch_pads", "pads": "%s.%s" % (p.ref, p.num)})


def r_through_pour(c: _Ctx):
    for z in c.b.zones:
        if z.keepout or not z.net or any(fnmatch.fnmatchcase(z.net, g) for g in c.o.pour_skip):
            continue
        box = _bbox(z.poly)
        for L in z.layers:
            inside = collections.defaultdict(lambda: [0.0, None, False])
            for t in c.b.tracks:
                if t.layer != L or not t.net or t.net == z.net or not _overlap(box, _bbox([t.start, t.end])):
                    continue
                n = rg.length_inside(t.start, t.end, z.poly)
                if n > 0:
                    acc = inside[t.net]
                    acc[0] += n
                    acc[1] = acc[1] or t.start
                    acc[2] = acc[2] or t.locked
            for net, (n, xy, locked) in sorted(inside.items()):
                if n > c.o.notch_mm:
                    yield _v("route.track-through-pour",
                             "net %s runs %.1f mm inside the %s pour on %s, from (%.3f, %.3f): it splits or notches the "
                             "pour; route it on another layer or round the pour"
                             % (net, n, z.net, L, xy[0], xy[1]), nets=(net, z.net), layer=L, xy=xy, locked=locked,
                             pour_net=z.net, inside_mm=round(n, 2))


def _routing_gap(c: _Ctx, name, p):
    tab = dict(getattr(c.o.routing, "pair_gap_mm", {}) or {}) if c.o.routing else {}
    cls = c.b.net_class(p)
    for k in (name, cls, cls.lower(), "default"):
        if k in tab:
            return tab[k]
    return None


def r_pair_exit(c: _Ctx):
    for name, (pn, nn) in sorted(c.pairs().items()):
        gap = _routing_gap(c, name, pn)
        for a in c.pads_by_net[pn]:
            for bpad in c.pads_by_net[nn]:
                if a.ref != bpad.ref or math.hypot(a.at[0] - bpad.at[0], a.at[1] - bpad.at[1]) > c.o.fine_pitch_mm:
                    continue
                for L in set(a.layers) & set(bpad.layers):
                    ea = [t for t in c.tracks_by_net[pn] if t.layer == L and (pad_hit(a, t.start) or pad_hit(a, t.end))]
                    eb = [t for t in c.tracks_by_net[nn] if t.layer == L
                          and (pad_hit(bpad, t.start) or pad_hit(bpad, t.end))]
                    for ta in ea:
                        for tb in eb:
                            g = _parallel_gap(ta, tb)
                            if g is None:
                                continue
                            if gap is not None and abs(g - gap) <= max(c.o.gap_tol_mm, c.o.gap_tol_frac * gap):
                                continue
                            yield _v("route.pair-exit",
                                     "pair %s leaves %s pads %s/%s in parallel at a %.3f mm gap (%s) %s: start one "
                                     "exit at 45 degrees inside its pad, then couple at the rule gap"
                                     % (name, a.ref, a.num, bpad.num, g,
                                        "declared %.3f mm" % gap if gap is not None else "no gap declared",
                                        _where(L, ta.start)), nets=(pn, nn), refs=(a.ref,), layer=L, xy=ta.start,
                                     locked=ta.locked or tb.locked, gap_mm=round(g, 4), declared_gap_mm=gap)


def _parallel_gap(ta, tb, min_overlap=0.05):
    """Edge-to-edge gap of two parallel segments that overlap along their direction, else None."""
    ux, uy = ta.end[0] - ta.start[0], ta.end[1] - ta.start[1]
    vx, vy = tb.end[0] - tb.start[0], tb.end[1] - tb.start[1]
    ang = rg.angle_between((ux, uy), (vx, vy))
    if ang is None or min(ang, 180 - ang) > 1.0:
        return None
    n = math.hypot(ux, uy)
    ux, uy = ux / n, uy / n
    pa = sorted((0.0, n))
    pb = sorted(((tb.start[0] - ta.start[0]) * ux + (tb.start[1] - ta.start[1]) * uy,
                 (tb.end[0] - ta.start[0]) * ux + (tb.end[1] - ta.start[1]) * uy))
    if min(pa[1], pb[1]) - max(pa[0], pb[0]) < min_overlap:
        return None
    d = abs((tb.start[0] - ta.start[0]) * -uy + (tb.start[1] - ta.start[1]) * ux)
    return d - (ta.width + tb.width) / 2


def r_pair_skew(c: _Ctx):
    from bdgen.layout.lengthmatch import pair_tolerance
    for name, (pn, nn) in sorted(c.pairs().items()):
        lp, ln = c.net_length(pn), c.net_length(nn)
        if not lp or not ln:
            continue
        tol, src = pair_tolerance(name, c.b.net_class(pn), c.o.routing)
        if tol is None:
            continue
        skew = abs(lp - ln)
        if skew > tol + 1e-6:
            yield _v("route.pair-skew", "pair %s: %s %.3f mm, %s %.3f mm, skew %.3f mm over %.3f mm (%s)"
                     % (name, pn, lp, nn, ln, skew, tol, src), nets=(pn, nn), skew_mm=round(skew, 4),
                     tolerance_mm=tol, fix={"action": "length_tune", "tool": "tools/length_tune.py"})


def r_pair_gap(c: _Ctx, step=0.1):
    for name, (pn, nn) in sorted(c.pairs().items()):
        gap = _routing_gap(c, name, pn)
        if gap is None:
            continue
        tol = max(c.o.gap_tol_mm, c.o.gap_tol_frac * gap)
        ns = c.tracks_by_net[nn]
        off, worst, first, locked = 0.0, None, None, False
        for t in c.tracks_by_net[pn]:
            near = [u for u in ns if u.layer == t.layer]
            if not near:
                continue
            L = track_length(t)
            k = max(1, int(math.ceil(L / step)))
            for i in range(k):
                f = (i + 0.5) / k
                q = (t.start[0] + f * (t.end[0] - t.start[0]), t.start[1] + f * (t.end[1] - t.start[1]))
                u = min(near, key=lambda u: rg.seg_point_dist(u.start, u.end, q))
                half = (t.width + u.width) / 2
                g = rg.seg_point_dist(u.start, u.end, q) - half
                if g > 1.5 * gap + 0.05:                 # not coupled here (breakout, or apart)
                    continue
                if abs(g - gap) > tol:
                    off += L / k
                    locked = locked or t.locked or u.locked
                    if worst is None or abs(g - gap) > abs(worst - gap):
                        worst = g
                    first = first or (q, t.layer)
        if off > c.o.gap_min_off_mm:
            yield _v("route.pair-gap", "pair %s: %.2f mm of its coupled length is off the declared %.3f mm gap "
                     "(worst %.3f mm), first %s" % (name, off, gap, worst, _where(first[1], first[0])),
                     nets=(pn, nn), layer=first[1], xy=first[0], locked=locked, off_mm=round(off, 3),
                     worst_gap_mm=round(worst, 4), declared_gap_mm=gap)


def r_length_group(c: _Ctx):
    from bdgen.layout.lengthmatch import group_members
    pairs = c.pairs()
    pair_of = {x: name for name, pn in pairs.items() for x in pn}
    for g in getattr(c.o.routing, "length_groups", ()) or ():
        lengths, unrouted = {}, []
        for kind, m in group_members(g, c.b.nets(), pair_of):
            nets = pairs[m] if kind == "pair" else (m,)
            ls = [c.net_length(n) for n in nets]
            if not all(ls):
                unrouted.append(m)
                continue
            lengths[m] = sum(ls) / len(ls)
        if len(lengths) < 2:
            continue
        lo, hi = min(lengths, key=lengths.get), max(lengths, key=lengths.get)
        spread = lengths[hi] - lengths[lo]
        if spread > g.tolerance_mm + 1e-6:
            yield _v("route.length-group", "length group %s: spread %.3f mm over its %.3f mm tolerance (longest %s "
                     "%.3f mm, shortest %s %.3f mm)%s" % (g.name, spread, g.tolerance_mm, hi, lengths[hi], lo,
                                                         lengths[lo], "; not routed: " + ", ".join(unrouted)
                                                         if unrouted else ""),
                     nets=(hi, lo), group=g.name, spread_mm=round(spread, 4), tolerance_mm=g.tolerance_mm,
                     fix={"action": "length_tune", "tool": "tools/length_tune.py"})


def r_outer_run(c: _Ctx):
    inner_sig = [L for L in c.b.copper[1:-1] if c.b.layer_type.get(L) in ("signal", "mixed")
                 or any(t.layer == L for t in c.b.tracks)]
    if not inner_sig:
        return                                               # a two-layer board: the outer layers are all there is
    groups = collections.defaultdict(list)
    for t in c.b.tracks:
        if t.layer in c.b.outer and t.net and not any(fnmatch.fnmatchcase(t.net, g) for g in c.o.power_nets):
            groups[(t.net, t.layer)].append(t)
    for (net, L), ts in sorted(groups.items()):
        for run in rg.touch_runs(ts):
            ln = sum(track_length(ts[i]) for i in run)
            if ln > c.o.outer_max_mm:
                xy = ts[min(run)].start
                yield _v("route.outer-run", "net %s runs %.1f mm on outer layer %s from (%.3f, %.3f), over %.1f mm: "
                         "move the run to an inner layer (tools/move_inside.py)"
                         % (net, ln, L, xy[0], xy[1], c.o.outer_max_mm), nets=(net,), layer=L, xy=xy,
                         locked=any(ts[i].locked for i in run), length_mm=round(ln, 2),
                         fix={"action": "move_inside", "tool": "tools/move_inside.py"})


def stitch_pitch_mm(max_freq_ghz, er_eff=4.0, fraction=20.0):
    """lambda / fraction in the dielectric, lambda = c / (f sqrt(er_eff)) (knowledge/routing_practice.md)."""
    return C_MM_PER_NS / (max_freq_ghz * math.sqrt(er_eff)) / fraction


def r_stitch(c: _Ctx):
    st = dict(getattr(c.o.routing, "stitching", {}) or {}) if c.o.routing else {}
    f = st.get("max_freq_ghz")
    if not f:
        return
    pitch = stitch_pitch_mm(float(f), float(st.get("er_eff", 4.0)))
    globs = tuple(st.get("nets") or ("GND*",))
    by = collections.defaultdict(list)
    for v in c.b.vias:
        if v.net and any(fnmatch.fnmatchcase(v.net, g) for g in globs):
            lay, pad = _via_layers(c, v)
            if not lay and not pad:
                by[v.net].append(v)
    for net, vs in sorted(by.items()):
        if len(vs) < 2:
            continue
        order = sorted(vs, key=lambda v: v.at[0])
        for i, v in enumerate(order):
            best = math.inf
            for j in range(i - 1, -1, -1):
                if v.at[0] - order[j].at[0] >= best:
                    break
                best = min(best, math.hypot(v.at[0] - order[j].at[0], v.at[1] - order[j].at[1]))
            for j in range(i + 1, len(order)):
                if order[j].at[0] - v.at[0] >= best:
                    break
                best = min(best, math.hypot(v.at[0] - order[j].at[0], v.at[1] - order[j].at[1]))
            if best > pitch:
                yield _v("route.stitch-pitch", "stitching via of %s at (%.3f, %.3f): nearest stitching via %.2f mm "
                         "away, over lambda/20 = %.2f mm at %g GHz" % (net, v.at[0], v.at[1], best, pitch, float(f)),
                         nets=(net,), xy=v.at, locked=v.locked, nearest_mm=round(best, 3), pitch_mm=round(pitch, 3))


#: id -> (function, description, needs a declaration)
RULES = {
    "route.jog": (lambda c: r_style(c, "route.jog"), STYLE["jog"][1].replace("%.3f", "<0.25"), False),
    "route.odd-angle": (lambda c: r_style(c, "route.odd-angle"), "segment off 0/45/90", False),
    "route.acute-corner": (lambda c: r_style(c, "route.acute-corner"), "acute corner", False),
    "route.right-angle-corner": (lambda c: r_style(c, "route.right-angle-corner"), "unmitred 90-degree corner", False),
    "route.redundant-track": (r_redundant, "zero-length or duplicate segment", False),
    "route.width-per-class": (r_width, "one track width per net class and layer", False),
    "route.via-hop": (r_via_hop, "via pair hopping other tracks", False),
    "route.plane-pad-via": (r_plane_pad, "SMD plane-net pad with its own via", False),
    "route.track-through-pour": (r_through_pour, "signal track through another net's pour", False),
    "route.pair-exit": (r_pair_exit, "fine-pitch pair exits in parallel", False),
    "route.pair-skew": (r_pair_skew, "intra-pair skew within the declared tolerance", True),
    "route.pair-gap": (r_pair_gap, "pair gap at the declared gap", True),
    "route.length-group": (r_length_group, "length group within its tolerance", True),
    "route.outer-run": (r_outer_run, "outer-layer signal runs up to 5 mm", False),
    "route.stitch-pitch": (r_stitch, "stitching pitch under lambda/20", True),
}


def _declared(rule, opts):
    r = opts.routing
    if r is None:
        return False
    if rule == "route.pair-skew":
        return bool(getattr(r, "pair_skew_mm", None) or getattr(r, "delay_ps_per_mm", 0)
                    or any(g.pair_skew_mm is not None for g in getattr(r, "length_groups", ())))
    if rule == "route.pair-gap":
        return bool(getattr(r, "pair_gap_mm", None))
    if rule == "route.length-group":
        return bool(getattr(r, "length_groups", None))
    if rule == "route.stitch-pitch":
        return bool((getattr(r, "stitching", None) or {}).get("max_freq_ghz"))
    return True


def check(board: Board, opts: Options = None) -> Report:
    """Run the practice rules on a loaded board. Rules that need a declaration the requirements do not make are
    listed in ``skipped_rules``."""
    opts = opts or Options()
    c = _Ctx(board, opts)
    rep = Report(design=os.path.basename(board.path) or "board")
    for rid, (fn, _desc, needs) in RULES.items():
        if (opts.rules and rid not in opts.rules) or rid in opts.exclude:
            continue
        if needs and not _declared(rid, opts):
            rep.skipped_rules.append(rid)
            continue
        rep.checked_rules.append(rid)
        try:
            for v in fn(c) or ():
                v.data.setdefault("path", board.path.replace("\\", "/"))
                rep.violations.append(v)
        except Exception as exc:                          # a broken rule must not hide the rest
            rep.violations.append(Violation(rid, Severity.WARNING, "rule raised %s: %s" % (type(exc).__name__, exc)))
    return rep


def check_board(pcb_path, opts: Options = None) -> Report:
    return check(load(pcb_path), opts)


# ------------------------------------------------------------------------------------------------ waivers

def waiver_matches(w, v) -> bool:
    """A practice waiver (``bdgen.verify.Waiver`` with ``type`` = rule id) covers a violation when the rule matches
    and, if it names refs or net globs, the violation involves one of them."""
    if w.type != v.rule:
        return False
    if w.refs and not set(w.refs) & set(v.refs):
        return False
    nets = getattr(w, "nets", ()) or ()
    if nets and not any(fnmatch.fnmatchcase(n, g) for n in v.nets for g in nets):
        return False
    return True


def apply_waivers(rep: Report, waivers) -> dict:
    """Take the waived findings out of ``rep`` and say what happened, as the DRC waivers do: a waiver is a bound and
    a reason. A waiver with no reason is refused; one whose count is exceeded waives nothing (every finding it would
    cover stays reported, so the growth is seen). Returns ``{"waived": {rule: n}, "over_budget": {rule: [n, max]},
    "refused": [why]}``."""
    out = {"waived": {}, "over_budget": {}, "refused": []}
    ws = [w for w in waivers or () if str(getattr(w, "type", "")).startswith("route.")]
    keep = list(rep.violations)
    for w in ws:
        if not str(w.reason or "").strip():
            out["refused"].append("waiver for %s has no reason" % w.type)
            continue
        hit = [v for v in keep if waiver_matches(w, v)]
        if len(hit) > w.max_count:
            out["over_budget"][w.type] = [len(hit), w.max_count]
            continue
        if hit:
            out["waived"][w.type] = out["waived"].get(w.type, 0) + len(hit)
            ids = {id(v) for v in hit}
            keep = [v for v in keep if id(v) not in ids]
    rep.violations = keep
    return out


def load_waivers(path):
    """Waivers from a TOML file: ``[[waiver]]`` tables with ``type`` (rule id), ``max_count``, ``reason`` and
    optional ``refs`` and ``nets`` (globs)."""
    import tomllib
    from bdgen.verify import Waiver
    with open(path, "rb") as fh:
        doc = tomllib.load(fh)
    return [Waiver(str(w["type"]), int(w.get("max_count", 0)), str(w.get("reason", "")),
                   refs=tuple(w.get("refs", ())), nets=tuple(w.get("nets", ()))) for w in doc.get("waiver", [])]


def summary(rep: Report) -> dict:
    """``{rule: {"count", "locked"}}`` over the findings, every rule run listed (0 included)."""
    out = {r: {"count": 0, "locked": 0} for r in rep.checked_rules}
    for v in rep.violations:
        s = out.setdefault(v.rule, {"count": 0, "locked": 0})
        s["count"] += 1
        s["locked"] += 1 if v.data.get("locked") else 0
    return out
