"""tools/fab_stock.py (classification, offline), tools/fab_requirements.py and tools/fab_report.py (report and manifest)
on synthetic data."""
import importlib.util
import json
import subprocess
import sys
import types
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1] / "tools"
spec = importlib.util.spec_from_file_location("fab_stock", TOOLS / "fab_stock.py")
fs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fs)
spec = importlib.util.spec_from_file_location("fab_requirements", TOOLS / "fab_requirements.py")
fq = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fq)

A = types.SimpleNamespace(thin=2.0, max_lead_days=30, alt={})
ROW = {"refs": ["U1"], "qty": 1, "mpn": "ABC123-TR", "maker": "M", "lcsc": "C1", "value": "", "footprint": "", "need": 6}


def j(stock, mpn="ABC123-TR", found=True, **kw):
    return {"source": "jlc", "checked": "t", "found": found, "code": "C1", "mpn": mpn, "stock": stock,
            "breaks": [(1, 0.5), (100, 0.4)], "currency": "USD", "library": "expand", **kw}


def d(stock, lead=None, found=True, cur="USD", life="Active"):
    return {"source": "dist", "checked": "t", "found": found, "stock": stock, "lead_days": lead,
            "breaks": [(1, 1.0)], "currency": cur, "lifecycle": life}


def test_same_pn():
    assert fs.same_pn("LTC7891RUFDM#PBF", "LTC7891RUFDM#TRPBF")
    assert fs.same_pn("2.54-2*5P2.54 mm pitch header", "2.54-2*5P")
    assert not fs.same_pn("RC0402FR-0710KL", "RC0402FR-0710RL")


def test_buckets_and_results():
    r = fs.assess(ROW, A, j(1000), None, None)
    assert (r["bucket"], r["result"], r["source_used"], r["unit_price"]) == ("jlc_stock", "PASS", "JLC", 0.5)
    r = fs.assess(ROW, A, j(2), d(100), d(0, found=False))
    assert (r["bucket"], r["result"], r["source_used"]) == ("global_sourcing", "WARN", "DigiKey")
    assert "single_source" in r["flags"]
    r = fs.assess(ROW, A, j(0), d(0, lead=180), d(0, found=False))
    assert (r["bucket"], r["result"]) == ("lead_time", "FAIL") and "long_lead" in r["flags"]
    r = fs.assess(ROW, A, {"source": "jlc", "checked": "t", "found": False}, d(0, found=False), d(0, found=False))
    assert (r["bucket"], r["result"]) == ("not_found", "FAIL")
    r = fs.assess(ROW, A, j(1000, mpn="OTHER99", lcsc_mismatch=True), None, None)
    assert r["result"] == "FAIL" and "lcsc_mismatch" in r["flags"]


def test_alternate_turns_fail_into_warn():
    a = types.SimpleNamespace(thin=2.0, max_lead_days=30, alt={fs.norm("ABC123-TR"): {"Alt MPN": "ABC124", "Note": "ok"}})
    r = fs.assess(ROW, a, j(0), d(0, lead=180), d(0, found=False))
    assert r["result"] == "WARN" and "ABC124" in r["notes"]


def test_usd_preferred_over_other_currency():
    r = fs.assess(ROW, A, j(0), d(100, cur="USD"), {**d(100, cur="SGD"), "breaks": [(1, 0.01)]})
    assert r["source_used"] == "DigiKey" and r["currency"] == "USD"


def test_report_and_manifest(tmp_path):
    pkg = tmp_path / "pkg"; pkg.mkdir()
    for n in ("b-gerbers.zip", "bom-jlc.csv", "cpl-jlc.csv", "FAB_NOTES.md"):
        (pkg / n).write_text(n)
    board = tmp_path / "b.kicad_pcb"; board.write_text("(kicad_pcb)")
    line = fs.assess(ROW, A, j(0), d(0, lead=180), d(0, found=False))
    stock = {"summary": {"created_utc": "2026-01-01T00:00:00Z", "boards": 5, "attrition": 0.1, "attrition_min": 5,
                         "lines": 1, "buckets": {"lead_time": 1}, "results": {"PASS": 0, "WARN": 0, "FAIL": 1},
                         "jlc_extended_lines": 0, "parts_cost": {}, "no_price_lines": 1}, "lines": [line]}
    (pkg / "stock_price_2026-01-01.json").write_text(json.dumps(stock))
    r = subprocess.run([sys.executable, "-I", str(TOOLS / "fab_report.py"), str(pkg), "--board", str(board),
                        "--stock", str(pkg / "stock_price_2026-01-01.json")], capture_output=True, text=True)
    assert r.returncode == 2, r.stdout + r.stderr
    rep = (pkg / "FAB_REPORT.md").read_text()
    assert "result=FAIL" in rep and "ABC123-TR" in rep and "status=generated" in rep
    man = (pkg / "MANIFEST.sha256").read_text().splitlines()
    assert len(man) == 5 and not any("FAB_REPORT" in m for m in man)
    assert "requirements=none" in rep and "no requirements check" in rep


