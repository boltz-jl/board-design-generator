"""tools/pin_status.py on throwaway repos: a tool repo, a design repo pinning it, then the tool moving on."""
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import pin_status  # noqa: E402


def g(cwd, *args):
    subprocess.run(["git", "-c", "protocol.file.allow=always", "-c", "user.name=t", "-c", "user.email=t@t",
                    "-c", "init.defaultBranch=main", "-c", "commit.gpgsign=false", *args],
                   cwd=cwd, check=True, capture_output=True)


def commit(repo, name, text, msg):
    (repo / name).write_text(text, encoding="utf-8")
    g(repo, "add", "-A")
    g(repo, "commit", "-qm", msg)


@pytest.fixture
def repos(tmp_path):
    tool = tmp_path / "tool"
    tool.mkdir()
    g(tool, "init", "-q", "-b", "main")
    commit(tool, "CHANGES.md", "# Changes\n\n## 2026-01-01 · notable · a · #1\n- Affects units: no\n", "one")
    design = tmp_path / "design"
    design.mkdir()
    g(design, "init", "-q", "-b", "main")
    g(design, "submodule", "add", "-q", str(tool), "tl")
    g(design, "commit", "-qm", "pin")
    return tool, design


def test_up_to_date(repos, capsys):
    _, design = repos
    assert pin_status.main(["-C", str(design)]) == 0
    assert "up to date" in capsys.readouterr().out


def test_behind_lists_affecting_entries(repos, capsys):
    tool, design = repos
    commit(tool, "CHANGES.md",
           "# Changes\n\n## 2026-01-03 · significant · c · #3\n- Affects units: yes (stages.toml)\n\n"
           "## 2026-01-02 · routine · b · #2\n- Affects units: no\n\n"
           "## 2026-01-01 · notable · a · #1\n- Affects units: no\n", "two")
    assert pin_status.main(["-C", str(design)]) == 0
    out = capsys.readouterr().out
    assert "1 commit(s) behind" in out
    assert "2 new CHANGES.md entries, 1 with 'Affects units: yes'" in out
    assert "significant · c · #3" in out and "routine · b" not in out
    assert pin_status.main(["-C", str(design), "--strict", "--no-fetch"]) == 1


def test_fetch_failure_does_not_fail(repos, capsys):
    tool, design = repos
    g(design / "tl", "remote", "set-url", "origin", str(tool.parent / "missing"))
    assert pin_status.main(["-C", str(design), "--strict"]) == 0
    assert "fetch failed" in capsys.readouterr().out


def test_no_submodules(tmp_path, capsys):
    g(tmp_path, "init", "-q", "-b", "main")
    assert pin_status.main(["-C", str(tmp_path)]) == 0
    assert "no submodules" in capsys.readouterr().out
