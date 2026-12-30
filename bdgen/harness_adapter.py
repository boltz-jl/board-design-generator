"""board-design-generator findings as harness violations (``harness.violation/1``), with ``fix`` entries.

The harness runtime (``harness/``, vendored byte-identical) reads the JSON a gate writes to ``{violations}`` and
passes it through the gate's ``adapter``. This module provides board-design-generator's adapters and registers them by name:

    adapter = "bdgen-rules"       board-design-generator rule engine: ``Report.to_dict()`` or a list of ``Violation.to_dict()``
    adapter = "bdgen-fab-ready"   tools/fab_ready.py ``--json``: [{"check", "status", "message", "items"}]
    adapter = "bdgen-drc"         KiCad DRC JSON (tools/drc_gate.py ``--json`` keeps kicad-cli's report)
    adapter = "bdgen-route-metrics"  tools/route_metrics.py ``--json``: {"board", "counts": {...}}

``tools/bdgen_harness.py`` registers them before it hands over to the harness CLI. Without it, name the function
directly: ``adapter = "bdgen.harness_adapter:rules"`` (needs ``bdgen`` importable from the design directory).

A fix is ``mechanical: true`` only where a registered board-design-generator fixer (``bdgen/fixers.py``) addresses the violation id.
Each such fix is the one ``[[fixer]]`` action ``bdgen-fix`` (``examples/stages.example.toml``) with params
``fixer``, ``board``, ``mode`` and ``opts``, and every run goes through the fixer's scope check and DRC guard
(``tools/harness_fixers.py run``). A fixer at or above the repair threshold (``AUTO_THRESHOLD``, set from
``repair --min-confidence`` by ``tools/bdgen_harness.py``) is offered in ``auto`` mode with its own confidence; one
below it in ``propose`` mode, with confidence 1.0 (a proposal changes nothing but ``.harness/``) and the fixer's
own as ``fixer_confidence``: the repair loop then writes a proposal for a person or agent to approve. Every other
hint from the rule engine is passed on with ``mechanical: false`` and confidence 0. Standard library only; no KiCad
needed to import this module.
"""
from __future__ import annotations

import fnmatch
import re

from . import fixers

# board-design-generator rule-engine hint action -> (registered fixer, hint param that names the board it touches).
# Only actions a board-design-generator tool applies without judgement belong here.
MECHANICAL_RULE_FIXES = {
    # bdgen.backends.kicad_pcb.fill_zones: KiCad's own filler (fixer fill-zones)
    "fill_zones": ("fill-zones", "path"),
}
AUTO_THRESHOLD = None     # None: fixers.AUTO_THRESHOLD (the harness default --min-confidence)
DESIGN = None             # the design directory, for its .harness/fixers.toml (set by tools/bdgen_harness.py)


def fix_entries(fxs, vid, raw, board) -> list:
    """Harness fix entries for the fixers ``fxs`` on ``board``: auto ones first (most trusted first), then
    proposals. A fixer whose ``opts_for`` finds nothing it can act on in ``raw`` is left out."""
    if not board:
        return []
    try:
        local = fixers.local_settings(DESIGN) if DESIGN else {}
    except fixers.FixerError:
        local = {}
    thr = fixers.AUTO_THRESHOLD if AUTO_THRESHOLD is None else AUTO_THRESHOLD
    auto, prop = [], []
    for f in fxs:
        mode = local.get(f.name, {}).get("mode", "")
        opts = f.opts_for(vid, raw, board) if f.opts_for else {}
        if mode == "off" or opts is None:
            continue
        params = {"fixer": f.name, "board": board, "opts": fixers.encode_opts(opts)}
        base = {"action": "bdgen-fix", "touches": [board], "mechanical": True}
        if f.confidence >= thr and mode != "propose":
            auto.append({**base, "params": {**params, "mode": "auto"}, "confidence": f.confidence})
        else:
            prop.append({**base, "params": {**params, "mode": "propose"}, "confidence": 1.0,
                         "fixer_confidence": f.confidence})
    return auto + prop

