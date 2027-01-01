"""Completion-routing tools on small synthetic boards, run with KiCad's Python: tools/hop_router.py (--bga-via,
--report ends, --rip-power), tools/fanout_stuck.py (fan-out and the unused-fan-out remover), tools/fanout_rip.py
(fan-out through movable copper, --via-in-pad, neck stubs), tools/move_reroute.py (moving blocking two-pad parts)
and tools/length_tune.py (--pair). Each board is a few parts on a 40 x 30 mm outline; each run takes seconds."""
import json
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _kicad_python():
    try:
        from bdgen.backends.kicad import find_python
        return find_python()
    except Exception:
        return None


KPY = _kicad_python()


def _kpy_has_numpy():
    if KPY is None:
        return False
    import subprocess
    return subprocess.run([str(KPY), "-c", "import numpy"], capture_output=True).returncode == 0


pytestmark = [pytest.mark.skipif(KPY is None, reason="KiCad's Python not found"),
              pytest.mark.skipif(not _kpy_has_numpy(), reason="KiCad's Python has no numpy (hop_router needs it)")]

LAYERS2 = '(layers (0 "F.Cu" signal) (2 "B.Cu" signal) (25 "Edge.Cuts" user) (31 "F.CrtYd" user))'


PRO = {"board": {"design_settings": {"rules": {"min_clearance": 0.1, "min_track_width": 0.1,
                                                "min_hole_clearance": 0.25, "min_hole_to_hole": 0.25,
                                                "min_copper_edge_clearance": 0.3, "min_via_diameter": 0.3,
                                                "min_through_hole_diameter": 0.15, "min_via_annular_width": 0.05}}},
       "net_settings": {"classes": [{"name": "Default", "clearance": 0.1, "track_width": 0.1, "via_diameter": 0.6,
                                     "via_drill": 0.3}]}}


def drc(path):
    """violation counts by type from kicad-cli's DRC (errors only, zones refilled), and the unconnected count"""
    from bdgen.backends.kicad import find_cli
    rep = Path(str(path) + ".drc.json")
    subprocess.run([find_cli(), "pcb", "drc", "--format", "json", "--severity-error", "--refill-zones", "-o",
                    str(rep), str(path)], capture_output=True, text=True, timeout=120)
    d = json.loads(rep.read_text(encoding="utf-8"))
    out = {}
    for v in d["violations"]:
        out[v["type"]] = out.get(v["type"], 0) + 1
    return out, len(d.get("unconnected_items", []))


def no_new_drc(src, out):
    (b, _), (a, _) = drc(src), drc(out)
    worse = {k: (b.get(k, 0), v) for k, v in a.items() if v > b.get(k, 0)}
    assert not worse, worse


def board(tmp_path, nets, items, name="b", w=40, h=30, layers=LAYERS2, pro=None):
    nl = " ".join('(net %d "%s")' % (i + 1, n) for i, n in enumerate(nets))
    text = ('(kicad_pcb (version 20241229) (generator "test")\n (general (thickness 1.6))\n %s\n (net 0 "") %s\n'
            ' (gr_rect (start 0 0) (end %g %g) (layer "Edge.Cuts") (stroke (width 0.1) (type solid)))\n %s\n)\n'
            % (layers, nl, w, h, "\n ".join(items)))
    p = tmp_path / ("%s.kicad_pcb" % name)
    p.write_text(text, encoding="utf-8")
    (tmp_path / ("%s.kicad_pro" % name)).write_text(json.dumps(pro or PRO), encoding="utf-8")
    return p


def netref(nets, n):
    return '(net %d "%s")' % (nets.index(n) + 1, n)


def smd(nets, num, x, y, net, size=0.6, shape="rect", layer="F.Cu"):
    return '(pad "%s" smd %s (at %g %g) (size %g %g) (layers "%s") %s)' % (num, shape, x, y, size, size, layer,
                                                                           netref(nets, net))


def tht(nets, num, x, y, net, size=1.2, drill=0.6):
    return '(pad "%s" thru_hole circle (at %g %g) (size %g %g) (drill %g) (layers "*.Cu") %s)' % (
        num, x, y, size, size, drill, netref(nets, net))


def fp(ref, x, y, pads, crtyd=None):
    cy = ""
    if crtyd:
        cy = '(fp_rect (start %g %g) (end %g %g) (stroke (width 0.05) (type solid)) (layer "F.CrtYd"))' % (
            -crtyd, -crtyd, crtyd, crtyd)
    return '(footprint "X" (layer "F.Cu") (at %g %g) (property "Reference" "%s") %s %s)' % (
        x, y, ref, cy, " ".join(pads))


def seg(nets, x0, y0, x1, y1, net, w=0.25, layer="F.Cu", locked=False):
    return '(segment (start %g %g) (end %g %g) (width %g) (layer "%s")%s %s)' % (
        x0, y0, x1, y1, w, layer, " (locked yes)" if locked else "", netref(nets, net).replace(' "%s"' % net, ""))


def via(nets, x, y, net, d=0.6, h=0.3, locked=False):
    return '(via (at %g %g) (size %g) (drill %g) (layers "F.Cu" "B.Cu")%s %s)' % (
        x, y, d, h, " (locked yes)" if locked else "", netref(nets, net).replace(' "%s"' % net, ""))


def run(tool, *args, timeout=240):
    r = subprocess.run([KPY, "-X", "utf8", "-u", str(ROOT / "tools" / tool), *map(str, args)], capture_output=True,
                       text=True, timeout=timeout)
    return r


