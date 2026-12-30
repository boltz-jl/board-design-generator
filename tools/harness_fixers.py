"""Board fixers for the harness repair loop: guarded runs, proposals waiting for approval, outcome history.

    python -I tools/harness_fixers.py list
    python -I tools/harness_fixers.py run FIXER BOARD [--mode auto|propose] [--opts k=v;k=v] [--violation ID]
                                      [--py KICAD_PYTHON] [--design DIR]
    python -I tools/harness_fixers.py proposals [--all] [--design DIR]
    python -I tools/harness_fixers.py approve ID [--by NAME] [--design DIR]
    python -I tools/harness_fixers.py reject ID --why TEXT [--by NAME] [--design DIR]
    python -I tools/harness_fixers.py history [--design DIR] [--json]
    python -I tools/harness_fixers.py promote [HISTORY.jsonl | DESIGN_DIR ...] [--n 5] [--boards 3]
    python -I tools/harness_fixers.py tidy BOARD.kicad_pcb [--work .harness/tidy] [--py KICAD_PYTHON]   (old form)
    python -I tools/harness_fixers.py fill-zones BOARD.kicad_pcb                                     (old form)

run         one registered fixer (bdgen/fixers.py: the list, each one's violation ids, confidence and scope) on
            a copy of BOARD, then the scope check (no locked item touched, only the kinds of change the fixer may
            make) and the guard (KiCad's DRC: unconnected, errors, warnings and every violation type, none may
            rise). auto: the result replaces BOARD, the old board stays in .harness/fixers/<id>/before/.
            propose: BOARD is left alone and .harness/proposals/<id>/ gets summary.md, patch.diff, both boards and
            proposal.json, applied only by `approve ID`. The design's .harness/fixers.toml may demote a fixer
            ([fixer.NAME] mode = "propose" or "off") and give its tool extra arguments (args = [...]).
approve     applies a pending proposal if BOARD is still byte for byte the board it was made from (else: stale).
history     the outcomes recorded in .harness/fixer_history.jsonl; promote: which fixers have earned auto mode
            (5 clean outcomes on 3 distinct boards since their last rollback or rejection; FRAMEWORK.md
            "Mechanical fixes").
tidy        (old form, still accepted) tools/tidy_pipeline.sh into --work, copied back only if neither KiCad's
            unconnected count nor its DRC error count rose (OPEN BDG-O-002). `run tidy-routes` is the guarded form.
fill-zones  (old form) KiCad's own filler, in place. `run fill-zones` is the guarded form.

Exit 0 when a fix was applied (or a command succeeded), 1 when it was not (refused, proposed, rolled back,
nothing to do), 2 on a usage or tool error. Registered in a design's stages.toml as the [[fixer]] action
bdgen-fix (examples/stages.example.toml).
"""
import json
import os
import re
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPORT = re.compile(r"^(\d+)\s+\S+\s+open/errors (\S+) (\S+)")


def opens(output):
    """[(step, open count or None)] from the pipeline's report lines."""
    out = []
    for line in output.splitlines():
        m = REPORT.match(line.strip())
        if m:
            out.append((int(m.group(1)), int(m.group(2)) if m.group(2).isdigit() else None))
    return out


def errors(output):
    """[DRC error count or None] per step, from the pipeline's report lines."""
    ms = [REPORT.match(line.strip()) for line in output.splitlines()]
    return [int(m.group(3)) if m.group(3).isdigit() else None for m in ms if m]


def decide(output):
    """(final board path or None, reason) from the pipeline output."""
    steps = opens(output)
    final = next((ln.split(" ", 1)[1].strip() for ln in output.splitlines() if ln.startswith("FINAL ")), None)
    if not steps or not final:
        return None, "the pipeline did not finish"
    first, last = steps[0][1], steps[-1][1]
    if first is None or last is None:
        return None, "kicad-cli not found: the unconnected count is unknown, so the result is not copied"
    if last > first:
        return None, f"unconnected count rose from {first} to {last}: take the board from an earlier step by hand"
    e0, e1 = errors(output)[0], errors(output)[-1]
    if e0 is None or e1 is None or e1 > e0:
        return None, f"DRC errors went from {e0} to {e1}: take the board from an earlier step by hand"
    return final, f"unconnected {first} -> {last}"


def tidy(board, work, py=None):
    sh = shutil.which("bash")
    if not sh:
        print("bash not found: tools/tidy_pipeline.sh needs it")
        return 2
    env = dict(os.environ, **({"PY": py} if py else {}))
    r = subprocess.run([sh, os.path.join(ROOT, "tools", "tidy_pipeline.sh"), board, work], capture_output=True,
                       text=True, encoding="utf-8", errors="replace", env=env)
    print(r.stdout[-3000:], r.stderr[-1000:], sep="")
    if r.returncode:
        return 2
    final, why = decide(r.stdout)
    if not final:
        print("NOT APPLIED:", why)
        return 1
    shutil.copyfile(board, os.path.join(work, "before.kicad_pcb"))
    shutil.copyfile(final, board)
    print("APPLIED:", why, "->", board)
    return 0


