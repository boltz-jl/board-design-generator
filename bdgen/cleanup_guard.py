"""What a route clean-up edit may not do, checked on the board before and after it, and a per-net revert.

Plain Python (no KiCad): both boards are read as S-expressions, so every clean-up tool (``tools/tidy_routes.py``,
``redraw45.py``, ``angle_fix.py``, ``octi_reroute.py``, ``rm_dangling.py``) runs it on its own output, and the fixer
guard (:mod:`bdgen.fixers`) runs it before KiCad's DRC. A clean-up step tidies; it never changes what is connected,
what was locked, how a pair is coupled or how long a matched net is. Checked on every net whose copper or fill
changed (knowledge/routing_practice.md, "Guards a route tidier needs"):

``opens``        the net's pads and fills fall into more connected pieces than before (a near-T junction pulled
                 apart, a dangling-looking track at a T removed). Connection follows KiCad's rule: an item's anchor
                 (track end, via or pad centre) within the other item's copper, grown by half the item's own width;
                 a saved zone fill joins what lies in it.
``locked``       a locked track, arc or via of the net was moved or removed, or locked copper was added
``pair-coupling`` a declared pair (``routing.pairs`` or ``*_P``/``*_N``) lost more than ``coupled_drop_mm`` of the
                 length it runs at its gap (the declared ``routing.pair_gap_mm``, else the gap it was routed at)
``pair-skew``    a pair's length difference over its declared tolerance (``routing.pair_skew_mm``, its length
                 group's ``pair_skew_mm``), or, with none declared, grown by more than ``skew_slack_mm``; a skew
                 already over before may not grow
``length-group`` a length group's spread over its ``tolerance_mm`` (or, if it was over before, grown): a
                 serpentine straightened by a tidy pass shows here
``footprint``    a footprint was changed: no clean-up tool may do that; the whole edit is undone

:func:`enforce` reverts the nets with a problem: their tracks, arcs and vias in the output are replaced by the
input's, byte for byte. A net whose new copper comes within ``clearance_mm`` of copper put back is reverted too,
so a revert never creates a clearance error. Both halves of a pair, and the changed members of a length group,
are reverted together. Zone fills are left as the tool wrote them: refill (or run DRC with ``--refill-zones``).

    from bdgen import cleanup_guard as cg
    rep = cg.enforce("in.kicad_pcb", "out.kicad_pcb")      # out.kicad_pcb rewritten when a net is reverted
    print(cg.text(rep))
"""
from __future__ import annotations

import collections
import fnmatch
import json
import math
import os
import re
from dataclasses import dataclass, field

from bdgen import pcb_diff
from bdgen import route_rules as rr
from bdgen import routegeo as rg

COPPER = ("segment", "arc", "via")


@dataclass
class Options:
    #: the requirements' ``routing:`` section (:class:`bdgen.layout.constraints.RoutingRules`), or None
    routing: object = None
    clearance_mm: float = 0.2           # new copper this close to copper put back reverts its net too
    coupled_drop_mm: float = 0.2        # coupled length a pair may lose
    gap_tol_mm: float = 0.02            # a sample within max(this, gap_tol_frac x gap) of the pair gap is coupled
    gap_tol_frac: float = 0.10
    skew_slack_mm: float = 0.05         # skew growth allowed on a pair with no declared tolerance
    checks: tuple = ("opens", "locked", "pair-coupling", "pair-skew", "length-group", "footprint")


@dataclass
class Problem:
    kind: str
    nets: tuple
    message: str

    def to_dict(self):
        return {"kind": self.kind, "nets": list(self.nets), "message": self.message}


# ------------------------------------------------------------------------------------------- reading a board

def _spans(text):
    """[(head, start, end)] of the top-level nodes of a kicad_pcb text (end exclusive)."""
    out, depth, i, n, start, head = [], 0, 0, len(text), None, None
    while i < n:
        ch = text[i]
        if ch == '"':
            i += 1
            while i < n and text[i] != '"':
                i += 2 if text[i] == "\\" else 1
        elif ch == "(":
            depth += 1
            if depth == 2:
                start = i
                m = re.match(r"\(\s*([^\s()\"]+)", text[i:i + 64])
                head = m.group(1) if m else ""
        elif ch == ")":
            if depth == 2 and start is not None:
                out.append((head, start, i + 1))
                start = None
            depth -= 1
        i += 1
    return out


