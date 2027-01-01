# Check list adapted from studio-edul/pcb-layout-skill references/routing_review.md §1 (MIT); THIRD_PARTY_NOTICES.md.
"""Post-route power audit: what a routed board can pass DRC with but a reviewer would flag.

Run with KiCad's bundled Python (it has pcbnew):

    "<KiCad install>/bin/python.exe" -X utf8 tools/power_audit.py BOARD.kicad_pcb [options]

Categories (each printed with its count; `--show CATEGORY` lists the items with coordinates in mm):

power at signal width      a track segment of a power net (--power) narrower than --min-power-width.
power neck-down            (information) the same, but either a piece of at most 1 mm into a pad narrower than
                           --min-power-width (a fine-pitch pin cannot take a wider track), or a piece lying wholly
                           inside the pad field of a grid array (necks between balls).
power via small drill      a via of a power net whose drill is under --min-power-drill.
ground daisy-chain         an SMD ground pad (--gnd) of a power part (--power-parts) whose track, followed on the
                           pad's layer, reaches an SMD ground pad of another part before it reaches a via (or a
                           plated hole) within --own-via mm of track, measured from the pad's bounding box. The
                           item names both pads.
ground pad no own via      the same pads with no via within --own-via mm of track and no other pad in the way (a pad
                           joined only through a pour on another fill island is reported here too: check it)
                           (the nearest via is farther along the track, or there is none within 25 mm).
                           A pad has its own via when any of these holds: a via's ring touches the pad (via in
                           pad); a ground zone fill on the pad's layer covers the pad centre and a ground via
                           whose position that fill also covers lies within --own-via mm of the pad's bounding
                           box; a via is reached along the pad's own track within --own-via mm (pads of the same
                           part on the way are passed through, and a via in them counts). Pads with neither track
                           nor zone are left to DRC (unconnected).
track under connector      a track on the connector's own side whose copper enters the connector's courtyard
                           (--connectors), net not on any of the connector's pads.
via under connector        a via inside the courtyard, net not on any of the connector's pads.
fan-out under connector    (information) the same for the connector's own nets: fan-out under the shell.
via on foreign pad         a via whose ring overlaps a pad of another net on a layer the via is on.
via between pads           a via inside the bounding box of one footprint's pads and closer than --pad-gap mm
                           (ring edge to pad edge) to two of its pads, at least one of them of another net (a
                           ground via between two ground pins is not counted), lying in the gap between those
                           two (its foot on the line of their centres between them, off that line by at most
                           half the wider pad's narrow side: a via beside a pad row is not counted). Grid arrays (BGA-like footprints: at least
                           3 rows and 3 columns of pads, half or more of the grid filled) are skipped: dog-bone
                           vias between balls are normal there.
via in own pad             (information) a via whose centre lies in a pad of its own net (via-in-pad).
detour                     a net with exactly two pads whose routed track length (all its tracks and arcs) is more
                           than --detour times the straight distance between the pad centres and more than 2 mm.

Options:
    --power GLOBS          power nets (default "+*,GND*,VDD*,VCC*,*VTT*", as tools/route_audit.py)
    --min-power-width MM   (0.3)
    --min-power-drill MM   (0.3)
    --gnd GLOBS            ground nets (default "GND*")
    --power-parts GLOBS    references of the parts whose ground pads need their own via (default "U*,C*,D*,Q*,L*,F*")
    --own-via MM           (1.0)
    --connectors GLOBS     (default "J*,P*,USB*")
    --pad-gap MM           (0.2)
    --detour X             (3.0)
    --no-fill              use the zone fills saved in the board instead of refilling
    --show CATEGORIES      print the items of these categories (names as printed, comma-separated, or "all")
    --n N                  how many items to print (40)
    --fail-on CATS         comma-separated categories: exit 1 when any of them is non-zero (a gate). Otherwise
                           the exit status is 0 whatever is found.

Net names are matched by their last path element (as route_audit.py does). Lengths and coordinates are in mm.
"""
import argparse
import collections
import fnmatch
import heapq
import math
import sys

import pcbnew

