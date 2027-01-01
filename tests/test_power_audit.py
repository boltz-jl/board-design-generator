"""tools/power_audit.py on small synthetic boards, run with KiCad's Python: one board per category that triggers it,
and one clean board that triggers none. Each board is a few parts on a 40 x 30 mm outline."""
import json
import re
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
pytestmark = pytest.mark.skipif(KPY is None, reason="KiCad's Python not found")

LAYERS2 = '(layers (0 "F.Cu" signal) (2 "B.Cu" signal) (25 "Edge.Cuts" user) (31 "F.CrtYd" user))'
NETS = ["+3V3", "GND", "SIG", "SIG2", "CON_D", "FB"]


def net(n):
    return '(net %d "%s")' % (NETS.index(n) + 1, n)


def netn(n):
    return "(net %d)" % (NETS.index(n) + 1)


def board(tmp_path, items, name="b"):
    nl = " ".join('(net %d "%s")' % (i + 1, n) for i, n in enumerate(NETS))
    text = ('(kicad_pcb (version 20241229) (generator "test")\n (general (thickness 1.6))\n %s\n (net 0 "") %s\n'
            ' (gr_rect (start 0 0) (end 40 30) (layer "Edge.Cuts") (stroke (width 0.1) (type solid)))\n %s\n)\n'
            % (LAYERS2, nl, "\n ".join(items)))
    p = tmp_path / ("%s.kicad_pcb" % name)
    p.write_text(text, encoding="utf-8")
    return p


def smd(num, x, y, n, sx=0.6, sy=None):
    return '(pad "%s" smd rect (at %g %g) (size %g %g) (layers "F.Cu") %s)' % (num, x, y, sx, sy or sx, net(n))


def fp(ref, x, y, pads, crtyd=None):
    cy = ""
    if crtyd:
        cy = '(fp_rect (start %g %g) (end %g %g) (stroke (width 0.05) (type solid)) (layer "F.CrtYd"))' % (
            -crtyd, -crtyd, crtyd, crtyd)
    return '(footprint "X" (layer "F.Cu") (at %g %g) (property "Reference" "%s") %s %s)' % (x, y, ref, cy, " ".join(pads))


def seg(x0, y0, x1, y1, n, w=0.4, layer="F.Cu"):
    return '(segment (start %g %g) (end %g %g) (width %g) (layer "%s") %s)' % (x0, y0, x1, y1, w, layer, netn(n))


def via(x, y, n, d=0.6, h=0.3):
    return '(via (at %g %g) (size %g) (drill %g) (layers "F.Cu" "B.Cu") %s)' % (x, y, d, h, netn(n))


def cap(ref, x, y, n1="+3V3", n2="GND"):
    """0603-like: pad 1 at x-0.8, pad 2 at x+0.8"""
    return fp(ref, x, y, [smd(1, -0.8, 0, n1), smd(2, 0.8, 0, n2)])


def audit(path, *args):
    r = subprocess.run([str(KPY), "-X", "utf8", str(ROOT / "tools" / "power_audit.py"), str(path), *args],
                       capture_output=True, text=True, timeout=180)
    counts = {}
    for line in r.stdout.splitlines()[1:]:
        m = re.match(r"^([a-z][a-z0-9 -]+?)\s+(\d+)$", line)
        if m:
            counts[m.group(1)] = int(m.group(2))
    return r, counts


def nonzero(c):
    return {k: v for k, v in c.items() if v}


def test_clean_board_has_no_finding(tmp_path):
    items = [
        cap("C1", 10, 10), seg(9.2, 10, 9.2, 11, "+3V3"), via(9.2, 11, "+3V3"),
        seg(10.8, 10, 10.8, 10.8, "GND"), via(10.8, 10.8, "GND"),
        cap("C2", 20, 10), seg(19.2, 10, 19.2, 11, "+3V3"), via(19.2, 11, "+3V3"),
        seg(20.8, 10, 20.8, 10.8, "GND"), via(20.8, 10.8, "GND"),
        fp("R1", 10, 20, [smd(1, -0.8, 0, "FB"), smd(2, 0.8, 0, "SIG")]),
        fp("U2", 14, 20, [smd(1, 0, 0, "FB")]), seg(10.8, 20, 14, 20, "SIG", w=0.2), seg(9.2, 20, 9.2, 21, "FB", w=0.2),
        seg(9.2, 21, 14, 21, "FB", w=0.2), seg(14, 21, 14, 20, "FB", w=0.2),
    ]
    r, c = audit(board(tmp_path, items))
    assert r.returncode == 0, r.stdout + r.stderr
    assert len(c) == 12 and not nonzero(c), r.stdout


def test_power_at_signal_width_and_small_drill(tmp_path):
    items = [cap("C1", 10, 10), seg(9.2, 10, 9.2, 13, "+3V3", w=0.15), via(9.2, 13, "+3V3", d=0.45, h=0.2),
             seg(10.8, 10, 10.8, 10.8, "GND"), via(10.8, 10.8, "GND"),
             # a fine-pitch pin 0.2 mm wide: the 0.15 mm piece into it is a neck-down (information), not a finding
             fp("U1", 20, 20, [smd(1, 0, 0, "+3V3", sx=0.2, sy=0.8)]), seg(20, 20, 20, 20.8, "+3V3", w=0.15),
             seg(20, 20.8, 20, 21.5, "+3V3", w=0.4), via(20, 21.5, "+3V3")]
    r, c = audit(board(tmp_path, items))
    assert nonzero(c) == {"power at signal width": 1, "power neck-down": 1, "power via small drill": 1}, r.stdout
    r, c = audit(board(tmp_path, items), "--show", "power at signal width")
    assert "'+3V3', 'F.Cu', 0.15" in r.stdout
    # the thresholds are options
    r, c = audit(board(tmp_path, items), "--min-power-width", "0.12", "--min-power-drill", "0.2")
    assert not nonzero(c), r.stdout