@dataclass
class Snap:
    """One board: its copper read for the checks, and the text of each copper node by net."""
    path: str
    text: str
    board: object
    nets: dict                                    # net code -> name (older files); {} for KiCad 10 names
    copper: dict = field(default_factory=dict)    # net -> [(sig, locked, node text, (start, end), geometry)]
    fills: dict = field(default_factory=dict)     # net -> signature of its zones' fills
    footprints: list = field(default_factory=list)


def _node_net(node, nets):
    c = pcb_diff._child(node, "net")
    if c is None or len(c) < 2:
        return ""
    if len(c) > 2:
        return str(c[2])
    v = str(c[1])
    return nets.get(v, "" if v == "0" else v) if isinstance(c[1], pcb_diff.Atom) else v


def _node_geom(node, copper):
    """[(layers, a, c, half width)] of one segment, arc (its two chords) or via node."""
    h = pcb_diff._head(node)
    if h == "via":
        lc = pcb_diff._child(node, "layers")
        span = rr._layers_of([str(n) for n in lc[1:]] if lc else ["F.Cu", "B.Cu"], copper)
        if len(span) == 2 and copper:
            span = tuple(copper[copper.index(span[0]):copper.index(span[1]) + 1])
        at = rr._xy(node, "at")
        return [(set(span), at, at, rr._f(node, "size", default=0.0) / 2)] if at else []
    lc = pcb_diff._child(node, "layer")
    L = str(lc[1]) if lc is not None else ""
    a, m, c = rr._xy(node, "start"), rr._xy(node, "mid"), rr._xy(node, "end")
    hw = rr._f(node, "width", default=0.0) / 2
    if not a or not c:
        return []
    return [({L}, a, m, hw), ({L}, m, c, hw)] if m else [({L}, a, c, hw)]


def snap(path, text=None) -> Snap:
    if text is None:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    root = pcb_diff.parse(text)
    nets = {str(n[1]): str(n[2]) for n in pcb_diff._children(root, "net") if len(n) >= 3}
    s = Snap(path, text, rr.load(path, text=text), nets)
    spans = [sp for sp in _spans(text)]
    nodes = [x for x in root[1:] if pcb_diff._head(x) is not None]
    if len(nodes) != len(spans):                   # should not happen: the scanner and the parser disagree
        raise ValueError("%s: could not split the board into its top-level items" % path)
    fills = collections.defaultdict(list)
    for node, (head, a, e) in zip(nodes, spans):
        h = pcb_diff._head(node)
        if h in COPPER:
            net = _node_net(node, nets)
            s.copper.setdefault(net, []).append((pcb_diff._sig(node, nets), pcb_diff.is_locked(node), text[a:e],
                                                 (a, e), _node_geom(node, s.board.copper)))
        elif h == "zone":
            nn = pcb_diff._child(node, "net_name")
            net = str(nn[1]) if nn is not None and len(nn) > 1 else _node_net(node, nets)
            fills[net].append(pcb_diff._sig([c for c in node if pcb_diff._head(c) in pcb_diff.FILL_NODES], nets))
    s.fills = {k: "|".join(sorted(v)) for k, v in fills.items()}
    # parts as their pads (where, how big, which net, which layers): KiCad rewrites a footprint's text on every
    # save (fields, defaults), so the node itself is no measure of whether a part moved
    s.footprints = sorted((p.ref, p.num, p.net, round(p.at[0], 4), round(p.at[1], 4), round(p.angle, 2),
                           tuple(round(v, 4) for v in p.size), p.layers) for p in s.board.pads)
    return s


# ------------------------------------------------------------------------------------------------ connectivity

class _UF:
    def __init__(self, n):
        self.p = list(range(n))

    def find(self, i):
        while self.p[i] != i:
            self.p[i] = self.p[self.p[i]]
            i = self.p[i]
        return i

    def union(self, a, b):
        a, b = self.find(a), self.find(b)
        if a != b:
            self.p[a] = b


