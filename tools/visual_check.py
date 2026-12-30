"""The visual check of a board: pictures to look at, and a record that ties what was seen to the exact board file.

    python3 tools/visual_check.py plot  BOARD.kicad_pcb OUT_DIR   # pictures, and a blank record beside the board
    python3 tools/visual_check.py check BOARD.kicad_pcb           # is the record complete, current and clean?

DRC and the route metrics count things. They do not see a board: tracks that wander, lone diagonals across empty
board, parts scattered, a designator beside the wrong part, a connector facing inwards. Someone, a person or an AI
agent that can read images, has to look, and the record has to show that they did.

`plot` writes one PNG per copper layer (the pads, tracks and pours of that layer with the board outline) and the top
and bottom 3D renders, then `BOARD.visual.json` with every item of ITEMS blank. The reviewer opens EVERY picture,
zooms where it is dense, and fills in for each item:

    result    pass | concern | fail
    note      what was seen, with places (parts, nets, layers). "OK" is not a note.
    accepted  only for a concern: {"by": who, "where": link or document}. The board's owner accepts, not the reviewer.

and `reviewer` and `date`. `check` fails on a missing record, a record for another version of the board file (SHA-256),
a missing item, result or note, any `fail`, and any `concern` the owner has not accepted. A record is never carried
over to a changed board: run `plot` again and look again (the old notes are kept in the new record as `previous`).

Plain Python; kicad-cli on PATH, and PyMuPDF to turn the layer plots into PNG. Exit 0 when the check passes, 2 if not.
"""
import datetime
import hashlib
import json
import os
import subprocess
import sys

ITEMS = {
    "routing": "Signal tracks run in groups with a clear direction per layer. No lone long diagonals across open board, "
               "no tracks that loop or wander, no layer changes without a reason.",
    "power": "Every high-current path is short and wide from end to end: no neck beside a pin or via, solid pad joints, "
             "enough vias where it changes layer.",
    "loops": "Switching loops, gate loops and sense pairs are tight, and nothing sensitive runs beside a switching node.",
    "planes": "Planes are whole: no slot cut by a row of vias or a track, no island, no return path forced round a gap.",
    "placement": "Parts sit in functional blocks, aligned, close to what they serve. Nothing is scattered or stranded.",
    "assembly": "In the 3D views no bodies touch or overhang, every part is on its side, connectors face out, and there is "
                "room to solder, probe and plug in.",
    "polarity": "Pin 1 and polarity marks are visible, and agree with the part and the net on each polarised part.",
    "silkscreen": "Each designator is readable and clearly belongs to its own part. Board name and revision are present.",
    "mechanical": "Mounting holes, keep-outs, edge clearances, fiducials and test points are where they are needed.",
    "overall": "An experienced designer would take the board for a finished, hand-drawn layout.",
}
RESULTS = ("pass", "concern", "fail")


def record_path(board):
    return os.path.splitext(board)[0] + ".visual.json"


def sha(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


def blank(board, images):
    return {"board": os.path.basename(board), "sha256": sha(board), "reviewer": "", "date": "", "images": images,
            "items": {k: {"look_for": v, "result": "", "note": ""} for k, v in ITEMS.items()}}


def findings(record, board):
    """What stops the record from passing, as a list of sentences; empty when the visual check passes."""
    out = []
    if record.get("sha256") != sha(board):
        return ["the record is for another version of the board file: plot and look again"]
    if not record.get("images"):
        out.append("no pictures are listed")
    for k in ("reviewer", "date"):
        if not str(record.get(k, "")).strip():
            out.append("no %s" % k)
    for k in ITEMS:
        it = record.get("items", {}).get(k)
        if not it or it.get("result") not in RESULTS:
            out.append("%s: not looked at" % k)
            continue
        if len(str(it.get("note", "")).strip()) < 15:
            out.append("%s: the note does not say what was seen" % k)
        if it["result"] == "fail":
            out.append("%s: fail: %s" % (k, it.get("note", "")))
        elif it["result"] == "concern":
            acc = it.get("accepted") or {}
            if not (acc.get("by") and acc.get("where")):
                out.append("%s: concern not accepted by the owner: %s" % (k, it.get("note", "")))
    return out


def check(board, path=None):
    """(findings, record or None) for a board file and its record."""
    path = path or record_path(board)
    if not os.path.exists(path):
        return ["no visual check: run tools/visual_check.py plot, look at every picture and fill in the record"], None
    try:
        rec = json.load(open(path, encoding="utf-8"))
    except ValueError as e:
        return ["the record is not readable JSON: %s" % e], None
    return findings(rec, board), rec


def _run(cmd):
    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode:
        sys.exit("failed: %s\n%s" % (" ".join(cmd), (p.stderr or p.stdout)[-600:]))


def plot(board, out):
    import re
    import pymupdf as fitz
    os.makedirs(out, exist_ok=True)
    head = open(board, encoding="utf-8").read(20000)
    layers = re.findall(r'\(\d+ "([^"]+\.Cu)"', head)
    names = []
    for l in layers:
        pdf = os.path.join(out, l + ".pdf")
        _run(["kicad-cli", "pcb", "export", "pdf", "--mode-single", "--layers", l + ",Edge.Cuts", "--output", pdf, board])
        doc = fitz.open(pdf)
        page = doc[0]
        boxes = [d["rect"] for d in page.get_drawings()]
        clip = fitz.Rect(min(r.x0 for r in boxes), min(r.y0 for r in boxes), max(r.x1 for r in boxes),
                         max(r.y1 for r in boxes)) + (-6, -6, 6, 6)
        z = 2400 / clip.width
        page.get_pixmap(matrix=fitz.Matrix(z, z), clip=clip).save(os.path.join(out, l + ".png"))
        doc.close()                     # Windows does not delete a file that is still open
        os.remove(pdf)
        names.append(l + ".png")
    for side in ("top", "bottom"):
        _run(["kicad-cli", "pcb", "render", "--side", side, "--width", "2400", "--height", "1800", "--output",
              os.path.join(out, side + ".png"), board])
        names.append(side + ".png")
    rec, path = blank(board, names), record_path(board)
    if os.path.exists(path):
        old = json.load(open(path, encoding="utf-8"))
        if old.get("sha256") == rec["sha256"]:
            print("record for this board file already there, left as it is: " + path)
            return names
        rec["previous"] = {k: {f: v.get(f, "") for f in ("result", "note")} for k, v in old.get("items", {}).items()}
    json.dump(rec, open(path, "w", encoding="utf-8"), indent=1, ensure_ascii=False)
    print("look at every picture in %s, then fill in %s" % (out, path))
    return names


def main(argv):
    if len(argv) == 3 and argv[0] == "plot":
        plot(argv[1], argv[2])
        return 0
    if len(argv) == 2 and argv[0] == "check":
        bad, _ = check(argv[1])
        print("\n".join("FAIL  " + b for b in bad) or "PASS  visual check complete and current")
        return 2 if bad else 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