def items_of(path):
    """(tracks, vias) of a board as plain tuples, read by KiCad"""
    code = ("import pcbnew,sys,json;b=pcbnew.LoadBoard(sys.argv[1]);T=pcbnew.ToMM;out={'t':[],'v':[],'open':0}\n"
            "for t in b.GetTracks():\n"
            " n=t.GetNetname()\n"
            " if t.GetClass()=='PCB_VIA':out['v'].append([n,T(t.GetPosition().x),T(t.GetPosition().y),"
            "T(t.GetWidth(pcbnew.F_Cu)),T(t.GetDrillValue()),t.IsLocked()])\n"
            " else:out['t'].append([n,b.GetLayerName(t.GetLayer()),T(t.GetStart().x),T(t.GetStart().y),"
            "T(t.GetEnd().x),T(t.GetEnd().y),T(t.GetWidth()),t.IsLocked()])\n"
            "b.BuildConnectivity();out['open']=b.GetConnectivity().GetUnconnectedCount(False)\n"
            "print(json.dumps(out))")
    r = subprocess.run([KPY, "-X", "utf8", "-c", code, str(path)], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout.strip().splitlines()[-1])


# ------------------------------------------------------------------------------------------------ hop_router

def bga_board(tmp_path):
    """U1: a 5 x 5 field of 0.85 mm pads at 1 mm pitch (gaps 0.15 mm: nothing passes on F.Cu), courtyard 3 mm; the
    centre pad is SIG, the pad east of it is missing (a pocket a small via fits in); R1 on B.Cu 15 mm away"""
    nets = ["SIG", "OTHER"]
    pads = []
    num = 1
    for i in range(-2, 3):
        for j in range(-2, 3):
            if (i, j) == (0, 1):
                continue
            pads.append(smd(nets, num, j, i, "SIG" if (i, j) == (0, 0) else "OTHER", size=0.85))
            num += 1
    u1 = fp("U1", 15, 15, pads, crtyd=3)
    r1 = fp("R1", 30, 15, [smd(nets, 1, 0, 0, "SIG", layer="B.Cu")])
    return board(tmp_path, nets, [u1, r1], name="bga")


def test_hop_router_bga_via_lets_a_pin_in_a_bga_field_escape(tmp_path):
    src = bga_board(tmp_path)
    common = ["--layers", "F.Cu,B.Cu", "--vias", "--via", "0.8/0.4", "--bga", "U1", "--bga-width", "0.1",
              "--bga-clearance", "0.1", "--no-fill"]
    out1, rep1 = tmp_path / "o1.kicad_pcb", tmp_path / "r1.json"
    r = run("hop_router.py", src, out1, *common, "--report", rep1)
    assert r.returncode == 0, r.stdout + r.stderr
    rows = json.loads(rep1.read_text(encoding="utf-8"))["results"]
    sig = [x for x in rows if x["net"] == "SIG"]
    assert sig and not sig[0]["result"].startswith("closed")
    # the report names both ends: which pad, which layer, and that U1's pad has no via to escape by
    ends = {sig[0]["a"]["pad"], sig[0]["b"]["pad"]}
    assert ends == {"U1.13", "R1.1"}, sig[0]
    u1end = sig[0]["a"] if sig[0]["a"]["pad"] == "U1.13" else sig[0]["b"]
    assert u1end["layer"] == ["F.Cu"] and u1end["escape"] is False
    assert abs(u1end["x"] - 15) < 1e-6 and abs(u1end["y"] - 15) < 1e-6
    assert sig[0]["reason"] in ("boxed in", "walled in", "no path"), sig[0]
    assert "blocked" in sig[0]

    out2 = tmp_path / "o2.kicad_pcb"
    r = run("hop_router.py", src, out2, *common, "--bga-via", "0.3/0.15")
    assert r.returncode == 0, r.stdout + r.stderr
    got = items_of(out2)
    assert got["open"] == 0, r.stdout
    vias = [v for v in got["v"] if v[0] == "SIG"]
    assert vias and all(abs(v[3] - 0.3) < 1e-6 and abs(v[4] - 0.15) < 1e-6 for v in vias)
    assert any(12 <= v[1] <= 18 and 12 <= v[2] <= 18 for v in vias)        # inside the courtyard
    no_new_drc(src, out2)


def rip_board(tmp_path):
    """SIG from A (5, 15) to B (25, 15) on F.Cu only; +5V's unlocked copper walls F.Cu from edge to edge: a track from
    P1 down to a via pair at y 14.6 and 15.4 (joined on B.Cu), and on to P2. Only taking up the power copper
    lets SIG through; +5V's pads are through-hole, so it can be re-laid on B.Cu."""
    nets = ["SIG", "+5V"]
    items = [fp("A", 5, 15, [smd(nets, 1, 0, 0, "SIG")]), fp("B", 25, 15, [smd(nets, 1, 0, 0, "SIG")]),
             fp("P1", 15, 1.0, [tht(nets, 1, 0, 0, "+5V")]), fp("P2", 15, 29.0, [tht(nets, 1, 0, 0, "+5V")]),
             seg(nets, 15, 1.0, 15, 14.6, "+5V"), via(nets, 15, 14.6, "+5V"),
             seg(nets, 15, 14.6, 15, 15.4, "+5V", layer="B.Cu"), via(nets, 15, 15.4, "+5V"),
             seg(nets, 15, 15.4, 15, 29.0, "+5V")]
    return board(tmp_path, nets, items, name="rip")


def test_hop_router_rip_power_takes_up_power_copper_and_relays_it(tmp_path):
    src = rip_board(tmp_path)
    common = ["--layers", "F.Cu,B.Cu", "--no-fill", "--kinds", "signal", "--win", "4"]
    # SIG is SMD on F.Cu and no via is allowed: it can only cross on F.Cu
    out1 = tmp_path / "o1.kicad_pcb"
    r = run("hop_router.py", src, out1, *common, "--ripup")
    assert r.returncode == 0, r.stdout + r.stderr
    assert items_of(out1)["open"] == 1                          # power copper is not movable without --rip-power
    out2 = tmp_path / "o2.kicad_pcb"
    r = run("hop_router.py", src, out2, *common, "--ripup", "--rip-power")
    assert r.returncode == 0, r.stdout + r.stderr
    got = items_of(out2)
    assert got["open"] == 0, r.stdout
    assert "closed by rip-up" in r.stdout
    pw = [t for t in got["t"] if t[0] == "+5V"]
    assert len([v for v in got["v"] if v[0] == "+5V"]) < 2                          # a power via taken up
    # re-laid on B.Cu (its pads are through-hole) at the net class width (KiCad's default class here), not the
    # width of the copper taken up
    relaid = [t for t in pw if t[1] == "B.Cu" and abs(t[3] - t[5]) > 5]
    assert relaid and all(abs(t[6] - 0.25) > 1e-6 for t in relaid)
    no_new_drc(src, out2)


