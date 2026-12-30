"""Reviews by specialist agents as data: one record per role, tied to the exact files looked at, and a gate that joins them.

    python -I tools/agent_review.py start ROLE --design DIR --files GLOB [GLOB ...]   # blank record with the files' SHA-256
    python -I tools/agent_review.py check --design DIR [--need ROLE,ROLE] [--json OUT]   # validate, join, decide; exit 1 = not clean
    python -I tools/agent_review.py show  --design DIR                                 # the joined findings as Markdown

Records are DESIGN/.harness/reviews/ROLE.json (schema bdgen.review/1). The reviewer fills in:

    reviewer, date
    checked    [{"what": claim examined, "how": what was run or read, "could_fail": what a bad design would have shown}]
    findings   harness violations plus two fields: "evidence" (file:line, command output, picture) and "confidence" 0..1
    not_done   what the role should cover and did not, with the reason

`check` fails on: a needed role without a record, an incomplete record, a file that changed since the review (the findings no
longer describe it), an empty `checked` list, a finding without evidence, an open error, and two reviewers who propose
different fixes for the same place (that decision is the owner's). A fix is `{"action": one of ACTIONS, "params": {}}`. Only the owner closes a finding without a change:
"accepted": {"by": who, "where": link or document, "why": reason}. A finding of severity warning or info never blocks.
Rules for the agents themselves: knowledge/agent_teams.md. Standard library only.
"""
import argparse
import datetime
import glob
import hashlib
import json
import math
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from harness.violation import make_violation, normalize  # noqa: E402

SCHEMA = "bdgen.review/1"
# the words for a fix, so that two reviewers who mean the same say the same; details go in params (value = the new value)
ACTIONS = ("set_value", "set_dnp", "change_part", "move_part", "rotate_part", "relabel", "fix_mark", "add_text", "remove_area", "reshape_zone",
           "widen", "add_vias", "reroute", "change_schematic", "change_requirement", "change_check", "regenerate", "ask_owner")


def sha(p):
    return hashlib.sha256(open(p, "rb").read()).hexdigest()


def folder(design):
    return os.path.join(design, ".harness", "reviews")


def start(design, role, patterns):
    if not re.fullmatch(r"[a-z][a-z0-9-]*", role):
        raise SystemExit("role: lower-case letters, digits and dashes")
    files = {}
    for pat in patterns:
        hits = [p for p in glob.glob(os.path.join(design, pat), recursive=True) if os.path.isfile(p)]
        if not hits:
            raise SystemExit("no file matches " + pat)
        files.update({os.path.relpath(p, design).replace("\\", "/"): sha(p) for p in hits})
    path = os.path.join(folder(design), role + ".json")
    os.makedirs(folder(design), exist_ok=True)
    rec = {"schema": SCHEMA, "role": role, "reviewer": "", "date": datetime.date.today().isoformat(),
           "files": dict(sorted(files.items())), "checked": [], "findings": [], "not_done": []}
    if os.path.exists(path):
        old = json.load(open(path, encoding="utf-8"))
        rec["previous"] = [{k: f.get(k) for k in ("id", "message", "accepted")} for f in old.get("findings", [])]
    json.dump(rec, open(path, "w", encoding="utf-8"), indent=1, ensure_ascii=False)
    return path


def problems(rec, design, role):
    """What makes the record itself unusable, as sentences."""
    if not isinstance(rec, dict) or rec.get("schema") != SCHEMA:
        return ["schema is not " + SCHEMA]
    out = []
    if not str(rec.get("reviewer", "")).strip():
        out.append("no reviewer named")
    if not rec.get("files"):
        out.append("no files listed: the review is not tied to anything")
    for f, h in (rec.get("files") or {}).items():
        p = os.path.join(design, f)
        if not os.path.isfile(p) or sha(p) != h:
            out.append(f"{f} changed since the review: look again")
    if not rec.get("checked"):
        out.append("nothing listed under checked: silence is not a pass")
    for c in rec.get("checked") or []:
        if not (isinstance(c, dict) and all(len(str(c.get(k, "")).strip()) > 9 for k in ("what", "how", "could_fail"))):
            out.append(f"checked entry without what, how and could_fail: {str(c)[:80]}")
    for f in rec.get("findings") or []:
        if not (isinstance(f, dict) and str(f.get("evidence", "")).strip()):
            out.append(f"finding without evidence: {str(f.get('id') if isinstance(f, dict) else f)[:80]}")
            continue
        odd = [str(x.get("action") if isinstance(x, dict) else x)[:40] for x in f.get("fix") or []
               if not isinstance(x, dict) or x.get("action") not in ACTIONS]
        if odd:
            out.append(f"{f.get('id')}: fix action {', '.join(odd)} is not one of {', '.join(ACTIONS)}")
    return out


def accepted(f):
    a = f.get("accepted") or {}
    return all(str(a.get(k, "")).strip() for k in ("by", "where", "why"))


