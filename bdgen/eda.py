"""Which program runs the design checks (DRC, ERC): KiCad, the default, or Kelvin.

    BDGEN_EDA=kelvin      working checks (drc_gate, the clean-up guard's DRC, ERC) run Kelvin's CLI
    BDGEN_EDA=kicad       (or unset) they run kicad-cli
    KELVIN_CLI=PATH       Kelvin's CLI, when it is not found on PATH or in its install folder
    KICAD_CLI=PATH        kicad-cli, as before

Kelvin (https://github.com/hridaya423/kelvin, GPL-3.0) re-implements KiCad 10 and its CLI takes kicad-cli's subcommands
and arguments, so a check runs unchanged under either program. Kelvin is faster and lighter; KiCad is the reference.
Rules:

- Only checks may run on Kelvin. Anything that writes a file the board house or a person uses (Gerbers, drill, BOM,
  placement, PDF, netlists, refilled boards) runs KiCad: ``backends.kicad.run_cli`` without ``check=True``.
- Stage gates always run KiCad: the harness sets ``BDGEN_EDA=kicad`` and ``BDGEN_GATE=1`` for every gate command, and
  under ``BDGEN_GATE`` asking for Kelvin (``--eda kelvin``, or a ``--cli`` path to Kelvin) is an error, so a stage is
  signed off on KiCad's result whatever the session uses for working checks.
- The clean-up guard's DRC follows the choice. Its cache key holds the program and version, and the guard refuses to
  compare a ``before`` and an ``after`` counted by different programs. A change it accepts on Kelvin is checked on
  KiCad at the next stage gate.
- Kelvin does not read KiCad's global footprint and symbol library tables. Under Kelvin a ``lib_footprint_issues``
  or ``lib_symbol_issues`` warning for a standard KiCad library is expected noise; the project's own library
  tables are read.

Standard library only, so tools that KiCad's Python runs can load it by file path.
"""
from __future__ import annotations

import os
import shutil
import subprocess

BACKENDS = ("kicad", "kelvin")

_SYSTEM_DIRS = {"/usr/bin", "/usr/local/bin"}       # looked at for the program itself, never listed
_KICAD_DIRS = [
    os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "KiCad"),
    r"C:\Program Files\KiCad",
    "/usr/bin", "/usr/local/bin",
    "/Applications/KiCad/KiCad.app/Contents/MacOS",
]
_KELVIN_DIRS = [
    os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "Kelvin"),
    r"C:\Program Files\Kelvin",
    os.path.expanduser("~/.local/bin"), "/opt/kelvin", "/usr/local/bin", "/usr/bin",
    "/Applications/Kelvin.app/Contents/MacOS",
]


def in_gate() -> bool:
    return bool(os.environ.get("BDGEN_GATE"))


def choice(value: str | None = None) -> str:
    """The backend asked for: ``value``, else env BDGEN_EDA, else "kicad". Kelvin inside a stage gate is an error."""
    v = (value or os.environ.get("BDGEN_EDA") or "kicad").strip().lower()
    if v not in BACKENDS:
        raise ValueError(f"unknown EDA backend {v!r}: use one of {', '.join(BACKENDS)} (env BDGEN_EDA)")
    if v == "kelvin" and in_gate():
        raise ValueError("a stage gate runs KiCad (BDGEN_GATE is set): Kelvin is for working checks only")
    return v


def backend_of(cli: str) -> str:
    """Which program a CLI path is, by its file name (Kelvin's ``--version`` prints only a number, so a Kelvin binary
    renamed ``kicad-cli`` or put in KICAD_CLI is taken for KiCad: don't set it up that way)."""
    return "kelvin" if "kelvin" in os.path.basename(cli).lower() else "kicad"


def _search(env: str, names: tuple, dirs: list, strict: bool) -> str | None:
    """``strict``: an env value that is not a file is an error (KELVIN_CLI). Otherwise (KICAD_CLI, as the older
    lookups do) a bare program name is looked up on PATH and a stale path falls through to the search."""
    direct = os.environ.get(env)
    if direct:
        if os.path.isfile(direct):
            return direct
        if strict:
            raise FileNotFoundError(f"{env}={direct} is not a file")
        found = shutil.which(direct)
        if found:
            return found
    for n in names:
        found = shutil.which(n)
        if found:
            return found
    exes = [n + ".exe" for n in names] if os.name == "nt" else list(names)
    for root in dirs:
        if not root or not os.path.isdir(root):
            continue
        try:
            subs = [] if root in _SYSTEM_DIRS else sorted(os.listdir(root), reverse=True)
        except OSError:
            subs = []
        for sub in ["", "bin"] + subs:
            for exe in exes:
                for cand in (os.path.join(root, sub, exe), os.path.join(root, sub, "bin", exe)):
                    if os.path.isfile(cand):
                        return cand
    return None


def find_kicad_cli() -> str:
    cli = _search("KICAD_CLI", ("kicad-cli",), _KICAD_DIRS, strict=False)
    if not cli:
        raise FileNotFoundError("kicad-cli not found; set KICAD_CLI")
    return cli


def find_kelvin_cli() -> str:
    cli = _search("KELVIN_CLI", ("kelvin-cli", "kelvin"), _KELVIN_DIRS, strict=True)
    if not cli:
        raise FileNotFoundError("Kelvin's CLI not found; set KELVIN_CLI (or BDGEN_EDA=kicad)")
    return cli


def check_cli(value: str | None = None) -> tuple[str, str]:
    """(backend, path) of the program for a design check (DRC, ERC)."""
    b = choice(value)
    return b, (find_kelvin_cli() if b == "kelvin" else find_kicad_cli())


def version(cli: str) -> str:
    """First line of ``cli --version``, or "unknown"."""
    try:
        r = subprocess.run([cli, "--version"], capture_output=True, text=True, timeout=30)
        if r.returncode != 0:
            return "unknown"
        return ((r.stdout or r.stderr).strip().splitlines() or ["unknown"])[0]
    except Exception:                                # a version label must never break a check
        return "unknown"


def label(cli: str) -> str:
    """"Kelvin 0.3.4" / "KiCad 10.0.6": the program, named from its path, and its version."""
    return f"{'Kelvin' if backend_of(cli) == 'kelvin' else 'KiCad'} {version(cli)}"