def test_hop_router_rip_power_never_takes_locked_power_copper(tmp_path):
    src = rip_board(tmp_path)
    text = src.read_text(encoding="utf-8").replace("(width 0.25) (layer \"F.Cu\")", "(width 0.25) (layer \"F.Cu\") "
                                                                                     "(locked yes)")
    src.write_text(text, encoding="utf-8")
    out = tmp_path / "o.kicad_pcb"
    r = run("hop_router.py", src, out, "--layers", "F.Cu,B.Cu", "--no-fill", "--kinds", "signal", "--win", "4",
            "--ripup", "--rip-power")
    assert r.returncode == 0, r.stdout + r.stderr
    got = items_of(out)
    assert got["open"] == 1
    assert len([t for t in got["t"] if t[0] == "+5V" and t[7]]) == 2


LAYERS4 = ('(layers (0 "F.Cu" signal) (4 "In1.Cu" signal) (6 "In2.Cu" signal) (2 "B.Cu" signal) '
           '(25 "Edge.Cuts" user) (31 "F.CrtYd" user))')


def buried_board(tmp_path):
    """4 copper layers. SIG: a track on In1.Cu (10..18, 15) and one on In2.Cu (22..30, 15), nothing else, so the
    connection needs a layer change. OTHER, BACK: one SMD pad on F.Cu and one on B.Cu, each covering the whole
    board: a through via fits nowhere, a buried In1.Cu-In2.Cu via anywhere."""
    nets = ["SIG", "OTHER", "BACK"]
    pro = json.loads(json.dumps(PRO))
    pro["board"]["design_settings"]["rules"]["allow_blind_buried_vias"] = True
    items = [fp("P1", 20, 15, [smd(nets, 1, 0, 0, "OTHER", size=38)]),
             fp("P2", 20, 15, [smd(nets, 1, 0, 0, "BACK", size=38, layer="B.Cu")]),
             seg(nets, 10, 15, 18, 15, "SIG", layer="In1.Cu"), seg(nets, 22, 15, 30, 15, "SIG", layer="In2.Cu")]
    # a square pad 38 mm wide on a 40 x 30 board would cross the edge: make it 38 x 28
    items = [x.replace("(size 38 38)", "(size 38 28)") for x in items]
    return board(tmp_path, nets, items, name="buried", layers=LAYERS4, pro=pro)


def vias_of(path):
    """[(net, type, top layer, bottom layer, diameter, drill)] of a board's vias, read by KiCad"""
    code = ("import pcbnew,sys,json;b=pcbnew.LoadBoard(sys.argv[1]);T=pcbnew.ToMM\n"
            "out=[[v.GetNetname(),int(v.GetViaType()),b.GetLayerName(v.TopLayer()),b.GetLayerName(v.BottomLayer()),"
            "T(v.GetWidth(v.TopLayer())),T(v.GetDrillValue())] for v in b.GetTracks() if v.GetClass()=='PCB_VIA']\n"
            "print(json.dumps([out,int(pcbnew.VIATYPE_BURIED)]))")
    r = subprocess.run([KPY, "-X", "utf8", "-c", code, str(path)], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout.strip().splitlines()[-1])


def test_hop_router_buried_via_changes_inner_layers_under_outer_pads(tmp_path):
    src = buried_board(tmp_path)
    common = ["--layers", "In1.Cu,In2.Cu", "--no-fill", "--vias", "--via", "0.45/0.2", "--win", "4"]
    # without the option: no through via fits under the outer pads, the connection stays open (as before)
    out1 = tmp_path / "o1.kicad_pcb"
    r = run("hop_router.py", src, out1, *common)
    assert r.returncode == 0, r.stdout + r.stderr
    assert items_of(out1)["open"] == 1, r.stdout
    assert vias_of(out1)[0] == []
    # with a buried In1.Cu-In2.Cu via: closed, the via is buried on that span, KiCad DRC adds no error type
    out2 = tmp_path / "o2.kicad_pcb"
    r = run("hop_router.py", src, out2, *common, "--buried-via", "0.45/0.2:In1.Cu-In2.Cu")
    assert r.returncode == 0, r.stdout + r.stderr
    assert items_of(out2)["open"] == 0, r.stdout
    vias, buried = vias_of(out2)
    assert len(vias) == 1, vias
    net, typ, top, bot, d, h = vias[0]
    assert (net, typ, top, bot) == ("SIG", buried, "In1.Cu", "In2.Cu")
    assert abs(d - 0.45) < 1e-6 and abs(h - 0.2) < 1e-6
    assert "1 buried" in r.stdout
    no_new_drc(src, out2)
    # the router reads its own buried via back with its span: a second run finds nothing to do and keeps it
    out3 = tmp_path / "o3.kicad_pcb"
    r = run("hop_router.py", out2, out3, *common, "--buried-via", "0.45/0.2:In1.Cu-In2.Cu")
    assert r.returncode == 0, r.stdout + r.stderr
    assert items_of(out3)["open"] == 0 and len(vias_of(out3)[0]) == 1


def test_hop_router_buried_via_refuses_a_span_to_an_outer_layer(tmp_path):
    src = buried_board(tmp_path)
    r = run("hop_router.py", src, tmp_path / "o.kicad_pcb", "--layers", "In1.Cu,In2.Cu", "--no-fill", "--vias",
            "--buried-via", "0.45/0.2:F.Cu-In2.Cu", "--dry-run")
    assert r.returncode != 0 and "blind" in (r.stdout + r.stderr)


