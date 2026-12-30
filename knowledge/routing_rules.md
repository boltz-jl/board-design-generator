<!-- doc: title="Routing practice: what is checked on the board, by which rule, and what stays guidance" status=current date=2026-12-30 owner=boltz-jl -->
# Routing practice: what is checked, by which rule, and what stays guidance

Every routing-practice statement in [routing_practice.md](routing_practice.md),
[routing_completion.md](routing_completion.md) and the `board-layout` skill that can be judged on a `.kicad_pcb`,
and where it is judged. The rules are in `bdgen/route_rules.py` (plain Python, no KiCad), run by
`bdgen verify BOARD --practice [--layout-spec REQ.yaml]` (`verify_board(..., practice=...)`) and by
`tools/route_rules.py BOARD [--layout-spec REQ.yaml] [--waivers W.toml] [--json OUT] [--fail]`. The statements
themselves, and why they hold, stay in the documents they come from; this page only says how each is checked.

## How the rules behave

- **Severity.** Every `route.*` rule is a warning. None of them is a fabrication or connectivity defect: those are
  KiCad's DRC findings, which `verify_board` already judges (dangling copper, unconnected items, edge clearance).
  Practice findings never make a verdict unacceptable; `tools/route_rules.py --fail` makes them a routing gate.
- **Locked copper** is reported like any other, with `[locked]` at the end of the message and `data.locked` set.
  The harness adapter offers no mechanical fix for a locked finding.
- **Where.** Each finding names the net, the layer and the coordinates (`data.xy`), and the part and pad where
  there is one.
- **Declarations.** Rules that need a number the board does not carry (skew and gap tolerances, length groups, a
  stitching frequency) read the layout requirements' `routing:` section (`bdgen/layout/spec.py`). Without it they
  are listed as *not checked*, never as passed.
- **Waivers** are the `verify.Waiver` of the DRC waivers with a rule id as `type`: a bound (`max_count`), a reason,
  and optionally `refs` and `nets` (globs) the finding must involve. A waiver with no reason is refused; a waiver
  whose bound is exceeded waives nothing, so growth is seen (`tools/route_rules.py --waivers`, `[[waiver]]` tables in
  TOML).
- **Fixes.** Through the harness adapter `bdgen-rules`, the style rules get the registered fixers for their id
  (tidy-routes, angle-fix, redraw45) and `route.plane-pad-via` gets stitch-pads, each under its scope check and DRC
  guard (`bdgen/fixers.py`).

## The rules

| id | what it reports | threshold |
|---|---|---|
| `route.jog` | a piece shorter than 0.25 mm between two bends, neither end on a pad or via; a 45-degree mitre leg is not a jog | `bdgen.routegeo.JOG_MM` |
| `route.odd-angle` | a segment longer than 0.05 mm more than 1 degree off a multiple of 45 | |
| `route.acute-corner` | two segments meeting at under 89 degrees | |
| `route.right-angle-corner` | an unmitred corner of 89 to 91 degrees | |
| `route.redundant-track` | a zero-length segment, or a second copy of a segment | |
| `route.width-per-class` | a net with a track width other than the one its net class (from the `.kicad_pro`) mostly runs at on that layer; a narrower piece up to 2 mm into a pad is a neck-down and not reported | `Options.neckdown_mm` |
| `route.via-hop` | a net leaving a layer through a via for at most 5 mm on another layer, back through a second via, where the straight line between the vias on the first layer crosses another net's track | `Options.hop_max_mm` |
| `route.plane-pad-via` | an SMD pad on a plane net (a net with a pour on an inner or power layer) with no via in the pad, no pour of its net on its layer, and no via reached by its stub before another pad | |
| `route.track-through-pour` | a signal track running more than 3 mm inside the outline of another net's pour on its layer (ground pours skipped) | `Options.notch_mm`, `Options.pour_skip` |
| `route.pair-exit` | the two halves of a pair leaving pads under 0.65 mm apart in parallel, at a gap other than the declared `pair_gap_mm` | `Options.fine_pitch_mm` |
| `route.pair-skew` | a pair's length difference over its tolerance (`pair_skew_mm` by pair, class, default; a length group's override; a class `skew_ps` over `delay_ps_per_mm`) | declared |
| `route.pair-gap` | more than 0.5 mm of a pair's coupled length off the declared `pair_gap_mm` by more than max(0.02 mm, 10 %) | declared |
| `route.length-group` | a length group's spread (a pair counts as the mean of its halves) over its `tolerance_mm` | declared |
| `route.outer-run` | a signal run longer than 5 mm on an outer layer, on a board with inner signal layers (power and ground nets exempt) | `Options.outer_max_mm` |
| `route.stitch-pitch` | a stitching via (no track on it) whose nearest stitching via of the same net is farther than λ/20 at the declared `routing.stitching.max_freq_ghz` | declared |

Pairs are the nets `routing.pairs` declares and the `*_P`/`*_N` nets whose partner exists (`bdgen.layout.pairs`),
never a lone `_N`. Lengths are the sum of a net's tracks and arcs; vias are not counted.

## Inventory of the statements

Status: **rule** (checked by the rule named), **checked elsewhere** (already judged by KiCad's DRC, another board-design-generator
rule or a tool), **guidance** (left to a person, with the reason).

