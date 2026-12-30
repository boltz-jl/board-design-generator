"""Parts of a KiCad netlist (value, footprint, fields, do-not-populate mark), and their comparison with a board and its lists.

Used by tools/fab_ready.py (check "netlist") and tools/sync_netlist.py; plain Python, no pcbnew. Pads, nets and
footprints say nothing about what is fitted: a board can pass every layout gate with an old resistor value on it, or
with a do-not-populate part on the placement list.
"""
import csv
import os
import re

TOK = re.compile(r'\(|\)|"(?:[^"\\]|\\.)*"|[^\s()]+')


def tree(path):
    """The s-expression netlist as nested lists of strings."""
    top, stack = [], []
    cur = top
    for t in TOK.findall(open(path, encoding="utf-8").read()):
        if t == "(":
            new = []
            cur.append(new); stack.append(cur); cur = new
        elif t == ")":
            cur = stack.pop()
        else:
            cur.append(re.sub(r"\\(.)", r"\1", t[1:-1]) if t.startswith('"') else t)
    return top[0]


def find(node, key):
    return [c for c in node if isinstance(c, list) and c and c[0] == key]


def _text(node, key):
    c = find(node, key)
    return c[0][1] if c and len(c[0]) > 1 else ""


def parts(root):
    """{ref: {"value", "footprint", "fields": {name: text}, "dnp": bool}}

    KiCad writes the mark as a property without a value, board-design-generator's own netlist with the value "1".
    """
    out = {}
    for c in (c for s in find(root, "components") for c in find(s, "comp")):
        props = {_text(p, "name"): _text(p, "value") for p in find(c, "property")}
        fields = {**props, **{_text(f, "name"): next((x for x in f[1:] if isinstance(x, str)), "")
                              for s in find(c, "fields") for f in find(s, "field")}}
        out[_text(c, "ref")] = {"value": _text(c, "value"), "footprint": _text(c, "footprint"), "fields": fields,
                                "dnp": props.get("dnp", "0") not in ("0", "no", "false"),
                                "off_board": "exclude_from_board" in props}
    return out


def board_findings(comps, board, pn_field):
    """Differences between the netlist's parts and the board's {ref: {"value", "dnp", "pn"}}, one line each.

    What is fitted comes first; part numbers absent from the board are one line at the end, so they cannot bury it."""
    bad, other, absent = [], [], []
    for ref, c in comps.items():
        b = board.get(ref)
        if b is None:
            if not c["off_board"]:
                bad.append("%s: in the netlist, not on the board" % ref)
            continue
        if b["value"].strip() != c["value"].strip():
            bad.append("%s: value %s on the board, %s in the netlist" % (ref, b["value"] or "(none)", c["value"] or "(none)"))
        if b["dnp"] != c["dnp"]:
            bad.append("%s: do not populate %s" % (ref, "in the netlist, fitted on the board" if c["dnp"]
                                                   else "on the board, fitted in the netlist"))
        pn = c["fields"].get(pn_field, "").strip()
        if pn and not c["dnp"] and not b["pn"].strip():
            absent.append(ref)
        elif pn and not c["dnp"] and b["pn"].strip() != pn:
            other.append("%s: %s %s on the board, %s in the netlist" % (ref, pn_field, b["pn"].strip(), pn))
    if absent:
        other.append("%s (none) on the board, given in the netlist: %d part(s): %s" % (
            pn_field, len(absent), ", ".join(absent[:12]) + (", ..." if len(absent) > 12 else "")))
    return bad + other


def list_files(folder):
    """The BOM and placement lists tools/fab_outputs.py writes (bom-*.csv, cpl-*.csv) under folder."""
    return sorted(os.path.join(r, n) for r, _, ns in os.walk(folder) for n in ns
                  if re.match(r"(bom|cpl)\b.*\.csv$", n, re.I))


def list_findings(comps, path):
    """Do-not-populate parts on one BOM or placement list, and values on it that differ from the netlist."""
    bad, name = [], os.path.basename(path)
    for row in csv.DictReader(open(path, encoding="utf-8-sig", newline="")):
        refs = next((row[k] for k in ("Designator", "References", "Ref") if row.get(k)), "")
        val = next((row[k] for k in ("Value", "Val", "Description / Value") if row.get(k) is not None), None)
        for ref in re.split(r"[,\s]+", refs.strip()):
            c = comps.get(ref)
            if c is None:
                continue
            if c["dnp"]:
                bad.append("%s: %s is do not populate in the netlist" % (name, ref))
            elif val is not None and val.strip() != c["value"].strip():
                bad.append("%s: %s has value %s, %s in the netlist" % (name, ref, val, c["value"]))
    return bad