# ------------------------------------------------------------------------------------------------ fanout_stuck

def zone(nets, net, layer, x0, y0, x1, y1):
    return ('(zone %s (net_name "%s") (layer "%s") (hatch edge 0.5) (connect_pads (clearance 0.2)) '
            '(min_thickness 0.2) (fill yes (thermal_gap 0.5) (thermal_bridge_width 0.5)) '
            '(polygon (pts (xy %g %g) (xy %g %g) (xy %g %g) (xy %g %g))))'
            % (netref(nets, net).replace(' "%s"' % net, ""), net, layer, x0, y0, x1, y0, x1, y1, x0, y1))


def stuck_board(tmp_path, extra=(), nets=("SIG", "OTHER", "GND")):
    """SIG from A (10, 15) to B (30, 15), both SMD on F.Cu with no via: two stuck ends. OTHER: an unlocked track
    0.6 mm east of A on F.Cu and a locked via 0.9 mm west of it"""
    nets = list(nets)
    items = [fp("A", 10, 15, [smd(nets, 1, 0, 0, "SIG")]), fp("B", 30, 15, [smd(nets, 1, 0, 0, "SIG")]),
             fp("C", 10.6, 10, [smd(nets, 1, 0, 0, "OTHER")]), fp("D", 10.6, 20, [smd(nets, 1, 0, 0, "OTHER")]),
             seg(nets, 10.6, 10, 10.6, 20, "OTHER"), via(nets, 9.1, 15, "OTHER", locked=True)] + list(extra)
    return board(tmp_path, nets, items, name="stuck"), nets


def test_fanout_stuck_places_a_clear_via_and_stub_at_each_stuck_end(tmp_path):
    src, nets = stuck_board(tmp_path)
    out, rep = tmp_path / "o.kicad_pcb", tmp_path / "f.json"
    before = items_of(src)
    r = run("fanout_stuck.py", src, out, "--report", rep, "--via", "0.6/0.3", "--no-fill", "--nets", "SIG")
    assert r.returncode == 0, r.stdout + r.stderr
    d = json.loads(rep.read_text(encoding="utf-8"))
    assert d["ends"] == 2 and d["fanned_out"] == 2, r.stdout
    got = items_of(out)
    new_v = [v for v in got["v"] if v[0] == "SIG"]
    assert len(new_v) == 2
    for v in new_v:
        # clear of the OTHER track (x 10.6, half width 0.125) and the locked via (9.1, 15; r 0.3) at 0.1 clearance
        if abs(v[2] - 15) < 1.5 and v[1] < 20:
            assert abs(v[1] - 10.6) - 0.125 - 0.3 >= 0.1 - 1e-6
            assert ((v[1] - 9.1) ** 2 + (v[2] - 15) ** 2) ** 0.5 - 0.6 >= 0.1 - 1e-6
    stubs = [t for t in got["t"] if t[0] == "SIG"]
    assert len(stubs) == 2 and all(t[1] == "F.Cu" for t in stubs)
    # nothing of OTHER changed, the locked via included
    assert [t for t in got["t"] if t[0] == "OTHER"] == [t for t in before["t"] if t[0] == "OTHER"]
    assert [v for v in got["v"] if v[0] == "OTHER"] == [v for v in before["v"] if v[0] == "OTHER"]
    no_new_drc(src, out)
    # a dry run writes nothing
    out2 = tmp_path / "dry.kicad_pcb"
    r = run("fanout_stuck.py", src, out2, "--dry-run", "--no-fill")
    assert r.returncode == 0 and not out2.exists()


def test_fanout_stuck_bga_via_only_inside_the_courtyard_when_given(tmp_path):
    src = bga_board(tmp_path)
    out, rep = tmp_path / "o.kicad_pcb", tmp_path / "f.json"
    r = run("fanout_stuck.py", src, out, "--report", rep, "--bga", "U1", "--no-fill", "--nets", "SIG")
    assert r.returncode == 0, r.stdout + r.stderr
    rows = json.loads(rep.read_text(encoding="utf-8"))["rows"]
    u1 = [x for x in rows if x["end"] == "U1.13"]
    assert u1 and u1[0]["result"] == "no site" and "BGA courtyard" in u1[0]["blocked_by"]
    r = run("fanout_stuck.py", src, out, "--report", rep, "--bga", "U1", "--no-fill", "--nets", "SIG",
            "--bga-via", "0.3/0.15", "--bga-clearance", "0.1", "--bga-width", "0.1")
    assert r.returncode == 0, r.stdout + r.stderr
    rows = json.loads(rep.read_text(encoding="utf-8"))["rows"]
    u1 = [x for x in rows if x["end"] == "U1.13"][0]
    assert u1["result"] == "fanned out" and u1["via"][2:] == [0.3, 0.15] and u1["stub_width"] == 0.1
    assert 15.4 < u1["via"][0] < 16.6 and abs(u1["via"][1] - 15) < 0.6            # in the pocket east of the pin


def test_fanout_stuck_crosses_a_named_pour_only_when_asked(tmp_path):
    src, nets = stuck_board(tmp_path, nets=("SIG", "OTHER", "GND"))
    text = src.read_text(encoding="utf-8").rstrip().rstrip(")")
    text += " " + zone(nets, "GND", "F.Cu", 5, 12, 13, 18) + "\n)\n"
    src.write_text(text, encoding="utf-8")
    out, rep = tmp_path / "o.kicad_pcb", tmp_path / "f.json"
    r = run("fanout_stuck.py", src, out, "--report", rep, "--via", "0.6/0.3", "--nets", "SIG")
    assert r.returncode == 0, r.stdout + r.stderr
    rows = {x["end"]: x for x in json.loads(rep.read_text(encoding="utf-8"))["rows"]}
    assert rows["A.1"]["result"] == "no site" and "pour" in rows["A.1"]["blocked_by"], rows
    assert rows["B.1"]["result"] == "fanned out"
    r = run("fanout_stuck.py", src, out, "--report", rep, "--via", "0.6/0.3", "--nets", "SIG",
            "--cross-pours", "^GND$")
    assert r.returncode == 0, r.stdout + r.stderr
    rows = {x["end"]: x for x in json.loads(rep.read_text(encoding="utf-8"))["rows"]}
    assert rows["A.1"]["result"] == "fanned out", rows


