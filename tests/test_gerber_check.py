"""tools/gerber_check.py on synthetic Gerber, Excellon and IPC-D-356 files (tests/gerber_fixtures.py).

Adapted from studio-edul/pcb-layout-skill tests/test_tools.py (MIT); the CRLF and net-tie cases are ours.
Skipped when numpy, Pillow or scipy is missing.
"""
import contextlib
import importlib.util
import io
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import gerber_fixtures as fixtures  # noqa: E402

try:
    import numpy, PIL, scipy  # noqa: F401,E401
    HAVE_RASTER = True
except ImportError:
    HAVE_RASTER = False


def load():
    spec = importlib.util.spec_from_file_location("gerber_check", HERE.parent / "tools" / "gerber_check.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def call(mod, *args):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = mod.main([str(a) for a in args])
    return rc, out.getvalue()


@unittest.skipUnless(HAVE_RASTER, "needs numpy, Pillow, scipy")
class GerberCheck(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.gc = load()
        cls.tmp = tempfile.TemporaryDirectory()
        cls.t = Path(cls.tmp.name)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def board(self, name, **kw):
        return fixtures.write(self.t / name, **kw)

    def test_layers_are_recognised(self):
        for inch in (False, True):
            d, _ = self.board(f"layers{inch}", inch=inch)
            roles = self.gc.classify(self.gc.read_release(d))
            self.assertEqual([o for o, _ in roles["copper"]], [1, 99])
            for k in ("mask_top", "mask_bottom", "silk_top", "outline"):
                self.assertIn(k, roles)
            self.assertEqual(sorted(p for _, p in roles["drill"]), [False, True])

    def test_clean_board_metric_and_inch(self):
        for inch in (False, True):
            d, ipc = self.board(f"clean{inch}", inch=inch)
            rc, out = call(self.gc, "netcheck", d, "--ipc", ipc)
            self.assertEqual(rc, 0, out)
            self.assertIn("SUMMARY shorts 0, opens 0, pads without copper 0, undrilled 0", out)

    def test_wrapped_macro_primitive(self):
        # KiCad wraps a long outline primitive (a free-form pad) onto the next line with CRLF, inside the list of
        # numbers (seen on a real board's mask layer).
        body = "4,1,4,0.0,0.0,1.0,0.0,1.0,\r\n1.0,0.0,1.0,0.0,0.0,0*"
        (dark, shape), = self.gc.macro_shapes(body, [])
        self.assertTrue(dark)
        self.assertEqual(shape[0], "poly")
        self.assertIn((1.0, 1.0), [tuple(round(c, 6) for c in pt) for pt in shape[1]])

    def test_short_is_found(self):
        d, ipc = self.board("short", short=True)
        rc, out = call(self.gc, "netcheck", d, "--ipc", ipc)
        self.assertEqual(rc, 1)
        self.assertIn("ERROR SHORT", out)
        self.assertIn("SUMMARY shorts 1, opens 0", out)

    def test_net_tie_short_is_accepted_only_for_net_tie_parts(self):
        # The same bridge between nets A and B, but across the pads of a net-tie part NT1 (R1 renamed).
        d, ipc = self.board("tie", short=True)
        ipc.write_text(ipc.read_text().replace("R1    -", "NT1   -"))
        rc, out = call(self.gc, "netcheck", d, "--ipc", ipc)
        self.assertEqual(rc, 0, out)
        self.assertIn("INFO  NET_TIE A / B", out)
        self.assertIn("net ties 1", out)
        rc, out = call(self.gc, "netcheck", d, "--ipc", ipc, "--net-tie", "")    # ties switched off: a short again
        self.assertEqual(rc, 1, out)
        self.assertIn("ERROR SHORT", out)

    def test_second_short_beside_a_net_tie_is_still_a_short(self):
        # NT1 ties A and B on purpose; a second bridge (U1-1 to J1 on the bottom) joins them again away from it.
        d, ipc = self.board("tie2", short=True, short2=True)
        ipc.write_text(ipc.read_text().replace("R1    -", "NT1   -"))
        rc, out = call(self.gc, "netcheck", d, "--ipc", ipc)
        self.assertEqual(rc, 1, out)
        self.assertIn("ERROR SHORT", out)
        self.assertIn("also meet away from it", out)
        self.assertNotIn("NET_TIE", out)

    def test_missing_tie_copper_with_a_stray_bridge_is_a_short(self):
        # No copper under NT1 at all; a stray bridge elsewhere does the joining.
        d, ipc = self.board("tie3", short=False, short2=True)
        ipc.write_text(ipc.read_text().replace("R1    -", "NT1   -"))
        rc, out = call(self.gc, "netcheck", d, "--ipc", ipc)
        self.assertEqual(rc, 1, out)
        self.assertIn("ERROR SHORT", out)

    def test_bridge_on_the_other_layer_under_a_tie_is_a_short(self):
        # NT1 is a top-side part. A bottom-layer A-B bridge under it, with and without the tie copper on top.
        for short in (True, False):
            d, ipc = self.board(f"tie_under{short}", short=short, under=True)
            ipc.write_text(ipc.read_text().replace("R1    -", "NT1   -"))
            rc, out = call(self.gc, "netcheck", d, "--ipc", ipc)
            self.assertEqual(rc, 1, out)
            self.assertIn("ERROR SHORT", out)
            self.assertNotIn("NET_TIE", out)

    def diagonal_tie(self, name, tie_copper, stray):
        # NT1 with pads far apart on a diagonal: pin 1 = B at (4,6) (was R1-2), pin 2 = A at (10,16) (was X1-1, joined
        # to the via). Optionally the tie's own copper between them; optionally a stray A-B bridge from the via (10,10)
        # down to net B's track at (10,6): inside the two pads' bounding box, but about 5 mm off the line between them
        # and touching neither tie pad.
        d, ipc = self.board(name)
        top = d / "test-F_Cu.gbr"
        w = fixtures.Writer(False)
        extra = w.xy(10, 16, 2) + w.xy(10, 10, 1)
        if tie_copper:
            extra += w.xy(4, 6, 2) + w.xy(10, 16, 1)
        if stray:
            extra += w.xy(10, 10, 2) + w.xy(10, 6, 1)
        top.write_text(top.read_text().replace("G36*", extra + "G36*", 1))
        t = ipc.read_text().replace("327B                R1    -2", "327B                NT1   -1")
        ipc.write_text(t.replace("327N/C              X1    -1", "327A                NT1   -2"))
        return call(self.gc, "netcheck", d, "--ipc", ipc)

    def test_diagonal_tie_is_accepted_but_a_stray_bridge_beside_it_is_not(self):
        rc, out = self.diagonal_tie("diag_tie", tie_copper=True, stray=False)
        self.assertEqual(rc, 0, out)
        self.assertIn("NET_TIE A / B", out)
        for tie_copper in (True, False):            # with the tie copper: a second joint; without: the stray joins alone
            rc, out = self.diagonal_tie(f"diag_stray{tie_copper}", tie_copper=tie_copper, stray=True)
            self.assertEqual(rc, 1, out)
            self.assertIn("ERROR SHORT", out)

    def test_missing_via_is_an_open(self):
        d, ipc = self.board("open", via=False)
        rc, out = call(self.gc, "netcheck", d, "--ipc", ipc)
        self.assertEqual(rc, 1)
        self.assertIn("ERROR OPEN  A:", out)
        self.assertIn("NO_DRILL via (A) at (10.00, 10.00)", out)

    def test_mirrored_netlist_is_detected(self):
        d, ipc = self.board("mirror", inch=True, mirror_y=True)
        rc, out = call(self.gc, "netcheck", d, "--ipc", ipc)
        self.assertEqual(rc, 0, out)
        self.assertIn("mirrored", out)

    def test_render_reports_silk_on_pads_and_edge(self):
        d, _ = self.board("render")
        rc, out = call(self.gc, "render", d, "--out", self.t / "prev")
        self.assertEqual(rc, 0)
        self.assertTrue((self.t / "prev_top.png").exists() and (self.t / "prev_bottom.png").exists())
        silk = float(out.split("silk on mask openings ")[1].split(" mm2")[0])
        self.assertGreater(silk, 0.05)
        d2, _ = self.board("render_clean", silk_on_pad=False)
        _, out2 = call(self.gc, "render", d2, "--out", self.t / "prev2")
        self.assertIn("silk on mask openings 0.000 mm2", out2)
        self.assertIn("copper to board edge min 3.0", out2)

    def test_diff_finds_only_the_change(self):
        a, _ = self.board("diff_a")
        b, _ = self.board("diff_b", short=True)
        rc, out = call(self.gc, "diff", a, b)
        self.assertEqual(rc, 1)
        self.assertIn("DIFF  copper L1: 0 only in A, 1 only in B (x 4.00..4.00, y 6.00..10.00)", out)
        self.assertIn("same  copper L99", out)
        rc, out = call(self.gc, "diff", a, a)
        self.assertEqual(rc, 0, out)

    def test_ipc_units(self):
        rows = self.gc.parse_ipc356(fixtures.ipc356(inch=True))
        r1 = [r for r in rows if r["ref"] == "R1" and r["pin"] == "1"][0]
        self.assertAlmostEqual(r1["x"], 4.0, delta=0.003)
        self.assertEqual([r["layer"] for r in rows if r["ref"] in ("VIA", "U1")], ["through", "bottom"])
        self.assertTrue(any(r["net"].startswith("N/C:") for r in rows))


if __name__ == "__main__":
    unittest.main()
