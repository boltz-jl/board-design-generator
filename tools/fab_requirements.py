#!/usr/bin/env python3
"""The requirements check of a fab release: every requirement of the unit, with a result, before a board is ordered.

    python3 tools/fab_requirements.py draft PACKAGE --board BOARD.kicad_pcb --requirements REQ.md [REQ2.md ...]
    python3 tools/fab_requirements.py check PACKAGE --board BOARD.kicad_pcb

DRC, the visual check and the stock check say the board can be built. None of them says it is the right board. This
one puts each requirement beside what shows that this board, with this BOM, meets it.

`draft` reads every requirement from the Markdown files and writes PACKAGE/requirements_check.json with one item per
requirement and the results blank. The reviewer, a person or an AI agent, fills in `reviewer`, `date`, and per item:

    result    met | failed | not_shown | not_applicable
    basis     only for met: analysis | simulation | inspection | test (test = measured on hardware)
    evidence  only for met: the file and section, or link, that shows it
    note      failed: the value found against the limit. not_shown: what will show it, and when.
              not_applicable: why the requirement does not concern this board.
    waived    only for failed: {"by": who, "date": when, "where": link, "reason": why}. The board's owner waives, never
              the reviewer.

`check` fails on a missing or incomplete record, a record for another board file, BOM or requirements file, and any
failed item without a waiver. `not_shown` does not block: it is listed in the report, for whoever signs to see.
tools/fab_report.py runs the same check and prints the table in FAB_REPORT.md.

Run `draft` again after any change. A result is kept only where it still holds: the requirement's text, the board and
the BOM are unchanged (not_applicable: the text is unchanged). Otherwise the item is blank again, with the old result
under `previous`. A waiver is kept only with its result.

Requirements are found in tables whose first column is "ID" and which have a column starting "Requirement", and under
headings that start with an ID ("### R4 Title"), where each "- **R4.a** ..." bullet is an item of its own. A table
headed "Proposed requirement" is not read. A row it cannot read, or an ID defined twice, stops it: nothing is skipped
silently.

Standard library only. Exit 0 when the check passes, 2 if not.
"""
import argparse
import glob
import hashlib
import json
import os
import re
import sys

NAME = "requirements_check.json"
RESULTS = ("met", "failed", "not_shown", "not_applicable")
BASES = ("analysis", "simulation", "inspection", "test")
WAIVER = ("by", "date", "where", "reason")
FIELDS = ("result", "basis", "evidence", "note", "waived")
ID = r"[A-Z][A-Z0-9]*(?:-[A-Z]+)*-?\d+[a-z]?"
HEADING = re.compile(r"^(#+)\s+\**(%s)\**[\s:.]+(\S.*)$" % ID)
BULLET = re.compile(r"^\s*[-*]\s+\*\*(%s\.[a-z0-9]+)\*\*\s*(.*)$" % ID)


