"""verify_board(schematic=...): KiCad's schematic parity findings (a value, a do-not-populate mark) are failures, a parity
test that could not run is one too, and a board without findings is accepted. kicad-cli's answers are recorded ones."""
import json
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parents[1] / "lib"), str(HERE.parents[2])]
from bdgen import verify  # noqa: E402
from bdgen.backends import kicad_pcb  # noqa: E402
from case_util import fail  # noqa: E402

BOARD = """(kicad_pcb
  (gr_line (start 0 0) (end 50 0) (layer "Edge.Cuts"))
  (gr_line (start 50 0) (end 50 40) (layer "Edge.Cuts"))
  (gr_line (start 50 40) (end 0 40) (layer "Edge.Cuts"))
  (gr_line (start 0 40) (end 0 0) (layer "Edge.Cuts"))
  (footprint "T:R" (layer "F.Cu") (at 20 20)
    (property "Reference" "R1")
    (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu")))
  (segment (start 20 20) (end 25 20) (width 0.2) (layer "F.Cu") (net 0))
)
"""
# KiCad 10.0, kicad-cli pcb drc --schematic-parity: both are warnings, so --severity-error leaves the list empty
PARITY = [{"type": "footprint_symbol_mismatch", "severity": "warning", "description": d, "items": [{"description": i}]}
          for d, i in (("Value (R1) doesn't match symbol value (10)", "Footprint R1"),
                       ("Footprint attributes don't match symbol: 'Do not populate' settings differ", "Footprint C1"))]

# a pin the schematic leaves open is not a difference
OPEN = {"type": "net_conflict", "severity": "warning", "items": [{"description": "Pad 5 of U1"}],
        "description": "Pad missing net given by schematic (unconnected-(U1-NC-Pad5))"}


def verdict(folder, parity, stderr=""):
    def drc(pcb_path, schematic="", report_path="", severity="error"):
        rep = {"violations": [], "unconnected_items": [], "schematic_parity": parity if severity == "all" and schematic else []}
        Path(report_path).write_text(json.dumps(rep), encoding="utf-8")
        return {"returncode": 0, "stdout": "", "stderr": stderr, "report": report_path, "severity": severity}
    kicad_pcb.drc = drc
    return verify.verify_board(str(Path(folder) / "b.kicad_pcb"), schematic=str(Path(folder) / "b.kicad_sch"))


with tempfile.TemporaryDirectory() as tmp:
    (Path(tmp) / "b.kicad_pcb").write_text(BOARD, encoding="utf-8")
    (Path(tmp) / "b.kicad_pro").write_text("{}", encoding="utf-8")
    good = verdict(tmp, [OPEN])
    if not good.acceptable:
        fail("verify.good-board-refused", "a board that matches the schematic was refused", "\n".join(good.failures))
    v = verdict(tmp, PARITY)
    text = "\n".join(v.failures)
    if v.acceptable or "Value (R1)" not in text or "Do not populate" not in text:
        fail("verify.parity-ignored", f"value and do-not-populate mismatch reported by KiCad; acceptable={v.acceptable}", text)
    if verdict(tmp, [], "Failed to fetch schematic netlist for parity tests.").acceptable:
        fail("verify.parity-not-run", "KiCad could not read the schematic, and the board was accepted")
print("ok: parity findings fail the board, a clean one passes")
