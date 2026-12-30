"""Stage gates: run a design's gates stage by stage and report which stage the board has really reached.

    python tools/stage_gate.py status  [--design DIR] [--file stages.toml] [--all] [--md OUT.md]
    python tools/stage_gate.py run STAGE [--design DIR] [--file stages.toml]
    python tools/stage_gate.py list

The stages are fixed by the framework (below, and FRAMEWORK.md "Stages and gates"); a design says how each
stage's gate is checked in its stages.toml (default: DIR/stages.toml). A stage passes when every gate in it
passes. `status` walks the stages in order and stops at the first that fails (with --all it runs every
stage and reports each); the board's stage is the last one passed with all stages before it passed too.

stages.toml:

    [design]
    name = "my-board"

    [[gate]]
    stage = "part-intake"            # one of the stage keys
    name = "datasheet register"
    run = "python -I tools/part_register.py gate hw/datasheets/register.csv"   # exit 0 = pass
    timeout = 120                    # seconds, optional (600)
    heavy = true                     # optional: skipped with --quick (KiCad DRC, simulations)

    [[gate]]
    stage = "requirements"
    name = "requirements agreed"
    signoff = "docs/requirements.md" # a file that must exist ...
    contains = "Status: agreed"      # ... and contain this text (optional)

Commands run from the design directory with the shell; {bdgen} in a command is replaced by the framework
root. Output is cut to the last lines on failure. A stage with no gates is reported "no gates" and does
not pass: every stage must say how it is checked.

Since 2026-12-28 this is a compatibility front end to the harness runtime (harness/, FRAMEWORK.md "The harness
runtime"): the same stages.toml and commands, run by harness, so every run also updates the design's
.harness/checkpoint.json and .harness/violations/. A gate may now write findings to {violations} and name an
adapter (bdgen-rules, bdgen-fab-ready, bdgen-drc, bdgen-route-metrics); [[stage]] and [[fixer]] tables are
accepted. For resume, brief, notes and the repair loop use tools/bdgen_harness.py.
"""
import argparse
import sys
from pathlib import Path

BDGEN = Path(__file__).resolve().parents[1]
if str(BDGEN) not in sys.path:
    sys.path.insert(0, str(BDGEN))

from bdgen import harness_adapter  # noqa: E402
from harness import HarnessError  # noqa: E402
from harness.checkpoint import compute_status, load_checkpoint, save_checkpoint, stage_reached  # noqa: E402
from harness.graph import load_graph  # noqa: E402
from harness.runner import env_vars, run_stage as harness_run_stage  # noqa: E402

harness_adapter.register()

STAGES = [
    ("requirements", "Requirements and interfaces", "requirements and interface documents agreed"),
    ("part-selection", "Part selection", "every part number in the register; ordering code decoded "
                                          "(grade, package, temperature); availability checked"),
    ("part-intake", "Part intake: symbols, pin tables, footprints", "register gate: every non-passive "
                                                                      "footprint matches its datasheet"),
    ("schematic", "Schematic", "ERC clean, design-rule checks, pad coverage"),
    ("analysis", "Pre-layout analysis", "power budget, protection thresholds, timing margins inside limits"),
    ("placement", "Floorplan and placement", "courtyards clear, heights and keep-outs met, placement rules"),
    ("routing", "Routing", "DRC clean with 0 unconnected, route audit, length and skew limits"),
    ("post-layout", "Post-layout simulation", "SI, PDN and thermal results inside their criteria"),
    ("release", "Release package", "all earlier gates on the final files, fab package checked"),
    ("bring-up", "Bring-up and test", "test plan results recorded"),
]
KEYS = [s[0] for s in STAGES]


def load(design, file):
    path = Path(file).resolve() if file else Path(design) / "stages.toml"
    if not path.exists():
        sys.exit(f"no stages file: {path}")
    try:
        graph = load_graph(design, str(path))
    except HarnessError as e:
        sys.exit(f"{path.name}: {e}")
    for key, st in graph.stages.items():
        if key not in KEYS:
            names = ", ".join(repr(g.name) for g in st.gates) or "(no gates)"
            sys.exit(f"gate {names}: unknown stage {key!r}; stages: {', '.join(KEYS)} "
                     "(other stage graphs: tools/bdgen_harness.py)")
    return graph