REQ = """# Unit
| ID | Requirement | Verification |
|---|---|---|
| X-01 | Parts run at <= 60 % of rated power. | A |
| X-02 | The bus link is `A|B`. | T |

| ID | Proposed requirement |
|---|---|
| X-09 | Not agreed yet. |

### R4 Commands
The unit shall refuse a bad command.
- **R4.a** It shall log it
  in the event log.
- *Rationale.* None.
"""


def package(tmp_path):
    pkg = tmp_path / "pkg"; pkg.mkdir()
    for n in ("b-gerbers.zip", "bom-jlc.csv", "cpl-jlc.csv", "FAB_NOTES.md"):
        (pkg / n).write_text(n)
    board = tmp_path / "b.kicad_pcb"; board.write_text("(kicad_pcb)")
    req = tmp_path / "req.md"; req.write_text(REQ)
    return pkg, board, req


def fill(pkg, **items):
    p = pkg / fq.NAME
    rec = json.loads(p.read_text())
    rec.update(reviewer="R", date="2026-01-01")
    for rid, it in rec["items"].items():
        it.update(items.get(rid.replace("-", "_").replace(".", "_"),
                            {"result": "met", "basis": "analysis", "evidence": "calc.md section 2"}))
    p.write_text(json.dumps(rec))


FAILED = {"result": "failed", "note": "R1 runs at 73 % of its rating"}
WAIVED = {**FAILED, "waived": {"by": "owner", "date": "2026-01-01", "where": "PR 1", "reason": "bench board only"}}


def test_requirements_are_all_read(tmp_path):
    _, _, req = package(tmp_path)
    r = fq.requirements(str(req))
    assert list(r) == ["X-01", "X-02", "R4", "R4.a"]
    assert r["X-02"] == "The bus link is `A|B`." and r["R4.a"] == "It shall log it in the event log."
    for bad in ("| X-01 | twice | A |", "| see note | unreadable | A |"):
        req.write_text(REQ.replace("| X-02 | The bus link is `A|B`. | T |", bad))
        try:
            fq.requirements(str(req))
        except ValueError:
            continue
        raise AssertionError("read without complaint: " + bad)


def test_requirements_check_blocks_open_failures(tmp_path):
    pkg, board, req = package(tmp_path)
    assert fq.check(str(pkg), str(board))[0]                       # no record
    assert fq.draft(str(pkg), str(board), [str(req)])[1] == 4
    assert any("without a result" in b for b in fq.check(str(pkg), str(board))[0])
    fill(pkg)
    assert fq.check(str(pkg), str(board))[0] == []
    fill(pkg, X_02={"result": "not_shown", "note": "bench test at bring-up"})
    assert fq.check(str(pkg), str(board))[0] == []                 # listed, does not block
    for bad in (FAILED, {**WAIVED, "waived": {"by": "owner"}}, {"result": "met", "basis": "analysis", "evidence": ""},
                {"result": "met", "basis": "hope", "evidence": "x"}, {"result": "not_applicable", "note": "no"}):
        fq.draft(str(pkg), str(board), [str(req)])
        rec = json.loads((pkg / fq.NAME).read_text())
        rec["items"]["X-01"] = {"text": rec["items"]["X-01"]["text"], **bad}
        (pkg / fq.NAME).write_text(json.dumps(rec))
        assert any(b.startswith("X-01") for b in fq.check(str(pkg), str(board))[0]), bad
    fill(pkg, X_01=WAIVED)
    found, rec = fq.check(str(pkg), str(board))
    assert found == [] and fq.counts(rec)["waived"] == 1 and "failed, waived" in "\n".join(fq.markdown(rec))


def test_requirements_results_do_not_outlive_a_change(tmp_path):
    pkg, board, req = package(tmp_path)
    fq.draft(str(pkg), str(board), [str(req)])
    fill(pkg, X_01=WAIVED, X_02={"result": "not_applicable", "note": "no bus link on this board"})
    req.write_text(REQ.replace("60 %", "50 %"))                    # one requirement changed: only it is blank
    assert any("changed since" in b for b in fq.check(str(pkg), str(board))[0])
    rec, blank = fq.draft(str(pkg), str(board), [str(req)])
    assert blank == 1 and "waived" not in rec["items"]["X-01"] and rec["items"]["X-01"]["previous"]["waived"]
    fill(pkg, X_02={"result": "not_applicable", "note": "no bus link on this board"})
    (pkg / "bom-jlc.csv").write_text("another part")               # BOM changed: only not_applicable is kept
    assert any("BOM changed" in b for b in fq.check(str(pkg), str(board))[0])
    rec, blank = fq.draft(str(pkg), str(board), [str(req)])
    assert blank == 3 and rec["items"]["X-02"]["result"] == "not_applicable" and rec["reviewer"] == ""


