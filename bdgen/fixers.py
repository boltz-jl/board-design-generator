"""Registered board fixers for the harness repair loop: what each fixes, how far it is trusted, what it may touch,
and the guard every one of them runs under. Standard library only (the tools themselves need KiCad's Python).

A fixer wraps one board-design-generator tool that edits a board (``tools/stitch_pads.py``, ``tools/rm_dangling.py`` ...). Every run
goes through :func:`run_fixer`, which never lets the tool near the design's board:

1. the board and its ``.kicad_pro`` / ``.kicad_dru`` are copied to ``before/`` in a work folder under ``.harness/``;
2. KiCad's DRC counts the copy (unconnected items, errors, warnings, and each violation type), once per board
   content: the counts are kept under ``.harness/drc-cache/`` by the hash of the board and its project files;
3. the tool writes ``after/``; if it changed the design's board anyway, the board is put back (``rolled-back``);
4. **scope**: the two files are compared item by item (``bdgen.pcb_diff``). Refused if a locked item was removed or
   changed, or if any change is of a kind the fixer may not make (a via fixer moving a footprint), or nothing changed;
   items without a uuid (boards from older writers) are matched by content, so KiCad's first save is no change;
   then, when tracks or vias changed, the **clean-up guard** (:mod:`bdgen.cleanup_guard`, no KiCad): refused if a
   net's copper falls into more pieces, locked copper moved, or a declared pair or length group got worse (opt
   ``layout_spec``: the layout requirements naming them);
5. **guard**: DRC counts the result. Refused if the unconnected count, the error count, the warning count or the
   count of any single violation type rose; also when either count is unknown (no kicad-cli);
6. ``auto``: the result replaces the board (the old one stays in ``before/``). ``propose``: the board is left alone
   and a proposal is written to ``.harness/proposals/<id>/`` (summary, patch, both boards) for ``approve <id>``.

Every outcome is one line of ``.harness/fixer_history.jsonl``: applied, refused, rolled-back, proposed, approved,
rejected, stale. :func:`promotion` reads those lines (from any number of designs) and says which fixers have earned
auto mode: PROMOTE_CLEAN clean outcomes (applied or approved) on PROMOTE_BOARDS distinct boards since the fixer's
last rollback or rejection. Promotion is a change to ``confidence`` here, by pull request with that output; a design
may only demote a fixer for itself (``.harness/fixers.toml``: ``[fixer.<name>] mode = "propose" | "off"``) or give
the tool extra arguments (``args = ["--cl", "0.2"]``, the fab's clearances).

The repair loop's threshold decides the mode: the adapter (``bdgen/harness_adapter.py``) offers a fixer at or above
it in ``auto`` mode and one below it in ``propose`` mode; both through the one ``[[fixer]]`` action ``bdgen-fix``.
"""
from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote, unquote

from . import cleanup_guard, pcb_diff

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "tools"
AUTO_THRESHOLD = 0.7            # the harness repair loop's default --min-confidence
PROMOTE_CLEAN = 5               # clean outcomes needed for auto mode ...
PROMOTE_BOARDS = 3              # ... on at least this many distinct boards, with no rollback or rejection since
HISTORY = "fixer_history.jsonl"
OUTCOMES = ("applied", "refused", "rolled-back", "proposed", "approved", "rejected", "stale")


class FixerError(Exception):
    """A usage or environment problem (exit 2)."""


# ---------------------------------------------------------------------------------------------- the registry

@dataclass
class Fixer:
    name: str
    violations: tuple            # harness violation ids it addresses (fnmatch globs)
    confidence: float            # >= the repair threshold: auto; below: propose
    scope: frozenset             # pcb_diff "kind:op" entries it may make
    tool: str                    # what it runs, for people
    why: str                     # what it fixes and why it is trusted this far
    step: object = None          # step(ctx) -> (ok, message): writes ctx.after from ctx.before
    opts_for: object = None      # opts_for(violation_id, raw finding, board) -> dict of opts, or None (not this one)
    params: tuple = ()           # opts it understands


@dataclass
class Context:
    design: Path
    board: Path                  # the design's board (never written by a step)
    before: Path                 # copy of the board, with its project files
    after: Path                  # where the step writes the result
    work: Path
    opts: dict
    py: str                      # KiCad's Python
    drc_before: Path | None      # KiCad DRC JSON of `before` (from the guard's first count)
    args: list = field(default_factory=list)   # extra tool arguments from the design's fixers.toml
    log: list = field(default_factory=list)


def _run(cmd, ctx, timeout=3600):
    env = dict(os.environ)
    r = subprocess.run([str(c) for c in cmd], capture_output=True, text=True, encoding="utf-8", errors="replace",
                       cwd=str(ctx.work), env=env, timeout=timeout)
    ctx.log.append({"cmd": [str(c) for c in cmd], "exit": r.returncode, "out": (r.stdout or "")[-4000:],
                    "err": (r.stderr or "")[-2000:]})
    return r


