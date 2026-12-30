#!/usr/bin/env python3
"""How far a design repo's tool submodules (board-design-generator and others) are behind their remote main.

Meant for the start of a session, by hand or from a session-start hook, so a session knows when it works on an
old pin and which newer changes say they affect design repos:

    python bdgen/tools/pin_status.py            # every submodule in .gitmodules
    python bdgen/tools/pin_status.py bdgen      # one submodule
    python bdgen/tools/pin_status.py --no-fetch # use what was fetched last

For each submodule it compares the commit the design repo records (the pin, from HEAD) with the remote's main
after a fetch, counts the commits in between, and lists the CHANGES.md entries added since the pin, marking those
whose text says `Affects units: yes`. It never changes the pin: moving it is a reviewed change (USING.md).

It always exits 0 so a hook never blocks a session; `--strict` exits 1 when a pin is behind.
"""
from __future__ import annotations

import argparse
import configparser
import os
import re
import subprocess
import sys
from pathlib import Path

HEAD_RE = re.compile(r"^## .+$", re.M)


def git(args, cwd, timeout=30):
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never")  # never wait for a password prompt
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=timeout,
                       encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL, env=env)
    return r.returncode, r.stdout.strip(), r.stderr.strip()


def submodule_paths(root: Path) -> list[str]:
    f = root / ".gitmodules"
    if not f.exists():
        return []
    cp = configparser.ConfigParser()
    cp.read(f, encoding="utf-8")
    return [cp[s]["path"] for s in cp.sections() if "path" in cp[s]]


def entries(text: str) -> dict[str, str]:
    """CHANGES.md heading -> the entry's text."""
    out, heads = {}, list(HEAD_RE.finditer(text))
    for i, m in enumerate(heads):
        end = heads[i + 1].start() if i + 1 < len(heads) else len(text)
        out[m.group(0).strip()] = text[m.start():end]
    return out


def affects(entry: str) -> bool:
    return bool(re.search(r"Affects units:\s*yes", entry, re.I))


def status(root: Path, path: str, branch: str, fetch: bool, timeout: int) -> tuple[list[str], bool]:
    """Report lines for one submodule, and whether it is behind."""
    sub = root / path
    rc, pin, _ = git(["rev-parse", f"HEAD:{path}"], root)
    if rc != 0:
        return [f"{path}: not a submodule recorded in HEAD"], False
    if not (sub / ".git").exists():
        return [f"{path}: pinned at {pin[:9]}, not checked out (git submodule update --init {path})"], False
    lines, note = [], ""
    if fetch:
        try:
            rc, _, err = git(["fetch", "-q", "origin", branch], sub, timeout=timeout)
            if rc != 0:
                note = f" (fetch failed: {err.splitlines()[-1] if err else rc}; showing the last fetch)"
        except subprocess.TimeoutExpired:
            note = " (fetch timed out; showing the last fetch)"
    rc, tip, _ = git(["rev-parse", f"origin/{branch}"], sub)
    if rc != 0:
        return [f"{path}: pinned at {pin[:9]}; origin/{branch} unknown{note}"], False
    rc, n, _ = git(["rev-list", "--count", f"{pin}..{tip}"], sub)
    behind = int(n) if rc == 0 and n.isdigit() else -1
    rc, cur, _ = git(["rev-parse", "HEAD"], sub)
    if rc == 0 and cur != pin:
        lines.append(f"{path}: checkout {cur[:9]} differs from the recorded pin {pin[:9]}")
    if behind == 0:
        return lines + [f"{path}: pinned at {pin[:9]}, up to date with origin/{branch}{note}"], False
    if behind < 0:
        return lines + [f"{path}: pinned at {pin[:9]}, not an ancestor of origin/{branch} {tip[:9]}{note}"], True
    lines.append(f"{path}: pinned at {pin[:9]}, {behind} commit(s) behind origin/{branch} {tip[:9]}{note}")
    _, old, _ = git(["show", f"{pin}:CHANGES.md"], sub)
    rc, new, _ = git(["show", f"{tip}:CHANGES.md"], sub)
    if rc == 0:
        seen = set(entries(old))
        added = [(h, e) for h, e in entries(new).items() if h not in seen]
        hits = [h for h, e in added if affects(e)]
        lines.append(f"  {len(added)} new CHANGES.md entr{'y' if len(added) == 1 else 'ies'}, "
                     f"{len(hits)} with 'Affects units: yes'")
        for h in hits:
            lines.append(f"  - {h[3:]}")
    lines.append(f"  Move the pin by PR (USING.md section 3): git -C {path} pull, run the design's checks.")
    return lines, True


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("paths", nargs="*", help="submodule paths (default: all in .gitmodules)")
    ap.add_argument("-C", dest="root", default=".", help="design repo root (default: .)")
    ap.add_argument("--branch", default="main")
    ap.add_argument("--no-fetch", action="store_true")
    ap.add_argument("--timeout", type=int, default=20, help="seconds per fetch")
    ap.add_argument("--strict", action="store_true", help="exit 1 when a pin is behind")
    a = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    root = Path(a.root).resolve()
    rc, top, _ = git(["rev-parse", "--show-toplevel"], root)
    if rc != 0:
        print("pin_status: not inside a git repository")
        return 0
    root = Path(top)
    paths = a.paths or submodule_paths(root)
    if not paths:
        print("pin_status: no submodules")
        return 0
    any_behind = False
    for p in paths:
        try:
            lines, behind = status(root, p, a.branch, not a.no_fetch, a.timeout)
        except Exception as e:  # a hook must never fail a session
            lines, behind = [f"{p}: pin_status error: {e}"], False
        any_behind |= behind
        print("\n".join(lines))
    return 1 if (a.strict and any_behind) else 0


if __name__ == "__main__":
    sys.exit(main())
