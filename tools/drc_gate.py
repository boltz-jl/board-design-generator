"""DRC as a gate: run KiCad's DRC on a board and fail on violations and unconnected items.

    python -I tools/drc_gate.py BOARD.kicad_pcb [--only TYPE[,TYPE]] [--ignore TYPE[,TYPE]]
                                [--severity error|warning] [--refill] [--parity] [--json OUT.json]
                                [--eda kicad|kelvin] [--cli PATH]

Runs `kicad-cli pcb drc --format json` (kicad-cli from env KICAD_CLI, else on PATH), then counts violations
by type (KiCad's "type" key, for example clearance, courtyards_overlap, diff_pair_gap_out_of_range) and the
unconnected items. --only limits the count to those types (and skips the unconnected count unless
"unconnected" is listed); --ignore drops types, for findings the design has waived in its deviations register
(cite the entry in the stages file comment). Severity: errors only by default; --severity warning counts both.
--refill refills zones first (stale fills give false clearance findings). Exit 1 when anything is counted.
--parity also compares the board with BOARD.kicad_sch beside it (values, do-not-populate marks, footprints, nets) and
counts every difference whatever --severity says: KiCad files a changed value or mark as a warning. It fails when
KiCad could not read the schematic (kicad-cli then exits 0 with an empty list). A board board-design-generator wrote has no part-number
fields: add --ignore footprint_symbol_field_mismatch there (OPEN BDG-O-012).

--eda kelvin (or env BDGEN_EDA=kelvin) runs the same command with Kelvin's CLI (bdgen/eda.py): a faster working check.
The result line names the program that ran. A stage gate always runs KiCad (the harness sets BDGEN_EDA=kicad), so the
final check before a stage is signed is KiCad's. --cli PATH overrides the program path for either backend.

KiCad must not have the board open, and only one KiCad process should run at a time.
"""
import argparse
import collections
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

_SPEC = importlib.util.spec_from_file_location(
    "bdgen_eda", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bdgen", "eda.py"))
eda = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(eda)

# a pin the schematic leaves open: it has a net of its own there and none on a board board-design-generator wrote, no difference
OPEN_PIN = "missing net given by schematic (unconnected-"


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("board")
    ap.add_argument("--only")
    ap.add_argument("--ignore")
    ap.add_argument("--severity", choices=("error", "warning"), default="error")
    ap.add_argument("--refill", action="store_true")
    ap.add_argument("--parity", action="store_true")
    ap.add_argument("--json")
    ap.add_argument("--eda", choices=eda.BACKENDS, help="kicad (default) or kelvin; else env BDGEN_EDA")
    ap.add_argument("--cli", help="path to the CLI (else env KICAD_CLI / KELVIN_CLI, else PATH)")
    o = ap.parse_args()
    try:
        backend = eda.choice(o.eda)
        cli = o.cli or eda.check_cli(backend)[1]
        backend = eda.backend_of(cli)
        if backend == "kelvin":
            eda.choice("kelvin")                   # refused inside a stage gate, whichever way Kelvin was asked for
    except (ValueError, FileNotFoundError) as e:
        sys.exit(str(e))
    tool = eda.label(cli)
    out = Path(o.json) if o.json else Path(tempfile.mkdtemp()) / "drc.json"
    cmd = [cli, "pcb", "drc", "--format", "json", "--severity-all", "-o", str(out), o.board]
    if o.refill:
        cmd.insert(3, "--refill-zones")
    if o.parity:
        cmd.insert(3, "--schematic-parity")
    r = subprocess.run(cmd, capture_output=True, text=True)
    if not out.exists():
        sys.exit(f"{tool} DRC failed ({r.returncode}): {r.stderr.strip()[-400:]}")
    if o.parity and "Failed to fetch schematic netlist" in (r.stdout or "") + (r.stderr or ""):
        sys.exit("DRC GATE FAIL: schematic parity not tested, KiCad found no readable schematic beside the board")
    d = json.loads(out.read_text(encoding="utf-8"))
    sev = {"error"} if o.severity == "error" else {"error", "warning"}
    only = set(o.only.split(",")) if o.only else None
    ignore = set(o.ignore.split(",")) if o.ignore else set()
    cnt = collections.Counter()
    for v in d.get("violations", []):
        t = v.get("type", "?")
        if v.get("severity") in sev and t not in ignore and (only is None or t in only):
            cnt[t] += 1
    for v in d.get("schematic_parity", []) if o.parity else []:
        t = v.get("type", "?")
        if OPEN_PIN not in v.get("description", "") and t not in ignore and (only is None or t in only):
            cnt[t] += 1
    unc = [u for u in d.get("unconnected_items", []) if u.get("severity", "error") in sev]
    if (only is None or "unconnected" in only) and "unconnected" not in ignore:
        if unc:
            cnt["unconnected"] = len(unc)
    for t, n in cnt.most_common():
        print(f"{t}: {n}")
    total = sum(cnt.values())
    print(f"DRC GATE {'FAIL' if total else 'PASS'}: {total} counted ({o.severity} and above"
          f"{', only ' + o.only if o.only else ''}{', ignoring ' + o.ignore if o.ignore else ''}; checked with {tool})")
    if backend == "kelvin":
        print("note: a working check on Kelvin; the final check is KiCad's (stage gates run with BDGEN_EDA=kicad)")
    sys.exit(1 if total else 0)


if __name__ == "__main__":
    main()
