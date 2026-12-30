"""Join points: where the work of agents (or stages) that ran side by side is put together, checked against the design
contract, and refused until every conflict is settled.

    python -I tools/agent_join.py points --design DIR                                  # the join points stages.toml declares
    python -I tools/agent_join.py record POINT AGENT --design DIR --work COPY [--fresh] --files GLOB [GLOB ...]   # before
    python -I tools/agent_join.py record POINT AGENT --design DIR --done [--by NAME] [--note TEXT]                 # after
    python -I tools/agent_join.py join POINT --design DIR [--need A,B] [--contract FILE] [--apply] [--violations OUT]
    python -I tools/agent_join.py waive POINT --design DIR --id ID [--key KEY] --by WHO --why WHY [--where LINK] [--take AGENT]
    python -I tools/agent_join.py show POINT --design DIR

A join point is a `[[stage]]` in stages.toml whose gate runs `agent_join.py join {stage}`; the stages (or agents) it joins are its
`depends_on`, and every stage after it depends on it, so the flow cannot pass the point until the join is clean.

A change set is DESIGN/.harness/changes/POINT/AGENT.json (schema bdgen.changeset/1), with copies of the files as the agent found them
(AGENT/base/) and as it left them (AGENT/result/). `record` takes the SHA-256 of every file the agent will read or write before it
starts, in its own copy of the design; `record --done` derives the changes: parts (position, side, footprint, value, pad nets, lock)
and copper per net from .kicad_pcb, values per key path from JSON (.kicad_pro), TOML and YAML, BOM lines per reference from CSV,
and the whole file for anything else.

`join` refuses on:
  join.conflict           two agents changed one object (a part, a net's copper, a key, a BOM line) to different values
  join.contract.*         a change breaks the contract (contract.toml and the layout requirements it names): outline, off-board,
                          stackup, locked, keepout, region, edge, net-class, pin, part, limit
  join.stale-input        a file the agent started from has changed in the design since (its hash no longer matches)
  join.unmergeable        changes that cannot be combined in one file (one part changed in two ways, a format with no merge)
  join.outside-outputs    a change to a file the join stage does not declare in `outputs`
  join.missing, join.record, join.undeclared, join.contract-file   no or unusable change sets, an undeclared point, a bad contract
Conflict, contract and stale findings may be waived by the owner, with who and why recorded in _waivers.json; a conflict is waived
only by naming the agent whose change is taken (--take). The rest must be resolved: an agent records again on the joined design.
With --apply a clean join writes the merged files into the design and .harness/joins/POINT.json; nothing is written otherwise.
Rules for the agents: knowledge/agent_teams.md. Standard library only (YAML files need pyyaml).
"""
import argparse
import csv
import datetime
import fnmatch
import functools
import glob
import hashlib
import io
import json
import os
import re
import shlex
import shutil
import sys
import tomllib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from harness.violation import make_violation  # noqa: E402

SCHEMA, JOIN_SCHEMA = "bdgen.changeset/1", "bdgen.join/1"
SKIP = {".harness", ".git", "__pycache__", ".pytest_cache", ".venv", "node_modules"}
WAIVABLE = ("join.conflict", "join.stale-input", "join.contract.")
NAME = re.compile(r"[a-z0-9][a-z0-9._-]*")


def sha(p):
    if not os.path.isfile(p):
        return "missing"
    return hashlib.sha256(open(p, "rb").read()).hexdigest()


def text_sha(s):
    return hashlib.sha256(s.encode()).hexdigest()


def read(p):
    return open(p, encoding="utf-8", newline="").read() if p and os.path.isfile(p) else None


def chdir(design, point):
    return os.path.join(design, ".harness", "changes", point)


def today():
    return datetime.date.today().isoformat()


# ---------------------------------------------------------------- objects in a file

TOKEN = re.compile(r'\(|\)|"(?:[^"\\]|\\.)*"|[^\s()"]+')


def sx(text):
    """Nested lists from one s-expression; quoted strings are unquoted."""
    stack, cur = [], []
    for t in TOKEN.findall(text):
        if t == "(":
            stack.append(cur)
            cur = []
        elif t == ")":
            done, cur = cur, stack.pop() if stack else []
            cur.append(done)
        else:
            cur.append(t[1:-1].replace('\\"', '"') if t.startswith('"') else t)
    return cur[0] if len(cur) == 1 and isinstance(cur[0], list) else cur


def sx_items(text):
    """The raw text of each child list of the root list, in order."""
    out, depth, start, i, n = [], 0, 0, 0, len(text)
    while i < n:
        c = text[i]
        if c == '"':
            i += 1
            while i < n and text[i] != '"':
                i += 2 if text[i] == "\\" else 1
        elif c == "(":
            depth += 1
            if depth == 2:
                start = i
        elif c == ")":
            if depth == 2:
                out.append(text[start:i + 1])
            depth -= 1
        i += 1
    return out


def child(lst, head):
    return next((x for x in lst[1:] if isinstance(x, list) and x and x[0] == head), None)


def children(lst, head):
    return [x for x in lst[1:] if isinstance(x, list) and x and x[0] == head]


def is_locked(lst):
    c = child(lst, "locked")
    return "locked" in lst[1:] or (c is not None and (len(c) == 1 or c[1] == "yes"))


SINGLE = {"version", "generator", "generator_version", "general", "paper", "title_block", "layers", "setup", "embedded_fonts"}
STRIP = re.compile(r'\s*\((?:uuid|tstamp)\s+"?[^)\s"]*"?\)')


def num(s):
    try:
        return float(s)
    except (TypeError, ValueError):
        return None


def fmt(*v):
    return " ".join("%g" % x for x in v)


