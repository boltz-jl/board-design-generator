"""board-design-generator on the harness runtime: the regression suite, the stage_gate.py front end, the adapters and the fixers'
guard. No KiCad needed (the regression cases use regress/lib's stand-in pcbnew)."""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import harness  # noqa: E402
from bdgen import harness_adapter as ha  # noqa: E402


def _tool(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "tools" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_regress_suite_is_green():
    res = harness.run_regress(ROOT)
    bad = [(c["id"], c["why"], c["tail"]) for c in res["cases"] if c["result"] in ("fail", "unexpected-pass")]
    assert res["ok"], bad
    assert len(res["cases"]) >= 8
    assert all(c["origin"] for c in res["cases"])


def test_vendored_harness_version():
    assert harness.__version__ == "0.1.1"


def _design(tmp_path, body):
    (tmp_path / "stages.toml").write_text('[design]\nname = "t"\n' + body, encoding="utf-8")
    return tmp_path


def _stage_gate(design, *args):
    return subprocess.run([sys.executable, str(ROOT / "tools" / "stage_gate.py"), *args, "--design", str(design)],
                          capture_output=True, text=True, encoding="utf-8")


PASS = f'"{sys.executable}" -c "print(1)"'
FAIL = f'"{sys.executable}" -c "import sys; print(7); sys.exit(3)"'


def test_stage_gate_front_end_keeps_the_old_format(tmp_path):
    (tmp_path / "req.md").write_text("Status: agreed\n", encoding="utf-8")
    d = _design(tmp_path, f'''
[[gate]]
stage = "requirements"
name = "agreed"
signoff = "req.md"
contains = "Status: agreed"

[[gate]]
stage = "part-selection"
name = "register"
run = '{PASS}'

[[gate]]
stage = "part-intake"
name = "drc"
run = '{PASS}'
heavy = true

[[gate]]
stage = "schematic"
name = "erc"
run = '{FAIL}'
''')
    r = _stage_gate(d, "status", "--quick")
    assert r.returncode == 1, r.stdout + r.stderr
    assert "Board stage: **1 Part selection**" in r.stdout
    assert "| 2 | Part intake: symbols, pin tables, footprints | incomplete | drc: skip |" in r.stdout
    r = _stage_gate(d, "status", "--all")
    assert "Board stage: **2 Part intake" in r.stdout and "| 3 | Schematic | fail | erc: fail |" in r.stdout
    assert "| 4 | Pre-layout analysis | no gates | - |" in r.stdout
    assert "erc: fail. " in r.stdout and "7" in r.stdout          # failure detail carries the output tail
    r = _stage_gate(d, "run", "part-selection")
    assert r.returncode == 0 and "STAGE part-selection: pass" in r.stdout
    ck = json.loads((d / ".harness" / "checkpoint.json").read_text(encoding="utf-8"))
    assert ck["stages"]["part-selection"]["status"] == "pass" and ck["stages"]["schematic"]["status"] == "fail"


def test_stage_gate_fills_bdgen_and_rejects_unknown_stages(tmp_path):
    d = _design(tmp_path, '''
[[gate]]
stage = "requirements"
name = "bdgen root"
run = "python -c \\"import os,sys; sys.exit(0 if os.path.isdir(sys.argv[1]) else 1)\\" {bdgen}/tools"
''')
    assert _stage_gate(d, "run", "requirements").returncode == 0
    d2 = tmp_path / "bad"
    d2.mkdir()
    _design(d2, '[[gate]]\nstage = "layout"\nname = "x"\nrun = "x"\n')
    r = _stage_gate(d2, "status")
    assert r.returncode == 1 and "unknown stage 'layout'" in r.stderr


def test_example_stages_file_loads_with_fixers():
    g = harness.load_graph(ROOT / "examples", "stages.example.toml")
    assert g.implied and g.order[0] == "requirements" and g.order[-1] == "bring-up"
    assert set(g.fixers) == {"bdgen-fix", "fab-outputs"}
    adapters = {gt.adapter for s in g.stages.values() for gt in s.gates}
    assert {"bdgen-drc", "bdgen-route-metrics", "bdgen-fab-ready"} <= adapters


def test_rules_adapter_maps_hints():
    report = {"summary": {}, "violations": [
        {"rule": "prov.board_planes", "severity": "error", "message": "unfilled", "data": {"path": "hw/b.kicad_pcb"},
         "fix": {"action": "fill_zones", "path": "hw\\b.kicad_pcb"}},
        {"rule": "bom.orderable", "severity": "warning", "message": "x", "refs": ["R1", "R2"],
         "fix": {"action": "assign_mpn", "value": "10k"}},
        {"rule": "erc.dangling_net", "severity": "info", "message": "y", "nets": ["N1"]}]}
    v = harness.normalize(report, stage="schematic", adapter="bdgen.harness_adapter:rules")
    assert [x["id"] for x in v] == ["prov.board_planes", "bom.orderable", "erc.dangling_net"]
    assert all(not harness.validate_violation(x) for x in v)
    assert v[0]["fix"][0] == {"action": "bdgen-fix", "params": {"fixer": "fill-zones", "board": "hw/b.kicad_pcb",
                                                                "opts": "-", "mode": "auto"},
                              "confidence": 0.9, "touches": ["hw/b.kicad_pcb"], "mechanical": True,
                              "hint": "fill_zones"}
    assert v[1]["fix"][0]["mechanical"] is False and v[1]["location"]["ref"] == "R1,R2"
    assert v[2]["fix"] == [] and v[2]["severity"] == "info"


def test_fab_ready_adapter():
    rows = [{"check": "parts", "status": "FAIL", "message": "2 without MPN", "items": ["R1=10k"], "board": "b.kicad_pcb"},
            {"check": "rules", "status": "WARN", "message": "1 extra rule", "items": [], "board": "b.kicad_pcb"},
            {"check": "outputs", "status": "FAIL", "message": "stale", "items": [], "board": "b.kicad_pcb",
             "outdir": "out/fab/b-jlc"},
            {"check": "holes", "status": "PASS", "message": "ok", "items": []}]
    v = list(ha.fab_ready(rows))
    assert [(x["id"], x["severity"]) for x in v] == [("fab.parts", "error"), ("fab.rules", "warning"),
                                                     ("fab.outputs", "error")]
    assert "R1=10k" in v[0]["message"]
    assert v[2]["fix"][0]["action"] == "fab-outputs" and v[2]["fix"][0]["mechanical"] is False


def test_drc_adapter_stitches_plane_pads_only():
    drc = {"source": "hw/b.kicad_pcb",
           "violations": [{"type": "clearance", "severity": "error", "description": "Clearance violation",
                           "items": [{"description": "Track [SIG] on F.Cu"}]}],
           "unconnected_items": [
               {"severity": "error", "description": "Missing connection",
                "items": [{"description": "Pad 2 [GND] of C17 on F.Cu"}, {"description": "Pad 1 [GND] of C18 on F.Cu"}]},
               {"severity": "error", "description": "Missing connection",
                "items": [{"description": "Pad 1 [SDA] of U1 on F.Cu"}, {"description": "Pad 3 [SDA] of U2 on F.Cu"}]}]}
    v = list(ha.drc(drc))
    assert [x["id"] for x in v] == ["drc.clearance", "drc.unconnected", "drc.unconnected"]
    assert v[1]["fix"][0]["params"] == {"fixer": "stitch-pads", "board": "hw/b.kicad_pcb", "mode": "auto",
                                        "opts": "pads=C17.2,C18.1"}
    assert v[1]["fix"][0]["mechanical"] and v[1]["fix"][0]["touches"] == ["hw/b.kicad_pcb"]
    assert v[2]["fix"] == []


def test_route_metrics_adapter():
    v = list(ha.route_metrics({"board": "hw/b.kicad_pcb", "counts": {"jog": 3, "odd angle": 0, "mitre leg": 9}}))
    assert [x["id"] for x in v] == ["route.jog"]
    assert v[0]["fix"][0]["params"]["fixer"] == "tidy-routes" and v[0]["fix"][0]["confidence"] >= 0.7


def test_repair_plans_a_registered_mechanical_fix(tmp_path):
    """The repair loop picks the adapter's stitch-pads fix when the design registers the bdgen-fix fixer (dry run)."""
    (tmp_path / "hw").mkdir()
    (tmp_path / "hw" / "b.kicad_pcb").write_text("(kicad_pcb)", encoding="utf-8")
    drc = {"source": "hw/b.kicad_pcb", "violations": [], "unconnected_items": [
        {"severity": "error", "description": "Missing connection", "items": [{"description": "Pad 2 [GND] of C17 on F.Cu"}]}]}
    (tmp_path / "drc.json").write_text(json.dumps(drc), encoding="utf-8")
    copy = "import shutil,sys; shutil.copy(sys.argv[1], sys.argv[2]); sys.exit(1)"
    d = _design(tmp_path, f'''
[[gate]]
stage = "routing"
name = "drc"
run = '"{sys.executable}" -c "{copy}" drc.json {{violations}}'
adapter = "bdgen-drc"

[[fixer]]
action = "bdgen-fix"
run = "echo {{fixer}} {{board}} {{mode}} {{opts}}"
''')
    r = subprocess.run([sys.executable, str(ROOT / "tools" / "bdgen_harness.py"), "repair", "routing", "--dry-run",
                        "--design", str(d)], capture_output=True, text=True, encoding="utf-8")
    assert "would apply bdgen-fix" in r.stdout and "stitch-pads" in r.stdout and "C17.2" in r.stdout, \
        r.stdout + r.stderr


def test_tidy_fixer_guard():
    hf = _tool("harness_fixers")
    ok = "0   input          open/errors 3 0 | x\n1   tidy_routes    open/errors 2 0 | x\nFINAL w/s1.kicad_pcb\n"
    assert hf.decide(ok) == ("w/s1.kicad_pcb", "unconnected 3 -> 2")
    rose = ok.replace("open/errors 2 0", "open/errors 4 0")
    assert hf.decide(rose)[0] is None and "rose" in hf.decide(rose)[1]
    broke = ok.replace("open/errors 2 0", "open/errors 2 4")      # nothing opened, but four new DRC errors
    assert hf.decide(broke)[0] is None and "0 to 4" in hf.decide(broke)[1]
    nocli = ok.replace("open/errors 3 0", "open/errors - -")
    assert hf.decide(nocli)[0] is None and "kicad-cli" in hf.decide(nocli)[1]