def test_report_carries_the_requirements(tmp_path):
    pkg, board, req = package(tmp_path)
    stock = {"summary": {"created_utc": "2026-01-01T00:00:00Z", "boards": 5, "attrition": 0.1, "attrition_min": 5,
                         "lines": 0, "buckets": {}, "results": {"PASS": 0, "WARN": 0, "FAIL": 0},
                         "jlc_extended_lines": 0, "parts_cost": {}, "no_price_lines": 0}, "lines": []}
    (pkg / "stock_price_2026-01-01.json").write_text(json.dumps(stock))
    fq.draft(str(pkg), str(board), [str(req)])
    for x01, code, want in ((FAILED, 2, "failed:1,waived:0"), (WAIVED, 0, "failed:0,waived:1")):
        fill(pkg, X_01=x01)
        r = subprocess.run([sys.executable, "-I", str(TOOLS / "fab_report.py"), str(pkg), "--board", str(board),
                            "--stock", str(pkg / "stock_price_2026-01-01.json"), "--no-netcheck", "not under test"],
                           capture_output=True, text=True)
        rep = (pkg / "FAB_REPORT.md").read_text()
        assert r.returncode == code and want in rep and "73 % of its rating" in rep, r.stdout + r.stderr
    assert fq.NAME in (pkg / "MANIFEST.sha256").read_text()


def _netcheck_package(tmp_path):
    pkg = tmp_path / "pkg"; pkg.mkdir()
    for n in ("b-gerbers.zip", "bom-jlc.csv", "cpl-jlc.csv", "FAB_NOTES.md", "b.ipc"):
        (pkg / n).write_text(n)
    board = tmp_path / "b.kicad_pcb"; board.write_text("(kicad_pcb)")
    stock = {"summary": {"created_utc": "2026-01-01T00:00:00Z", "boards": 5, "attrition": 0.1, "attrition_min": 5,
                         "lines": 0, "buckets": {}, "results": {"PASS": 0, "WARN": 0, "FAIL": 0},
                         "jlc_extended_lines": 0, "parts_cost": {}, "no_price_lines": 0}, "lines": []}
    (pkg / "stock_price_2026-01-01.json").write_text(json.dumps(stock))
    return pkg, board


def _sha(p):
    import hashlib
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _report(pkg, board, *extra):
    r = subprocess.run([sys.executable, "-I", str(TOOLS / "fab_report.py"), str(pkg), "--board", str(board),
                        "--stock", str(pkg / "stock_price_2026-01-01.json"), *extra], capture_output=True, text=True)
    return r.returncode, (pkg / "FAB_REPORT.md").read_text()


def test_report_needs_a_matching_gerber_netcheck(tmp_path):
    pkg, board = _netcheck_package(tmp_path)
    code, rep = _report(pkg, board)                                       # not run: FAIL
    assert code == 2 and "no Gerber netlist check" in rep           # (the package also has no requirements check)
    inp = "INPUT release=b-gerbers.zip sha256=%s ipc=b.ipc sha256=%s" % (_sha(pkg / "b-gerbers.zip"), _sha(pkg / "b.ipc"))
    nc = pkg / "gerber_netcheck.txt"
    nc.write_text(inp + "\nINFO  NET_TIE GND / AGND (joined only through net-tie parts in this island)\n"
                  "SUMMARY shorts 0, opens 0, pads without copper 0, undrilled 0, net ties 1\n")
    code, rep = _report(pkg, board, "--netcheck", str(nc))
    assert "Gerber netlist check" not in rep.split("## Release")[0] and "NET_TIE GND / AGND" in rep, rep
    assert "gerber_netcheck.txt" in (pkg / "MANIFEST.sha256").read_text()
    nc.write_text(inp + "\nWARN  b-F_Cu.gbr: negative image polarity (%IPNEG%) not supported\n"
                  "SUMMARY shorts 0, opens 0, pads without copper 0, undrilled 0\n")
    code, rep = _report(pkg, board, "--netcheck", str(nc))
    assert "Gerber netlist check: b-F_Cu.gbr: negative image polarity" in rep     # a reading problem is not hidden
    nc.write_text(inp + "\nERROR SHORT A: R1-1 / B: R1-2\nSUMMARY shorts 1, opens 0, pads without copper 0, undrilled 0\n")
    code, rep = _report(pkg, board, "--netcheck", str(nc))
    assert code == 2 and "Gerber netlist check: 1 short(s)" in rep
    nc.write_text(inp + "\nSUMMARY shorts 0, opens 0, pads without copper 0, undrilled 0\n")
    (pkg / "b-gerbers.zip").write_text("re-exported")                    # the zip changed after the check
    code, rep = _report(pkg, board, "--netcheck", str(nc))
    assert code == 2 and "ran on another b-gerbers.zip" in rep
    code, rep = _report(pkg, board, "--no-netcheck", "vendor runs its own E-test")
    assert "Gerber netlist check" not in rep.split("## Release")[0]
    assert "Skipped by the person releasing: vendor runs its own E-test" in rep