def _poly_dist(p, poly):
    best = float("inf")
    for i in range(len(poly)):
        best = min(best, rg.seg_point_dist(poly[i - 1], poly[i], p))
    return best


def _bb(pts, grow=0.0):
    return (min(p[0] for p in pts) - grow, min(p[1] for p in pts) - grow,
            max(p[0] for p in pts) + grow, max(p[1] for p in pts) + grow)


def _in_bb(p, bb):
    return bb[0] <= p[0] <= bb[2] and bb[1] <= p[1] <= bb[3]


def _seg_hit(chords):
    return lambda p, r: any(rg.seg_point_dist(a, c, p) <= hw + r + 1e-6 for a, c, hw in chords)


def _by_net(board):
    """{net: {"tracks", "vias", "pads", "zones"}}, built once per board."""
    idx = getattr(board, "_cg_index", None)
    if idx is None:
        idx = collections.defaultdict(lambda: {"tracks": [], "vias": [], "pads": [], "zones": []})
        for t in board.tracks + board.arcs:
            idx[t.net]["tracks"].append(t)
        for v in board.vias:
            idx[v.net]["vias"].append(v)
        for p in board.pads:
            idx[p.net]["pads"].append(p)
        for z in board.zones:
            idx[z.net]["zones"].append(z)
        board._cg_index = idx
    return idx


def islands(board, net) -> int:
    """How many connected pieces the net's pads and zone fills are in, joined by its tracks, arcs and vias. Copper
    that reaches no pad and no fill (a floating stub or via) is debris, not a piece: KiCad's dangling checks report
    it, and removing it is no open."""
    items = []              # (kind, layers, anchors [(pt, acc)], hit(pt, r), bbox, extra)
    mine = _by_net(board)[net]
    for t in mine["tracks"]:
        hw = t.width / 2
        chords = [(t.start, t.mid, hw), (t.mid, t.end, hw)] if t.mid else [(t.start, t.end, hw)]
        pts = [t.start, t.end] + ([t.mid] if t.mid else [])
        items.append(("t", {t.layer}, [(t.start, hw), (t.end, hw)], _seg_hit(chords), _bb(pts, hw), None))
    for v in mine["vias"]:
        r0 = v.size / 2
        items.append(("v", set(v.layers), [(v.at, r0)],
                      lambda p, r, c=v.at, r0=r0: math.hypot(p[0] - c[0], p[1] - c[1]) <= r0 + r + 1e-6,
                      _bb([v.at], r0), None))
    for pd in mine["pads"]:
        ext = max(pd.size) / 2 * 1.5 + 0.01
        items.append(("p", set(pd.layers), [(pd.at, 0.0)], lambda p, r, pd=pd: rr.pad_hit(pd, p, r + 2e-6),
                      _bb([pd.at], ext), pd))
    nitem = len(items)
    for z in mine["zones"]:
        if z.keepout:
            continue
        for L, ring in z.fills:
            bb = _bb(ring)
            items.append(("z", {L}, [], lambda p, r, ring=ring, bb=bb: _in_bb(p, (bb[0] - r, bb[1] - r, bb[2] + r,
                                                                                  bb[3] + r))
                          and (rg.point_in_poly(p, ring) or _poly_dist(p, ring) <= r + 1e-6), bb, ring))
    uf = _UF(len(items))
    G = 1.0
    grid = collections.defaultdict(list)

    def cells(it):
        bb = it[4]
        for L in it[1]:
            for gx in range(int(math.floor(bb[0] / G)), int(math.floor(bb[2] / G)) + 1):
                for gy in range(int(math.floor(bb[1] / G)), int(math.floor(bb[3] / G)) + 1):
                    yield (L, gx, gy)
    for i, it in enumerate(items[:nitem]):
        for c in cells(it):
            grid[c].append(i)
    for i, it in enumerate(items[:nitem]):
        seen = set()
        for c in cells(it):
            for j in grid[c]:
                if j <= i or j in seen:
                    continue
                seen.add(j)
                o = items[j]
                if uf.find(i) != uf.find(j) and it[1] & o[1] and (any(o[3](p, acc) for p, acc in it[2])
                                                                  or any(it[3](p, acc) for p, acc in o[2])):
                    uf.union(i, j)
    # zone fills: an anchor inside the fill; a pad whose copper the fill reaches (thermal spokes end on its edge)
    for zi in range(nitem, len(items)):
        z = items[zi]
        L, zbb, ring = next(iter(z[1])), z[4], z[5]
        for i, it in enumerate(items[:nitem]):
            ibb = it[4]
            if L not in it[1] or ibb[2] < zbb[0] or ibb[0] > zbb[2] or ibb[3] < zbb[1] or ibb[1] > zbb[3]:
                continue
            hit = any(z[3](p, acc) for p, acc in it[2])
            if not hit and it[0] == "p":
                hit = any(_in_bb(q, ibb) and it[3](q, 0.001) for q in ring)
            if hit:
                uf.union(i, zi)
    return len({uf.find(i) for i, it in enumerate(items) if it[0] in ("p", "z")})