class Board:
    """What a .kicad_pcb says about parts, copper per net, outline and stack-up, keyed for the join."""

    def __init__(self, text):
        self.items, self.objects, self.owner = {}, {}, {}
        self.width, self.locked, self.bbox, self.copper_layers, self.parts = {}, set(), None, 0, {}
        raws = sx_items(text or "")
        trees = [sx(r) for r in raws]
        names = {t[1]: t[2] for t in trees if t and t[0] == "net" and len(t) > 2}
        net_of = lambda t: (lambda c: None if c is None or len(c) < 2 else (c[2] if len(c) > 2 else names.get(c[1], c[1])))(child(t, "net"))
        copper, edge = {}, []
        for raw, t in zip(raws, trees):
            if not t or not isinstance(t[0], str):
                continue
            head, uid = t[0], child(t, "uuid") or child(t, "tstamp")
            if head == "footprint":
                ref = next((p[2] for p in children(t, "property") if len(p) > 2 and p[1] == "Reference"), None) or next(
                    (p[2] for p in children(t, "fp_text") if len(p) > 2 and p[1] == "reference"), None)
                key, obj = "footprint:" + str(ref or (uid or ["", text_sha(raw)])[1]), ("part", str(ref))
                if ref:
                    self.part(t, ref)
            elif head in SINGLE:
                key, obj = head, ("board", "stackup") if head in ("layers", "setup") else ("item", head)
            elif head == "net":
                key, obj = "net:" + str(t[2] if len(t) > 2 else t[1]), ("item", "nets")
            else:
                key = head + ":" + (uid[1] if uid and len(uid) > 1 else text_sha(raw)[:16])
                layer = (child(t, "layer") or [None, None])[1]
                if head in ("segment", "arc", "via"):
                    net = net_of(t) or ""
                    obj = ("net", net)
                    copper.setdefault(net, []).append(STRIP.sub("", raw))
                    w = num((child(t, "width") or [0, None])[1])
                    if head != "via" and w is not None:
                        self.width[net] = min(w, self.width.get(net, w))
                elif head == "zone":
                    obj = ("zone", "%s#%s" % (net_of(t) or (child(t, "net_name") or ["", ""])[1], key.split(":")[1][:8]))
                    self.objects[obj + ("shape",)] = text_sha(STRIP.sub("", raw))
                elif head.startswith("gr_") and layer == "Edge.Cuts":
                    obj = ("board", "outline")
                    edge.append(t)
                else:
                    obj = ("item", key)
                    self.objects[obj + ("text",)] = text_sha(STRIP.sub("", raw))
            if is_locked(t):
                self.locked.add(key)
            self.items[key], self.owner[key] = raw, obj
        for net, texts in copper.items():
            self.objects[("net", net, "copper")] = text_sha("\n".join(sorted(texts)))
        if edge:
            self.objects[("board", "outline", "shape")] = text_sha("\n".join(sorted(STRIP.sub("", self.items[k]) for k, o in self.owner.items()
                                                                                     if o == ("board", "outline"))))
            pts = []
            for t in edge:
                for h in ("start", "end", "mid", "center"):
                    c = child(t, h)
                    if c and len(c) > 2:
                        pts.append((num(c[1]), num(c[2])))
                for p in children(child(t, "pts") or [], "xy"):
                    pts.append((num(p[1]), num(p[2])))
                c, e = child(t, "center"), child(t, "end")
                if t[0] == "gr_circle" and c and e:
                    r = ((num(c[1]) - num(e[1])) ** 2 + (num(c[2]) - num(e[2])) ** 2) ** 0.5
                    pts += [(num(c[1]) - r, num(c[2]) - r), (num(c[1]) + r, num(c[2]) + r)]
            pts = [p for p in pts if None not in p]
            if pts:
                xs, ys = [p[0] for p in pts], [p[1] for p in pts]
                self.bbox = (min(xs), min(ys), max(xs), max(ys))
        lay = next((t for t in trees if t and t[0] == "layers"), None)
        if lay:
            self.copper_layers = sum(1 for x in lay[1:] if isinstance(x, list) and len(x) > 1 and str(x[1]).endswith(".Cu"))
            self.objects[("board", "stackup", "layers")] = text_sha(re.sub(r"\s+", " ", self.items["layers"]))
        setup = next((t for t in trees if t and t[0] == "setup"), None)
        if setup:
            self.objects[("board", "stackup", "setup")] = text_sha(re.sub(r"\s+", " ", self.items["setup"]))

    def part(self, t, ref):
        o, at = self.objects, child(t, "at") or ["at", "0", "0"]
        x, y, r = num(at[1]) or 0.0, num(at[2]) or 0.0, num(at[3]) if len(at) > 3 else 0.0
        layer = (child(t, "layer") or ["", ""])[1]
        o[("part", ref, "at")] = fmt(x, y, r or 0.0)
        o[("part", ref, "layer")] = layer
        o[("part", ref, "footprint")] = t[1] if len(t) > 1 and isinstance(t[1], str) else ""
        val = next((p[2] for p in children(t, "property") if len(p) > 2 and p[1] == "Value"), None) or next(
            (p[2] for p in children(t, "fp_text") if len(p) > 2 and p[1] == "value"), "")
        o[("part", ref, "value")] = val
        o[("part", ref, "locked")] = "yes" if is_locked(t) else "no"
        attr = child(t, "attr")
        if attr:
            o[("part", ref, "attr")] = " ".join(str(a) for a in attr[1:])
        pads = {}
        for p in children(t, "pad"):
            n = child(p, "net")
            pads.setdefault(str(p[1]), set()).add("" if n is None else str(n[2] if len(n) > 2 else n[1]))
        for k, v in pads.items():
            o[("part", ref, "pad " + k)] = ",".join(sorted(v))
        self.parts[ref] = (x, y, layer)


@functools.lru_cache(maxsize=16)
def board_of(text):
    """Board(text), parsed once per text: a join reads each version of a board several times."""
    return Board(text)


def flat(d, pre="", out=None):
    """{key path: JSON text} for every leaf; list members with a "name" are addressed by it."""
    out = {} if out is None else out
    if isinstance(d, dict) and d:
        for k, v in d.items():
            flat(v, f"{pre}/{k}" if pre else str(k), out)
    elif isinstance(d, list) and d:
        for i, v in enumerate(d):
            k = v["name"] if isinstance(v, dict) and isinstance(v.get("name"), str) and v["name"] else str(i)
            flat(v, f"{pre}/{k}" if pre else k, out)
    else:
        out[pre] = json.dumps(d, sort_keys=True)
    return out


