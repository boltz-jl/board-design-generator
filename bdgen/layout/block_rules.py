"""Block rules: one declaration per circuit block becomes the placement contracts its datasheet layout asks for.

A requirements file names the block and its parts under ``block_rules:``; the numbers come from the rule table below,
each with an ID that every finding quotes ("B2: input cap C10 within 1.0 mm of VIN"). The table is adapted from the
block rules of studio-edul/pcb-layout-skill (MIT; THIRD_PARTY_NOTICES.md). Nothing here measures anything: a block
expands into the existing contracts (:mod:`bdgen.layout.contracts`: ``Decoupling``, ``EsdFirst``, ``Crystal``,
``AnalogSeparation``) and :class:`bdgen.layout.constraints.Proximity`, so the rule, the placer cost and the repair stay
one measurement. (Not to be confused with :mod:`bdgen.layout.blocks`, the block-first floorplan placer.)

    block_rules:
      - {type: decoupling, cap: C4, part: U2, pin: "7", value: 100n}          # B1, limit by value
      - {type: buck, ic: U3, in_caps: [C10, C11], boot_cap: C12, inductor: L2,
         fb: [R5, R6], rt: R7, pins: {in: VIN, boot: BOOT, sw: SW, fb: FB, rt: RT}}
      - {type: boost, ic: U4, out_caps: [C20], in_caps: [C21], inductor: L3, fb: [R8, R9]}
      - {type: crystal, part: Y1, device: U2}
      - {type: motor_driver, ic: U5, vs_small: C30, vs_bulk: C31, charge_pump: [C32], iref: R33}
      - {type: efuse, ic: U6, control: [R40, C41]}
      - {type: connector_esd, tvs: D1, connector: J1, protected: U2, nets: [USB_DP, USB_DM]}
      - {type: cc_resistors, connector: J3, resistors: [R50, R51]}
      - {type: analog_switching, analog: [U7], switching: [L2, U3]}

Pins are names or numbers of the IC's pins (``pins:`` overrides the defaults per block). Where a part serves a pin of
its own, give a mapping instead of a list (``control: {R40: EN, C41: DVDT}``, ``resistors: {R50: CC1, R51: CC2}``).
Every limit can be overridden in the block (``max_mm`` for one-limit blocks, or the key named in the table, such as
``inductor_mm``); the override then appears in the finding.

**How the limits are measured.** The source states its limits edge to edge between courtyards, part to part. A part
tied to a pin is measured here pad edge to pad edge at that pin (``Decoupling(edge=True)``), so the rule also knows
which side of the IC the part is on. Pad edges sit inside the courtyards, so the limit used is the source limit plus
:data:`COURTYARD_ALLOWANCE_MM` (two nominal IPC-7351 courtyard margins of 0.25 mm). This is equal to the source or
stricter where both courtyard margins are 0.25 mm or more, stricter where a body sets the courtyard (inductors,
modules), the named pin is not the nearest pad, or the gap is diagonal (up to about 0.7 mm), and up to 0.1 mm more
lenient per 0402/0201-class part (KiCad's 0402 courtyard margin is 0.15 mm). Part-to-part rules (B9's protected part,
B15) are courtyard edge to edge, as in the source. **B3 and B9's TVS** use the ``Crystal`` and ``EsdFirst`` contracts,
which measure pad centre to pad centre against the source's 5 mm with no allowance: stricter than the source by about
half of each pad plus both courtyard margins (roughly 1 to 1.5 mm for a 3225 crystal beside a QFN). Raise ``max_mm``
in the block when that is too tight for the parts used. Numbers marked *bdgen* in the table are this
framework's choices, not the source's: the source gives a range or none.

Not covered by a placement contract (left to review and to the post-route audit): B1's ground pin of the pin pair and
"cap to via <= 0.5 mm"; B2's FB on the side away from SW and SW copper area; B3's guard ring and distance to switching
parts; B4's exposed-pad via array; B5's IN/OUT copper and via count; B9's ground via; copper under connector shells.
Two contracts check more than the source asks: ``EsdFirst`` also requires the TVS to be first on its nets, and
``Crystal`` that no unrelated part lies between the crystal and its device.
"""
from __future__ import annotations

import re

from bdgen.layout.constraints import Proximity
from bdgen.layout.contracts import AnalogSeparation, Crystal, Decoupling, EsdFirst

SOURCE = "pcb-layout-skill block rules"

#: Added to a source limit when it is measured pad edge to pad edge instead of courtyard to courtyard: two nominal
#: IPC-7351 courtyard margins (0.25 mm each).
COURTYARD_ALLOWANCE_MM = 0.5