# ------------------------------------------------------------------------------------------- pairs and lengths

def pairs(net_names, routing=None) -> dict:
    """``{name: (p, n)}``: pairs the requirements declare (``routing.pairs``) and ``*_P``/``*_N`` nets whose
    partner exists (the rule of bdgen.layout.pairs.inventory, without the netlist tags a board does not carry)."""
    have, out, taken = set(net_names), {}, set()
    for p, n in (getattr(routing, "pairs", ()) or ()) if routing else ():
        if p in have and n in have and p not in taken and n not in taken:
            i = 0
            while i < min(len(p), len(n)) and p[i] == n[i]:
                i += 1
            out[p[:i].rstrip("_+-") or "%s/%s" % (p, n)] = (p, n)
            taken.update((p, n))
    for p in sorted(have):
        if p.endswith("_P") and p not in taken and p[:-2] + "_N" in have and p[:-2] + "_N" not in taken:
            out[p[:-2]] = (p, p[:-2] + "_N")
            taken.update(out[p[:-2]])
    return out


def pair_nets(path, routing=None) -> set:
    """Every net that is half of a declared pair on the board at ``path`` (for tools that leave pairs alone)."""
    b = rr.load(path)
    return {x for pn in pairs(b.nets(), routing).values() for x in pn}


def net_length(board, net):
    return sum(rr.track_length(t) for t in _by_net(board)[net]["tracks"])


def _gaps(board, pn, nn, step=0.1):
    """[(gap, length)] samples along the P half: edge-to-edge distance to the nearest N track on its layer."""
    out = []
    ns = collections.defaultdict(list)
    for u in board.tracks:
        if u.net == nn:
            ns[u.layer].append(u)
    for t in board.tracks:
        if t.net != pn or not ns.get(t.layer):
            continue
        L = rr.track_length(t)
        k = max(1, int(math.ceil(L / step)))
        for i in range(k):
            f = (i + 0.5) / k
            q = (t.start[0] + f * (t.end[0] - t.start[0]), t.start[1] + f * (t.end[1] - t.start[1]))
            u = min(ns[t.layer], key=lambda u: rg.seg_point_dist(u.start, u.end, q))
            out.append((rg.seg_point_dist(u.start, u.end, q) - (t.width + u.width) / 2, L / k))
    return out


def _ref_gap(samples):
    """The gap a pair was routed at: the most common gap (to 5 um) of its samples under 1 mm, by length."""
    hist = collections.Counter()
    for g, w in samples:
        if g < 1.0:
            hist[round(g / 0.005) * 0.005] += w
    return max(hist, key=hist.get) if hist else None


def _declared_gap(board, name, pn, routing):
    tab = dict(getattr(routing, "pair_gap_mm", {}) or {}) if routing else {}
    cls = board.net_class(pn)
    for k in (name, cls, cls.lower(), "default"):
        if k in tab:
            return tab[k]
    return None


