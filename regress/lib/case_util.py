"""Helpers for regression-case check scripts: paths, and running a tool through the stand-in KiCad (run_tool.py)."""
import subprocess
import sys
from pathlib import Path

LIB = Path(__file__).resolve().parent
REPO = LIB.parents[1]
TOOLS = REPO / "tools"


def run_tool(tool, *args, cwd=None):
    """Run tools/<tool> under the stand-in pcbnew; returns CompletedProcess (text)."""
    return subprocess.run([sys.executable, "-I", str(LIB / "run_tool.py"), str(TOOLS / tool), *map(str, args)],
                          capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=cwd)


def run_plain(tool, *args, cwd=None):
    """Run tools/<tool> with this Python, no stand-in (plain-Python tools)."""
    return subprocess.run([sys.executable, "-I", str(TOOLS / tool), *map(str, args)], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", cwd=cwd)


def fail(violation_id, message, detail=""):
    """Report a regression: the violation id on stdout (regress matches it), exit 1."""
    print(f"{violation_id}: {message}")
    if detail:
        print(detail[-2000:])
    sys.exit(1)


def stage_board(folder, fake_json, name="board"):
    """Copy the base 2-layer board and project (lib/) and the case's .fake.json into folder; return the board path."""
    import shutil
    folder = Path(folder)
    for ext in ("kicad_pcb", "kicad_pro"):
        shutil.copyfile(LIB / f"board.{ext}", folder / f"{name}.{ext}")
    shutil.copyfile(fake_json, folder / f"{name}.fake.json")
    return folder / f"{name}.kicad_pcb"
