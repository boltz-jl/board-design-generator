"""tools/mount_check.py on small synthetic boards, run with KiCad's Python: soldered standoffs that can be soldered,
and one board for each way they cannot."""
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

LAYERS = ('(layers (0 "F.Cu" signal) (2 "B.Cu" signal) (1 "F.Mask" user) (3 "B.Mask" user) (5 "F.SilkS" user) '
          '(25 "Edge.Cuts" user))')
RING_ON_SILK = '(fp_circle (center 0 0) (end 3.5 0) (stroke (width 0.2) (type solid)) (fill no) (layer "F.SilkS"))'


def pth(size=7.0, drill=4.3, layers='"*.Cu" "*.Mask"'):
    return '(pad "1" thru_hole circle (at 0 0) (size %g %g) (drill %g) (layers %s))' % (size, size, drill, layers)


def npth(drill=4.3):
    return '(pad "" np_thru_hole circle (at 0 0) (size %g %g) (drill %g) (layers "*.Cu" "*.Mask"))' % (drill, drill, drill)


def land(size=7.0):
    return '(pad "1" smd circle (at 0 0) (size %g %g) (layers "F.Cu" "F.Mask"))' % (size, size)


def part(ref, *items, name="Standoff_M3", x=10):
    return ('(footprint "lib:%s" (layer "F.Cu") (at %g 10) (property "Reference" "%s") %s)' % (name, x, ref, " ".join(items)))


def check(tmp_path, items, *args):
    p = tmp_path / "b.kicad_pcb"
    p.write_text('(kicad_pcb (version 20241229) (generator "test")\n (general (thickness 1.6))\n %s\n (net 0 "")\n'
                 ' (gr_rect (start 0 0) (end 40 30) (layer "Edge.Cuts") (stroke (width 0.1) (type solid)))\n %s\n)\n'
                 % (LAYERS, "\n ".join(items)), encoding="utf-8")
    r = subprocess.run([str(KPY), "-X", "utf8", str(ROOT / "tools" / "mount_check.py"), str(p), *args],
                       capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL)
    assert "RESULT:" in r.stdout, r.stdout + r.stderr
    return r.returncode, r.stdout


@pytest.mark.parametrize("pads", [[pth()], [pth(size=4.9), land()], [npth(), land()]],
                         ids=["plated ring", "plated hole with a land round it", "surface land round an unplated hole"])
def test_a_solderable_standoff_passes(tmp_path, pads):
    rc, out = check(tmp_path, [part("MP1", *pads)], "--solder", "MP*", "--expect", "1", "--min-ring", "1.0")
    assert rc == 0, out


@pytest.mark.parametrize("pads, finding", [
    ([npth(), RING_ON_SILK], "unplated hole"),
    ([RING_ON_SILK], "no solder land"),
    ([pth(size=4.9)], "narrow ring"),
    ([pth(layers='"*.Cu"')], "no mask opening"),
], ids=["ring only on silk", "no pad at all", "narrow ring", "masked"])
def test_a_standoff_that_cannot_be_soldered_fails(tmp_path, pads, finding):
    rc, out = check(tmp_path, [part("MP1", *pads)], "--solder", "MP*", "--min-ring", "1.0")
    assert rc == 1 and finding in out, out


def test_a_cut_out_in_place_of_the_part_needs_the_expected_number(tmp_path):
    hole = '(gr_circle (center 10 10) (end 12.1 10) (layer "Edge.Cuts") (stroke (width 0.1) (type solid)))'
    rc, out = check(tmp_path, [hole], "--solder", "MP*", "--expect", "0")
    assert rc == 0 and "cut-out of 4.20 mm" in out, out
    rc, out = check(tmp_path, [hole], "--solder", "MP*")
    assert rc == 1 and "no soldered hardware found" in out, out
    rc, out = check(tmp_path, [hole], "--solder", "MP*", "--expect", "1")
    assert rc == 1 and "missing part" in out, out


def test_soldered_hardware_is_found_by_its_name_and_screw_holes_are_left_alone(tmp_path):
    items = [part("H1", npth(3.2), name="MountingHole_3.2mm_M3"), part("H2", npth(), name="SMTSO-M3", x=25)]
    rc, out = check(tmp_path, items)
    assert rc == 1 and "H2" in out and "H1" not in out, out
    rc, out = check(tmp_path, items, "--no-auto", "--expect", "0")
    assert rc == 0, out


def smd(x, y, size=1.0, layers='"F.Cu" "F.Mask"'):
    return '(pad "1" smd rect (at %g %g) (size %g %g) (layers %s))' % (x, y, size, size, layers)


def test_masked_lands_round_a_hole_fail_even_with_an_open_pad_elsewhere(tmp_path):
    masked = [smd(dx, dy, layers='"F.Cu"') for dx, dy in ((3, 0), (-3, 0), (0, 3), (0, -3))]
    rc, out = check(tmp_path, [part("MP1", npth(), *masked, smd(8, 8))], "--solder", "MP*", "--expect", "1")
    assert rc == 1 and "no mask opening" in out, out


def test_open_lands_beside_a_hole_pass_and_narrow_ones_fail(tmp_path):
    lands = [smd(dx, dy, size=1.6) for dx, dy in ((3, 0), (-3, 0), (0, 3), (0, -3))]
    rc, out = check(tmp_path, [part("MP1", npth(), *lands)], "--solder", "MP*", "--expect", "1", "--min-ring", "1.0")
    assert rc == 0, out
    lands = [smd(dx, dy, size=0.6) for dx, dy in ((3, 0), (-3, 0), (0, 3), (0, -3))]
    rc, out = check(tmp_path, [part("MP1", npth(), *lands)], "--solder", "MP*", "--expect", "1", "--min-ring", "1.0")
    assert rc == 1 and "narrow ring" in out, out


def test_an_offset_drill_is_measured_at_its_narrowest(tmp_path):
    pad = '(pad "1" thru_hole circle (at 0 0) (size 7 7) (drill 4.3 (offset 1.2 0)) (layers "*.Cu" "*.Mask"))'
    rc, out = check(tmp_path, [part("MP1", pad)], "--solder", "MP*", "--expect", "1", "--min-ring", "1.0")
    assert rc == 1 and "narrow ring" in out, out


def test_a_custom_pad_is_measured_on_its_primitives(tmp_path):
    pad = ('(pad "1" thru_hole custom (at 0 0) (size 4.5 4.5) (drill 4.3) (layers "*.Cu" "*.Mask") '
           '(options (clearance outline) (anchor circle)) '
           '(primitives (gr_circle (center 0 0) (end 3.5 0) (width 0) (fill yes))))')
    rc, out = check(tmp_path, [part("MP1", pad)], "--solder", "MP*", "--expect", "1", "--min-ring", "1.0")
    assert rc == 0, out