def coupled_length(samples, gap, o: Options):
    tol = max(o.gap_tol_mm, o.gap_tol_frac * gap)
    return sum(w for g, w in samples if abs(g - gap) <= tol)


# ---------------------------------------------------------------------------------------------------- checks

def _changed_nets(a: Snap, b: Snap):
    out = set()
    for net in set(a.copper) | set(b.copper):
        if sorted(x[0] for x in a.copper.get(net, ())) != sorted(x[0] for x in b.copper.get(net, ())):
            out.add(net)
    for net in set(a.fills) | set(b.fills):
        if a.fills.get(net) != b.fills.get(net):
            out.add(net)
    out.discard("")
    return out


def check(a: Snap, b: Snap, o: Options = None):
    """Problems of the edit a -> b, on the nets it changed."""
    o = o or Options()
    probs = []
    changed = _changed_nets(a, b)
    if "footprint" in o.checks and sorted(a.footprints) != sorted(b.footprints):
        probs.append(Problem("footprint", (), "a footprint was changed, added or removed: a clean-up step may "
                             "not touch parts; the whole edit is undone"))
    for net in sorted(changed):
        if "locked" in o.checks:
            la = collections.Counter(x[0] for x in a.copper.get(net, ()) if x[1])
            lb = collections.Counter(x[0] for x in b.copper.get(net, ()) if x[1])
            allb = collections.Counter(x[0] for x in b.copper.get(net, ()))
            gone = sum((la - allb).values())
            new = sum((lb - la).values())
            if gone or new:
                probs.append(Problem("locked", (net,), "net %s: %d locked item(s) moved or removed%s" % (
                    net, gone, ", %d locked item(s) added" % (new - gone) if new > gone else "")))
        if "opens" in o.checks:
            ia, ib = islands(a.board, net), islands(b.board, net)
            if ib > ia:
                probs.append(Problem("opens", (net,), "net %s: its pads and fills are in %d connected piece(s), "
                                     "were in %d (a junction opened)" % (net, ib, ia)))
    names = a.board.nets() | b.board.nets()
    prs = pairs(names, o.routing)
    pair_of = {x: nm for nm, pn in prs.items() for x in pn}
    for nm, (pn, nn) in sorted(prs.items()):
        if pn not in changed and nn not in changed:
            continue
        if "pair-coupling" in o.checks:
            sa, sb = _gaps(a.board, pn, nn), _gaps(b.board, pn, nn)
            gap = _declared_gap(a.board, nm, pn, o.routing)
            gap = gap if gap is not None else _ref_gap(sa)
            if gap is not None:
                ca, cb = coupled_length(sa, gap, o), coupled_length(sb, gap, o)
                if cb < ca - o.coupled_drop_mm:
                    probs.append(Problem("pair-coupling", (pn, nn), "pair %s: runs %.2f mm at its %.3f mm gap, was "
                                         "%.2f mm (re-drawn apart)" % (nm, cb, gap, ca)))
        if "pair-skew" in o.checks:
            lpa, lna, lpb, lnb = (net_length(a.board, pn), net_length(a.board, nn), net_length(b.board, pn),
                                  net_length(b.board, nn))
            if lpa and lna and lpb and lnb:
                ska, skb = abs(lpa - lna), abs(lpb - lnb)
                tol, src = _pair_tol(a.board, nm, pn, o.routing)
                lim = max(tol, ska) if tol is not None else ska + o.skew_slack_mm
                if skb > lim + 1e-6:
                    probs.append(Problem("pair-skew", (pn, nn), "pair %s: skew %.3f mm, was %.3f mm (%s)" % (
                        nm, skb, ska, "tolerance %.3f mm, %s" % (tol, src) if tol is not None
                        else "no tolerance declared: may grow %.3f mm" % o.skew_slack_mm)))
    if "length-group" in o.checks and o.routing is not None:
        from bdgen.layout.lengthmatch import group_members
        for g in getattr(o.routing, "length_groups", ()) or ():
            mem = group_members(g, names, pair_of)
            nets_of = {m: (prs[m] if kind == "pair" else (m,)) for kind, m in mem}
            if not any(x in changed for ns in nets_of.values() for x in ns):
                continue

            def spread(board):
                ls = {}
                for m, ns in nets_of.items():
                    v = [net_length(board, x) for x in ns]
                    if all(v):
                        ls[m] = sum(v) / len(v)
                return (max(ls.values()) - min(ls.values())) if len(ls) >= 2 else 0.0
            spa, spb = spread(a.board), spread(b.board)
            if spb > max(g.tolerance_mm, spa) + 1e-6:
                hit = tuple(sorted(x for ns in nets_of.values() for x in ns if x in changed))
                probs.append(Problem("length-group", hit, "length group %s: spread %.3f mm, was %.3f mm, tolerance "
                                     "%.3f mm" % (g.name, spb, spa, g.tolerance_mm)))
    return probs