def test_fanout_stuck_remove_unused_takes_out_only_unused_fanouts(tmp_path):
    src, nets = stuck_board(tmp_path)
    out, rep = tmp_path / "o.kicad_pcb", tmp_path / "f.json"
    r = run("fanout_stuck.py", src, out, "--report", rep, "--via", "0.6/0.3", "--no-fill", "--nets", "SIG")
    assert r.returncode == 0, r.stdout + r.stderr
    rows = {x["end"]: x for x in json.loads(rep.read_text(encoding="utf-8"))["rows"]}
    va = rows["A.1"]["via"]
    # a router used A's fan-out: a track on B.Cu ends on its via; B's fan-out stayed unused
    text = out.read_text(encoding="utf-8").rstrip().rstrip(")")
    text += " " + seg(nets, va[0], va[1], va[0], va[1] + 5, "SIG", layer="B.Cu") + "\n)\n"
    out.write_text(text, encoding="utf-8")
    out2, rep2 = tmp_path / "o2.kicad_pcb", tmp_path / "u.json"
    r = run("fanout_stuck.py", out, out2, "--remove-unused", rep, "--report", rep2, "--no-fill")
    assert r.returncode == 0, r.stdout + r.stderr
    got = items_of(out2)
    sig_v = [v for v in got["v"] if v[0] == "SIG"]
    assert len(sig_v) == 1 and abs(sig_v[0][1] - va[0]) < 1e-6 and abs(sig_v[0][2] - va[1]) < 1e-6
    assert len([t for t in got["t"] if t[0] == "SIG" and t[1] == "F.Cu"]) == 1      # B's stub went with its via
    assert len([v for v in got["v"] if v[0] == "OTHER" and v[5]]) == 1               # the locked via stays


def test_fanout_stuck_from_report_fans_out_only_the_listed_ends(tmp_path):
    src, nets = stuck_board(tmp_path)
    hop = tmp_path / "hop.json"
    hop.write_text(json.dumps({"results": [{"net": "SIG", "result": "no route: walled in at the goal end",
                                            "a": {"x": 10, "y": 15, "pad": "A.1", "escape": True},
                                            "b": {"x": 30, "y": 15, "pad": "B.1", "escape": False}}]}),
                   encoding="utf-8")
    out, rep = tmp_path / "o.kicad_pcb", tmp_path / "f.json"
    r = run("fanout_stuck.py", src, out, "--report", rep, "--from-report", hop, "--no-fill", "--dry-run")
    assert r.returncode == 0, r.stdout + r.stderr
    rows = json.loads(rep.read_text(encoding="utf-8"))["rows"]
    assert [x["end"] for x in rows] == ["B.1"]


# ------------------------------------------------------------------------------------------------ fanout_rip

def box_board(tmp_path, locked=False):
    """SIG from A (10, 15) to B (30, 15), SMD on F.Cu. OTHER: a square of tracks (no pads) 0.9 mm round A's centre:
    inside it no via keeps both the pad gap from A's pad and the clearance from the square, and every site outside
    it is beyond --r 1.2. Only taking up OTHER (or a via in A's pad) fans A out."""
    nets = ["SIG", "OTHER"]
    sq = [(9.1, 14.1), (10.9, 14.1), (10.9, 15.9), (9.1, 15.9)]
    items = [fp("A", 10, 15, [smd(nets, 1, 0, 0, "SIG")]), fp("B", 30, 15, [smd(nets, 1, 0, 0, "SIG")])]
    items += [seg(nets, *sq[i], *sq[(i + 1) % 4], "OTHER", locked=locked) for i in range(4)]
    return board(tmp_path, nets, items, name="box")


def rows_by_end(rep):
    return {x["end"]: x for x in json.loads(Path(rep).read_text(encoding="utf-8"))["rows"]}


FAN = ["--via", "0.6/0.3", "--no-fill", "--nets", "SIG"]


def test_fanout_rip_takes_up_an_unlocked_track_that_alone_blocks_the_sites(tmp_path):
    src = box_board(tmp_path)
    rep0 = tmp_path / "s.json"
    r = run("fanout_stuck.py", src, tmp_path / "s.kicad_pcb", "--report", rep0, *FAN, "--dry-run")
    assert r.returncode == 0, r.stdout + r.stderr
    a0 = rows_by_end(rep0)["A.1"]
    assert a0["result"] == "no site" and "movable" in a0["blocked_by"], a0
    out, rep = tmp_path / "o.kicad_pcb", tmp_path / "f.json"
    r = run("fanout_rip.py", src, out, "--report", rep, *FAN, "--max-victims", "1")
    assert r.returncode == 0, r.stdout + r.stderr
    a = rows_by_end(rep)["A.1"]
    assert a["result"] == "fanned out" and a["took_up"] == ["OTHER"] and a["took_up_items"] >= 1, a
    got = items_of(out)
    assert len([t for t in got["t"] if t[0] == "OTHER"]) == 4 - a["took_up_items"]
    assert any(abs(v[1] - a["via"][0]) < 1e-6 and abs(v[2] - a["via"][1]) < 1e-6 for v in got["v"] if v[0] == "SIG")
    assert (tmp_path / "o.took_up.txt").read_text(encoding="utf-8").split() == ["OTHER"]
    no_new_drc(src, out)


def test_fanout_rip_never_takes_up_locked_copper(tmp_path):
    src = box_board(tmp_path, locked=True)
    rep = tmp_path / "f.json"
    r = run("fanout_rip.py", src, tmp_path / "o.kicad_pcb", "--report", rep, *FAN, "--max-victims", "5", "--dry-run")
    assert r.returncode == 0, r.stdout + r.stderr
    a = rows_by_end(rep)["A.1"]
    assert a["result"] == "no site" and "fixed" in a["blocked_by"], a


