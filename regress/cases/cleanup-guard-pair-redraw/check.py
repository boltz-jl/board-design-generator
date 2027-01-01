"""The clean-up guard reverts both halves of a pair the old tool re-drew apart."""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "lib"))
from guard_case import run  # noqa: E402

run(HERE, "cleanup-guard-pair-redraw", ["pair-coupling"], ["SIG_N", "SIG_P"])
