"""sync_netlist.py --phase parts: parts already on the board take the netlist's value, part number and do-not-populate mark."""
import json
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "lib"))
from case_util import fail, run_tool, stage_board  # noqa: E402

with tempfile.TemporaryDirectory() as tmp:
    board = stage_board(tmp, HERE / "board.fake.json")
    place = Path(tmp) / "place.csv"
    place.write_text("ref,side,x_mm,y_mm,rot_deg\n", encoding="utf-8")
    r = run_tool("sync_netlist.py", board, HERE / "board.net", place, Path(tmp) / "out.kicad_pcb", "--phase", "parts")
    res = Path(tmp) / "out.fake.json"
    if r.returncode or not res.exists():
        fail("sync.failed", f"sync_netlist exited {r.returncode} without a board", r.stdout + r.stderr)
    f = {x["ref"]: x for x in json.loads(res.read_text(encoding="utf-8"))["footprints"]}
    got = {k: (v["value"], v["fields"]["MPN"], bool(v.get("dnp"))) for k, v in f.items()}
    want = {"C1": ("100nF", "PART-C1", True), "C2": ("100nF", "PART-C1", False), "R1": ("100", "PART-R100", False)}
    if got != want:
        fail("sync.stale-value-or-dnp", f"after the sync the board has {got}, the netlist {want}", r.stdout)
print("ok: value, part number and do-not-populate mark follow the netlist")
