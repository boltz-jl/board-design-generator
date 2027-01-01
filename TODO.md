<!-- doc: title="TODO" status=draft date=2026-12-01 owner=boltz-jl -->
# TODO

Outstanding work only. Anything finished is deleted rather than ticked -- the
history is in git, and a list where most entries are done stops being read.

Every claim here has been checked against the code it describes. Where a number
appears it was measured, and the seed count is stated, because seed noise on
this board exceeds most effect sizes: quoting a single favourable seed as
representative has wasted real time once already. See the `pcb-place-route`
skill.

## Current state

    design       431 instances | 374 nets | 20 rails | 37 verified, 0 placeholder
    carrier      321 instances once the SoC island moves to a mezzanine
    graph        431 nodes | 537 edges | total weight 736.5 | U1-U7 is 123.5
    placement    hpwl 14913 mm | overlap 0.000 mm2 | outside 0.000 mm2
    carrier      hpwl 11171 mm | overlap 0.000 mm2
    mechanical   4 M3 standoffs | 3.4 mm chamfers | 6 shield cans, all enforced
    routing      51.7% complete | 7989 mm copper | 406 signal + 167 stitch vias
    clusters     53 by louvain | association 1.000 | 748 graph edges
    layout rules 0.7 errors mean over seeds 0/1/2, which were 1, 0 and 1
    electrical   0 errors on both builds | KiCad DRC 0 violations
    tests        71/71

Two of three seeds are now clean. The remaining failure is one
`matched_distance` on seed 2. That is down from 6.7 mean at the start of the
constraint-enforcement work, at a *lower* HPWL and an unchanged aux-to-parent
median -- so it was not bought by trading wirelength.

**What moved it, in order of contribution:** deriving net weights for frequency
sources (6.7 -> 0.3 together with the rest), the per-part position search in
`feasibility.enforce_parts`, treating shield cans as exclusive in that search,
giving connector-vs-device ownership ties to the connector, and fixing the
can/standoff conflict that made one matched set unrepairable.

## Constraint enforcement -- partly solved

`bdgen/layout/feasibility.py` now runs as stage 5 of the pipeline. It answers
two questions legalisation never asked.

**Feasibility.** `best_gap` computes the closest a part can get to a locked
anchor without overlapping locked geometry or leaving the board, and `check`
classifies each proximity constraint. It found `U4 -> J2` at 10 mm genuinely
infeasible -- 13.57 mm is the best available once the shield cans are enforced,
blockers named -- confirming independently what had been established by hand.

**Repair.** `enforce` moves a violated constraint's free part to its best
position and displaces whatever movable parts were in the way. Unlike the three
attempts before it, this uses an exact position search rather than a gradient,
and every move is gated on the **full layout ruleset reporting no new error of
any kind**. That gate is what makes it work: it accepts moving Y1 to 0.48 mm
against a 6 mm bound, displacing 24 of U5's decoupling caps, and refuses the U4
moves because they would push a part into a mounting hole.

Result: `Y1 -> J7` is 0.48 mm on every seed where it used to be 10.3 mm and
varying. Overlap and off-board stay at exactly 0.000 mm2.

- [x] **`between` and `matched_distance` are now enforced too**, by
      `enforce_parts`: a per-part position search over every constraint that part
      appears in, scored with the rules' own measurement functions. `between`
      failed every seed before and passes on all three now.
**Joint moves and the incremental gate (2026-12-29).** When the single-part
move is refused, `enforce_joint` moves the part together with the constrained
parts in its way (at most three), scored and gated together. Every move is also
refused if it breaks a declared constraint that was satisfied, because a
per-rule error count cannot see a trade (on a one-row test board two parts
swapped the same spot eight times under the count-only gate). `enforce_part`
no longer skips a part as "nothing to fix" on the courtyard-gap proxy alone:
U4's matched pair was level by courtyard gap and 1.4 mm out pad to pad. The
gate is evaluated incrementally (`bdgen/layout/incremental.py`) and every
acceptance is confirmed by the full ruleset. The displacement search
(`_free_spot`), 188 of 200 s of the stage under a profiler, is vectorised with
an identical answer.

Measured on the bundled example with its constraints and mechanical features
(shield cans enforced), stage 5 from the legalised placement, seeds 0-4
(5 seeds), on a machine running other jobs. Errors exclude
`declared_features_disjoint`, which is 1 on every seed and no placement can
change:

    seed                  0     1     2     3     4    mean
    errors before         5     7     6     6     7    6.2
    after, old code       2     2     2     5     1    2.4
    after, new            1     1     0     2     0    0.8
    after, no joint       2     1     1     4     4    2.4
    stage s, old code    97.9 136.1  94.5 158.4 222.0 141.8
    stage s, new          9.8   8.6  10.7  66.6  27.1  24.6

"No joint" is the new code with `joint=False`: the stricter gate refuses the
trades the old gate accepted and loses those repairs; joint moves (U27 with
U26, U6 with Y1 and U11, U5 with Y3, Y1 with U5 and U12) more than win them
back. The incremental and full gates gave the identical placement on all 5
seeds, with 0 disagreements. Per gate call: 409-450 ms full against
3.0-3.3 ms incremental, over 100 random moves on each of seeds 0-4 (500 moves,
identical error counts on every one). The stage makes only 9-17 gate calls, so
the gate's share fell from 7-16 s to 3-5 s; the rest of the stage is the
position searches. Most of seed 3's 67 s is the joint search's own ranking
(`_rank_positions`).