CATS = ["power at signal width", "power neck-down", "power via small drill", "ground daisy-chain", "ground pad no own via",
        "track under connector", "via under connector", "fan-out under connector", "via on foreign pad",
        "via between pads", "via in own pad", "detour"]
NECK_MAX = 1.0      # longest piece counted as a neck-down into a narrow pad (mm)
SEARCH_MAX = 25.0   # how far along the track the ground search follows before giving up (mm)

ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
ap.add_argument("board")
ap.add_argument("--power", default="+*,GND*,VDD*,VCC*,*VTT*")
ap.add_argument("--min-power-width", type=float, default=0.3)
ap.add_argument("--min-power-drill", type=float, default=0.3)
ap.add_argument("--gnd", default="GND*")
ap.add_argument("--power-parts", default="U*,C*,D*,Q*,L*,F*")
ap.add_argument("--own-via", type=float, default=1.0)
ap.add_argument("--connectors", default="J*,P*,USB*")
ap.add_argument("--pad-gap", type=float, default=0.2)
ap.add_argument("--detour", type=float, default=3.0)
ap.add_argument("--no-fill", action="store_true")
ap.add_argument("--show", default="")
ap.add_argument("--n", type=int, default=40)
ap.add_argument("--fail-on", default="")
A = ap.parse_args()
SHOW = CATS if A.show == "all" else [c.strip() for c in A.show.split(",") if c.strip()]
for c in [c.strip() for c in A.fail_on.split(",") if c.strip()] + SHOW:
    if c not in CATS:
        print("unknown category %r; categories: %s" % (c, ", ".join(CATS)), file=sys.stderr)
        sys.exit(2)                                     # 2: usage error; 1 is a --fail-on gate failure

M, F = pcbnew.ToMM, pcbnew.FromMM
b = pcbnew.LoadBoard(A.board)
if not A.no_fill:
    pcbnew.ZONE_FILLER(b).Fill(b.Zones())
sn = lambda o: str(o.GetNetname()).split("/")[-1]
globs = lambda s: [g.strip() for g in s.split(",") if g.strip()]
match = lambda name, gs: any(fnmatch.fnmatchcase(name, g) for g in gs)
PG, GG, PPG, CG = globs(A.power), globs(A.gnd), globs(A.power_parts), globs(A.connectors)
XY = lambda p: (M(p.x), M(p.y))
V2 = lambda xy: pcbnew.VECTOR2I(F(xy[0]), F(xy[1]))
R3 = lambda xy: (round(xy[0], 3), round(xy[1], 3))
CU = [L for L in range(pcbnew.PCB_LAYER_ID_COUNT) if pcbnew.IsCopperLayer(L)]
LN = lambda L: str(b.GetLayerName(L))

tracks = [t for t in b.GetTracks() if t.GetClass() in ("PCB_TRACK", "PCB_ARC")]
vias = [t for t in b.GetTracks() if t.GetClass() == "PCB_VIA"]
fps = list(b.GetFootprints())
pads = [p for f in fps for p in f.Pads()]
issues = {c: [] for c in CATS}


class Grid:
    """bounding boxes (mm) in 1 mm cells, for neighbour queries"""

    def __init__(self, cell=1.0):
        self.c, self.d = cell, collections.defaultdict(list)

    def add(self, obj, x0, y0, x1, y1):
        c = self.c
        for i in range(int(math.floor(x0 / c)), int(math.floor(x1 / c)) + 1):
            for j in range(int(math.floor(y0 / c)), int(math.floor(y1 / c)) + 1):
                self.d[(i, j)].append(obj)

    def near(self, x, y, r):
        c, seen = self.c, set()
        for i in range(int(math.floor((x - r) / c)), int(math.floor((x + r) / c)) + 1):
            for j in range(int(math.floor((y - r) / c)), int(math.floor((y + r) / c)) + 1):
                for o in self.d.get((i, j), ()):
                    if id(o) not in seen:
                        seen.add(id(o))
                        yield o


def uid(o):
    """a stable key: SWIG gives a new proxy object (and id) on every call"""
    return o.m_Uuid.AsString()


def bbox_mm(item):
    bb = item.GetBoundingBox()
    return M(bb.GetX()), M(bb.GetY()), M(bb.GetRight()), M(bb.GetBottom())


