"""Draw a bdgen design as a readable schematic and check it (the driver of bdgen.readable).

    python -m bdgen.readable --design <generator.py | module> --plan <plan.py> --out <folder> [--pages p1,p2]

Writes the KiCad project (one A3 sheet per page of the plan, a root sheet with the block diagram, the generated
symbol library and the library tables) and then checks:
  - parts: every part of the design is on a page (a full run; with --pages only the pages drawn are checked);
  - netlist: KiCad's exported netlist against the design, pin by pin (net names without the leading sheet path);
    every pin of every drawn part must carry its design net, and a pin the design leaves open may only be on
    KiCad's "unconnected-(...)" net;
  - ERC (kicad-cli, errors only);
  - drawing: the engine's own check before the files are written (more than --max-problems, default 0, fails), and
    check_drawing.py under a Python with pymupdf (counts reported; a crash fails).
A step that cannot run (an export, ERC, the drawing check) fails the run: a check that was not made is not a pass.
The run ends with "RESULT: PASS" or "RESULT: FAIL: <reasons>" and exit 0 or 1.

The plan (a Python module, given by path or name) is the unit's: its pages and every unit-specific setting.
  PLAN            [(page file name, title, [blocks])]; a block is (heading, note, source, recipe, callouts) or "|"
                  (next column) or "=" (next row). source: "<block>/<group title start>" joined by " + "
                  (groups from bridge.groups: "<ref> <value>", "<ref> unit <n>:", "<block> parts" or a SPLIT title)
  HOME, SPLIT, UNIT_SPLIT, FLAG_SOURCES, LABEL_NETS, KEEP_GLOBAL, TITLES   placement and page details
  STYLES, SOC_STYLE, RECIPES                                              drawing: added to the engine's tables
  STYLED, UNITS, BANK_UNITS, CONNECTOR_KEYS, DISCRETE                     symbols (bridge.py)
  POWER_NETS      supply nets drawn as power symbols besides "+..." names, GND and the design's rails
  SETTINGS        dict: project, library, library_file, company, drawn, generator, date, rev, title, fp_libs
                  (configure()); command-line options override them
The design: a Python file or module whose build() (or --build NAME) returns a bdgen Design with
metadata["schematic_blocks"] = {block: [refs]}.
"""
import importlib
import importlib.util
import os
import re
import subprocess
import sys
import types
from pathlib import Path

from . import bridge
from . import draw as D
from . import kisch as K
from . import pages as PG

HERE = Path(__file__).resolve().parent
PLAN_KEYS = ("PLAN", "HOME", "SPLIT", "UNIT_SPLIT", "FLAG_SOURCES", "LABEL_NETS", "KEEP_GLOBAL", "TITLES", "STYLES",
             "SOC_STYLE", "RECIPES", "STYLED", "UNITS", "BANK_UNITS", "CONNECTOR_KEYS", "DISCRETE", "POWER_NETS",
             "SETTINGS")


def configure(project=None, library=None, library_file=None, company=None, drawn=None, generator=None, date=None,
              rev=None, fp_libs=None, **_):
    """Engine settings for one unit (None keeps the current value); clears the symbol caches that depend on them."""
    for attr, v in (("PROJECT", project), ("LIB", library), ("LIB_FILE", library_file), ("COMPANY", company),
                    ("DRAWN", drawn), ("GENERATOR", generator), ("FP_LIBS", fp_libs)):
        if v is not None:
            setattr(K, attr, v)
    if date is not None:
        D.DATE = date
    if rev is not None:
        D.REV = rev
    K._RAIL.clear()
    K._CMC.clear()


def load_module(spec, name):
    """A module from a file path (its folder goes on sys.path, for its own imports) or an importable name."""
    if spec.endswith(".py") or os.path.sep in spec or "/" in spec:
        path = Path(spec).resolve()
        sys.path.insert(0, str(path.parent))
        ms = importlib.util.spec_from_file_location(name, path)
        mod = importlib.util.module_from_spec(ms)
        ms.loader.exec_module(mod)
        return mod
    return importlib.import_module(spec)


