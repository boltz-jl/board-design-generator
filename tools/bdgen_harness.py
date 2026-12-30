"""board-design-generator's entry to the harness runtime: the harness CLI with board-design-generator's adapters registered and {bdgen} filled in.

    python <bdgen>/tools/bdgen_harness.py status|run|repair|brief|note|validate|regress|boundary [--design .] ...
    python <bdgen>/tools/bdgen_harness.py fixers list|run|proposals|approve|reject|history|promote ...

Same commands and options as `python -m harness` (harness/README.md). This wrapper only
  - puts the board-design-generator root on sys.path, so the vendored `harness/` and `bdgen` import from a design repo,
  - sets {bdgen} to the board-design-generator root unless --var bdgen=... or HARNESS_VAR_BDGEN says otherwise,
  - registers the adapters of bdgen/harness_adapter.py (bdgen-rules, bdgen-fab-ready, bdgen-drc,
    bdgen-route-metrics), so a gate can say adapter = "bdgen-fab-ready",
  - tells the adapters the design directory (for its .harness/fixers.toml) and, for repair, the --min-confidence
    that splits the registered fixers into auto and propose mode (bdgen/fixers.py),
  - after repair, adds the fixer proposals waiting for approval to .harness/blocker.md and blocker.json,
  - passes `fixers ...` to tools/harness_fixers.py (approve ID, reject ID --why, history, promote).
tools/stage_gate.py (status, run, list) keeps working on the same stages.toml and runs through the same runtime.
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _opt(argv, name, default=None):
    for i, a in enumerate(argv):
        if a == name and i + 1 < len(argv):
            return argv[i + 1]
        if a.startswith(name + "="):
            return a.split("=", 1)[1]
    return default


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if ROOT not in sys.path:
        sys.path.insert(0, ROOT)
    os.environ.setdefault("HARNESS_VAR_BDGEN", ROOT)
    if argv[:1] == ["fixers"]:
        import importlib.util
        spec = importlib.util.spec_from_file_location("harness_fixers", os.path.join(ROOT, "tools", "harness_fixers.py"))
        hf = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(hf)
        return hf.main(["harness_fixers.py", *argv[1:]])
    from bdgen import fixers, harness_adapter
    from harness.cli import main as harness_main
    harness_adapter.register()
    design = os.path.abspath(_opt(argv, "--design", "."))
    harness_adapter.DESIGN = design
    if argv[:1] == ["repair"]:
        try:
            harness_adapter.AUTO_THRESHOLD = float(_opt(argv, "--min-confidence", fixers.AUTO_THRESHOLD))
        except ValueError:
            pass
    code = harness_main(argv)
    if argv[:1] == ["repair"] and "--dry-run" not in argv:
        pend = fixers.proposals(design, "pending")
        if pend:
            fixers.add_to_blocker(design)
            print(f"  {len(pend)} fixer proposal(s) waiting: bdgen_harness.py fixers proposals --design {design}")
    return code


if __name__ == "__main__":
    sys.exit(main())
