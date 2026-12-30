"""Carry a changed netlist onto a routed board, keeping its copper.

Run with KiCad's bundled Python (it has pcbnew):

    "<KiCad install>/bin/python.exe" -X utf8 tools/sync_netlist.py BOARD.kicad_pcb NETLIST.net PLACEMENT.csv OUT.kicad_pcb [options]

The update runs in two phases, each in its own process (--phase all, the default, runs both in turn as
child processes; --phase parts or --phase nets runs one):

1. parts: footprints not in the netlist are removed (except references starting with --keep-prefix:
   mounting holes, fiducials, graphics); footprints whose library footprint changed are removed and put back
   from the placement file; parts new in the netlist are added from the placement file (library footprint,
   side, position, rotation). Every library footprint is loaded before the board is edited, one load per
   part: FootprintLoad after board edits failed in KiCad 10, and a copy of one loaded footprint keeps its
   UUIDs (knowledge/kicad_python.md). With --only REFS, only those new parts are added.
   Every part then takes the netlist's value and do-not-populate mark, and the text of the fields it already has
   (part number, manufacturer): until 2026-12-29 parts already on the board kept the old ones.
2. nets: every old net with copper whose pads now belong to other nets is renamed, copper included, to the
   new net most of its pads take (with --prefer-ref REF, the net that part's pad takes wins: a large IC's
   ball keeps its fan-out and route). Nets that still exist keep their name. Pads then get their new nets.
   Conflicts: a track or via touching a pad of another net is cut there (removed); what is left dangling is
   for KiCad's DRC and rm_dangling.py to trim.

Prints every rename, part change and cut. The net map is read before any part is added (GetNetsByName
after adding footprints failed). NETLIST is KiCad's s-expression netlist (kicad-cli sch export netlist).
PLACEMENT.csv has the columns ref, side (T/F or B), x_mm, y_mm, rot_deg (place_new.py writes it).

Afterwards: DRC (expect dangling ends at the cuts, and unrouted connections for new parts), rm_dangling.py,
route the new connections, and compare the pin map with the design's before and after.

Options:
    --phase parts|nets|all    (all)
    --only REFS               add only these new parts (comma-separated)
    --prefer-ref REF          the part whose pad decides a rename
    --keep-prefix LIST        references never removed ("#,MH,REF")
    --libdir DIR              footprint library root holding LIB.pretty (env KICAD10_FOOTPRINT_DIR, else
                              share/kicad/footprints next to this Python)
    --timeout S               per phase, with --phase all (600)
"""
import argparse
import collections
import csv
import os
import subprocess
import sys

ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
ap.add_argument("board")
ap.add_argument("netlist")
ap.add_argument("placement")
ap.add_argument("out")
ap.add_argument("--phase", default="all", choices=["parts", "nets", "all"])
ap.add_argument("--only", default="")
ap.add_argument("--prefer-ref", default="")
ap.add_argument("--keep-prefix", default="#,MH,REF")
ap.add_argument("--libdir", default=os.environ.get("KICAD10_FOOTPRINT_DIR", ""))
ap.add_argument("--timeout", type=int, default=600)
A = ap.parse_args()

if A.phase == "all":
    base = [sys.executable, "-X", "utf8", os.path.abspath(__file__)]
    rest = ["--only", A.only, "--prefer-ref", A.prefer_ref, "--keep-prefix", A.keep_prefix, "--libdir", A.libdir]
    for phase, src in (("parts", A.board), ("nets", A.out)):
        r = subprocess.run(base + [src, A.netlist, A.placement, A.out, "--phase", phase] + rest, timeout=A.timeout)
        if r.returncode: sys.exit(r.returncode)
    sys.exit(0)

import pcbnew  # noqa: E402  (only the child phases need it)

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import netlist_parts  # noqa: E402

find = netlist_parts.find
FIXED = ("Reference", "Value", "Footprint", "Datasheet", "Description")


def parse_netlist(path):
    """KiCad s-expression netlist -> ({ref: (value, footprint)}, {(ref, pin): full net name}, netlist_parts.parts)"""
    tree = netlist_parts.tree(path)
    parts = netlist_parts.parts(tree)
    pad_net = {}
    for n in find(find(tree, "nets")[0], "net"):
        name = find(n, "name")[0][1]
        for nd in find(n, "node"):
            pad_net[(find(nd, "ref")[0][1], find(nd, "pin")[0][1])] = name
    return {r: (p["value"], p["footprint"]) for r, p in parts.items()}, pad_net, parts


def sync_part(f, ref, want):
    """Value, do-not-populate mark, and the text of fields the footprint already has (an old part number would order
    the old part)."""
    if str(f.GetValue()) != want["value"]:
        print("value", ref, f.GetValue(), "->", want["value"]); f.SetValue(want["value"])
    if bool(f.IsDNP()) != want["dnp"]:
        print("do not populate", ref, "->", "yes" if want["dnp"] else "no"); f.SetDNP(want["dnp"])
    for name, text in want["fields"].items():
        if text and name not in FIXED and f.HasField(name) and str(f.GetFieldText(name)) != text:
            print("field", ref, name, f.GetFieldText(name), "->", text); f.SetField(name, text)


