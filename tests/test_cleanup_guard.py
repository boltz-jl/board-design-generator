"""The clean-up guard (bdgen/cleanup_guard.py) and the clean-up tools it guards.

The guard tests need no KiCad. The tool tests run tidy_routes, redraw45, angle_fix, octi_reroute and rm_dangling
in KiCad's Python on small synthetic boards (regress/lib/synth_board.py) and are skipped without it; the three
that need shapely are skipped too when KiCad's Python cannot import it (BDGEN_PYLIB, tools/_boardgeo.py).
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "regress" / "lib")]
from bdgen import cleanup_guard as cg  # noqa: E402
from bdgen import fixers as fx  # noqa: E402
from bdgen import pcb_diff  # noqa: E402
from bdgen.layout.constraints import LengthGroup, RoutingRules  # noqa: E402
from synth_board import board, chain, pad, track, via, write, zone  # noqa: E402

ROUTING = RoutingRules(pairs=[("CKA", "CKB")], pair_skew_mm={"default": 0.1},
                       length_groups=[LengthGroup("G", nets=("M0", "M1"), tolerance_mm=0.3)])


def _snap(text, tmp_path, name):
    p = write(tmp_path / f"{name}.kicad_pcb", text)
    return cg.snap(str(p))


def _pads3(net="SIG"):
    return [pad("R1", "1", net, (0, 0)), pad("R2", "1", net, (10, 2)), pad("R3", "1", net, (5, -5))]


# ------------------------------------------------------------------------------------------------ connectivity

@pytest.mark.parametrize("off,joined", [(0.0, True), (0.08, True), (0.19, True), (0.25, False)])
def test_islands_follow_kicads_connection_reach(tmp_path, off, joined):
    """A branch end joins a host track when it lies within half the two widths of its centre line."""
    t = chain("SIG", [(0, 0), (10, 0)]) + [track("SIG", (5, -5), (5, -off))]
    p = [pad("R1", "1", "SIG", (0, 0)), pad("R2", "1", "SIG", (10, 0)), pad("R3", "1", "SIG", (5, -5))]
    s = _snap(board(tracks=t, pads=p), tmp_path, "b")
    assert cg.islands(s.board, "SIG") == (1 if joined else 2)


def test_islands_through_a_via_and_a_fill(tmp_path):
    t = [track("GND", (0, 0), (3, 0)), track("GND", (3, 0), (6, 0), layer="B.Cu")]
    p = [pad("R1", "1", "GND", (0, 0)), pad("R2", "1", "GND", (15, 0))]
    fill = [(10, -3), (20, -3), (20, 3), (10, 3)]
    s = _snap(board(tracks=t, vias=[via("GND", (3, 0))], pads=p), tmp_path, "a")
    assert cg.islands(s.board, "GND") == 2                      # the B.Cu track ends short of the second pad
    s = _snap(board(tracks=t + [track("GND", (6, 0), (12, 0))], vias=[via("GND", (3, 0))], pads=p,
                    zones=[zone("GND", "F.Cu", fill)]), tmp_path, "b")
    assert cg.islands(s.board, "GND") == 2                      # on F.Cu now, but no via at (6, 0)
    s = _snap(board(tracks=t + [track("GND", (6, 0), (12, 0))], vias=[via("GND", (3, 0)), via("GND", (6, 0))],
                    pads=p, zones=[zone("GND", "F.Cu", fill)]), tmp_path, "c")
    assert cg.islands(s.board, "GND") == 1                      # the track ends in the fill round the pad


def test_floating_copper_is_no_piece(tmp_path):
    """A stub or via that reaches no pad and no fill is debris (removing it is no open)."""
    t = chain("SIG", [(0, 0), (10, 0)]) + [track("SIG", (20, 5), (22, 5))]
    p = [pad("R1", "1", "SIG", (0, 0)), pad("R2", "1", "SIG", (10, 0))]
    s = _snap(board(tracks=t, vias=[via("SIG", (25, 5))], pads=p), tmp_path, "b")
    assert cg.islands(s.board, "SIG") == 1


# ---------------------------------------------------------------------------------------------------- checks

def test_check_sees_an_opened_near_t_and_nothing_on_a_good_edit(tmp_path):
    host = chain("SIG", [(0, 0), (4, 0), (8, 0), (10, 2)])
    br = [track("SIG", (5, -5), (5, -0.08))]
    a = _snap(board(tracks=host + br, pads=_pads3()), tmp_path, "a")
    pulled = chain("SIG", [(0, 0), (2, 2), (10, 2)])               # what the old tidy_routes wrote
    b = _snap(board(tracks=pulled + [track("SIG", (5, -5), (5, 0))], pads=_pads3()), tmp_path, "b")
    assert [p.kind for p in cg.check(a, b)] == ["opens"]
    good = chain("SIG", [(0, 0), (5, 0), (8, 0), (10, 2)]) + [track("SIG", (5, -5), (5, 0))]
    assert cg.check(a, _snap(board(tracks=good, pads=_pads3()), tmp_path, "c")) == []


def test_check_pair_coupling_and_skew(tmp_path):
    g = 0.45
    P = chain("SIG_P", [(0, 0), (4, 0), (6, 0.6), (12, 0.6)])
    N = chain("SIG_N", [(0, g), (4, g), (6, 0.6 + g), (12, 0.6 + g)])
    a = _snap(board(tracks=P + N), tmp_path, "a")
    apart = chain("SIG_P", [(0, 0), (11.4, 0), (12, 0.6)]) + chain("SIG_N", [(0, g), (0.6, 0.6 + g), (12, 0.6 + g)])
    probs = cg.check(a, _snap(board(tracks=apart), tmp_path, "b"))
    assert [p.kind for p in probs] == ["pair-coupling"] and set(probs[0].nets) == {"SIG_P", "SIG_N"}
    together = chain("SIG_P", [(0, 0), (4.5, 0), (6.5, 0.6), (12, 0.6)]) + \
        chain("SIG_N", [(0, g), (4.5, g), (6.5, 0.6 + g), (12, 0.6 + g)])           # the jog moved as one
    assert [p.kind for p in cg.check(a, _snap(board(tracks=together), tmp_path, "c"))] == []
    longer = P + chain("SIG_N", [(0, g), (4, g), (6, 0.6 + g), (12, 0.6 + g), (12, 2), (12.5, 2)])
    probs = cg.check(a, _snap(board(tracks=longer), tmp_path, "d"))
    assert "pair-skew" in [p.kind for p in probs]                 # no tolerance declared: may grow 0.05 mm


def test_check_length_group_and_declared_pair_need_the_routing_section(tmp_path):
    M = chain("M0", [(0, -3), (12, -3)]) + chain("M1", [(0, -6), (4, -6), (4, -5), (5, -5), (5, -6), (10, -6)])
    C = chain("CKA", [(0, 3), (12, 3)]) + chain("CKB", [(0, 6), (4, 6), (4, 7), (5, 7), (5, 6), (10, 6)])
    a = _snap(board(tracks=M + C), tmp_path, "a")
    flat = chain("M0", [(0, -3), (12, -3)]) + chain("M1", [(0, -6), (10, -6)]) + \
        chain("CKA", [(0, 3), (12, 3)]) + chain("CKB", [(0, 6), (10, 6)])
    b = _snap(board(tracks=flat), tmp_path, "b")
    assert cg.check(a, b) == []                                   # nothing declared: nothing to keep
    probs = cg.check(a, b, cg.Options(routing=ROUTING))
    assert sorted(p.kind for p in probs) == ["length-group", "pair-skew"]
    assert {n for p in probs for n in p.nets} == {"M1", "CKA", "CKB"}


def test_check_locked_and_parts(tmp_path):
    t = [track("A", (0, 0), (5, 0), locked=True), track("A", (5, 0), (10, 0))]
    p = [pad("R1", "1", "A", (0, 0)), pad("R2", "1", "A", (10, 0))]
    a = _snap(board(tracks=t, pads=p), tmp_path, "a")
    moved = [track("A", (0, 0), (5, 0.1), locked=True), track("A", (5, 0.1), (10, 0))]
    assert [x.kind for x in cg.check(a, _snap(board(tracks=moved, pads=p), tmp_path, "b"))] == ["locked"]
    p2 = [pad("R1", "1", "A", (0, 0)), pad("R2", "1", "A", (10, 0.5))]
    assert "footprint" in [x.kind for x in cg.check(a, _snap(board(tracks=t, pads=p2), tmp_path, "c"))]


# ---------------------------------------------------------------------------------------------------- revert

def test_enforce_reverts_only_the_bad_net_and_crowded_neighbours(tmp_path):
    host = chain("SIG", [(0, 0), (4, 0), (8, 0), (10, 2)])
    br = [track("SIG", (5, -5), (5, -0.08))]
    other = chain("OTH", [(0, 4), (3, 4), (3.3, 4.3), (12, 4.3)])
    far = chain("FAR", [(0, 8), (3, 8), (3.3, 8.3), (12, 8.3)])
    pads = _pads3() + [pad("R4", "1", "OTH", (0, 4)), pad("R5", "1", "OTH", (12, 4.3)),
                       pad("R6", "1", "FAR", (0, 8)), pad("R7", "1", "FAR", (12, 8.3))]
    before = write(tmp_path / "a.kicad_pcb", board(tracks=host + br + other + far, pads=pads))
    # SIG pulled up (opens its branch); OTH straightened into where SIG's old copper ran; FAR straightened alone
    after_t = chain("SIG", [(0, 0), (2, 2), (10, 2)]) + [track("SIG", (5, -5), (5, 0))] + \
        chain("OTH", [(0, 4), (0, 0.3), (12, 0.3), (12, 4.3)]) + chain("FAR", [(0, 8), (0.3, 8.3), (12, 8.3)])
    after = write(tmp_path / "b.kicad_pcb", board(tracks=after_t, pads=pads))
    rep = cg.enforce(before, after)
    assert rep["reverted"] == ["OTH", "SIG"] and rep["crowded"] == ["OTH"] and not rep["undone"]
    s = cg.snap(str(after))
    assert cg.islands(s.board, "SIG") == 1 and len(s.copper["FAR"]) == 2
    assert cg.check(cg.snap(str(before)), s) == []


def test_enforce_writes_net_codes_into_a_board_with_a_net_table(tmp_path):
    a = """(kicad_pcb (version 20241229)
  (layers (0 "F.Cu" signal) (31 "B.Cu" signal))
  (net 0 "") (net 1 "S") (net 2 "T")
  (footprint "r" (layer "F.Cu") (at 0 0) (property "Reference" "R1")
    (pad "1" smd rect (at 0 0) (size 0.8 0.8) (layers "F.Cu") (net 1 "S"))
    (pad "2" smd rect (at 10 0) (size 0.8 0.8) (layers "F.Cu") (net 1 "S")))
  (segment (start 0 0) (end 10 0) (width 0.2) (layer "F.Cu") (net 1) (uuid "s1"))
)
"""
    b = a.replace("(end 10 0)", "(end 9 0)")
    (tmp_path / "a.kicad_pcb").write_text(a, encoding="utf-8")
    (tmp_path / "b.kicad_pcb").write_text(b.replace('(net 1 "S")', '(net 7 "S")').replace("(net 1)", "(net 7)")
                                          .replace('(net 2 "T")', '(net 8 "T")'), encoding="utf-8")
    rep = cg.enforce(tmp_path / "a.kicad_pcb", tmp_path / "b.kicad_pcb")
    out = (tmp_path / "b.kicad_pcb").read_text(encoding="utf-8")
    assert rep["reverted"] == ["S"]
    assert '(segment (start 0 0) (end 10 0) (width 0.2) (layer "F.Cu") (net 7) (uuid "s1"))' in out
    pcb_diff.parse(out)                                          # still one balanced board


def test_enforce_undoes_a_moved_part(tmp_path):
    p = [pad("R1", "1", "A", (0, 0)), pad("R2", "1", "A", (10, 0))]
    a = write(tmp_path / "a.kicad_pcb", board(tracks=[track("A", (0, 0), (10, 0))], pads=p))
    b = write(tmp_path / "b.kicad_pcb", board(tracks=[track("A", (0, 0), (10, 0))], pads=p[:1] +
                                              [pad("R2", "1", "A", (11, 0))]))
    rep = cg.enforce(a, b)
    assert rep["undone"] and b.read_text(encoding="utf-8") == a.read_text(encoding="utf-8")


def test_load_routing_from_json(tmp_path):
    j = tmp_path / "spec.json"
    j.write_text(json.dumps({"routing": {"pairs": [["CKA", "CKB"]], "length_groups": {
        "G": {"nets": ["M0", "M1"], "tolerance_mm": 0.3}}}}), encoding="utf-8")
    r = cg.load_routing(str(j))
    assert r.pairs == [("CKA", "CKB")] and r.length_groups[0].tolerance_mm == 0.3
    assert cg.pairs({"CKA", "CKB", "D_P", "D_N", "RST_N"}, r) == {"CK": ("CKA", "CKB"), "D": ("D_P", "D_N")}


# ------------------------------------------------------------------------------------------------- fixers

def test_fixer_refuses_a_result_that_opens_a_net_before_drc(tmp_path):
    host = chain("SIG", [(0, 0), (4, 0), (8, 0), (10, 2)])
    text = board(tracks=host + [track("SIG", (5, -5), (5, 0))], pads=_pads3())
    (tmp_path / "hw").mkdir()
    write(tmp_path / "hw" / "b.kicad_pcb", text)
    pulled = board(tracks=chain("SIG", [(0, 0), (2, 2), (10, 2)]) + [track("SIG", (5, -5), (5, 0))], pads=_pads3())

    def step(ctx):
        ctx.after.write_text(pulled, encoding="utf-8")
        return True, "pulled"
    f = fx.Fixer("pull", ("route.jog",), 0.9, frozenset({"track:add", "track:remove", "track:change"}), "t", "t",
                 step, None)
    c = {"unconnected": 0, "errors": 0, "warnings": 0, "types": {}, "json": None}
    res = fx.run_fixer("pull", tmp_path, "hw/b.kicad_pcb", fixer=f, counts=lambda p: dict(c))
    assert res["outcome"] == "refused" and any("connected piece" in p for p in res["problems"])
    assert (tmp_path / "hw" / "b.kicad_pcb").read_text(encoding="utf-8") == text


def test_track_fixers_may_change_fills():
    for name in ("tidy-routes", "angle-fix", "redraw45", "rm-dangling"):
        assert "zone-fill:change" in fx.REGISTRY[name].scope


# ------------------------------------------------------------------------------------- the tools, in KiCad

def _kicad_python():
    try:
        from bdgen.backends.kicad import find_python
        return find_python()
    except Exception:
        return None


KPY = _kicad_python()
needs_kicad = pytest.mark.skipif(KPY is None, reason="KiCad's Python not found")


def _has_shapely():
    if KPY is None:
        return False
    code = "import sys, os; d = os.environ.get('BDGEN_PYLIB'); d and sys.path.insert(0, d); import shapely"
    return subprocess.run([KPY, "-c", code], capture_output=True).returncode == 0


needs_shapely = pytest.mark.skipif(not _has_shapely(), reason="KiCad's Python cannot import shapely (BDGEN_PYLIB)")


def _tool(tool, *args):
    r = subprocess.run([KPY, "-X", "utf8", str(ROOT / "tools" / tool), *map(str, args)], capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=300, env=dict(os.environ))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return r.stdout


def _near_t_board(tmp_path):
    host = chain("SIG", [(0, 0), (4, 0), (8, 0), (10, 2)])
    return write(tmp_path / "nt.kicad_pcb", board(tracks=host + [track("SIG", (5, -5), (5, -0.08))], pads=_pads3()))


@needs_kicad
@pytest.mark.parametrize("passes", ["snap,pull,chamfer", "pull"])
def test_tidy_routes_splits_a_near_t_host(tmp_path, passes):
    """Without the guard: tidy_routes itself keeps the near-T (before: unconnected 0 -> 1, BDG-O-002)."""
    b = _near_t_board(tmp_path)
    out = tmp_path / "o.kicad_pcb"
    log = _tool("tidy_routes.py", b, out, "--passes", passes, "--no-guard")
    assert "near-T ends moved onto the host" in log
    assert cg.check_files(b, out) == []


def _t_on_odd_board(tmp_path):
    t = chain("SIG", [(0, 0), (4, 0), (6, 0.6), (12, 0.6)]) + [track("SIG", (5, -5), (5, 0.3))]
    p = [pad("R1", "1", "SIG", (0, 0)), pad("R2", "1", "SIG", (12, 0.6)), pad("R3", "1", "SIG", (5, -5))]
    return write(tmp_path / "tr.kicad_pcb", board(tracks=t, pads=p))


@needs_shapely
def test_redraw45_keeps_a_t_on_its_window(tmp_path):
    """Without the guard: redraw45 no longer re-draws a window off a T on its middle."""
    b = _t_on_odd_board(tmp_path)
    out = tmp_path / "o.kicad_pcb"
    _tool("redraw45.py", b, out, "--no-guard")
    assert cg.check_files(b, out) == []


@needs_shapely
def test_octi_reroute_opening_a_t_is_reverted_by_the_guard(tmp_path):
    b = _t_on_odd_board(tmp_path)
    out = tmp_path / "o.kicad_pcb"
    log = _tool("octi_reroute.py", b, out)
    assert cg.check_files(b, out) == []
    rep = json.loads((tmp_path / "o.guard.json").read_text(encoding="utf-8"))
    assert rep["reverted"] == ["SIG"] and "reverted net(s): SIG" in log


@needs_shapely
@pytest.mark.parametrize("tool", ["redraw45.py", "angle_fix.py", "octi_reroute.py"])
def test_pairs_are_left_alone(tmp_path, tool):
    g = 0.45
    P = chain("SIG_P", [(0, 0), (4, 0), (6, 0.6), (12, 0.6)])
    N = chain("SIG_N", [(0, g), (4, g), (6, 0.6 + g), (12, 0.6 + g)])
    pp = [pad("U1", "1", "SIG_P", (0, 0), (0.25, 0.25)), pad("U1", "2", "SIG_N", (0, g), (0.25, 0.25)),
          pad("U2", "1", "SIG_P", (12, 0.6), (0.25, 0.25)), pad("U2", "2", "SIG_N", (12, 0.6 + g), (0.25, 0.25))]
    b = write(tmp_path / "p.kicad_pcb", board(tracks=P + N, pads=pp))
    out = tmp_path / "o.kicad_pcb"
    _tool(tool, b, out, "--no-guard")
    sa, so = cg.snap(str(b)), cg.snap(str(out))
    for net in ("SIG_P", "SIG_N"):
        assert sorted(x[0] for x in sa.copper[net]) == sorted(x[0] for x in so.copper[net])


def _len_board(tmp_path):
    M = chain("M0", [(0, -3), (12, -3)]) + chain("M1", [(0, -6), (4, -6), (4, -5), (5, -5), (5, -6), (10, -6)])
    C = chain("CKA", [(0, 3), (12, 3)]) + chain("CKB", [(0, 6), (4, 6), (4, 7), (5, 7), (5, 6), (10, 6)])
    mp = [pad("U3", "1", "M0", (0, -3)), pad("U4", "1", "M0", (12, -3)), pad("U3", "2", "M1", (0, -6)),
          pad("U4", "2", "M1", (10, -6)), pad("U5", "1", "CKA", (0, 3)), pad("U6", "1", "CKA", (12, 3)),
          pad("U5", "2", "CKB", (0, 6)), pad("U6", "2", "CKB", (10, 6))]
    spec = tmp_path / "spec.json"
    spec.write_text(json.dumps({"routing": {"pairs": [["CKA", "CKB"]], "pair_skew_mm": {"default": 0.1},
                                            "length_groups": {"G": {"nets": ["M0", "M1"], "tolerance_mm": 0.3}}}}),
                    encoding="utf-8")
    return write(tmp_path / "len.kicad_pcb", board(tracks=M + C, pads=mp)), spec


@needs_kicad
def test_tidy_routes_keeps_length_budgets_with_the_layout_spec(tmp_path):
    b, spec = _len_board(tmp_path)
    out = tmp_path / "o.kicad_pcb"
    _tool("tidy_routes.py", b, out, "--layout-spec", spec, "--no-guard")
    assert cg.check_files(b, out, cg.Options(routing=cg.load_routing(str(spec)))) == []


@needs_shapely
@pytest.mark.parametrize("tool", ["redraw45.py", "angle_fix.py", "octi_reroute.py"])
def test_length_budgets_survive_with_the_guard(tmp_path, tool):
    b, spec = _len_board(tmp_path)
    out = tmp_path / "o.kicad_pcb"
    _tool(tool, b, out, "--layout-spec", spec)
    assert cg.check_files(b, out, cg.Options(routing=cg.load_routing(str(spec)))) == []


@needs_kicad
def test_rm_dangling_puts_back_a_track_carrying_a_t(tmp_path):
    t = [track("PWR", (0, 0), (8, 0), 0.3), track("PWR", (5, -5), (5, 0), 0.3)]
    p = [pad("R1", "1", "PWR", (0, 0)), pad("R2", "1", "PWR", (5, -5))]
    b = write(tmp_path / "rd.kicad_pcb", board(tracks=t, pads=p))
    drc = tmp_path / "drc.json"
    drc.write_text(json.dumps({"violations": [{"type": "track_dangling", "items": [
        {"description": "Track [PWR] on F.Cu, length 8.0000 mm", "pos": {"x": 8.0, "y": 0.0}}]}],
        "unconnected_items": []}), encoding="utf-8")
    out = tmp_path / "o.kicad_pcb"
    log = _tool("rm_dangling.py", b, out, drc)
    assert "removed 1" in log and "reverted net(s): PWR" in log
    assert cg.check_files(b, out) == []


def _locked_board(tmp_path):
    Lk = chain("LK", [(0, 5), (3, 5), (3.15, 5.1), (8, 5.1)]) + [track("LK", (3, 5), (3, 9), locked=True)]
    Lk += chain("LK2", [(0, -5), (4, -5), (6, -4.4), (10, -4.4)]) + [track("LK2", (6, -4.4), (6, -8), locked=True)]
    Lk += chain("LK3", [(12, 0), (14, 0)], locked=True) + chain("LK3", [(14, 0), (16, 0.7), (20, 0.7)])
    lp = [pad("U7", "1", "LK", (0, 5)), pad("U8", "1", "LK", (8, 5.1)), pad("U9", "1", "LK", (3, 9)),
          pad("U7", "2", "LK2", (0, -5)), pad("U8", "2", "LK2", (10, -4.4)), pad("U9", "2", "LK2", (6, -8)),
          pad("U10", "1", "LK3", (12, 0)), pad("U10", "2", "LK3", (20, 0.7))]
    return write(tmp_path / "lk.kicad_pcb", board(tracks=Lk, pads=lp))


@needs_shapely
@pytest.mark.parametrize("tool", ["tidy_routes.py", "redraw45.py", "angle_fix.py", "octi_reroute.py"])
def test_locked_copper_is_not_disturbed(tmp_path, tool):
    """Locked tracks beside wrong geometry, at a joint, a T and a chain end: no tool moves them or what they join
    (without the guard: the tools themselves)."""
    b = _locked_board(tmp_path)
    out = tmp_path / "o.kicad_pcb"
    _tool(tool, b, out, "--no-guard")
    sa, so = cg.snap(str(b)), cg.snap(str(out))
    for net in ("LK", "LK2", "LK3"):
        assert sorted(x[0] for x in sa.copper[net] if x[1]) == sorted(x[0] for x in so.copper[net] if x[1])
    assert cg.check(sa, so) == []
