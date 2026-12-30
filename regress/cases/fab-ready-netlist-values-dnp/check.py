"""fab_ready.py --netlist: a board value or do-not-populate mark that differs from the netlist fails, a do-not-populate
part on the BOM or placement list fails, a run without a netlist does not pass, and a matching board does."""
import json
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "lib"))
from case_util import fail, run_tool, stage_board  # noqa: E402


def check(folder, *args):
    js = Path(folder) / "ready.json"
    r = run_tool("fab_ready.py", Path(folder) / "board.kicad_pcb", "--json", js, *args)
    if not js.exists():
        fail("fab.ready-crashed", f"fab_ready wrote no JSON (exit {r.returncode})", r.stdout + r.stderr)
    rows = [c for c in json.loads(js.read_text(encoding="utf-8")) if c["check"] == "netlist"]
    return ("FAIL" if any(c["status"] == "FAIL" for c in rows) else "PASS" if rows else "not checked",
            [i for c in rows for i in c["items"]])


NET = HERE / "board.net"
with tempfile.TemporaryDirectory() as tmp:
    board = stage_board(tmp, HERE / "board.fake.json")
    r = run_tool("fab_outputs.py", board, Path(tmp) / "out", "--vendor", "jlc", "--owner", "regress")
    if r.returncode:
        fail("fab.outputs-failed", f"fab_outputs exited {r.returncode}", r.stdout + r.stderr)
    out = Path(tmp) / "out" / "board-jlc"
    st, items = check(tmp, "--netlist", NET, "--outputs", out)
    text = "\n".join(items)
    if st != "FAIL":
        fail("fab.netlist-mismatch-passed", f"R1 is 10 on the board and 100 in the netlist, C1 is do-not-populate only in "
             f"the netlist and is on the placement list; the netlist check says: {st}")
    want = ["R1: value", "R1: MPN", "C1: do not populate", "bom-jlc.csv: C1", "bom-jlc.csv: R1", "cpl-jlc.csv: C1"]
    gone = [w for w in want if w not in text]
    if gone or "C2" in text:
        fail("fab.netlist-items", f"missing {gone}, or a finding on C2, which agrees", text)
    if check(tmp)[0] != "FAIL":
        fail("fab.netlist-skip-passed", "a run without --netlist compared nothing and did not fail")
    empty = Path(tmp) / "empty.net"
    empty.write_text('(export (version "E") (components) (nets))', encoding="utf-8")
    if check(tmp, "--netlist", empty)[0] != "FAIL":
        fail("fab.netlist-empty-passed", "an empty netlist passed")
    # the corrected board, with the lists made from it, passes
    fj = Path(tmp) / "board.fake.json"
    d = json.loads(fj.read_text(encoding="utf-8"))
    for f in d["footprints"]:
        if f["ref"] == "R1":
            f["value"], f["fields"]["MPN"] = "100", "PART-R100"
        f["dnp"] = f["ref"] == "C1"
    fj.write_text(json.dumps(d), encoding="utf-8")
    r = run_tool("fab_outputs.py", board, Path(tmp) / "out", "--vendor", "jlc", "--owner", "regress")
    st, items = check(tmp, "--netlist", NET, "--outputs", out)
    if r.returncode or st != "PASS":
        fail("fab.netlist-good-board-fails", f"the matching board: {st}", "\n".join(items) + r.stderr)
print("ok: value, part number, do-not-populate mark and both lists compared with the netlist")
