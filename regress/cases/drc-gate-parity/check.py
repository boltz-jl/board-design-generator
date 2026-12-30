"""drc_gate.py --parity: a schematic parity finding fails the gate at the default severity and reaches the harness."""
import json
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parents[1] / "lib"), str(HERE.parents[2])]
from bdgen.harness_adapter import drc  # noqa: E402
from case_util import fail, run_tool  # noqa: E402

PARITY = {"type": "footprint_symbol_mismatch", "severity": "warning", "items": [{"description": "Footprint R1"}],
          "description": "Value (R1) doesn't match symbol value (10)"}
# a pin the schematic leaves open is not a difference
OPEN = {"type": "net_conflict", "severity": "warning", "items": [{"description": "Pad 5 of U1"}],
        "description": "Pad missing net given by schematic (unconnected-(U1-NC-Pad5))"}
with tempfile.TemporaryDirectory() as tmp:
    board, js = Path(tmp) / "b.kicad_pcb", Path(tmp) / "v.json"
    board.write_text("(kicad_pcb)", encoding="utf-8")
    rep = {"source": "b.kicad_pcb", "violations": [], "unconnected_items": []}
    for parity, want in (([PARITY], 1), ([], 0), ([OPEN], 0)):
        (Path(tmp) / "b.drc.json").write_text(json.dumps({**rep, "schematic_parity": parity}), encoding="utf-8")
        r = run_tool("drc_gate.py", board, "--parity", "--json", js)
        if r.returncode != want or "DRC GATE" not in r.stdout:
            fail("drc.parity-not-counted", f"{len(parity)} parity finding(s): exit {r.returncode}, expected {want}", r.stdout + r.stderr)
        n = [v["id"] for v in drc(json.loads(js.read_text(encoding="utf-8")))]
        if n != ["drc.footprint_symbol_mismatch"] * want:
            fail("drc.parity-adapter", f"{len(parity)} parity finding(s) reached the harness as {n}")
print("ok: parity findings counted and passed on")