| statement (source) | status | where, or why not |
|---|---|---|
| 0/45/90 only, no odd angles (practice: geometry; skill 2) | rule | `route.odd-angle` |
| no piece under 0.25 mm between bends (practice: lessons 2026-12; skill 2) | rule | `route.jog` |
| every corner mitred (skill 2) | rule | `route.right-angle-corner` |
| no acute corners (practice: geometry) | rule | `route.acute-corner` |
| zero-length and duplicate tracks (route_audit) | rule | `route.redundant-track` |
| one width per net class (skill 2) | rule | `route.width-per-class` (per layer, so an impedance plan with one width per layer is not reported) |
| never a via pair to hop one track in open space (skill 2; practice: look at the copper) | rule | `route.via-hop` ("open space" is approximated by "no pad at either via") |
| every SMD plane-net pad has its own stub and via (skill 2; completion: pass order) | rule | `route.plane-pad-via` |
| signal tracks through another net's power pour on a signal layer (skill 2, pcb-router; completion: signals across a supply pour) | rule | `route.track-through-pour` (the pour's outline, not its fill, so the measure does not depend on a refill) |
| a fine-pitch pair's parallel exits (practice: 14-layer lessons; skill 3) | rule | `route.pair-exit` |
| pair skew within the declared tolerance (`routing:`) | rule | `route.pair-skew`; the route stage also tunes and reports it in memory (`pipeline.route_stage`) |
| pair spacing at the declared gap (`routing:`) | rule | `route.pair-gap` |
| length groups within tolerance (`routing:`) | rule | `route.length-group` |
| outer layers carry pads, fan-out and short links only (practice: rules for all nets; skill 2, top layer for short runs) | rule | `route.outer-run` (the same runs `tools/route_audit.py` lists: 173 on the bundled example by both) |
| GND stitching pitch under λ/20 (practice: 14-layer lessons; skill 3) | rule | `route.stitch-pitch`, where `routing.stitching` declares a frequency |
| no dangling ends (practice: exact joints; completion: cleanup) | checked elsewhere | KiCad DRC `track_dangling`, `via_dangling` (fab-blocking in `verify_board`); `tools/route_audit.py` |
| vias joining fewer than two layers (route_audit) | checked elsewhere | KiCad DRC `via_dangling` |
| edge distance, cut-outs as edge (practice; completion: board edge) | checked elsewhere | KiCad DRC `copper_edge_clearance` against the fab's rule file |
| decoupling distance to the pin (skill 4) | checked elsewhere | `power.decap_distance` on the placement (rule engine) |
| current against width (skill 4) | checked elsewhere | `layout.trace_ampacity` on the declared widths; on the copper, the `post-layout-analysis` skill |
| exact joints, no overlap-only joints (practice) | checked elsewhere | `tools/overlap_joints.py`: telling a harmless overlap from one that splits the net needs KiCad's connectivity |
| no copper loops on signal nets (practice) | checked elsewhere | `tools/prune_loops.py --list`: a loop through a zone or an overlap-only joint needs KiCad's connectivity to trace |
| pairs that need no impedance still run side by side (practice) | checked elsewhere | `tools/pair_together.py`; with a declared gap, `route.pair-gap` |
| a pour's islands, not only the opens (completion) | checked elsewhere | KiCad DRC `isolated_copper`; the island count needs filled zones (`tools/hop_router.py` counts them) |
| a via clear of a board-level mask opening (practice: guards) | checked elsewhere | KiCad DRC `solder_mask_bridge` under the fab's rule file |
| a return via next to every layer change of a fast signal (practice) | guidance | the board does not say which nets are fast, and whether the reference plane changes depends on the stack-up; no distance is declared anywhere |
| a direction per signal layer, bundles (skill 2; practice: lessons) | guidance | the board carries no preferred direction per layer |
| as few vias as the net needs; more than the minimum clearance where there is room (skill 2) | guidance | "needs" and "room" are judgements; DRC holds the minimum |
| lone diagonals across empty board, tracks looping round a part (practice: lessons) | guidance | a judgement on the picture: `tools/visual_check.py` and its record |
| plane fill between fine-pitch BGA vias (completion) | guidance | the zone clearance in force comes from KiCad's rule resolution (custom rules included); check it there |
| teardrops last; stitch before pouring; lay the Kelvin pair before the router (practice, completion) | guidance | order of work, not a property of the finished board |
| give the tidy-up the board's real clearances; guards a tidier needs (practice) | guidance | properties of a tool run; the fixers' scope check and DRC guard enforce the ones that can be |
| high-current pads joined solid, not by thermal spokes (skill 4) | guidance | needs each pad's current; the copper-current analysis (`post-layout-analysis`) judges it |
| a long control net is often a placement fault (practice) | guidance | a diagnosis, compared against the pads' spanning tree by hand |

## Noise on the bundled example (2026-12-30)

The bundled example's routed board (an earlier route of the 10-layer example, 2306 segments, 1440 vias, all
unlocked), no requirements `routing:` section:

| rule | findings |
|---|---|
| `route.jog` | 65 (the same 65 as `tools/route_metrics.py`) |
| `route.odd-angle` | 66 (route_metrics 66) |
| `route.acute-corner` | 0 |
| `route.right-angle-corner` | 1343 (route_metrics 1343) |
| `route.redundant-track` | 0 |
| `route.width-per-class` | 14 (all power and ground ties in the default class) |
| `route.via-hop` | 22 |
| `route.plane-pad-via` | 199 (plane-net pads with no copper at all: the board's known unstitched plane pads) |
| `route.track-through-pour` | 0 |
| `route.pair-exit` | 5 |
| `route.outer-run` | 173 (route_audit 173) |

With assumed declarations (default skew 0.10 mm, default gap 0.15 mm, stitching at 5 GHz; not the example's
numbers): `route.pair-skew` 14, `route.pair-gap` 5, `route.stitch-pitch` 108, of 38 pairs. *measured*