def box_dist(bx, xy):
    dx = max(bx[0] - xy[0], 0, xy[0] - bx[2])
    dy = max(bx[1] - xy[1], 0, xy[1] - bx[3])
    return math.hypot(dx, dy)


def seg_dist(p, a, c):
    """distance from p to segment a-c and the distance along it from a to the foot point"""
    dx, dy = c[0] - a[0], c[1] - a[1]
    L2 = dx * dx + dy * dy
    u = 0.0 if L2 == 0 else max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / L2))
    q = (a[0] + u * dx, a[1] + u * dy)
    return math.dist(p, q), u * math.sqrt(L2)


def via_r(v, L=None):
    # always with a layer (KiCad 10 asserts on GetWidth() without one); a buried via is sized on its own top layer
    return M(v.GetWidth(L if L is not None else v.TopLayer())) / 2


def is_smd(p):
    return p.GetAttribute() == pcbnew.PAD_ATTRIB_SMD


def has_hole(p):
    return p.GetAttribute() in (pcbnew.PAD_ATTRIB_PTH,) and p.GetDrillSizeX() > 0


def pad_layers(p):
    return [L for L in CU if p.IsOnLayer(L)]


def pad_name(p):
    return "%s.%s" % (p.GetParentFootprint().GetReference(), p.GetNumber())


padgrid = Grid()
padbox = {}
for p in pads:
    bx = bbox_mm(p)
    padbox[uid(p)] = bx
    padgrid.add(p, *bx)
viagrid = Grid()
for v in vias:
    x, y = XY(v.GetPosition())
    r = via_r(v)
    viagrid.add(v, x - r, y - r, x + r, y + r)

print("footprints", len(fps), "pads", len(pads), "tracks", len(tracks), "vias", len(vias), "zones", len(list(b.Zones())))

def grid_array(f):
    ps = [XY(p.GetPosition()) for p in f.Pads()]
    xs, ys = {round(x, 2) for x, _ in ps}, {round(y, 2) for _, y in ps}
    return len(xs) >= 3 and len(ys) >= 3 and len(ps) >= 0.5 * len(xs) * len(ys)


fpbox, arrays = {}, set()
for f in fps:
    bs = [padbox[uid(p)] for p in f.Pads()]
    if bs:
        fpbox[uid(f)] = (min(x[0] for x in bs), min(x[1] for x in bs), max(x[2] for x in bs), max(x[3] for x in bs))
    if grid_array(f):
        arrays.add(uid(f))
afp = [fpbox[k] for k in arrays if k in fpbox]

# ------------------------------------------------------------------ 1. power at signal width, small power vias


def neck_down(t, a, c):
    """a short piece into a pad narrower than the minimum width, or a piece inside a grid array's pad field"""
    if all(any(bx[0] <= e[0] <= bx[2] and bx[1] <= e[1] <= bx[3] for bx in afp) for e in (a, c)):
        return True
    if math.dist(a, c) > NECK_MAX:
        return False
    for e in (a, c):
        for p in padgrid.near(e[0], e[1], 0.01):
            bx = padbox[uid(p)]
            if min(bx[2] - bx[0], bx[3] - bx[1]) < A.min_power_width and p.IsOnLayer(t.GetLayer()) \
                    and p.HitTest(V2(e), F(M(t.GetWidth()) / 2)):
                return True
    return False


for t in tracks:
    n = sn(t)
    if match(n, PG) and M(t.GetWidth()) < A.min_power_width - 1e-6:
        a, c = XY(t.GetStart()), XY(t.GetEnd())
        item = (n, LN(t.GetLayer()), round(M(t.GetWidth()), 3), R3(a), R3(c), round(M(t.GetLength()), 2))
        issues["power neck-down" if neck_down(t, a, c) else "power at signal width"].append(item)
for v in vias:
    n = sn(v)
    if match(n, PG) and M(v.GetDrillValue()) < A.min_power_drill - 1e-6:
        issues["power via small drill"].append((n, R3(XY(v.GetPosition())), round(M(v.GetDrillValue()), 3)))
