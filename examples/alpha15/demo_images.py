"""Regenerate the README's stage-progression images from the bundled example board.

    python examples/alpha15/demo_images.py [--out docs/images] [--work out/demo] [--seed 7] [--sheet 10] [--rounds 0] [--no-cleanup | --cleanup-only]

Four stages of one run, each drawn by kicad-cli from the files board-design-generator wrote, nothing retouched:

1. ``1_schematic.png``  one page of the generated schematic (KiCad ERC counted over every page);
2. ``2_placed.png``     the placement (``pipeline.run``, stop after stage 5), front courtyards, fab outlines and pads;
3. ``3_routed.png``     the route stage (``pipeline.route_stage``, with the agent's ``route`` settings), the signal
                        layers drawn together, with KiCad's DRC of the written board;
4. ``4_cleaned.png``    the ``tidy-routes`` fixer (tidy_routes only by default, see --rounds) under its guard
                        (``bdgen.fixers.run_fixer``: refused if any DRC count rises), then KiCad's DRC again,
                        drawn as the 3D top view.

The numbers each caption needs go to ``demo_stats.json`` beside the images; the README quotes them. The run is
deterministic for a given seed, netlist and KiCad version (the example's ``PLACEMENT_SEED`` by default).

Needs KiCad 10 (``KICAD_CLI``, and ``KICAD_PYTHON`` for the clean-up: KiCad's Python with shapely on
``BDGEN_PYLIB``, see tools/_boardgeo.py), numpy, PyMuPDF and Pillow. Placement and routing take 10-20 minutes and the
clean-up a few more; a few GB of memory. Run one at a time.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
for _p in (ROOT, HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

WIDTH_PX = 900          # each image; four in a 2x2 grid read well at this size on GitHub
MAX_BYTES = 300_000


def _cli():
    from bdgen.backends.kicad import find_cli
    return find_cli()


def _run(cmd, timeout=1800):
    p = subprocess.run([str(c) for c in cmd], capture_output=True, text=True, timeout=timeout)
    if p.returncode not in (0, 5):       # kicad-cli exits 5 when a check found violations
        raise RuntimeError("failed: %s\n%s" % (" ".join(map(str, cmd)), (p.stderr or p.stdout)[-800:]))
    return p


def _save_png(img, path):
    """Write ``img`` (PIL) at WIDTH_PX wide as a palette PNG, fewer colours until it is under MAX_BYTES."""
    from PIL import Image
    img = img.convert("RGB")
    if img.width != WIDTH_PX:
        img = img.resize((WIDTH_PX, round(img.height * WIDTH_PX / img.width)), Image.LANCZOS)
    for colours in (128, 64, 32, 16):
        img.quantize(colours, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE).save(
            path, optimize=True)
        if os.path.getsize(path) <= MAX_BYTES:
            break
    return os.path.getsize(path)


def _pdf_page_png(pdf, path, page_no=0, crop_to_drawing=True, bg=(255, 255, 255)):
    import pymupdf as fitz
    from PIL import Image
    doc = fitz.open(pdf)
    page = doc[page_no]
    clip = page.rect
    if crop_to_drawing:
        area = page.rect.width * page.rect.height        # leave out the page's own background fill
        boxes = [d["rect"] for d in page.get_drawings() if d["rect"].width * d["rect"].height < 0.9 * area]
        if boxes:
            clip = fitz.Rect(min(r.x0 for r in boxes), min(r.y0 for r in boxes), max(r.x1 for r in boxes),
                             max(r.y1 for r in boxes)) + (-6, -6, 6, 6)
    z = 2 * WIDTH_PX / clip.width
    pix = page.get_pixmap(matrix=fitz.Matrix(z, z), clip=clip, alpha=False)
    img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    doc.close()
    return _save_png(img, path)


def _board_pdf(board, layers, pdf, bg="#101820"):
    _run([_cli(), "pcb", "export", "pdf", "--mode-single", "--layers", ",".join(layers), "--bg-color", bg,
          "--exclude-refdes", "--exclude-value", "--output", pdf, board])


def _drc(board):
    """KiCad DRC at every severity, zones refilled in memory: errors, warnings, unconnected, types."""
    from bdgen.fixers import drc_counts
    c = drc_counts(board, _cli())
    if c is None:
        raise RuntimeError("kicad-cli DRC failed on " + board)
    return {k: c[k] for k in ("errors", "warnings", "unconnected", "types")}


def _erc(sch):
    from bdgen.backends import kicad
    res = kicad.erc(sch)
    data = json.load(open(res["report"], encoding="utf-8"))
    errors = warnings = 0
    for sheet in data.get("sheets", []):
        for v in sheet.get("violations", []):
            errors += v.get("severity") == "error"
            warnings += v.get("severity") == "warning"
    return {"errors": errors, "warnings": warnings, "sheets": len(data.get("sheets", []))}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", default=os.path.join(ROOT, "docs", "images"))
    ap.add_argument("--work", default=os.path.join(ROOT, "out", "demo"))
    ap.add_argument("--seed", type=int, default=None, help="placement seed (default: the example's PLACEMENT_SEED)")
    ap.add_argument("--sheet", type=int, default=10, help="schematic page to draw (1 is the contents page)")
    ap.add_argument("--rounds", type=int, default=0,
                    help="rounds of redraw45, angle_fix and octi_reroute after tidy_routes in the clean-up (the "
                         "fixer's own default is 3). 0, the default, runs tidy_routes only: on this board one "
                         "angle_fix pass took 22 minutes and one octi_reroute pass did not finish in 50")
    ap.add_argument("--no-cleanup", action="store_true", help="stop after the route stage")
    ap.add_argument("--cleanup-only", action="store_true",
                    help="run stage 4 again on the routed board an earlier run left in --work")
    a = ap.parse_args(argv)
    if a.cleanup_only:
        work = os.path.abspath(a.work)
        routed = os.path.join(work, "routed", "routed.kicad_pcb")
        with open(os.path.join(a.out, "demo_stats.json"), encoding="utf-8") as fh:
            stats = json.load(fh)
        stats.pop("cleaned", None)
        stats.pop("total_seconds", None)
        return _cleanup(a, routed, stats, work)

    from example_board import (ESCAPE, PLACEMENT_SEED, build, example_constraints, example_layout_board,
                               example_mechanical, example_stackup, impedance_plan)
    from bdgen import agent
    from bdgen.backends import kicad, kicad_pcb as KP
    from bdgen.layout import pipeline
    from bdgen.rules import RuleSet, standard_ruleset

    seed = PLACEMENT_SEED if a.seed is None else a.seed
    os.makedirs(a.out, exist_ok=True)
    work = os.path.abspath(a.work)
    if os.path.isdir(work):
        shutil.rmtree(work)
    os.makedirs(work)
    stats = {"design": "example_board (FCVG784)", "seed": seed,
             "kicad": kicad.version(), "generated": time.strftime("%Y-%m-%d")}
    t0 = time.time()

    # 1. schematic ------------------------------------------------------------------------------------------
    design = build(package="FCVG784")[0]
    sdir = os.path.join(work, "sch")
    sch = kicad.write_schematic(design, os.path.join(sdir, design.name + ".kicad_sch"))
    kicad.write_bdgen_symbol_lib(design, os.path.join(sdir, "bdgen.kicad_sym"))
    kicad.write_lib_tables(sdir)
    pdf = os.path.join(work, "sch.pdf")
    _run([_cli(), "sch", "export", "pdf", "--exclude-drawing-sheet", "--pages", str(a.sheet), "--output", pdf, sch])
    size1 = _pdf_page_png(pdf, os.path.join(a.out, "1_schematic.png"))
    rules = standard_ruleset().run(design, {})
    stats["schematic"] = {"parts": len(design.instances), "nets": len(design.nets),
                          "rule_errors": sum(1 for v in rules.violations if v.severity.value == "error"),
                          "erc": _erc(sch), "page": a.sheet, "png_bytes": size1}
    print("schematic", stats["schematic"], flush=True)

    # 2. placement ------------------------------------------------------------------------------------------
    cons = example_constraints()
    layout, ctx, _g, _p = pipeline.run(design, board=example_layout_board(), seed=seed, constraints=cons,
                                       mechanical=example_mechanical(), stop_after="constraints")
    lrules = RuleSet([r for r in standard_ruleset().rules if r.id.startswith("layout.")])
    lrep = lrules.run(design, {"layout": layout, "layout_ctx": ctx, "constraints": cons})
    s = pipeline.summary(layout)
    stats["placed"] = {"parts": s["placed"], "board_mm": s["board_mm"], "hpwl_mm": s["hpwl_mm"],
                       "overlap_mm2": s["overlap_mm2"], "outside_mm2": s["outside_mm2"],
                       "layout_rule_errors": sum(1 for v in lrep.violations if v.severity.value == "error"),
                       "layout_rule_errors_by_rule": {k: sum(1 for v in vs if v.severity.value == "error")
                                                      for k, vs in sorted(lrep.by_rule().items())},
                       "seconds": s["seconds"]}
    stack = example_stackup()
    rows = impedance_plan(stack)
    outline = (float(layout.board.width_mm), float(layout.board.height_mm))
    placement = pipeline.to_placement(layout)

    def emit(name, routes):
        base = os.path.join(work, name, name)
        os.makedirs(os.path.dirname(base), exist_ok=True)
        KP.write_project(design, stack, base + ".kicad_pro", rows, ESCAPE)
        shutil.copy(os.path.join(ROOT, ESCAPE["dru"]), base + ".kicad_dru")
        rep = KP.write_pcb(design, stack, base + ".kicad_pcb", placement=placement, routes=routes,
                           outline_mm=outline)
        return rep["path"]

    placed = emit("placed", None)
    _board_pdf(placed, ["F.Cu", "F.Courtyard", "F.Fab", "Edge.Cuts"], os.path.join(work, "placed.pdf"))
    stats["placed"]["png_bytes"] = _pdf_page_png(os.path.join(work, "placed.pdf"),
                                                 os.path.join(a.out, "2_placed.png"))
    print("placed", stats["placed"], flush=True)

    # 3. route stage ----------------------------------------------------------------------------------------
    t = time.time()
    rkw = agent.route_options(design, stack, rows, ESCAPE)
    rs = pipeline.route_stage(ctx, layout, stack, constraints=cons, **rkw)
    res = layout.routes
    routed = emit("routed", res)
    signal = [name for _o, name, kind, _u in KP.copper_layers(stack) if kind == "signal"]
    _board_pdf(routed, signal + ["Edge.Cuts"], os.path.join(work, "routed.pdf"))
    stats["routed"] = {"completion": rs["completion"], "routed_nets": rs["routed"],
                       "unrouted_nets": len(rs["unrouted"]), "pairs_declared": rs["pairs_declared"],
                       "pairs_routed": rs["pairs_routed"], "pairs_coupled": rs["pairs_coupled"],
                       "max_skew_mm": rs["max_skew_mm"], "segments": len(res.segments), "vias": len(res.vias),
                       "gate_remaining": rs.get("gate", {}).get("remaining"), "layers_drawn": signal,
                       "seconds": round(time.time() - t, 1), "drc": _drc(routed)}
    stats["routed"]["png_bytes"] = _pdf_page_png(os.path.join(work, "routed.pdf"),
                                                 os.path.join(a.out, "3_routed.png"))
    print("routed", {k: v for k, v in stats["routed"].items() if k != "drc"}, flush=True)
    print("routed drc", stats["routed"]["drc"], flush=True)

    stats["stages_1_3_seconds"] = round(time.time() - t0, 1)
    return _cleanup(a, routed, stats, work)


def _kicad_resave(board, py):
    """Load and save ``board`` with KiCad's Python, changing nothing.

    bdgen's emitter writes tracks and vias without a uuid, and KiCad gives them random ones on its first save
    (and writes rotations and zones in its own form). The fixer guard compares items by uuid, so on a board
    KiCad has never saved every tool run looks like thousands of out-of-scope changes and is refused. One plain
    save first, as opening and saving it in KiCad would, makes the before/after comparison item by item."""
    code = ("import sys, pcbnew; b = pcbnew.LoadBoard(sys.argv[1]); pcbnew.SaveBoard(sys.argv[1], b)")
    _run([py, "-X", "utf8", "-c", code, board])


def _pipeline_lines(design_dir, res):
    """The tidy pipeline's per-step lines (opens, errors, route metrics) from the fixer's result log."""
    from bdgen import fixers
    path = os.path.join(str(fixers.hdir(design_dir)), "fixers", res["id"], "result.json")
    try:
        log = json.load(open(path, encoding="utf-8"))["log"]
    except (KeyError, OSError, ValueError):
        return []
    return [" ".join(ln.split()) for entry in log for ln in str(entry.get("out", "")).splitlines()
            if ln[:1].isdigit()]


def _cleanup(a, routed, stats, work):
    t0 = time.time()
    final = routed
    if not a.no_cleanup:
        from bdgen import fixers
        py = os.environ.get("KICAD_PYTHON") or os.environ.get("KICAD_PY")
        if not py:
            raise RuntimeError("the clean-up needs KiCad's Python: set KICAD_PYTHON")
        _kicad_resave(routed, py)
        os.environ["ROUNDS"] = str(a.rounds)        # read by tools/tidy_pipeline.sh
        r = fixers.run_fixer("tidy-routes", os.path.dirname(routed), routed, mode="auto", py=py)
        strip = lambda c: {k: v for k, v in (c or {}).items() if k != "json"}
        stats["cleaned"] = {"fixer": "tidy-routes", "rounds": a.rounds, "outcome": r["outcome"],
                            "reason": r["reason"][:300], "changes": len(r.get("changes") or ()),
                            "drc_before": strip(r.get("counts_before")), "drc_after_fixer": strip(r.get("counts_after")),
                            "pipeline": _pipeline_lines(os.path.dirname(routed), r)}
        stats["cleaned"]["drc"] = _drc(final)
        print("cleaned", stats["cleaned"], flush=True)
    png4 = os.path.join(work, "render_top.png")
    _run([_cli(), "pcb", "render", "--side", "top", "--width", "1800", "--height", "1800", "--quality", "basic",
          "--background", "opaque", "--output", png4, final])
    from PIL import Image
    stats.setdefault("cleaned", {})["png_bytes"] = _save_png(Image.open(png4),
                                                            os.path.join(a.out, "4_cleaned.png"))
    stats["cleanup_seconds"] = round(time.time() - t0, 1)
    with open(os.path.join(a.out, "demo_stats.json"), "w", encoding="utf-8") as fh:
        json.dump(stats, fh, indent=1, sort_keys=True)
        fh.write("\n")
    print(json.dumps(stats, indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