def sha(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def split_row(line):
    cells = re.split(r"(?<!\\)\|(?=(?:[^`]*`[^`]*`)*[^`]*$)", line.strip().strip("|"))
    return [c.strip() for c in cells]


def requirements(path):
    """{ID: text} of one Markdown requirements file, in file order. ValueError on what it cannot read safely."""
    lines = open(path, encoding="utf-8").read().splitlines()
    out = {}

    def add(rid, text):
        if rid in out:
            raise ValueError("%s: %s is defined twice" % (path, rid))
        out[rid] = " ".join(text.split())

    i = 0
    while i < len(lines):
        m = HEADING.match(lines[i])
        if m:
            end = next((k for k in range(i + 1, len(lines)) if lines[k].startswith("#")), len(lines))
            own, subs, cur = [], [], None
            for line in lines[i + 1:end]:
                b = BULLET.match(line)
                if b:
                    cur = [b.group(1), [b.group(2)]]
                    subs.append(cur)
                elif cur and line.startswith((" ", "\t")):
                    cur[1].append(line)
                else:
                    cur = None
                    own.append(line)
            own = " ".join(own)
            if not subs or re.search(r"\bshall\b", own):
                add(m.group(2), m.group(3) + ": " + own)
            for rid, text in subs:
                add(rid, " ".join(text))
            i = end
            continue
        if lines[i].lstrip().startswith("|") and i + 1 < len(lines) and re.match(r"^\s*\|[\s:|-]*-[\s:|-]*$", lines[i + 1]):
            head = [h.strip("* ").lower() for h in split_row(lines[i])]
            col = next((k for k, h in enumerate(head) if h.startswith("requirement")), None)
            use = head[0] == "id" and col is not None
            i += 2
            while i < len(lines) and lines[i].lstrip().startswith("|"):
                if use:
                    row = split_row(lines[i])
                    rid = row[0].strip("*`~ ")
                    if not re.fullmatch(ID + r"(?:\.\." + ID + ")?", rid) or len(row) <= col:
                        raise ValueError("%s line %d: cannot read a requirement from this row: %s" % (path, i + 1, lines[i][:80]))
                    add(rid, row[col])
                i += 1
            continue
        i += 1
    if not out:
        raise ValueError("%s: no requirements found" % path)
    return out


def boms(package):
    return {os.path.basename(p): sha(p) for p in sorted(glob.glob(os.path.join(package, "bom-*.csv")))}


def rel(path, package):
    return os.path.relpath(os.path.abspath(path), os.path.abspath(package)).replace(os.sep, "/")


def draft(package, board, files):
    """Write the record, keeping the results that still hold. Returns (record, number of blank items)."""
    path = os.path.join(package, NAME)
    old = json.load(open(path, encoding="utf-8")) if os.path.exists(path) else {}
    rec = {"board": {"path": rel(board, package), "sha256": sha(board)}, "bom": boms(package),
           "requirements": [{"path": rel(f, package), "sha256": sha(f)} for f in files],
           "reviewer": "", "date": "", "items": {}}
    if not rec["bom"]:
        raise ValueError("no bom-*.csv in %s: run fab_outputs.py first" % package)
    same = old.get("board", {}).get("sha256") == rec["board"]["sha256"] and old.get("bom") == rec["bom"]
    for f in files:
        for rid, text in requirements(f).items():
            if rid in rec["items"]:
                raise ValueError("%s is defined in more than one requirements file" % rid)
            it = {"text": text, "result": "", "basis": "", "evidence": "", "note": ""}
            was = old.get("items", {}).get(rid, {})
            had = {k: was[k] for k in FIELDS if was.get(k)}
            if had.get("result"):
                if was.get("text") == text and (same or had["result"] == "not_applicable"):
                    it.update(had)
                else:
                    it["previous"] = had
            elif was.get("previous"):
                it["previous"] = was["previous"]
            rec["items"][rid] = it
    blank = sum(not it["result"] for it in rec["items"].values())
    if old and not blank:
        rec["reviewer"], rec["date"] = old.get("reviewer", ""), old.get("date", "")
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(rec, f, indent=1, ensure_ascii=False)
        f.write("\n")
    return rec, blank


def findings(rec, package, board):
    """What stops the release, as a list of sentences; empty when the requirements check passes."""
    out = []
    if rec.get("board", {}).get("sha256") != sha(board):
        out.append("the record is for another version of the board file: run draft again")
    if rec.get("bom") != boms(package):
        out.append("the BOM changed since the requirements were checked: run draft again")
    items = rec.get("items", {})
    want = {}
    if not rec.get("requirements"):
        out.append("the record names no requirements file")
    for src in rec.get("requirements", []):
        p = os.path.join(package, src["path"])
        try:
            want.update(requirements(p))
        except (OSError, ValueError) as e:
            out.append("requirements not readable: %s" % e)
            continue
        if sha(p) != src["sha256"]:
            out.append("%s changed since the check: run draft again" % src["path"])
    missing = [r for r in want if r not in items]
    if missing:
        out.append("requirements without an item: %s" % ", ".join(missing))
    for k in ("reviewer", "date"):
        if not str(rec.get(k, "")).strip():
            out.append("no %s" % k)
    blank = [r for r, it in items.items() if it.get("result") not in RESULTS]
    if blank:
        out.append("%d requirement(s) without a result: %s" % (len(blank), ", ".join(blank)))
    for rid, it in items.items():
        res, note = it.get("result"), str(it.get("note", "")).strip()
        if res == "met":
            if it.get("basis") not in BASES:
                out.append("%s: met, but the basis is not one of %s" % (rid, ", ".join(BASES)))
            if not str(it.get("evidence", "")).strip():
                out.append("%s: met, but no evidence is named" % rid)
        elif res in RESULTS and len(note) < 15:
            out.append("%s: %s, but the note does not say why" % (rid, res.replace("_", " ")))
        w = it.get("waived")
        if res == "failed" and not w:
            out.append("%s: failed and not waived: %s" % (rid, note))
        elif res == "failed" and not (isinstance(w, dict) and all(str(w.get(k, "")).strip() for k in WAIVER)):
            out.append("%s: the waiver must name %s" % (rid, ", ".join(WAIVER)))
        elif w and res != "failed":
            out.append("%s: waived, but not failed" % rid)
    return out


def check(package, board):
    """(findings, record or None) for a release package."""
    path = os.path.join(package, NAME)
    if not os.path.exists(path):
        return ["no requirements check: run tools/fab_requirements.py draft and give every requirement a result"], None
    try:
        rec = json.load(open(path, encoding="utf-8"))
    except ValueError as e:
        return ["%s is not readable JSON: %s" % (NAME, e)], None
    return findings(rec, package, board), rec


def counts(rec):
    """{'met': n, 'failed': n (open), 'waived': n, 'not_shown': n, 'not_applicable': n, 'blank': n}"""
    c = dict.fromkeys(("met", "failed", "waived", "not_shown", "not_applicable", "blank"), 0)
    for it in rec["items"].values():
        r = it.get("result")
        c["waived" if r == "failed" and it.get("waived") else r if r in RESULTS else "blank"] += 1
    return c


def markdown(rec):
    """The requirements section of the report, as lines."""
    def cell(s, n=None):
        s = " ".join(str(s).split()).replace("|", "/")
        return s if n is None or len(s) <= n else s[:n].rsplit(" ", 1)[0] + " ..."

    c = counts(rec)
    out = ["%d requirements from %s: **%d met, %d failed, %d failed and waived, %d not yet shown**, %d not applicable to "
           "this board%s. Checked by %s on %s; full text and results in `%s`.\n" % (
               len(rec["items"]), ", ".join("`%s`" % s["path"] for s in rec["requirements"]), c["met"], c["failed"],
               c["waived"], c["not_shown"], c["not_applicable"], ", %d without a result" % c["blank"] if c["blank"] else "",
               rec.get("reviewer") or "nobody", rec.get("date") or "no date", NAME)]
    rows = {k: [(r, it) for r, it in rec["items"].items() if it.get("result") == k] for k in RESULTS}
    if rows["failed"] or rows["not_shown"] or rows["met"]:
        out.append("| ID | Requirement | Result | Shown by, or what is missing |\n|---|---|---|---|")
        for k in ("failed", "not_shown", "met"):
            for rid, it in rows[k]:
                res, why = k.replace("_", " "), cell(it.get("note", ""))
                if k == "met":
                    res = "met (%s)" % it.get("basis")
                    why = cell(it.get("evidence", "")) + (". " + why if why else "")
                w = it.get("waived")
                if k == "failed":
                    res = "**failed, waived**" if w else "**FAILED**"
                    if isinstance(w, dict):
                        why += ". Waived by %s on %s: %s (%s)" % tuple(cell(w.get(x, "?")) for x in ("by", "date", "reason", "where"))
                out.append("| %s | %s | %s | %s |" % (rid, cell(it["text"], 140), res, why))
        out.append("")
    if rows["not_applicable"]:
        out.append("Not applicable to this board:\n\n| ID | Why |\n|---|---|")
        out += ["| %s | %s |" % (rid, cell(it.get("note", ""))) for rid, it in rows["not_applicable"]]
        out.append("")
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=("draft", "check"))
    ap.add_argument("package")
    ap.add_argument("--board", required=True)
    ap.add_argument("--requirements", nargs="+", default=[])
    a = ap.parse_args(argv)
    if a.command == "draft":
        if not a.requirements:
            ap.error("draft needs --requirements")
        try:
            rec, blank = draft(a.package, a.board, a.requirements)
        except ValueError as e:
            print("FAIL  %s" % e)
            return 2
        print("%s: %d requirements, %d to fill in" % (os.path.join(a.package, NAME), len(rec["items"]), blank))
        return 0
    bad, rec = check(a.package, a.board)
    for b in bad:
        print("FAIL  " + b)
    if rec:
        print(", ".join("%s %d" % (k.replace("_", " "), v) for k, v in counts(rec).items()))
    if not bad:
        print("PASS  requirements check complete, no open failure")
    return 2 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