# Plane and power nets: a router counts a plane under an SMD pad as joined, so an unconnected pad on one of these
# nets is closed by tools/stitch_pads.py (via to the plane), not by routing (knowledge/routing_practice.md).
PLANE_NETS = ("GND*", "AGND*", "PGND*", "+*", "VDD*", "VCC*", "*VTT*")

STYLE_COUNTS = ("jog", "odd angle", "acute corner", "right-angle corner")


def _items(payload):
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict) and isinstance(payload.get("violations"), list):
        return payload["violations"]
    return [payload] if isinstance(payload, dict) else []


def _location(d):
    loc = {}
    refs = d.get("refs") or []
    if refs:
        loc["ref"] = refs[0] if len(refs) == 1 else ",".join(map(str, refs))
    if d.get("nets"):
        loc["net"] = ",".join(map(str, d["nets"]))
    if d.get("pins"):
        loc["pin"] = ",".join(map(str, d["pins"]))
    path = (d.get("data") or {}).get("path") or (d.get("fix") or {}).get("path")
    if path:
        loc["file"] = str(path).replace("\\", "/")
    return loc


def rule_fix(hint) -> list:
    """One board-design-generator fix hint (``{"action": ..., **params}``) as a list of harness fix entries."""
    if not isinstance(hint, dict) or not hint:
        return []
    action = str(hint.get("action", "hint"))
    params = {k: v for k, v in hint.items() if k != "action"}
    if action in MECHANICAL_RULE_FIXES:
        name, key = MECHANICAL_RULE_FIXES[action]
        target = params.get(key)
        if target:
            target = str(target).replace("\\", "/")
            out = [{**e, "hint": action} for e in fix_entries([fixers.REGISTRY[name]], name, {}, target)]
            if out:
                return out
    return [{"action": action, "params": params, "confidence": 0.0, "touches": [], "mechanical": False}]


def rules(payload, ctx=None):
    """board-design-generator rule-engine output (``Report.to_dict()``, a list, or one violation) -> harness violation dicts."""
    for d in _items(payload):
        if not isinstance(d, dict):
            yield d
            continue
        if "rule" not in d:        # already a harness violation
            yield d
            continue
        v = {"id": d["rule"], "severity": d.get("severity", "error"), "message": d.get("message", ""),
             "location": _location(d), "fix": rule_fix(d.get("fix"))}
        board = v["location"].get("file", "")
        if (str(d["rule"]).startswith("route.") and board.endswith(".kicad_pcb")
                and not (d.get("data") or {}).get("locked") and not any(f.get("mechanical") for f in v["fix"])):
            # a routing practice finding (bdgen/route_rules.py) on unlocked copper: the registered fixers for its
            # id (tidy-routes for the style rules, stitch-pads for a plane pad), each under its scope check and guard
            raw = dict(d)
            if d.get("pins"):
                raw["plane_pads"] = ",".join(map(str, d["pins"]))
            v["fix"] = fix_entries(fixers.fixers_for(d["rule"]), d["rule"], raw, board) + v["fix"]
        if d.get("data"):
            v["data"] = d["data"]
        yield v


def fab_ready(payload, ctx=None):
    """tools/fab_ready.py --json: one violation per FAIL (error) and WARN (warning) check, ids ``fab.<check>``."""
    rows = payload.get("checks", []) if isinstance(payload, dict) else payload
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        board = str(r["board"]).replace("\\", "/") if r.get("board") else None
        st = str(r.get("status", "")).upper()
        if st not in ("FAIL", "WARN"):
            continue
        items = r.get("items") or []
        v = {"id": "fab." + str(r.get("check", "check")), "severity": "error" if st == "FAIL" else "warning",
             "message": r.get("message", "") + (": " + ", ".join(map(str, items[:12])) if items else ""),
             "location": {"file": board} if board else {}, "fix": []}
        if r.get("check") == "outputs" and board and r.get("outdir"):
            # Regenerating the package is deterministic (tools/fab_outputs.py writes only under OUTDIR), but harness
            # 0.1 matches `touches` file by file and the file names depend on the board, so the repair loop could not
            # check this fixer: passed on as non-mechanical until harness accepts a folder (OPEN BDG-O-009).
            out = str(r["outdir"]).replace("\\", "/")
            v["fix"] = [{"action": "fab-outputs", "params": {"board": board, "outdir": out},
                         "confidence": 0.95, "touches": [out + "/"], "mechanical": False}]
        yield v


