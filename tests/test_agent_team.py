"""tools/agent_review.py and tools/parallel_stages.py: a join must refuse what it cannot vouch for."""
import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "tools" / (name + ".py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


ar, ps = load("agent_review"), load("parallel_stages")
SEEN = {"what": "crosstalk result of the sense pair", "how": "re-ran with a doubled window", "could_fail": "a larger number"}


def record(d, role, findings=(), **over):
    p = Path(ar.start(str(d), role, ["*.txt"]))
    r = json.loads(p.read_text(encoding="utf-8"))
    r.update({"reviewer": "agent " + role, "checked": [SEEN], "findings": list(findings), **over})
    p.write_text(json.dumps(r), encoding="utf-8")
    return p


def finding(action="widen", sev="error", **k):
    return {"id": "power.neck", "severity": sev, "message": "neck in +5V", "location": {"net": "+5V", "file": "a.txt"},
            "evidence": "a.txt:1", "fix": [{"action": action, "params": {}, "confidence": 0.5}], **k}


def ids(d, need=()):
    return [v["id"] for v in ar.join(str(d), need)[0]]


def test_review_records(tmp_path):
    (tmp_path / "a.txt").write_text("1")
    assert ar.main(["check", "--design", str(tmp_path)]) == 1                        # no reviews is not a pass
    p = record(tmp_path, "power")
    assert ids(tmp_path) == [] and ids(tmp_path, ["power", "signal"]) == ["review.missing"]
    record(tmp_path, "power", checked=[])
    assert ids(tmp_path) == ["review.record"]                                        # silence is not a pass
    record(tmp_path, "power", [finding(evidence="")])
    assert "review.record" in ids(tmp_path)
    record(tmp_path, "power", [finding(sev="warning")])
    assert ids(tmp_path) == []
    record(tmp_path, "power", [finding()])
    assert ids(tmp_path) == ["power.neck"]
    record(tmp_path, "power", [finding(accepted={"by": "owner", "where": "PR 5"})])
    assert ids(tmp_path) == ["power.neck"]                                           # no reason given
    record(tmp_path, "power", [finding(accepted={"by": "owner", "where": "PR 5", "why": "0.1 A only"})])
    assert ids(tmp_path) == []
    (tmp_path / "a.txt").write_text("2")
    assert ids(tmp_path) == ["review.record"]                                        # the file changed
    p.write_text("{")
    assert ids(tmp_path) == ["review.record"]


def test_reviews_join_and_disagree(tmp_path):
    (tmp_path / "a.txt").write_text("1")
    record(tmp_path, "power", [finding()])
    record(tmp_path, "layout", [finding(sev="warning")])
    bad, out = ar.join(str(tmp_path))
    assert len(out) == 1 and sorted(out[0]["roles"]) == ["layout", "power"] and out[0]["severity"] == "error"
    record(tmp_path, "signal", [{**finding("move_part"), "id": "si.coupling"}])
    assert "review.disagreement" in ids(tmp_path)
    a, b = ({"id": i, "severity": "error", "message": i, "evidence": "seen", "location": {"file": "b.kicad_pcb", "layer": "L4", "x": x, "y": 5},
             "fix": [{"action": "remove_area", "params": {}}]} for i, x in (("plane.neck", 84.2), ("power.slot", 84.6)))
    record(tmp_path, "layout", [])
    record(tmp_path, "power", [a])
    record(tmp_path, "signal", [b])
    bad, out = ar.join(str(tmp_path))
    assert len(out) == 1 and len(out[0]["roles"]) == 2 and [v["id"] for v in bad] == ["plane.neck"]       # one fault, two names
    b["location"]["x"] = 90
    record(tmp_path, "signal", [b])
    assert len(ar.join(str(tmp_path))[1]) == 2                                                           # another place
    v = lambda x: {**a, "location": {"file": "b", "ref": "R5"}, "fix": [{"action": "set_value", "params": {"value": x}}]}
    record(tmp_path, "power", [v("300")])
    record(tmp_path, "signal", [v("390")])
    assert "review.disagreement" in ids(tmp_path)
    record(tmp_path, "signal", [finding("move R5 a bit")])
    assert "review.record" in ids(tmp_path)                                                              # free text cannot be joined
    assert "open" in ar.markdown(*ar.join(str(tmp_path)))


def design(d, stages):
    d.mkdir()
    (d / "in.txt").write_text("1")
    t = ""
    for key, code, extra in stages:
        (d / (key + ".py")).write_text(code)
        t += f'[[stage]]\nkey = "{key}"\n{extra}\n[[gate]]\nstage = "{key}"\nname = "g"\nrun = "\\"{Path(sys.executable).as_posix()}\\" -I {key}.py"\n'
    (d / "stages.toml").write_text(t)
    return d


def go(d, **k):
    return ps.run(d, log=lambda *_: None, **k)


W = "import pathlib,time\npathlib.Path('%s').write_text('%s')\n"


def test_parallel_joins_declared_outputs(tmp_path):
    meet = "import time,pathlib\np=pathlib.Path('../%s'); p.write_text('x')\nt=time.time()\nwhile not pathlib.Path('../%s').exists():\n assert time.time()-t<20\n"
    d = design(tmp_path / "d", [("a", meet % ("A", "B") + W % ("a.out", "a"), 'outputs = ["a.out"]'),   # each waits for the other:
                                ("b", meet % ("B", "A") + W % ("b.out", "b"), 'outputs = ["b.out"]'),   # passes only when run together
                                ("c", "assert open('a.out').read()+open('b.out').read()=='ab'", 'depends_on = ["a", "b"]\ninputs = ["*.out"]')])
    assert go(d) == {"a": "pass", "b": "pass", "c": "pass"}
    assert not list(tmp_path.glob(".par_*"))
    assert go(d, resume=True) == {"a": "pass", "b": "pass", "c": "pass"}


def test_parallel_refuses(tmp_path):
    d = design(tmp_path / "conflict", [(k, W % ("same.out", k), 'outputs = ["same.out"]') for k in "ab"])
    assert go(d) == {"a": "fail", "b": "fail"} and not (d / "same.out").exists()
    d = design(tmp_path / "undeclared", [("a", W % ("in.txt", "9"), ""), ("b", "", "")])
    assert go(d) == {"a": "fail", "b": "pass"} and (d / "in.txt").read_text() == "1"
    d = design(tmp_path / "stale", [("a", W % ("in.txt", "9"), 'outputs = ["in.txt"]'), ("b", "", 'inputs = ["in.txt"]')])
    assert go(d)["b"] == "fail"                                                      # b checked the old in.txt
    d = design(tmp_path / "blocked", [("a", "raise SystemExit(1)", ""), ("b", "", 'depends_on = ["a"]')])
    assert go(d) == {"a": "fail", "b": "not-run"}
