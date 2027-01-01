"""bdgen/eda.py (which program runs DRC and ERC) and the rule that stage gates always run KiCad. No EDA install needed:
the CLIs are stand-in scripts."""
import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("bdgen_eda", ROOT / "bdgen" / "eda.py")
eda = importlib.util.module_from_spec(spec)
spec.loader.exec_module(eda)
sys.path.insert(0, str(ROOT))
from harness.runner import gate_env  # noqa: E402


@pytest.fixture
def clis(tmp_path, monkeypatch):
    """Two stand-in CLIs that print their name for --version and write an empty DRC report for `pcb drc`."""
    paths = {}
    for name in ("kicad", "kelvin"):
        py = tmp_path / f"{name}_cli.py"
        py.write_text(
            "import json, sys\n"
            f"if '--version' in sys.argv: print('{name} 1.0'); sys.exit(0)\n"
            "out = sys.argv[sys.argv.index('-o') + 1]\n"
            "json.dump({'violations': [], 'unconnected_items': []}, open(out, 'w'))\n")
        if os.name == "nt":
            exe = tmp_path / f"{name}.cmd"
            exe.write_text(f'@"{sys.executable}" "{py}" %*\n')
        else:
            exe = tmp_path / name
            exe.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{py}" "$@"\n')
            exe.chmod(0o755)
        paths[name] = str(exe)
    monkeypatch.setenv("KICAD_CLI", paths["kicad"])
    monkeypatch.setenv("KELVIN_CLI", paths["kelvin"])
    monkeypatch.delenv("BDGEN_EDA", raising=False)
    return paths


def test_default_is_kicad_and_env_selects_kelvin(clis, monkeypatch):
    assert eda.choice() == "kicad"
    assert eda.check_cli() == ("kicad", clis["kicad"])
    monkeypatch.setenv("BDGEN_EDA", "Kelvin")
    assert eda.check_cli() == ("kelvin", clis["kelvin"])
    assert eda.choice("kicad") == "kicad"                       # an explicit choice beats the environment


def test_exports_use_kicad_and_checks_follow_the_choice(clis, monkeypatch):
    from bdgen.backends import kicad
    monkeypatch.setenv("BDGEN_EDA", "kelvin")
    assert kicad.run_cli("--version")["tool"] == "kicad"                 # an export-style call
    assert kicad.run_cli("--version", check=True)["tool"] == "kelvin"    # DRC / ERC


def test_guard_follows_the_choice_and_never_mixes_programs(clis, monkeypatch, tmp_path):
    from bdgen import fixers
    monkeypatch.setenv("BDGEN_EDA", "kelvin")
    assert fixers.guard_cli() == clis["kelvin"]
    monkeypatch.setenv("BDGEN_EDA", "kicad")
    assert fixers.guard_cli() == clis["kicad"]
    board = tmp_path / "b.kicad_pcb"
    board.write_text("(kicad_pcb)")
    ck = fixers._cached_counts(tmp_path, clis["kicad"])(board)
    cv = fixers._cached_counts(tmp_path, clis["kelvin"])(board)
    assert ck["tool"].startswith("KiCad") and cv["tool"].startswith("Kelvin") and ck["json"] != cv["json"]
    assert fixers.guard(ck, {**ck}) == []
    assert "different programs" in fixers.guard(ck, cv)[0]


def test_unknown_backend_and_missing_kelvin_are_errors(clis, monkeypatch, tmp_path):
    with pytest.raises(ValueError):
        eda.choice("altium")
    monkeypatch.delenv("KELVIN_CLI")
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    monkeypatch.setattr(eda, "_KELVIN_DIRS", [])
    with pytest.raises(FileNotFoundError):
        eda.check_cli("kelvin")


def test_stage_gates_run_on_kicad_whatever_the_session_uses(clis, monkeypatch, tmp_path):
    monkeypatch.setenv("BDGEN_EDA", "kelvin")
    assert gate_env()["BDGEN_EDA"] == "kicad"
    assert gate_env({"PATH": "x"}) == {"PATH": "x", "BDGEN_EDA": "kicad", "BDGEN_GATE": "1"}
    board = tmp_path / "b.kicad_pcb"
    board.write_text("(kicad_pcb)")
    env = gate_env()
    for extra in (["--eda", "kelvin"], ["--cli", clis["kelvin"]]):    # asking for Kelvin inside a gate fails
        r = subprocess.run([sys.executable, "-I", str(ROOT / "tools" / "drc_gate.py"), str(board), *extra],
                           capture_output=True, text=True, env=env)
        assert r.returncode != 0 and "stage gate runs KiCad" in (r.stdout + r.stderr), r.stdout + r.stderr
    r = subprocess.run([sys.executable, "-I", str(ROOT / "tools" / "drc_gate.py"), str(board)],
                       capture_output=True, text=True, env=env)
    assert r.returncode == 0 and "checked with KiCad" in r.stdout, r.stdout + r.stderr


def test_kelvin_path_is_strict_kicad_path_is_lenient_as_before(clis, monkeypatch, tmp_path):
    monkeypatch.setenv("KELVIN_CLI", str(tmp_path / "nope"))
    with pytest.raises(FileNotFoundError, match="KELVIN_CLI"):
        eda.find_kelvin_cli()
    monkeypatch.setenv("PATH", str(Path(clis["kicad"]).parent) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("KICAD_CLI", Path(clis["kicad"]).name)            # a bare name, as older setups use
    assert Path(eda.find_kicad_cli()).name.lower() == Path(clis["kicad"]).name.lower()


def test_drc_gate_names_the_program_that_ran(clis, tmp_path):
    board = tmp_path / "b.kicad_pcb"
    board.write_text("(kicad_pcb)")
    for backend, want in (("kicad", "checked with KiCad kicad 1.0"), ("kelvin", "checked with Kelvin kelvin 1.0")):
        r = subprocess.run([sys.executable, "-I", str(ROOT / "tools" / "drc_gate.py"), str(board), "--eda", backend],
                           capture_output=True, text=True, env={**os.environ})
        assert r.returncode == 0, r.stdout + r.stderr
        assert "DRC GATE PASS" in r.stdout and want in r.stdout, r.stdout
        assert ("final check is KiCad's" in r.stdout) == (backend == "kelvin")