def load_design(spec, build="build"):
    return getattr(load_module(spec, "_readable_design"), build)()


def plan_view(plan):
    """A copy of the plan's names (the run changes PLAN and FLAG_SOURCES; the plan module itself stays as it is)."""
    ns = types.SimpleNamespace(**{k: getattr(plan, k) for k in PLAN_KEYS if hasattr(plan, k)})
    ns.PLAN = list(plan.PLAN)
    return ns


def root_items(pgs):
    items, x, y = [], 30.0, 40.0
    for k, pg in enumerate(pgs, start=2):
        items.append(PG.sheet_symbol(pg, x, y, 70.0, 18.0, k))
        x += 90.0
        if x > 330:
            x, y = 30.0, y + 35.0
    return items


def netlist_pins(path):
    """{(ref, pin): net name without the sheet path} from a KiCad netlist. Only the leading sheet path is removed
    ("/page/EN/UVLO" is the net EN/UVLO on sheet page; the engine draws one level of sheets)."""
    text = Path(path).read_text(encoding="utf-8")
    out = {}
    for block in re.split(r"\n\s*\(net\s*\n", text)[1:]:
        m = re.search(r'\(name "([^"]*)"\)', block)
        name = m.group(1)
        if name.startswith("/") and name.count("/") >= 2:
            name = name.split("/", 2)[2]
        for n in re.finditer(r'\(ref "([^"]+)"\)\s*\(pin "([^"]+)"\)', block):
            out[(n.group(1), n.group(2))] = name
    return out


def draw(d, plan, out, pages=None, title=None, log=print):
    """Draw design d by the plan into folder out. pages: page names to draw (None: all). Returns a result dict:
    pages, problems (the engine's drawing check), drawn (set of references), report ({page: [problems]})."""
    P = plan_view(plan)
    want = set(pages) if pages else None
    K.reset_power_refs()
    K.POWER_NETS.update(getattr(P, "POWER_NETS", ()))
    groups = bridge.groups(d, d.metadata["schematic_blocks"], getattr(P, "SPLIT", None), getattr(P, "HOME", None),
                           getattr(P, "UNIT_SPLIT", ()), bridge.Options(P))
    used = set()
    for name, _title, blocks in P.PLAN:
        if want and name not in want:
            continue
        for blk in blocks:
            if blk in ("|", "="):
                continue
            for s in blk[2].split(" + "):
                used.add(id(PG.by_group(groups, *s.split("/", 1))))
    P.PLAN = [p for p in P.PLAN if not want or p[0] in want]
    drawn = [g for g in groups if id(g) in used]
    left = [g for g in groups if id(g) not in used]
    if left and not want:
        log("groups on no page (%d): %s" % (len(left), "; ".join("%s/%s" % (g.topic, g.title) for g in left)))
    K.reset_power_refs()
    page_recs = {}
    for name, _title, blocks in P.PLAN:
        for blk in blocks:
            if blk in ("|", "="):
                continue
            for src in blk[2].split(" + "):
                page_recs.setdefault(name, []).extend(PG.by_group(drawn, *src.split("/", 1)).recs)
    own = list(getattr(P, "FLAG_SOURCES", []))
    P.FLAG_SOURCES = own + [f for f in bridge.flag_sources(page_recs) if f[1] not in {x[1] for x in own}]
    P.EXTRA_NET_PINS = {n.name: {(c.ref, str(c.pin)) for c in n.connections} for n in d.nets.values()}
    pgs, multi = PG.build(drawn, P)
    # nets that also reach parts on pages not drawn yet leave the page: off-page (global) labels
    refs = {r["ref"] for g in drawn for r in g.recs}
    for n in d.nets.values():
        if any(c.ref in refs for c in n.connections) and any(c.ref not in refs for c in n.connections) \
                and not K.is_power(n.name):
            multi.add(n.name)
    report = PG.finish_all(pgs, multi)
    bad = sum(len(v) for v in report.values())
    for name, probs in report.items():
        for p in probs:
            log("  %s: %s" % (name, p))
    out = Path(out)
    PG.write_project(out, pgs, root_items(pgs), title or d.name)
    log("wrote %s: %d pages + root, %d drawing problems (engine check)" % (out, len(pgs), bad))
    undrawn = set() if want else set(d.instances) - refs
    if undrawn:
        log("parts on no page (%d): %s" % (len(undrawn), ", ".join(sorted(undrawn))))
    return dict(pages=len(pgs), problems=bad, drawn=refs, undrawn=undrawn, report=report)