REF_COLS = ("ref", "refs", "reference", "references", "designator", "designators", "refdes")


def kind_of(rel):
    e = os.path.splitext(rel)[1].lower()
    return {".kicad_pcb": "board", ".json": "json", ".kicad_pro": "json", ".toml": "toml", ".yaml": "yaml", ".yml": "yaml",
            ".csv": "csv"}.get(e, "file")


def parse(rel, text):
    """(objects {(kind, key, field): value}, extra) for one file's text; None text = the file does not exist."""
    if text is None:
        return {}, None
    k = kind_of(rel)
    try:
        if k == "board":
            b = board_of(text)
            return b.objects, b
        if k in ("json", "toml", "yaml"):
            if k == "json":
                data = json.loads(text)
            elif k == "toml":
                data = tomllib.loads(text)
            else:
                import yaml
                data = yaml.safe_load(text)
            return {("param", p, "value"): v for p, v in flat(data).items()}, data
        if k == "csv":
            rows = list(csv.reader(io.StringIO(text)))
            head = [h.strip().lower() for h in rows[0]] if rows else []
            col = next((i for i, h in enumerate(head) if h in REF_COLS), None)
            if col is not None:
                out = {}
                for row in rows[1:]:
                    for ref in re.split(r"[,;\s]+", row[col] if col < len(row) else ""):
                        for i, h in enumerate(head):
                            if ref and i != col:
                                out[("bom", ref, h)] = row[i].strip() if i < len(row) else ""
                return out, None
    except Exception as e:  # noqa: BLE001  - an unreadable file is compared whole
        return {("file", rel, "sha"): text_sha(text), ("file", rel, "unreadable"): str(e)[:80]}, None
    return {("file", rel, "sha"): text_sha(text)}, None


def diff(rel, before, after):
    b, a = parse(rel, before)[0], parse(rel, after)[0]
    return {k: (b.get(k), a.get(k)) for k in sorted(set(b) | set(a), key=str) if b.get(k) != a.get(k)}


# ---------------------------------------------------------------- stages.toml

def points(design):
    """{point: {"depends_on", "need", "contract", "outputs"}} from the stages whose gate runs agent_join.py join."""
    p = os.path.join(design, "stages.toml")
    if not os.path.isfile(p):
        return {}
    cfg = tomllib.loads(open(p, encoding="utf-8").read())
    stages = {s.get("key"): s for s in cfg.get("stage", []) if isinstance(s, dict)}
    out = {}
    for g in cfg.get("gate", []):
        run = str(g.get("run") or "")
        if "agent_join.py" not in run:
            continue
        try:
            argv = shlex.split(run.replace("\\", "/"))
        except ValueError:
            continue
        i = next((j for j, a in enumerate(argv) if a.endswith("agent_join.py")), None)
        if i is None or argv[i + 1:i + 2] != ["join"]:
            continue
        key = g.get("stage")
        opt = lambda n: argv[argv.index(n) + 1] if n in argv[:-1] else ""
        s = stages.get(key, {})
        out[key] = {"depends_on": s.get("depends_on", []), "outputs": s.get("outputs", []), "gate": g.get("name"),
                    "need": [x for x in opt("--need").split(",") if x], "contract": opt("--contract")}
    return out


# ---------------------------------------------------------------- change sets

def copy_design(design, work):
    for base, dirs, files in os.walk(design):
        dirs[:] = [d for d in dirs if d not in SKIP and not d.startswith(".par_")]
        for f in files:
            src = os.path.join(base, f)
            dst = os.path.join(work, os.path.relpath(src, design))
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(src, dst)


def matches(root, patterns):
    out = set()
    for pat in patterns:
        out |= {os.path.relpath(p, root).replace("\\", "/") for p in glob.glob(os.path.join(root, pat), recursive=True) if os.path.isfile(p)}
    return out


def keep(src, dst):
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copy2(src, dst)


def check_names(point, agent):
    for n in (point, agent):
        if not NAME.fullmatch(n or ""):
            raise SystemExit(f"{n!r}: lower-case letters, digits, dot, dash and underscore only")


def record_start(design, point, agent, work, patterns, fresh=False):
    check_names(point, agent)
    decl = points(design)
    if point not in decl:
        raise SystemExit(f"{point} is not a join point in stages.toml (declared: {', '.join(decl) or 'none'})")
    if os.path.abspath(work) == os.path.abspath(design):
        raise SystemExit("an agent that joins works in its own copy: give --work a folder of its own")
    if fresh:
        shutil.rmtree(work, ignore_errors=True)
    if not os.path.isdir(work):
        copy_design(design, work)
    files = matches(work, patterns)
    if not files:
        raise SystemExit("no file matches " + " ".join(patterns))
    d = chdir(design, point)
    shutil.rmtree(os.path.join(d, agent), ignore_errors=True)
    for f in files:
        keep(os.path.join(work, f), os.path.join(d, agent, "base", f))
    rec = {"schema": SCHEMA, "point": point, "agent": agent, "by": "", "date": today(), "state": "open",
           "work": os.path.abspath(work).replace("\\", "/"), "patterns": list(patterns),
           "base": {f: sha(os.path.join(work, f)) for f in sorted(files)}, "result": {}, "changes": [], "note": ""}
    path = os.path.join(d, agent + ".json")
    json.dump(rec, open(path, "w", encoding="utf-8"), indent=1, ensure_ascii=False)
    return path


