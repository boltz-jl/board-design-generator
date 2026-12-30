"""Routing practice rules on a .kicad_pcb (bdgen/route_rules.py): what a finished route looks like, as findings.

Plain Python, no KiCad needed (run it with the Python that has board-design-generator's dependencies):

    python tools/route_rules.py BOARD.kicad_pcb [--layout-spec REQ.yaml] [--waivers WAIVERS.toml]
                                [--rules ID,ID] [--exclude ID,ID] [--show RULE] [--n 20]
                                [--json OUT.json] [--fail]

Prints the count per rule (and how many sit on locked copper), the rules not checked because the requirements
declare nothing for them, and, with --show, the findings of one rule with where they are.

--layout-spec     the layout requirements YAML; its ``routing:`` section gives pairs, skew and gap tolerances,
                  length groups and the stitching frequency (bdgen/layout/spec.py)
--waivers         TOML, ``[[waiver]]`` tables: type (rule id), max_count, reason, optional refs, nets (globs).
                  A waiver with no reason is refused; one whose bound is exceeded waives nothing.
--json            writes the board-design-generator rule-engine report (input of the harness adapter "bdgen-rules")
--fail            exits 1 when any unwaived finding is left (a routing gate); without it, 1 only for a refused
                  waiver or an error-severity finding (there are none today: every practice rule is a warning)
"""
import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from bdgen import route_rules  # noqa: E402


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("board")
    ap.add_argument("--layout-spec", default="")
    ap.add_argument("--waivers", default="")
    ap.add_argument("--rules", default="")
    ap.add_argument("--exclude", default="")
    ap.add_argument("--show", default="")
    ap.add_argument("--n", type=int, default=20)
    ap.add_argument("--json", default="")
    ap.add_argument("--fail", action="store_true")
    a = ap.parse_args(argv)

    opts = route_rules.Options(rules=tuple(x for x in a.rules.split(",") if x),
                               exclude=tuple(x for x in a.exclude.split(",") if x))
    if a.layout_spec:
        from bdgen.layout import spec
        opts.routing = spec.loads(open(a.layout_spec, encoding="utf-8").read(), a.layout_spec)[0].routing
    rep = route_rules.check_board(a.board, opts)
    res = route_rules.apply_waivers(rep, route_rules.load_waivers(a.waivers) if a.waivers else ())
    counts = route_rules.summary(rep)
    print("routing practice: %s" % a.board)
    for rid, c in counts.items():
        print("  %-26s %d%s" % (rid, c["count"], "  (%d on locked copper)" % c["locked"] if c["locked"] else ""))
    if rep.skipped_rules:
        print("  not checked (nothing declared): " + ", ".join(rep.skipped_rules))
    for k, n in sorted(res["waived"].items()):
        print("  waived: %s %d" % (k, n))
    for k, (got, lim) in sorted(res["over_budget"].items()):
        print("  OVER DECLARED BOUND: %s %d, declared max %d (nothing waived)" % (k, got, lim))
    for why in res["refused"]:
        print("  waiver refused: " + why)
    if a.show:
        for v in rep.by_rule().get(a.show, [])[:a.n]:
            print("    " + v.message)
    if a.json:
        d = rep.to_dict()
        d["summary"]["board"] = a.board
        d["summary"].update({"skipped": rep.skipped_rules, **res})
        with open(a.json, "w", encoding="utf-8") as fh:
            json.dump(d, fh, indent=1)
    bad = res["refused"] or rep.errors or (a.fail and rep.violations)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