issues["power at signal width"].sort(key=lambda x: x[2])

# ------------------------------------------------------------------ 2. ground returns
gzones = [z for z in b.Zones() if not z.GetIsRuleArea() and match(sn(z), GG)]
gtracks = collections.defaultdict(list)   # (net, layer) -> [(a, c, width)]
for t in tracks:
    if match(sn(t), GG):
        gtracks[(sn(t), t.GetLayer())].append((XY(t.GetStart()), XY(t.GetEnd()), M(t.GetWidth()), M(t.GetLength())))
holes = collections.defaultdict(list)     # net -> [(xy, r, item)]: vias and plated through pads
for v in vias:
    if match(sn(v), GG):
        holes[sn(v)].append((XY(v.GetPosition()), via_r(v), v))
for p in pads:
    if match(sn(p), GG) and has_hole(p):
        holes[sn(p)].append((XY(p.GetPosition()), max(M(p.GetSizeX()), M(p.GetSizeY())) / 2, p))
holegrid = Grid()
for net, hs in holes.items():
    for h in hs:
        holegrid.add((net,) + h, h[0][0] - h[1], h[0][1] - h[1], h[0][0] + h[1], h[0][1] + h[1])


def holes_near(net, x, y, r):
    return [h[1:] for h in holegrid.near(x, y, r) if h[0] == net]


graphs = {}


def graph(net, L):
    """nodes and edges of one ground net's track on one layer; a track end on another track's middle joins it"""
    key = (net, L)
    if key in graphs:
        return graphs[key]
    adj = collections.defaultdict(list)
    segs = gtracks.get(key, [])
    sg = Grid()
    for a, c, w, ln in segs:
        ka, kc = R3(a), R3(c)
        adj[ka].append((kc, ln))
        adj[kc].append((ka, ln))
        sg.add((ka, kc, w), min(a[0], c[0]) - w, min(a[1], c[1]) - w, max(a[0], c[0]) + w, max(a[1], c[1]) + w)
    for k in list(adj):
        for ka, kc, w in sg.near(k[0], k[1], 0.01):
            if k in (ka, kc):
                continue
            d, u = seg_dist(k, ka, kc)
            if d <= w / 2 + 1e-3:
                full = math.dist(ka, kc)
                u = min(max(u, 0.0), full)    # no negative weight from rounding (a negative cycle never ends)
                adj[k] += [(ka, u), (kc, full - u)]
                adj[ka].append((k, u))
                adj[kc].append((k, full - u))
    ng = Grid()
    for k in adj:
        ng.add(k, k[0], k[1], k[0], k[1])
    graphs[key] = (adj, ng)
    return graphs[key]


def nodes_in(pad, L, ng):
    bx = padbox[uid(pad)]
    out = []
    for k in ng.near((bx[0] + bx[2]) / 2, (bx[1] + bx[3]) / 2, max(bx[2] - bx[0], bx[3] - bx[1]) / 2 + 0.01):
        if pad.HitTest(V2(k), F(0.001)):
            out.append(k)
    return out


def outside(k, k2, bx):
    """length of the straight piece k-k2 outside box bx, k inside it (Liang-Barsky exit point)"""
    dx, dy = k2[0] - k[0], k2[1] - k[1]
    t = 1.0
    for dd, lo, hi, q in ((dx, bx[0], bx[2], k[0]), (dy, bx[1], bx[3], k[1])):
        if dd > 0:
            t = min(t, (hi - q) / dd)
        elif dd < 0:
            t = min(t, (lo - q) / dd)
    return math.hypot(dx, dy) * (1.0 - max(0.0, t))


def via_touching_pad(pad, net):
    bx = padbox[uid(pad)]
    cx, cy = (bx[0] + bx[2]) / 2, (bx[1] + bx[3]) / 2
    for xy, r, it in holes_near(net, cx, cy, max(bx[2] - bx[0], bx[3] - bx[1]) / 2 + 0.01):
        if uid(it) == uid(pad):
            continue
        if box_dist(bx, xy) <= r + 1e-3 and pad.HitTest(V2(xy), F(r)):
            return True
    return False