def finish(design, rec, work):
    """Fill result, result copies and changes of an open record from the agent's work folder."""
    d = os.path.join(chdir(design, rec["point"]), rec["agent"])
    files = sorted(set(rec["base"]) | matches(work, rec.get("patterns") or []))
    rec["result"], rec["changes"] = {}, []
    shutil.rmtree(os.path.join(d, "result"), ignore_errors=True)
    for f in files:
        h = sha(os.path.join(work, f))
        rec["base"].setdefault(f, "missing")
        if h == rec["base"][f]:
            continue
        rec["result"][f] = h
        if h != "missing":
            keep(os.path.join(work, f), os.path.join(d, "result", f))
        for (kind, key, field), (b, a) in diff(f, read(os.path.join(d, "base", f)), read(os.path.join(work, f))).items():
            rec["changes"].append({"file": f, "kind": kind, "key": key, "field": field, "before": b, "after": a})
    rec["state"], rec["date"] = "done", today()
    return rec


def record_done(design, point, agent, by="", note=""):
    check_names(point, agent)
    path = os.path.join(chdir(design, point), agent + ".json")
    if not os.path.isfile(path):
        raise SystemExit(f"no change set started for {agent} at {point}: run record with --work and --files first")
    rec = json.load(open(path, encoding="utf-8"))
    finish(design, rec, rec["work"])
    rec["by"] = by or rec.get("by") or agent
    rec["note"] = note or rec.get("note", "")
    json.dump(rec, open(path, "w", encoding="utf-8"), indent=1, ensure_ascii=False)
    return rec


def record_from(design, point, agent, work, files, by=""):
    """One step for a stage that ran in a copy made from the design as it is now: base from the design, result from the copy."""
    d = chdir(design, point)
    shutil.rmtree(os.path.join(d, agent), ignore_errors=True)
    files = sorted(set(files))
    for f in files:
        if os.path.isfile(os.path.join(design, f)):
            keep(os.path.join(design, f), os.path.join(d, agent, "base", f))
    rec = {"schema": SCHEMA, "point": point, "agent": agent, "by": by or agent, "date": today(), "state": "open",
           "work": str(work).replace("\\", "/"), "patterns": files, "base": {f: sha(os.path.join(design, f)) for f in files},
           "result": {}, "changes": [], "note": "recorded by parallel_stages.py"}
    finish(design, rec, str(work))
    os.makedirs(d, exist_ok=True)
    json.dump(rec, open(os.path.join(d, agent + ".json"), "w", encoding="utf-8"), indent=1, ensure_ascii=False)
    return rec


def load_records(design, point):
    recs, bad = {}, []
    for p in sorted(glob.glob(os.path.join(chdir(design, point), "*.json"))):
        agent = os.path.basename(p)[:-5]
        if agent.startswith("_"):
            continue
        where = {"file": f".harness/changes/{point}/{agent}.json", "agent": agent}
        try:
            rec = json.load(open(p, encoding="utf-8"))
        except ValueError as e:
            bad.append(make_violation("join.record", f"{agent}: not readable JSON: {e}", stage=point, location=where))
            continue
        errs = []
        if not isinstance(rec, dict) or rec.get("schema") != SCHEMA:
            errs = ["schema is not " + SCHEMA]
        elif rec.get("state") != "done":
            errs = ["still open: run record --done when the work is finished"]
        elif rec.get("point") != point or rec.get("agent") != agent:
            errs = ["point or agent does not match the file name"]
        else:
            if not isinstance(rec.get("base"), dict) or not rec["base"]:
                errs.append("no base files: the change set is not tied to anything")
            for f, h in (rec.get("result") or {}).items():
                if h != "missing" and sha(os.path.join(chdir(design, point), agent, "result", f)) != h:
                    errs.append(f"the kept copy of {f} does not match the recorded result")
                if h != "missing" or rec["base"].get(f, "missing") != "missing":
                    if sha(os.path.join(chdir(design, point), agent, "base", f)) != rec["base"].get(f, "missing"):
                        errs.append(f"the kept base copy of {f} does not match the recorded base")
        bad += [make_violation("join.record", f"{agent}: {e}", stage=point, location=where) for e in errs]
        if not errs:
            recs[agent] = rec
    return recs, bad