def same_place(a, b):
    """One file, and the same part, or the same layer within 1 mm, or else the same net (and layer, where both name one)."""
    p, q = a.get("location") or {}, b.get("location") or {}
    if not p.get("file") or p.get("file") != q.get("file"):
        return False
    if p.get("ref") and q.get("ref"):
        return p["ref"] == q["ref"]
    if p.get("layer") and q.get("layer") and p["layer"] != q["layer"]:
        return False
    try:
        return p.get("layer") == q.get("layer") and math.dist((p["x"], p["y"]), (q["x"], q["y"])) <= 1.0
    except (KeyError, TypeError):
        return bool(p.get("net")) and p.get("net") == q.get("net")


def conflict(a, b):
    """Two findings about one place that cannot both be followed: no action in common, or another target value."""
    x, y = ({f["action"]: str(f["params"].get("value", "")).strip() for f in k["fix"]} for k in (a, b))
    both = set(x) & set(y)
    return bool(x and y) and (not both or any(x[k] and y[k] and x[k] != y[k] for k in both))


def join(design, need=()):
    """(violations, joined findings): what blocks, and every finding with the roles that reported it."""
    recs, bad = {}, []
    for p in sorted(glob.glob(os.path.join(folder(design), "*.json"))):
        role = os.path.basename(p)[:-5]
        try:
            rec = json.load(open(p, encoding="utf-8"))
        except ValueError as e:
            rec, errs = None, [f"not readable JSON: {e}"]
        else:
            errs = problems(rec, design, role)
        bad += [make_violation("review.record", f"{role}: {e}", location={"file": f".harness/reviews/{role}.json"}) for e in errs]
        if isinstance(rec, dict):
            recs[role] = rec
    bad += [make_violation("review.missing", f"no review by {r}") for r in need if r not in recs]
    out, rank = [], ["error", "warning", "info"].index
    for role, rec in recs.items():
        good = [f for f in rec.get("findings") or [] if isinstance(f, dict)]
        for raw, f in zip(good, normalize(good, stage="review", criterion=role)):
            f = {**f, "roles": [role], "also": [], "accepted": raw.get("accepted")}
            hit = next((j for j in out if same_place(j, f) and (
                j["id"] == f["id"] or role not in j["roles"] and j["fix"] and f["fix"]) and not conflict(j, f)), None)
            if not hit:
                out.append(f)
                continue
            hit["roles"] = list(dict.fromkeys(hit["roles"] + [role]))
            if f["id"] != hit["id"]:
                hit["also"].append(f["id"])
            if rank(f["severity"]) < rank(hit["severity"]):
                hit.update(severity=f["severity"], message=f["message"], accepted=f["accepted"])
    # two roles, one place, fixes that cannot both be done: neither agent may decide it
    for i, f in enumerate(out):
        for g in out[i + 1:]:
            if set(f["roles"]) != set(g["roles"]) and same_place(f, g) and conflict(f, g):
                say = lambda k: "%s: %s" % (" and ".join(k["roles"]), ", ".join(("%s %s" % (
                    x["action"], x["params"].get("value", ""))).strip() for x in k["fix"]))
                bad.append(make_violation("review.disagreement", "different fixes for one place (%s): %s; %s. The owner decides." % (
                    ", ".join(f"{k} {v}" for k, v in f["location"].items()), say(f), say(g)), location=f["location"]))
    bad += [f for f in out if f["severity"] == "error" and not accepted(f)]
    return bad, out


def markdown(bad, out):
    rows = ["| Severity | Finding | Where | Reported by | State |", "|---|---|---|---|---|"]
    for f in sorted(out, key=lambda f: ["error", "warning", "info"].index(f["severity"])):
        w = ", ".join(f"{k} {v}" for k, v in f["location"].items())
        rows.append("| %s | `%s` %s | %s | %s | %s |" % (f["severity"], " ".join([f["id"]] + f["also"]), f["message"].replace("|", "/"), w, ", ".join(f["roles"]),
                                                         "accepted by the owner" if accepted(f) else "open"))
    extra = [f"- {v['message']}" for v in bad if v["id"].startswith("review.")]
    return "\n".join(rows + ([""] + extra if extra else [])) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=("start", "check", "show"))
    ap.add_argument("role", nargs="?")
    ap.add_argument("--design", default=".")
    ap.add_argument("--files", nargs="+", default=[])
    ap.add_argument("--need", default="")
    ap.add_argument("--json")
    o = ap.parse_args(argv)
    if o.command == "start":
        if not o.role or not o.files:
            ap.error("start needs ROLE and --files")
        print(start(o.design, o.role, o.files))
        return 0
    bad, out = join(o.design, [r for r in o.need.split(",") if r])
    if o.command == "show":
        print(markdown(bad, out), end="")
        return 0
    if o.json:
        json.dump(bad, open(o.json, "w", encoding="utf-8"), indent=1)
    for v in bad:
        print("FAIL ", v["id"], v["message"][:300])
    if not bad and not out and not glob.glob(os.path.join(folder(o.design), "*.json")):
        print("FAIL  no review records at all")
        return 1
    print("%s  %d finding(s), %d blocking" % ("FAIL" if bad else "PASS", len(out), len(bad)))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