def _kicad_tool(script, *args):
    def step(ctx):
        vals = [a(ctx) if callable(a) else a for a in args]
        if any(v is None for v in vals):
            return False, f"{script} needs the board's DRC report (kicad-cli)"
        r = _run([ctx.py, "-X", "utf8", TOOLS / script, *vals, *ctx.args], ctx)
        if r.returncode or not ctx.after.is_file():
            return False, f"{script} exit {r.returncode}: {(r.stderr or r.stdout).strip()[-300:]}"
        return True, (r.stdout or "").strip()[-300:]
    return step


def _before(ctx):
    return ctx.before


def _after(ctx):
    return ctx.after


def _opt(name, default=None):
    return lambda ctx: str(ctx.opts.get(name, default))


def _step_fill(ctx):
    shutil.copyfile(ctx.before, ctx.after)
    sys.path.insert(0, str(ROOT))
    from bdgen.backends.kicad_pcb import fill_zones
    rep = fill_zones(str(ctx.after), fill_only=True)
    ctx.log.append({"fill_zones": {k: rep.get(k) for k in ("zones", "filled", "polygons", "skipped")}})
    return bool(rep.get("filled")), f"filled {rep.get('filled')} of {rep.get('zones')} zone(s)"


def _step_tidy(ctx):
    sh = shutil.which("bash")
    if not sh:
        return False, "bash not found: tools/tidy_pipeline.sh needs it"
    env = dict(os.environ, PY=ctx.py)
    r = subprocess.run([sh, str(TOOLS / "tidy_pipeline.sh"), str(ctx.before), str(ctx.work / "tidy")],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", env=env)
    ctx.log.append({"cmd": ["tidy_pipeline.sh"], "exit": r.returncode, "out": r.stdout[-4000:]})
    final = next((ln.split(" ", 1)[1].strip() for ln in r.stdout.splitlines() if ln.startswith("FINAL ")), None)
    if r.returncode or not final or not os.path.isfile(final):
        return False, f"the tidy pipeline did not finish (exit {r.returncode})"
    shutil.copyfile(final, ctx.after)
    return True, "tidy pipeline final board"


def _board_items(path):
    return pcb_diff.board_items(Path(path).read_text(encoding="utf-8"))


def _step_via_nudge(ctx):
    """The via of NET at X,Y to the nearest clear site within R (tools/via_site.py), its track ends with it
    (tools/board_edit.py movept)."""
    net, x, y = ctx.opts["net"], float(ctx.opts["x"]), float(ctx.opts["y"])
    via = next((i for i in _board_items(ctx.before).values() if i.kind == "via" and i.data.get("at")
                and abs(i.data["at"][0] - x) < 0.005 and abs(i.data["at"][1] - y) < 0.005
                and i.data.get("net", "").split("/")[-1] == net.split("/")[-1]), None)
    if via is None:
        return False, f"no via of {net} at {x:.3f},{y:.3f}"
    if via.locked:
        return False, f"the via of {net} at {x:.3f},{y:.3f} is locked"
    cmd = [ctx.py, "-X", "utf8", TOOLS / "via_site.py", ctx.before, net, f"{x},{y}",
           "--search", str(ctx.opts.get("radius", 0.5)), "--top", "1"]
    if via.data.get("size"):
        cmd += ["--d", str(via.data["size"])]
    if via.data.get("drill"):
        cmd += ["--drill", str(via.data["drill"])]
    r = _run(cmd + list(ctx.args), ctx)
    m = re.search(r"^clear\s+(-?[\d.]+),(-?[\d.]+)", r.stdout or "", re.M)
    if not m:
        return False, f"no clear site for the via of {net} within {ctx.opts.get('radius', 0.5)} mm"
    nx, ny = m.groups()
    r = _run([ctx.py, "-X", "utf8", TOOLS / "board_edit.py", ctx.before, ctx.after,
              f"movept:{net}:ALL:{x},{y}:{nx},{ny}"], ctx)
    if r.returncode or not ctx.after.is_file():
        return False, f"board_edit exit {r.returncode}"
    return True, f"via of {net} {x:.3f},{y:.3f} -> {nx},{ny}"


def _step_part_nudge(ctx):
    """An unlocked footprint to the nearest site where it fits (tools/fit_part.py), same side (board_edit place)."""
    ref = ctx.opts["ref"]
    fp = next((i for i in _board_items(ctx.before).values() if i.kind == "footprint" and i.data.get("ref") == ref),
              None)
    if fp is None or not fp.data.get("at"):
        return False, f"no footprint {ref}"
    if fp.locked:
        return False, f"footprint {ref} is locked"
    x, y = fp.data["at"]
    w = float(ctx.opts.get("window", 2.0))
    side = "B" if fp.data.get("layer", "").startswith("B.") else "F"
    rot = fp.data.get("rot", 0.0)
    r = _run([ctx.py, "-X", "utf8", TOOLS / "fit_part.py", ctx.before, "--ref", ref, "--side", side,
              "--win", f"{x - w},{y - w},{x + w},{y + w}", "--rot", f"{rot:g}", "--top", "1", *ctx.args], ctx)
    m = re.search(r"^(-?[\d.]+),(-?[\d.]+) rot (-?[\d.]+)", r.stdout or "", re.M)
    if not m:
        return False, f"no site for {ref} within {w} mm"
    nx, ny, nr = m.groups()
    r = _run([ctx.py, "-X", "utf8", TOOLS / "board_edit.py", ctx.before, ctx.after, f"place:{ref}:{nx},{ny}:{nr}"],
             ctx)
    if r.returncode or not ctx.after.is_file():
        return False, f"board_edit exit {r.returncode}"
    return True, f"{ref} {x:.3f},{y:.3f} -> {nx},{ny} rot {nr}"


# ---- what a finding gives each fixer (adapter side: raw KiCad DRC entries, route-metric counts, rule hints)

_NET = re.compile(r"\[([^\]]+)\]")


def _desc(item):
    return str(item.get("description", "")) if isinstance(item, dict) else str(item)


def _opts_stitch(vid, raw, board):
    pads = (raw or {}).get("plane_pads")
    return {"pads": pads} if pads else None


def _opts_dangling(vid, raw, board):
    nets = sorted({m.group(1).split("/")[-1] for i in (raw or {}).get("items", [])
                   for m in [_NET.search(_desc(i))] if m})
    return {"nets": ",".join(nets)} if nets else None


def _opts_via(vid, raw, board):
    for i in (raw or {}).get("items", []):
        d = _desc(i)
        pos = i.get("pos") if isinstance(i, dict) else None
        m = _NET.search(d)
        if d.startswith("Via") and m and isinstance(pos, dict) and "x" in pos and "y" in pos:
            return {"net": m.group(1), "x": round(float(pos["x"]), 4), "y": round(float(pos["y"]), 4)}
    return None


def _opts_part(vid, raw, board):
    refs = [m.group(1) for i in (raw or {}).get("items", []) for m in [re.match(r"Footprint (\S+)", _desc(i))] if m]
    return {"ref": refs[-1]} if refs else None       # the second part named: usually the one placed later


def _opts_board(vid, raw, board):
    return {}


ROUTE = ("route.jog", "route.odd-angle", "route.acute-corner", "route.right-angle-corner")
# Track fixers may change zone fills: a pour refilled round moved copper is a consequence, not an edit of its own
# (the outline and settings of a zone stay out of scope), and the guard's DRC refills both boards before it counts
# (BDG-O-014: tidy-routes was refused on the example for 250 changed fills).

REGISTRY = {f.name: f for f in [
    Fixer("stitch-pads", ("drc.unconnected", "route.plane-pad-via"), 0.8, frozenset({"via:add", "track:add"}),
          "tools/stitch_pads.py IN OUT REF.PAD,...",
          "an SMD pad on a plane net left open gets its via to the plane at a clear spot; adds copper only",
          _kicad_tool("stitch_pads.py", _before, _after, _opt("pads")), _opts_stitch, ("pads",)),
    Fixer("fill-zones", ("prov.board_planes",), 0.9, frozenset({"zone-fill:change"}),
          "bdgen.backends.kicad_pcb.fill_zones (KiCad's filler)",
          "a declared zone with no fill: KiCad's own filler, the fill spliced back; changes fills only",
          _step_fill, _opts_board),
    Fixer("tidy-routes", ROUTE, 0.75,
          frozenset({"track:add", "track:remove", "track:change", "via:change", "group:change",
                              "zone-fill:change"}),
          "tools/tidy_pipeline.sh (tidy_routes, redraw45, angle_fix, octi_reroute)",
          "route-style counts on unlocked copper; the pipeline's passes are each clearance-checked, every pass "
          "reverts the nets it opened or whose locked copper, pair or length budget it broke (bdgen/cleanup_guard.py), "
          "and the DRC guard catches the clearance breaks left",
          _step_tidy, _opts_board),
    Fixer("rm-dangling", ("drc.track_dangling", "drc.via_dangling"), 0.6,
          frozenset({"track:remove", "via:remove", "group:change",
                              "zone-fill:change"}),
          "tools/rm_dangling.py IN OUT DRC.json --nets NET",
          "dangling tracks and vias as KiCad's DRC reports them, on the finding's nets only, locked copper kept. "
          "Propose: on a partly routed board a fan-out via of a net not routed yet is reported dangling and is "
          "not debris (knowledge/routing_completion.md), and the unconnected count does not show its loss",
          _kicad_tool("rm_dangling.py", _before, _after, lambda c: c.drc_before, "--nets", _opt("nets", "*")),
          _opts_dangling, ("nets",)),
    Fixer("angle-fix", ("route.jog", "route.odd-angle", "route.right-angle-corner"), 0.6,
          frozenset({"track:add", "track:remove", "track:change", "via:change", "group:change",
                              "zone-fill:change"}),
          "tools/angle_fix.py IN OUT",
          "small moves of unlocked vias and joints to 0/45/90; one pass of the tidy pipeline, offered alone when "
          "the whole pipeline was refused",
          _kicad_tool("angle_fix.py", _before, _after), _opts_board),
    Fixer("redraw45", ROUTE, 0.5, frozenset({"track:add", "track:remove", "track:change", "group:change",
                              "zone-fill:change"}),
          "tools/redraw45.py IN OUT",
          "re-draws a window of a wrong chain at 0/45/90; may lengthen a net by up to --slack mm, so a person "
          "checks matched lengths",
          _kicad_tool("redraw45.py", _before, _after), _opts_board),
    Fixer("via-nudge", ("drc.clearance", "drc.hole_clearance", "drc.hole_to_hole", "drc.copper_edge_clearance"),
          0.4, frozenset({"via:change", "track:change"}),
          "tools/via_site.py --search, then tools/board_edit.py movept",
          "moves the unlocked via of a clearance finding to the nearest clear site within 0.5 mm, its track ends "
          "with it; the tracks then run at new angles, so a person looks",
          _step_via_nudge, _opts_via, ("net", "x", "y", "radius")),
    Fixer("part-nudge", ("drc.courtyards_overlap",), 0.4, frozenset({"footprint:change"}),
          "tools/fit_part.py, then tools/board_edit.py place",
          "moves an unlocked part of a courtyard overlap to the nearest site where it fits (same side and "
          "rotation, within 2 mm); on a routed board its tracks no longer reach it, so the guard refuses there",
          _step_part_nudge, _opts_part, ("ref", "window")),
]}


def fixers_for(vid):
    """Registered fixers addressing violation id ``vid``, most trusted first."""
    return sorted((f for f in REGISTRY.values() if any(fnmatch.fnmatchcase(vid, g) for g in f.violations)),
                  key=lambda f: -f.confidence)


# ------------------------------------------------------------------------------------- design settings, opts

def local_settings(design) -> dict:
    """``.harness/fixers.toml``: {name: {"mode": "propose"|"off", "args": [...]}}. A design may demote, not promote."""
    p = Path(design) / ".harness" / "fixers.toml"
    if not p.is_file():
        return {}
    try:
        cfg = tomllib.loads(p.read_text(encoding="utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
        raise FixerError(f"{p}: {e}") from None
    out = {}
    for name, t in (cfg.get("fixer") or {}).items():
        if name not in REGISTRY or not isinstance(t, dict):
            raise FixerError(f"{p}: [fixer.{name}] is not a registered fixer")
        mode = t.get("mode", "")
        if mode not in ("", "propose", "off"):
            raise FixerError(f"{p}: [fixer.{name}] mode must be \"propose\" or \"off\" (auto is earned: "
                             "bdgen/fixers.py promotion)")
        args = t.get("args", [])
        if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
            raise FixerError(f"{p}: [fixer.{name}] args must be a list of strings")
        out[name] = {"mode": mode, "args": args}
    return out


def encode_opts(opts: dict) -> str:
    """{k: v} -> 'k=v;k=v' (shell-safe on Windows and POSIX once quoted; '-' when empty)."""
    enc = lambda s: quote(str(s), safe="/,.+-_:*@").replace("~", "%7E").replace("%", "~")  # noqa: E731 (no %: cmd.exe)
    return ";".join(f"{k}={enc(v)}" for k, v in sorted(opts.items())) or "-"


def decode_opts(s: str) -> dict:
    if not s or s == "-":
        return {}
    out = {}
    for part in s.split(";"):
        k, sep, v = part.partition("=")
        if not sep:
            raise FixerError(f"--opts {s!r}: expected k=v;k=v")
        out[k] = unquote(v.replace("~", "%"))
    return out


# ------------------------------------------------------------------------------------------------- the guard

def find_cli(py=None):
    cli = os.environ.get("KICAD_CLI") or shutil.which("kicad-cli")
    if not cli and py:
        for name in ("kicad-cli", "kicad-cli.exe"):
            c = Path(py).parent / name
            if c.is_file():
                return str(c)
    return cli


def guard_cli(py=None):
    """The program for the guard's DRC: Kelvin when BDGEN_EDA=kelvin (bdgen/eda.py; a bad value or a missing Kelvin is
    an error, as in drc_gate), else kicad-cli as find_cli finds it."""
    from bdgen import eda
    if eda.choice() == "kelvin":
        return eda.check_cli("kelvin")[1]
    return find_cli(py)


def drc_counts(board, cli=None, out=None):
    """KiCad DRC of ``board`` (zones refilled in memory, never saved): {"unconnected", "errors", "warnings",
    "types": {type: n}, "json": path}, or None when kicad-cli is missing or fails."""
    cli = cli or guard_cli()
    if not cli:
        return None
    out = Path(out or Path(board).with_suffix(".drc.json"))
    subprocess.run([cli, "pcb", "drc", "--format", "json", "--severity-all", "--refill-zones", "-o", str(out),
                    str(board)], capture_output=True, text=True)
    if not out.is_file():
        return None
    return counts_from_report(json.loads(out.read_text(encoding="utf-8")), out)


def counts_from_report(d, path=None):
    types: dict = {}
    errors = warnings = 0
    for v in d.get("violations", []):
        sev = v.get("severity", "error")
        if sev == "ignore":
            continue
        types[v.get("type", "?")] = types.get(v.get("type", "?"), 0) + 1
        errors += sev == "error"
        warnings += sev == "warning"
    return {"unconnected": len(d.get("unconnected_items", [])), "errors": errors, "warnings": warnings,
            "types": dict(sorted(types.items())), "json": str(path) if path else None}


def _cached_counts(design, cli):
    """drc_counts, kept under .harness/drc-cache/ by the hash of the board and its project files: every fixer run
    on an unchanged board counts its `before` copy once, not once per finding."""
    cache = hdir(design) / "drc-cache"
    from bdgen import eda
    tool = eda.label(cli) if cli else "none"          # counts from KiCad and Kelvin never share a cache entry

    def counts(p):
        p = Path(p)
        h = hashlib.sha256(tool.encode())
        for f in (p, p.with_suffix(".kicad_pro"), p.with_suffix(".kicad_dru")):
            h.update(f.read_bytes() if f.is_file() else b"-")
        key = h.hexdigest()[:24]
        js, cj = cache / f"{key}.drc.json", cache / f"{key}.counts.json"
        if js.is_file() and cj.is_file():
            return json.loads(cj.read_text(encoding="utf-8"))
        c = drc_counts(p, cli, p.with_suffix(".drc.json"))
        if c:
            cache.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(c["json"], js)
            c = {**c, "json": str(js), "tool": tool}
            cj.write_text(json.dumps(c), encoding="utf-8")
        return c
    return counts


def guard(cb, ca) -> list:
    """Reasons to refuse a result: any count that rose (or is unknown)."""
    if cb is None or ca is None:
        return ["DRC counts unknown (kicad-cli not found or failed): nothing is applied without them"]
    if cb.get("tool") != ca.get("tool"):
        return [f"before and after were counted by different programs ({cb.get('tool')} / {ca.get('tool')})"]
    why = [f"{k} rose from {cb[k]} to {ca[k]}" for k in ("unconnected", "errors", "warnings") if ca[k] > cb[k]]
    why += [f"DRC type {t} rose from {cb['types'].get(t, 0)} to {n}" for t, n in ca["types"].items()
            if n > cb["types"].get(t, 0)]
    return why


# ----------------------------------------------------------------------------------------- history, outcome

def sha256(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def hdir(design) -> Path:
    p = Path(design) / ".harness"
    p.mkdir(parents=True, exist_ok=True)
    return p


def record(design, **rec):
    rec = {"schema": "bdgen.fixer-history/1", "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
           "design": Path(design).resolve().name, **rec}
    with open(hdir(design) / HISTORY, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, sort_keys=True) + "\n")
    return rec


def read_history(*paths) -> list:
    out = []
    for p in paths:
        p = Path(p)
        if p.is_dir():
            p = p / ".harness" / HISTORY
        if not p.is_file():
            continue
        for line in p.read_text(encoding="utf-8").splitlines():
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
    return sorted(out, key=lambda r: r.get("at", ""))


def promotion(records, n_clean=PROMOTE_CLEAN, n_boards=PROMOTE_BOARDS) -> dict:
    """Per fixer: counts since its last rollback or rejection, and whether it has earned auto mode.

    Clean = applied or approved. A rollback (the tool wrote the design's board, or the copy-back did not verify) or
    a rejected proposal starts the count again. Refusals do not: the guard did its job, but they are shown."""
    out: dict = {}
    for r in records:
        f = r.get("fixer")
        if not f:
            continue
        s = out.setdefault(f, {"clean": 0, "boards": set(), "refused": 0, "proposed": 0, "reset_at": None,
                               "total": 0})
        s["total"] += 1
        o = r.get("outcome")
        if o in ("applied", "approved"):
            s["clean"] += 1
            s["boards"].add(f"{r.get('design', '')}:{r.get('board', '')}")
        elif o in ("rolled-back", "rejected"):
            s.update(clean=0, boards=set(), refused=0, reset_at=r.get("at"))
        elif o == "refused":
            s["refused"] += 1
        elif o == "proposed":
            s["proposed"] += 1
    for f, s in out.items():
        reg = REGISTRY.get(f)
        s["boards"] = len(s["boards"])
        s["confidence"] = reg.confidence if reg else None
        s["mode"] = ("auto" if reg and reg.confidence >= AUTO_THRESHOLD else "propose") if reg else "unregistered"
        s["eligible"] = s["clean"] >= n_clean and s["boards"] >= n_boards
        s["demote"] = s["mode"] == "auto" and s["reset_at"] is not None and not s["eligible"]
    return out


# ------------------------------------------------------------------------------------------------ the runner

def _rel(design, p):
    try:
        return Path(p).resolve().relative_to(Path(design).resolve()).as_posix()
    except ValueError:
        return str(p)


def _copy_board(src: Path, dst_dir: Path) -> Path:
    dst_dir.mkdir(parents=True, exist_ok=True)
    dst = dst_dir / src.name
    shutil.copyfile(src, dst)
    for ext in (".kicad_pro", ".kicad_dru"):
        side = src.with_suffix(ext)
        if side.is_file():
            shutil.copyfile(side, dst_dir / side.name)
    return dst


def _replace(src: Path, dst: Path):
    tmp = dst.with_name(dst.name + ".fixer-tmp")
    shutil.copyfile(src, tmp)
    os.replace(tmp, dst)


def _new_id(base: Path, name: str) -> str:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    i, rid = 1, f"{stamp}-{name}"
    while (base / rid).exists():
        i += 1
        rid = f"{stamp}-{name}-{i}"
    return rid


def _patch(before: Path, after: Path, out: Path, limit=400_000):
    git = shutil.which("git")
    if git:
        r = subprocess.run([git, "diff", "--no-index", "--no-color", "--", before.name, f"../after/{after.name}"],
                           cwd=str(before.parent), capture_output=True, text=True, encoding="utf-8",
                           errors="replace")
        if r.returncode in (0, 1):
            out.write_text(r.stdout, encoding="utf-8")
            return
    import difflib
    a = before.read_text(encoding="utf-8").splitlines(keepends=True)
    b = after.read_text(encoding="utf-8").splitlines(keepends=True)
    if len(a) + len(b) > limit:
        out.write_text("# boards too large for a text diff here: see summary.md for the item changes\n",
                       encoding="utf-8")
        return
    out.write_text("".join(difflib.unified_diff(a, b, f"before/{before.name}", f"after/{after.name}")),
                   encoding="utf-8")


def _summary(res) -> str:
    cb, ca = res.get("counts_before"), res.get("counts_after")
    lines = [f"# Fixer {res['fixer']}: {res['outcome']}", "",
             f"- Board: `{res['board']}`" + (f" (for `{res['violation']}`)" if res.get("violation") else ""),
             f"- Mode: {res['mode']}; confidence {res['confidence']}; scope {', '.join(sorted(res['scope']))}",
             f"- Options: {res['opts'] or 'none'}", f"- Result: {res['reason']}", ""]
    if cb or ca:
        lines += ["| DRC count | before | after |", "|---|---|---|"]
        for k in ("unconnected", "errors", "warnings"):
            lines.append(f"| {k} | {cb[k] if cb else '?'} | {ca[k] if ca else '?'} |")
        for t in sorted(set((cb or {}).get("types", {})) | set((ca or {}).get("types", {}))):
            lines.append(f"| {t} | {(cb or {}).get('types', {}).get(t, 0)} | {(ca or {}).get('types', {}).get(t, 0)} |")
        lines.append("")
    if res.get("problems"):
        lines += ["## Why it was refused", ""] + [f"- {p}" for p in res["problems"]] + [""]
    ch = res.get("changes") or []
    lines += [f"## Item changes ({len(ch)})", ""]
    lines += [f"- {c['op']} {c['kind']}: {c['desc']}" for c in ch[:60]] or ["- none"]
    if len(ch) > 60:
        lines.append(f"- ... {len(ch) - 60} more (patch.diff)")
    if res["outcome"] == "proposed":
        lines += ["", "## Decide", "",
                  f"- Apply: `python <bdgen>/tools/harness_fixers.py approve {res['id']} --design .`",
                  f"- Reject: `python <bdgen>/tools/harness_fixers.py reject {res['id']} --why \"...\" --design .`",
                  "- Open `after/` in KiCad to look first. The proposal is stale once the board changes."]
    return "\n".join(lines) + "\n"


def run_fixer(name, design, board, *, opts=None, mode="auto", py=None, violation="", counts=None,
              fixer=None) -> dict:
    """Run one fixer on ``board`` under the scope check and the guard. Returns the result dict (also recorded).

    ``counts(path) -> dict | None`` replaces KiCad's DRC (tests); ``fixer`` replaces the registry entry (tests)."""
    design = Path(design).resolve()
    fx = fixer or REGISTRY.get(name)
    if fx is None:
        raise FixerError(f"unknown fixer {name!r}; registered: {', '.join(REGISTRY)}")
    if mode not in ("auto", "propose"):
        raise FixerError(f"mode must be auto or propose, not {mode!r}")
    local = local_settings(design).get(fx.name, {})
    if local.get("mode") == "off":
        raise FixerError(f"fixer {fx.name} is off for this design (.harness/fixers.toml)")
    if local.get("mode") == "propose":
        mode = "propose"
    bpath = Path(board) if Path(board).is_absolute() else design / board
    if not bpath.is_file():
        raise FixerError(f"no board: {bpath}")
    opts = dict(opts or {})
    py = py or os.environ.get("KICAD_PY") or os.environ.get("HARNESS_VAR_KICAD_PY") or "python"
    cli = guard_cli(py)
    counts = counts or _cached_counts(design, cli)
    sha0 = sha256(bpath)
    if mode == "propose":                       # the same proposal on the same board: do not make it twice
        for d in proposals(design):
            if (d.get("fixer"), d.get("board"), d.get("opts"), d.get("before_sha")) == \
                    (fx.name, _rel(design, bpath), opts, sha0) and d.get("status") in ("pending", "rejected"):
                return {"id": d["id"], "fixer": fx.name, "board": d["board"], "mode": mode, "outcome": d["status"]
                        if d["status"] == "rejected" else "proposed", "exit": 1, "problems": [],
                        "reason": f"already {d['status']} as {d['id']} for this board"}
    base = hdir(design) / ("proposals" if mode == "propose" else "fixers")
    rid = _new_id(base, fx.name)
    work = base / rid
    before = _copy_board(bpath, work / "before")
    after_dir = work / "after"
    _copy_board(bpath, after_dir).unlink()          # project files only: the step writes the board
    after = after_dir / bpath.name
    res = {"id": rid, "fixer": fx.name, "board": _rel(design, bpath), "mode": mode, "confidence": fx.confidence,
           "scope": sorted(fx.scope), "opts": opts, "violation": violation, "before_sha": sha0, "problems": [],
           "changes": [], "counts_before": None, "counts_after": None}

    def finish(outcome, reason, code):
        res.update(outcome=outcome, reason=reason, exit=code)
        (work / "summary.md").write_text(_summary(res), encoding="utf-8")
        (work / "result.json").write_text(json.dumps({**res, "log": ctx.log}, indent=1, default=str),
                                          encoding="utf-8")
        record(design, id=rid, fixer=fx.name, board=res["board"], mode=mode, outcome=outcome, reason=reason,
               violation=violation, changes=pcb_diff.summarize(res["changes"]),
               counts_before={k: v for k, v in (res["counts_before"] or {}).items() if k != "json"} or None,
               counts_after={k: v for k, v in (res["counts_after"] or {}).items() if k != "json"} or None)
        return res

    ctx = Context(design, bpath, before, after, work, opts, py, None, list(local.get("args", [])))
    cb = counts(before)
    res["counts_before"] = cb
    if cb is None:
        return finish("refused", guard(None, None)[0], 1)
    ctx.drc_before = Path(cb["json"]) if cb.get("json") else None
    try:
        ok, msg = fx.step(ctx)
    except Exception as e:                         # a tool step that crashed: refuse, keep the board
        ok, msg = False, f"{type(e).__name__}: {e}"
    if sha256(bpath) != sha0:
        _replace(before, bpath)
        return finish("rolled-back", "the tool changed the design's board itself; it was put back from before/", 1)
    if not ok or not after.is_file():
        return finish("refused", f"the tool gave no result: {msg}", 1)
    try:
        changes = pcb_diff.diff_files(before, after)
    except (ValueError, UnicodeDecodeError) as e:
        return finish("refused", f"the result could not be read: {e}", 1)
    res["changes"] = changes
    res["problems"] = pcb_diff.locked_problems(changes) + pcb_diff.scope_problems(changes, fx.scope)
    if changes and not res["problems"] and any(c["kind"] in ("track", "via") for c in changes):
        # the clean-up guard (no KiCad): no net in more pieces, locked copper kept, pairs and length groups kept
        try:
            res["problems"] = [p.message for p in cleanup_guard.check_files(before, after, cleanup_guard.Options(
                routing=cleanup_guard.load_routing(opts.get("layout_spec", ""))))]
        except (ValueError, OSError) as e:
            res["problems"] = [f"the clean-up guard could not read the boards: {e}"]
    if not changes:
        return finish("refused", f"the tool changed nothing ({msg})", 1)
    if res["problems"]:
        return finish("refused", f"{len(res['problems'])} change(s) outside the scope, on locked items or "
                      "breaking a clean-up guard (bdgen/cleanup_guard.py)", 1)
    ca = counts(after)
    res["counts_after"] = ca
    why = guard(cb, ca)
    if why:
        res["problems"] = why
        return finish("refused", "; ".join(why), 1)
    if mode == "propose":
        res["after_sha"] = sha256(after)
        _patch(before, after, work / "patch.diff")
        (work / "proposal.json").write_text(json.dumps({
            "schema": "bdgen.fixer-proposal/1", "id": rid, "status": "pending", "fixer": fx.name,
            "board": res["board"], "violation": violation, "opts": opts, "before_sha": sha0,
            "after_sha": res["after_sha"], "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "changes": pcb_diff.summarize(changes), "message": msg}, indent=1), encoding="utf-8")
        return finish("proposed", f"guard passed ({msg}); waiting for approve {rid}", 1)
    _replace(after, bpath)
    if sha256(bpath) != sha256(after):
        _replace(before, bpath)
        return finish("rolled-back", "the copy-back did not verify; the board was put back", 1)
    return finish("applied", f"guard passed ({msg})", 0)


# --------------------------------------------------------------------------------------------- proposals

def proposals(design, status=None) -> list:
    base = Path(design) / ".harness" / "proposals"
    out = []
    for p in sorted(base.glob("*/proposal.json")) if base.is_dir() else []:
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except ValueError:
            continue
        if status is None or d.get("status") == status:
            out.append(d)
    return out


def _load_proposal(design, pid):
    p = Path(design) / ".harness" / "proposals" / pid / "proposal.json"
    if not p.is_file():
        raise FixerError(f"no proposal {pid!r} in {Path(design) / '.harness' / 'proposals'}")
    return p, json.loads(p.read_text(encoding="utf-8"))


def _close(design, p, d, status, outcome, reason, **extra):
    d.update(status=status, closed_at=time.strftime("%Y-%m-%dT%H:%M:%S"), **extra)
    p.write_text(json.dumps(d, indent=1), encoding="utf-8")
    record(design, id=d["id"], fixer=d["fixer"], board=d["board"], mode="propose", outcome=outcome, reason=reason,
           violation=d.get("violation", ""), **{k: v for k, v in extra.items() if k in ("by",)})
    return d


def approve(design, pid, by="") -> dict:
    """Apply a pending proposal if the board is still the one it was made from."""
    design = Path(design).resolve()
    p, d = _load_proposal(design, pid)
    if d.get("status") != "pending":
        raise FixerError(f"proposal {pid} is {d.get('status')}, not pending")
    board = design / d["board"]
    after = p.parent / "after" / Path(d["board"]).name
    if not board.is_file() or sha256(board) != d["before_sha"]:
        _close(design, p, d, "stale", "stale", "the board changed after the proposal: run repair again", by=by)
        raise FixerError(f"proposal {pid} is stale: {d['board']} changed since it was made; run repair again")
    if not after.is_file() or sha256(after) != d["after_sha"]:
        raise FixerError(f"proposal {pid}: its after board is missing or was edited; reject it and run repair again")
    _replace(after, board)
    if sha256(board) != d["after_sha"]:
        _replace(p.parent / "before" / Path(d["board"]).name, board)
        _close(design, p, d, "pending", "rolled-back", "the copy-back did not verify; the board was put back", by=by)
        raise FixerError(f"proposal {pid}: the copy-back did not verify; the board was put back")
    return _close(design, p, d, "approved", "approved", f"applied by {by or 'unnamed'}", by=by)


def reject(design, pid, why="", by="") -> dict:
    design = Path(design).resolve()
    p, d = _load_proposal(design, pid)
    if d.get("status") != "pending":
        raise FixerError(f"proposal {pid} is {d.get('status')}, not pending")
    return _close(design, p, d, "rejected", "rejected", why or "rejected", by=by, why=why)


def blocker_section(design) -> list:
    """Markdown lines for the pending proposals (the repair blocker's hand-over)."""
    pend = proposals(design, "pending")
    if not pend:
        return []
    lines = ["", f"## Fixer proposals waiting for a decision ({len(pend)})", ""]
    for d in pend:
        ch = ", ".join(f"{k} {v}" for k, v in d.get("changes", {}).items())
        lines.append(f"- `{d['id']}`: {d['fixer']} on `{d['board']}` for `{d.get('violation') or '?'}` ({ch}); "
                     f".harness/proposals/{d['id']}/summary.md")
    lines += ["", "Approve with `python <bdgen>/tools/harness_fixers.py approve <id> --design .` (or `reject <id> "
              "--why ...`); `bdgen_harness.py fixers approve <id>` does the same."]
    return lines


def add_to_blocker(design):
    """Append the pending proposals to .harness/blocker.md and blocker.json, when the repair loop wrote them."""
    h = Path(design) / ".harness"
    md, js = h / "blocker.md", h / "blocker.json"
    sec = blocker_section(design)
    if not sec or not md.is_file():
        return False
    text = md.read_text(encoding="utf-8")
    if "## Fixer proposals waiting" not in text:
        md.write_text(text.rstrip("\n") + "\n" + "\n".join(sec) + "\n", encoding="utf-8")
    if js.is_file():
        try:
            d = json.loads(js.read_text(encoding="utf-8"))
            d["proposals"] = proposals(design, "pending")
            js.write_text(json.dumps(d, indent=1), encoding="utf-8")
        except ValueError:
            pass
    return True
