"""The clean-up guard reverts a length-group member and a declared pair whose serpentines the old tool straightened."""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parents[1] / "lib"), str(HERE.parents[2])]
from bdgen.layout.constraints import LengthGroup, RoutingRules  # noqa: E402
from guard_case import run  # noqa: E402

ROUTING = RoutingRules(pairs=[("CKA", "CKB")], pair_skew_mm={"default": 0.1},
                       length_groups=[LengthGroup("G", nets=("M0", "M1"), tolerance_mm=0.3)])
run(HERE, "cleanup-guard-length-budget", ["length-group", "pair-skew"], ["CKA", "CKB", "M1"], routing=ROUTING)
