"""The clean-up guard reverts the net the old tool opened (before.kicad_pcb -> old_tool.kicad_pcb)."""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "lib"))
from guard_case import run  # noqa: E402

run(HERE, "cleanup-guard-near-t-redraw", ["opens"], ["SIG"])