#: id: (block type, what the rule asks, default limits in mm)
RULES = {
    "B1": ("decoupling", "decoupling cap at its pin: 100 nF <= 1.0 mm, 1 uF <= 3 mm, 10 uF <= 5 mm, bulk <= 15 mm "
           "(value bands up to 0.22 uF / 2.2 uF / above: bdgen; bulk only when declared bulk: true)",
           {"le_100n": 1.0, "le_1u": 3.0, "le_10u": 5.0, "bulk": 15.0}),
    "B2": ("buck", "input cap closest (first <= 1.0 mm, bdgen's pick in the source's 0.5-2 mm; others <= 2.0 mm) at "
           "VIN; bootstrap <= 1.0 mm at BOOT; "
           "inductor <= 3.0 mm at SW; FB and RT parts <= 2.0 mm at their pins",
           {"in_first_mm": 1.0, "in_mm": 2.0, "boot_mm": 1.0, "inductor_mm": 3.0, "fb_mm": 2.0, "rt_mm": 2.0}),
    "B3": ("crystal", "crystal <= 5 mm from the device it drives (target 3 mm), nothing between them; measured pad "
           "centre to pad centre (stricter than the source's edge to edge)",
           {"max_mm": 5.0, "guard_mm": 0.0}),
    "B4": ("motor_driver", "VS 100 nF <= 1.0 mm, VS bulk <= 3.0 mm, charge-pump caps <= 1.5 mm, IREF <= 1.5 mm",
           {"vs_small_mm": 1.0, "vs_bulk_mm": 3.0, "charge_pump_mm": 1.5, "iref_mm": 1.5}),
    "B5": ("efuse", "control R/C (current limit, dV/dt, enable) <= 2.0 mm from the IC", {"max_mm": 2.0}),
    "B9": ("connector_esd", "TVS <= 5 mm from the connector pin (pad centre to pad centre, stricter than the source's "
           "edge to edge) and first on its nets; protected IC <= 10 mm behind it (courtyard edge to edge)",
           {"max_mm": 5.0, "protected_mm": 10.0}),
    "B14": ("cc_resistors", "connector CC / termination resistors <= 5 mm from the pin", {"max_mm": 5.0}),
    "B15": ("analog_switching", "analog parts at least 10 mm from switching parts (the lower end of the source's "
            "10-15 mm)", {"min_mm": 10.0}),
    "B16": ("boost", "output cap first and closest at VOUT (or at the diode on an asynchronous boost: set pins.out); "
            "numbers bdgen (the source gives the order, not the distances): output cap <= 1.0 mm, input cap <= 2.0 mm "
            "at VIN, inductor <= 3.0 mm at SW, FB parts <= 2.0 mm at FB",
            {"out_mm": 1.0, "in_mm": 2.0, "inductor_mm": 3.0, "fb_mm": 2.0}),
}
TYPES = {v[0]: k for k, v in RULES.items()}

_PINS = {"buck": {"in": "VIN", "boot": "BOOT", "sw": "SW", "fb": "FB", "rt": "RT"},
         "boost": {"out": "VOUT", "in": "VIN", "sw": "SW", "fb": "FB"},
         "motor_driver": {"vs": "VS", "iref": "IREF"}}

#: keys each block type accepts besides its limits (``RULES[...][2]``)
_KEYS = {
    "decoupling": ("cap", "part", "pin", "value", "max_mm", "bulk"),
    "buck": ("ic", "in_caps", "boot_cap", "inductor", "fb", "rt", "pins"),
    "boost": ("ic", "out_caps", "in_caps", "inductor", "fb", "pins"),
    "crystal": ("part", "device"),
    "motor_driver": ("ic", "vs_small", "vs_bulk", "charge_pump", "iref", "pins"),
    "efuse": ("ic", "control"),
    "connector_esd": ("tvs", "connector", "protected", "nets"),
    "cc_resistors": ("connector", "resistors", "pin"),
    "analog_switching": ("analog", "switching"),
}
_COMMON = ("type", "name", "note", "same_side")

_UNITS = {"p": 1e-12, "n": 1e-9, "u": 1e-6, "µ": 1e-6, "m": 1e-3, "": 1.0}


class BlockRuleError(ValueError):
    pass


def farads(value) -> float:
    """'100n', '100nF', '0.1u', '4u7', 1e-7 -> farads."""
    if isinstance(value, (int, float)):
        return float(value)
    s = str(value).strip().rstrip("Ff").strip()
    m = re.fullmatch(r"(\d+)([pnuµm])(\d+)", s)                 # 4u7
    if m:
        return float(m.group(1) + "." + m.group(3)) * _UNITS[m.group(2)]
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([pnuµm]?)", s)
    if not m:
        raise BlockRuleError("cannot read capacitance %r (use 100n, 1u, 4u7 or farads)" % (value,))
    return float(m.group(1)) * _UNITS[m.group(2)]


