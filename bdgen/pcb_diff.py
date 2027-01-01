"""What changed between two ``.kicad_pcb`` files, item by item, and whether a change stayed inside its scope.

Plain Python (no KiCad): the board is read as S-expressions. Items are the top-level ``footprint``, ``segment``,
``arc``, ``via``, ``zone``, ``gr_*`` and ``group`` nodes, keyed by their ``uuid`` (``tstamp`` in older files). Each
item gets a signature: its subtree without its uuid, numbers rounded to 0.1 um and net codes replaced by net names,
so a re-save that renumbers nets, names them as KiCad 10 does (``(net "GND")``), rewrites ``1.0`` as ``1`` or gives
a uuid-less item its first uuid is not a change. A zone's fill (``filled_polygon``, ``fill_segments``)
is kept apart: a refill is a ``zone-fill`` change, an edited outline is a ``zone`` change.

    items = board_items(text)                    # {key: Item}
    changes = diff_items(items_before, items_after)
    problems = locked_problems(changes) + scope_problems(changes, {"via:add", "track:add"})

Locked means ``locked`` as a bare word in the item's head (KiCad 6/7) or ``(locked yes)`` (KiCad 8 and later).
A locked item may not be removed or changed by any fixer; the refill of a locked zone is a ``zone-fill`` change and
is allowed where the scope allows ``zone-fill`` (its outline and settings are not touched).

Kinds: ``footprint``, ``track`` (segment and arc), ``via``, ``zone``, ``zone-fill``, ``graphic`` (``gr_*``, the board
outline included), ``group``. Scope entries are ``kind:op`` with op ``add``, ``remove``, ``change`` or ``*``.
"""
from __future__ import annotations

import collections
import hashlib
import re
from dataclasses import dataclass, field

_TOKEN = re.compile(r'\(|\)|"(?:[^"\\]|\\.)*"|[^\s()"]+')
_NUM = re.compile(r"^-?\d+(\.\d+)?([eE][-+]?\d+)?$")
KINDS = {"footprint": "footprint", "segment": "track", "arc": "track", "via": "via", "zone": "zone",
         "group": "group"}
FILL_NODES = {"filled_polygon", "fill_segments", "filled_areas_thickness"}


class Atom(str):
    """A bare word (not a quoted string)."""


def parse(text: str):
    """S-expression text -> nested lists of ``Atom`` (bare words) and ``str`` (quoted strings, unescaped)."""
    stack, cur = [], []
    for m in _TOKEN.finditer(text):
        t = m.group(0)
        if t == "(":
            stack.append(cur)
            cur = []
        elif t == ")":
            if not stack:
                raise ValueError("unbalanced ')' in board file")
            done, cur = cur, stack.pop()
            cur.append(done)
        elif t[0] == '"':
            cur.append(re.sub(r"\\(.)", r"\1", t[1:-1]))
        else:
            cur.append(Atom(t))
    if stack:
        raise ValueError("unbalanced '(' in board file")
    return cur[0] if len(cur) == 1 and isinstance(cur[0], list) else cur


def _head(node):
    return node[0] if isinstance(node, list) and node and isinstance(node[0], str) else None


def _child(node, name):
    return next((c for c in node[1:] if _head(c) == name), None)


def _children(node, name):
    return [c for c in node[1:] if _head(c) == name]


def is_locked(node) -> bool:
    if any(isinstance(c, Atom) and c == "locked" for c in node[1:]):
        return True
    lk = _child(node, "locked")
    return bool(lk) and len(lk) > 1 and str(lk[1]).lower() in ("yes", "true")


def _norm(node, nets):
    if isinstance(node, list):
        h = _head(node)
        if h == "net" and len(node) >= 2 and isinstance(node[1], Atom) and _NUM.match(node[1]):
            return ["net", str(node[2]) if len(node) >= 3 else nets.get(str(node[1]), str(node[1]))]
        if h == "net" and len(node) == 2 and not isinstance(node[1], Atom):     # KiCad 10: (net "NAME")
            return ["net", str(node[1])]
        # the uuid is the key, not content: an item written without one (and given one by KiCad's first save) has
        # the same signature
        return [_norm(c, nets) for c in node if _head(c) not in ("uuid", "tstamp")]
    if isinstance(node, Atom) and _NUM.match(node):
        return f"{float(node):.4f}"
    return ("A:" if isinstance(node, Atom) else "S:") + str(node)


def _sig(node, nets) -> str:
    return hashlib.sha1(repr(_norm(node, nets)).encode()).hexdigest()


def _xy(node, name):
    c = _child(node, name)
    try:
        return (float(c[1]), float(c[2])) if c else None
    except (IndexError, ValueError):
        return None


def _netname(node, nets):
    c = _child(node, "net")
    if not c or len(c) < 2:
        return ""
    if len(c) >= 3:
        return str(c[2])
    return nets.get(str(c[1]), str(c[1]))


def _ref(fp):
    for p in _children(fp, "property"):
        if len(p) > 2 and p[1] == "Reference":
            return str(p[2])
    for t in _children(fp, "fp_text"):
        if len(t) > 2 and t[1] == "reference":
            return str(t[2])
    return "?"


@dataclass
class Item:
    kind: str
    key: str
    locked: bool
    sig: str
    desc: str
    fill: str = ""                       # zones: signature of the fill
    data: dict = field(default_factory=dict)