libdir = A.libdir or os.path.normpath(os.path.join(os.path.dirname(sys.executable), "..", "share", "kicad", "footprints"))
b = pcbnew.LoadBoard(A.board)
F = pcbnew.FromMM
comps, pad_net, parts = parse_netlist(A.netlist)
place = {r["ref"]: r for r in csv.DictReader(open(A.placement, encoding="utf-8"))}
short = lambda n: str(n).split("/")[-1]
KEEP = tuple(p for p in A.keep_prefix.split(",") if p)
ONLY = set(A.only.split(",")) if A.only else None
nets_by_name = {str(k): v for k, v in b.GetNetsByName().items()}      # before any part is added
fps = {str(f.GetReference()): f for f in b.GetFootprints()}

if A.phase == "parts":
    need = {}
    for ref, (val, fpid) in comps.items():          # library footprints first, one load per part
        f = fps.get(ref)
        if (f is None or (fpid and str(f.GetFPIDAsString()).split(":")[-1] != fpid.split(":")[-1])) and fpid and (ONLY is None or ref in ONLY or f is not None):
            lib, name = fpid.split(":")
            need[ref] = pcbnew.FootprintLoad(os.path.join(libdir, lib + ".pretty"), name)
            if need[ref] is None: sys.exit(f"footprint {fpid} not found under {libdir!r} (--libdir)")
    for ref, f in list(fps.items()):
        if ref not in comps and not ref.startswith(KEEP):
            if any(p.GetNumber() for p in f.Pads()):
                print("remove part", ref); b.Remove(f); del fps[ref]
    for ref, (val, fpid) in comps.items():
        f = fps.get(ref)
        if f is not None and fpid and str(f.GetFPIDAsString()).split(":")[-1] != fpid.split(":")[-1]:
            print("footprint change", ref, f.GetFPIDAsString(), "->", fpid); b.Remove(f); del fps[ref]; f = None
        if f is None:
            if ONLY is not None and ref not in ONLY: continue
            r = place.get(ref)
            if r is None: print("NO PLACEMENT for new part", ref); continue
            if ref not in need: print("NO FOOTPRINT for new part", ref); continue
            nf = need[ref]
            nf.SetParent(b); nf.SetReference(ref); nf.SetValue(val)
            if r["side"].upper() == "B": nf.Flip(nf.GetPosition(), pcbnew.FLIP_DIRECTION_TOP_BOTTOM)
            nf.SetOrientationDegrees(float(r["rot_deg"])); nf.SetPosition(pcbnew.VECTOR2I(F(float(r["x_mm"])), F(float(r["y_mm"]))))
            b.Add(nf); fps[ref] = nf
            print("add part", ref, fpid, r["side"], r["x_mm"], r["y_mm"], r["rot_deg"])
        sync_part(f if f is not None else nf, ref, parts[ref])
    b.Save(A.out); print("parts phase saved")
    sys.exit(0)


# ---- nets phase: renames
def netobj(name):
    if name not in nets_by_name:
        ni = pcbnew.NETINFO_ITEM(b, name); b.Add(ni); nets_by_name[name] = ni
    return nets_by_name[name]


new_names = set(pad_net.values())
old_pads = collections.defaultdict(list)
for ref, f in fps.items():
    for p in f.Pads():
        if p.GetNetname(): old_pads[str(p.GetNetname())].append((ref, str(p.GetNumber())))
copper = collections.defaultdict(list)
for t in b.GetTracks(): copper[str(t.GetNetname())].append(t)
rename = {}
for old, pads in old_pads.items():
    if old in new_names or not copper.get(old): continue
    targets = collections.Counter(pad_net.get(pd) for pd in pads if pad_net.get(pd))
    if not targets: continue
    pref = [pad_net[pd] for pd in pads if A.prefer_ref and pd[0] == A.prefer_ref and pd in pad_net]
    rename[old] = pref[0] if pref else targets.most_common(1)[0][0]
for old, tgt in rename.items():
    n = netobj(tgt)
    for t in copper[old]: t.SetNet(n)
    print(f"rename {short(old)} -> {short(tgt)} ({len(copper[old])} copper items)")

# pads
for ref, f in fps.items():
    for p in f.Pads():
        nn = pad_net.get((ref, str(p.GetNumber())))
        if nn is None:
            if p.GetNetname(): p.SetNet(netobj(""))  # unconnected in the new netlist
            continue
        if str(p.GetNetname()) != nn: p.SetNet(netobj(nn))

# conflicts: copper of one net touching a pad of another
cut = 0
padlist = [(ref, p) for ref, f in fps.items() for p in f.Pads()]
CUL = [l for l in range(pcbnew.PCB_LAYER_ID_COUNT) if pcbnew.IsCopperLayer(l)]
for t in list(b.GetTracks()):
    tn = str(t.GetNetname())
    for ref, p in padlist:
        if str(p.GetNetname()) == tn: continue
        if not p.GetBoundingBox().Intersects(t.GetBoundingBox()): continue
        hit = False
        for L in ((t.GetLayer(),) if t.GetClass() != "PCB_VIA" else [l for l in CUL if t.IsOnLayer(l)]):
            if p.IsOnLayer(L) and p.GetEffectiveShape(L).Collide(t.GetEffectiveShape(L), 0): hit = True; break
        if hit:
            print(f"cut {t.GetClass()[4:].lower()} {short(tn)} at {ref}.{p.GetNumber()} ({short(p.GetNetname())})"); b.Remove(t); cut += 1; break
print("cuts", cut)
b.Save(A.out)
