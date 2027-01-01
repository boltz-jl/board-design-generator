"""Run a board-design-generator KiCad tool against the stand-in pcbnew (regress/lib/pcbnew.py) and a stand-in kicad-cli.

    python -I <regress>/lib/run_tool.py <bdgen>/tools/TOOL.py ARGS...

The tool runs in this process as __main__ with the stand-in on sys.path first. kicad-cli calls (subprocess.run with
KICAD_CLI as the program) are answered here: the export commands write small placeholder files where kicad-cli would,
`pcb drc` answers with BOARD.drc.json beside the board (schematic_parity only when asked for, as KiCad), and
`pcb export pos` writes the placement CSV from the board's .fake.json. A tool that reaches a pcbnew call the
stand-in ends at (StopFake) prints "STOPPED at <call>" and exits 0, so a case can test only the start of a long tool.
"""
import csv
import json
import os
import runpy
import subprocess
import sys

LIB = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, LIB)
FAKE_CLI = os.path.join(LIB, "run_tool.py")      # an existing file, so the tools accept it as KICAD_CLI
os.environ["KICAD_CLI"] = FAKE_CLI
_run = subprocess.run


def _opt(args, name):
    return args[args.index(name) + 1] if name in args else None


def fake_cli(args):
    if "--version" in args:                         # bdgen/eda.py names the program in a gate's result line
        return subprocess.CompletedProcess(args, 0, "fake kicad-cli (regress)\n", "")
    board = args[-1]
    base = os.path.splitext(os.path.basename(board))[0]
    out = _opt(args, "--output") or _opt(args, "-o")
    kind = args[3] if len(args) > 3 else ""      # [cli, "pcb", "export", KIND, ...]
    if args[2] == "drc":
        with open(os.path.splitext(board)[0] + ".drc.json", encoding="utf-8") as fh:
            d = json.load(fh)
        if "--schematic-parity" not in args:
            d["schematic_parity"] = []
        with open(out, "w", encoding="utf-8") as fh:
            json.dump(d, fh)
    elif kind == "gerbers":
        os.makedirs(out, exist_ok=True)
        for layer in (_opt(args, "--layers") or "").split(","):
            open(os.path.join(out, f"{base}-{layer.replace('.', '_')}.gbr"), "w").write("G04 stand-in*\n")
    elif kind == "drill":
        os.makedirs(out, exist_ok=True)
        open(os.path.join(out, f"{base}-PTH.drl"), "w").write("M48\n")
    elif kind == "pos":
        with open(os.path.splitext(board)[0] + ".fake.json", encoding="utf-8") as fh:
            d = json.load(fh)
        with open(out, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["Ref", "Val", "Package", "PosX", "PosY", "Rot", "Side"])
            for f in d.get("footprints", []):
                w.writerow([f["ref"], f.get("value", ""), f.get("fpid", ""), f.get("x", 0), f.get("y", 0), 0,
                            "bottom" if f.get("layer") == "B.Cu" else "top"])
    elif out:
        open(out, "w").write("stand-in\n")
    return subprocess.CompletedProcess(args, 0, "", "")


def patched_run(args, *a, **kw):
    if isinstance(args, (list, tuple)) and args and args[0] == FAKE_CLI:
        return fake_cli(list(args))
    return _run(args, *a, **kw)


def main():
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    tool = os.path.abspath(sys.argv[1])
    sys.argv = [tool] + sys.argv[2:]
    sys.path.insert(1, os.path.dirname(tool))
    subprocess.run = patched_run
    import pcbnew
    try:
        runpy.run_path(tool, run_name="__main__")
    except pcbnew.StopFake as e:
        print(f"STOPPED at {e}")
        sys.exit(0)


if __name__ == "__main__":
    main()