for p in pads:
    fp = p.GetParentFootprint()
    net = sn(p)
    if not (is_smd(p) and match(net, GG) and match(fp.GetReference(), PPG)):
        continue
    Ls = pad_layers(p)
    if not Ls:
        continue
    L = Ls[0]
    if via_touching_pad(p, net):
        continue
    bx = padbox[uid(p)]
    pxy = XY(p.GetPosition())
    zoned = False
    ok = False
    for z in gzones:
        if sn(z) == net and z.IsOnLayer(L) and z.HitTestFilledArea(L, p.GetPosition()):
            zoned = True
            for xy, r, it in holes_near(net, pxy[0], pxy[1], A.own_via + max(bx[2] - bx[0], bx[3] - bx[1])):
                if box_dist(bx, xy) <= A.own_via and z.HitTestFilledArea(L, V2(xy)):
                    ok = True
                    break
        if ok:
            break
    if ok:
        continue
    adj, ng = graph(net, L)
    start = nodes_in(p, L, ng)
    if not start and not zoned:
        continue    # unconnected: DRC's job
    dist = {k: 0.0 for k in start}
    heap = [(0.0, k) for k in start]
    found, blocked, passed = None, None, {uid(p)}
    while heap:
        d, k = heapq.heappop(heap)
        if d > dist.get(k, 1e9) + 1e-9 or d > SEARCH_MAX:
            continue
        if any(math.dist(k, xy) <= r + 1e-3 for xy, r, it in holes_near(net, k[0], k[1], 0.01)):
            found = d
            break
        stop = False
        for q in padgrid.near(k[0], k[1], 0.01):
            if uid(q) in passed or sn(q) != net or not q.IsOnLayer(L) or not q.HitTest(V2(k), F(0.001)):
                continue
            if q.GetParentFootprint().GetReference() != fp.GetReference():
                if is_smd(q):
                    blocked = blocked or (d, q, k)
                    stop = True
            else:
                passed.add(uid(q))
                if via_touching_pad(q, net):
                    found = d
                    break
                for k2 in nodes_in(q, L, ng):
                    if d < dist.get(k2, 1e9):
                        dist[k2] = d
                        heapq.heappush(heap, (d, k2))
        if found is not None:
            break
        if stop:
            continue
        for k2, w in adj.get(k, ()):
            nd = d + (outside(k, k2, bx) if d == 0 else w)   # measured from the pad's edge, not its centre
            if nd < dist.get(k2, 1e9):
                dist[k2] = nd
                heapq.heappush(heap, (nd, k2))
    if found is not None and found <= A.own_via:
        continue
    if blocked is not None and (found is None or blocked[0] <= found):
        issues["ground daisy-chain"].append((pad_name(p), net, LN(L), R3(pxy), "via at", "none"
                                             if found is None else round(found, 2), "first reaches",
                                             pad_name(blocked[1]), round(blocked[0], 2)))
    else:
        issues["ground pad no own via"].append((pad_name(p), net, LN(L), R3(pxy), "nearest via along track",
                                                None if found is None else round(found, 2)))

# ------------------------------------------------------------------ 3. copper under connector shells
for f in fps:
    if not match(f.GetReference(), CG):
        continue
    side = f.GetLayer()       # F.Cu or B.Cu
    try:
        f.BuildCourtyardCaches()
    except Exception:
        pass
    cy = f.GetCourtyard(pcbnew.F_CrtYd if side == pcbnew.F_Cu else pcbnew.B_CrtYd)
    if cy is None or cy.OutlineCount() == 0:
        continue
    cb = cy.BBox()
    cbx = (M(cb.GetX()), M(cb.GetY()), M(cb.GetRight()), M(cb.GetBottom()))
    own = {sn(p) for p in f.Pads() if sn(p)}
    inside = lambda xy: cbx[0] <= xy[0] <= cbx[2] and cbx[1] <= xy[1] <= cbx[3] and cy.Contains(V2(xy))
    ref = f.GetReference()
    for t in tracks:
        if t.GetLayer() != side:
            continue
        a, c = XY(t.GetStart()), XY(t.GetEnd())
        if max(a[0], c[0]) < cbx[0] or min(a[0], c[0]) > cbx[2] or max(a[1], c[1]) < cbx[1] or min(a[1], c[1]) > cbx[3]:
            continue
        n = max(1, int(math.dist(a, c) / 0.2))
        if any(inside((a[0] + (c[0] - a[0]) * i / n, a[1] + (c[1] - a[1]) * i / n)) for i in range(n + 1)):
            cat = "fan-out under connector" if sn(t) in own else "track under connector"
            issues[cat].append((ref, sn(t), LN(t.GetLayer()), R3(a), R3(c)))
    for v in vias:
        xy = XY(v.GetPosition())
        if inside(xy):
            cat = "fan-out under connector" if sn(v) in own else "via under connector"
            issues[cat].append((ref, sn(v), R3(xy)))

