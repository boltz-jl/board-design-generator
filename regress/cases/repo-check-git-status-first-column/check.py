"""tools/repo_check.py reads `git status --porcelain` line by line without stripping the output: the first line's
status column can be a space (" M CHANGES.md"), and stripping it made the path "HANGES.md", so a branch whose only
CHANGES.md edit was uncommitted was told it had no entry."""
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "lib"))
from case_util import TOOLS, fail  # noqa: E402

ENTRY = "## 2026-12-12 · routine · topic · #1\n- What: x\n"


def git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=regress", "-c", "user.email=regress@example.invalid",
                           "-c", "init.defaultBranch=main", "-c", "core.autocrlf=false", *args],
                          cwd=cwd, capture_output=True, text=True, check=True)


with tempfile.TemporaryDirectory() as tmp:
    git(tmp, "init", "-q")
    (Path(tmp) / "CHANGES.md").write_text("# Changes\n\n" + ENTRY, encoding="utf-8")
    (Path(tmp) / "OPEN.md").write_text("| ID | Since | Type | Item | Owner | Link |\n|---|---|---|---|---|---|\n",
                                       encoding="utf-8")
    (Path(tmp) / "notes.txt").write_text("a\n", encoding="utf-8")
    git(tmp, "add", ".")
    git(tmp, "commit", "-q", "-m", "base")
    git(tmp, "checkout", "-q", "-b", "topic")
    (Path(tmp) / "CHANGES.md").write_text("# Changes\n\n" + ENTRY.replace("#1", "#2") + "\n" + ENTRY, encoding="utf-8")
    (Path(tmp) / "notes.txt").write_text("b\n", encoding="utf-8")
    status = git(tmp, "status", "--porcelain").stdout
    if not status.startswith(" M CHANGES.md"):
        fail("regress.fixture", f"fixture expects ' M CHANGES.md' as the first status line, got {status[:40]!r}")
    r = subprocess.run([sys.executable, "-I", str(TOOLS / "repo_check.py"), "--base", "main"], cwd=tmp,
                       capture_output=True, text=True, encoding="utf-8")
    if r.returncode != 0 or "adds no CHANGES.md entry" in r.stdout:
        fail("repo-check.first-status-line", "the uncommitted CHANGES.md edit on the first status line was missed",
             r.stdout + r.stderr)
print("ok: the first status line is read with its leading space")