def decoupling_limit(value, bulk: bool = False) -> float:
    """B1 limit (mm, source measurement) for a decoupling capacitor of this value; ``bulk`` for a bulk or electrolytic
    capacitor, whatever its value."""
    lim = RULES["B1"][2]
    if bulk:
        return lim["bulk"]
    f = farads(value)
    if f <= 0.22e-6:
        return lim["le_100n"]
    if f <= 2.2e-6:
        return lim["le_1u"]
    return lim["le_10u"]


def _list(v, where):
    if v is None:
        return []
    if isinstance(v, (str, int)):
        return [str(v)]
    if isinstance(v, (list, tuple)):
        return [str(x) for x in v]
    raise BlockRuleError("%s must be a part reference or a list of them, got %r" % (where, v))


def _parts(v, where):
    """A list of refs, or a mapping ref -> pin: [(ref, pin or None)]."""
    if isinstance(v, dict):
        return [(str(k), str(p)) for k, p in v.items()]
    return [(r, None) for r in _list(v, where)]


def _mm(v, key):
    try:
        v = float(v)
    except (TypeError, ValueError):
        raise BlockRuleError("%s must be a number of mm, got %r" % (key, v))
    if v < 0:
        raise BlockRuleError("%s must not be negative, got %r" % (key, v))
    return v


def _lim(b, rid, key):
    v = b.get(key, RULES[rid][2][key])
    try:
        v = float(v)
    except (TypeError, ValueError):
        raise BlockRuleError("%s must be a number of mm, got %r" % (key, v))
    if v < 0:
        raise BlockRuleError("%s must not be negative, got %r" % (key, v))
    return v


def _note(rid, text, b):
    who = b.get("name") or b.get("ic") or b.get("part") or b.get("connector") or ""
    extra = (" -- " + str(b["note"])) if b.get("note") else ""
    return "%s: %s (block %s %s; %s)%s" % (rid, text, b.get("type"), who, SOURCE, extra)