def _pair_tol(board, name, pn, routing):
    if routing is None:
        return None, "none declared"
    from bdgen.layout.lengthmatch import pair_tolerance
    group = None
    for g in getattr(routing, "length_groups", ()) or ():
        if g.pair_skew_mm is not None and (pn in g.nets or any(fnmatch.fnmatchcase(pn, m) for m in g.match)):
            group = g
            break
    return pair_tolerance(name, board.net_class(pn), routing, group)


def check_files(before, after, o: Options = None):
    return check(snap(before), snap(after), o)


# ---------------------------------------------------------------------------------------------------- revert

def _net_ref(after: Snap, net):
    """How the after board names a net in a copper node: ``(net CODE)`` with a net table, else ``(net "NAME")``."""
    if after.nets:
        code = next((c for c, n in after.nets.items() if n == net), None)
        return "(net %s)" % code if code is not None else None
    return '(net "%s")' % net.replace("\\", "\\\\").replace('"', '\\"')


def _with_net(node_text, ref):
    return re.sub(r'\(net\s+(?:"(?:[^"\\]|\\.)*"|[^\s()]+)(?:\s+"(?:[^"\\]|\\.)*")?\s*\)', lambda m: ref, node_text,
                  count=1)


def _sig_geom(sn: Snap, net, sigs):
    """Geometry of the copper nodes of ``net`` whose signature is in ``sigs``."""
    return [g for x in sn.copper.get(net, ()) if x[0] in sigs for g in x[4]]


def revert(a: Snap, b: Snap, nets) -> str:
    """The after board's text with the copper of ``nets`` put back as it is in the before board."""
    drop = []
    for net in nets:
        drop += [x[3] for x in b.copper.get(net, ())]
    drop.sort()
    parts, at = [], 0
    for s, e in drop:
        # take the line's leading whitespace and newline with the node
        ls = b.text.rfind("\n", 0, s)
        s2 = ls if ls >= 0 and not b.text[ls + 1:s].strip() else s
        parts.append(b.text[at:s2])
        at = e
    parts.append(b.text[at:])
    text = "".join(parts)
    add = []
    for net in sorted(nets):
        ref = _net_ref(b, net)
        for x in a.copper.get(net, ()):
            add.append("\t" + (_with_net(x[2], ref) if ref else x[2]))
    if add:
        end = text.rstrip().rfind(")")
        text = text[:end].rstrip("\n\t ") + "\n" + "\n".join(add) + "\n" + text[end:]
    return text


