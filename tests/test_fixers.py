"""Registered fixers: the item diff, the scope and lock checks, the DRC guard, propose/approve, the history and the
promotion rule, and the adapters' fix entries. Synthetic boards and fake DRC counts: no KiCad needed."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import harness  # noqa: E402
from bdgen import fixers as fx  # noqa: E402
from bdgen import harness_adapter as ha  # noqa: E402
from bdgen import pcb_diff  # noqa: E402

BOARD = """(kicad_pcb (version 20241229) (generator "test")
  (net 0 "")
  (net 1 "GND")
  (net 2 "SIG")
  (footprint "R_0603" (locked yes) (layer "F.Cu") (uuid "fp-locked") (at 10 10 0)
    (property "Reference" "R1") (pad "1" smd rect (at -0.8 0) (size 0.8 0.9) (layers "F.Cu") (net 2 "SIG")))
  (footprint "C_0402" (layer "F.Cu") (uuid "fp-free") (at 20 10 90)
    (property "Reference" "C1") (pad "1" smd rect (at -0.5 0) (size 0.6 0.6) (layers "F.Cu") (net 1 "GND")))
  (segment (start 9.2 10) (end 15 10) (width 0.2) (layer "F.Cu") (locked yes) (net 2) (uuid "trk-locked"))
  (segment (start 15 10) (end 19.5 10) (width 0.2) (layer "F.Cu") (net 2) (uuid "trk-free"))
  (via (at 15 12) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net 1) (uuid "via-1"))
  (zone (net 1) (net_name "GND") (layer "B.Cu") (uuid "zone-1")
    (polygon (pts (xy 0 0) (xy 30 0) (xy 30 20) (xy 0 20)))
    (filled_polygon (layer "B.Cu") (pts (xy 0.5 0.5) (xy 29.5 0.5) (xy 29.5 19.5))))
)
"""

C0 = {"unconnected": 3, "errors": 2, "warnings": 1, "types": {"clearance": 2, "track_dangling": 1}, "json": None}


def _counts(after):
    """Fake DRC: C0 for the before copy, `after` for the result."""
    return lambda p: dict(C0) if Path(p).parent.name == "before" else ({**after, "json": None} if after else None)


def _fixer(edit, scope=("via:add", "track:add", "track:change"), conf=0.8, name="fake"):
    def step(ctx):
        text = ctx.before.read_text(encoding="utf-8")
        new = edit(text, ctx)
        if new is None:
            return False, "nothing to do"
        ctx.after.write_text(new, encoding="utf-8")
        return True, "edited"
    return fx.Fixer(name, ("drc.fake",), conf, frozenset(scope), "test", "test", step, None)


ADD_VIA = lambda t, c: t.replace("\n)\n", '\n  (via (at 5 5) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net 1) (uuid "via-new"))\n)\n')  # noqa: E731,E501


@pytest.fixture
def design(tmp_path):
    (tmp_path / "hw").mkdir()
    (tmp_path / "hw" / "b.kicad_pcb").write_text(BOARD, encoding="utf-8")
    (tmp_path / "hw" / "b.kicad_pro").write_text("{}", encoding="utf-8")
    return tmp_path


def _board(design):
    return (design / "hw" / "b.kicad_pcb").read_text(encoding="utf-8")


def _history(design):
    return [json.loads(x) for x in (design / ".harness" / fx.HISTORY).read_text(encoding="utf-8").splitlines()]


# ------------------------------------------------------------------------------------------------ item diff

def test_board_items_locked_both_styles_and_kinds():
    items = pcb_diff.board_items(BOARD)
    assert items["footprint:fp-locked"].locked and not items["footprint:fp-free"].locked
    assert items["track:trk-locked"].locked and not items["track:trk-free"].locked
    old = pcb_diff.board_items(BOARD.replace('(segment (start 15 10)', '(segment locked (start 15 10)'))
    assert old["track:trk-free"].locked                       # KiCad 6/7: a bare word in the head
    assert items["via:via-1"].data == {"net": "GND", "at": (15.0, 12.0), "size": 0.6, "drill": 0.3}
    assert items["footprint:fp-free"].data["ref"] == "C1" and items["footprint:fp-free"].data["rot"] == 90


def test_diff_ignores_number_format_and_net_renumbering():
    resaved = (BOARD.replace("(width 0.2)", "(width 0.20)").replace('(net 1 "GND")', '(net 7 "GND")')
               .replace("(net 1)", "(net 7)"))
    assert pcb_diff.diff_items(pcb_diff.board_items(BOARD), pcb_diff.board_items(resaved)) == []


def test_diff_kinds_and_zone_fill_apart():
    refill = BOARD.replace("(xy 29.5 19.5)", "(xy 29.5 19.5) (xy 0.5 19.5)")
    ch = pcb_diff.diff_items(pcb_diff.board_items(BOARD), pcb_diff.board_items(refill))
    assert [(c["kind"], c["op"]) for c in ch] == [("zone-fill", "change")]
    moved = BOARD.replace("(at 20 10 90)", "(at 21 10 90)")
    ch = pcb_diff.diff_items(pcb_diff.board_items(BOARD), pcb_diff.board_items(moved))
    assert [(c["kind"], c["op"]) for c in ch] == [("footprint", "change")]
    assert pcb_diff.scope_problems(ch, {"via:change"}) and not pcb_diff.scope_problems(ch, {"footprint:*"})


# ------------------------------------------------------------------------------------------- guard and scope

def test_guard_refuses_when_unconnected_rises(design):
    res = fx.run_fixer("fake", design, "hw/b.kicad_pcb", fixer=_fixer(ADD_VIA),
                       counts=_counts({**C0, "unconnected": 4}))
    assert res["outcome"] == "refused" and res["exit"] == 1 and "unconnected rose from 3 to 4" in res["reason"]
    assert _board(design) == BOARD
    h = _history(design)
    assert h[-1]["outcome"] == "refused" and h[-1]["fixer"] == "fake" and h[-1]["board"] == "hw/b.kicad_pcb"


def test_guard_refuses_when_one_type_rises_with_the_same_total(design):
    after = {**C0, "types": {"clearance": 1, "track_dangling": 1, "hole_clearance": 1}}
    res = fx.run_fixer("fake", design, "hw/b.kicad_pcb", fixer=_fixer(ADD_VIA), counts=_counts(after))
    assert res["outcome"] == "refused" and "hole_clearance rose from 0 to 1" in res["reason"]
    assert _board(design) == BOARD


def test_guard_refuses_without_counts(design):
    res = fx.run_fixer("fake", design, "hw/b.kicad_pcb", fixer=_fixer(ADD_VIA), counts=lambda p: None)
    assert res["outcome"] == "refused" and "unknown" in res["reason"] and _board(design) == BOARD


def test_locked_items_are_never_touched(design):
    for edit in (lambda t, c: t.replace("(end 15 10) (width 0.2) (layer \"F.Cu\") (locked yes)",
                                        "(end 15 11) (width 0.2) (layer \"F.Cu\") (locked yes)"),
                 lambda t, c: t.replace('(at 10 10 0)', '(at 11 10 0)')):
        res = fx.run_fixer("fake", design, "hw/b.kicad_pcb", fixer=_fixer(edit, scope=("track:*", "footprint:*")),
                           counts=_counts(C0))
        assert res["outcome"] == "refused" and any("locked" in p for p in res["problems"]), res
        assert _board(design) == BOARD


def test_out_of_scope_change_and_no_change_are_refused(design):
    rm = lambda t, c: t.replace('  (via (at 15 12) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net 1) (uuid "via-1"))\n', "")  # noqa: E731,E501
    res = fx.run_fixer("fake", design, "hw/b.kicad_pcb", fixer=_fixer(rm), counts=_counts(C0))
    assert res["outcome"] == "refused" and "via remove is outside" in res["problems"][0]
    res = fx.run_fixer("fake", design, "hw/b.kicad_pcb", fixer=_fixer(lambda t, c: t), counts=_counts(C0))
    assert res["outcome"] == "refused" and "changed nothing" in res["reason"]
    assert _board(design) == BOARD


def test_auto_applies_and_keeps_the_old_board(design):
    res = fx.run_fixer("fake", design, "hw/b.kicad_pcb", fixer=_fixer(ADD_VIA),
                       counts=_counts({**C0, "unconnected": 2}))
    assert res["outcome"] == "applied" and res["exit"] == 0
    assert "via-new" in _board(design)
    work = design / ".harness" / "fixers" / res["id"]
    assert (work / "before" / "b.kicad_pcb").read_text(encoding="utf-8") == BOARD
    assert (work / "before" / "b.kicad_pro").is_file() and (work / "summary.md").is_file()


def test_a_tool_that_writes_the_board_itself_is_rolled_back(design):
    def sneaky(t, c):
        c.board.write_text(t.replace("SIG", "XXX"), encoding="utf-8")
        return ADD_VIA(t, c)
    res = fx.run_fixer("fake", design, "hw/b.kicad_pcb", fixer=_fixer(sneaky), counts=_counts(C0))
    assert res["outcome"] == "rolled-back" and _board(design) == BOARD


# ----------------------------------------------------------------------------------------- propose, approve

def test_propose_does_not_touch_the_board_until_approved(design):
    res = fx.run_fixer("fake", design, "hw/b.kicad_pcb", fixer=_fixer(ADD_VIA, conf=0.4), mode="propose",
                       counts=_counts({**C0, "unconnected": 2}))
    assert res["outcome"] == "proposed" and res["exit"] == 1 and _board(design) == BOARD
    p = design / ".harness" / "proposals" / res["id"]
    for f in ("proposal.json", "summary.md", "patch.diff", "before/b.kicad_pcb", "after/b.kicad_pcb"):
        assert (p / f).is_file(), f
    assert "via-new" in (p / "patch.diff").read_text(encoding="utf-8")
    assert "approve " + res["id"] in (p / "summary.md").read_text(encoding="utf-8")
    assert [d["id"] for d in fx.proposals(design, "pending")] == [res["id"]]
    again = fx.run_fixer("fake", design, "hw/b.kicad_pcb", fixer=_fixer(ADD_VIA, conf=0.4), mode="propose",
                         counts=_counts({**C0, "unconnected": 2}))
    assert again["id"] == res["id"] and "already pending" in again["reason"]
    (design / ".harness" / "blocker.md").write_text("# Blocker: stage routing\n", encoding="utf-8")
    (design / ".harness" / "blocker.json").write_text("{}", encoding="utf-8")
    assert fx.add_to_blocker(design)
    assert res["id"] in (design / ".harness" / "blocker.md").read_text(encoding="utf-8")
    assert json.loads((design / ".harness" / "blocker.json").read_text())["proposals"][0]["id"] == res["id"]
    d = fx.approve(design, res["id"], by="reviewer")
    assert d["status"] == "approved" and "via-new" in _board(design)
    assert [h["outcome"] for h in _history(design)] == ["proposed", "approved"]
    with pytest.raises(fx.FixerError, match="approved, not pending"):
        fx.approve(design, res["id"])


def test_a_proposal_goes_stale_when_the_board_changes(design):
    res = fx.run_fixer("fake", design, "hw/b.kicad_pcb", fixer=_fixer(ADD_VIA, conf=0.4), mode="propose",
                       counts=_counts(C0))
    (design / "hw" / "b.kicad_pcb").write_text(BOARD.replace("(width 0.2)", "(width 0.25)"), encoding="utf-8")
    with pytest.raises(fx.FixerError, match="stale"):
        fx.approve(design, res["id"])
    assert "via-new" not in _board(design) and _history(design)[-1]["outcome"] == "stale"


def test_reject_is_recorded_and_not_proposed_again(design, capsys):
    fake = _fixer(ADD_VIA, conf=0.4)
    res = fx.run_fixer("fake", design, "hw/b.kicad_pcb", fixer=fake, mode="propose", counts=_counts(C0))
    fx.reject(design, res["id"], why="moves copper under a part")
    again = fx.run_fixer("fake", design, "hw/b.kicad_pcb", fixer=fake, mode="propose", counts=_counts(C0))
    assert again["outcome"] == "rejected" and _board(design) == BOARD
    assert [h["outcome"] for h in _history(design)] == ["proposed", "rejected"]


def test_design_may_demote_but_not_promote(design):
    (design / ".harness").mkdir(exist_ok=True)
    (design / ".harness" / "fixers.toml").write_text('[fixer.stitch-pads]\nmode = "propose"\n', encoding="utf-8")
    fake = _fixer(ADD_VIA, name="stitch-pads")
    res = fx.run_fixer("stitch-pads", design, "hw/b.kicad_pcb", fixer=fake, mode="auto", counts=_counts(C0))
    assert res["mode"] == "propose" and res["outcome"] == "proposed" and _board(design) == BOARD
    (design / ".harness" / "fixers.toml").write_text('[fixer.via-nudge]\nmode = "auto"\n', encoding="utf-8")
    with pytest.raises(fx.FixerError, match="auto is earned"):
        fx.local_settings(design)


# --------------------------------------------------------------------------------------------- promotion

def _rec(fixer, outcome, board, at, design="d1"):
    return {"fixer": fixer, "outcome": outcome, "board": board, "at": at, "design": design}


def test_promotion_rule():
    recs = [_rec("via-nudge", "approved", f"b{i % 3}.kicad_pcb", f"2026-12-0{i + 1}") for i in range(5)]
    assert fx.promotion(recs)["via-nudge"]["eligible"]
    assert not fx.promotion(recs[:4])["via-nudge"]["eligible"]                       # 4 clean
    one_board = [dict(r, board="b0.kicad_pcb") for r in recs]
    assert not fx.promotion(one_board)["via-nudge"]["eligible"]                      # 1 board
    reset = recs[:4] + [_rec("via-nudge", "rejected", "b1.kicad_pcb", "2026-12-05")] + recs[4:]
    s = fx.promotion(sorted(reset, key=lambda r: r["at"]))["via-nudge"]
    assert not s["eligible"] and s["clean"] == 1 and s["reset_at"] == "2026-12-05"
    refused = recs + [_rec("via-nudge", "refused", "b0.kicad_pcb", "2026-12-09")]
    assert fx.promotion(refused)["via-nudge"]["eligible"]                            # a refusal is the guard working
    rolled = [_rec("stitch-pads", "applied", "b0", "2026-12-01"), _rec("stitch-pads", "rolled-back", "b1", "2026-12-02")]
    assert fx.promotion(rolled)["stitch-pads"]["demote"]                             # auto fixer: back to propose


def test_history_across_designs(tmp_path):
    for i, d in enumerate(("a", "b")):
        h = tmp_path / d / ".harness"
        h.mkdir(parents=True)
        (h / fx.HISTORY).write_text("\n".join(json.dumps(_rec("rm-dangling", "approved", f"x{j}", f"2026-12-{i}{j}",
                                                               design=d)) for j in range(3)), encoding="utf-8")
    s = fx.promotion(fx.read_history(tmp_path / "a", tmp_path / "b"))["rm-dangling"]
    assert s["clean"] == 6 and s["boards"] == 6 and s["eligible"] and s["mode"] == "propose"


# --------------------------------------------------------------------------------------------- adapters

def test_opts_round_trip():
    o = {"net": "/bus a;b", "x": "1.5", "odd": "~50%"}
    enc = fx.encode_opts(o)
    assert " " not in enc and "%" not in enc and fx.decode_opts(enc) == o
    assert fx.encode_opts({}) == "-" and fx.decode_opts("-") == {}


def test_drc_adapter_offers_registered_fixers():
    ha.AUTO_THRESHOLD = None
    drc = {"source": "hw/b.kicad_pcb", "violations": [
        {"type": "clearance", "severity": "error", "description": "Clearance violation",
         "items": [{"description": "Track [SIG] on F.Cu", "pos": {"x": 1, "y": 2}},
                   {"description": "Via [GND] on F.Cu - B.Cu", "pos": {"x": 15.0, "y": 12.0}}]},
        {"type": "track_dangling", "severity": "warning", "description": "Track has unconnected end",
         "items": [{"description": "Track [/a/SIG] on F.Cu, length 1.2 mm"}]},
        {"type": "courtyards_overlap", "severity": "error", "description": "Courtyards overlap",
         "items": [{"description": "Footprint U1"}, {"description": "Footprint C3"}]},
        {"type": "silk_overlap", "severity": "warning", "description": "Silk", "items": []}],
        "unconnected_items": [
            {"severity": "error", "description": "Missing connection",
             "items": [{"description": "Pad 2 [GND] of C17 on F.Cu"}, {"description": "Pad 1 [GND] of C18 on F.Cu"}]},
            {"severity": "error", "description": "Missing connection",
             "items": [{"description": "Pad 1 [SDA] of U1 on F.Cu"}, {"description": "Pad 3 [SDA] of U2 on F.Cu"}]}]}
    v = [harness.normalize([x], adapter="harness")[0] for x in ha.drc(drc)]
    assert all(not harness.validate_violation(x) for x in v)
    by = {x["id"]: x for x in v}
    nudge = by["drc.clearance"]["fix"][0]
    assert nudge["action"] == "bdgen-fix" and nudge["params"]["mode"] == "propose" and nudge["confidence"] == 1.0
    assert fx.decode_opts(nudge["params"]["opts"]) == {"net": "GND", "x": "15.0", "y": "12.0"}
    assert fx.decode_opts(by["drc.track_dangling"]["fix"][0]["params"]["opts"]) == {"nets": "SIG"}
    assert fx.decode_opts(by["drc.courtyards_overlap"]["fix"][0]["params"]["opts"]) == {"ref": "C3"}
    assert by["drc.silk_overlap"]["fix"] == []
    stitch = v[-2]["fix"][0]
    assert stitch["params"]["fixer"] == "stitch-pads" and stitch["params"]["mode"] == "auto"
    assert fx.decode_opts(stitch["params"]["opts"]) == {"pads": "C17.2,C18.1"} and stitch["touches"] == ["hw/b.kicad_pcb"]
    assert v[-1]["fix"] == []


def test_threshold_splits_auto_and_propose():
    try:
        ha.AUTO_THRESHOLD = None
        f = list(ha.route_metrics({"board": "hw/b.kicad_pcb", "counts": {"jog": 3}}))[0]["fix"]
        assert [(e["params"]["fixer"], e["params"]["mode"]) for e in f] == [
            ("tidy-routes", "auto"), ("angle-fix", "propose"), ("redraw45", "propose")]
        ha.AUTO_THRESHOLD = 0.9
        f = list(ha.route_metrics({"board": "hw/b.kicad_pcb", "counts": {"jog": 3}}))[0]["fix"]
        assert {e["params"]["mode"] for e in f} == {"propose"}
    finally:
        ha.AUTO_THRESHOLD = None


def test_every_registered_fixer_is_sane():
    for f in fx.REGISTRY.values():
        assert 0 < f.confidence <= 1 and f.scope and f.violations and callable(f.step) and callable(f.opts_for)
        assert all(":" in s and s.split(":")[0] in {"footprint", "track", "via", "zone", "zone-fill", "graphic",
                                                    "group"} for s in f.scope), f.name
        assert "footprint:change" not in f.scope or f.confidence < fx.AUTO_THRESHOLD    # moving parts is proposed


# ------------------------------------------------------------------------------------- through the harness

def test_repair_lists_pending_proposals_in_the_blocker(design):
    fx.run_fixer("fake", design, "hw/b.kicad_pcb", fixer=_fixer(ADD_VIA, conf=0.4), mode="propose",
                 counts=_counts(C0))
    drc = {"source": "hw/b.kicad_pcb", "violations": [
        {"type": "courtyards_overlap", "severity": "error", "description": "Courtyards overlap",
         "items": [{"description": "Footprint R1"}, {"description": "Footprint C1"}]}], "unconnected_items": []}
    (design / "drc.json").write_text(json.dumps(drc), encoding="utf-8")
    copy = "import shutil,sys; shutil.copy(sys.argv[1], sys.argv[2]); sys.exit(1)"
    (design / "stages.toml").write_text(f'''[design]
name = "t"

[[gate]]
stage = "routing"
name = "drc"
run = '"{sys.executable}" -c "{copy}" drc.json {{violations}}'
adapter = "bdgen-drc"

[[fixer]]
action = "bdgen-fix"
run = '"{sys.executable}" -c "import sys; print(sys.argv[1:]); sys.exit(1)" {{fixer}} {{board}} {{mode}} {{opts}}'
''', encoding="utf-8")
    run = lambda *a: subprocess.run([sys.executable, str(ROOT / "tools" / "bdgen_harness.py"), *a, "--design",  # noqa: E731
                                     str(design)], capture_output=True, text=True, encoding="utf-8")
    r = run("repair", "routing", "--dry-run")
    assert "would apply bdgen-fix" in r.stdout and "part-nudge" in r.stdout and "propose" in r.stdout, r.stdout + r.stderr
    r = run("repair", "routing")
    assert r.returncode == 1 and "1 fixer proposal(s) waiting" in r.stdout, r.stdout + r.stderr
    md = (design / ".harness" / "blocker.md").read_text(encoding="utf-8")
    assert "Fixer proposals waiting for a decision (1)" in md
    r = run("fixers", "proposals")
    assert "fake" in r.stdout and "1 proposal(s) pending" in r.stdout, r.stdout + r.stderr
    pid = fx.proposals(design, "pending")[0]["id"]
    r = run("fixers", "approve", pid, "--by", "tester")
    assert r.returncode == 0 and "APPROVED" in r.stdout and "via-new" in _board(design), r.stdout
    r = run("fixers", "promote")
    assert "fake" in r.stdout


def test_cli_run_refuses_unknown_and_lists(design):
    hf = [sys.executable, "-I", str(ROOT / "tools" / "harness_fixers.py")]
    r = subprocess.run(hf + ["run", "nope", "hw/b.kicad_pcb", "--design", str(design)], capture_output=True,
                       text=True, encoding="utf-8")
    assert r.returncode == 2 and "unknown fixer" in r.stdout
    r = subprocess.run(hf + ["list"], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0 and all(n in r.stdout for n in fx.REGISTRY)


def test_drc_counts_are_cached_by_board_hash(design, monkeypatch):
    calls = []

    def fake(p, cli=None, out=None):
        calls.append(Path(p).parent.name)
        Path(out).write_text("{}", encoding="utf-8")
        return {**C0, "json": str(out)} if Path(p).parent.name == "before" else {**C0, "unconnected": 2,
                                                                                "json": str(out)}
    monkeypatch.setattr(fx, "drc_counts", fake)
    fake_fixer = _fixer(ADD_VIA, conf=0.4)
    fx.run_fixer("fake", design, "hw/b.kicad_pcb", fixer=fake_fixer, mode="propose")
    other = _fixer(lambda t, c: t.replace("(width 0.2) (layer \"F.Cu\") (net 2)", "(width 0.25) (layer \"F.Cu\") (net 2)"),
                   conf=0.4, name="fake2")
    fx.run_fixer("fake2", design, "hw/b.kicad_pcb", fixer=other, mode="propose")
    assert calls == ["before", "after", "after"]          # the unchanged board was counted once