def _drc_desc(item):
    return str(item.get("description", "")) if isinstance(item, dict) else str(item)


def _pad_on_plane(desc):
    """'Pad 2 [GND] of C17 on F.Cu' -> 'C17.2' when the net is a plane net, else None."""
    m = re.match(r"Pad (\S+) \[([^\]]+)\] of (\S+)", desc)
    if not m:
        return None
    pad, net, ref = m.groups()
    net = net.split("/")[-1]
    return f"{ref}.{pad}" if any(fnmatch.fnmatchcase(net, g) for g in PLANE_NETS) else None


def drc(payload, ctx=None):
    """KiCad DRC JSON -> ``drc.<type>`` violations and ``drc.unconnected`` items (errors and warnings).

    Schematic parity findings are errors here: KiCad files a wrong value or do-not-populate mark as a warning."""
    if not isinstance(payload, dict):
        return
    board = payload.get("source")
    board = str(board).replace("\\", "/") if board else None
    parity = [{**v, "severity": "error"} for v in payload.get("schematic_parity", [])
              if "missing net given by schematic (unconnected-" not in v.get("description", "")]   # open pins
    for v in payload.get("violations", []) + parity:
        items = v.get("items", [])
        vid = "drc." + str(v.get("type", "unknown"))
        yield {"id": vid, "severity": v.get("severity", "error"),
               "message": v.get("description", "") + (": " + "; ".join(_drc_desc(i) for i in items[:3]) if items else ""),
               "location": {"file": board} if board else {}, "fix": fix_entries(fixers.fixers_for(vid), vid, v, board)}
    for u in payload.get("unconnected_items", []):
        items = u.get("items", [])
        descs = [_drc_desc(i) for i in items]
        raw = dict(u)
        pads = [p for p in (_pad_on_plane(d) for d in descs) if p]
        if pads and not any(d.startswith(("Track", "Via")) for d in descs):
            # an SMD pad on a plane net left open: give it its via to the plane (fixer stitch-pads)
            raw["plane_pads"] = ",".join(sorted(set(pads)))
        fix = fix_entries(fixers.fixers_for("drc.unconnected"), "drc.unconnected", raw, board)
        yield {"id": "drc.unconnected", "severity": u.get("severity", "error"),
               "message": u.get("description", "unconnected items") + (": " + "; ".join(descs[:2]) if descs else ""),
               "location": {"file": board} if board else {}, "fix": fix}


def route_metrics(payload, ctx=None):
    """tools/route_metrics.py --json: a style count above 0 is an error with the tidy pipeline as its fix."""
    if not isinstance(payload, dict):
        return
    board = payload.get("board")
    counts = payload.get("counts", {})
    for k in STYLE_COUNTS:
        n = int(counts.get(k, 0))
        if not n:
            continue
        vid = "route." + k.replace(" ", "-")
        # tidy-routes (the whole pipeline) in auto mode; angle-fix and redraw45 alone as proposals
        fix = fix_entries(fixers.fixers_for(vid), vid, {}, board)
        yield {"id": vid, "severity": "error", "message": f"{n} {k}(s) on unlocked copper",
               "location": {"file": board} if board else {}, "fix": fix}


ADAPTERS = {"bdgen-rules": rules, "bdgen-fab-ready": fab_ready, "bdgen-drc": drc,
            "bdgen-route-metrics": route_metrics}


def register():
    """Register board-design-generator's adapters with the harness runtime (``import harness`` must work)."""
    import harness
    for name, fn in ADAPTERS.items():
        harness.register_adapter(name, fn)
