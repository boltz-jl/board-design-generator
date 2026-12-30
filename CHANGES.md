# Changes

Newest first. One entry per merged PR (or per change that reached main another way). Format and significance levels: AGENTS.md, "Before you finish" item 1. The daily brief reads this file.

Entries marked `backfilled` were generated on 2026-12-12 from the merged PRs and direct pushes since 2026-12-01 (title and first sentence of the PR description); their significance was not classified.

## 2026-12-31 · routine · readme-stages · #27
- What: README lists the ten stages (0 requirements to 9 bring-up) with what each produces and its gate in short, under "The stage-gate loop", linking FRAMEWORK.md "Stages and gates" for the full gate list.
- Why: owner's request 2026-12-31: the README said "ten stages" without naming them.
- Read first: README.md ("The stage-gate loop")
- Affects units: no
- By: boltz-jl with Claude Code

## 2026-12-30 · notable · readme-b100-lessons-diagram · #25
- What: README: a stage-gate loop diagram (Mermaid) under "How it fits together"; two Known-limits bullets: placement depends on the later stages and on review (its only scripted gate is courtyard overlap), and B-100 (fpga-14layer-reference) named as the densest public evidence of the process; a new section "Lessons from real boards" listing the tools and checks that came from B-100 (fab_stock and fab_report, stackup_check, fill-order stability, board-hash binding of reports, tidy guards, route_audit round-end join, fab_ready part-number fix). The #24 entry's By line and its project name in text corrected.
- Why: first-time visitors need the process in one picture, an honest statement of what placement does and does not check, and the link between the framework's tools and the board that prompted them.
- Read first: README.md ("The stage-gate loop", "Known limits", "Lessons from real boards")
- Affects units: no
- By: boltz-jl