- [ ] **The last proximity error on seeds 0, 1 and 3 is Y1 -> J7, and no joint
      move of three parts reaches it.** Every spot within its bound holds four
      or five constrained parts (`constraint_parts.joint[].tried`: "would move
      5 constrained parts (U11, U29, U30, U32)"). Raising `max_set` is the
      obvious knob and probably the wrong one: that corner holds the clock
      chain, and moving five constrained parts at once is a floorplan
      decision. Look at the clock block's floorplan region first.
- [ ] **`_rank_positions` is a Python lattice** over the whole board at 1 mm,
      about 1-2 s per call, called once per joint target and blocker. Vectorise
      it the way `_free_spot` was (same lattice floats, same tie rule, a test
      against the loop) before giving the joint search a bigger budget.
- [ ] **The per-rule count gate still allows a trade between two non-constraint
      errors** (one overlap fixed, another made). Declared constraints are now
      compared one by one; rule errors are still compared as counts. Comparing
      violation identities (rule plus refs) would close it; the incremental
      judge's units already carry the refs.
- [ ] **Displacing 24 decoupling caps is legal but not obviously good.** Overlap
      and rule errors say it is fine; nothing measures what it did to the
      aux-to-parent distances of the caps that moved. Measure before trusting.

## Layout rule failures, every seed

- [ ] **`layout.matched_distance` x1-2.** U46-J2 is 10.00 mm and U47-J3 is
      6.82 mm against a 1 mm tolerance, so the two DAC channels do not match.
      Much closer than it was -- 3.18 mm out against 8.42 and 16.80 mm before the
      anchors were retargeted from U4 to the output buffers that actually drive
      the SMAs -- but still failing. The legaliser problem above.
- [ ] **`layout.between` x1.** T1 sits 17.1 mm off the U5-U2 line against 15 mm,
      down from 32.5 mm. Two causes and both need fixing: the legaliser, and the
      fact that the constraint is not obstacle-aware -- the shield cans occupy
      the segment, so the requirement as written cannot be met even by a perfect
      legaliser.
- [ ] `[!]` **`test_placement_is_legal_and_inside_the_board` is marginal on part
      count.** It fails at 433 parts -- the legaliser leaves a part in
      `still_overlapping` even though final overlap is 0 -- and passes at 431.
      The margin is two 0402s wide. Either the legaliser's fallback needs to
      stop giving up, or that test needs to stop being a proxy for it.
- [x] **`Y1 -> J7` was called infeasible. It is not, and that mattered.**
      The hand analysis reasoned that J7's courtyard ends at x 3.99 while U5
      fills x 4.15-14.35, leaving Y1 nothing closer than 10.4 mm. It took U5's
      position as fixed when U5 is free to move. `feasibility.best_gap` puts the
      closest feasible position at **0.48 mm** against the 6 mm bound, and
      `feasibility.enforce` now puts Y1 there on every seed.

      Worth keeping as a note rather than deleting, because the wrong diagnosis
      cost more than the bug. "Infeasible" and "satisfiable but unmet" demand
      opposite responses -- rewrite the requirement, or fix the optimiser -- and
      several hours went into chasing seed variance as though it were noise. The
      variance was the symptom of a constraint the placer could satisfy and
      didn't, and Y1's total graph edge weight of 4.67 against 123.5 for U1-U7
      is why nothing else held it in place.

- [ ] **`layout.domain_separation` fires for real.** Analogue and power come
      within 0.2 mm (R32/R67) against a 15 mm target. Warning, not error, but it
      is a genuine finding rather than a threshold to relax.

## Analog front end

Captured this pass (D-018): six amplifiers, the tapped 1 M-ohm input attenuator,
DAC output stages with terminated complements. The topology is read off the
Koheron drawings; every part and every component value is ours.

- [ ] `[!]` **No anti-alias or charge-kickback filter** between the ADA4940 and
      the LTC2387-18. Standard practice and asked for in the ADC datasheet. The
      reference does not show one, so it was deliberately not invented -- but the
      converter still needs it.
- [ ] **The front end gives up 1.5 dB of ADC full scale.** The ADA4940 swings
      +-3.48 V of the converter's +-4.096 V, because its 7 V absolute-maximum
      supply forbids +5/-3.3 V and on 5 V/0 V with VOCM at 2.048 V the swing caps
      at +-3.56 V. Recovering it needs a different differential amplifier.
- [ ] **`RF_ADCn_EN` polarity is unverifiable.** It drives the ADA4940 `DISABLE`
      and the LTC2387 `PD`, both drawn active-low, but `ltc2387_18` carries no
      pin polarity so no rule can confirm the sense. The model needs polarity
      before this can be checked at all.
- [ ] **Confirm the DAC output is meant to be unipolar** -- 0 to +1.0 V into
      50 ohm with a +0.5 V mid-code offset. A current-steering DAC only sources
      one way and the reference shows neither AC coupling nor a transformer, so
      this follows from the drawing; it is still worth confirming against the
      instrument's published output spec.


## Card edge and the outline

- [ ] `[!]` **The card edge needs edge plating and a chamfer, and neither is
      emitted.** J10's 58 fingers now run onto the outline by design, which is
      what a card edge is; a board fabricated without plated, chamfered edge
      fingers there does not mate. The fab output has no way to say this.
- [x] **The 18 `copper_edge_clearance` DRC errors are gone.** KiCad 10 reports
      **0 violations** on the current emit. They were never diagnosed; the
      footprint-derived flush setback and the card-edge work between them
      resolved it. Recorded rather than deleted because an undiagnosed fix is
      not the same as a fix -- if they return, the cause is still unknown.

## Mezzanine partition

The example's carrier module builds the carrier by transforming the monolithic
design: 112 parts move, 143 nets cross, two FX10A-120S carry them in 225 of 240
positions.

- [x] **`power.rail_parent_matches_wiring` written and registered.** Compares
      every rail's declared `parent` against the nets on its regulator's input
      pins. Zero false positives on both builds; fires on all four rails when
      the original defect is reintroduced. It immediately found two more: U20's
      LDO outputs `VDD_0V6_VTT` and `VDD_XCVR_VREF` declared parents of
      `VDD_1V2_DDR` and `VDD_1V8`, but both LDOs are supplied from the PMIC's
      own `LVIN` pin on 3.3 V. Reparented.

      One design note for whoever extends it: the first version matched input
      pins by substring including a bare `IN`, and reported the MCP16502's
      `nINTO` interrupt *output* as a power input. Prefix matching now, with an
      explicit not-input list.
- [ ] `[!]` **Keepouts are all exclusive; some should be height-restricted.**
      The SO-DIMM footprint's courtyard is 68.60 x 27.91 mm = 1914 mm2, and most
      of that depth is the *module envelope* rather than the socket. A SO-DIMM
      clips down parallel to the board a few millimetres above it, so
      low-profile parts can sit under it -- but every keepout the framework
      knows about is exclusive, so 1914 mm2 of board is reserved for nothing.
      .
      With the socket footprint corrected to the socket *body* -- 518 mm2
      rather than the module-side footprint's 1915 -- the carrier measures 25%
      less wirelength than the monolithic board, so this is no longer distorting
      the comparison. It is still unmodelled: nothing stops a 10 mm electrolytic
      being placed under a module with 4 mm of clearance. `Keepout` needs a
      `max_height_mm`, and parts need a height.
- [ ] **The mezzanine card itself is not modelled.** Only the carrier is. The
      far side of those 143 nets is a board nobody has drawn.
- [ ] `[!]` **The mezzanine socket is a 50% oversized substitution.** The part
      class is now right -- a Samtec MECF card-edge socket, a module standing in
      it, which is what the render shows and what "looks like a mini PCI-E"
      means. But MECF-70 is **94.02 mm** long and the measured strip is
      **62.5 mm**. At 1.27 mm pitch that is about 2x49 = 98 positions, not the
      140 MECF-70 provides.
      .
      Two consequences, both live. The 94 mm part is 92% of the board width, so
      it fights for space that the real 62.5 mm part would not -- it is what
      collided with the expansion card edge. And 140 positions understates the
      shortfall: against 98 the partition is short by more than the 53 currently
      reported.
      .
      Generate the measured footprint, the way the expansion card edge was
      generated: 2x49 at 1.27 mm, 62.5 mm of contacts. Then the geometry matches
      the render, the board is less crowded, and
      `layout.interface_capacity` reports the true shortfall instead of a
      flattering one.

## Routing

Gates proposed after a board passed "DRC" with fab-rule violations and an unfinished look (2026-12):

- [ ] `drc_gate.py` counts warnings by default, not only errors (the fab-blocking warning classes already fail
      `verify_board`; the gate should agree).
- [ ] Refuse a verdict when the board has no fab rule file beside it or the project's silk clearance is 0
      (KiCad then skips silk checks).
- [ ] Check every footprint's side against its pads' layers (a footprint declared on F.Cu with B.Cu pads is
      invisible to DRC and lands on the wrong side of the position file).
- [ ] Treat a schematic-parity net conflict as a failure, not a warning.
- [x] Stub removal that checks connectivity after each deletion (blind deletion of dangling stubs opened a net):
      `tools/rm_dangling.py` runs the clean-up guard after each round and puts back every net that opened
      (`bdgen/cleanup_guard.py`, regress case `cleanup-guard-rm-dangling-t`). Left: trim the overshoot past a T
      instead of keeping the whole track.
- [ ] `route_metrics.py` targets (0 jogs, odd angles, acute and unmitred corners) as a routing-stage gate.
- [ ] `fab_outputs.py --vendor jlc`: a rotation-correction table for packages whose zero rotation in JLC's library
      differs from KiCad's (checked by hand in their DFM preview today).
- [ ] `fab_ready.py`: local fiducials near the finest-pitch parts, and paste-aperture checks for bare die and
      bottom-terminated parts (today only the global fiducial count is checked).
- [ ] Power-stage parasitic extraction as a tool (loop inductance from the routed copper into an ngspice deck);
      the `post-layout-analysis` skill describes it, nothing automates it.
- [ ] A generic, brief-driven practice review (current against width, hot and gate loops, switch-node area,
      Kelvin pairs, decoupling distance, test-point access); exists only as a design-specific script.

`bdgen/layout/route.py` exists -- A* over a multi-layer grid, rip-up and reroute,
via stitching, reference-plane awareness, net ordering by criticality. 51.7%
complete on this board.

- [ ] `[!]` **Fine-pitch BGA escape is the biggest failure cause.** The escape
      plan leaves 0.08 mm between via pads and a 0.18 mm grid cannot represent
      it. Wants a dogbone fanout generator on the package lattice, not a general
      router.
- [ ] **The route stage is not yet at the router alone on every seed.**
      Measured 2026-12-31 with the pair-aware escape (`bdgen/layout/pairescape.py`),
      bundled example, seeds 0/1/2, one cached placement per seed for both
      columns, the #16 router settings (impedance-plan widths, layers, gaps; no
      fanout, no plane vias):

      | seed | router alone | route stage | pairs routed / coupled | max skew | time | gate |
      |---|---|---|---|---|---|---|
      | 0 | 64.47 % (245) | 65.00 % (247) | 22 / 14 | 0.0005 mm | 846 -> 957 s | 1 found, 1 net taken up |
      | 1 | 67.37 % (256) | 63.16 % (240) | 21 / 14 | 2.03 mm | 698 -> 1373 s | 0 |
      | 2 | 68.16 % (259) | 68.16 % (259) | 21 / 16 | 4.62 mm | 944 -> 1490 s | 0 |

      Mean 66.67 % -> 65.44 % (-1.2 points; #16 was -2.9 on its placements).
      Coupled 14/14/16 of 40 (#16: 10/8/11). Router alone leaves max skew
      9.9/8.6/11.1 mm. Seed 1 is 4.2 points down. On seed 0, splitting the
      stage: pairs first but not coupled 66.32 %, plus critical nets first
      66.05 %, plus coupling 65.00 %: ordering pairs first is worth +1.9,
      critical-first -0.3, coupling -1.05 (a coupled pair takes a wider
      corridor). Seed 1 has not been split this way; it is where the loss is.
      Uncoupled pairs: no trunk path 18/23/16, breakout 6/2/7, branch 2/1/1.
      KiCad 10 DRC under the fab rule file, all three stage boards: 0
      clearance, short, hole-clearance or hole-to-hole findings; 71 errors
      each, all of them annular_width 36, drill_out_of_range 17 and
      copper_edge_clearance 18, identical on every seed (footprint and
      placement findings, not routing).
- [ ] **What the router leaves for clean-up** (same three boards,
      tools/tidy_routes.py --cl 0.10 --hole-cl 0.20, then tools/route_metrics.py):
      right-angle corners 1547/1313/1655 -> 617/518/609 (716/594/801 mitred),
      vertices removed 116/138/153, jogs 140/149/249 -> 169/144/252 (the pull
      pass does not remove stair steps, and mitring adds short legs), odd
      angles 16/13/15 -> 17/13/16. DRC errors unchanged (71), unconnected
      unchanged (499, KiCad's capped count), track_dangling 2/8/4 -> 7/10/8
      (warnings). A jog-removal pass, and a router that does not lay stair
      steps, are what is left.
- [ ] **Breakouts at small two-pad parts still fail.** On the synthetic board
      with the far ends at 0402 resistors, 1-3 of 4 pairs fail "no breakout
      from R<n>.1 to the trunk" even after the trim retry, with escapes or
      without. The trunk launch is chosen by distance to the pads' midpoint
      only; it wants the launch on the side the pads face, and a breakout
      search that may take a via near the trunk end.
- [ ] **No trunk path** (18/23/16 of the uncoupled pairs on the example,
      seeds 0/1/2, with the pair escape; mostly a bus of expansion-connector pairs and the
      magnetics pairs): every layer is tried, but a trunk never changes layer,
      and pairs of one bus are taken in name order, so earlier trunks wall in
      the later pairs' balls. Wants a via pair in the trunk search and an
      escape order for a bus (outer balls first, or channel assignment).
- [ ] **Coupled trunks are single-layer and rectilinear.** A trunk never
      changes layer (only breakouts do), and runs 0/90 only: the router's
      4-way lattice. Inside corners give the inner half 2 x pitch less per
      unbalanced corner; the skew pass tunes it out afterwards, which costs
      bumps.
- [ ] **Skew on a pair with a termination branch is total copper per half**,
      stub included. The right measure is driver-to-receiver path length.
- [ ] **The tuner only lengthens straight segments, and never shortens.** A
      group whose longest member is too long cannot be fixed by tuning; it is
      reported failed, which is right, but nothing re-routes the long member.
- [ ] **KiCad-side completion is not chained to the stage.**
      `tools/hop_router.py`, `tools/stitch_pads.py` and `tools/rm_dangling.py`
      need a written board; run them through the harness stages after
      `write_pcb`.
- [ ] **The stage is slower than the router alone**: 1.1/2.0/1.6x on seeds
      0/1/2 (2026-12-31), most of it in coupled-pair searches that fail (every
      layer, two windows, three trunk-end trims). Cap the attempts for a pair
      whose first layer finds no trunk path at all.
- [ ] **The example declares no skew tolerance or length group**, so every
      pair is reported unchecked. Add `routing:` to
      the example's `*_layout.yaml` once the budgets have a source.
- [ ] **Every trace is 0.09 mm** where the impedance plan calls for
      0.13-0.19 mm.
- [ ] **`ddr4_addr` routes 0 of 27** because 58 LVDS nets take the board first.
      Decide whether LVDS really outranks a DDR4 address bus.
- [x] **Copper plane pours** -- done, D-045. Six plane layers, 55 365 mm2 of
      copper, `G36` region fills in every plane Gerber, DRC unmoved at 71.
- [x] **Pad-to-plane connection vias** -- done, D-046. 737 vias, 560 in pad and
      177 on a short stub; pads electrically joined to their own pour go 21 ->
      752 of 966, KiCad's uncapped unconnected count 1396 -> 671, `VDD_3V3`
      reach 47 -> 91 of 91, DRC unmoved at 71, completion unmoved at 57.7%
      because the stage runs after the last search.
- [ ] **169 plane-net pads still have no via**, and 82 of them are one part
      and one inequality: a 0.10 mm trace may sit 0.34 mm from a 0.40 mm ball's
      centre and a 0.20 mm drill needs 0.404 mm from a track, so U1's own
      escape traces forbid the via in the ball they pass (D-046). Fixing it
      means the fanout knowing about plane balls, or the router knowing a ball
      it routes past still needs a via -- and either trades against completion.
- [ ] **Nothing checks plane-via *ampacity*.** 43 vias on a 3.8 A rail is a
      connectivity result, not a current-density one.
- [ ] **The router's via-to-via spacing is 111 um under the vendor rule.**
      `route.RouteGrid.via_pitch_cells` and `fanout` both read PCBWay's
      `hole to hole clearance (different nets)` 0.5 mm as centre-to-centre;
      KiCad measures it **edge to edge**, so two 0.20 mm drills need 0.70 mm
      and both use 0.589 mm. `kicad-cli pcb drc --severity-all` reports **168
      `hole_to_hole` findings on the shipped board, all via-to-via**, at down
      to 0.57 mm between centres -- invisible to the `--severity-error` run
      every count in DECISIONS comes from. Found while measuring D-046, which
      enforces the correct number and adds none of its own. Fixing the router
      changes its via lattice and therefore every completion figure in D-044.
- [ ] **A window router for completion (negotiated congestion).** `tools/hop_router.py` routes one connection at
      a time; re-routing a window it has cleared ends worse than the window was, because the first nets take the
      channels the later ones need (measured on a dense 8-layer board with two BGAs: a window of slow nets taken
      up and re-laid greedily raised the board's opens by about a tenth). Design, to build as
      `tools/window_router.py` on hop_router's pieces:
      1. *Take up.* In a window `--win x0,y0,x1,y1`, every unlocked track and via whose extent lies wholly inside
         it, of nets that are not skipped, not pair halves, not plane nets and not of a skipped class
         (`classify` in hop_router). Locked copper, pads, holes, zones, rule areas, the edge and everything
         crossing the window's edge stay as fixed obstacles. Detach as hop_router's rip-up does (net 0, moved
         away), never `Remove()`.
      2. *Connections.* Each affected net's clusters joined by its spanning tree (`mst_edges`), restricted to
         connections with both ends inside the window; plane nets tie to a via dropped in their plane's fill.
      3. *Shared grid.* One frame for the window (hop_router `Frame`), per layer: a fixed-obstacle mask per net
         class (built once with `near_mask`, the BGA neck-down and `--bga-via` as in `Router.route`), and an
         occupancy count per cell of the routes of this iteration, dilated by each net's clearance plus half
         width.
      4. *Negotiate* (McMurchie and Ebeling, PathFinder, FPGA 1995). Each iteration routes every connection with
         A* where a cell costs `(base + history) x (1 + pres_fac x present use by other nets)`; after the
         iteration, `history += overuse` on cells still shared and `pres_fac *= 1.5..2`. Stop when no cell is
         shared or after N iterations. `astar` gains an optional per-layer cost array (float32, H x W) and
         otherwise stays as it is.
      5. *Commit or drop.* Connections still in conflict are dropped, most-conflicted first, until none is.
         Write the rest into a group `window_router`, refill, check each route with `exact_ok`, then the board
         gate: the window's opens fell, no net has more opens than before (inside or outside the window), no
         pour has more islands (`zone_islands`, `guard_islands`), no new DRC finding of any type. Otherwise put
         every taken-up item back and report the window unchanged.
      Tests: a synthetic window where greedy order fails (two nets that must cross over each other's shortest
      paths on two layers) and the negotiated pass closes both; a window whose result is worse is left as it
      was; locked copper inside the window untouched.
- [ ] **No 3W rule in the router.**
- [ ] **Pair stair steps are not tidied.** `tools/tidy_routes.py` gives impedance
      pairs the exact snap fixes only, and since 2026-12-30 `redraw45.py`,
      `angle_fix.py` and `octi_reroute.py` leave pairs alone too (re-drawn one half
      at a time they lost their coupling; the clean-up guard reverts a pair that
      loses it). Redrawing a pair's grid steps needs both lines string-pulled
      together at their gap (knowledge/routing_practice.md).
- [ ] **Clean-up guard follow-ups** (`bdgen/cleanup_guard.py`): treat the members
      of a KiCad tuning pattern (`generated` objects) as matched without a layout
      spec; let `fixers._step_tidy` pass the design's layout spec to the pipeline;
      check the guard against KiCad's own unconnected count on a dense routed
      board (it was compared on synthetic boards only).
- [ ] **The routing-practice checks are not rules.** Outer-layer run length,
      stair steps, overlap-only joints and loops on signal nets are measured by
      `tools/route_audit.py`, `tools/overlap_joints.py` and
      `tools/prune_loops.py --list`, not by the rule engine; wire them into
      `design-check` with the limits as rule parameters.
- [ ] **The move tools have no tests.** The clean-up tools (tidy_routes, redraw45,
      angle_fix, octi_reroute, rm_dangling) are run in KiCad on small synthetic
      boards by `tests/test_cleanup_guard.py`; the move tools are not, and nothing
      runs them on the example's routed board (counts before and after, DRC
      unchanged).
- [ ] **No teardrop step.** Teardrops are added by hand in KiCad as the last
      step; a scripted pass would make them part of the flow
      (knowledge/pcb_standards.md).

## Findings from a private 14-layer SoC board (2027-01)

- [ ] `kicad_pcb` emitter: bottom-side footprints fail KiCad's `lib_footprint_mismatch` (knowledge/kicad_python.md);
      write flipped pads as KiCad's own flip does and add a test that round-trips a bottom 0402 and a QFN.
- [ ] `BoardBuilder.capacitor` owner default: the rail's source. Consider the most recently placed active part with a
      pin on the capacitor's net before the rail's source, or a rule that flags a regulator owning capacitors on a
      rail with a larger load (knowledge/placement.md, "Block placement of a whole board").
- [ ] PolarFire SoC device model: VDD and VDDA accept only 1.05 V (1.02-1.08); the 1.00 V operating point is
      valid and is reported as an error. Model both operating points.
- [ ] readable engine: the LMR33630ADDAR style names one GND pin where the data sheet's pin table has PGND and AGND.
- [ ] `bdgen check`: no waiver for a rule error (a known, reviewed finding stays an error on every run).
- [ ] readable engine: with about 60 sheets the root sheet's block grid runs past the A3 frame.

## Missing rules

- [ ] `layout.decap_distance`, `layout.decap_wrong_side` for *derived*
      pairs -- an assigned decoupling cap too far from its pin, or on the far
      face directly under it. A *declared* pair is checked by
      `layout.decoupling` (distance to a named pin, same side unless allowed).
- [ ] `layout.switcher_loop_area` -- input-cap loop area on each DC-DC.
- [ ] `layout.diff_pair_skew`, `layout.return_path`, `layout.unrouted`. On a routed
      board, skew, pair gap and length groups are checked by `route.pair-skew`,
      `route.pair-gap` and `route.length-group` (bdgen/route_rules.py).
- [ ] Routing practice still left as guidance (knowledge/routing_rules.md):
      a return via at each layer change of a declared fast net (needs a
      declared distance and the stack-up's reference planes), a preferred
      direction per signal layer (needs a declaration), signal loops and
      overlap-only joints as rules (today tools needing KiCad's connectivity).
- [ ] **`layout.trace_ampacity` is noisy.** 11 errors because power rails will
      be pours, not tracks. It must skip plane-served nets.
- [ ] **`power.bulk_capacitance` is one threshold for every rail** (4.7 uF). On
      a second design (2026-10) 10 of 26 rails failed it, nearly all correctly
      sized: LDO outputs (the LDO data sheet sets the minimum, often 0.47-1 uF),
      a VDDQ/2 reference, RC-filtered regulator signal inputs. Take the minimum
      from the source part (`Part.attributes`, cited) and by rail kind (ldo,
      reference, filtered input, load switch), 4.7 uF only as the fallback for
      switching regulator outputs.
- [ ] **Rail sources through series parts.** A rail fed through a current-sense
      shunt, an RC filter, a ferrite or a 0 ohm link has no power output pin on
      its own net, so `power.rail_source` cannot find its regulator. A design
      bridge solved it by walking through two-pin parts of 10 ohm or less, and
      inductors and ferrites; move that walk into the framework.
- [ ] **Output-pin types in imported symbols.** Regulator outputs typed
      `output` or `passive` instead of `power_out` (common in generated and
      vendor symbols) hide the power tree; the walk above uses pin names
      (VOUT, SW, LX) as the fallback.

## Placement contracts (`bdgen/layout/contracts.py`)

Declared in the requirements YAML (`clusters`, `critical`, `envelopes`,
`matched_groups`, `regions` with `pack: false` / `max_height_mm`, `between`
with `fraction`), each with a rule and a cost term. Left:

- [ ] **No stage chooses a rotation or side for a contract.** Matched rows,
      mirror pairs and a decoupling cap's side are reported only; the repair's
      lattice tries 0 and 90 degrees. A discrete sweep scored on
      `contracts.part_excess` would close it.
- [ ] **The repair ranks ties by reference.** Both parts of a decoupling
      contract carry the same excess, so the IC can be moved to its capacitor.
      Break ties by courtyard area (smallest first) -- after measuring on the
      bundled example over 5 seeds, since proximity ties go the same way.
- [ ] **Heights from footprint 3D models.** Envelopes and height limits use the
      declared `height_mm`, then the package table. Reading the model's extent
      (STEP/WRL bounds) would cover parts the table does not.
- [ ] **The legaliser keeps tall parts out of an envelope's bounding box**, not
      its polygon (the rule measures the polygon). An L-shaped envelope costs
      board area until the keepout machinery takes polygons.
- [ ] **The incremental gate runs the contract rules in full on every call**
      (they are not decomposed per unit). Cheap with a handful of contracts;
      decompose per contract if a design declares many.
- [ ] **Route-stage checks for two contracts.** `crystal` checks the straight
      path at placement; a routed trace of another net under the crystal is not
      checked. `esd_first` measures pad to pad, not along the routed net.
- [ ] **A cluster's region is a rectangle in board fractions**, like every
      region; polygons are envelopes only.
- [ ] **Not swept:** `Weights.contracts` (20) and `contracts.DISCRETE_EXCESS`
      (5 mm-equivalent) are chosen, not fitted.

## Reachability

- [ ] **No layout agent tools.** `bdgen/agent.py` exposes design and check
      tools; `cluster`, `place`, `legalize`, `route` are Python-only.
- [ ] **No layout CLI subcommands.** `bdgen place`, `bdgen route`,
      `bdgen layout`.
- [ ] **The emitter placement contract has no `side`.** Bottom-side placement
      cannot be expressed, let alone emitted.
- [ ] **The requirements file is not reachable from the CLI or agent tools.**

## Placement engines

- [ ] **Block placer: overflow targets.** A part whose owner is a balanced
      choice on a rail (a test point) can be sent far from its block when it
      overflows; target the block instead.
- [ ] **Block placer: a 2-board comparison as a test.** The private design's
      comparison (same floorplan, same blocks, same footprints) is the best
      evidence the placer works; an open example board with a declared
      floorplan should carry the same test here.

- [ ] **Orientation is optimised per component, independently.** A part's best
      angle depends on its neighbours' angles, which this cannot see.
- [ ] **The floorplan does not read the FPGA bank locations.** `floorplan.py`
      (D-048) gives every declared block a region and places the regions by
      inter-block cut weight and locked anchors, which is most of what was
      missing here. What it still ignores is that the SoC's bank geometry fixes
      *which side of the package* a block's nets come out of, so a block whose
      whole interface lands on bank 2 should sit on that side. The bank data is
      in the library and unused by the placer.
- [ ] **The floorplan cannot express an L-shaped block, or reserve a channel
      between two regions.** It is a slicing floorplan, so every region is a
      rectangle, and adjacency between heavily-connected blocks is achieved by
      minimising the cut rather than by leaving room for the wires to cross.
- [ ] **The floorplan is undone downstream, and only partly.** Region overhang
      on seed 0 goes 133 mm after global placement to 363 mm after legalisation
      and 557 mm after constraint repair, over 80 of 310 assigned parts. The
      free-space search now scores region overhang alongside distance and the
      legaliser's constraint step carries the term, which is what took it from
      405 mm to 363 mm; the rest is stage 5 moving parts to satisfy declared
      bounds, and some of that is correct rather than damage.
- [ ] **A placement repaired on the KiCad board cannot go back to the route
      stage.** The recommended workflow (pcb-place-route skill) repairs what
      stage 5 leaves with fit_part, clear_spot and the part-nudge proposals on
      the written board, but `pipeline.route_stage` routes the in-memory
      layout only. `benchmark.to_layout` reads a board for scoring, without
      the design's context; a read-back of positions, sides and rotations
      into the design's `Layout` would let the repaired board be routed with
      pairs coupled and lengths tuned.
- [x] **Routability estimate: wire the cost into a placer and measure it.**
      Done as `bdgen/layout/routefield.py` (opt-in `route_weight` /
      `routability: placement_weight`): global placer, legaliser searches and a
      gated relief pass. Measured on the estimate over 3 seeds
      (knowledge/placement.md). Left:
- [ ] **Routability objective: score it on routing completion.** The gains
      are on the estimate, which is also the objective. Route each seed with
      and without (`stop_after="route"`) and keep completion and opens.
- [ ] **Routability objective: weigh a congestion cell by its overflow, not
      only its ratio.** The capped ratio price let one near-zero-supply cell
      (ratio 106) take a seed's congestion overflow from 28 to 76 mm.
- [ ] **Routability objective: sweep `placement_weight` and
      `legalize_scale`** over 5 seeds (1 and 0.25 were chosen on 3).
- [ ] **Corridors: one axis-aligned band each.** An L-shaped bus needs two
      corridors or a `box_mm`; the legaliser keeps parts out of the band at the
      end parts' global positions, not where legalisation leaves them.
- [ ] **Escape budget: count sites per pin, not per region.** The check pools
      legal via sites in the IC's ring; a pin whose own side is walled in can
      still pass while the other sides have room.
- [ ] **Routability estimate: validate on a fresh routed example.** It has been
      scored against an older routed result of the example (no signal beyond
      pad density) and a private board (pads in hot cells open about twice as
      often). Run `bdgen routability --drc` on each route-stage result a
      benchmark produces and keep the `vs_router` numbers.
- [ ] **Routability estimate: per-pad escape, not only per cell.** A pad's
      own nearest via sites and outer-layer exit (the "stuck pin" of
      knowledge/routing_completion.md) is the unit routing fails on; a 2.5 mm
      cell averages it away. The same rasters can answer it per pad.
- [ ] **Routability estimate: the ring model ignores ball order inside a ring
      and depopulated balls.** It counts a ring's channels from the grid's
      size, and which balls of a ring go inner is taken in pin order.
- [ ] **`graph.infer_domains()` has no `high_speed` domain.**
- [ ] **`legalize` can report a false `still_overlapping`.** Final overlap is
      0.000 and KiCad agrees, but `_free_space_search` can fail mid-flow for a
      part a later stage resolves, and nothing re-checks.
- [ ] **`utilisation_report.occupied_fraction` can exceed 1** because it counts
      end-launch bodies hanging off the edge. Cosmetic; exclude locked flush
      parts.

## Calibration against human boards

`bdgen/layout/benchmark.py` reads any `.kicad_pcb` into a `Layout`. Two boards
wired up, CF-Chef and HadesMicro.

- [ ] **Reconsider gating on `overlap == 0`.** HadesMicro, a shipped board, has
      29.24 mm2 of courtyard overlap from its library courtyards. Our gate is
      stricter than manufactured reality.
- [ ] **`routed / HPWL` is 1.40-1.63** on those boards. Use that, not a guess,
      when converting an HPWL estimate to copper length.
- [ ] **Two boards is not a validation set.** Every tuned constant is fitted to
      one design.

## Closed in the constraint-enforcement pass

Kept as one-liners because each is a class of defect, not a one-off, and the
class is what is worth remembering.

- [x] **`power.rail_parent_matches_wiring`** -- compares a rail's declared parent
      against the nets on its regulator's input pins. Found the 1650 mA
      misattribution, and two more on its first run.
- [x] **`layout.can_clears_mechanical`** -- a shield can may not sit over a
      standoff. The 0.900 mm2 overlap it catches was presenting as an unfixable
      3.18 mm channel mismatch two stages downstream.
- [x] **Connector-vs-device ownership ties go to the connector**, because the
      connector cannot move. Recovered R14/C137 and R21/C154 -- the 249k + 20 pF
      first tap of the 1 Mohm input attenuator, which sat on the SMA node owned
      by nothing.
- [x] **Frequency-source net weights are derived**, not enumerated. The output
      nets of any oscillator get 25.0 against the `default` 1.0 two of them had.
      Weight 25 and not the 80 first tried: the detuning argument behind 80 is
      right for a bare crystal and wrong for the oscillator *modules* this board
      uses, and a test caught it by 0.9% because the 80 was dragging a 784-ball
      BGA toward a 3.2 mm part.
- [x] **`feasibility.check`** -- decides infeasible against satisfiable-but-unmet
      for proximity. Contradicted a hand diagnosis on its first run.

## Reliability -- reducing the manual intervention

Sorted by what actually went wrong, not by what sounds important. Four of the
five classes below are mechanically checkable; only the fifth needs judgement.

- [ ] `[!]` **Invariant rules over facts stored twice.** Every bug that cost a
      manual investigation was two representations disagreeing while each looked
      fine alone: `Rail.parent` against the regulator input nets; placer
      board-relative against emitter page origin (77 DRC errors); rotation sense
      against KiCad transpose; courtyard offsets subtracted unrotated. Each needs
      a rule that compares the pair.
- [ ] `[!]` **A round-trip test.** `benchmark.py` already reads a `.kicad_pcb`
      back into a `Layout`. Emit, read back, assert equality within tolerance.
      That one test catches the rotation sense, the origin offset, the pad
      rotation and the courtyard offset -- four separate bugs, every one of which
      was found by a person instead.
- [x] **Feasibility analysis before optimisation** -- done for proximity, in
      `bdgen/layout/feasibility.py`, reported in `layout.provenance["feasibility"]`
      and in the pipeline summary. It earned its keep on the first run by
      contradicting a hand diagnosis: `Y1 -> J7` had been declared infeasible and
      is satisfiable at 0.48 mm. `between` and `matched_distance` are still
      undecided, because both depend on where unlocked parts end up.
- [ ] **Property-based tests over synthetic designs.** Every correct-by-luck bug
      was exposed by changing the data, never by the golden design: the
      largest-device anchor with no occupancy check, the connector fallback
      spreading centres instead of packing by width. Generate designs varying the
      largest part size, connector count and courtyard aspect, and assert the
      invariants -- no locked-locked overlap, everything inside the outline, every
      constraint either met or reported infeasible.
- [ ] **A metrics API that cannot report a single seed, and that reads its
      numbers from the rules.** Both measurement errors in this project came from
      a diagnostic recomputing something a rule already computes: a single
      favourable seed quoted as representative, and origin-to-origin distance
      reported as though it were the courtyard gap `layout.proximity` checks.

## Decisions to record in the example's `DECISIONS.md`

- [ ] **D-010 and D-017 are stale.** D-010's title still says 113 x 108 mm; the
      board is 102 x 99 mm, measured from the STEP model. D-017 describes the
      expansion connector as a 2x29 header; it is a card edge.
- [ ] **The expansion connector is a card edge**, with the geometry measured off
      the assembly render, and what that implies for the outline.
- [ ] **Y1 is an ABLNO-V with pins 1 and 2 as Vc and GND**, not the reverse, and
      the footprint is the Abracon package, not the Fordahl one.
- [ ] **The mezzanine partition** -- which four roots move, why U20 goes with
      them, and why the shared rails are exported back rather than duplicated.
- [ ] **`spread0 = 0.0005`** in the global placer -- the one constant tuned
      rather than derived. Record the sweep.
- [ ] **Clustering defaults to `auto`** -- run Louvain and Leiden, keep the
      better modularity.

## Not in scope, stated so it is not rediscovered

Thermal simulation, signal-integrity simulation, panelisation, assembly
documentation, and any attempt to route the DDR4 interface to a timing budget.