def test_fanout_rip_max_victims_0_places_what_fanout_stuck_places(tmp_path):
    for src in (stuck_board(tmp_path)[0], box_board(tmp_path)):
        rs, rr = tmp_path / "s.json", tmp_path / "r.json"
        r1 = run("fanout_stuck.py", src, tmp_path / "s.kicad_pcb", "--report", rs, *FAN, "--dry-run")
        r2 = run("fanout_rip.py", src, tmp_path / "r.kicad_pcb", "--report", rr, *FAN, "--max-victims", "0",
                 "--dry-run")
        assert r1.returncode == 0 and r2.returncode == 0, r1.stderr + r2.stderr
        a, b = rows_by_end(rs), rows_by_end(rr)
        assert a.keys() == b.keys()
        for k in a:
            assert a[k]["result"] == b[k]["result"] and a[k].get("via") == b[k].get("via"), (a[k], b[k])
            assert b[k].get("took_up", []) == []


def test_fanout_rip_via_in_pad_puts_the_via_on_its_own_pad(tmp_path):
    src = box_board(tmp_path)
    rep = tmp_path / "f.json"
    r = run("fanout_rip.py", src, tmp_path / "o.kicad_pcb", "--report", rep, *FAN, "--dry-run")
    assert r.returncode == 0, r.stdout + r.stderr
    assert rows_by_end(rep)["A.1"]["result"] == "no site"
    out = tmp_path / "o.kicad_pcb"
    r = run("fanout_rip.py", src, out, "--report", rep, *FAN, "--via-in-pad")
    assert r.returncode == 0, r.stdout + r.stderr
    a = rows_by_end(rep)["A.1"]
    assert a["result"] == "fanned out" and a["took_up"] == [] and a["distance"] < 0.3 + 1e-6, a   # in the pad
    got = items_of(out)
    assert len([t for t in got["t"] if t[0] == "OTHER"]) == 4


def test_fanout_rip_neck_classes_give_a_narrow_short_stub(tmp_path):
    src, nets = stuck_board(tmp_path)
    pro = json.loads(json.dumps(PRO))
    pro["net_settings"]["classes"][0]["track_width"] = 0.3
    (tmp_path / "stuck.kicad_pro").write_text(json.dumps(pro), encoding="utf-8")
    rep = tmp_path / "f.json"
    r = run("fanout_rip.py", src, tmp_path / "o.kicad_pcb", "--report", rep, *FAN, "--dry-run")
    assert r.returncode == 0, r.stdout + r.stderr
    assert all(abs(x["stub_width"] - 0.3) < 1e-6 for x in rows_by_end(rep).values() if x["distance"] > 0)
    r = run("fanout_rip.py", src, tmp_path / "o.kicad_pcb", "--report", rep, *FAN, "--dry-run",
            "--neck-classes", "^Default$", "--neck-width", "0.15", "--neck-max", "0.9")
    assert r.returncode == 0, r.stdout + r.stderr
    rows = rows_by_end(rep).values()
    assert rows and all(x["result"] == "fanned out" for x in rows)
    assert all(abs(x["stub_width"] - 0.15) < 1e-6 and x["distance"] <= 0.9 + 1e-6 for x in rows), list(rows)


# ------------------------------------------------------------------------------------------------ move_reroute

def bar(nets, num, x, y, net, w, h):
    return '(pad "%s" smd rect (at %g %g) (size %g %g) (layers "F.Cu") %s)' % (num, x, y, w, h, netref(nets, net))


def parts_board(tmp_path):
    """SIG from A (10, 15) to B (30, 15). R1 (RA, +3V3: a pull-up) has two tall pads 0.9 mm east and west of A's centre, C1 (GND,
    VCC) two wide pads 0.9 mm north and south: every via site within --r 0.8 of A is blocked by their pads. C1
    decouples U1's VCC pad at (10, 17). R2 sits on a differential pair (CLK_P, CLK_N) far away; R3 (SA, SB) is a
    series part far away."""
    nets = ["SIG", "RA", "+3V3", "GND", "VCC", "CLK_P", "CLK_N", "SA", "SB"]
    items = [fp("A", 10, 15, [smd(nets, 1, 0, 0, "SIG")]), fp("B", 30, 15, [smd(nets, 1, 0, 0, "SIG")]),
             fp("R1", 10, 15, [bar(nets, 1, -0.9, 0, "RA", 0.25, 1.4), bar(nets, 2, 0.9, 0, "+3V3", 0.25, 1.4)]),
             fp("C1", 10, 15, [bar(nets, 1, 0, -0.9, "GND", 1.4, 0.25), bar(nets, 2, 0, 0.9, "VCC", 1.4, 0.25)]),
             fp("U1", 10, 17, [smd(nets, 1, 0, 0, "VCC", size=0.5)]),
             fp("R2", 30, 5, [smd(nets, 1, -0.5, 0, "CLK_P", size=0.4), smd(nets, 2, 0.5, 0, "CLK_N", size=0.4)]),
             fp("R3", 40, 5, [smd(nets, 1, -0.5, 0, "SA", size=0.4), smd(nets, 2, 0.5, 0, "SB", size=0.4)])]
    return board(tmp_path, nets, items, name="parts")


