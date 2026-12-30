"""tools/visual_check.py: a record passes only when it is complete, current and clean."""
import importlib.util
import json
from pathlib import Path

spec = importlib.util.spec_from_file_location("visual_check", Path(__file__).resolve().parents[1] / "tools" / "visual_check.py")
vc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vc)


def filled(board):
    r = vc.blank(str(board), ["top.png"])
    r.update(reviewer="A reviewer", date="2026-01-01")
    for it in r["items"].values():
        it.update(result="pass", note="looked at L1 and L3 round U1")
    return r


def run(board, rec):
    Path(vc.record_path(str(board))).write_text(json.dumps(rec))
    return vc.check(str(board))[0]


def test_visual_record(tmp_path):
    b = tmp_path / "b.kicad_pcb"
    b.write_text("(kicad_pcb)")
    assert "no visual check" in vc.check(str(b))[0][0]
    assert len(run(b, vc.blank(str(b), ["top.png"]))) == len(vc.ITEMS) + 2     # blank: every item, reviewer, date
    assert run(b, filled(b)) == []
    r = filled(b); r["items"]["power"]["note"] = "OK"
    assert run(b, r) == ["power: the note does not say what was seen"]
    r = filled(b); del r["items"]["polarity"]
    assert run(b, r) == ["polarity: not looked at"]
    r = filled(b); r["items"]["routing"]["result"] = "concern"
    assert "not accepted" in run(b, r)[0]
    r["items"]["routing"]["accepted"] = {"by": "owner", "where": "PR comment"}
    assert run(b, r) == []
    r["items"]["routing"]["result"] = "fail"                                   # a fail cannot be accepted
    assert run(b, r)[0].startswith("routing: fail")
    good = filled(b)
    b.write_text("(kicad_pcb changed)")
    assert "another version" in run(b, good)[0]