def variables():
    v = env_vars()
    v.setdefault("bdgen", str(BDGEN))
    return v


def gate_detail(gate, rec, viols):
    if rec["status"] == "skip":
        return "heavy gate skipped (--quick)"
    if gate.signoff:
        if rec["status"] == "pass":
            return gate.signoff
        return next((v["message"] for v in viols if v["criterion"] == gate.name), f"signoff {gate.signoff} failed")
    tail = (rec.get("tail") or "").strip()
    return f"{rec.get('seconds') or 0:.0f} s; {tail}"


def run_stage(key, graph, design, quick, ck):
    """(status, [(gate name, pass|fail|skip, detail)]): status is pass, fail, incomplete or no gates."""
    st = graph.stages.get(key)
    if st is None or not st.gates:
        return "no gates", []
    rec, viols = harness_run_stage(design, graph, key, ck, vars=variables(), quick=quick)
    gates = {g.name: g for g in st.gates}
    rows = [(r["name"], r["status"], gate_detail(gates[r["name"]], r, viols)) for r in rec["gates"]]
    if any(s == "fail" for _, s, _ in rows):
        return "fail", rows
    if any(s == "skip" for _, s, _ in rows):
        return "incomplete", rows
    return "pass", rows


def save(design, graph, ck):
    ck["stage_reached"] = stage_reached(graph, compute_status(graph, ck, design))
    save_checkpoint(design, ck)


def cmd_status(o):
    design = Path(o.design).resolve()
    graph = load(design, o.file)
    ck = load_checkpoint(design, graph.name)
    name = graph.name
    reached, out, stopped = None, [], False
    for i, (key, title, _) in enumerate(STAGES):
        if stopped and not o.all:
            out.append((i, key, title, "not run", []))
            continue
        st, rows = run_stage(key, graph, design, o.quick, ck)
        out.append((i, key, title, st, rows))
        if st == "pass" and not stopped:
            reached = i
        elif not stopped:
            stopped = True
    lines = [f"# Stage gates: {name}", "",
             f"Board stage: **{reached} {STAGES[reached][1]}**" if reached is not None else "Board stage: none passed",
             "", "| # | Stage | Result | Gates |", "|---|---|---|---|"]
    for i, key, title, st, rows in out:
        g = "; ".join(f"{n}: {s}" for n, s, _ in rows) or "-"
        lines.append(f"| {i} | {title} | {st} | {g} |")
    detail = [f"\n## {title}\n" + "\n".join(f"- {n}: {s}. {d.replace(chr(10), ' / ')}" for n, s, d in rows)
              for i, key, title, st, rows in out if any(s == "fail" for _, s, _ in rows)]
    text = "\n".join(lines) + ("\n\n## Failures" + "".join(detail) if detail else "") + "\n"
    save(design, graph, ck)
    print(text)
    if o.md:
        Path(o.md).write_text(text, encoding="utf-8")
    sys.exit(0 if reached == len(STAGES) - 1 else 1)


def cmd_run(o):
    design = Path(o.design).resolve()
    graph = load(design, o.file)
    ck = load_checkpoint(design, graph.name)
    st, rows = run_stage(o.stage, graph, design, o.quick, ck)
    save(design, graph, ck)
    for n, s, d in rows:
        print(f"{n}: {s}\n    {d.replace(chr(10), chr(10) + '    ')}")
    print(f"STAGE {o.stage}: {st}")
    sys.exit(0 if st == "pass" else 1)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for c in ("status", "run"):
        a = sub.add_parser(c)
        if c == "run":
            a.add_argument("stage", choices=KEYS)
        a.add_argument("--design", default=".")
        a.add_argument("--file")
        a.add_argument("--quick", action="store_true", help="skip gates marked heavy")
        if c == "status":
            a.add_argument("--all", action="store_true", help="run every stage, not only up to the first failure")
            a.add_argument("--md")
    sub.add_parser("list")
    o = ap.parse_args()
    if o.cmd == "list":
        for i, (k, t, g) in enumerate(STAGES):
            print(f"{i} {k:15s} {t}: {g}")
    elif o.cmd == "status":
        cmd_status(o)
    else:
        cmd_run(o)


if __name__ == "__main__":
    main()