def load_waivers(design, point):
    p = os.path.join(chdir(design, point), "_waivers.json")
    try:
        w = json.load(open(p, encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [x for x in w if isinstance(x, dict)] if isinstance(w, list) else []


# ---------------------------------------------------------------- the contract

CONTRACT_KEYS = {"layout", "locked", "locked_nets", "parts_closed", "stackup_locked", "keepout", "net_class", "pins", "parts", "limit",
                 "edge_tolerance_mm"}


def load_contract(design, path):
    """The contract as a dict, with the layout requirements it names folded in under "layout_board" and "layout_cons"."""
    p = os.path.join(design, path)
    c = tomllib.loads(open(p, encoding="utf-8").read())
    c = c.get("contract", c) if set(c) == {"contract"} else c
    unknown = sorted(set(c) - CONTRACT_KEYS)
    if unknown:
        raise ValueError(f"unknown key(s) {', '.join(unknown)}; allowed: {', '.join(sorted(CONTRACT_KEYS))}")
    for k in c.get("keepout", []):
        box = k.get("box_mm")
        if not (isinstance(box, list) and len(box) == 4 and box[0] < box[2] and box[1] < box[3]):
            raise ValueError(f"keepout {k.get('name', '?')}: box_mm must be [x0, y0, x1, y1] in board-file mm")
        if k.get("side", "both") not in ("top", "bottom", "both"):
            raise ValueError(f"keepout {k.get('name', '?')}: side is top, bottom or both")
    for l in c.get("limit", []):
        if not l.get("key") or ("min" not in l and "max" not in l):
            raise ValueError("each [[limit]] needs key and min or max")
    if c.get("layout"):
        from bdgen.layout.spec import load
        c["layout_cons"], c["layout_board"] = load(os.path.join(os.path.dirname(p), c["layout"]))
    return c


def usable(bbox, margin):
    return (bbox[0] + margin, bbox[1] + margin, bbox[2] - margin, bbox[3] - margin)


def inside(x, y, b):
    return b[0] <= x <= b[2] and b[1] <= y <= b[3]


def contract_checks(c, agent, f, changed, before_obj, after_obj, base_board, board):
    """(id, message, kind, key, after) for every way this agent's changes to file f break the contract."""
    out = []
    locked, lnets = set(c.get("locked", [])), c.get("locked_nets", [])
    parts, pins, closed = c.get("parts", {}), c.get("pins", {}), c.get("parts_closed", False)
    classes = c.get("net_class", {})
    lb = c.get("layout_board") or {}
    objs = {}
    for (kind, key, field), (b, a) in changed.items():
        objs.setdefault((kind, key), {})[field] = (b, a)
    for (kind, key), fields in objs.items():
        sig = text_sha(json.dumps(sorted((k, v[1]) for k, v in fields.items()), default=str))[:10]
        say = lambda i, m: out.append((i, m, kind, key, sig))
        if kind == "part":
            ref, gone = key, all(v[1] is None for v in fields.values())
            new = all(v[0] is None for v in fields.values())
            base_locked = base_board is not None and "footprint:" + ref in base_board.locked
            if ref in locked or base_locked:
                say("join.contract.locked", f"{ref} is locked ({'contract' if ref in locked else 'locked in the board'}) and was changed: "
                    + ", ".join(sorted(fields)))
            if ref in parts and gone:
                say("join.contract.part", f"{ref} is in the contract's part list and was removed")
            elif closed and new and ref not in parts:
                say("join.contract.part", f"{ref} was added, and the contract's part list is closed")
            for fld in ("value", "footprint"):
                want = (parts.get(ref) or {}).get(fld) if isinstance(parts.get(ref), dict) else None
                if want is not None and fld in fields and fields[fld][1] is not None and fields[fld][1] != want:
                    say("join.contract.part", f"{ref} {fld} {fields[fld][1]!r}; the contract says {want!r}")
            for fld, (b, a) in fields.items():
                pin = f"{ref}.{fld[4:]}"
                if fld.startswith("pad ") and pin in pins and a is not None and a != pins[pin]:
                    say("join.contract.pin", f"pad {pin} is on {a or 'no net'}; the contract assigns it to {pins[pin]}")
            if not gone and ({"at", "layer"} & set(fields)) and board is not None and ref in board.parts:
                x, y, layer = board.parts[ref]
                side = "bottom" if layer.startswith("B.") else "top"
                if board.bbox and not inside(x, y, board.bbox):
                    say("join.contract.off-board", f"{ref} at {x:g}, {y:g} is outside the board outline")
                for k in c.get("keepout", []):
                    if ref not in k.get("allow", []) and k.get("side", "both") in ("both", side) and inside(x, y, k["box_mm"]):
                        say("join.contract.keepout", f"{ref} at {x:g}, {y:g} ({side}) is inside keep-out {k.get('name', '')} {k['box_mm']}")
                if board.bbox and c.get("layout_cons") is not None:
                    u = usable(board.bbox, float(lb.get("margin_mm", 2.0)))
                    w, h = u[2] - u[0], u[3] - u[1]
                    for r in c["layout_cons"].regions:
                        box = (u[0] + r.x0 * w, u[1] + r.y0 * h, u[0] + r.x1 * w, u[1] + r.y1 * h)
                        if ref in r.refs and not inside(x, y, box):
                            say("join.contract.region", f"{ref} at {x:g}, {y:g} has left region {r.name} ({', '.join('%.1f' % v for v in box)})")
                    bb = board.bbox
                    dist = {"left": x - bb[0], "right": bb[2] - x, "top": y - bb[1], "bottom": bb[3] - y}
                    tol = float(c.get("edge_tolerance_mm", 0) or 0)
                    for g in c["layout_cons"].edge_groups:
                        if ref in g.refs and (dist[g.edge] > min(dist.values()) or (tol and dist[g.edge] > tol)):
                            say("join.contract.edge", f"{ref} belongs on the {g.edge} edge (group {g.name}) and is {dist[g.edge]:.1f} mm from it")
        elif kind in ("net", "zone"):
            net = key.split("#")[0]
            if any(fnmatch.fnmatchcase(net, p) for p in lnets):
                say("join.contract.locked", f"copper of net {net} is locked by the contract and was changed")
            elif kind == "net" and base_board is not None and board is not None:
                gone = sorted(k for k in base_board.locked if base_board.owner.get(k) == ("net", net) and board.items.get(k) != base_board.items[k])
                if gone:
                    say("join.contract.locked", f"locked copper of net {net} was changed or removed ({len(gone)} item(s))")
            if kind == "net" and board is not None and net in board.width:
                for name, cl in classes.items():
                    if any(fnmatch.fnmatchcase(net, p) for p in cl.get("nets", [])) and "min_width_mm" in cl \
                            and board.width[net] < float(cl["min_width_mm"]) - 1e-9:
                        say("join.contract.net-class", f"net {net} has track {board.width[net]:g} mm; class {name} asks at least {cl['min_width_mm']:g} mm")
        elif kind == "board" and key == "outline" and board is not None and board.bbox:
            want = lb.get("outline_mm")
            got = (board.bbox[2] - board.bbox[0], board.bbox[3] - board.bbox[1])
            if want and any(abs(a - b) > 0.05 for a, b in zip(got, want)):
                say("join.contract.outline", f"board outline {got[0]:g} x {got[1]:g} mm; the layout requirements say {want[0]:g} x {want[1]:g} mm")
        elif kind == "board" and key == "stackup":
            if c.get("stackup_locked"):
                say("join.contract.stackup", "the stack-up or layer list changed, and the contract fixes it: " + ", ".join(sorted(fields)))
            elif lb.get("layers") and board is not None and board.copper_layers and board.copper_layers != lb["layers"]:
                say("join.contract.stackup", f"{board.copper_layers} copper layers; the layout requirements say {lb['layers']}")
        elif kind == "bom":
            ref = key
            want = parts.get(ref) if isinstance(parts.get(ref), dict) else None
            gone = all(v[1] is None for v in fields.values())
            if ref in parts and gone:
                say("join.contract.part", f"BOM line {ref} was removed and is in the contract's part list")
            elif closed and ref not in parts and all(v[0] is None for v in fields.values()):
                say("join.contract.part", f"BOM line {ref} was added, and the contract's part list is closed")
            for fld, wv in (want or {}).items():
                got = fields.get(fld.lower(), (None, None))[1]
                if got is not None and str(got) != str(wv):
                    say("join.contract.part", f"BOM {ref} {fld} {got!r}; the contract says {wv!r}")
        elif kind == "param":
            a = fields.get("value", (None, None))[1]
            for l in c.get("limit", []):
                if fnmatch.fnmatchcase(key, l["key"]) and fnmatch.fnmatchcase(f, l.get("file", "*")):
                    v = num(json.loads(a)) if a is not None and not isinstance(json.loads(a), (bool, dict, list)) else None
                    lo, hi = l.get("min"), l.get("max")
                    if a is None:
                        say("join.contract.limit", f"{key} was removed; the contract limits it")
                    elif v is None or (lo is not None and v < lo) or (hi is not None and v > hi):
                        say("join.contract.limit", f"{key} = {json.loads(a)!r}; the contract asks {'' if lo is None else '>= %g ' % lo}"
                            f"{'' if hi is None else '<= %g' % hi}".strip() + (f" ({l['why']})" if l.get("why") else ""))
    return out


# ---------------------------------------------------------------- merging

def set_path(data, path, value, delete):
    parts = path.split("/")
    cur = data
    for i, k in enumerate(parts):
        last = i == len(parts) - 1
        if isinstance(cur, dict):
            if last:
                cur.pop(k, None) if delete else cur.__setitem__(k, value)
                return True
            if k not in cur:
                if delete:
                    return True
                cur[k] = {}
            cur = cur[k]
        elif isinstance(cur, list):
            j = next((n for n, v in enumerate(cur) if isinstance(v, dict) and v.get("name") == k), None)
            if j is None and k.isdigit() and int(k) < len(cur):
                j = int(k)
            if j is None:
                if delete:
                    return True
                if last:
                    return False
                cur.append({"name": k})
                j = len(cur) - 1
            if last:
                cur.pop(j) if delete else cur.__setitem__(j, value)
                return True
            cur = cur[j]
        else:
            return False
    return False


def merge_file(rel, current, contribs, skip):
    """(new text, problems). contribs: [(agent, base text, result text)]; skip(agent, owner) -> True drops that change."""
    k = kind_of(rel)
    changed = [c for c in contribs if c[1] != c[2]]
    if len(changed) == 1 and changed[0][1] == current:     # one agent, on the file as it is: its file, byte for byte
        return changed[0][2], []
    if k not in ("board", "json") or any(c[1] is None or c[2] is None for c in changed):
        live = [c for c in contribs if c[1] != c[2] and not skip(c[0], ("file", rel))]
        if not live:
            return current, []
        if len(live) == 1 and live[0][1] == current:
            return live[0][2], []
        if len({c[2] for c in live}) == 1 and all(c[1] == current or c[2] == current for c in live):
            return live[0][2], []
        return None, [f"{rel}: {' and '.join(c[0] for c in live)} changed it, and the join cannot combine this file type"
                      if len(live) > 1 else f"{rel}: changed since {live[0][0]} started; no merge for this file type"]
    if k == "board":
        cur = board_of(current or "")
        items, owner, problems = dict(cur.items), dict(cur.owner), []
        prop = {}
        for agent, b_text, r_text in contribs:
            b, r = board_of(b_text or ""), board_of(r_text or "")
            for key in list(b.items) + [x for x in r.items if x not in b.items]:
                bv, rv = b.items.get(key), r.items.get(key)
                if bv == rv:
                    continue
                own = r.owner.get(key) or b.owner.get(key)
                if skip(agent, own):
                    continue
                if items.get(key) == bv or items.get(key) == rv:
                    prop.setdefault(key, {})[agent] = (rv, own)
                else:
                    problems.append(f"{rel}: {key} changed in the design since {agent} started")
        for key, by in prop.items():
            vals = {v for v, _ in by.values()}
            if len(vals) > 1:
                problems.append(f"{rel}: {key} ({'/'.join(next(iter(by.values()))[1])}) changed in different ways by {' and '.join(by)};"
                                " one agent must apply both")
                continue
            v = vals.pop()
            if v is None:
                items.pop(key, None)
            else:
                items[key] = v
        nums = {}
        for key, v in items.items():
            t = sx(v) if key.startswith("net:") else None
            if t and len(t) > 2:
                nums.setdefault(t[1], set()).add(t[2])
        problems += [f"{rel}: net number {n} is given to {', '.join(sorted(v))}; one agent must add the new nets" for n, v in nums.items() if len(v) > 1]
        if problems:
            return None, problems
        return "(kicad_pcb\n" + "".join("\t" + v + "\n" for v in items.values()) + ")\n", []
    data = json.loads(current) if current else {}
    prop, problems = {}, []
    for agent, b_text, r_text in contribs:
        b = flat(json.loads(b_text)) if b_text else {}
        r = flat(json.loads(r_text)) if r_text else {}
        curf = flat(data)
        for p in set(b) | set(r):
            if b.get(p) != r.get(p) and not skip(agent, ("param", p)):
                if curf.get(p) in (b.get(p), r.get(p)):
                    prop.setdefault(p, {})[agent] = r.get(p)
                else:
                    problems.append(f"{rel}: {p} changed in the design since {agent} started")
    for p, by in sorted(prop.items()):
        if len(set(by.values())) > 1:
            problems.append(f"{rel}: {p} set differently by {' and '.join(by)}")
        elif not set_path(data, p, None if next(iter(by.values())) is None else json.loads(next(iter(by.values()))),
                          next(iter(by.values())) is None):
            problems.append(f"{rel}: {p} cannot be placed in the joined file")
    return (None, problems) if problems else (json.dumps(data, indent=2) + "\n", [])


# ---------------------------------------------------------------- the join

def waiver_for(waivers, v):
    return next((w for w in waivers if w.get("key") == v.get("waive_key") and all(str(w.get(k, "")).strip() for k in ("by", "why"))), None)


def join(design, point, need=(), contract=None, apply=False):
    """(violations, report). Violations that are waived come back with severity info; the rest block."""
    design = os.path.abspath(design)
    decl = points(design)
    bad, rep = [], {"point": point, "agents": {}, "changes": [], "applied": [], "waived": [], "note": ""}
    loc = lambda **k: {k2: v for k2, v in k.items() if v not in (None, "")}
    V = lambda id, msg, wk="", **k: dict(make_violation(id, msg, stage=point, criterion="agent join", location=loc(**k)), waive_key=wk)
    if point not in decl:
        return [V("join.undeclared", f"{point} is not a join point in stages.toml (declared: {', '.join(decl) or 'none'})")], rep
    d = decl[point]
    need = list(need) or d["need"]
    contract = contract if contract is not None else (d["contract"] or ("contract.toml" if os.path.isfile(os.path.join(design, "contract.toml")) else ""))
    recs, bad = load_records(design, point)
    rep["agents"] = {a: text_sha(json.dumps(r, sort_keys=True)) for a, r in recs.items()}
    done = os.path.join(design, ".harness", "joins", point + ".json")
    if recs and os.path.isfile(done):
        try:
            prev = json.load(open(done, encoding="utf-8"))
        except ValueError:
            prev = {}
        if prev.get("agents") == rep["agents"] and not bad:
            rep.update(note=f"already joined on {prev.get('date')}: these change sets are in the design", applied=prev.get("applied", []))
            return [], rep
    have = set(recs) | {v["location"].get("agent") for v in bad}
    bad += [V("join.missing", f"no change set from {a}", agent=a) for a in need if a not in have]
    if not recs and not bad:
        rep["note"] = "nothing to join: no change sets"
        return [], rep
    c = {}                              # locked items in the board files are checked even without a contract
    if contract:
        try:
            c = load_contract(design, contract)
        except Exception as e:  # noqa: BLE001
            c = None
            bad.append(V("join.contract-file", f"{contract}: {e}", file=contract))
    else:
        rep["note"] = "no contract: changes were checked only against the locked items in the board files"
    # (c) stale inputs
    for a, r in recs.items():
        for f, h in r["base"].items():
            now = sha(os.path.join(design, f))
            if now != h:
                bad.append(V("join.stale-input", f"{a} started from {f} at {h[:12]}; the design now has {now[:12]}. Record again on the joined design.",
                             f"stale|{a}|{f}|{now[:12]}", file=f, agent=a))
    # changes per agent
    base_text = lambda a, f: read(os.path.join(chdir(design, point), a, "base", f))
    res_text = lambda a, f: read(os.path.join(chdir(design, point), a, "result", f))
    per = {}
    for a, r in recs.items():
        for f in r.get("result") or {}:
            ch = diff(f, base_text(a, f), res_text(a, f))
            per.setdefault(f, {})[a] = ch
            rep["changes"] += [{"agent": a, "file": f, "kind": k[0], "key": k[1], "field": k[2], "before": b, "after": v} for k, (b, v) in ch.items()]
    # outputs the join stage may write
    if d["outputs"]:
        for f, by in per.items():
            if not any(fnmatch.fnmatchcase(f, p.replace("**/", "*")) or fnmatch.fnmatchcase(f, p) for p in d["outputs"]):
                bad.append(V("join.outside-outputs", f"{', '.join(by)} changed {f}, which the join stage does not list in outputs", file=f))
    # (a) conflicts
    take = {}
    waivers = load_waivers(design, point)
    for f, by in per.items():
        objs = {}
        for a, ch in by.items():
            for (kind, key, field), (b, v) in ch.items():
                objs.setdefault((kind, key), {}).setdefault(a, {})[field] = v
        for (kind, key), who in objs.items():
            if len(who) < 2:
                continue
            fields = set().union(*who.values())
            clash = [fl for fl in sorted(fields) if len({str(w[fl]) for w in who.values() if fl in w}) > 1]
            if not clash:
                continue
            v = V("join.conflict", f"{kind} {key} in {f}: " + "; ".join(
                f"{a} set " + ", ".join(f"{fl}={str(w[fl])[:24]}" for fl in clash if fl in w) for a, w in who.items()) +
                ". Waive with --take AGENT to keep one, or record again.",
                f"conflict|{f}|{kind}|{key}|" + text_sha(json.dumps(sorted((a, sorted(w.items())) for a, w in who.items()), default=str))[:10],
                file=f, kind=kind, key=key,
                agent=",".join(who))
            w = waiver_for(waivers, v)
            if w and w.get("take") in who:
                take[(f, kind, key)] = w["take"]
            bad.append(v)
    # (b) the contract
    if c is not None:
        for f, by in per.items():
            for a, ch in by.items():
                bobj, bb = parse(f, base_text(a, f))
                robj, rb = parse(f, res_text(a, f))
                for id, msg, kind, key, sig in contract_checks(c, a, f, ch, bobj, robj, bb if isinstance(bb, Board) else None,
                                                               rb if isinstance(rb, Board) else None):
                    bad.append(V(id, f"{a}: {msg}", f"contract|{a}|{id}|{f}|{kind}|{key}|{sig}", file=f, agent=a, kind=kind, key=key))
    # waivers
    out = []
    for v in bad:
        w = waiver_for(waivers, v) if v["id"].startswith(WAIVABLE) else None
        if v["id"] == "join.conflict" and (not w or not w.get("take")):
            w = None
        if w:
            v = {**v, "severity": "info", "message": f"waived by {w['by']} ({w['why']}{', ' + w['where'] if w.get('where') else ''}): {v['message']}"}
            rep["waived"].append(w)
        out.append(v)
    blocking = [v for v in out if v["severity"] == "error"]
    if blocking:
        return out, rep
    # merge (also without --apply, so that a dry run finds what cannot be combined)
    def skip(f):
        def drop(a, own):
            if own is None:
                return False
            if own[0] == "file":        # a file compared whole: keeping one agent's object keeps its whole file
                return any(k[0] == f and v != a for k, v in take.items())
            return take.get((f,) + tuple(own[:2])) not in (None, a)
        return drop
    merged = {}
    for f, by in per.items():
        text, probs = merge_file(f, read(os.path.join(design, f)), [(a, base_text(a, f), res_text(a, f)) for a in by], skip(f))
        out += [V("join.unmergeable", p, file=f) for p in probs]
        merged[f] = text
    if any(v["severity"] == "error" for v in out):
        return out, rep
    if apply:
        for f, text in merged.items():
            p = os.path.join(design, f)
            if text is None:
                if os.path.exists(p):
                    os.remove(p)
            elif text != read(p):
                os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
                with open(p, "w", encoding="utf-8", newline="") as fh:
                    fh.write(text)
            rep["applied"].append(f)
        os.makedirs(os.path.dirname(done), exist_ok=True)
        state = {f: sha(os.path.join(design, f)) for f in merged}
        json.dump({"schema": JOIN_SCHEMA, "point": point, "date": today(), "agents": rep["agents"], "applied": sorted(merged),
                   "state": state, "waivers": rep["waived"], "changes": rep["changes"]}, open(done, "w", encoding="utf-8"), indent=1, default=str)
    return out, rep


def waive(design, point, id, key, by, why, where="", take=""):
    if not (by.strip() and why.strip()):
        raise SystemExit("a waiver names who (--by) and why (--why)")
    if not id.startswith(WAIVABLE):
        raise SystemExit(f"{id} cannot be waived: it must be resolved")
    if id == "join.conflict" and not take:
        raise SystemExit("a conflict is waived by keeping one agent's change: --take AGENT")
    if not key:
        hits = [v for v in join(design, point)[0] if v["id"] == id and v.get("waive_key") and v["severity"] == "error"]
        keys = sorted({v["waive_key"] for v in hits})
        if len(keys) != 1:
            raise SystemExit(f"{len(keys)} open {id} findings: name one with --key:\n  " + "\n  ".join(keys))
        key = keys[0]
    p = os.path.join(chdir(design, point), "_waivers.json")
    w = [x for x in load_waivers(design, point) if x.get("key") != key]
    w.append({"key": key, "id": id, "by": by, "why": why, "where": where, "take": take, "date": today()})
    os.makedirs(os.path.dirname(p), exist_ok=True)
    json.dump(w, open(p, "w", encoding="utf-8"), indent=1, ensure_ascii=False)
    return key


def markdown(out, rep):
    rows = [f"# Join {rep['point']}", "", f"Change sets: {', '.join(rep['agents']) or 'none'}. " + rep.get("note", ""), "",
            "| Agent | File | Object | Field | Before | After |", "|---|---|---|---|---|---|"]
    short = lambda s: "" if s is None else str(s)[:40].replace("|", "/")
    rows += [f"| {c['agent']} | {c['file']} | {c['kind']} {c['key']} | {c['field']} | {short(c['before'])} | {short(c['after'])} |" for c in rep["changes"]]
    if out:
        rows += ["", "| State | Finding | Message |", "|---|---|---|"]
        rows += ["| %s | `%s` | %s |" % ("waived" if v["severity"] == "info" else "open", v["id"], v["message"].replace("|", "/")) for v in out]
    return "\n".join(rows) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=("points", "record", "join", "waive", "show"))
    ap.add_argument("point", nargs="?")
    ap.add_argument("agent", nargs="?")
    ap.add_argument("--design", default=".")
    ap.add_argument("--work")
    ap.add_argument("--files", nargs="+", default=[])
    ap.add_argument("--done", action="store_true")
    ap.add_argument("--fresh", action="store_true", help="replace the work folder with a new copy of the design")
    ap.add_argument("--by", default="")
    ap.add_argument("--note", default="")
    ap.add_argument("--need", default="")
    ap.add_argument("--contract")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--violations", "--json", dest="violations")
    ap.add_argument("--id", default="")
    ap.add_argument("--key", default="")
    ap.add_argument("--why", default="")
    ap.add_argument("--where", default="")
    ap.add_argument("--take", default="")
    o = ap.parse_args(argv)
    if o.command == "points":
        for k, v in points(o.design).items():
            print(f"{k}: joins {', '.join(v['depends_on']) or '-'}; needs {', '.join(v['need']) or '-'}; contract {v['contract'] or '-'}")
        return 0
    if not o.point:
        ap.error("POINT is required")
    if o.command == "record":
        if not o.agent:
            ap.error("record needs POINT and AGENT")
        if o.done:
            rec = record_done(o.design, o.point, o.agent, o.by, o.note)
            print(f"{len(rec['changes'])} change(s) in {len(rec['result'])} file(s)")
        else:
            if not o.work or not o.files:
                ap.error("record needs --work and --files (or --done)")
            print(record_start(o.design, o.point, o.agent, o.work, o.files, o.fresh))
        return 0
    if o.command == "waive":
        if not o.id:
            ap.error("waive needs --id")
        print("waived " + waive(o.design, o.point, o.id, o.key, o.by, o.why, o.where, o.take))
        return 0
    out, rep = join(o.design, o.point, [a for a in o.need.split(",") if a], o.contract, apply=o.apply and o.command == "join")
    if o.command == "show":
        print(markdown(out, rep), end="")
        return 0
    if o.violations:
        os.makedirs(os.path.dirname(os.path.abspath(o.violations)), exist_ok=True)
        json.dump(out, open(o.violations, "w", encoding="utf-8"), indent=1)
    for v in out:
        print("WAIVED" if v["severity"] == "info" else "FAIL  ", v["id"], v["message"][:300])
    blocking = [v for v in out if v["severity"] == "error"]
    if rep.get("note"):
        print("NOTE  ", rep["note"])
    print("%s  %d change set(s), %d change(s), %d blocking%s" % ("FAIL" if blocking else "PASS", len(rep["agents"]), len(rep["changes"]),
                                                               len(blocking), ", applied " + ", ".join(rep["applied"]) if rep["applied"] else ""))
    return 1 if blocking else 0


if __name__ == "__main__":
    sys.exit(main())
