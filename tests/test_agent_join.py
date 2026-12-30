"""tools/agent_join.py: a join point refuses conflicting, contract-breaking and stale change sets, and joins clean ones."""
import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "tools" / (name + ".py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


aj = load("agent_join")
PY = Path(sys.executable).as_posix()


def footprint(ref, x, y, layer="F.Cu", value="10k", locked=False, nets=("VCC", "GND")):
    pads = "".join(f'\n\t\t(pad "{i + 1}" smd rect (at {-0.8 + 1.6 * i} 0) (size 1 1) (layers "{layer}") (net {n}))'
                   for i, n in enumerate(f'{1 + ["VCC", "GND", "SIG"].index(n)} "{n}"' for n in nets))
    return (f'\t(footprint "Resistor_SMD:R_0603"{" locked" if locked else ""}\n\t\t(layer "{layer}")\n\t\t(uuid "fp-{ref}")\n'
            f'\t\t(at {x} {y})\n\t\t(property "Reference" "{ref}" (at 0 -1.5 0) (layer "F.SilkS"))\n'
            f'\t\t(property "Value" "{value}" (at 0 1.5 0) (layer "F.Fab")){pads}\n\t)\n')


def board(parts, segs=(), outline=(0, 0, 50, 40), copper=("F.Cu", "B.Cu")):
    s = '(kicad_pcb (version 20241229) (generator "test")\n\t(layers\n'
    s += "".join(f'\t\t({i} "{l}" signal)\n' for i, l in enumerate(copper)) + '\t\t(44 "Edge.Cuts" user)\n\t)\n'
    s += '\t(net 0 "")\n\t(net 1 "VCC")\n\t(net 2 "GND")\n\t(net 3 "SIG")\n'
    s += "".join(footprint(**p) for p in parts)
    for uid, net, w, x1, x2, *lk in segs:
        s += (f'\t(segment (start {x1} 10) (end {x2} 10) (width {w}) (layer "F.Cu") (net {net})'
              f'{" (locked yes)" if lk else ""} (uuid "{uid}"))\n')
    x0, y0, x1, y1 = outline
    s += f'\t(gr_rect (start {x0} {y0}) (end {x1} {y1}) (layer "Edge.Cuts") (uuid "edge"))\n)\n'
    return s


PARTS = [dict(ref="R1", x=10, y=10), dict(ref="R2", x=20, y=10), dict(ref="J1", x=2, y=20, locked=True)]
SEGS = [("s1", 1, 0.5, 5, 15), ("s2", 3, 0.2, 20, 30)]
PRO = {"board": {"design_settings": {"rules": {"min_clearance": 0.15, "min_track_width": 0.15}}},
       "net_settings": {"classes": [{"name": "Default", "track_width": 0.2}, {"name": "Power", "track_width": 0.5}]}}
STAGES = f'''[[stage]]
key = "place"
[[gate]]
stage = "place"
name = "placed"
run = "\\"{PY}\\" -c pass"

[[stage]]
key = "join-place"
depends_on = ["place"]
inputs = [".harness/changes/join-place/*.json"]
outputs = ["*.kicad_pcb", "*.kicad_pro", "*.csv"]
[[gate]]
stage = "join-place"
name = "joined"
run = "\\"{PY}\\" -I {(ROOT / "tools" / "agent_join.py").as_posix()} join {{stage}} --need layout,power --apply --violations {{violations}}"
adapter = "harness"

[[stage]]
key = "route"
depends_on = ["join-place"]
[[gate]]
stage = "route"
name = "routed"
run = "\\"{PY}\\" -c pass"
'''


def make(tmp, contract="", layout=""):
    d = tmp / "d"
    d.mkdir(parents=True)
    (d / "b.kicad_pcb").write_text(board(PARTS, SEGS), encoding="utf-8")
    (d / "b.kicad_pro").write_text(json.dumps(PRO, indent=2), encoding="utf-8")
    (d / "bom.csv").write_text("Ref,Value,MPN\nR1,10k,RC1\nR2,10k,RC1\nJ1,HDR,H2\n", encoding="utf-8")
    (d / "stages.toml").write_text(STAGES, encoding="utf-8")
    if contract:
        (d / "contract.toml").write_text(contract, encoding="utf-8")
    if layout:
        (d / "layout.yaml").write_text(layout, encoding="utf-8")
    return d


def agent(d, name, edit, files=("b.kicad_pcb", "b.kicad_pro", "bom.csv")):
    """An agent at work: start the change set in its own copy, change the copy, finish the change set."""
    work = d.parent / ("work-" + name)
    aj.record_start(str(d), "join-place", name, str(work), list(files), fresh=True)
    edit(work)
    return aj.record_done(str(d), "join-place", name)


def move(ref, x, y, **k):
    def edit(w):
        parts = [dict(p, x=x, y=y, **k) if p["ref"] == ref else p for p in PARTS]
        (w / "b.kicad_pcb").write_text(board(parts, SEGS), encoding="utf-8")
    return edit


def pcb(**over):
    def edit(w):
        b = {"parts": PARTS, "segs": SEGS, **over}
        (w / "b.kicad_pcb").write_text(board(**b), encoding="utf-8")
    return edit


def ids(d, **k):
    return sorted(v["id"] for v in aj.join(str(d), "join-place", **k)[0] if v["severity"] == "error")


def parts_of(d):
    return aj.Board((d / "b.kicad_pcb").read_text(encoding="utf-8")).parts


def test_clean_join_applies_both(tmp_path):
    d = make(tmp_path)
    rec = agent(d, "layout", move("R1", 30, 25))
    assert {(c["kind"], c["key"], c["field"]) for c in rec["changes"]} == {("part", "R1", "at")}
    def power(w):
        pro = json.loads((w / "b.kicad_pro").read_text())
        pro["net_settings"]["classes"][1]["track_width"] = 0.6
        (w / "b.kicad_pro").write_text(json.dumps(pro, indent=2))
        pcb(parts=[dict(p, value="4k7") if p["ref"] == "R2" else p for p in PARTS])(w)
    agent(d, "power", power)
    assert aj.main(["join", "join-place", "--design", str(d), "--need", "layout,power"]) == 0     # a dry run writes nothing
    assert parts_of(d)["R1"][:2] == (10, 10)
    out, rep = aj.join(str(d), "join-place", apply=True)
    assert out == [] and sorted(rep["applied"]) == ["b.kicad_pcb", "b.kicad_pro"]
    b = aj.Board((d / "b.kicad_pcb").read_text(encoding="utf-8"))
    assert b.parts["R1"][:2] == (30, 25) and b.objects[("part", "R2", "value")] == "4k7"
    assert b.objects[("net", "VCC", "copper")] == aj.Board(board(PARTS, SEGS)).objects[("net", "VCC", "copper")]
    assert json.loads((d / "b.kicad_pro").read_text())["net_settings"]["classes"][1]["track_width"] == 0.6
    out, rep = aj.join(str(d), "join-place", apply=True)
    assert out == [] and "already joined" in rep["note"]                                          # idempotent
    assert (d / ".harness" / "joins" / "join-place.json").exists()


def test_conflict_refused_until_one_is_taken(tmp_path):
    d = make(tmp_path)
    agent(d, "layout", move("R1", 30, 25))
    agent(d, "power", move("R1", 12, 30))
    assert ids(d) == ["join.conflict"]
    with pytest.raises(SystemExit):
        aj.waive(str(d), "join-place", "join.conflict", "", "owner", "layout wins")               # no --take
    aj.waive(str(d), "join-place", "join.conflict", "", "owner", "placement owns positions", take="layout")
    out, _ = aj.join(str(d), "join-place", apply=True)
    assert [v["severity"] for v in out] == ["info"] and parts_of(d)["R1"][:2] == (30, 25)


def test_same_change_is_not_a_conflict_and_routing_conflicts(tmp_path):
    d = make(tmp_path)
    agent(d, "layout", move("R1", 30, 25))
    agent(d, "power", move("R1", 30, 25))
    assert ids(d) == []
    d2 = make(tmp_path / "net")
    agent(d2, "layout", pcb(segs=[("s1", 1, 0.5, 5, 18), SEGS[1]]))
    agent(d2, "power", pcb(segs=[("s1", 1, 0.8, 5, 15), SEGS[1]]))
    out = aj.join(str(d2), "join-place")[0]
    assert [v["id"] for v in out] == ["join.conflict"] and out[0]["location"]["key"] == "VCC"


def test_unmergeable_and_bom_conflict(tmp_path):
    d = make(tmp_path)
    agent(d, "layout", move("R2", 30, 25))
    agent(d, "power", pcb(parts=[dict(p, value="4k7") if p["ref"] == "R2" else p for p in PARTS]))
    assert ids(d) == ["join.unmergeable"]                         # one footprint, two kinds of change: one agent applies both
    d2 = make(tmp_path / "bom")
    bom = lambda v: lambda w: (w / "bom.csv").write_text(f"Ref,Value,MPN\nR1,{v},RC1\nR2,10k,RC1\nJ1,HDR,H2\n")
    agent(d2, "layout", bom("1k"))
    agent(d2, "power", bom("2k2"))
    out = aj.join(str(d2), "join-place")[0]
    assert [v["id"] for v in out] == ["join.conflict"] and out[0]["location"]["kind"] == "bom"


CONTRACT = '''
layout = "layout.yaml"
locked = ["H1"]
locked_nets = ["SIG"]
parts_closed = true
[[keepout]]
name = "antenna"
box_mm = [40, 0, 50, 15]
side = "top"
[net_class.power]
nets = ["VCC"]
min_width_mm = 0.4
[pins]
"R2.1" = "VCC"
[parts]
R1 = {value = "10k"}
R2 = {}
J1 = {}
[[limit]]
key = "board/design_settings/rules/min_clearance"
file = "*.kicad_pro"
min = 0.1
why = "fab minimum"
'''
LAYOUT = '''
board:
  outline_mm: [50, 40]
  margin_mm: 1.0
  layers: 2
regions:
  inputs:
    refs: [R1]
    box: [0.0, 0.0, 0.5, 0.5]
edge_groups:
  conn:
    edge: left
    refs: [J1]
'''


def contract_ids(tmp, edit, files=("b.kicad_pcb", "b.kicad_pro", "bom.csv")):
    d = make(tmp, CONTRACT, LAYOUT)
    agent(d, "layout", edit, files)
    return ids(d, need=["layout"])


@pytest.mark.parametrize("edit,want", [
    (move("R1", 12, 12), []),                                                                    # within its region: clean
    (move("J1", 3, 21), ["join.contract.locked"]),                                               # locked in the board file
    (move("R1", 30, 30), ["join.contract.region"]),
    (move("R2", 45, 5), ["join.contract.keepout"]),
    (move("R2", 45, 5, layer="B.Cu"), []),                                                       # keep-out on the top side only
    (move("R2", 60, 5), ["join.contract.off-board", "join.contract.region"][:1]),
    (pcb(parts=PARTS[:2] + [dict(ref="J1", x=48, y=20, locked=False)]), ["join.contract.edge", "join.contract.locked"]),
    (pcb(parts=[dict(p, value="22k") if p["ref"] == "R1" else p for p in PARTS]), ["join.contract.part"]),
    (pcb(parts=PARTS + [dict(ref="R9", x=15, y=30)]), ["join.contract.part"]),                    # closed part list
    (pcb(parts=[dict(p, nets=("SIG", "GND")) if p["ref"] == "R2" else p for p in PARTS]), ["join.contract.pin"]),
    (pcb(segs=[("s1", 1, 0.25, 5, 15), SEGS[1]]), ["join.contract.net-class"]),
    (pcb(segs=[SEGS[0], ("s2", 3, 0.2, 20, 35)]), ["join.contract.locked"]),                     # locked net
    (pcb(outline=(0, 0, 60, 40)), ["join.contract.outline"]),
    (pcb(copper=("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")), ["join.contract.stackup"]),
])
def test_contract(tmp_path, edit, want):
    assert contract_ids(tmp_path, edit) == sorted(want)


def test_contract_limits_bom_and_locked_copper(tmp_path):
    def rule(w):
        pro = json.loads((w / "b.kicad_pro").read_text())
        pro["board"]["design_settings"]["rules"]["min_clearance"] = 0.05
        (w / "b.kicad_pro").write_text(json.dumps(pro))
    assert contract_ids(tmp_path / "a", rule) == ["join.contract.limit"]
    bom = lambda w: (w / "bom.csv").write_text("Ref,Value,MPN\nR1,22k,RC1\nR2,10k,RC1\n")
    assert contract_ids(tmp_path / "b", bom) == ["join.contract.part", "join.contract.part"]     # R1 value, J1 removed
    d = make(tmp_path / "c")
    segs = [("s1", 1, 0.5, 5, 15, True), SEGS[1]]
    (d / "b.kicad_pcb").write_text(board(PARTS, segs))
    agent(d, "layout", pcb(segs=[("s1", 1, 0.5, 5, 20), SEGS[1]]))
    assert ids(d, need=["layout"]) == ["join.contract.locked"]                                    # locked track in the board file
    d = make(tmp_path / "e", "bogus = 1\n")
    agent(d, "layout", move("R1", 12, 12))
    assert ids(d, need=["layout"]) == ["join.contract-file"]


def test_contract_waiver_names_who_and_why(tmp_path):
    d = make(tmp_path, CONTRACT, LAYOUT)
    agent(d, "layout", move("R2", 45, 5))
    assert ids(d, need=["layout"]) == ["join.contract.keepout"]
    with pytest.raises(SystemExit):
        aj.waive(str(d), "join-place", "join.contract.keepout", "", "owner", " ")
    aj.waive(str(d), "join-place", "join.contract.keepout", "", "owner", "part is plastic", where="review 3")
    out, _ = aj.join(str(d), "join-place", need=["layout"], apply=True)
    assert [v["severity"] for v in out] == ["info"] and "owner" in out[0]["message"] and parts_of(d)["R2"][:2] == (45, 5)
    agent(d, "layout", move("R2", 46, 6))                                                         # a new change needs a new waiver
    assert ids(d, need=["layout"]) == ["join.contract.keepout"]


def test_stale_input(tmp_path):
    d = make(tmp_path)
    agent(d, "layout", move("R1", 30, 25))
    pro = json.loads((d / "b.kicad_pro").read_text())
    pro["board"]["design_settings"]["rules"]["min_clearance"] = 0.2
    (d / "b.kicad_pro").write_text(json.dumps(pro, indent=2))                                     # someone else changed an input
    assert ids(d, need=["layout"]) == ["join.stale-input"]
    aj.waive(str(d), "join-place", "join.stale-input", "", "owner", "rule change does not touch placement")
    assert ids(d, need=["layout"]) == []
    (d / "b.kicad_pcb").write_text(board([dict(p, x=11) if p["ref"] == "R1" else p for p in PARTS], SEGS))
    assert ids(d, need=["layout"]) == ["join.stale-input"]                                        # a waiver is for one state only
    aj.waive(str(d), "join-place", "join.stale-input", "", "owner", "try")
    assert ids(d, need=["layout"]) == ["join.unmergeable"]                                        # R1 itself moved under it


def test_records_and_declaration(tmp_path):
    d = make(tmp_path)
    assert ids(d) == ["join.missing", "join.missing"]                                             # stages.toml needs layout and power
    assert [v["id"] for v in aj.join(str(d), "nowhere")[0]] == ["join.undeclared"]
    with pytest.raises(SystemExit):
        aj.record_start(str(d), "nowhere", "layout", str(tmp_path / "w"), ["*.kicad_pcb"])
    with pytest.raises(SystemExit):
        aj.record_start(str(d), "join-place", "layout", str(d), ["*.kicad_pcb"])                 # not its own copy
    aj.record_start(str(d), "join-place", "layout", str(tmp_path / "w"), ["*.kicad_pcb"])
    assert ids(d, need=["layout"]) == ["join.record"]                                             # still open
    aj.record_done(str(d), "join-place", "layout")
    assert ids(d, need=["layout"]) == []
    move("R1", 30, 25)(tmp_path / "w")
    aj.record_done(str(d), "join-place", "layout")
    (d / ".harness/changes/join-place/layout/result/b.kicad_pcb").write_text("tampered")
    assert ids(d, need=["layout"]) == ["join.record"]
    assert aj.points(str(d))["join-place"]["need"] == ["layout", "power"]
    assert aj.main(["points", "--design", str(d)]) == 0 and aj.main(["show", "join-place", "--design", str(d)]) == 0


def test_join_point_holds_the_flow(tmp_path):
    sys.path.insert(0, str(ROOT))
    from harness.checkpoint import load_checkpoint
    from harness.graph import load_graph
    from harness.runner import run_stages
    d = make(tmp_path)
    agent(d, "layout", move("R1", 30, 25))
    agent(d, "power", move("R1", 12, 30))
    g = load_graph(d)
    ck = load_checkpoint(d)
    res = run_stages(d, g, ck, mode="all")
    assert res["statuses"]["join-place"] == "fail" and res["results"]["route"].startswith("blocked")
    v = json.loads((d / ".harness/violations/join-place.joined.json").read_text())
    assert [x["id"] for x in v] == ["join.conflict"]
    aj.waive(str(d), "join-place", "join.conflict", "", "owner", "placement owns positions", take="layout")
    assert run_stages(d, g, ck, mode="all")["statuses"] == {"place": "pass", "join-place": "pass", "route": "pass"}
    assert parts_of(d)["R1"][:2] == (30, 25)


def test_parallel_stages_feed_a_join(tmp_path):
    ps = load("parallel_stages")
    d = make(tmp_path)
    code = "import sys,pathlib;sys.path.insert(0,%r);import test_agent_join as t;t.%s(pathlib.Path('.'))" % (str(Path(__file__).parent), "%s")
    for k, fn in (("a", "edit_a"), ("b", "edit_b")):
        (d / f"{k}.py").write_text(code % fn)
    (d / "stages.toml").write_text(f'''[[stage]]
key = "a"
outputs = ["b.kicad_pcb"]
[[gate]]
stage = "a"
name = "g"
run = "\\"{PY}\\" a.py"
[[stage]]
key = "b"
outputs = ["b.kicad_pcb"]
[[gate]]
stage = "b"
name = "g"
run = "\\"{PY}\\" b.py"
[[stage]]
key = "j"
depends_on = ["a", "b"]
inputs = [".harness/changes/j/*.json"]
outputs = ["b.kicad_pcb"]
[[gate]]
stage = "j"
name = "joined"
run = "\\"{PY}\\" -I {(ROOT / "tools" / "agent_join.py").as_posix()} join {{stage}} --need a,b --apply --violations {{violations}}"
''')
    assert ps.run(d, log=lambda *_: None) == {"a": "pass", "b": "pass", "j": "pass"}      # one board, two stages, two parts
    p = parts_of(d)
    assert p["R1"][:2] == (30, 25) and p["R2"][:2] == (22, 30)


def edit_a(w):
    move("R1", 30, 25)(w)


def edit_b(w):
    b = aj.Board((w / "b.kicad_pcb").read_text())
    assert b.parts["R1"][:2] == (10, 10)
    move("R2", 22, 30)(w)


def test_example_contract_loads(tmp_path):
    text = (ROOT / "examples" / "contract.example.toml").read_text(encoding="utf-8").replace('layout = "hw/layout.yaml"', "")
    (tmp_path / "contract.toml").write_text(text, encoding="utf-8")
    c = aj.load_contract(str(tmp_path), "contract.toml")
    assert c["locked"] and c["keepout"] and c["limit"]