def test_move_reroute_moves_blocking_parts_and_keeps_a_decap_near_its_pin(tmp_path):
    import math
    src = parts_board(tmp_path)
    rep = tmp_path / "f.json"
    fan = [*FAN, "--r", "0.8", "--max-victims", "5"]
    r = run("fanout_rip.py", src, tmp_path / "x.kicad_pcb", "--report", rep, *fan, "--dry-run")
    assert r.returncode == 0, r.stdout + r.stderr
    a = rows_by_end(rep)["A.1"]
    assert a["result"] == "no site" and "pad" in a["blocked_by"], a           # other nets' pads: never taken up
    assert set(a["blocking_parts"]) >= {"R1", "C1"}, a
    out, mrep = tmp_path / "m.kicad_pcb", tmp_path / "m.json"
    r = run("move_reroute.py", src, out, "--from-report", rep, "--report", mrep, "--decap-mm", "1.0")
    assert r.returncode == 0, r.stdout + r.stderr
    moves = {m["ref"]: m for m in json.loads(mrep.read_text(encoding="utf-8"))["moves"]}
    assert moves["R1"]["result"] == "moved" and moves["C1"]["result"] == "moved", moves
    assert moves["C1"]["decap_pin"] == "U1.1"
    code = ("import pcbnew,sys;b=pcbnew.LoadBoard(sys.argv[1]);f=b.FindFootprintByReference('C1');"
            "p=[q for q in f.Pads() if q.GetNetname()=='VCC'][0];u=b.FindFootprintByReference('U1').Pads()[0];"
            "s=p.GetEffectiveShape(pcbnew.F_Cu);t=u.GetEffectiveShape(pcbnew.F_Cu);"
            "print(min([g for g in range(0,300) if s.Collide(t,pcbnew.FromMM(g/100))]+[300])/100)")
    g = subprocess.run([KPY, "-X", "utf8", "-c", code, str(out)], capture_output=True, text=True, timeout=120)
    assert g.returncode == 0, g.stderr
    assert float(g.stdout.split()[-1]) <= 1.0 + 0.011, g.stdout                  # still within --decap-mm
    r1 = moves["R1"]
    assert math.dist(r1["from"][:2], r1["to"][:2]) > 0.5
    no_new_drc(src, out)
    # with the parts moved, A fans out
    rep2 = tmp_path / "f2.json"
    r = run("fanout_rip.py", out, tmp_path / "y.kicad_pcb", "--report", rep2, *fan, "--dry-run")
    assert r.returncode == 0, r.stdout + r.stderr
    assert rows_by_end(rep2)["A.1"]["result"] == "fanned out"
    # a part on a differential pair stays
    r = run("move_reroute.py", src, tmp_path / "z.kicad_pcb", "--refs", "R2", "--report", mrep, "--dry-run")
    assert r.returncode == 0, r.stdout + r.stderr
    m = json.loads(mrep.read_text(encoding="utf-8"))["moves"]
    assert m == [{"ref": "R2", "result": "left", "why": "on a differential pair"}]
    # a series part stays unless --allow-series
    r = run("move_reroute.py", src, tmp_path / "z.kicad_pcb", "--refs", "R3", "--report", mrep, "--dry-run")
    assert r.returncode == 0, r.stdout + r.stderr
    m = json.loads(mrep.read_text(encoding="utf-8"))["moves"]
    assert m == [{"ref": "R3", "result": "left", "why": "a series part (no pad on ground or a supply)"}]
    # a part with no stuck ends and no target stays: a move needs an objective
    r = run("move_reroute.py", src, tmp_path / "z.kicad_pcb", "--refs", "R1", "--report", mrep, "--dry-run")
    assert r.returncode == 0, r.stdout + r.stderr
    m = json.loads(mrep.read_text(encoding="utf-8"))["moves"]
    assert m == [{"ref": "R1", "result": "left",
                  "why": "no objective (no stuck ends from --from-report, no --targets entry)"}], m
    # with a target the part goes towards it
    tg = tmp_path / "t.json"
    tg.write_text(json.dumps({"R1": [0.0, -2.5]}), encoding="utf-8")
    r = run("move_reroute.py", src, tmp_path / "z.kicad_pcb", "--targets", tg, "--r", "3",
            "--report", mrep, "--dry-run")
    assert r.returncode == 0, r.stdout + r.stderr
    m = json.loads(mrep.read_text(encoding="utf-8"))["moves"][0]
    assert m["result"] == "moved", m
    assert m["target_mm"][1] <= 0.5 * m["target_mm"][0] and m["to"][1] < m["from"][1], m


# ------------------------------------------------------------------------------------------------ length_tune

def pair_board(tmp_path):
    """a pair P/N 0.25 mm apart (0.1 mm tracks) running 24 mm side by side on F.Cu between two parts"""
    nets = ["DP", "DN", "OTHER"]
    items = [fp("J1", 8, 15, [smd(nets, 1, 0, 0, "DP", size=0.12), smd(nets, 2, 0, 0.25, "DN", size=0.12)]),
             fp("J2", 32, 15, [smd(nets, 1, 0, 0, "DP", size=0.12), smd(nets, 2, 0, 0.25, "DN", size=0.12)]),
             seg(nets, 8, 15, 32, 15, "DP", w=0.1), seg(nets, 8, 15.25, 32, 15.25, "DN", w=0.1),
             fp("R9", 20, 25, [smd(nets, 1, 0, 0, "OTHER")]), fp("R8", 25, 25, [smd(nets, 1, 0, 0, "OTHER")]),
             seg(nets, 20, 25, 25, 25, "OTHER")]
    return board(tmp_path, nets, items, name="pair")


def net_len(got, net):
    return sum(((t[4] - t[2]) ** 2 + (t[5] - t[3]) ** 2) ** 0.5 for t in got["t"] if t[0] == net)