def expand(block: dict, where: str = "block_rules[?]") -> tuple:
    """One block declaration -> (contracts for ``critical``, constraints for ``proximity``)."""
    if not isinstance(block, dict):
        raise BlockRuleError("%s must be a mapping with a type, got %r" % (where, block))
    kind = str(block.get("type", ""))
    if kind not in TYPES:
        raise BlockRuleError("%s.type must be one of %s, got %r" % (where, ", ".join(sorted(TYPES)), kind))
    rid = TYPES[kind]
    allowed = set(_KEYS[kind]) | set(_COMMON) | set(RULES[rid][2])
    unknown = sorted(set(block) - allowed)
    if unknown:
        raise BlockRuleError("%s (%s) has unknown key(s) %s; allowed: %s"
                             % (where, kind, ", ".join(unknown), ", ".join(sorted(allowed))))
    given = block.get("pins") or {}
    if not isinstance(given, dict):
        raise BlockRuleError("%s.pins must be a mapping like {sw: LX}, got %r" % (where, given))
    bad = sorted(set(given) - set(_PINS.get(kind, {})))
    if bad:
        raise BlockRuleError("%s.pins has unknown role(s) %s; %s knows %s"
                             % (where, ", ".join(map(str, bad)), kind, ", ".join(sorted(_PINS.get(kind, {}))) or "none"))
    pins = {**_PINS.get(kind, {}), **{k: str(v) for k, v in given.items()}}
    crit, prox = [], []

    def need(*keys):
        for k in keys:
            if not block.get(k):
                raise BlockRuleError("%s (%s) is missing %r" % (where, kind, k))

    def dec(part, ic, pin, mm, what):
        crit.append(Decoupling(cap=part, part=ic, max_mm=mm + COURTYARD_ALLOWANCE_MM, pin=str(pin or ""),
                               same_side=bool(block.get("same_side", True)), edge=True,
                               note=_note(rid, "%s within %.1f mm%s (pad edges within %.1f mm)"
                                          % (what, mm, (" of " + str(pin)) if pin else "",
                                             mm + COURTYARD_ALLOWANCE_MM), block)))

    if kind == "decoupling":
        need("cap", "part")
        mm = _mm(block["max_mm"], "max_mm") if "max_mm" in block else \
            decoupling_limit(block.get("value", 1e-7), bool(block.get("bulk")))
        dec(str(block["cap"]), str(block["part"]), block.get("pin"), mm,
            "decoupling cap %s%s" % (block["cap"], (" (%s)" % block["value"]) if "value" in block else ""))
    elif kind in ("buck", "boost"):
        need("ic")
        ic = str(block["ic"])
        if kind == "boost":
            for c in _list(block.get("out_caps"), where + ".out_caps"):
                dec(c, ic, pins["out"], _lim(block, rid, "out_mm"), "output cap %s" % c)
            for c in _list(block.get("in_caps"), where + ".in_caps"):
                dec(c, ic, pins["in"], _lim(block, rid, "in_mm"), "input cap %s" % c)
        else:
            for i, c in enumerate(_list(block.get("in_caps"), where + ".in_caps")):
                mm = _lim(block, rid, "in_first_mm" if i == 0 else "in_mm")
                dec(c, ic, pins["in"], mm, "input cap %s%s" % (c, " (closest)" if i == 0 else ""))
            for c in _list(block.get("boot_cap"), where + ".boot_cap"):
                dec(c, ic, pins["boot"], _lim(block, rid, "boot_mm"), "bootstrap cap %s" % c)
            for r in _list(block.get("rt"), where + ".rt"):
                dec(r, ic, pins["rt"], _lim(block, rid, "rt_mm"), "RT part %s" % r)
        for ind in _list(block.get("inductor"), where + ".inductor"):
            dec(ind, ic, pins["sw"], _lim(block, rid, "inductor_mm"), "inductor %s" % ind)
        for r in _list(block.get("fb"), where + ".fb"):
            dec(r, ic, pins["fb"], _lim(block, rid, "fb_mm"), "feedback part %s" % r)
    elif kind == "crystal":
        need("part", "device")
        mm = _lim(block, rid, "max_mm")
        crit.append(Crystal(part=str(block["part"]), device=str(block["device"]), max_mm=mm,
                            guard_mm=_lim(block, rid, "guard_mm"),
                            note=_note(rid, "crystal within %.1f mm of %s" % (mm, block["device"]), block)))
    elif kind == "motor_driver":
        need("ic")
        ic = str(block["ic"])
        for c in _list(block.get("vs_small"), where + ".vs_small"):
            dec(c, ic, pins["vs"], _lim(block, rid, "vs_small_mm"), "VS small cap %s" % c)
        for c in _list(block.get("vs_bulk"), where + ".vs_bulk"):
            dec(c, ic, pins["vs"], _lim(block, rid, "vs_bulk_mm"), "VS bulk cap %s" % c)
        for c, pin in _parts(block.get("charge_pump"), where + ".charge_pump"):
            dec(c, ic, pin, _lim(block, rid, "charge_pump_mm"), "charge-pump cap %s" % c)
        for r in _list(block.get("iref"), where + ".iref"):
            dec(r, ic, pins["iref"], _lim(block, rid, "iref_mm"), "IREF part %s" % r)
    elif kind == "efuse":
        need("ic", "control")
        for p, pin in _parts(block.get("control"), where + ".control"):
            dec(p, str(block["ic"]), pin, _lim(block, rid, "max_mm"), "control part %s" % p)
    elif kind == "connector_esd":
        need("tvs", "connector")
        mm = _lim(block, rid, "max_mm")
        crit.append(EsdFirst(part=str(block["tvs"]), connector=str(block["connector"]), max_mm=mm,
                             nets=tuple(_list(block.get("nets"), where + ".nets")),
                             note=_note(rid, "TVS %s within %.1f mm of %s and first on its nets"
                                        % (block["tvs"], mm, block["connector"]), block)))
        for p in _list(block.get("protected"), where + ".protected"):
            pm = _lim(block, rid, "protected_mm")
            prox.append(Proximity(str(block["tvs"]), p, pm,
                                  note=_note(rid, "protected part %s within %.1f mm of TVS %s"
                                             % (p, pm, block["tvs"]), block)))
    elif kind == "cc_resistors":
        need("connector", "resistors")
        for r, pin in _parts(block.get("resistors"), where + ".resistors"):
            dec(r, str(block["connector"]), pin or block.get("pin"), _lim(block, rid, "max_mm"), "resistor %s" % r)
    elif kind == "analog_switching":
        need("analog", "switching")
        mm = _lim(block, rid, "min_mm")
        crit.append(AnalogSeparation(parts=tuple(_list(block["analog"], where + ".analog")),
                                     aggressors=tuple(_list(block["switching"], where + ".switching")),
                                     min_mm=mm, note=_note(rid, "analog at least %.1f mm from switching" % mm,
                                                           block)))
    if not crit and not prox:
        raise BlockRuleError("%s (%s) names no parts to place" % (where, kind))
    return crit, prox


def expand_all(blocks) -> tuple:
    """The ``block_rules:`` list -> (contracts, proximity constraints)."""
    if blocks is None:
        return [], []
    if not isinstance(blocks, list):
        raise BlockRuleError("block_rules must be a list of {type: ...} entries")
    crit, prox = [], []
    for i, b in enumerate(blocks):
        c, p = expand(b, "block_rules[%d]" % i)
        crit += c
        prox += p
    return crit, prox