## 2026-12-30 · notable · readme-identity-demo · #24
- What: README top rewritten: board-design-generator stated as an agent-operable board design framework (generator, process, clean-up and checks), then badges, a value proposition, a four-command quick start, a table of the three parts with the flow, and a 2x2 stage-progression image set of the bundled example (schematic, placed, routed, cleaned up and checked) with captions quoting the measured numbers of that run. New examples/alpha15/demo_images.py regenerates the images and docs/images/demo_stats.json deterministically (the example's placement seed): pipeline.run to stage 5, pipeline.route_stage with the agent's route settings, the tidy-routes fixer under its guard (tidy_routes only by default; `--rounds N` adds rounds of redraw45, angle_fix and octi_reroute), kicad-cli plots and DRC. New public bdgen.agent.route_options() (the agent's route settings, factored out of agent.route, no behaviour change) so the script and the agent route alike. A short "Known limits" near the top: routing completion, the legaliser not constraint-aware, and the recommended hybrid workflow (placer, constraint and hand repair with fit_part, clear_spot and the fixers' propose/approve, routing, clean-up and checks), whose steps now live in the pcb-place-route skill with a pointer from board-layout step 1; the example-only limits moved to "Notes on the example". FRAMEWORK.md opening, the pyproject description and the CITATION title agree with the new identity. Rule and part counts in the README brought up to the current example (79 rules; 470 parts, 396 nets). TODO: a placement repaired on the KiCad board cannot go back to the route stage. Lesson (knowledge/routing_practice.md, board-layout skill): on the example straight from the route stage one angle_fix pass took 22 minutes and one octi_reroute pass did not finish in 50, so time one round of the tidy pipeline before running three. Finding (OPEN.md BDG-O-014): the fixers cannot be applied to a board fresh from the route stage: the emitter writes tracks and vias without a uuid, so the scope check sees every one as removed and added until KiCad has saved the board once (the demo script re-saves it), and then tidy-routes is still refused because the tracks it moves change plane fills, outside its scope. The demo shows that refusal as it is.
- Why: the front page read as a generator only and showed nothing; the legaliser's limitation was buried at the bottom with no workflow around it.
- Read first: README.md (top); .claude/skills/pcb-place-route/SKILL.md ("The recommended workflow while legalisation is not constraint-aware"); examples/alpha15/demo_images.py (docstring)
- Affects units: no (documentation, a new script, and a refactor of agent.route with the same settings)
- By: boltz-jl

## 2026-12-30 · notable · reference-design-note · #23
- What: README links the public reference design fpga-14layer-reference (a 14-layer PolarFire SoC + DDR4 board, B-100, taken to stage 7 under this process; design files private). The framework changes that came from work on that board are listed below.
- Lessons from the B-100 reference design (dates and PRs as recorded in this file):
  - 2026-12-14 #13: lessons from the board's route tidy and stage 7 simulations: the guards a route tidier needs beyond clearance (connectivity per edit group, no longer or narrower power copper, no pour intrusion, no sharper corner, stubs left alone); save the board refilled with the project rules, check that a second refill changes nothing, and let analyses read the stored fills (fill-order stability, knowledge/kicad_python.md); compare DRC runs by counts, not positions.
  - 2026-12-14 #14: tools/route_audit.py dangling-end test joins a track end by its round end, as KiCad does (dangling ends 64 -> 4 on the board).
  - 2026-12-14 #15: tools/fab_ready.py no longer mistakes an all-digit part number for a value; stack-up Dk lesson for boards over 10 layers (found preparing the board's fab package).
  - 2026-12-16 #16: tools/stackup_check.py, the stack-up symmetry check run by fab_ready as `symmetry` (the routed board, with a 1 oz plane opposite a 0.5 oz signal layer, passed every gate and was returned by the board house at quotation).
  - Prompted by work on a 14-layer board: tools/fab_stock.py and tools/fab_report.py (2026-12-14 #11: every BOM part number looked up, FAIL on one found nowhere; first run recorded on a power prototype); tie each simulation report to the board file's SHA-256, not to a date or commit (knowledge/routing_practice.md; 2026-12-26 #19).
  - Built on the tidy guards above, recorded from other boards: the guarded tidy fixer and the registered mechanical fixers that refuse any change that raises a DRC count or touches locked copper (2026-12-29 #3 and #13).
- Why: the reference design is the best public demonstration of the process; the findings-to-checks list shows how the framework improved because of it.
- Read first: README.md
- Affects units: no
- By: boltz-jl

## 2026-12-30 · routine · name-in-text · #23
- What: the product is called "board-design-generator" in text: README, FRAMEWORK, USING, AGENTS, CONTRIBUTING, SECURITY, CITATION, LICENSE, issue templates, knowledge/, skill and agent descriptions, harness/README, example docs, comments, docstrings, one argparse help string and two provenance messages. Code identifiers are unchanged: the Python package `bdgen`, module paths, `python -m bdgen.cli`, the `bdgen` CLI commands, the `{bdgen}` placeholder, the plugin name, adapter names, env vars, and the strings written into KiCad files (generator, symbol library, title-block stamp, REFERENCES markers). Old CHANGES entries are left as history.
- Why: one public name for the project, the same as the repository.
- Read first: README.md
- Affects units: no
- By: boltz-jl

## 2026-12-30 · significant · agent-contract-joins · #10
- What: join points. A `[[stage]]` whose gate runs the new tools/agent_join.py is a named place in the flow where agents or stages that ran side by side hand over change sets (`record`: SHA-256 and a copy of each file before, the objects changed after: parts, copper per net, JSON/TOML/YAML values such as .kicad_pro rules, BOM lines). `join` refuses, as harness violations, two agents changing one object differently (join.conflict), a change that breaks the design contract (join.contract.*: outline, off-board, stackup, locked, keepout, region, edge, net-class, pin, part, limit; new contract.toml with the layout requirements it names; locks in the board file are held without one), a change made on a stale input (join.stale-input), and what cannot be combined (join.unmergeable); `waive` records who and why (a conflict only by keeping one agent's change), `--apply` merges a clean join into the design and records .harness/joins/POINT.json. tools/parallel_stages.py turns stages that feed a join point into change sets, so two stages may change one board. examples/contract.example.toml, a join point in examples/stages.example.toml, knowledge/agent_teams.md "Join points", board-layout-engineer and system-engineer hand over through it; plugin 0.5.1. 25 tests with synthetic boards.
- Why: owner's request 2026-12-29: explicit multi-agent join points with conflict detection against the design contract, so parallel agents cannot overwrite each other or the contract unseen.
- Read first: knowledge/agent_teams.md ("Join points"); examples/contract.example.toml
- Affects units: no (optional; a design adds a join stage and a contract.toml to use it).
- By: boltz-jl

## 2026-12-30 · significant · netlist-value-check · #5
- What: the board and its assembly lists are compared with the netlist by value, do-not-populate mark and part number. New fab_ready.py check `netlist` (--netlist, and the BOM and placement list with --outputs; fails when no netlist is given); new drc_gate.py --parity; `verify_board` with a schematic and the DRC step of the build now read KiCad's schematic parity, which is filed as warnings, and `verify_board` and drc_gate.py --parity fail when the schematic could not be read; sync_netlist.py updates value, mark and existing part-number fields of parts already on the board; the board writer puts the do-not-populate attribute on the footprint. New tools/netlist_parts.py; five regression cases. Open: BDG-O-012 (emitted boards lack MPN fields and open-pin nets).
- Why: on a private instrument every layout gate was green with a do-not-populate capacitor on the placement list, where fitting it would have overloaded a converter. Two wrong resistor values planted in a copy of the same board passed the gates as well.
- Read first: tools/fab_ready.py (netlist); .claude/skills/fab-release/SKILL.md section 2
- Affects units: yes (add `--netlist` to the fab_ready gate, which fails without it, and `--parity` to the DRC gate; re-check boards already released; re-emit boards that have do-not-populate parts)
- By: boltz-jl

## 2026-12-30 · routine · floorplan-and-via-tests · #17
- What: the suite's standing skip and expected failure are gone. The via-span test routes and writes its own small board (through-only stack, and one that declares a blind via) instead of looking for out/SHIP, which no checkout has; it also checks the `blind` token. The floorplan test measures blocks on the floorplan's own membership, asks for 0.85 of the un-floorplanned `power` radius instead of 0.6, and adds bounds on region overhang and on any circuit block getting looser. No tool or placer behaviour changed.
- Why: the via test never ran. The floorplan test's stated reason was wrong: `power` tightens 22 -> 17 mm on seeds 0-2; the schematic grouping it was read on counts regulators the floorplan moves to their loads on purpose, and the 0.6 dates from a 37 mm baseline. Both tests were checked by putting the original faults back.
- Read first: examples/alpha15/DECISIONS.md D-048 ("Re-measured 2026-12-30")
- Affects units: no
- By: boltz-jl

## 2026-12-30 · significant · specialist-agents · #4
- What: six new agents (evidence-checker, board-reviewer, signal-reviewer, power-thermal-reviewer, board-layout-engineer, lesson-curator), and a requirements-and-evidence part for system-engineer. Reviews are records tied to the files' SHA-256: tools/agent_review.py starts, checks and joins them, merges findings of several roles about one place, and fails on an expired or empty review, an open error or two fixes that exclude each other. tools/parallel_stages.py runs independent stages side by side in copies and merges declared outputs only. Shared rules in knowledge/agent_teams.md; plugin version 0.5.0.
- Why: owner's request 2026-12-29: specialist agents that join cleanly. Tried on a copy of a private instrument with 15 planted faults the reviewers were not told about: all 15 were found (14 by the reviewers in one pass of 5 to 8 minutes each, 1 by the layout agent), together with real faults no gate had shown. One pass on one design: a first indication, not a hit rate.
- Read first: knowledge/agent_teams.md
- Affects units: no (all optional; a design may add agent_review.py as a gate, and must declare `outputs` before using parallel_stages.py)
- By: boltz-jl

## 2026-12-30 · notable · no-export-safety-defaults · #22
- What: the export-check step is removed from the fab-release skill, the stage example, stage_gate.py, fab_ready.py and fab_outputs.py (vendor notes no longer list an export status). `tools/icd_check.py` has no built-in safety-line names: a project lists its own in `safety_patterns` (the example shows generic ones); tests use generic names.
- Why: owner decision 2026-12-30: keep the framework neutral.
- Read first: examples/icd_check.example.toml
- Affects units: yes: a design repo that relied on the default safety names must list them in `safety_patterns` in its icd_check.toml before bumping its pin.
- By: boltz-jl

## 2026-12-30 · notable · neutral-wording · #21
- What: neutral engineering wording across knowledge/, skills, agents, FRAMEWORK.md, examples, tools and the CHANGES history. Analysis checklist: items 13 and 20 are now "environmental effects per part" and "fast overcurrent trip response", the reliability marker is "high-rel"; pcb_standards.md describes the stricter high-reliability design-rule table by topic instead of by standard and clause; the stage example's signoff file is docs/analysis/environment_emc.md. `tools/repo_check.py` and `tools/gen_index.py` check and skip only `bdgen/` by default; other tool submodules are named in `BDGEN_TOOL_SUBMODULES` (comma-separated). a cluster helper renamed to `_is_owned_cluster` (no behaviour change). Old CHANGES headers carry descriptive branch names; By lines name people only.
- Why: the framework is a public, general-purpose tool; its lessons should read as board-design practice, not as notes from one programme.
- Read first: knowledge/analysis_checklist.md; knowledge/pcb_standards.md
- Affects units: yes, only for a design repo that relied on repo_check or gen_index treating a second tool submodule as a tool: set `BDGEN_TOOL_SUBMODULES`. Stage files copied from the example keep working; rename their signoff paths if wanted.
- By: boltz-jl

## 2026-12-30 · significant · generic-example-names · #20
- What: the framework no longer names or depends on the bundled example board. Code that belonged to the example moved into `examples/alpha15/`: its mechanical features (`bdgen.layout.mechanical.alpha15_mechanical` and its measurements, now `alpha15_layout.measured_mechanical`), its comparison baseline and measure function (`bdgen.compare.ALPHA15`, `measure`, now `alpha15_compare.py`) and its DRC waivers (`bdgen.verify.ALPHA15_WAIVERS`, now `alpha15_layout.WAIVERS`). `bdgen.compare.compare(design, lib, baseline, measure)` takes both from the design; `bdgen compare` reads `COMPARE_BASELINE`, `COMPARE_BASELINE_NAME` and `compare_measure` from the design module. `bdgen verify --waivers` takes `MODULE[:NAME]` (default `none`, was the example's set); new `verify.load_waivers`. `agent._stackup_for` no longer falls back to the example's stack or escape geometry: a design module declares `stackup()`, `impedance_plan()` and `ESCAPE`, or gets an error naming what is missing. Every folder under `examples/` is on the design path (was one hard-coded folder). New `examples/alpha15/example_board.py` gives the example generic names (`build`, `example_stackup`, `example_constraints`, ...); tests, the regression case, skills and the rule-auditor agent use it. Renamed: `references/PCBWay_ALPHA15.kicad_dru` to `PCBWay_finest_tier.kicad_dru`, `references/JLCPCB_ALPHA15.kicad_dru` to `JLCPCB_10L_1oz.kicad_dru`, the three `bdgen_local` footprints lose their `_ALPHA15` suffix, the card-edge part's MPN is `PCB-EDGE-2x29`, regress case `alpha15-carrier-stackup-symmetric` is `example-carrier-stackup-symmetric`, and `REFERENCES.md` (the example's provenance list) moved to `examples/alpha15/REFERENCES.md`. Comments, docstrings, skills, FRAMEWORK.md and TODO.md say "the example board" instead of naming it. Old CHANGES entries are left as history.
- Why: the framework kept naming the one board it ships as its example, in code defaults, error messages and skills, which read as if bdgen were built for that board.
- Read first: examples/alpha15/example_board.py; README.md ("The worked example")
- Affects units: yes, only where a design repo used the removed names: pass `--waivers <module>` to `bdgen verify` (no waivers are applied by default now), give `compare.compare` a baseline and measure function, define `stackup()`/`impedance_plan()`/`ESCAPE` in every design module used for export or routing (a `Session` whose design was built in code sets `session.design_module` to such a module), and update paths to the renamed rule files and footprints.
- By: boltz-jl

## 2026-12-30 · notable · routing-practice-rules · #19
- What: routing practice as rules on the board file. New bdgen/route_rules.py (plain Python, no KiCad): 15 rules with stable ids, all warnings, each finding naming net, layer, coordinates and part where there is one, locked copper reported and labelled `[locked]`: `route.jog`, `route.odd-angle`, `route.acute-corner`, `route.right-angle-corner`, `route.redundant-track`, `route.width-per-class`, `route.via-hop`, `route.plane-pad-via`, `route.track-through-pour`, `route.pair-exit`, `route.outer-run`, and, where the layout requirements' `routing:` section declares the numbers, `route.pair-skew`, `route.pair-gap`, `route.length-group`, `route.stitch-pitch` (listed as not checked otherwise, never as passed). Run by `bdgen verify BOARD --practice [--layout-spec REQ.yaml]` (`verify_board(..., practice=...)`, `Verdict.practice`; practice findings never change the verdict) and by new tools/route_rules.py (`--json` for the `bdgen-rules` adapter, `--fail` as a routing gate, `--waivers` TOML). Waivers are `verify.Waiver` with a rule id as type (new optional `nets` globs): a reason is required, an exceeded bound waives nothing. The harness adapter offers the registered fixers for practice findings on unlocked copper (tidy-routes and friends for the style rules; stitch-pads now also addresses `route.plane-pad-via`). New optional `routing.stitching` (`nets`, `max_freq_ghz`, `er_eff`) in the layout requirements. The jog, angle and corner definitions and the outer-run grouping moved to new bdgen/routegeo.py, which tools/route_metrics.py and tools/route_audit.py now load (no behaviour change: identical output on the bundled example's routed board before and after; a test checks route_metrics and the rules agree on a synthetic board). New knowledge/routing_rules.md: the inventory of every checkable routing-practice statement (rule, checked elsewhere, or guidance and why) and the noise on the bundled example; routing_practice.md, routing_completion.md, the board-layout and design-check skills name the rule ids. tests/test_route_rules.py (24 tests, a passing and a failing board per rule).
- Why: most routing practice (no via pair hopping a track, a via per plane-net pad, no signal through a power pour, a fine-pitch pair's exits, skew and gap against the declared tolerances, stitching pitch) was guidance or a tool count someone had to remember to run; nothing reported it with an id, a place and a waiver.
- Read first: knowledge/routing_rules.md; bdgen/route_rules.py (docstring)
- Affects units: no (opt-in: `--practice` or tools/route_rules.py; the default verify is unchanged). Boards that opt in will see new warnings: on the bundled example's routed board 65 jogs, 66 odd angles, 1343 unmitred corners, 14 width-per-class, 22 via hops, 199 plane pads without a via, 5 pair exits, 173 outer-layer runs.
- By: boltz-jl

## 2026-12-30 · notable · pin-status · #18
- What: new tools/pin_status.py: for each submodule of a design repo (bdgen and others) it fetches the remote main, says how many commits the pin is behind and lists the newer CHANGES.md entries that say "Affects units: yes"; it never moves the pin and always exits 0 (--strict exits 1 when behind), so it can run from a session-start hook. USING.md section 2 uses it; new section 5 "Staying current, and sending lessons back under review": the Claude Code session-start hook, a Dependabot gitsubmodule config that proposes pin bumps by PR without GitHub Actions, and how to make review a real gate for agent-written lessons (agents under their own account, code-owner review required, rules applied to administrators). 4 tests (tests/test_pin_status.py) on throwaway repos.
- Why: owner's request 2026-12-30: sessions should check regularly for the latest bdgen and use it, and send lessons back with GitHub gatekeeping the PR and merge.
- Read first: USING.md section 5
- Affects units: no (new tool and guidance; adopting the hook and Dependabot is each design repo's change)
- By: boltz-jl

## 2026-12-29 · significant · mechanical-fixers · #13
- What: eight registered board fixers for the repair loop (new bdgen/fixers.py), each with the violation ids it fixes, a confidence and a scope: fill-zones (0.9), stitch-pads (0.8) and tidy-routes (0.75) run automatically; rm-dangling (0.6), angle-fix (0.6), redraw45 (0.5), via-nudge (0.4, via_site + board_edit) and part-nudge (0.4, fit_part + board_edit) only propose. Every run works on a copy of the board with its project files and is refused, the board untouched, when it removed or changed a locked item, made a change outside its scope (new bdgen/pcb_diff.py: item-by-item diff of two .kicad_pcb files, no KiCad needed) or nothing, or when KiCad's DRC shows any count higher than before (unconnected, errors, warnings, any one violation type); a tool that writes the board itself is rolled back. Propose mode writes .harness/proposals/<id>/ (summary with counts and item changes, patch, both boards), listed in the repair blocker and applied only by `bdgen_harness.py fixers approve <id>` while the board is unchanged (`reject <id> --why`). Every outcome goes to .harness/fixer_history.jsonl; `harness_fixers.py promote` applies the promotion rule (5 clean outcomes on 3 boards since the last rollback or rejection; raised by PR) and flags auto fixers to demote. A design may demote a fixer or pass its tool the fab's clearances in .harness/fixers.toml. The adapters now emit every mechanical fix as the one [[fixer]] action `bdgen-fix` (auto at or above `--min-confidence`, else propose). New regression case fixer-scope-keeps-locked-copper; tests/test_fixers.py.
- Fix found on a real board: `bdgen.backends.kicad_pcb.fill_zones` also drops empty zones and trims dangling copper (right for a freshly emitted board). The old unguarded `harness_fixers.py fill-zones` used it on any board: on a partly routed 8-layer board it removed 297 segments and 192 vias, many locked (the new scope check refused it). New `fill_zones(..., fill_only=True)` changes only the fills; both fixer paths use it.
- Why: the repair loop had three fixers, one of them (stitch-pads) without any guard, and no way to use the tools that fix other findings without trusting them blindly; a lesson recorded a clean-up pass that moved locked copper.
- Read first: FRAMEWORK.md ("Mechanical fixes"); examples/stages.example.toml (the bdgen-fix [[fixer]]); bdgen/fixers.py (docstring)
- Affects units: yes. Replace the tidy-routes, stitch-pads and fill-zones [[fixer]] tables with the single bdgen-fix table from the example (set HARNESS_VAR_KICAD_PY); until then repair finds no applicable fix for those findings. The old `harness_fixers.py tidy` and `fill-zones` commands still work.
- By: boltz-jl

## 2026-12-29 · significant · joint-moves-incremental-gate · #14
- What: the constraint repair (layout stage 5) moves a blocked part together with the constrained parts in its way (new feasibility.enforce_joint, at most 3 parts, on by default; pipeline.run joint_moves=), refuses any move that breaks a satisfied declared constraint (the per-rule count gate accepted such trades), and no longer skips a part as "nothing to fix" on the courtyard-gap proxy alone. Its rule gate is evaluated incrementally (new bdgen/layout/incremental.py: per-constraint, per-part and per-pair units re-checked only for moved parts, using each rule's own check; unknown rules run in full; every acceptance confirmed by the full ruleset; pipeline.run incremental_gate=). The displacement search _free_spot is vectorised with an identical answer. Provenance names every joint attempt and why it failed. Tests for each; TODO, pcb-place-route skill and knowledge/placement.md updated.
- Why: the one-part-at-a-time repair could not resolve "A needs B's spot and B cannot move alone" (TODO), and the stage took minutes. On the bundled example, seeds 0-4: layout errors after stage 5 2.4 -> 0.8 mean, stage time 142 s -> 25 s mean; gate call 409-450 ms -> 3.0-3.3 ms with identical error counts on 500 random moves, and the same placement with the incremental or the full gate on all 5 seeds.
- Read first: bdgen/layout/incremental.py (docstring); feasibility.enforce_joint; TODO.md "Constraint enforcement"
- Affects units: yes (stage 5 places differently: re-run placement and expect fewer layout errors; pass joint_moves=False, incremental_gate=False for the old search)
- By: boltz-jl

## 2026-12-29 · notable · pipeline-routing-pairs · #16
- What: routing is a pipeline stage. New `pipeline.route_stage()` and `pipeline.run(stop_after="route", stack=..., route_options=...)`: differential pairs, length-group members and critical nets (`critical.classify` memory, clock, sense) routed first, then the rest, with the router's final pass; then intra-pair skew and length-group tuning; then a gate. New `bdgen/layout/pairs.py` routes each pair as a pair (one trunk search on one layer where both tracks fit, halves laid as whole-cell offsets at a constant gap, breakouts to the pads so vias come in pairs, up to two termination pads a half as branches; polarity voted by breakout length; fallback to single-ended with the reason). New `bdgen/layout/lengthmatch.py`: outward bumps on the shorter half of each pair, then every group member brought up to the longest, pairs with coupled bumps (one serpentine on the centreline offset to both halves); every bump checked before it is laid. New `bdgen/layout/copper.py`: exact-geometry clearance, hole-to-copper and hole-to-hole check; the stage's gate takes up the less critical net of any finding on its own copper. `route.route()` takes `coupled_pairs` and `first` (both off by default: the router is unchanged without them); coupled pairs are never rip-up victims; `RouteResult.pairs`. Requirements YAML gains a `routing:` section (`pairs`, `pair_skew_mm`, `pair_gap_mm`, `delay_ps_per_mm`, `length_groups` with a required `tolerance_mm`); `pipeline.summary()` reports pairs routed and coupled, max intra-pair skew, skew failed or unchecked, per-group spread against tolerance, unrouted nets and what the gate took up. The bump geometry moved to `bdgen/layout/serpentine.py`, which `tools/length_tune.py` now loads (no behaviour change there). 23 tests (tests/test_route_stage.py), one of them KiCad's DRC on the tuned synthetic board.
- Why: the pipeline stopped at placement ("route critical / high-speed nets first: not yet implemented"), pairs were routed one half at a time and nothing matched lengths. On the bundled example (ALPHA15 monolith, seeds 0/1/2, same placement for both per seed, the agent's impedance-plan router settings): router alone 68.95/70.00/67.11 % (mean 68.69 %), pairs with both halves routed 19/23/21, max intra-pair skew 7.66/21.09/18.14 mm; route stage 67.11/64.74/65.53 % (mean 65.79 %, 2.9 points lower), pairs routed 20/17/20, coupled 10/8/11 of 40, max skew 3.89/0.0004/13.98 mm (the large ones are pairs the tuner found no straight run on), 1.6-2.6x the router's time. Most pairs not coupled fail at the BGA breakout (seed 0: 15 of 30) or find no trunk path (9). The gate found 0/0/1 findings on the stage's own copper; the one (a stitch via beside a pair via, from the commit order) was taken up and its cause fixed. The example declares no skew tolerances, so every skew is reported unchecked.
- Read first: .claude/skills/pcb-place-route/SKILL.md ("Routing a generated layout in memory"); bdgen/layout/pairs.py and lengthmatch.py docstrings; knowledge/routing_practice.md (pair lessons)
- Affects units: no (new stage and options; the default `run()` still stops before routing and `route()` without the new options is unchanged)
- By: boltz-jl

## 2026-12-29 · routine · license-detect · #15
- What: LICENSE holds the MIT text alone; the third-party note stays in the README's License section.
- Why: GitHub's licence detection did not recognise LICENSE with the extra paragraph, so the repository showed no licence.
- Read first: README.md (License)
- Affects units: no
- By: boltz-jl

## 2026-12-29 · notable · repo-hygiene · #11
- What: MIT LICENSE (third-party files keep theirs, named in the README); README restructured for first-time visitors (one-line description, badges, quick start in four commands, flow diagram, documentation table, then the worked example); CONTRIBUTING.md, SECURITY.md (private vulnerability reporting), CODE_OF_CONDUCT.md (Contributor Covenant 2.1), CITATION.cff, .github/CODEOWNERS, issue forms (bug, feature) and a generic PR template; GitHub Actions workflow running the tests on Python 3.11 and 3.12 (KiCad tests skip) and repo_check on pull requests; pyproject metadata (licence, classifiers, URLs, numpy dependency, test and layout extras, Python 3.11+ as tomllib needs) and explicit package discovery; RETROSPECTIVE.md moved to docs/.
- Also: CI runs on KiCad 10 (required) and KiCad 9 (experimental, does not block). The first run on KiCad 9 found that KiCad 9's Python bindings cannot pass GetConnectedItems' item types: zone fill and tools/hop_router.py now fall back to GetConnectedPads / GetConnectedTracks there (unchanged on KiCad 10). Still failing on KiCad 9: plane-pad joins counted through zones, and ERC lib_symbol_issues on the hierarchical export test (BDG-O-013).
- Why: the repository had no licence (so no one could reuse it), no visible CI or contribution guide, and `pip install -e .` failed (setuptools found several top-level folders and refused).
- Read first: CONTRIBUTING.md; README.md (top)
- Affects units: no (pip install now works; links to RETROSPECTIVE.md now point to docs/)
- By: boltz-jl

## 2026-12-29 · notable · plane-bga-stitch-lessons · #9
- What: tools/rm_dangling.py keeps locked tracks and vias unless --include-locked, and takes items out of their group before removing them; knowledge/routing_completion.md: plane fill between fine-pitch BGA vias (clearance and minimum width), stitch plane pads before pouring, dangling is not debris on a partly routed board.
- Why: on a private 8-layer board the inner planes had no fill between orthogonal neighbour vias under a 0.8 mm BGA at 0.2 mm zone clearance; a stitching run after the pour placed 137 of 449 vias; rm_dangling would have removed locked copper and the fan-out of nets not routed yet.
- Read first: knowledge/routing_completion.md ("Signals across a supply pour", "Cleanup after a pass")
- Affects units: yes (rm_dangling no longer removes locked copper by default)
- By: boltz-jl

## 2026-12-29 · notable · hop-router · #8
- What: new tools/hop_router.py (KiCad's Python, numpy): closes a board's open connections one at a time in the style of hand routing, around hand-routed and locked copper. Opens come from pcbnew's connectivity (each net's copper clustered, clusters joined by a spanning tree), so boards with more opens than kicad-cli's report lists (about 500) work; --drc restricts a run to a report's pairs. Order: power, signals longest first, plane-net pads (tied to a via of the plane or through a new via into its fill, else a hop to the net's nearest copper); pair halves (partner net exists) and --skip/--skip-class nets left alone. 8-way A* on a 0.05 mm grid over the routing layers (read from the board: outer and track-carrying inner layers, less plane layers), 0/45/90 with no acute corner, a cost per bend (more for an unmitred right angle), per via and across a preferred direction per layer; runs pulled into straight lines or two-leg elbows on the free grid, so few short jogs. Rules from the project (net-class widths, clearances, via sizes) or options; BGA neck-down (--bga, --bga-width, --bga-clearance; no new via in a BGA courtyard); keep-outs (rule areas, --keepout); everything outside the board outline (notches included) and within --edge of it forbidden. Each route is checked against exact shapes before it is written. Never moves or deletes existing copper except unlocked slow-net tracks under --ripup (kept only where the open count falls); new copper goes into a group "hop_router" (--strip-own removes it). Afterwards: zones refilled, the new copper of any net with more opens than before taken up again, and when a zone has more islands holding a pad or via than before, the route that cut it is found by bisection and taken up again. New hand-router agent (.claude/agents/hand-router.md) that runs it pass by pass, each on a copy and kept only when DRC shows fewer opens and nothing worse; it follows board-layout-engineer's safety method where that agent exists. Pointers in the board-layout and pcb-place-route skills and knowledge/routing_completion.md, with a lesson on kicad-cli's cap on listed unconnected items. Unit tests (tests/test_hop_router.py) and regression case hop-router-notch-and-pairs.
- Why: routing_completion.md recommended a maze router of your own, checked against KiCad's DRC, for the last open connections of a partly hand-routed board, but none was in bdgen. Ported from a private project's router and made generic; tested on a private hand-routed 8-layer board with no new DRC error.
- Read first: .claude/agents/hand-router.md; tools/hop_router.py (docstring)
- Affects units: no (new tool and agent)
- By: boltz-jl

## 2026-12-29 · notable · edge-site-checks · #7
- What: tools/fit_part.py and tools/stitch_pads.py test every site against the board outline as a polygon (GetBoardPolygonOutlines: notches and cut-outs included): inside it, and at least the edge clearance from it (new --edge on stitch_pads; on both the default is the larger of 0.3 mm and the board's copper-to-edge setting). Shared helpers in tools/_boardgeo.py (outline_rings, edge_clearance, inside_rings, on_board). New regression case site-inside-outline; a lesson in knowledge/routing_completion.md (Board edge and cut-outs).
- Why: on a private design fit_part offered a site wholly inside an edge notch (a part there touches no edge line, the only edge test it had), and stitch_pads put a via 0.23 mm from the board edge (it tested no edge at all).
- Read first: tools/_boardgeo.py (on_board); regress/cases/site-inside-outline
- Affects units: yes (both tools refuse more sites: notches, and the edge band on stitch_pads)
- By: boltz-jl

## 2026-12-29 · notable · using-guide · #6
- What: new USING.md for sessions in design repos that use bdgen: how to tell the core from a private layer (bdgen/.harness/layer.toml), the first steps of a session (brief, status, CHANGES entries since the pin), which skill for which task, rules while using it (never edit the submodule in place), a table of where each kind of change goes, and a snippet for the design repo's AGENTS.md. README, AGENTS.md and FRAMEWORK.md point to it.
- Why: owner's request 2026-12-29: projects using bdgen should find in bdgen itself how to use it and where to change it, the core and private layers included.
- Read first: USING.md
- Affects units: yes (paste the USING.md snippet into the design repo's AGENTS.md)
- By: boltz-jl
## 2026-12-29 · significant · fixer-guard-and-windows-plot · #3
- What: the tidy fixer (tools/harness_fixers.py) now also refuses a board whose DRC error count rose, and keeps the old board in its work folder; tools/visual_check.py closes each layer PDF before deleting it (it stopped with WinError 32 on Windows). Two regression cases, one test.
- Why: on a private instrument the tidy pipeline added DRC errors on 4 of 9 boards, on two of them without opening a net, and the fixer would have replaced clean boards; the visual check could not run on Windows at all.
- Read first: tools/harness_fixers.py; regress/cases/tidy-fixer-drc-errors-rose
- Affects units: yes (the repair loop refuses more; no change to passing boards)
- By: boltz-jl

## 2026-12-29 · notable · sync-harness-runtime · #2
- What: brings this repo up to the current framework: the harness runtime under the stage gates (checkpoint and resume, structured violations, bounded repair loop, adapters and fixers), the regress/ suite of 9 lesson cases, tools/fab_requirements.py and tools/visual_check.py with their fab_ready and fab_report gates, and the lessons and skill updates of the entries below. This repo is now the generic core: FRAMEWORK.md "Private layers" says how a fork keeps project rules and data private while generic changes land here first. .gitignore tracks configuration in .harness/ (*.toml, *.txt) and ignores run state. OPEN.md carries the framework's open items.
- Why: owner's decision 2026-12-29: this public repo is the generic core, and private work is a layer on top of it.
- Read first: FRAMEWORK.md ("The harness runtime", "Private layers")
- Affects units: yes (after updating: Python 3.11+, stage gates write .harness/ in the design; fab releases need visual_check and requirements records)
- By: boltz-jl

## 2026-12-28 · significant · harness-runtime-regress-export · #21
- What: the stage gates run on the shared harness runtime (harness/ v0.1.1, vendored byte-identical). tools/stage_gate.py keeps its commands (status, run, list) and the stages.toml format, and every run now also writes the design's .harness/checkpoint.json; new tools/bdgen_harness.py gives the rest (run --resume, brief, note, repair, validate). New bdgen/harness_adapter.py turns rule-engine findings (fix hints carried over), fab_ready --json, KiCad DRC JSON and route_metrics --json into harness violations with fix entries; a fix is mechanical only for tidy-routes (new tools/harness_fixers.py: copies the tidy result back only if the unconnected count did not rise), stitch-pads and fill-zones, with [[fixer]] examples in examples/stages.example.toml. route_metrics.py has --json and --fail; fab_ready --json rows also carry board (and outdir). New regress/ suite: 9 cases from recorded lessons, each naming its origin (one expected-fail: BDG-O-003), run by `python -m harness regress` and by tests/test_harness_bdgen.py; KiCad tools run there against a stand-in pcbnew (regress/lib). FRAMEWORK.md "The harness runtime"; stage-gates skill (brief, notes, repair).
- Why: owner's request 2026-12-28: one runtime for the design frameworks (checkpoint and resume without chat history, structured feedback, a bounded repair loop), and recorded lessons kept as executable regression cases.
- Read first: FRAMEWORK.md "The harness runtime"; examples/stages.example.toml
- Affects units: yes. After the pin bump, stage_gate.py and each design's stages.toml work as before (Python 3.11+), and every run writes .harness/ in the design: add `.harness/` to the design's .gitignore or commit the checkpoint. Start a session with `python bdgen/tools/bdgen_harness.py brief --design .`. Optional: move routing and release gates to the adapters and copy the [[fixer]] tables from the example (set HARNESS_VAR_KICAD_PY to KiCad's Python).
- By: boltz-jl

## 2026-12-28 · notable · remove-project-references · #1
- What: project-specific references removed from the public copy: the repo hygiene check renamed tools/repo_check.py (AGENTS.md, PR template, fab_report.py updated); issue keys, project and unit names and internal item numbers taken out of CHANGES.md, AGENTS.md, test comments and tool docstrings. No behaviour change apart from the script name.
- Why: this public copy should carry only the generic framework.
- Read first: AGENTS.md
- Affects units: yes (run `python3 tools/repo_check.py` in place of the old check script)
- By: boltz-jl

## 2026-12-26 · significant · fab-requirements-check · #20
- What: new tools/fab_requirements.py: reads every requirement from the unit's requirements file(s) into a record in the release package, one result each (met with its evidence, failed, not yet shown, not applicable). tools/fab_report.py prints the table in FAB_REPORT.md and FAILs without a complete record for this board file, BOM and requirements, or with a failure the owner has not waived. fab-release skill section 3b, FRAMEWORK.md stage 8, tests.
- Why: owner's decision 2026-12-26. A private converter passed every layout, stock and visual check and was signed off with a snubber resistor above the derating limit.
- Read first: .claude/skills/fab-release/SKILL.md (3b); tools/fab_requirements.py
- Affects units: yes (after the pin bump every fab release needs requirements_check.json)
- By: contributor

## 2026-12-26 · significant · visual-check · #19
- What: new tools/visual_check.py: pictures of every copper layer and both 3D views, and a record of what the reviewer saw, tied to the board file by SHA-256. tools/fab_ready.py runs it as `visual` and FAILs without a current, clean record; only the board owner can accept a concern. The board-layout and fab-release skills require it. Also lessons from a controller swap. knowledge/power_simulation.md: check the error amplifier's source current before pulling on its compensation pin, sweep at the rated power, one solver thread per parallel LTspice run. knowledge/routing_practice.md: hand-lay the Kelvin pair first, carry over good copper, remove dangling copper one piece at a time, solve pour current density, move the part when a net detours, tie results to the board's hash. knowledge/schematic_generation.md: label every named net. The board-layout skill points to them.
- Why: owner's rule 2026-12-26: a board check includes a look by the agent. A board with every route metric at 0 still read as autorouted. Lessons found while preparing and laying out a second-source controller for a private solar converter.
- Read first: tools/visual_check.py; knowledge/routing_practice.md (last section); knowledge/power_simulation.md (last three sections)
- Affects units: yes (after the pin bump, run visual_check on every board before fab_ready or a fab release)
- By: contributor

## 2026-12-16 · significant · stackup-symmetry · #16
- What: new tools/stackup_check.py (plain Python): copper weight and dielectric thickness/type must mirror about the board's centre; tools/fab_ready.py runs it as `symmetry` (FAIL), and bdgen.stackup.Stackup.check() reports it for designs in code. knowledge/power_design.md, pcb_standards.md, analysis_checklist.md item 21 and the fab-release skill say to check it before impedance is solved. Tests added. The check also finds the ALPHA15 carrier example unbalanced (BDG-O-003).
- Why: a routed private 14-layer board with a 1 oz plane opposite a 0.5 oz signal layer passed every gate and was returned by the fab at quotation.
- Read first: tools/stackup_check.py; knowledge/power_design.md (copper weight mirrors)
- Affects units: yes (run stackup_check on every board; fab_ready fails on an unbalanced stack-up after the pin bump)
- By: boltz-jl

## 2026-12-14 · notable · fab-ready-numeric-pn · #15
- What: tools/fab_ready.py no longer takes an all-digit part number ending in a letter (Würth 9774025243R, an SMT nut) for a value such as "4700R": the value-like test allows at most 5 digits. fab-release skill section 1: a lesson on stack-up dielectric constant and JLC's engineering review for boards over 10 layers.
- Why: found preparing a private 14-layer board's fab package (fab_ready parts FAIL on the two nuts; impedance study on JLC's materials).
- Read first: .claude/skills/fab-release/SKILL.md (Stack-up Dk)
- Affects units: no (a false FAIL removed)
- By: boltz-jl

## 2026-12-14 · significant · board-lessons-p3 · #14
- What: tools/route_audit.py's dangling-end test joins a track end by its round end (half the track width) against pads and tracks of its net, as KiCad does; it tested the centre point only, so ends overlapping their pad or track by width counted as dangling (64 -> 4 on a private 14-layer board). Lessons: knowledge/routing_practice.md (the audit fix; current check after every stub deletion on a power net), knowledge/routing_completion.md (a deleted one-layer via leaves its track dangling), knowledge/placement.md (asymmetric bottom-side part at 180 degrees: read the pads back). board-layout skill points at them.
- Why: found while cleaning up a private design's routed board (2026-12-14).
- Read first: knowledge/routing_practice.md (route_audit.py bullet)
- Affects units: yes (dangling-end counts fall when route_audit is re-run after the pin bump)
- By: boltz-jl

## 2026-12-14 · notable · board-lessons-1214 · #13
- What: lessons from a 14-layer board's tidy and stage 7 simulations. knowledge/routing_practice.md: KiCad measures fine-pitch pair pad exits as a coupled section (start one exit at 45 degrees); the guards a route tidier needs beyond clearance (connectivity per edit group, no longer/narrower power copper, no pour intrusion, no sharper corner or U-turn, stubs left alone, vias clear of board-level mask openings); a GND stitching-pitch rule (λ/20, cited). knowledge/kicad_python.md: DRC findings that depend on copper elsewhere (compare by counts, bisect); analyses read fills saved with the project rules. knowledge/simulation_tools.md: OPENBLAS/OMP threads under a memory cap, ngspice T-line REL = ABS = 10, LTspice .nodeset and syntax conversions. knowledge/power_simulation.md: loop/PDN scripts read compensation from the netlist. knowledge/power_design.md: load the core regulator in power-down checks; MLCC DC-bias proxy trap. board-layout and post-layout-analysis skills point at them.
- Why: found on a design repo's 14-layer board (three open items and two PRs there).
- Read first: knowledge/routing_practice.md (last section)
- Affects units: no (lessons only)
- By: boltz-jl

## 2026-12-14 · routine · fab-release-notices · #12
- What: fab-release skill step 5: announce each release step where the design repo's rules say, or say in the PR that the notice was not sent.
- Why: design repos now post every PR state change to a team chat channel, with a separate channel for fab releases.
- Read first: .claude/skills/fab-release/SKILL.md (5)
- Affects units: no
- By: contributor

## 2026-12-14 · notable · fab-stock-and-report · #11
- What: tools/fab_stock.py (BOM stock and price against the JLC parts library, DigiKey and Mouser; buckets, FAIL/WARN rules, dated CSV/JSON snapshot) and tools/fab_report.py (generated FAB_REPORT.md with a machine-readable marker, MANIFEST.sha256 and the manifest digest a sign-off names); fab-release skill steps 3a and 5; knowledge/vendor_package.md §7; tests/test_fab_release.py.
- Why: a design repo wants every board order to go through a fab-release PR with a fab report, a parts availability check and pricing; stock checks so far were one-off scripts. First run on a routed power prototype found a resistor with no stock anywhere and an IC the assembler had 5 of.
- Read first: .claude/skills/fab-release/SKILL.md (3a, 5)
- Affects units: yes (design repos bump the pin to run fab releases)
- By: contributor

## 2026-12-13 · notable · placement-bga-field-feasibility · #9
- What: knowledge/placement.md: a feasibility floorplan must close the other side under every BGA (own decoupling, same-bus clamshell partner or a card above only); area density alone called a board "fit" that left four BGAs without a site. placement-practice skill: the rule added to the floorplan table.
- Why: found in a block-level placement study on a dense board, by applying the existing via-field lessons; the study had passed on area.
- Read first: knowledge/placement.md (the new entry after "Budget the edge length")
- Affects units: no
- By: boltz-jl

## 2026-12-13 · notable · power-simulation-lessons · #10
- What: two power-simulation lessons in knowledge/power_simulation.md: behavioural outputs must draw their load from their supply (with lower bounds on drain checks), and simulation decks read part values from the generated netlist with a repository gate against the schematic and BOM.
- Why: a design repo's drain check passed with a negative current, and its decks kept retyped values after schematic changes and a part swap.
- Read first: knowledge/power_simulation.md (last two sections)
- Affects units: no (lessons only)
- By: contributor

## 2026-12-12 · notable · layout-guide · #4
- What: Board-layout, post-layout-analysis and fab-release skills; layout tools (tidy_routes splits tees and never touches locked copper, redraw45, route_metrics, stitch_pads, hole_keepout, hole_spot, clear_spot, copy_net_copper); 2026-12-13: the route-tidy finishers from two bench power boards (angle_fix, octi_reroute, tidy_pipeline.sh, clearances as options) and their lessons (a tidy pass can open a near-T junction, DRC with opens after every pass; DRC only on a board saved with refilled zones); fab_ready and fab_outputs (vendor BOM/CPL, FAB_NOTES with a generated doc header, `--part-map` for vendor-only substitutes, JLC Comment column carries the part number).
- Why: a bench power prototype went from a clean DRC to an orderable package; each step and trap found there is now a check or a skill step. Closes BDG-O-001. The finishers took both bench boards to 0 jogs, odd angles, acute and unmitred corners (contributor).
- Read first: .claude/skills/board-layout/SKILL.md, .claude/skills/fab-release/SKILL.md
- Who needs to know: anyone placing, routing or ordering a board with bdgen (design repos with boards in layout)
- By: boltz-jl (finishers by contributor)

## 2026-12-12 · notable · boardB-p3-lessons · #7
- What: lessons from routing a 4-layer power prototype: zone filling and connectivity order, zone outline editing, overlapping zones, router DRC gates and the fabricator's rule file, SetField visibility, side detection with paste-only pads, tidy-up clearances; assembler part-number lookup from a full catalogue snapshot (vendor_package.md §6). tidy_routes.py warns when --cl or --hole-cl is below the board's own minimum.
- Why: each cost a debugging round on a prototype board (details stripped of design names).
- Read first: knowledge/kicad_python.md, knowledge/routing_practice.md, knowledge/vendor_package.md §6
- Affects units: no (re-run tidy with the board's clearances if it was run with the defaults)
- By: contributor

## 2026-12-12 · routine · repo-check-status-fix · #6
- What: tools/repo_check.py fix: the git status output was stripped, so the first uncommitted file was misread and a branch with an entry could be told it had none.
- Why: found while filing change requests in another repo.
- Read first: none
- Who needs to know: none
- By: contributor

## 2026-12-11 · backfilled · direct push to main · 2fe5316
- What: Learnings: decoupling drawn at its IC, FPGA pin swaps against stale constraints
- By: boltz-jl
- Note: pushed to main without a PR.

## 2026-12-10 · backfilled · analysis-set-and-vendor-package · #1
- What: Analysis set, design document, ICD check and vendor package method
- Detail: Adds analysis checklist items 20-25 and the design-document rule, the cross-unit ICD check with tests and a system-engineer agent, notes on power design, simulation tools and supervisor testing, and the turnkey vendor-package method (knowle…
- By: boltz-jl

## 2026-12-01 · backfilled · direct push to main · 8500ee0
- What: Merge block placement and routing tools (#2)
- By: boltz-jl
- Note: pushed to main without a PR.

## 2026-12-01 · backfilled · placement-routing-tools · #2
- What: Block placement copies, opt-in support swaps, KiCad 10 net keys, Freerouting options, lessons
- By: boltz-jl
