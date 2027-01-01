"""The bundled example board, under generic names.

Framework tests, skills and documentation reach the example through this
module, so nothing outside ``examples/`` has to know which board the example
is.  It is also a complete design module in its own right
(``python -m bdgen.cli check example_board``): it declares ``build``,
``stackup``, ``impedance_plan``, ``ESCAPE``, the comparison baseline and the
documented DRC waivers, which is the whole contract a design supplies.
"""
from __future__ import annotations

import alpha15_carrier as example_carrier  # noqa: F401
import alpha15_mezzanine as example_mezzanine  # noqa: F401
from alpha15_compare import BASELINE as COMPARE_BASELINE  # noqa: F401
from alpha15_compare import BASELINE_NAME as COMPARE_BASELINE_NAME  # noqa: F401
from alpha15_compare import measure as compare_measure  # noqa: F401
from alpha15_layout import PLACEMENT_SEED, SPEC_PATH, WAIVERS  # noqa: F401
from alpha15_layout import alpha15_constraints as example_constraints  # noqa: F401
from alpha15_layout import alpha15_layout_board as example_layout_board  # noqa: F401
from alpha15_layout import alpha15_mechanical as example_mechanical  # noqa: F401
from alpha15_layout import alpha15_spec_problems as example_spec_problems  # noqa: F401
from alpha15_polarfire import (COMPACT, EXPANSION_PINOUT,  # noqa: F401
                               TARGET_PACKAGE, build)
from alpha15_polarfire import alpha15_fanout as example_fanout  # noqa: F401
from alpha15_polarfire import alpha15_plane_vias as example_plane_vias  # noqa: F401
from alpha15_spec import alpha15_spec as example_spec  # noqa: F401
from alpha15_stackup import ESCAPE, VENDOR_RULES  # noqa: F401
from alpha15_stackup import alpha15_stackup as example_stackup  # noqa: F401
from alpha15_stackup import impedance_plan, pour_options  # noqa: F401

#: The design-module contract (``agent._stackup_for``) asks for ``stackup()``.
stackup = example_stackup
#: Placement constraints and mechanical features under the factory names the
#: CLI options take (``--constraints-module example_board
#: --constraints-factory constraints``).
constraints = example_constraints
mechanical = example_mechanical
#: The outline the placer uses, under the name ``bdgen routability --design``
#: looks for.
layout_board = example_layout_board
#: ``bdgen report example_board ...`` looks for ``<module>_spec``.
example_board_spec = example_spec
