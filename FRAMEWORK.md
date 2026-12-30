<!-- doc: title="Using board-design-generator as the board-design framework" status=draft date=2026-12-28 owner=boltz-jl -->
# Using board-design-generator as the board-design framework

board-design-generator is an agent-operable board design framework: a **generator** (parts, schematic, placement and routing
from a design written in code), a **process** (stage gates, the skills and agents, the repair and regression
harness) and **clean-up and checks** (guarded fixers, rules with fix hints, headless KiCad ERC and DRC), with the
learnings that go with them. Each board lives in its own design repo and includes board-design-generator as a
git submodule. The framework holds nothing specific to a proprietary design. A session working in a design repo starts
with [USING.md](USING.md).

## The boundary: what goes where

| In the framework (this repo) | In the design repo |
|---|---|
| the design model, rules, KiCad backends, placement and routing engines | the design: parts chosen, nets, blocks, floorplan, stackup choice |
| parts whose data comes from public datasheets, with the source cited | parts under NDA or with confidential data; design-specific pin maps |
| generic learnings: a practice, a pitfall, a measured rule of thumb | the evidence and numbers from that design |
| skills and agents that apply to any board | decisions (`DECISIONS.md`), reviews, generated output |
| `examples/`: one open board, ported as the bundled worked example and regression fixture | |

Before anything moves from a design repo into the framework, strip it of the design's names, nets, part
choices, dimensions and results. A learning is written as "on a 0.8 mm BGA, one trace per channel between
via rows; plan the layer per byte lane before routing", not as "on our board, U2 row P was blocked by A5".
If a learning cannot be stated without the design's details, it stays in the design repo.

## Design repo layout

```
my-board/
  bdgen/                 submodule: this framework, pinned to a commit
  design/                the board in code: spec, parts selection, circuit, blocks, floorplan, stackup
  hw/                    generated KiCad output (schematic, placement, routing boards) and reports
  docs/                  decisions, reviews, ICDs
  .claude/               the design's own skills/notes; the framework's skills come with the plugin
```

Set up:

```
git submodule add https://github.com/boltz-jl/board-design-generator.git bdgen
git submodule update --init
python -m pip install -e bdgen          # or put bdgen on PYTHONPATH
set BDGEN_DESIGN_PATH=design            # where board-design-generator's agent and CLI look for design modules
```

The skills and agents come as a Claude Code plugin (`.claude-plugin/` in this repo, which is also its own
marketplace). A design repo enables it for everyone who works in it, in its committed
`.claude/settings.json`:

```json
{
  "extraKnownMarketplaces": {
    "bdgen-marketplace": {"source": {"source": "git", "url": "https://github.com/boltz-jl/board-design-generator.git", "ref": "main"}}
  },
  "enabledPlugins": {"bdgen@bdgen-marketplace": true}
}
```

Each person still installs it once on their machine (`claude plugin install bdgen@bdgen-marketplace`).
Skills under `bdgen/.claude/skills` would also load on their own once Claude reads a file inside the
submodule; if a skill then shows twice (bare and as `bdgen:<skill>`), use the plugin one.

Update the framework in a design repo deliberately (`git -C bdgen pull`, run the design's checks, commit
the new submodule pointer), so a design never changes because the framework moved underneath it.

## Stages and gates

A board moves through ten stages in order. Each stage has a gate, and the next stage does not start until
the gate passes; a change late in the flow (a part swapped, a footprint fixed) sends the board back to the
earliest stage it touches, and every gate from there is run again. `tools/stage_gate.py` runs a design's
gates (declared in its `stages.toml`) in this order and reports the stage the board has really reached;
`status --md` writes that as a page for the design record, `--quick` skips gates marked heavy. It runs on the
harness runtime ("The harness runtime" below), which adds the checkpoint, the resume brief and the repair loop.

