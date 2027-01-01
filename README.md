<!-- doc: title="board-design-generator: an agent-operable board design framework" status=current date=2026-12-30 owner=boltz-jl -->
# board-design-generator: an agent-operable board design framework

> **Reference design:** [fpga-14layer-reference](https://github.com/boltz-jl/fpga-14layer-reference) is a real
> 14-layer PolarFire SoC + DDR4 board (B-100, 894 parts, through vias only) taken to stage 7 under this process. It is a
> public process case study (stage gates, project checks, evidence, what the gates caught); the design files are kept private.

[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](pyproject.toml)
[![Tests](https://github.com/boltz-jl/board-design-generator/actions/workflows/tests.yml/badge.svg)](https://github.com/boltz-jl/board-design-generator/actions/workflows/tests.yml)
[![Docs](https://img.shields.io/badge/docs-index-informational.svg)](docs/INDEX.md)

board-design-generator is a **generator, a process and a clean-up and check toolkit** for electronics boards, built so that an AI
coding agent (or a person) can drive a board from requirements to a fab package without a GUI. Describe what the
board must do in code; board-design-generator checks that it can be built, writes the KiCad schematic and board, places and routes
it, cleans the copper up under guards that refuse any change that makes KiCad's DRC worse, and reports every
failed rule as structured data with a fix hint. Stage gates say how far a board has really got.

## Quick start

```bash
git clone https://github.com/boltz-jl/board-design-generator.git && cd board-design-generator
pip install -e ".[test]"                                                   # Python 3.11+
python -m bdgen.cli report example_board xc7z020_clg400 mpfs095t_fcvg484  # can the example board move to another SoC?
python -m bdgen.cli check example_board --package FCVG784                  # every rule, with fix hints
```

Export, ERC, DRC and layout need KiCad 10 (9 works with known gaps): `winget install KiCad.KiCad`, or apt / brew.
KiCad is found automatically; override with `KICAD_CLI`, `KICAD_PYTHON` and `KICAD_SYMBOL_DIR`. Working checks (DRC, ERC)
can run on [Kelvin](https://github.com/hridaya423/kelvin) instead with `BDGEN_EDA=kelvin` (`KELVIN_CLI` for its path);
exports and stage gates always run KiCad ([bdgen/eda.py](bdgen/eda.py)). The tests:
`python -m pytest tests -q` (most need KiCad's libraries).

## How it fits together

| Part | What it does | Where |
|---|---|---|
| **Generator** | spec to device binding, netlist and power tree, KiCad schematic, placement (block-first or optimiser), routing (pairs coupled, lengths tuned) and the board file | `bdgen/` ([module map](#architecture)) |
| **Process** | stage gates, skills and agents that put the steps in order, a repair and regression harness, decision records | [.claude/skills/](.claude/skills/), [harness/](harness/README.md), [FRAMEWORK.md](FRAMEWORK.md) |
| **Clean-up and checks** | rules with machine-readable fixes, registered fixers that run under a scope check and a DRC guard (or only propose), route tidy-up, headless KiCad ERC and DRC, visual check record, fab readiness | `bdgen/rules/`, [bdgen/fixers.py](bdgen/fixers.py), [tools/](tools/) |

```
BoardSpec ──bind──▶ BindResult ──synth──▶ Design ──rules──▶ Report
(device-        (bank plan,          (netlist,      (violations
 independent)    feasibility)         power tree)    + fix hints)
                                          │
                                          ├──▶ KiCad .kicad_sch / .net / BOM / PDF  (kicad-cli sch erc)
                                          └──▶ placement ─▶ repair ─▶ routing ─▶ clean-up ─▶ .kicad_pcb  (kicad-cli pcb drc)
```

### The stage-gate loop

The generator makes a board; the process decides how far it has really got. Each of the ten stages ends at a gate: a
script with an exit code, or a signed review record. A change that breaks an earlier gate sends the board back to that
stage.

```mermaid
flowchart LR
    S["Stage N work<br/>(agent or person)"] --> G{"Stage N gate<br/>script exit code<br/>or signed review"}
    G -- pass --> N["Stage N+1"]
    G -- "fail: findings with<br/>rule id + fix hint" --> F["Fix: fixer under guard<br/>(propose / approve)<br/>or edit by hand"]
    F --> S
    G -- "fail, accepted<br/>by the owner" --> R["Register entry<br/>(deviation or waiver,<br/>with a condition)"]
    R -- "gate reads only<br/>accepted entries" --> G
    N -. "later change breaks<br/>an earlier gate" .-> S
    H["Harness: stages.toml,<br/>regression cases,<br/>report bound to board hash"] -.-> G
```

The ten stages, in order (the full gate list for each is in [FRAMEWORK.md, "Stages and gates"](FRAMEWORK.md#stages-and-gates)):

| # | Stage | What it produces | Gate, in short |
|---|---|---|---|
| 0 | Requirements and interfaces | requirements, interface documents | signed off; interfaces consistent across units (`tools/icd_check.py`) |
| 1 | Part selection | BOM with exact ordering codes | every part in the register, ordering code decoded, availability and grade checked (`tools/part_register.py`) |
| 2 | Part intake | symbols, pin tables, footprints | every non-passive footprint compared with its datasheet (`part_register.py gate`) |
| 3 | Schematic | schematic, netlist, BOM | ERC clean, rule checks, pad coverage, readability review signed off |
| 4 | Pre-layout analysis | power, protection, timing, thermal, SI/PI and EMC plan, the design document | every margin inside its limit |
| 5 | Floorplan and placement | placed board | courtyard and height checks, placement rules, functional groups, the placement looked at |
| 6 | Routing | routed board | DRC clean with 0 unconnected against the fab's rules, locked copper unchanged, route metrics and length/skew checks, copper plots looked at |
| 7 | Post-layout simulation | SI, PDN, thermal, copper current, DFM reports as the board needs | each result inside its pass criterion |
| 8 | Release | fab package: Gerbers, drill, BOM, placement, notes, signoffs | stages 2-7 re-run on the final files; every requirement met, not yet shown or waived by the owner |
| 9 | Bring-up | test results | the test plan's results recorded |

`python tools/stage_gate.py status --design <board dir>` reports the stage a board has really reached; a design
declares its gates in `stages.toml` (`examples/stages.example.toml` is a starting file).

| Read | For |
|---|---|
| [USING.md](USING.md) | Using board-design-generator for a board: a session's first steps, the skills, where to make a change |
| [FRAMEWORK.md](FRAMEWORK.md) | Design repo layout (board-design-generator as a git submodule), the flow, what belongs in the framework, the skills plugin |
| [knowledge/](knowledge/README.md) | Lessons learned on placement, routing, fab and tools |
| [harness/README.md](harness/README.md) | The stage, repair and regression harness |
| [docs/INDEX.md](docs/INDEX.md) | Every document, by status |
| [CONTRIBUTING.md](CONTRIBUTING.md) | How to contribute; [CHANGES.md](CHANGES.md) for what changed |

## The example, stage by stage

One run on the bundled example board (`examples/alpha15`, 470 parts, 396 nets, 10 layers, placement seed 7),
each picture drawn by kicad-cli from the files board-design-generator wrote, nothing retouched. Regenerate them with
`python examples/alpha15/demo_images.py` (about half an hour; the numbers go to [docs/images/demo_stats.json](docs/images/demo_stats.json)).

| | |
|---|---|
| ![Generated schematic page](docs/images/1_schematic.png) | ![Placed board](docs/images/2_placed.png) |
| **1. Schematic.** 46 generated pages; KiCad ERC 0 errors (429 warnings), board-design-generator rules 0 errors. One ADC channel page: the labels still overlap, which is open work on the schematic layout. | **2. Placed.** 102 x 99 mm, 0 mm² courtyard overlap, 0 off-board; after constraint repair 2 layout rule errors remain (one proximity bound, one feature overlap no placement can change). |
| ![Routed board, signal layers](docs/images/3_routed.png) | ![Cleaned-up board, 3D top view](docs/images/4_cleaned.png) |
| **3. Routed.** 60.5 % of the 380 routable nets routed by the route stage (230; 150 left open), 13 of 40 differential pairs routed, 6 of them coupled; signal layers F.Cu, In2, In7 and B.Cu drawn. KiCad DRC under the fab's rule file: 0 clearance, hole or short errors; 71 errors, from stock through-hole footprints (36 annular width, 17 drill range) and edge-launch connector pads at the board edge (18); 379 connections open. | **4. Cleaned up and checked.** The `tidy-routes` fixer ran its tidy pass under the guard (KiCad's DRC: still 379 open, 71 errors; right-angle corners 2112 to 1377, odd angles 156 to 112, but jogs 228 to 287), and its scope check refused it: the moved tracks changed 250 plane fills, which that fixer may not change (OPEN.md BDG-O-014). The board stays as routed; 3D top view, silkscreen overlaps (199) still to clear. |

The board is **not finished** at stage 4: the route stage leaves 150 nets open, which are closed afterwards with
the board tools and by hand (`tools/hop_router.py`, the `hand-router` agent), and the clean-up has to be re-run
once its scope finding is fixed. The next section names these gaps.

## Known limits

* **Routing does not complete a dense board on its own.** On the example the route stage routes 60.5 % of the
  nets and 13 of 40 differential pairs (6 coupled; most of the others fail at the BGA breakout). Skew tuning
  brings the routed pairs to a max intra-pair skew of 0.0003 mm. See [TODO.md](TODO.md) ("Routing").
* **Legalisation is not yet constraint-aware.** It removes every courtyard overlap but optimises overlap alone, so
  it undoes what the placer earned for the declared constraints (aux-to-parent 2.72 mm becomes 10.82 mm). The
  constraint repair after it (stage 5: joint moves of up to three parts, an incremental rule gate) brings the
  errors back down, from 2.4 to 0.8 mean over five seeds, but not to zero and not the wirelength. See
  [TODO.md](TODO.md) ("Constraint enforcement").
* **So place, repair, then route.** The recommended hybrid workflow: placer, then constraint and hand repair
  (`tools/fit_part.py`, `tools/clear_spot.py`, the fixers' propose and approve), then routing (the route stage,
  `tools/hop_router.py`), then clean-up and checks. The steps are in the
  [pcb-place-route skill](.claude/skills/pcb-place-route/SKILL.md) ("The recommended workflow while legalisation
  is not constraint-aware").
* **Placement depends on the later stages and on review.** The placement stage's only scripted gate is "no
  courtyard overlaps". Distance rules (decoupling at its pin, protection near its connector), room for vias and
  escapes, thermal spreading and assembly clearances are checked by review or by the stages after it: routing finds
  boxed-in pins, and the stage 7 simulations check thermal and decoupling. A placement problem is usually caught one
  or two stages later, and the cost is a re-route.
* **The densest public evidence of the whole process is B-100**
  ([fpga-14layer-reference](https://github.com/boltz-jl/fpga-14layer-reference)): a 14-layer board taken to
  stage 7, with its gate outputs, repair passes, deviations and re-entries, and an honest account of where placement
  needed hand work. The bundled example above shows the generator on its own; B-100 shows the process on a real board.
* **Pin data is partly provisional** on the example's big BGAs: see [Where the data comes from](#where-the-data-comes-from).

---

## Lessons from real boards

Some of the tools and checks here exist because a real board showed they were missing. These came from B-100
([fpga-14layer-reference](https://github.com/boltz-jl/fpga-14layer-reference); the full mapping is in its
`evidence/findings_to_checks.md`, the history in [CHANGES.md](CHANGES.md)):

| Tool or check | What B-100 showed |
|---|---|
| [tools/fab_stock.py](tools/fab_stock.py), [tools/fab_report.py](tools/fab_report.py) | three BOM part numbers did not exist; the assembler found them at quotation. Every part number is now looked up before release, and one found nowhere fails |
| [tools/stackup_check.py](tools/stackup_check.py) (`fab_ready` check `symmetry`) | a 1 oz layer opposite a 0.5 oz layer passed every gate; a board house returned it at quotation |
| Fill-order stability (refill, then check that a second refill changes nothing; analyses read stored fills) | a connection flipped twice after a plain re-save reordered the zones |
| Simulation reports bound to the board file's SHA-256 | reports made on an earlier layout were still being counted |
| Guards for the route tidier (connectivity per edit group after reload, no longer or narrower power copper, no pour cut, no sharper corner) and the guarded fixers built on them | four tidy edits changed a net's connectivity, seen only on reload |
| [tools/route_audit.py](tools/route_audit.py) joins a track end by its round end, as KiCad does | 64 "dangling ends" on the board were ends overlapping their pad; 4 were real |
| [tools/fab_ready.py](tools/fab_ready.py) no longer mistakes an all-digit part number for a value; stack-up Dk lesson for boards over 10 layers | found preparing the board's fab package |

## The worked example

The bundled example (`examples/alpha15/`) ports an open board, the **Koheron
ALPHA15** — a dual 18-bit 15 Msps acquisition board built around a Zynq
XC7Z020 — onto a **Microchip PolarFire SoC MPFS095T**. Everything outside
`examples/` is board-agnostic; tests and skills reach the example through
`examples/alpha15/example_board.py`.

```bash
python -m bdgen.cli report example_board xc7z020_clg400 mpfs095t_fcvg484 \
       --candidates mpfs095t_fcvg784
```

### What the framework found

The original board needs **two fabric I/O voltages at once**: 2.5 V for the LTC2387-18
LVDS pairs, the configuration SPI and the 2.5 V expansion I/O, and 3.3 V for the
AD9747's 32-bit parallel bus and the 3.3 V expansion I/O. It fits the Zynq
exactly — 48 pins in bank 34 at 2.5 V, 48 in bank 35 at 3.3 V.

`MPFS095T-FCVG484` bonds out only **one** bank that can reach either voltage:

| Bank | Type | Permitted supply |
|-----|------|------------------|
| 0 | HSIO | 1.2 / 1.5 / 1.8 V |
| 1 | GPIO | 1.2 / 1.5 / 1.8 / 2.5 / 3.3 V |

Bank 1 takes the 2.5 V world; the 3.3 V groups then have nowhere to go. The
framework refuses to "solve" this by re-standardising the DAC bus, because the
spec marks that group `level_fixed`: the AD9747's `DVDD33` is specified at 3.3 V
and sets the parallel bus logic level, with no 2.5 V option in the datasheet.

**Verdict: MPFS095T-FCVG484 cannot host the board unchanged.**
**MPFS095T-FCVG784 — same 93K die, 784 balls — bonds out a second GPIO bank
(bank 9) and does.**

### What the port actually costs

| | Zynq XC7Z020-2CLG400I | MPFS095T-1FCVG784I |
|---|---|---|
| Processor | 2× ARM Cortex-A9 | 4× SiFive U54 RV64GC + E51 monitor |
| Toolchain | Vivado | Libero SoC |
| Fabric banks | 34, 35 (PL) | 0, 8 (HSIO), 1, 9 (GPIO) |
| Core rails | VCCINT/VCCBRAM/VCCAUX/VCCPINT/VCCPAUX/VCCPLL/VCCADC | VDD 1.05 / VDD18 / VDD25 (+ transceiver rails) |
| Configuration | SRAM — needs a bitstream ROM | **Flash — bitstream is on-die** |
| Ethernet | PS ENET0, RGMII to a PHY | MSS GEM0, **SGMII on bank 5** to a VSC8552 |
| Memory | PS DDR3 | MSS DDR4 |
| SD card | PS SD0 | MSS SDIO on bank 4 — **shares pins with eMMC** |
| Transceivers | none | 4 lanes @ 12.7 Gbps |

Three consequences the framework surfaces on its own:

1. **The boot flash changes role.** PolarFire fabric is flash-configured, so the
   SPI-NOR no longer holds a bitstream — only the Hart Software Services payload.
2. **Ethernet must go SGMII.** RGMII would need ~14 of the 38 bonded MSS I/O; USB
   (12) + SDIO (10) + QSPI (6) + UARTs and I²C already claim 36. The rule
   `fpga.peripheral_conflict` catches the overflow.
3. **The power tree is rebuilt** for the vendor's `VDD → VDD18 → VDD25` order,
   which is why a sequencing PMIC appears in the ported design.

### The ported board

```bash
python -m bdgen.cli check  example_board --package FCVG784
python -m bdgen.cli export example_board --package FCVG784 \
       --formats netlist,schematic,project,json,erc,bom,pdf
```

470 placed parts, 396 nets, 20 rails. **0 errors from the board-design-generator rule engine and
0 errors from real KiCad 10 ERC.** Ask for `--package FCVG484` and it correctly
refuses:

```
ERROR  fpga.bind_plan  MPFS095T-1FCVG484I cannot host 2 signal group(s):
                       rf_dac_data, exp_iob -- the netlist is missing every
                       signal in them
```

### Notes on the example

* **The board can be built two ways.** The example's monolithic capture
  (`example_board.build`) can be transformed (`example_board.example_carrier`) into the
  arrangement the real product uses, with the SoC on a 200-pin SO-DIMM module:
  112 parts move and 142 nets cross the boundary.
* **The split shortens the wiring by 25%** — carrier HPWL 10734 mm against
  the monolithic 14282 — but that figure moved four times before settling, and
  every move was the mezzanine connector model rather than the placer:
  26% and 16% with Hirose FX10 sockets 20–40% too small, *−3%* with the stock
  SO-DIMM footprint, and 25% once the connector was right. Only the last is
  based on a part selected by measurement, on the correct side of the interface,
  with its courtyard representing the socket instead of the module.
  .
  The lesson is not about the number. A comparison between two builds is only as
  good as the model of what differs between them, and the thing that differed
  was the part nobody had measured.
* **The module envelope is not modelled.** A SO-DIMM stands over the carrier and
  clips down a few millimetres above it, so tall parts cannot sit under it and
  low-profile ones can. Every keepout this framework has is exclusive, so there
  is nowhere to say that. See `TODO.md`.
* `MPFS095T_FABRIC_IO` splits the vendor-listed 276 fabric I/O across banks by
  estimate. Which banks *exist* is documented and exact; the split is not.

---

## CLI

```
bdgen parts [--search TERM]              list the library
bdgen describe PART                      banks, rails, pins, attributes
bdgen bind SPEC PART                     solve bank assignment
bdgen report SPEC REF TARGET             full device-swap analysis
bdgen check DESIGN [--severity ...]      run all 88 rules
bdgen routability BOARD.kicad_pcb        BGA escape, congestion and via budget
                                         of a placement, per region (--png, --json)
bdgen export DESIGN [--formats ...]      KiCad output + headless ERC
bdgen tools | bdgen tool NAME k=v        the raw JSON tool surface
```

Exit codes: `0` clean, `2` infeasible or errors present.

## Architecture

| Module | Role |
|---|---|
| `bdgen/model.py` | Part, Pin, Bank, Net, Rail, Design. `connect()` validates every pin. |
| `bdgen/spec.py` | `BoardSpec` — what the board does, with no device named. |
| `bdgen/port.py` | Binds a spec to a device. Bank assignment as graph colouring. |
| `bdgen/synth.py` | Turns a bind plan into real pins and nets. |
| `bdgen/rules/` | 88 rules across ERC, power, FPGA I/O, decoupling, signal integrity and layout. |
| `bdgen/layout/` | Placement and routing: clustering, cost model, placers, legaliser, router, mechanical features. |
| `bdgen/library/` | Devices, KiCad symbol import, footprint resolution. |
| `bdgen/backends/kicad.py` | Netlist and schematic emitters (flat, or a paginated hierarchy when the design declares `schematic_blocks`: a contents page plus one or more capped sheets per functional block), `kicad-cli` driver. |
| `bdgen/agent.py` | The JSON tool surface a model drives. |
| `bdgen/sexpr.py` | Dependency-free S-expression reader/writer. |

### Where the data comes from

Pin data is grounded wherever possible rather than invented:

* **KiCad's own symbol libraries** supply real pin numbers, electrical types and
  footprints for the DDR4, PHY, flash, EEPROM, sensors, regulators, switches and
  connectors — 223 libraries, imported directly.
* **Vendor documentation** supplies the device structure: bank topology from
  Table 1-1 of DS60001692E, supply rails and tolerances from the PolarFire SoC
  datasheet DS00004248, MSS peripheral maps from the MSS Configurator.
* **Footprints are validated** against the 15,447 installed KiCad footprints;
  anything that does not resolve exactly is substituted and reported.

Anything *not* grounded is tagged. Ball numbers for the big BGAs and pin numbers
for the four hand-written converters are generated placeholders, and
`fpga.provisional_pins` reports every one of them — a design can never be
declared release-ready on invented balls. `devices.import_ppat()` swaps in
Microchip's real Packaging Pin Assignment Table when you have it.

## The rule engine

Every violation carries a rule id, a severity, the exact refs and nets involved,
and a `fix` dict:

```json
{
  "rule": "fpga.bank_voltage_legal",
  "severity": "error",
  "message": "U1 bank 0 set to 3.3 V; hsio bank permits 1.2, 1.5, 1.8",
  "refs": ["U1"],
  "fix": {"action": "set_bank_voltage", "ref": "U1", "bank": "0",
          "allowed": [1.2, 1.5, 1.8]}
}
```

Rules span ERC (`erc.*`), the power tree (`power.*` — sourcing, headroom,
budget, sequencing, decoupling), FPGA I/O (`fpga.*` — bank voltages, I/O
standards, differential pair integrity, hard-peripheral contention, bind-plan
realisation) and signal-integrity intent (`si.*`).

## Tests

```bash
python -m pytest tests -q       # or: python -m pytest tests/test_bdgen.py -q -k <pattern>
python -m harness regress .     # the regression cases under regress/cases/
```

Tests that need KiCad or LTspice skip when they are not installed. The GitHub Actions workflow runs the suite, with KiCad 9 installed,
on every push and pull request.

The load-bearing ones assert the framework **rejects** bad designs: an illegal
bank voltage, SDIO and eMMC both enabled, an LDO with no headroom, an
over-budget rail, a nonexistent pin, and a schematic whose labels would merge
two nets.

## License

MIT, see [LICENSE](LICENSE). Third-party files keep their own licences: `vendor/SoC_PolarFire.lib` is under the
KiCad Library Licence (CC-BY-SA 4.0 with the KiCad library exception, see [vendor/README.md](vendor/README.md)), and
symbols and footprints imported from an installed KiCad keep KiCad's library licence.
