"""The example carrier's stack-up must mirror about its centre (bdgen.stackup.Stackup.check())."""
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(REPO)]
from bdgen import agent  # noqa: E402
agent._ensure_designs_on_path()  # the framework and the bundled example
from example_board import example_carrier  # noqa: E402

asym = [i for i in example_carrier.stackup().check() if "not symmetric" in i]
if asym:
    print("stackup.not-symmetric:", "; ".join(asym))
    sys.exit(1)
print("ok: the carrier stack-up is symmetric")