# ------------------------------------------------------------------ 4. vias in pad rows


def between(xy, p, q):
    """the via centre lies in the gap between pads p and q: its foot on the line of their centres falls between
    them, and it is off that line by no more than half the wider pad's narrow side"""
    a, c = XY(p.GetPosition()), XY(q.GetPosition())
    d, u = seg_dist(xy, a, c)
    L = math.dist(a, c)
    half = max(min(bx[2] - bx[0], bx[3] - bx[1]) for bx in (padbox[uid(p)], padbox[uid(q)])) / 2
    return 0 < u < L and d <= half


for v in vias:
    xy, net = XY(v.GetPosition()), sn(v)
    r = via_r(v)
    in_own, foreign, near = False, None, collections.defaultdict(list)
    for p in padgrid.near(xy[0], xy[1], r + A.pad_gap):
        if not any(v.IsOnLayer(L) for L in pad_layers(p)):
            continue
        if box_dist(padbox[uid(p)], xy) > r + A.pad_gap:
            continue
        if sn(p) == net and p.HitTest(V2(xy), 0):
            in_own = True
            continue
        if sn(p) != net and foreign is None and p.HitTest(V2(xy), F(r)):
            foreign = p
        if p.HitTest(V2(xy), F(r + A.pad_gap)):
            near[uid(p.GetParentFootprint())].append(p)
    if in_own:
        issues["via in own pad"].append((net, R3(xy)))
        continue
    if foreign is not None:
        issues["via on foreign pad"].append((net, R3(xy), pad_name(foreign), sn(foreign)))
        continue
    for fid, ps in near.items():
        if len(ps) < 2 or fid in arrays or box_dist(fpbox[fid], xy) > 0:
            continue
        pair = next(((p, q) for i, p in enumerate(ps) for q in ps[i + 1:]
                     if (sn(p) != net or sn(q) != net) and between(xy, p, q)), None)
        if pair:
            issues["via between pads"].append((net, R3(xy), round(2 * r, 3), "%s, %s" % tuple(map(pad_name, pair))))
            break

# ------------------------------------------------------------------ 5. detours to outlying parts
pads_of = collections.defaultdict(list)
for p in pads:
    if sn(p):
        pads_of[sn(p)].append(p)
tlen, nvia = collections.Counter(), collections.Counter()
for t in tracks:
    tlen[sn(t)] += M(t.GetLength())
for v in vias:
    nvia[sn(v)] += 1
for n, ps in pads_of.items():
    if len(ps) != 2 or tlen[n] <= 0:
        continue
    s = math.dist(XY(ps[0].GetPosition()), XY(ps[1].GetPosition()))
    if tlen[n] > 2.0 and tlen[n] > A.detour * max(s, 1e-6):
        issues["detour"].append((n, pad_name(ps[0]), pad_name(ps[1]), "routed", round(tlen[n], 2), "straight",
                                 round(s, 2), "vias", nvia[n]))
issues["detour"].sort(key=lambda x: -x[4] / max(x[6], 0.01))

for c in CATS:
    print("%-26s %d" % (c, len(issues[c])))
for c in SHOW:
    if len(SHOW) > 1:
        print(c + ":")
    for x in issues[c][:A.n]:
        print("   ", x)
bad = [c for c in globs(A.fail_on) if issues[c]]
if bad:
    print("FAIL:", ", ".join(bad))
    sys.exit(1)