def test_ground_daisy_chain_and_pad_without_own_via(tmp_path):
    items = [
        # C1's ground pad reaches C2's ground pad first; C2 has its own via 0.8 mm away
        cap("C1", 16, 10), cap("C2", 20, 10), seg(16.8, 10, 20.8, 10, "GND"), seg(20.8, 10, 21.6, 10, "GND"),
        via(21.6, 10, "GND"),
        # C3's ground pad goes 4 mm to its via with nothing in the way
        cap("C3", 10, 20), seg(10.8, 20, 14.8, 20, "GND"), via(14.8, 20, "GND"),
    ]
    r, c = audit(board(tmp_path, items), "--show", "ground daisy-chain")
    assert nonzero(c) == {"ground daisy-chain": 1, "ground pad no own via": 1}, r.stdout
    assert "C1.2" in r.stdout and "C2.2" in r.stdout
    # a longer --own-via accepts C3's 4 mm stub, the daisy chain stays
    r, c = audit(board(tmp_path, items), "--own-via", "5")
    assert nonzero(c) == {"ground daisy-chain": 1}, r.stdout


def test_ground_pad_in_a_zone_with_a_via_counts_as_own_via(tmp_path):
    zone = ('(zone %s (net_name "GND") (layer "F.Cu") (hatch edge 0.5) (connect_pads yes (clearance 0.2)) '
            '(min_thickness 0.2) (fill yes (thermal_gap 0.3) (thermal_bridge_width 0.3)) '
            '(polygon (pts (xy 15 5) (xy 30 5) (xy 30 15) (xy 15 15))))' % netn("GND"))
    items = [cap("C1", 20, 10, n1="SIG"), via(21.6, 10, "GND"), zone]
    r, c = audit(board(tmp_path, items))
    assert r.returncode == 0, r.stdout + r.stderr
    assert not c["ground daisy-chain"] and not c["ground pad no own via"], r.stdout


def test_copper_under_connector(tmp_path):
    items = [fp("J1", 20, 15, [smd(1, -1, 0, "CON_D"), smd(2, 1, 0, "SIG2")], crtyd=3),
             seg(21, 15, 21, 20, "SIG2", w=0.2),                  # fan-out of its own pad
             seg(15, 13, 25, 13, "SIG", w=0.2),                   # passes under the shell
             via(18, 17, "SIG")]
    r, c = audit(board(tmp_path, items), "--show", "track under connector")
    assert nonzero(c) == {"track under connector": 1, "via under connector": 1, "fan-out under connector": 1}, r.stdout
    assert "'J1', 'SIG'" in r.stdout


def test_vias_in_pad_rows(tmp_path):
    items = [fp("U1", 10, 10, [smd(1, -0.635, 0, "SIG"), smd(2, 0.635, 0, "SIG2")]),
             via(10, 10, "FB", d=0.45, h=0.2),                    # between U1's two pads
             fp("U3", 20, 10, [smd(1, 0, 0, "SIG", sx=1.0)]),
             via(20.65, 10, "FB", d=0.45, h=0.2),                 # its ring overlaps a pad of SIG
             # (copper of a net with no pad takes the net of the pad it touches when KiCad loads the board)
             seg(20.65, 10, 24, 10, "FB", w=0.2), fp("U5", 24, 10, [smd(1, 0, 0, "FB")]),
             fp("U4", 30, 10, [smd(1, 0, 0, "SIG2", sx=1.0)]),
             via(30, 10, "SIG2", d=0.45, h=0.2)]                  # via in its own pad: information
    r, c = audit(board(tmp_path, items), "--show", "via between pads")
    assert nonzero(c) == {"via between pads": 1, "via on foreign pad": 1, "via in own pad": 1}, r.stdout
    assert "U1.1, U1.2" in r.stdout


def test_detour_and_fail_on(tmp_path):
    items = [fp("R1", 10, 20, [smd(1, -0.8, 0, "FB"), smd(2, 0.8, 0, "SIG2")]),
             fp("U2", 12, 20, [smd(1, 0, 0, "FB")]),
             seg(9.2, 20, 9.2, 26, "FB", w=0.2), seg(9.2, 26, 12, 26, "FB", w=0.2), seg(12, 26, 12, 20, "FB", w=0.2)]
    p = board(tmp_path, items)
    r, c = audit(p, "--show", "detour")
    assert r.returncode == 0
    assert nonzero(c) == {"detour": 1}, r.stdout
    assert "'FB', 'R1.1', 'U2.1', 'routed', 14.8, 'straight', 2.8" in r.stdout
    r, c = audit(p, "--fail-on", "detour,via between pads")
    assert r.returncode == 1 and "FAIL: detour" in r.stdout
    r, c = audit(p, "--fail-on", "via between pads")
    assert r.returncode == 0
    r, c = audit(p, "--fail-on", "no such category")
    assert r.returncode == 2 and "unknown category" in r.stderr
