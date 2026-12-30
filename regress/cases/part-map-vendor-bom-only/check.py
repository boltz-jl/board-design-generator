"""fab_outputs.py --part-map: the substitute goes into this vendor's BOM only, FAB_NOTES lists it, and a map naming a
reference that is not on the board is refused."""
import csv
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "lib"))
from case_util import fail, run_tool, stage_board  # noqa: E402

with tempfile.TemporaryDirectory() as tmp:
    board = stage_board(tmp, HERE / "board.fake.json")
    out = Path(tmp) / "out"
    r = run_tool("fab_outputs.py", board, out, "--vendor", "jlc", "--part-map", HERE / "map.csv")
    if r.returncode:
        fail("fab.outputs-failed", f"fab_outputs --part-map exited {r.returncode}", r.stdout + r.stderr)
    rows = {x["Designator"]: x for x in csv.DictReader(open(out / "board-jlc" / "bom-jlc.csv", encoding="utf-8"))}
    if rows.get("R1", {}).get("MPN") != "0402WGF1501TCE" or rows["R1"]["Comment"] != "0402WGF1501TCE":
        fail("fab.part-map-not-applied", f"R1 line in the JLC BOM: {rows.get('R1')}")
    notes = (out / "board-jlc" / "FAB_NOTES.md").read_text(encoding="utf-8")
    if "--part-map" not in notes or "RC0402FR-071K5L" not in notes:
        fail("fab.part-map-not-noted", "FAB_NOTES.md does not list the substitution with the design's part")
    r = run_tool("fab_outputs.py", board, out, "--vendor", "generic")
    rows = list(csv.DictReader(open(out / "board-generic" / "bom-generic.csv", encoding="utf-8")))
    if not any(x["Part number"] == "RC0402FR-071K5L" for x in rows):
        fail("fab.part-map-leaked", "the generic BOM lost the design's part for R1")
    r = run_tool("fab_outputs.py", board, out, "--vendor", "jlc", "--part-map", HERE / "map_unknown_ref.csv")
    if r.returncode == 0 or "not on the board" not in r.stdout + r.stderr:
        fail("fab.part-map-unknown-ref", "a map naming R9 (not on the board) was accepted", r.stdout + r.stderr)
print("ok: part map applied to the JLC BOM only, noted, unknown reference refused")
