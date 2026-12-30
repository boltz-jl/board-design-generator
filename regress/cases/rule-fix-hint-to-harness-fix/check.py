"""board-design-generator rule-engine findings through the harness adapter: the unfilled-zone finding (prov.board_planes, fix hint
fill_zones) becomes a mechanical fix that touches only that board; a judgement hint (add_decoupling) stays
non-mechanical. Writes the harness violations to the file given as argv[1]."""
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))
from bdgen.harness_adapter import rules  # noqa: E402
from bdgen.model import Severity  # noqa: E402
from bdgen.rules import Violation  # noqa: E402
from harness import normalize  # noqa: E402

found = [
    Violation("prov.board_planes", Severity.ERROR, "board.kicad_pcb declares 1 copper zone(s) on In1.Cu with no fill",
              fix={"action": "fill_zones", "path": "hw/board.kicad_pcb"}, data={"path": "hw/board.kicad_pcb"}),
    Violation("power.decoupling", Severity.WARNING, "U1 VDD (4 pins, io rail): 1 decoupling cap(s) on +3V3, want >= 4",
              refs=("U1",), nets=("+3V3",), fix={"action": "add_decoupling", "ref": "U1", "net": "+3V3", "count": 3}),
]
report = {"summary": {}, "violations": [v.to_dict() for v in found]}
viols = normalize(report, stage="schematic", criterion="rule engine", adapter="bdgen.harness_adapter:rules")
Path(sys.argv[1]).write_text(json.dumps(viols, indent=1), encoding="utf-8")
by = {v["id"]: v for v in viols}
planes, decap = by["prov.board_planes"]["fix"][0], by["power.decoupling"]["fix"][0]
ok = (planes["mechanical"] and planes["action"] == "bdgen-fix" and planes["params"]["fixer"] == "fill-zones"
      and planes["touches"] == ["hw/board.kicad_pcb"]
      and not decap["mechanical"] and decap["params"]["count"] == 3
      and by["power.decoupling"]["location"] == {"ref": "U1", "net": "+3V3"})
if not ok or list(rules([])):
    print("adapter.fix-mapping:", json.dumps(viols, indent=1))
    sys.exit(1)
print("ok: fill_zones mechanical, add_decoupling left to judgement")
sys.exit(1 if any(v["severity"] == "error" for v in viols) else 0)