def enforce(before, after, o: Options = None, out=None, report=None):
    """Check the edit before -> after; revert the nets with a problem (and the nets whose new copper would crowd
    what is put back), write the result to ``out`` (default: ``after``). Returns a report dict."""
    o = o or Options()
    a, b = snap(before), snap(after)
    probs = check(a, b, o)
    rep = {"before": str(before), "after": str(after), "problems": [p.to_dict() for p in probs], "reverted": [],
           "crowded": [], "undone": False}
    out = out or after
    if not probs:
        if str(out) != str(after):
            with open(out, "w", encoding="utf-8", newline="") as fh:
                fh.write(b.text)
        _write_report(rep, report)
        return rep
    if any(p.kind == "footprint" for p in probs):
        rep["undone"] = True
        with open(out, "w", encoding="utf-8", newline="") as fh:
            fh.write(a.text)
        _write_report(rep, report)
        return rep
    nets = {n for p in probs for n in p.nets}
    changed = _changed_nets(a, b)
    crowd = set()
    while True:                                   # a reverted net's old copper may now sit too close to new copper
        back = []
        for net in nets:
            ia = collections.Counter(x[0] for x in a.copper.get(net, ()))
            ib = collections.Counter(x[0] for x in b.copper.get(net, ()))
            back += _sig_geom(a, net, set(ia - ib))
        grew = set()
        for net in sorted(changed - nets):
            ia = collections.Counter(x[0] for x in a.copper.get(net, ()))
            ib = collections.Counter(x[0] for x in b.copper.get(net, ()))
            new = _sig_geom(b, net, set(ib - ia))
            if any(L1 & L2 and rg.seg_seg_dist(p1, q1, p2, q2) < o.clearance_mm + h1 + h2 - 1e-6
                   for L1, p1, q1, h1 in new for L2, p2, q2, h2 in back):
                grew.add(net)
        if not grew:
            break
        nets |= grew
        crowd |= grew
    text = revert(a, b, nets)
    with open(out, "w", encoding="utf-8", newline="") as fh:
        fh.write(text)
    rep["reverted"] = sorted(nets)
    rep["crowded"] = sorted(crowd)
    left = check(a, snap(out, text), o)
    rep["left"] = [p.to_dict() for p in left]
    if left:                                       # cannot happen when the revert is right; never leave it worse
        rep["undone"] = True
        with open(out, "w", encoding="utf-8", newline="") as fh:
            fh.write(a.text)
    _write_report(rep, report)
    return rep


def _write_report(rep, path):
    if path:
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(rep, fh, indent=1)


def text(rep) -> str:
    if not rep["problems"]:
        return "cleanup guard: no net opened, no locked copper moved, pairs and lengths kept"
    lines = ["cleanup guard: %d problem(s)" % len(rep["problems"])]
    lines += ["  " + p["message"] for p in rep["problems"]]
    if rep.get("undone"):
        lines.append("  the whole edit was undone: the output is the input board")
    else:
        lines.append("  reverted net(s): " + ", ".join(rep["reverted"]))
        if rep["crowded"]:
            lines.append("  (of which reverted because their new copper crowded copper put back: %s)"
                         % ", ".join(rep["crowded"]))
    return "\n".join(lines)


# ------------------------------------------------------------------------------------------ for the tools

def load_routing(path):
    """The ``routing:`` section of a layout requirements file: YAML (needs PyYAML) or JSON (the whole requirements
    document, or the routing section alone). KiCad's Python has no PyYAML: give it the JSON form."""
    if not path:
        return None
    from bdgen.layout import spec
    with open(path, encoding="utf-8") as fh:
        raw = fh.read()
    if path.lower().endswith(".json"):
        doc = json.loads(raw)
        if "routing" not in doc:
            doc = {"routing": doc}
        return spec._routing(doc)
    return spec.loads(raw, path)[0].routing


def add_args(ap):
    """The guard's options on a clean-up tool's argument parser."""
    ap.add_argument("--layout-spec", default="", help="layout requirements (YAML, or JSON in KiCad's Python): "
                    "declared pairs, skew tolerances and length groups for the clean-up guard")
    ap.add_argument("--guard-cl", type=float, default=0.2, help="clean-up guard: new copper this close to copper "
                    "put back reverts its net too (mm)")
    ap.add_argument("--no-guard", action="store_true", help="skip the clean-up guard (bdgen/cleanup_guard.py): "
                    "the output may then open nets, move locked copper or break pairs and length budgets")


def run_for_tool(inp, out, args):
    """Run the guard on a tool's output in place; print what it did. Returns the report (None when skipped)."""
    if getattr(args, "no_guard", False):
        print("cleanup guard: skipped (--no-guard)")
        return None
    o = Options(routing=load_routing(getattr(args, "layout_spec", "")), clearance_mm=getattr(args, "guard_cl", 0.2))
    rep = enforce(inp, out, o, report=os.path.splitext(out)[0] + ".guard.json")
    print(text(rep))
    return rep
