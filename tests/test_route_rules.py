"""Routing practice rules (bdgen/route_rules.py) and the shared geometry (bdgen/routegeo.py): one passing and one
failing synthetic board per rule, the waivers, the locked label, the routing: declarations, the harness adapter.
No KiCad needed, except the last test, which checks tools/route_metrics.py and the rules agree (skipped without it)."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bdgen import harness_adapter as ha  # noqa: E402
from bdgen import route_rules as rr  # noqa: E402
from bdgen import routegeo as rg  # noqa: E402
from bdgen import verify  # noqa: E402
from bdgen.layout.constraints import LengthGroup, RoutingRules  # noqa: E402

LAYERS4 = '(layers (0 "F.Cu" signal) (4 "In1.Cu" signal) (6 "In2.Cu" power) (2 "B.Cu" signal) (25 "Edge.Cuts" user))'
LAYERS2 = '(layers (0 "F.Cu" signal) (2 "B.Cu" signal) (25 "Edge.Cuts" user))'


def seg(x1, y1, x2, y2, net="SIG", layer="F.Cu", w=0.2, locked=False):
    return '(segment (start %g %g) (end %g %g) (width %g) (layer "%s")%s (net "%s"))' % (
        x1, y1, x2, y2, w, layer, " (locked yes)" if locked else "", net)


def via(x, y, net, size=0.6, layers=("F.Cu", "B.Cu")):
    return '(via (at %g %g) (size %g) (drill 0.3) (layers %s) (net "%s"))' % (
        x, y, size, " ".join('"%s"' % L for L in layers), net)


def pad(num, x, y, net, w=0.6, h=0.6, layer="F.Cu", kind="smd", shape="rect"):
    return '(pad "%s" %s %s (at %g %g) (size %g %g) (layers "%s") (net "%s"))' % (num, kind, shape, x, y, w, h,
                                                                                    layer, net)


def fp(ref, x, y, *pads):
    return '(footprint "X" (layer "F.Cu") (at %g %g) (property "Reference" "%s") %s)' % (x, y, ref, " ".join(pads))


def zone(net, layer, x0, y0, x1, y1):
    return '(zone (net_name "%s") (layer "%s") (polygon (pts (xy %g %g) (xy %g %g) (xy %g %g) (xy %g %g))))' % (
        net, layer, x0, y0, x1, y0, x1, y1, x0, y1)


def write(tmp_path, *items, layers=LAYERS4, name="b"):
    p = tmp_path / ("%s.kicad_pcb" % name)
    p.write_text('(kicad_pcb (version 20241229) (generator "test")\n %s\n %s\n)\n' % (layers, "\n ".join(items)),
                 encoding="utf-8")
    return str(p)


def run(tmp_path, rule, *items, routing=None, layers=LAYERS4, **kw):
    rep = rr.check_board(write(tmp_path, *items, layers=layers), rr.Options(rules=(rule,), routing=routing, **kw))
    assert not [v for v in rep.violations if "rule raised" in v.message], rep.text()
    return [v for v in rep.violations if v.rule == rule], rep


# ------------------------------------------------------------------------------------------------ shared geometry

def test_routegeo_definitions():
    assert rg.off45(1, 0) == 0 and rg.off45(1, 1) < 1e-9 and rg.off45(5, 1) > 1
    assert rg.corner_kind(rg.angle_between((1, 0), (0, 1))) == "right"
    assert rg.corner_kind(45.0) == "acute" and rg.corner_kind(135.0) is None
    assert rg.angle_between((0, 0), (1, 0)) is None

    class T:
        def __init__(self, s, e, w=0.2):
            self.start, self.end, self.width = s, e, w
    runs = rg.touch_runs([T((0, 0), (2, 0)), T((2, 0), (2, 3)), T((1, 0), (1, 1)), T((9, 9), (10, 9))])
    assert sorted(len(r) for r in runs) == [1, 3]           # a T-junction joins, a distant piece does not


# ------------------------------------------------------------------------------------------------ style rules

def test_jog(tmp_path):
    bad, _ = run(tmp_path, "route.jog", seg(0, 0, 5, 0), seg(5, 0, 5.1, 0.1), seg(5.1, 0.1, 10, 0.1))
    assert len(bad) == 1 and "piece between two bends" in bad[0].message and bad[0].data["xy"] == [5.0, 0.0]
    ok, _ = run(tmp_path, "route.jog", seg(0, 0, 5, 0), seg(5, 0, 5.1, 0.1), seg(5.1, 0.1, 5.1, 5))   # mitre leg
    assert ok == []


def test_odd_angle(tmp_path):
    assert len(run(tmp_path, "route.odd-angle", seg(0, 0, 5, 1))[0]) == 1
    assert run(tmp_path, "route.odd-angle", seg(0, 0, 5, 5), seg(5, 5, 10, 5))[0] == []


def test_acute_corner(tmp_path):
    assert len(run(tmp_path, "route.acute-corner", seg(0, 0, 5, 0), seg(5, 0, 0, 1))[0]) == 1
    assert run(tmp_path, "route.acute-corner", seg(0, 0, 5, 0), seg(5, 0, 10, 5))[0] == []


def test_right_angle_corner(tmp_path):
    bad, _ = run(tmp_path, "route.right-angle-corner", seg(0, 0, 5, 0), seg(5, 0, 5, 5))
    assert len(bad) == 1 and bad[0].fix["action"] == "tidy_pipeline"
    assert run(tmp_path, "route.right-angle-corner", seg(0, 0, 4.5, 0), seg(4.5, 0, 5, 0.5), seg(5, 0.5, 5, 5))[0] == []


def test_locked_copper_is_reported_and_labelled(tmp_path):
    bad, _ = run(tmp_path, "route.odd-angle", seg(0, 0, 5, 1, locked=True))
    assert len(bad) == 1 and bad[0].message.endswith("[locked]") and bad[0].data["locked"] is True


def test_redundant_track(tmp_path):
    bad, _ = run(tmp_path, "route.redundant-track", seg(0, 0, 5, 0), seg(5, 0, 0, 0), seg(7, 7, 7, 7))
    assert len(bad) == 2
    assert run(tmp_path, "route.redundant-track", seg(0, 0, 5, 0))[0] == []


def test_width_per_class(tmp_path):
    base = (seg(0, 0, 10, 0, "A"), seg(0, 2, 10, 2, "B"))
    bad, _ = run(tmp_path, "route.width-per-class", *base, seg(10, 2, 13, 2, "B", w=0.4))
    assert len(bad) == 1 and bad[0].nets == ("B",) and bad[0].data["class_width_mm"] == 0.2
    # a narrower piece into a pad is a neck-down, not a second width
    ok, _ = run(tmp_path, "route.width-per-class", *base, seg(10, 0, 11, 0, "A", w=0.1), fp("U1", 11, 0, pad("1", 0, 0, "A")))
    assert ok == []


# ------------------------------------------------------------------------------------------------ vias and planes

def test_via_hop(tmp_path):
    hop = (seg(0, 0, 4, 0, "H"), via(4, 0, "H"), seg(4, 0, 6, 0, "H", "B.Cu"), via(6, 0, "H"), seg(6, 0, 10, 0, "H"))
    bad, _ = run(tmp_path, "route.via-hop", *hop, seg(5, -2, 5, 2, "X"))
    assert len(bad) == 1 and bad[0].data["crossed"] == ["X"] and "two vias" in bad[0].message
    assert run(tmp_path, "route.via-hop", *hop, seg(5, -2, 5, 2, "X", "In1.Cu"))[0] == []     # crosses nothing


def test_plane_pad_via(tmp_path):
    plane = zone("GND", "In2.Cu", 0, 0, 30, 30)
    bad, _ = run(tmp_path, "route.plane-pad-via", plane, fp("C1", 10, 10, pad("1", 0, 0, "VCC"), pad("2", 2, 0, "GND")))
    assert len(bad) == 1 and bad[0].pins == ("C1.2",) and "no track or via" in bad[0].message
    # a stub that runs into another pad before its via is not this pad's own
    chain, _ = run(tmp_path, "route.plane-pad-via", plane, fp("C1", 10, 10, pad("2", 0, 0, "GND")),
                   fp("C2", 14, 10, pad("2", 0, 0, "GND")), seg(10, 10, 14, 10, "GND"), seg(14, 10, 16, 10, "GND"),
                   via(16, 10, "GND"))
    assert [v.pins for v in chain] == [("C1.2",)]
    ok, _ = run(tmp_path, "route.plane-pad-via", plane, fp("C1", 10, 10, pad("2", 0, 0, "GND")),
                seg(10, 10, 11, 10, "GND"), via(11, 10, "GND"))
    assert ok == []


def test_track_through_pour(tmp_path):
    pour = zone("+3V3", "F.Cu", 0, 0, 20, 20)
    bad, _ = run(tmp_path, "route.track-through-pour", pour, seg(2, 10, 18, 10, "SIG"))
    assert len(bad) == 1 and bad[0].data["pour_net"] == "+3V3" and bad[0].data["inside_mm"] == pytest.approx(16, abs=0.2)
    assert run(tmp_path, "route.track-through-pour", pour, seg(-1, 10, 1, 10, "SIG"))[0] == []      # a notch
    assert run(tmp_path, "route.track-through-pour", zone("GND", "F.Cu", 0, 0, 20, 20), seg(2, 10, 18, 10))[0] == []


def test_stitch_pitch(tmp_path):
    rt = RoutingRules(stitching={"nets": ("GND*",), "max_freq_ghz": 5.0, "er_eff": 4.0})
    assert rr.stitch_pitch_mm(5.0, 4.0) == pytest.approx(1.499, abs=1e-3)
    bad, _ = run(tmp_path, "route.stitch-pitch", via(0, 0, "GND"), via(3, 0, "GND"), routing=rt)
    assert len(bad) == 2
    assert run(tmp_path, "route.stitch-pitch", via(0, 0, "GND"), via(1, 0, "GND"), routing=rt)[0] == []
    _, rep = run(tmp_path, "route.stitch-pitch", via(0, 0, "GND"), via(3, 0, "GND"))
    assert rep.skipped_rules == ["route.stitch-pitch"]          # no frequency declared: not checked, not passed


def test_outer_run(tmp_path):
    bad, _ = run(tmp_path, "route.outer-run", seg(0, 0, 10, 0), seg(0, 5, 3, 5, "S2", "In1.Cu"))
    assert len(bad) == 1 and bad[0].data["length_mm"] == 10
    assert run(tmp_path, "route.outer-run", seg(0, 0, 4, 0), seg(0, 5, 3, 5, "S2", "In1.Cu"))[0] == []
    assert run(tmp_path, "route.outer-run", seg(0, 0, 10, 0), layers=LAYERS2)[0] == []     # two layers: no inner


# ------------------------------------------------------------------------------------------------ pairs and groups

PAIR_FP = fp("U1", 0, 0, pad("1", -0.25, 0, "D_P", 0.25, 0.8), pad("2", 0.25, 0, "D_N", 0.25, 0.8))


def test_pair_exit(tmp_path):
    bad, _ = run(tmp_path, "route.pair-exit", PAIR_FP, seg(-0.25, 0, -0.25, 2, "D_P", w=0.1),
                 seg(0.25, 0, 0.25, 2, "D_N", w=0.1))
    assert len(bad) == 1 and bad[0].data["gap_mm"] == pytest.approx(0.4) and bad[0].refs == ("U1",)
    ok, _ = run(tmp_path, "route.pair-exit", PAIR_FP, seg(-0.25, 0, -0.25, 2, "D_P", w=0.1),
                seg(0.25, 0, 0.75, 0.5, "D_N", w=0.1), seg(0.75, 0.5, 0.75, 2, "D_N", w=0.1))
    assert ok == []


def test_pair_skew(tmp_path):
    rt = RoutingRules(pair_skew_mm={"default": 0.1})
    bad, _ = run(tmp_path, "route.pair-skew", seg(0, 0, 10, 0, "D_P"), seg(0, 1, 12, 1, "D_N"), routing=rt)
    assert len(bad) == 1 and bad[0].data["skew_mm"] == pytest.approx(2.0)
    assert run(tmp_path, "route.pair-skew", seg(0, 0, 10, 0, "D_P"), seg(0, 1, 10.05, 1, "D_N"), routing=rt)[0] == []
    _, rep = run(tmp_path, "route.pair-skew", seg(0, 0, 10, 0, "D_P"), seg(0, 1, 12, 1, "D_N"))
    assert rep.skipped_rules == ["route.pair-skew"]


def test_pair_gap(tmp_path):
    rt = RoutingRules(pair_gap_mm={"default": 0.15})
    ok, _ = run(tmp_path, "route.pair-gap", seg(0, 0, 10, 0, "D_P", w=0.1), seg(0, 0.25, 10, 0.25, "D_N", w=0.1),
                routing=rt)
    assert ok == []
    bad, _ = run(tmp_path, "route.pair-gap", seg(0, 0, 10, 0, "D_P", w=0.1), seg(0, 0.35, 10, 0.35, "D_N", w=0.1),
                 routing=rt)
    assert len(bad) == 1 and bad[0].data["worst_gap_mm"] == pytest.approx(0.25) and bad[0].data["off_mm"] > 9


def test_declared_pairs_count(tmp_path):
    rt = RoutingRules(pairs=[("USB_DP", "USB_DM")], pair_skew_mm={"default": 0.1})
    bad, _ = run(tmp_path, "route.pair-skew", seg(0, 0, 10, 0, "USB_DP"), seg(0, 1, 12, 1, "USB_DM"), routing=rt)
    assert len(bad) == 1 and "pair USB_D" in bad[0].message


def test_length_group(tmp_path):
    rt = RoutingRules(length_groups=[LengthGroup("bus", nets=("A", "B"), tolerance_mm=0.5)])
    bad, _ = run(tmp_path, "route.length-group", seg(0, 0, 10, 0, "A"), seg(0, 1, 12, 1, "B"), routing=rt)
    assert len(bad) == 1 and bad[0].data["spread_mm"] == pytest.approx(2.0)
    assert run(tmp_path, "route.length-group", seg(0, 0, 10, 0, "A"), seg(0, 1, 10.3, 1, "B"), routing=rt)[0] == []


def test_spec_reads_stitching():
    from bdgen.layout import spec
    cons, _ = spec.loads("routing:\n  stitching:\n    max_freq_ghz: 2.5\n")
    assert cons.routing.stitching == {"nets": ("GND*",), "max_freq_ghz": 2.5, "er_eff": 4.0}
    with pytest.raises(spec.SpecError):
        spec.loads("routing:\n  stitching:\n    nets: [GND]\n")
    assert spec.loads("routing: {}\n")[0].routing.stitching == {}


# ------------------------------------------------------------------------------------------------ waivers, verify

def test_waivers(tmp_path):
    b = write(tmp_path, seg(0, 0, 5, 1), seg(0, 3, 5, 4, "OTHER"))
    W = verify.Waiver
    rep = rr.check_board(b, rr.Options(rules=("route.odd-angle",)))
    res = rr.apply_waivers(rep, [W("route.odd-angle", 1, "hand-drawn exit to a rotated part", nets=("SIG",))])
    assert res["waived"] == {"route.odd-angle": 1} and [v.nets for v in rep.violations] == [("OTHER",)]
    rep = rr.check_board(b, rr.Options(rules=("route.odd-angle",)))
    res = rr.apply_waivers(rep, [W("route.odd-angle", 1, "only one expected")])
    assert res["over_budget"] == {"route.odd-angle": [2, 1]} and len(rep.violations) == 2   # grows loudly
    rep = rr.check_board(b, rr.Options(rules=("route.odd-angle",)))
    res = rr.apply_waivers(rep, [W("route.odd-angle", 5, " ")])
    assert res["refused"] and len(rep.violations) == 2
    (tmp_path / "w.toml").write_text('[[waiver]]\ntype = "route.odd-angle"\nmax_count = 2\nreason = "r"\n'
                                     'nets = ["SIG", "OTH*"]\n', encoding="utf-8")
    ws = rr.load_waivers(str(tmp_path / "w.toml"))
    assert ws[0].nets == ("SIG", "OTH*") and ws[0].max_count == 2


def test_practice_check_in_verify(tmp_path):
    b = write(tmp_path, seg(0, 0, 5, 0), seg(5, 0, 5, 5))
    pr = verify.practice_check(b, [verify.Waiver("annular_width", 3, "DRC waiver, not ours")])
    assert pr["counts"]["route.right-angle-corner"] == {"count": 1, "locked": 0}
    assert set(pr["skipped"]) == {"route.pair-skew", "route.pair-gap", "route.length-group", "route.stitch-pitch"}
    v = verify.Verdict(pcb=b, practice=pr)
    assert "route.right-angle-corner" in v.report()


def test_cli_json_and_fail(tmp_path):
    b = write(tmp_path, seg(0, 0, 5, 1), layers=LAYERS2)
    out = tmp_path / "r.json"
    r = subprocess.run([sys.executable, str(ROOT / "tools" / "route_rules.py"), b, "--json", str(out), "--fail"],
                       capture_output=True, text=True)
    assert r.returncode == 1 and "route.odd-angle" in r.stdout
    d = json.loads(out.read_text(encoding="utf-8"))
    assert d["violations"][0]["rule"] == "route.odd-angle" and d["summary"]["warnings"] == 1
    assert subprocess.run([sys.executable, str(ROOT / "tools" / "route_rules.py"), b], capture_output=True).returncode == 0


def test_adapter_offers_registered_fixers(tmp_path):
    b = write(tmp_path, seg(0, 0, 5, 0), seg(5, 0, 5, 5), seg(20, 0, 25, 0, locked=True), seg(25, 0, 25, 5, locked=True))
    rep = rr.check_board(b, rr.Options(rules=("route.right-angle-corner",)))
    out = list(ha.rules(rep.to_dict()))
    free = [v for v in out if not v["message"].endswith("[locked]")]
    locked = [v for v in out if v["message"].endswith("[locked]")]
    assert free and locked
    assert any(f.get("mechanical") and f["params"]["fixer"] == "tidy-routes" for f in free[0]["fix"])
    assert not any(f.get("mechanical") for f in locked[0]["fix"])        # locked copper: reported, never auto-fixed
    plane = write(tmp_path, zone("GND", "In2.Cu", 0, 0, 30, 30), fp("C1", 10, 10, pad("2", 0, 0, "GND")), name="p")
    pv = list(ha.rules(rr.check_board(plane, rr.Options(rules=("route.plane-pad-via",))).to_dict()))
    fx = [f for f in pv[0]["fix"] if f.get("mechanical")]
    assert fx and fx[0]["params"]["fixer"] == "stitch-pads"


# ------------------------------------------------------------------------------------------------ against KiCad

KICAD_BOARD = """(kicad_pcb (version 20241229) (generator "test")
  (general (thickness 1.6))
  (layers (0 "F.Cu" signal) (2 "B.Cu" signal) (25 "Edge.Cuts" user))
  (net 0 "") (net 1 "SIG") (net 2 "OTHER")
  (gr_rect (start 0 0) (end 40 30) (layer "Edge.Cuts") (stroke (width 0.1) (type solid)))
  (footprint "X" (layer "F.Cu") (at 5 5) (property "Reference" "R1")
    (pad "1" smd rect (at 0 0) (size 0.6 0.6) (layers "F.Cu") (net 1 "SIG")))
  (segment (start 5 5) (end 5.1 5) (width 0.2) (layer "F.Cu") (net 1))
  (segment (start 5.1 5) (end 10 5) (width 0.2) (layer "F.Cu") (net 1))
  (segment (start 10 5) (end 10 10) (width 0.2) (layer "F.Cu") (net 1))
  (segment (start 10 10) (end 10.1 10) (width 0.2) (layer "F.Cu") (net 1))
  (segment (start 10.1 10) (end 10.1 15) (width 0.2) (layer "F.Cu") (net 1))
  (segment (start 10.1 15) (end 15 16) (width 0.2) (layer "F.Cu") (net 1))
  (segment (start 15 16) (end 10 17) (width 0.2) (layer "F.Cu") (net 1))
  (segment (start 2 20) (end 7 21) (width 0.2) (layer "F.Cu") (locked yes) (net 2))
)
"""


def _kicad_python():
    try:
        from bdgen.backends.kicad import find_python
        return find_python()
    except Exception:
        return None


@pytest.mark.skipif(_kicad_python() is None, reason="KiCad's Python not found")
def test_route_metrics_and_rules_agree(tmp_path):
    """tools/route_metrics.py (pcbnew) and the rules (no KiCad) count the same style findings on unlocked copper."""
    b = tmp_path / "k.kicad_pcb"
    b.write_text(KICAD_BOARD, encoding="utf-8")
    out = tmp_path / "m.json"
    r = subprocess.run([_kicad_python(), "-X", "utf8", str(ROOT / "tools" / "route_metrics.py"), str(b), "--json",
                        str(out)], capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stderr
    counts = json.loads(out.read_text(encoding="utf-8"))["counts"]
    rep = rr.check_board(str(b), rr.Options(rules=tuple(rid for rid, _ in rr.STYLE.values())))
    mine = {}
    for v in rep.violations:
        if not v.data["locked"]:
            mine[v.rule] = mine.get(v.rule, 0) + 1
    for kind, (rid, _) in rr.STYLE.items():
        assert counts.get(kind, 0) == mine.get(rid, 0), (kind, counts, mine)
    assert counts.get("jog") and counts.get("odd angle") and counts.get("acute corner") and \
        counts.get("right-angle corner")
