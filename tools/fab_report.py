#!/usr/bin/env python3
"""Write the fab report and the manifest for one board release (standard library only).

    python3 tools/fab_report.py PACKAGE --board BOARD.kicad_pcb --stock PACKAGE/stock_price_<date>.json
        --netcheck PACKAGE/gerber_netcheck.txt
        [--ready fab_ready.json] [--drc DRC_SUMMARY.txt] [--layout-pass REPORT.md] [--quote QUOTE.json]
        [--title "Power board rev A"] [--owner LOGIN] [--vendor JLCPCB]

PACKAGE is the folder tools/fab_outputs.py wrote for one vendor (gerber zip, bom-*.csv, cpl-*.csv, FAB_NOTES.md),
with the stock snapshot from tools/fab_stock.py and the requirements record from tools/fab_requirements.py in it.
Writes into PACKAGE:

  MANIFEST.sha256  sha256 of every file in the package except FAB_REPORT.md, MANIFEST.sha256 and signoff.md:
                   the exact file set a sign-off approves. Its own sha256 is the "manifest digest".
  FAB_REPORT.md    generated (doc header status=generated): board, commit and file hash, every requirement as met,
                   failed (or waived), not yet shown or not applicable, readiness results
                   (fab_ready --json, DRC summary, layout pass report), rules the vendor must confirm, parts
                   availability by bucket with every line that is not PASS, cost with the source and date of each
                   number, the result. Its first line after the header is a machine-readable marker:
                   <!-- fab: board=<path> board_commit=<sha> board_sha256=<sha> manifest=<digest>
                        stock_utc=<time> requirements=met:N,failed:N,waived:N,not_shown:N,not_applicable:N,blank:N
                        result=PASS|FAIL -->
                   which tools/repo_check.py can read.

--netcheck: the output of `tools/gerber_check.py netcheck <gerber zip> --ipc <board>.ipc`, saved in the package (so the
manifest covers it). It rebuilds connectivity from the Gerber copper and the plated drill hits and compares it with the
IPC-D-356 netlist: the check of the files the board house builds from, not of the design database. The result FAILs
on any short, open, pad without copper or undrilled through pad, and when the zip or the netlist it names is not the
one in the package (sha256). Designed shorts through net-tie parts are listed, not failed. Only `--no-netcheck REASON`
skips it, and the reason is printed in the report.

--quote: JSON written by whoever read the quote: {"vendor", "source", "date", "boards", "currency", "pcb",
"assembly", "parts", "shipping", "lead_days", "notes"}; any value may be null. Without it the report says the
bare-board and assembly price is still to be quoted.

Exit 2 when the result is FAIL (an open requirement failure or an incomplete requirements check, a readiness FAIL, a
stock FAIL, a missing or failing Gerber netlist check, or a missing package file), 0 otherwise.
"""
import argparse
import datetime as dt
import glob
import hashlib
import json
import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fab_requirements  # noqa: E402

SKIP = {"FAB_REPORT.md", "MANIFEST.sha256", "signoff.md"}
REQUIRED = [("*-gerbers.zip", "Gerber zip"), ("bom-*.csv", "BOM"), ("cpl-*.csv", "placement file"),
            ("FAB_NOTES.md", "fab notes"), ("stock_price_*.json", "stock and price snapshot")]


def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def git_commit(path):
    d = os.path.dirname(os.path.abspath(path))
    r = subprocess.run(["git", "-C", d, "log", "-1", "--format=%H", "--", os.path.abspath(path)],
                       capture_output=True, text=True)
    return r.stdout.strip() or "uncommitted"


def money(v, cur):
    return "-" if v is None else "%s %.2f" % (cur or "", v)


NETCHECK_SUMMARY = re.compile(r"SUMMARY shorts (\d+), opens (\d+), pads without copper (\d+), undrilled (\d+)")
NETCHECK_INPUT = re.compile(r"INPUT release=(\S+) sha256=([0-9a-f]{64}) ipc=(\S+) sha256=([0-9a-f]{64})")