| # | Stage (key) | Output | Gate (typical commands) |
|---|---|---|---|
| 0 | Requirements and interfaces (`requirements`) | requirements, interface documents | signed off (signoff gate on the document's status line); interfaces consistent across units (`icd_check.py`) |
| 1 | Part selection (`part-selection`) | BOM with exact ordering codes | every part number in the register (`part_register.py init`), ordering code decoded, availability and grade checked |
| 2 | Part intake (`part-intake`) | symbols, pin tables, footprints | `part_register.py gate`: every non-passive footprint compared with its datasheet and "match" |
| 3 | Schematic (`schematic`) | schematic, netlist, BOM | ERC clean, rule checks (`design-check` skill), `pad_coverage.py`, interfaces consistent across units again (`icd_check.py`), readability review of the rendered pages signed off (`knowledge/schematic_generation.md`: integrated, wired, organised by function, no sparse pages) |
| 4 | Pre-layout analysis (`analysis`) | power budget, protection thresholds and fast-trip response, timing, thermal budget, regulator stability, power-up and power-down sequence and inrush, worst-case circuit analysis, reset coverage, supervisor firmware fault injection; pre-layout signal and power integrity with the routing-rules table; EMC plan; first pass of derating, vibration and shock, environmental effects per part and FMECA; reliability estimate; mass and mechanical budget; the design document | each margin inside its limit (the design's own checker scripts); `knowledge/analysis_checklist.md` items 1-4, 17-24 and the stage-4 first pass of 9, 11, 13, 14; design document with a chapter per discipline (`design_document.md`, item 25) |
| 5 | Floorplan and placement (`placement`) | placed board | courtyard and height checks, placement rules (`placement-practice` skill), parts in functional groups and mounting-hole copper keep-outs (`board-layout` skill), the placement rendered and looked at |
| 6 | Routing (`routing`) | routed board | DRC clean with 0 unconnected at all severities against the fab's rule file, `verify_board` (with `--practice`: the `route.*` rules, `knowledge/routing_rules.md`), locked copper unchanged except as intended, `route_audit.py`, `route_metrics.py` at 0 jogs, odd angles, acute and unmitred corners, copper plots looked at (`board-layout` skill), length and skew checks |
| 7 | Post-layout simulation (`post-layout`) | SI, PDN, thermal, return-path, copper current, crosstalk, power-stage parasitics and DFM reports, as the board's contents require (`post-layout-analysis` skill) | each result inside its pass criterion; `knowledge/analysis_checklist.md` items 1 and 5-8; an item judged not applicable recorded with its reason |
| 8 | Release (`release`) | fab package (`fab-release` skill: `tools/fab_ready.py`, `tools/fab_outputs.py`, `tools/fab_requirements.py`): Gerbers, drill, BOM, placement file, notes; derating, jitter, mechanical, environmental, FMECA, materials and FPGA-fit signoffs where they apply | stages 2-7 re-run on the final files, package checked, every requirement met, not yet shown or waived by the owner (`fab_requirements.py check`); checklist items 9-16, 22 and 23 signed off or marked not applicable; design document regenerated from the final board (item 25) |
| 9 | Bring-up (`bring-up`) | test results | the test plan's results recorded |

Rules: a gate is a command (exit 0 = pass) or a signoff (a file that exists and says so), never a
statement in a chat; a stage with no gate does not pass; a gate is not loosened to make it pass (an allow
list entry cites the datasheet line that justifies it). `examples/stages.example.toml` is a starting file.

Turnkey path: when a supplier does the layout and assembly, a vendor package is released after stage 4, built by a
gated builder that refuses to run while a stage 0-4 gate fails without an owner-written waiver, checks every part
and the neutrality of every file, and is reviewed independently before release (`knowledge/vendor_package.md`).
The in-house layout (stages 5-7) may run in parallel; the post-layout analyses then run on both layouts.

**Interfaces between units.** A unit that checks only its own pin table can pass every gate and still clash
with another unit on a shared connector. When a board is one unit of a system (a stack, a backplane, a
harnessed set of boxes), stages 0 and 3 add an interface-consistency gate: `tools/icd_check.py` compares the
system ICD with every unit's pin tables (same signal per pin, one driver, safety lines alone on their pins, no
unit on another unit's pin, matching directions and levels) and exits 1 on any error. The `system-engineer`
agent runs it, reviews what a script cannot see (pull resistors, safe states, power numbers, bought boards,
open items) and drafts change requests; it never edits another unit's repo. It is also run whenever a
connector pin, ICD row or pin map changes, and before release (`knowledge/system_engineering.md`).

## The harness runtime

The stage gates run on `harness/`, a small shared runtime (standard library, Python 3.11+) vendored byte-identical
from its source at version `harness/VERSION`; never edit it here (`harness/README.md`, spec in its docstrings). It
adds state and feedback to the gates, so an agent can stop and pick up again without the chat history:

| Need | Command (from the design directory) | What it does |
|---|---|---|
| where the board is | `python <bdgen>/tools/stage_gate.py status --design . [--quick]` | unchanged table; every run also writes `.harness/checkpoint.json` |
| checkpoint and resume | `python <bdgen>/tools/bdgen_harness.py run --all --resume` | input hashes per stage; a passed stage whose inputs, gates or upstream changed is `stale`; `--resume` skips fresh passes |
| resume brief | `bdgen_harness.py brief` | a short Markdown page: stage reached, failing gates with their top violations, open questions, last decisions. Read it first in a new session |
| decisions and questions | `bdgen_harness.py note decision "..." --stage routing --rejected "..." --why "..."` | kept in the checkpoint, shown by `brief` |
| repair loop | `bdgen_harness.py repair routing [--dry-run]` | runs the stage, applies only fixes marked mechanical with a registered `[[fixer]]`, re-runs; stops on green, no progress, budget or a fixer that touched other files, and writes `.harness/blocker.md` (with the fixer proposals waiting for approval) |
| fixer proposals | `bdgen_harness.py fixers proposals`, `fixers approve ID`, `fixers reject ID --why ...`, `fixers promote` | review and apply what a fixer below the auto threshold proposed; outcome history and the promotion rule |
| regression suite | `python -m harness regress` (in board-design-generator) | `regress/cases/*/case.toml`: one case per lesson, each naming its `origin` |

`bdgen_harness.py` is `python -m harness` with board-design-generator's adapters registered and `{bdgen}` filled in. A design's
existing `stages.toml` works unchanged with both entry points. A gate may also write its findings to `{violations}`
and name an `adapter`, so a failure arrives as structured violations (id, severity, location, fix) instead of an
output tail: `bdgen-rules` (rule engine, fix hints carried over), `bdgen-fab-ready` (`fab_ready.py --json`),
`bdgen-drc` (`drc_gate.py --json`), `bdgen-route-metrics` (`route_metrics.py --json --fail`); see
`bdgen/harness_adapter.py`. `.harness/` holds run state: a design commits the checkpoint or ignores the folder, its
choice.

**Mechanical fixes.** A fix is mechanical only where a registered board-design-generator fixer applies it without judgement
(`bdgen/fixers.py`; `python <bdgen>/tools/harness_fixers.py list`). Each fixer names the violation ids it addresses,
its confidence and its scope (the kinds of change it may make, e.g. `via:add`, `track:change`); the design registers
them all with one `[[fixer]]`, action `bdgen-fix` (`examples/stages.example.toml`). Every run works on a copy of the
board with its project files and is refused, leaving the board as it was, if it removed or changed a locked item,
made a change outside its scope or nothing at all, or if KiCad's DRC shows any count higher than before (unconnected,
errors, warnings, or any one violation type); the old board is kept under `.harness/`.

| Fixer | Violation ids | Confidence | May change |
|---|---|---|---|
| `fill-zones` | `prov.board_planes` (rule hint `fill_zones`) | 0.9 auto | zone fills |
| `stitch-pads` | `drc.unconnected` with an SMD pad on a plane net | 0.8 auto | adds vias and tracks |
| `tidy-routes` | `route.jog`, `route.odd-angle`, `route.acute-corner`, `route.right-angle-corner` | 0.75 auto | unlocked tracks, via positions |
| `rm-dangling` | `drc.track_dangling`, `drc.via_dangling` (the finding's nets only) | 0.6 propose | removes tracks and vias |
| `angle-fix` | `route.jog`, `route.odd-angle`, `route.right-angle-corner` | 0.6 propose | unlocked tracks, via positions |
| `redraw45` | the four `route.*` ids | 0.5 propose | unlocked tracks |
| `via-nudge` | `drc.clearance`, `drc.hole_clearance`, `drc.hole_to_hole`, `drc.copper_edge_clearance` on a via | 0.4 propose | that via and its track ends |
| `part-nudge` | `drc.courtyards_overlap` | 0.4 propose | one unlocked footprint |

A fixer at or above the repair threshold (`--min-confidence`, 0.7) is applied (`auto`). One below it runs in
`propose` mode: the guard runs the same way, but the board is left alone and `.harness/proposals/<id>/` gets a
summary (DRC counts before and after, every item changed), a patch and both boards; the repair blocker lists it, and
`bdgen_harness.py fixers approve <id>` applies it only if the board has not changed since (`reject <id> --why ...`
otherwise). Every outcome (applied, refused, rolled-back, proposed, approved, rejected, stale) is a line in
`.harness/fixer_history.jsonl`. **Promotion rule:** a fixer moves from propose to auto when
`harness_fixers.py promote <history files or design dirs>` shows 5 clean outcomes (applied or approved) on at least
3 distinct boards since its last rollback or rejected proposal; the confidence is raised in `bdgen/fixers.py` by a
PR that quotes that output. A rollback of an auto fixer, or a rejection, sends it back to propose the same way.
A design may demote a fixer for itself or give its tool the fab's clearances (`.harness/fixers.toml`), never promote
one. Every other hint (add decoupling, assign a part number, regenerate the fab package) is passed on for a person
or an agent to decide. The loop is not a way round a gate: it never loosens one, and its blocker page is the
hand-over when it stops.

**Regression suite.** Each lesson that a tool can check gets a case in `regress/cases/<id>/`: `case.toml` (id,
`origin` = where it was learned, `run`, `expect_exit`, optional `expect_violations`) and small fixtures beside it.
KiCad tools run against the stand-in `pcbnew` in `regress/lib/` (geometry as KiCad's where a case depends on it), so
the suite runs without KiCad; `tests/test_harness_bdgen.py` runs it with the tests. A known open finding is a case
with `status = "expected-fail"` and its reason; when it is fixed the case reports `unexpected-pass` and is switched
to active. A new tool lesson in `knowledge/` comes with a case where a script can show it.

**Specialist agents.** For what a script cannot judge, `.claude/agents/` holds reviewers (evidence, board, signal, power and heat,
system), one layout agent and a lesson curator; the rules they share are in `knowledge/agent_teams.md`. A review is a record tied to
the SHA-256 of the files looked at, so it expires when they change. A design makes them a gate with, for example,
`run = "python -I {bdgen}/tools/agent_review.py check --design . --need evidence-checker,board-reviewer"`.

**Stages side by side.** `python -I <bdgen>/tools/parallel_stages.py --design . [--jobs 3] [--resume]` runs stages whose
dependencies have passed together, each in its own copy of the design. A stage must declare what it writes (`outputs` in
`stages.toml`); an undeclared write, two stages writing one file, or a design that changed meanwhile fails the stage instead of being merged.

**Join points.** A `[[stage]]` whose gate runs `python -I {bdgen}/tools/agent_join.py join {stage} --apply --violations {violations}`
is a place where the work of agents or stages that ran side by side is joined before the flow goes on. Each agent hands over a change
set (`agent_join.py record`: the files' SHA-256 before, the objects changed after: parts, copper per net, rule and parameter values,
BOM lines). The join refuses two agents changing one object differently, a change that breaks the design contract (`contract.toml`
with the layout requirements: outline, stack-up, locked parts and nets, keep-outs, regions, edges, net classes, pins, part list,
limits) and a change made on a stale input, until it is resolved or the owner waives it with who and why. Stages that feed a join
point under `parallel_stages.py` become change sets for it. Rules for the agents: `knowledge/agent_teams.md` "Join points".

**Private layers.** A team that keeps project rules, records or data private forks this repo and adds them as a
layer: generic changes (code, rules, skills, knowledge, regression cases) land here first by PR, and the fork merges
this repo's `main`; only the files the fork owns (its working rules, change log, open items, project checks) stay in
the fork. Before proposing a change here from a fork, scan it with the fork's own terms file, which never comes here:
`python -m harness boundary --design <checkout> --terms <terms file>` (exit 1 with file, line and term on any hit).

## The flow

```
parts library ─► circuit (Python) ─► checks ─► schematic, netlist, BOM, design rules
                                        │
                                        ▼
         floorplan (blocks) ─► placement in blocks ─► fan-out / escape ─► routing ─► checks
```

1. **Parts.** `part-intake` skill. Every pin from a cited source (datasheet table or vendor file);
   placeholders are reported until replaced. Every part number also gets a row in the design's datasheet
   register (`tools/part_register.py`: datasheet, revision, SHA-256, footprint basis, land-pattern check
   with the numbers compared), and `tools/pad_coverage.py` lists footprint pads no symbol pin covers. Both
   are gates before a board goes out: the register passes only when every non-passive part is "match", and
   pad coverage only when each uncovered pad is allowed by a cited datasheet line
   (`knowledge/part_verification.md`).
2. **Circuit.** Parts, nets, rails and reusable sub-circuits in Python. Constraints (net class,
   impedance, differential pair, length group, via limit) are attached here once and flow to the rules,
   the KiCad design rules and the routers.
3. **Checks.** `design-check` skill: the rule engine (structured findings with fix hints), KiCad ERC/DRC,
   pin-data provenance.
4. **Floorplan and placement: block-first by default.** A floorplan of blocks (by a person or an agent,
   reviewed as a picture), deterministic placement of each block's parts inside it, then the electrical
   acceptance measures (decoupling loop, oscillator to consumer, regulator to load, port nets, matched
   skew). The optimiser in `bdgen/layout` is an option for refining inside blocks, not the default:
   see `docs/RETROSPECTIVE.md` for why global metrics alone gave electrically wrong placements.
5. **Routing**, after the scripted fan-out and escape, in three steps and a finish. Boards are never sent to cloud
   routing services.
   1. **Pre-route the critical nets and lock them.** `bdgen.layout.critical.classify()` lists them with a
      reason each: memory buses, differential pairs, clocks (oscillator and crystal nets, clock pins),
      analog and sense traces (Kelvin pairs, regulator feedback, references), and the power rails that
      are not planes (including the current path through shunts). Route these by hand in KiCad, or by
      their own script under their rules (DDR: plan the bus, then route, `knowledge/ddr4_routing.md`),
      and **lock** them. Locked copper is the hand-over: it marks a net as done by a person.
      Length matching belongs to this step: `tools/length_tune.py --locked --add NET=MM` lays serpentines
      on the net's straight tracks (outside the BGA courtyards given with `--avoid`), clear of other
      copper by the given clearances, and keeps the lock. For a layout generated by `bdgen.layout`,
      `pipeline.route_stage` does this step in memory before the board is written: pairs routed coupled,
      intra-pair skew and the requirements' length groups tuned with the same bump geometry, and its own
      copper gated against the rules (`routing:` in the requirements YAML, `bdgen/layout/spec.py`).
   2. **Autoroute the rest with Freerouting**, locally, in batches: GPIO, buses, general passive
      connections. A net in the step-1 list or with any locked copper is never given to the autorouter,
      not even to reroute around a stuck net.
   3. **Clean up.** `tools/route_cleanup.py` does the mechanical part on unlocked copper (merges collinear
      pieces, removes dangling stubs, duplicate tracks and single-layer vias, every change checked against
      connectivity and the saved board checked again)
      and lists what needs judgement with coordinates: acute and right angles, short jogs, nets with too
      many vias. The person then spends 15 to 30 minutes on that list and the board's look, then DRC.
      Single fixes from the command line (move a part, add a via with its tie, remove a track) go through
      `tools/board_edit.py`, which reloads the saved board and checks the net of every item it added.
      For pins with no way out: `tools/via_site.py` (what blocks a via, where one fits),
      `tools/fit_part.py` (where a part fits, each pad clear of other nets) and `tools/part_remove.py`
      (remove a part and list the copper that only served it).
   4. **Finish and tidy** to the rules for every net (`knowledge/routing_practice.md`): long runs off the
      outer layers (`tools/move_inside.py`, `tools/restore_runs.py`), exact joints and 45/90-degree runs
      (`tools/tidy_routes.py`), dead ends by KiCad's DRC (`tools/rm_dangling.py`), loops on signal nets
      (`tools/prune_loops.py`); measured by `tools/route_audit.py`, `tools/overlap_joints.py` and
      `tools/pair_together.py`. Teardrops last. Build standard: `knowledge/pcb_standards.md`.

   Late changes to a routed board: `tools/place_new.py` finds spots for new parts with their real
   footprints, `tools/sync_netlist.py` carries a changed netlist onto the board keeping its copper.

## Learnings and skills

- `knowledge/`: generic learnings, one file per topic, each entry with where it was learned (design and
  date, no proprietary details) and how sure it is (measured, observed once, from a reference).
- `.claude/skills/`: how to do a task with the framework. A skill is updated when a learning changes how
  the task should be done; the learning itself goes in `knowledge/`.
- `docs/RETROSPECTIVE.md` and `TODO.md`: the framework's own history and open work.

## Machine settings

| variable | default | used by |
|---|---|---|
| `BDGEN_DESIGN_PATH` | current directory | agent and CLI: where design modules are imported from |
| `KICAD_SYMBOL_DIR` | searched in the standard KiCad install locations | KiCad symbol libraries |
| `KICAD_CLI` | searched in the standard KiCad install locations | kicad-cli (ERC, DRC, exports) |
| `BDGEN_PYLIB` | unset | `tools/_boardgeo.py`: a folder holding shapely for KiCad's Python (`redraw45.py`, `stitch_pads.py`, `clear_spot.py`, `hole_spot.py`); or `--pylib DIR` |
| `BDGEN_JAVA` | `java` on the PATH | Freerouting |
| `BDGEN_FREEROUTING_JAR` | `~/tools/freerouting/freerouting-2.3.0.jar` | Freerouting |
| `BDGEN_FREEROUTING_ARGS` | empty | `tools/freeroute.py`: extra Freerouting 2.x settings as `--key=value` words, e.g. `--router.fanout.enabled=false --gui.enabled=false` |
| `BDGEN_FREEROUTING_VIA_IN_PAD` | off | `tools/freeroute.py`: allow vias inside SMD pads (filled and capped via-in-pad builds only); 1/0, true/false, yes/no, on/off |

`tools/freeroute.py` always runs Java with `-Djava.awt.headless=true`: with a GUI, an exception inside Freerouting
opens a dialog nobody sees and the run blocks until its timeout.
