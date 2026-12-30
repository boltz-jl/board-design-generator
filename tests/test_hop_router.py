"""tools/hop_router.py: the pure-geometry parts (maze search, run simplification, outline mask, pair detection,
spanning tree). No KiCad needed: the module imports pcbnew only inside its board functions."""
import importlib.util
from pathlib import Path

import pytest

np = pytest.importorskip("numpy")

spec = importlib.util.spec_from_file_location(
    "hop_router", Path(__file__).resolve().parents[1] / "tools" / "hop_router.py")
hr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hr)


def grid(rows):
    """rows of '.' free, '#' wall, 'S' start, 'G' goal -> (free bytes, goal bytes, starts, H, W)"""
    H, W = len(rows), len(rows[0])
    free = bytearray(H * W)
    goal = bytearray(H * W)
    starts = []
    for i, r in enumerate(rows):
        for j, ch in enumerate(r):
            c = i * W + j
            free[c] = ch != "#"
            goal[c] = ch == "G"
            if ch == "S":
                starts.append((0, c))
    return bytes(free), bytes(goal), starts, H, W


def test_astar_goes_round_a_wall_without_cutting_corners():
    f, g, st, H, W = grid(["S..#....",
                           "...#....",
                           "...#..G.",
                           "........"])
    none = bytes(H * W)
    path, dropped = hr.astar([f], none, none, [g], H, W, st, via_cost=10)
    assert path and not dropped
    cells = [c for _, c in path]
    assert all(f[c] for c in cells)
    for a, b in zip(cells, cells[1:]):
        ai, aj = divmod(a, W)
        bi, bj = divmod(b, W)
        assert max(abs(ai - bi), abs(aj - bj)) == 1
        if ai != bi and aj != bj:                       # diagonal: both side cells free
            assert f[ai * W + bj] and f[bi * W + aj]
    assert divmod(cells[-1], W) == (2, 6)


def test_astar_no_path_and_via_to_other_layer():
    f0, _, st, H, W = grid(["S.#...",
                            "..#..."])
    f1, g1, _, _, _ = grid(["......",
                            ".....G"])
    none = bytes(H * W)
    path, _ = hr.astar([f0, f1], none, none, [bytes(H * W), g1], H, W, st, via_cost=5)
    assert path is None                                 # no via allowed: walled in on layer 0
    vias = bytes([1] * (H * W))
    path, _ = hr.astar([f0, f1], vias, none, [bytes(H * W), g1], H, W, st, via_cost=5)
    assert path and {k for k, _ in path} == {0, 1}


def test_astar_drop_ends_in_a_new_via():
    f, _, st, H, W = grid(["S.....",
                           "......"])
    drop = bytearray(H * W)
    drop[5] = 1
    vias = bytes([1] * (H * W))
    path, dropped = hr.astar([f], vias, bytes(H * W), [bytes(H * W)], H, W, st, via_cost=2, drop=bytes(drop))
    assert dropped and path[-1] == (0, 5)


def test_simplify_merges_collinear_steps_and_keeps_octilinear():
    W = 10
    cells = [0, 1, 2, 3, 13, 23, 33]                   # right 3, then down 3
    assert hr.simplify(cells, W) == [0, 3, 33]
    free = bytes([1] * 100)
    assert hr.simplify(cells, W, free=free) == [0, 33]   # the corner pulled onto the 45-degree line
    walled = bytearray(free)
    walled[11] = walled[22] = 0
    out = hr.simplify(cells, W, free=bytes(walled))
    assert out == [0, 3, 33]
    for a, b in zip(out, out[1:]):
        assert hr.line_cells(a, b, W) is not None
    assert hr.line_cells(0, 32, W) is None              # not octilinear


def test_outline_mask_blocks_a_notch():
    # a 10 x 10 board with a 2 mm wide notch cut 6 mm in from the top edge at x 4..6
    ring = [(0, 0), (4, 0), (4, 6), (6, 6), (6, 0), (10, 0), (10, 10), (0, 10)]
    edges = hr.ring_edges([ring])
    fr = hr.Frame(-1, -1, 11, 11, 0.1)
    blocked = hr.outline_blocked(fr, edges, 0.5)

    def at(x, y):
        return bool(blocked[int(round((y - fr.y0) / fr.g)), int(round((x - fr.x0) / fr.g))])
    assert at(5.0, 3.0)                                 # inside the notch: outside the board
    assert at(4.3, 3.0)                                 # 0.3 mm from the notch's side
    assert at(-0.5, 5.0) and at(5, 10.3)                # outside the outline
    assert not at(3.0, 3.0) and not at(5.0, 8.0)        # on the board, clear of every edge
    assert at(5.0, 6.3)                                 # 0.3 mm below the notch's end


def test_point_in_rings_and_segment_distance():
    ring = [(0, 0), (4, 0), (4, 6), (6, 6), (6, 0), (10, 0), (10, 10), (0, 10)]
    assert hr.point_in_rings([ring], 2, 2) and not hr.point_in_rings([ring], 5, 2)
    assert hr.seg_seg_dist((0, 0), (2, 0), (1, -1), (1, 1)) == 0.0
    assert abs(hr.seg_seg_dist((0, 0), (2, 0), (3, 1), (3, 2)) - 2 ** 0.5) < 1e-9


def test_pair_halves_need_their_partner():
    names = {"CLK_P", "CLK_N", "RESET_N", "USB_DP", "USB_DM", "TX_P_A", "TX_N_A", "LED_N1"}
    assert hr.pair_halves(names) == {"CLK_P", "CLK_N", "USB_DP", "USB_DM", "TX_P_A", "TX_N_A"}


def test_mst_edges_join_every_cluster_once():
    anchors = [np.array([[0.0, 0.0]]), np.array([[1.0, 0.0], [5.0, 0.0]]), np.array([[5.0, 1.0]]),
               np.array([[20.0, 0.0]])]
    e = hr.mst_edges(anchors)
    assert len(e) == 3
    assert {frozenset((a, b)) for a, b, *_ in e} == {frozenset((0, 1)), frozenset((1, 2)), frozenset((1, 3))}
    total = sum(d for *_, d in e)
    assert abs(total - (1.0 + 1.0 + 15.0)) < 1e-9


def test_simplify_pulls_a_jog_into_two_legs():
    W = 20
    cells = [20 + j for j in range(6)] + [40 + j for j in range(5, 12)]   # right 5, down 1, right 6: a jog
    free = bytes([1] * (W * 5))
    out = hr.simplify(cells, W, free=free)
    assert out[0] == cells[0] and out[-1] == cells[-1] and len(out) <= 3
    for a, b in zip(out, out[1:]):
        assert hr.line_cells(a, b, W) is not None


def test_existing_via_changes_layer_only_where_it_has_copper():
    # layer 0 walled at column 2; the net's through hole at cell 1 has copper on layers 0 and 2, not on layer 1
    f0, _, st, H, W = grid(["S.#...",
                            "..#..."])
    f1, g1, _, _, _ = grid(["......",
                            ".....G"])
    none = bytes(H * W)
    fv0 = bytearray(H * W)
    fv0[1] = 1
    fv1 = bytes(H * W)
    fv2 = bytes(fv0)
    goals = [bytes(H * W), g1, bytes(H * W)]
    path, _ = hr.astar([f0, f1, f1], none, [bytes(fv0), fv1, fv2], goals, H, W, st, via_cost=5)
    assert path is None                     # no copper on layer 1: no change to it there
    path, _ = hr.astar([f0, f1, f1], none, [bytes(fv0), bytes(fv0), fv2], goals, H, W, st, via_cost=5)
    assert path and path[-1][0] == 1