def netcheck(path, package):
    """(fails, text) for a saved gerber_check.py netcheck output."""
    text = open(path, encoding="utf-8", errors="replace").read()
    fails = []
    m = NETCHECK_SUMMARY.search(text)
    if not m:
        return ["Gerber netlist check: no SUMMARY line in %s" % os.path.basename(path)], text
    shorts, opens, nocu, undrilled = map(int, m.groups())
    for n, what in ((shorts, "short(s)"), (opens, "open(s)"), (nocu, "pad(s) without copper"),
                    (undrilled, "undrilled through pad(s)")):
        if n:
            fails.append("Gerber netlist check: %d %s" % (n, what))
    i = NETCHECK_INPUT.search(text)
    if not i:
        fails.append("Gerber netlist check: no INPUT line, cannot tell which files it checked")
    else:
        for name, digest in ((i.group(1), i.group(2)), (i.group(3), i.group(4))):
            f = os.path.join(package, name)
            if not os.path.isfile(f):
                fails.append("Gerber netlist check ran on %s, which is not in the package" % name)
            elif sha(f) != digest:
                fails.append("Gerber netlist check ran on another %s (sha256 differs): run it again" % name)
    return fails, text


def netcheck_warnings(text):
    """WARN lines of the check (a layer feature it could not read: %IPNEG%, %SR%, an unknown aperture)."""
    return ["Gerber netlist check: " + l[5:].strip() for l in text.splitlines() if l.startswith("WARN")]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("package")
    ap.add_argument("--board", required=True)
    ap.add_argument("--stock", required=True)
    ap.add_argument("--netcheck"); ap.add_argument("--no-netcheck", metavar="REASON")
    ap.add_argument("--ready"); ap.add_argument("--drc"); ap.add_argument("--layout-pass"); ap.add_argument("--quote")
    ap.add_argument("--title"); ap.add_argument("--owner", default="unassigned"); ap.add_argument("--vendor", default="JLCPCB")
    a = ap.parse_args()
    P = a.package
    fails, warns = [], []

    missing = [what for pat, what in REQUIRED if not glob.glob(os.path.join(P, pat))]
    fails += ["package has no %s" % m for m in missing]

    files = sorted(os.path.relpath(p, P).replace(os.sep, "/") for p in glob.glob(os.path.join(P, "**", "*"), recursive=True)
                   if os.path.isfile(p) and os.path.basename(p) not in SKIP)
    with open(os.path.join(P, "MANIFEST.sha256"), "w", encoding="utf-8", newline="\n") as f:
        for rel in files:
            f.write("%s  %s\n" % (sha(os.path.join(P, rel)), rel))
    digest = sha(os.path.join(P, "MANIFEST.sha256"))

    commit, bsha = git_commit(a.board), sha(a.board)
    st = json.load(open(a.stock, encoding="utf-8"))
    S, lines = st["summary"], st["lines"]
    if S["results"]["FAIL"]:
        fails.append("%d BOM line(s) FAIL the stock check" % S["results"]["FAIL"])
    if S["results"]["WARN"]:
        warns.append("%d BOM line(s) WARN in the stock check" % S["results"]["WARN"])

    bad, req = fab_requirements.check(P, a.board)
    fails += ["requirements: %s" % b for b in bad]
    if req:
        n = fab_requirements.counts(req)
        if n["not_shown"]:
            warns.append("%d requirement(s) not yet shown" % n["not_shown"])
        if n["waived"]:
            warns.append("%d failed requirement(s) waived by the owner" % n["waived"])

    ready = json.load(open(a.ready, encoding="utf-8")) if a.ready else None
    if ready is None:
        warns.append("no fab_ready result given (--ready)")
    else:
        fails += ["fab_ready %s: %s" % (r["check"], r["message"]) for r in ready if r["status"] == "FAIL"]
    net_text = None
    if a.netcheck:
        nf, net_text = netcheck(a.netcheck, P)
        fails += nf
        warns += netcheck_warnings(net_text)
    elif a.no_netcheck:
        warns.append("Gerber netlist check skipped: %s" % a.no_netcheck)
    else:
        fails.append("no Gerber netlist check (--netcheck): run tools/gerber_check.py netcheck on the gerber zip and "
                     "the .ipc, save the output in the package")
    quote = json.load(open(a.quote, encoding="utf-8")) if a.quote else None
    result = "FAIL" if fails else "PASS"
    board_rel = os.path.relpath(os.path.abspath(a.board), os.path.abspath(P)).replace(os.sep, "/")

    o = []
    w = o.append
    w('<!-- doc: title="Fab report: %s" status=generated date=%s owner=%s -->' % (
        a.title or os.path.basename(a.board), dt.date.today().isoformat(), a.owner))
    w("<!-- fab: board=%s board_commit=%s board_sha256=%s manifest=%s stock_utc=%s requirements=%s result=%s -->" % (
        board_rel, commit, bsha, digest, S["created_utc"],
        ",".join("%s:%d" % kv for kv in n.items()) if req else "none", result))
    w("# Fab report: %s\n" % (a.title or os.path.basename(a.board)))
    w("Generated by `tools/fab_report.py` on %s UTC. Do not edit: re-run it.\n" % dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M"))
    w("**Result: %s**%s\n" % (result, "" if not fails else " (" + "; ".join(fails) + ")"))
    w("## Release\n")
    w("| Item | Value |\n|---|---|")
    w("| Board file | `%s` |" % board_rel)
    w("| Board commit | `%s` |" % commit)
    w("| Board file sha256 | `%s` |" % bsha)
    w("| Vendor | %s |" % a.vendor)
    w("| Boards | %d (attrition %.0f %%, at least %d extra per passive line) |" % (S["boards"], 100 * S["attrition"], S["attrition_min"]))
    w("| Files (MANIFEST.sha256) | %d |" % len(files))
    w("| Manifest digest | `%s` |" % digest)
    w("| Stock snapshot | `%s`, %s |" % (os.path.basename(a.stock), S["created_utc"]))
    w("\nA sign-off approves this manifest digest. Any change to the board or to a file here changes it, and the sign-off no longer applies.\n")

    w("## Requirements\n")
    if req:
        o.extend(fab_requirements.markdown(req))
    else:
        w("Not checked: no `%s` in the package.\n" % fab_requirements.NAME)

    w("## Readiness\n")
    if ready:
        w("From `fab_ready.py --json`:\n")
        w("| Check | Status | Message |\n|---|---|---|")
        for r in ready:
            w("| %s | %s | %s |" % (r["check"], r["status"], r["message"].replace("|", "/")))
        confirm = [it for r in ready if r["check"] == "rules" and r["status"] == "WARN" for it in r.get("items", [])]
        w("\n**Rules beyond the vendor's file, for the vendor to confirm in writing:** %s\n" % (", ".join(confirm) or "none"))
    else:
        w("No `fab_ready.py --json` result was given.\n")
    if a.drc:
        w("DRC summary (`%s`):\n\n```\n%s\n```\n" % (os.path.basename(a.drc), open(a.drc, encoding="utf-8").read().strip()[:4000]))
    if a.layout_pass:
        w("Layout pass report: `%s`\n" % os.path.relpath(os.path.abspath(a.layout_pass), os.path.abspath(P)).replace(os.sep, "/"))

    w("## Gerber netlist check\n")
    if net_text is not None:
        keep = [l for l in net_text.splitlines()
                if l.startswith(("INPUT", "pads and vias", "ERROR", "WARN", "INFO", "HINT", "SUMMARY"))]
        w("From `tools/gerber_check.py netcheck` (`%s`): connectivity rebuilt from the Gerber copper and plated drill "
          "hits, compared with the IPC-D-356 netlist.\n\n```\n%s\n```\n" % (
              os.path.basename(a.netcheck), "\n".join(keep[:200])))
    elif a.no_netcheck:
        w("Skipped by the person releasing: %s\n" % a.no_netcheck)
    else:
        w("Not run.\n")

    w("## Parts availability\n")
    w("%d lines. Buckets: %s. Results: %d PASS, %d WARN, %d FAIL.\n" % (
        S["lines"], ", ".join("%s %d" % kv for kv in sorted(S["buckets"].items())),
        S["results"]["PASS"], S["results"]["WARN"], S["results"]["FAIL"]))
    w("Sources: JLCPCB parts search (public, no sign-in), DigiKey API v4 and Mouser API v1 for lines JLC cannot fill. "
      "Each line's time is in the snapshot CSV. JLC's API has no Global Sourcing, pre-order or lead-time calls.\n")
    bad = [l for l in lines if l["result"] != "PASS"]
    if bad:
        w("| Result | Bucket | Part number | Refs | Need | JLC stock | DigiKey | Mouser | Flags and notes |\n|---|---|---|---|---|---|---|---|---|")
        for l in sorted(bad, key=lambda l: (l["result"] != "FAIL", l["bucket"])):
            w("| %s | %s | %s | %s | %d | %s | %s | %s | %s |" % (
                l["result"], l["bucket"], l["mpn"], l["refs"], l["need"],
                "-" if l["jlc_stock"] is None else l["jlc_stock"],
                "-" if l["digikey_stock"] is None else "%s%s" % (l["digikey_stock"], " (%s d lead)" % l["digikey_lead_days"] if l["digikey_lead_days"] else ""),
                "-" if l["mouser_stock"] is None else "%s%s" % (l["mouser_stock"], " (%s d lead)" % l["mouser_lead_days"] if l["mouser_lead_days"] else ""),
                (l["flags"] + " " + l["notes"]).strip().replace("|", "/")))
        w("")
    else:
        w("Every line PASSes.\n")

    w("## Cost\n")
    w("| Item | Amount | Source |\n|---|---|---|")
    for cur, v in S["parts_cost"].items():
        w("| Parts, all boards (%d line(s) without a price) | %s | stock snapshot %s |" % (S["no_price_lines"], money(v, cur), S["created_utc"]))
    w("| JLC extended-library lines (each carries a loading fee) | %d | stock snapshot |" % S["jlc_extended_lines"])
    if quote:
        cur = quote.get("currency")
        for k, label in (("pcb", "Bare boards"), ("assembly", "Assembly"), ("parts", "Parts (quote)"), ("shipping", "Shipping")):
            if k in quote:
                w("| %s | %s | %s, %s |" % (label, money(quote.get(k), cur), quote.get("source", "?"), quote.get("date", "?")))
        tot = sum(quote.get(k) or 0 for k in ("pcb", "assembly", "parts", "shipping"))
        w("| Total quoted | %s | |" % money(tot, cur))
        if quote.get("boards"):
            w("| Per board | %s | |" % money(tot / quote["boards"], cur))
        if quote.get("lead_days"):
            w("| Lead time | %s days | %s |" % (quote["lead_days"], quote.get("source", "")))
        if quote.get("notes"):
            w("\nQuote notes: %s" % quote["notes"])
    else:
        w("| Bare boards and assembly | to be quoted | none yet: add `--quote` |")
    w("")

    w("## Files\n")
    w("Every file below is in `MANIFEST.sha256`.\n")
    for rel in files:
        w("- `%s`" % rel)
    w("")
    if warns:
        w("## Warnings\n")
        for x in warns:
            w("- " + x)
        w("")
    open(os.path.join(P, "FAB_REPORT.md"), "w", encoding="utf-8", newline="\n").write("\n".join(o) + "\n")
    print("FAB_REPORT.md: %s; manifest %s (%d files)" % (result, digest[:12], len(files)))
    for x in fails:
        print("FAIL", x)
    for x in warns:
        print("WARN", x)
    return 2 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