def test_length_tune_pair_adds_coupled_bumps_to_both_halves(tmp_path):
    src = pair_board(tmp_path)
    out = tmp_path / "o.kicad_pcb"
    r = run("length_tune.py", src, "--pair", "DP,DN=1.5", "-o", out, "--clearance", "0.1")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "(coupled)" in r.stdout
    got = items_of(out)
    gp, gn = net_len(got, "DP") - 24, net_len(got, "DN") - 24
    assert abs(0.5 * (gp + gn) - 1.5) < 0.01, r.stdout                 # the mean gain is the length asked
    assert abs(gp - gn) < 0.5, (gp, gn)                                # both halves gained, not one
    assert got["open"] == 0
    # the halves stay a pair: every DP segment has a DN segment parallel to it 0.25 mm away
    import math
    P = [t for t in got["t"] if t[0] == "DP"]
    N = [t for t in got["t"] if t[0] == "DN"]
    for p in P:
        ux, uy = p[4] - p[2], p[5] - p[3]
        L = math.hypot(ux, uy)
        if L < 0.05:
            continue
        ux, uy = ux / L, uy / L
        ok = False
        for n in N:
            vx, vy = n[4] - n[2], n[5] - n[3]
            Ln = math.hypot(vx, vy)
            if Ln < 1e-9 or abs(ux * vy - uy * vx) / Ln > 1e-6:
                continue
            if abs(abs((n[2] - p[2]) * -uy + (n[3] - p[3]) * ux) - 0.25) < 1e-3:
                ok = True
                break
        assert ok, p
    no_new_drc(src, out)


def test_length_tune_single_track_mode_still_tunes_one_net(tmp_path):
    src = pair_board(tmp_path)
    out = tmp_path / "o.kicad_pcb"
    r = run("length_tune.py", src, "--add", "OTHER=0.8", "-o", out, "--clearance", "0.1")
    assert r.returncode == 0, r.stdout + r.stderr
    got = items_of(out)
    assert abs(net_len(got, "OTHER") - 5.8) < 0.01
    assert abs(net_len(got, "DP") - 24) < 1e-6 and abs(net_len(got, "DN") - 24) < 1e-6


# ------------------------------------------------------------------------------------------------ via_shrink

def shrink_board(tmp_path):
    """Four vias of 0.6/0.3, each joining an F.Cu and a B.Cu track of its net between two pads:
    A at (10, 10): both tracks end at its centre (shrinks);
    B at (20, 10): the 0.25 mm F.Cu track ends 0.39 mm off centre: its end reaches the 0.6 mm via but not a 0.45 mm one (stays: it would be cut);
    C at (30, 10): locked (stays);
    D at (20, 22): inside the kept box (stays)."""
    nets = ["NA", "NB", "NC", "ND"]
    items = []
    for net, (x, y), off, lock in (("NA", (10, 10), 0.0, False), ("NB", (20, 10), 0.39, False),
                                   ("NC", (30, 10), 0.0, True), ("ND", (20, 22), 0.0, False)):
        items += [fp("P" + net, x, y - 5, [smd(nets, 1, 0, 0, net)]),
                  fp("Q" + net, x, y + 5, [smd(nets, 1, 0, 0, net, layer="B.Cu")]),
                  seg(nets, x, y - 5, x, y - off, net), seg(nets, x, y, x, y + 5, net, layer="B.Cu"),
                  via(nets, x, y, net, locked=lock)]
    return board(tmp_path, nets, items, name="shrink")


def test_via_shrink_keeps_every_contact_and_skips_locked_and_kept(tmp_path):
    src = shrink_board(tmp_path)
    before = items_of(src)
    out, rep = tmp_path / "s.kicad_pcb", tmp_path / "s.json"
    r = run("via_shrink.py", src, out, "--from", "0.6/0.3", "--to", "0.45/0.2", "--keep-box", "15,18,25,26",
            "--report", rep)
    assert r.returncode == 0, r.stdout + r.stderr
    got = json.loads(rep.read_text(encoding="utf-8"))
    assert got["counts"] == {"shrunk": 1, "locked": 1, "class": 0, "net": 0, "box": 1, "padstack": 0, "contact": 1}, got
    assert [(s["net"], s["x"], s["y"]) for s in got["shrunk"]] == [("NA", 10.0, 10.0)]
    after = items_of(out)
    sizes = {v[0]: (round(v[3], 3), round(v[4], 3)) for v in after["v"]}
    assert sizes == {"NA": (0.45, 0.2), "NB": (0.6, 0.3), "NC": (0.6, 0.3), "ND": (0.6, 0.3)}, sizes
    assert after["open"] == before["open"]
    no_new_drc(src, out)
    # a --to below the ring minimum is refused
    r = run("via_shrink.py", src, out, "--to", "0.4/0.2")
    assert r.returncode != 0 and "ring" in (r.stdout + r.stderr)


# ------------------------------------------------------------------------------------------------ _boardgeo.save

def test_save_reports_a_via_whose_net_changes_on_save(tmp_path):
    """A via added on net NA that touches only net NB's track comes back on NB when the board is saved; the save
    helper reports it. A via on NA touching nothing keeps its net and is not reported."""
    nets = ["NA", "NB"]
    src = board(tmp_path, nets, [fp("P1", 10, 10, [smd(nets, 1, 0, 0, "NB")]),
                                 fp("P2", 20, 10, [smd(nets, 1, 0, 0, "NB")]),
                                 seg(nets, 10, 10, 20, 10, "NB")], name="netsave")
    out = tmp_path / "o.kicad_pcb"
    code = ("import sys;sys.path.insert(0,sys.argv[3]);import pcbnew,_boardgeo as bg;F=pcbnew.FromMM\n"
            "b=pcbnew.LoadBoard(sys.argv[1]);n=b.FindNet('NA')\n"
            "for x,y in ((15,10.2),(15,20)):\n"
            " v=pcbnew.PCB_VIA(b);v.SetPosition(pcbnew.VECTOR2I(F(x),F(y)));v.SetWidth(F(0.45));v.SetDrill(F(0.2))\n"
            " v.SetNet(n);b.Add(v)\n"
            "ch=bg.save(b,sys.argv[1],sys.argv[2]);print('CHANGED',len(ch),[(c[1],c[2]) for c in ch])")
    r = subprocess.run([KPY, "-X", "utf8", "-c", code, str(src), str(out), str(ROOT / "tools")],
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    assert "CHANGED 1 [('NA', 'NB')]" in r.stdout, r.stdout + r.stderr
    assert "NET CHANGED on save" in r.stderr