def _describe(kind, node, nets):
    if kind == "footprint":
        at = _child(node, "at") or []
        lay = _child(node, "layer")
        return f"footprint {_ref(node)} at {' '.join(map(str, at[1:]))} on {lay[1] if lay else '?'}", \
            {"ref": _ref(node), "at": [float(x) for x in at[1:3]] if len(at) >= 3 else None,
             "rot": float(at[3]) if len(at) >= 4 else 0.0, "layer": str(lay[1]) if lay else ""}
    net = _netname(node, nets)
    if kind == "track":
        lay = _child(node, "layer")
        s, e = _xy(node, "start"), _xy(node, "end")
        return f"{node[0]} [{net}] on {lay[1] if lay else '?'} {s} -> {e}", {"net": net, "start": s, "end": e}
    if kind == "via":
        at, size, drill = _xy(node, "at"), _child(node, "size"), _child(node, "drill")
        return f"via [{net}] at {at}", {"net": net, "at": at, "size": float(size[1]) if size else None,
                                        "drill": float(drill[1]) if drill else None}
    if kind == "zone":
        lay = _child(node, "layer") or _child(node, "layers")
        keep = " keep-out" if _child(node, "keepout") else ""
        return f"zone{keep} [{net}] on {' '.join(map(str, lay[1:])) if lay else '?'}", {"net": net}
    return str(node[0]), {}


def board_items(text: str) -> dict:
    """{key: Item} for every item of the board file text."""
    root = parse(text)
    if _head(root) != "kicad_pcb":
        raise ValueError("not a kicad_pcb file")
    nets = {str(n[1]): str(n[2]) for n in _children(root, "net") if len(n) >= 3}
    out, seen = {}, {}
    for node in root[1:]:
        h = _head(node)
        if h is None:
            continue
        kind = KINDS.get(h) or ("graphic" if h.startswith("gr_") else None)
        if kind is None:
            continue
        uid = _child(node, "uuid") or _child(node, "tstamp")
        if kind == "zone":
            body = [c for c in node if _head(c) not in FILL_NODES]
            fill = _sig([c for c in node if _head(c) in FILL_NODES], nets)
        else:
            body, fill = node, ""
        sig = _sig(body, nets)
        key = f"{kind}:{uid[1]}" if uid and len(uid) > 1 else f"{kind}:#{sig[:16]}"
        if key in out:                       # duplicate key (copied items, no uuid): number them
            seen[key] = seen.get(key, 1) + 1
            key = f"{key}~{seen[key]}"
        desc, data = _describe(kind, node, nets)
        out[key] = Item(kind, key, is_locked(node), sig, desc, fill, data)
    return out


def diff_items(before: dict, after: dict) -> list:
    """[{op, kind, key, locked, desc}] for items added, removed or changed (zone fills apart).

    An item removed and an item added with the same content (the signature leaves the uuid out) are one item that
    only changed its key: a board whose writer gave tracks and vias no uuid gets random ones on KiCad's first save,
    and that is no change (BDG-O-014)."""
    removed = collections.defaultdict(list)
    for k in sorted(set(before) - set(after)):
        removed[(before[k].kind, before[k].sig)].append(k)
    rekey = {}                                      # after key -> before key
    for k in sorted(set(after) - set(before)):
        ks = removed.get((after[k].kind, after[k].sig))
        if ks:
            rekey[k] = ks.pop(0)
    gone = set(rekey.values())
    out = []
    for k in sorted(set(before) | set(after)):
        if k in gone:
            continue
        a, b = before.get(rekey.get(k, k)), after.get(k)
        if a is None:
            out.append({"op": "add", "kind": b.kind, "key": k, "locked": b.locked, "desc": b.desc})
        elif b is None:
            out.append({"op": "remove", "kind": a.kind, "key": k, "locked": a.locked, "desc": a.desc})
        else:
            if a.sig != b.sig:
                out.append({"op": "change", "kind": a.kind, "key": k, "locked": a.locked or b.locked,
                            "desc": a.desc + (f" -> {b.desc}" if b.desc != a.desc else "")})
            if a.fill != b.fill:
                out.append({"op": "change", "kind": "zone-fill", "key": k, "locked": False, "desc": a.desc})
    return out


def diff_files(before_path, after_path) -> list:
    with open(before_path, encoding="utf-8") as f:
        a = board_items(f.read())
    with open(after_path, encoding="utf-8") as f:
        b = board_items(f.read())
    return diff_items(a, b)


def locked_problems(changes) -> list:
    """A locked item removed or changed, or an item locked by the change itself."""
    return [f"locked {c['kind']} {c['op']}d: {c['desc']}" for c in changes if c["locked"] and c["kind"] != "zone-fill"]


def scope_problems(changes, scope) -> list:
    """Changes whose ``kind:op`` the scope does not allow."""
    allowed = set(scope)
    return [f"{c['kind']} {c['op']} is outside the fixer's scope: {c['desc']}" for c in changes
            if f"{c['kind']}:{c['op']}" not in allowed and f"{c['kind']}:*" not in allowed]


def summarize(changes) -> dict:
    """{"track:add": 3, ...}"""
    out: dict = {}
    for c in changes:
        k = f"{c['kind']}:{c['op']}"
        out[k] = out.get(k, 0) + 1
    return dict(sorted(out.items()))