def check(d, out, drawn, cli=None, check_python=None, log=print):
    """Netlist, ERC and drawing checks of a drawn project (kicad-cli needed; the drawing check needs a Python with
    pymupdf: check_python, else env CHECK_PYTHON, else skipped). Returns a dict of the counts."""
    if cli is None:
        from bdgen.backends.kicad import find_cli
        cli = find_cli()
    out = Path(out)
    sch, net, pdf = (out / ("%s.%s" % (K.PROJECT, ext)) for ext in ("kicad_sch", "net", "pdf"))
    errors = []                       # a step that could not run: the check has not been made, so it fails
    for f in (net, pdf):
        f.unlink(missing_ok=True)     # never read a file left by an earlier run
    for what, f in (("netlist", net), ("pdf", pdf)):
        r = subprocess.run([str(cli), "sch", "export", what, "-o", str(f), str(sch)], capture_output=True, text=True)
        if r.returncode != 0 or not f.is_file() or f.stat().st_size == 0:
            errors.append("kicad-cli sch export %s failed (exit %s): %s" % (what, r.returncode,
                                                                           (r.stderr or r.stdout).strip()[-300:]))
    if not net.is_file():
        log("check failed: " + "; ".join(errors))
        return dict(parts=len(drawn), pins=0, wrong=0, extra=0, bad_extra=[], wrong_list=[], erc=None,
                    drawing=None, errors=errors)
    # netlist check: every drawn pin has its design net
    try:
        got = netlist_pins(net)
    except Exception as e:            # an unreadable netlist is a failed check, not an empty one
        got = {}
        errors.append("netlist not readable: %s" % e)
    exp = {}
    for n in d.nets.values():
        for c in n.connections:
            if c.ref in drawn:
                exp[(c.ref, str(c.pin))] = n.name
    wrong = [(k, exp[k], got.get(k)) for k in sorted(exp) if got.get(k) != exp[k]]
    extra = sorted(k for k in got if k[0] in drawn and k not in exp)
    # a pin the design leaves open is KiCad's "unconnected-(...)" net; any other net on it is a wire the design lacks
    bad_extra = [(k, got[k]) for k in extra if not got[k].startswith("unconnected-")]
    log("netlist: %d drawn parts, %d pins checked, %d wrong or missing, %d extra (%d joined to a net the design does "
        "not give them)" % (len(drawn), len(exp), len(wrong), len(extra), len(bad_extra)))
    for w in wrong[:30] + bad_extra[:30]:
        log("    %s" % (w,))
    erc = subprocess.run([str(cli), "sch", "erc", "--format", "json", "--severity-error", "-o",
                          str(out / "erc.json"), str(sch)], capture_output=True, text=True)
    log("ERC: " + erc.stdout.strip()[-200:])
    m = re.search(r"Found (\d+) violations", erc.stdout)
    if erc.returncode != 0 or not m:
        errors.append("kicad-cli sch erc gave no result (exit %s): %s" % (erc.returncode,
                                                                         (erc.stderr or erc.stdout).strip()[-300:]))
    res = dict(parts=len(drawn), pins=len(exp), wrong=len(wrong), extra=len(extra), bad_extra=bad_extra,
               wrong_list=wrong, erc=int(m.group(1)) if m else None, drawing=None, errors=errors)
    py = check_python or os.environ.get("CHECK_PYTHON")      # a Python with pymupdf (KiCad's has none)
    if py:
        chk = subprocess.run([py, "-I", str(HERE / "check_drawing.py"), str(sch), str(pdf), "--lib", K.LIB],
                             capture_output=True, text=True, cwd=str(HERE))
        log(chk.stdout[-1500:] + " " + chk.stderr[-800:])
        res["drawing_output"] = chk.stdout
        t = re.search(r"^\s*total((?:\s+\d+)+)\s*$", chk.stdout, re.M)
        if chk.returncode != 0 or not t:
            errors.append("drawing check failed (exit %s): %s" % (chk.returncode, chk.stderr.strip()[-300:]))
        else:
            res["drawing"] = sum(int(v) for v in t.group(1).split())
    else:
        log("drawing check skipped: set CHECK_PYTHON to a Python with pymupdf")
    return res


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(prog="python -m bdgen.readable", description=__doc__.split("\n\n")[0])
    ap.add_argument("--design", required=True, help="design generator: a .py file or a module name")
    ap.add_argument("--build", default="build", help="function of the design module that returns the Design")
    ap.add_argument("--plan", required=True, help="page plan: a .py file or a module name")
    ap.add_argument("--out", required=True, help="output folder (the KiCad project is written there)")
    ap.add_argument("--pages", help="comma-separated page names to draw (default: all)")
    ap.add_argument("--no-check", action="store_true", help="write the project only (no kicad-cli)")
    ap.add_argument("--cli", help="kicad-cli (default: env KICAD_CLI, then the standard locations)")
    ap.add_argument("--check-python", help="a Python with pymupdf for the drawing check (default: env CHECK_PYTHON)")
    ap.add_argument("--max-problems", type=int, default=0,
                    help="drawing problems the engine's own check may find before the run fails (default 0)")
    for k in ("project", "library", "library-file", "company", "drawn", "generator", "date", "rev", "title"):
        ap.add_argument("--" + k, help="overrides the plan's SETTINGS[%r]" % k.replace("-", "_"))
    a = ap.parse_args(argv)
    plan = load_module(a.plan, "_readable_plan")
    settings = dict(getattr(plan, "SETTINGS", {}))
    for k in ("project", "library", "library_file", "company", "drawn", "generator", "date", "rev", "title"):
        if getattr(a, k) is not None:
            settings[k] = getattr(a, k)
    configure(**settings)
    d = load_design(a.design, a.build)
    res = draw(d, plan, a.out, a.pages.split(",") if a.pages else None, settings.get("title"))
    fail = []
    if res["undrawn"]:
        fail.append("%d parts on no page" % len(res["undrawn"]))
    if res["problems"] > a.max_problems:
        fail.append("%d drawing problems (engine check; --max-problems %d)" % (res["problems"], a.max_problems))
    if a.no_check:
        print("RESULT: %s (no kicad-cli checks)" % ("FAIL: " + "; ".join(fail) if fail else "PASS"))
        return 1 if fail else 0
    chk = check(d, a.out, res["drawn"], a.cli, a.check_python)
    fail += chk["errors"]
    if chk["wrong"]:
        fail.append("%d pins wrong or missing" % chk["wrong"])
    if chk["bad_extra"]:
        fail.append("%d pins joined to a net the design does not give them" % len(chk["bad_extra"]))
    if chk["erc"]:
        fail.append("%d ERC errors" % chk["erc"])
    print("RESULT: %s" % ("FAIL: " + "; ".join(fail) if fail else "PASS"))
    return 1 if fail else 0


if __name__ == "__main__":
    sys.exit(main())