def fill(board):
    sys.path.insert(0, ROOT)
    from bdgen.backends.kicad_pcb import fill_zones
    rep = fill_zones(board, fill_only=True)
    print({k: rep.get(k) for k in ("zones", "filled", "polygons", "skipped")})
    return 0 if rep.get("filled") else 1


def _flag(argv, name, default=None):
    return argv[argv.index(name) + 1] if name in argv and argv.index(name) + 1 < len(argv) else default


def _fixers_main(argv):
    sys.path.insert(0, ROOT)
    from bdgen import fixers as fx
    cmd, rest = argv[1], argv[2:]
    design = _flag(rest, "--design", ".")
    try:
        if cmd == "list":
            for f in fx.REGISTRY.values():
                mode = "auto" if f.confidence >= fx.AUTO_THRESHOLD else "propose"
                print(f"{f.name:12s} {f.confidence:.2f} {mode:7s} {', '.join(f.violations)}")
                print(f"{'':12s} scope {', '.join(sorted(f.scope))}; runs {f.tool}")
            return 0
        if cmd == "run":
            if len(rest) < 2 or rest[0].startswith("--"):
                print(__doc__)
                return 2
            res = fx.run_fixer(rest[0], design, rest[1], opts=fx.decode_opts(_flag(rest, "--opts", "-")),
                               mode=_flag(rest, "--mode", "auto"), py=_flag(rest, "--py"),
                               violation=_flag(rest, "--violation", ""))
            word = {"applied": "APPLIED", "proposed": "PROPOSED"}.get(res["outcome"], "NOT APPLIED")
            print(f"{word} ({res['outcome']}): {res['fixer']} on {res['board']}: {res['reason']}")
            for p in res["problems"][:10]:
                print("  -", p)
            print(f"  details: .harness/{'proposals' if res['mode'] == 'propose' else 'fixers'}/{res['id']}/summary.md")
            return res["exit"]
        if cmd == "proposals":
            rows = fx.proposals(design, None if "--all" in rest else "pending")
            for d in rows:
                print(f"{d['id']:40s} {d['status']:9s} {d['fixer']:12s} {d['board']}  {d.get('violation', '')}")
            print(f"{len(rows)} proposal(s)" + ("" if "--all" in rest else " pending"))
            return 0
        if cmd in ("approve", "reject"):
            if not rest or rest[0].startswith("--"):
                print(__doc__)
                return 2
            if cmd == "approve":
                d = fx.approve(design, rest[0], by=_flag(rest, "--by", ""))
                print(f"APPROVED {d['id']}: {d['fixer']} applied to {d['board']}")
            else:
                why = _flag(rest, "--why", "")
                if not why:
                    print("reject needs --why TEXT (it is the evidence a fixer is promoted or not on)")
                    return 2
                d = fx.reject(design, rest[0], why=why, by=_flag(rest, "--by", ""))
                print(f"REJECTED {d['id']}: {why}")
            return 0
        if cmd == "history":
            recs = fx.read_history(design)
            if "--json" in rest:
                print(json.dumps(recs, indent=1))
                return 0
            for r in recs:
                print(f"{r['at']}  {r.get('fixer', '?'):12s} {r.get('outcome', '?'):11s} {r.get('board', '')}  "
                      f"{r.get('reason', '')[:100]}")
            print(f"{len(recs)} record(s)")
            return 0
        if cmd == "promote":
            paths = [a for i, a in enumerate(rest) if not a.startswith("--") and (i == 0 or rest[i - 1] not in
                                                                                   ("--n", "--boards", "--design"))]
            n = int(_flag(rest, "--n", fx.PROMOTE_CLEAN))
            b = int(_flag(rest, "--boards", fx.PROMOTE_BOARDS))
            table = fx.promotion(fx.read_history(*(paths or [design])), n, b)
            for name, s in sorted(table.items()):
                verdict = ("may be promoted to auto" if s["eligible"] and s["mode"] == "propose" else
                           "should go back to propose (rolled back or rejected since)" if s["demote"] else
                           "auto" if s["mode"] == "auto" else f"stays propose (needs {n} clean on {b} boards)")
                print(f"{name:12s} {s['mode']:7s} clean {s['clean']} on {s['boards']} board(s), refused "
                      f"{s['refused']}, proposed {s['proposed']}" + (f", count restarted {s['reset_at']}"
                                                                    if s["reset_at"] else "") + f": {verdict}")
            return 0
    except fx.FixerError as e:
        print("harness_fixers:", e)
        return 2
    print(__doc__)
    return 2


def main(argv):
    if len(argv) >= 2 and argv[1] in ("list", "run", "proposals", "approve", "reject", "history", "promote"):
        return _fixers_main(argv)
    if len(argv) < 3 or argv[1] not in ("tidy", "fill-zones"):
        print(__doc__)
        return 2
    board = argv[2]
    if not os.path.isfile(board):
        print("no board:", board)
        return 2
    if argv[1] == "tidy":
        work = argv[argv.index("--work") + 1] if "--work" in argv else os.path.join(".harness", "tidy")
        return tidy(board, work, argv[argv.index("--py") + 1] if "--py" in argv else None)
    return fill(board)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
