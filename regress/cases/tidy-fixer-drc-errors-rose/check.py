"""harness_fixers.decide refuses a tidied board whose DRC error count rose, although no net opened."""
import importlib.util
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location("m", REPO / "tools" / "harness_fixers.py")
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

OUT = """0   input          open/errors 0 0 | {'jog': 146}
1   tidy_routes    open/errors 0 %d | {'jog': 98}
FINAL w/s1.kicad_pcb"""
bad, good = m.decide(OUT % 4), m.decide(OUT % 0)
ok = bad[0] is None and "0 to 4" in bad[1] and good[0] == "w/s1.kicad_pcb"
print("ok" if ok else "WRONG", bad, good)
sys.exit(0 if ok else 1)
