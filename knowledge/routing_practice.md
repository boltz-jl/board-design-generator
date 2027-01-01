<!-- doc: title="Routing practice: where signals run, what a finished route looks like, how to tidy it" status=draft date=2026-12-01 owner=boltz-jl -->
# Routing practice: where signals run, what a finished route looks like, how to tidy it

Rules for every net once the board is routed, and the scripted clean-up that gets an autorouted or
maze-routed board there. Learned on a private dense multilayer board with a fine-pitch BGA, 2026-11.
The checks are the routing practice rules (`bdgen verify --practice`, `tools/route_rules.py`; which statement
each rule checks and which stay guidance: [routing_rules.md](routing_rules.md)), `tools/route_audit.py`,
`tools/overlap_joints.py`, `tools/pair_together.py`, `tools/prune_loops.py --list` and KiCad's DRC.

## Rules for all nets

- **Outer layers carry pads, fan-out and short links only.** A pad to its via (fan-out, up to about 2 mm)
  and links between neighbouring parts (up to about 5 mm) stay on the outer layers; longer signal runs go
  on inner layers between ground planes. Exceptions: power, ground, termination rails, and documented hops
  of a matched bus to terminations on the other side. Why: an inner track between two planes is a stripline
  (the field is contained, the impedance steady, crosstalk lower, it radiates and picks up less); a
  microstrip on the outside is not. The outer layers are needed for parts, decoupling ties and rework, and
  outer copper is exposed to handling and ESD. High-reliability design rules say tracks should not be on
  external layers ([pcb_standards.md](pcb_standards.md)). Check: rule `route.outer-run`, or `route_audit.py --outer F.Cu,B.Cu
  --outer-max 5`, lists every signal run over the limit; KiCad's DRC cannot express a per-layer length
  limit. Fix: `tools/move_inside.py` (below). *reference: stripline vs microstrip practice; observed*
- **45 and 90 degree geometry, no grid stair steps.** Runs of segments under 0.1 mm (a maze router's grid
  drawn as a staircase) and segments at odd angles look unfinished, hide acute corners and confuse every
  tool that follows track ends. Mitre 90-degree corners where there is room. Check: rules `route.jog`, `route.odd-angle`,
  `route.acute-corner`, `route.right-angle-corner`; `route_audit.py` ("tiny segment <0.1", "off-45 angle",
  "90 corner", "acute corner"). *observed: review practice*
- **Exact joints.** Every track end lies exactly on a pad, a via, another track's end or another track's
  centre line. Nothing is joined by overlapping copper only, and nothing dangles. KiCad counts an
  overlap as connected, so its DRC passes; but the next edit that shortens one piece opens the net with
  no visible gap, and tools that walk track ends disagree with KiCad there. Check:
  `tools/overlap_joints.py` (off-centre ends, and nets that split when joined exactly). Fix:
  `tidy_routes.py --passes snap`. *measured, 2026-11*
- **No copper loops on signal nets.** A loop is two paths between the same points: an antenna, a stub
  that reflects, extra length on a matched net, and a channel lost to other nets. Power and ground may
  mesh. Check: `prune_loops.py BOARD --list --exclude "GND*,+*"`. *observed: review practice*
- **Pairs that need no impedance still run side by side.** RS-422 lines and Kelvin sense pairs have no
  gap or impedance rule, so a tidy-up that treats them as single nets drifts them apart and loses their
  noise rejection. Tidy them as pairs (`tidy_routes.py --loose-pairs`) and check the share of each line
  within 0.5 mm of its partner (`tools/pair_together.py`). *observed*
- **Route a pair as one object, not as a half and a preference.** On a lattice, search one leader line
  where both tracks fit (P at +a cells along the normal, N at -b, a + b the pair pitch in cells, the
  cells between free), then lay both halves as whole-cell offsets of it with mitred corners: the gap is
  constant by construction. Routing the second half with a surcharge for leaving the partner's spacing
  ran the halves side by side, but at 0.40 mm centre to centre where the plan asked 0.31 mm, because the
  grid's reservation for two wide nets forbids the nearer cell; the coupled route held 0.27 mm (the
  nearest legal lattice spacing) for 87 % of each half's length, the rest being pad breakouts.
  `bdgen.layout.pairs`, run by `pipeline.route_stage`. *measured, synthetic 3-pair board, 2026-12*
- **Reserve a pair's own copper narrowly while its breakouts search.** The grid's wide-net convention
  (each net's half-span claimed beside its centreline) double-counts the clearance between a breakout
  and its own partner's trunk: the breakouts hooked round their trunk ends, then could not get out at
  all, and the pair dropped to an inner layer with four vias it did not need. Reserving the partner at
  `m - sw - 1` cells (m the legal centre spacing in cells, sw the breakout's own half-span) keeps every
  breakout exactly at the rule and the pair stayed on its pads' layer. *measured, same board*
- **A narrow reservation for tracks is not one for vias.** The via test assumes routed copper already
  carries its own half-span, so with the partner reserved narrowly a breakout via landed inside a wide
  partner's clearance. Re-check each breakout via against the partner grown by the missing half-span.
  And put both halves on the grid, tracks and vias, before committing either: committing P placed
  return-path stitch vias on N's not-yet-committed track (three hole-clearance findings on the bundled
  example) and beside N's via (one hole-to-hole). Both were
  caught only by the stage's geometric gate, which took the pairs up again. *measured, bundled example,
  2026-12*
- **Escape a pair from a ball grid as a pair: choose both balls' vias together, then launch the trunk
  between them.** A breakout from the ball itself cannot leave a 0.8 mm field at a pair's width on the
  lattice, and the per-ball fanout picks each ball's site alone, so the two vias can land on opposite
  sides. Rank site pairs: parallel dogbones (same direction, equal length, vias side by side) first, then
  mirrored, then any legal pair; check each via and dogbone exactly against the pads and against the
  partner's via and dogbone; reserve both before the trunk search; start the trunk on an inner layer.
  `bdgen.layout.pairescape`. Synthetic two-BGA board, six pairs: 6/6 coupled with it, 2/6 without.
  *measured, synthetic, 2026-12*
- **Check round pads as circles in any clearance gate that judges BGA escapes.** The diagonal gap site
  clears a 0.40 mm ball by tens of micrometres as a circle and fails it as the ball's bounding square (the
  corner is 83 um nearer), so a square-pad gate took up every legal escape. *measured, synthetic, 2026-12*
- **Route pairs first; couple them only where the corridor allows.** On the bundled example (one placement,
  seed 0) putting the pair nets first in the order, uncoupled, routed 1.9 points more of the board than the
  router's own order; routing them coupled took 1.05 of that back, because a coupled pair needs a corridor for
  both tracks and their gap. Over seeds 0/1/2 the coupled stage was +0.5, -4.2 and 0.0 points against the router
  alone, with 14-16 of 40 pairs coupled and the pair skew tuned to 0.0005-4.6 mm against 8.6-11.1 mm. Measure the
  stage against the router alone on several seeds before trusting a mean. *measured, bundled example, 2026-12*
- **Measure what routing leaves for clean-up, not only what it connects.** After the route stage, tidy_routes
  mitred about 60 % of the right-angle corners and removed 116-153 vertices without changing DRC errors or opens,
  but the jog count did not fall (140-249 before, 144-252 after): a lattice router's stair steps survive a
  string-pull pass that keeps every junction, so they need their own pass or a router that does not lay them.
  *measured, bundled example, 2026-12*
- **A leader turn must leave room for the outer track's mitre.** The outer half's corner sits k cells along
  both normals, beyond either run's cells; check those cells at the turn, or the laid trunk fails its exact
  check afterwards. And when a breakout is boxed in at a trunk end, pull that end back and retry before
  giving up on coupling. *observed, bundled example and synthetic, 2026-12*
- **Decide a pair's polarity by breakout length, not by which side a pad lies on.** Testing which side
  of the trunk's first step the P pad lies misread a straight pair as crossed whenever the trunk
  launched sideways (both pads on one side of that step). Each end voting for the assignment that makes
  its two breakouts shortest reads it right; when the ends disagree, the pair really crosses and only a
  breakout on another layer can do it. *measured, same board*
- **Tune a pair with coupled bumps: one serpentine on the centreline, offset to both halves.** The turns
  of a bump cancel, so both offsets gain exactly what the centreline gains and the pair stays matched and
  at its gap. Two geometric limits: the mitre must be at least about 0.3 x the pair pitch, because the
  inner half loses `pitch x tan 22.5` of each mitre leg (a 0.05 mm mitre folds back on a 0.27 mm pair);
  and the straight lead-in before the row must be longer than the offset's shift at the first mitre, or
  the outer copy starts behind its own segment. `bdgen.layout.lengthmatch`; on a KiCad board
  `tools/length_tune.py --pair P,N=MM` lays the same rows (`serpentine.coupled_path`). *measured*
- **Check a pair's new halves against each other at the pair's own gap, not the board clearance.** A pair's gap
  (0.15 mm between 0.1 mm tracks on a 0.25 mm pitch, or a coupled gap below the general clearance) is set by
  its impedance, and the offset copies keep it by construction. A check of the new N half against the new P
  half at the board clearance refused every row on a pair whose gap was at the clearance; check them at the
  smaller of the two, less a rounding allowance, and every other net at the full clearance. *measured,
  synthetic board, 2026-12*
- **Tune a pair as a pair on the finished board too.** Tuning one half at a time (`length_tune.py --add` on
  P, then on N) opens the pair where each bump sits: the halves run apart for the bump's height. Use the
  coupled rows for length, and one-half bumps only for the last bit of skew. *reference: coupled-bump
  geometry above; observed on a dense 8-layer board, 2026-12*
- **Gate the copper a stage made, with exact geometry, and check the gate against KiCad.** The route
  stage checks every track and via against pads, tracks, vias and holes in millimetres and takes up the
  less critical net of any finding; on the synthetic board, after 39 bumps and 63 mm of added length,
  that check and KiCad's DRC under the fab's rule file both found nothing. A lattice's clearance model is
  an approximation; anything edited off the lattice (serpentines) has none. *measured*
- **A return via next to every layer change of a fast signal.** When a fast signal changes layer, its
  return current changes reference plane; a ground via (or a pair of them, for a pair) next to the signal
  via gives it a short path. Plan the sites with the fan-out, they are hard to add later. *reference:
  high-speed layout practice*
- **Edge distance.** Keep copper the edge clearance plus half the outline's line width inside the edge,
  and treat edge-cut circles (mounting holes) as edge too ([routing_completion.md](routing_completion.md)).
  The tidy and move tools check both.
- **Give the tidy-up the board's real clearances.** Its defaults are for a fine-pitch board; on a board with
  0.15 mm copper rules and a 0.2 mm rule to through-hole pads, the defaults pulled tracks 0.13 to 0.15 mm from
  test-point pads and onto the edge of an inner slot: 14 DRC errors and one net opened. Run it with the larger
  of the board and fabricator clearances (pad-to-track, hole, edge) plus a small margin, refill zones, run DRC
  under the fabricator's rules, and put back the original copper of any net the tidy broke (copy that net's
  tracks from the input board). With that it halved the jogs and cut right-angle corners by two thirds at no
  DRC cost. *measured, 2026-12 (4-layer power prototype)*
- **Teardrops last.** Add teardrops on pads and vias after the routing is final: every later edit has to
  work around them, and a tidy-up that moves a track end leaves the old teardrop behind. They are needed
  where the build standard relies on the 90-degree breakout allowance ([pcb_standards.md](pcb_standards.md)).
  *observed*

## Post-route power audit

DRC 0 proves clearance and connectivity only. Once a board is routed and tidied, before the post-layout analyses
and again before a fab release, run `tools/power_audit.py BOARD.kicad_pcb` (KiCad's Python) and go through each
category with `--show`: power copper at signal width, power vias with small drills, ground pads of power parts
that share a via with another part (`ground daisy-chain`) or have none near (`ground pad no own via`), copper
and vias under connector bodies, vias in the gap between two pads of a part, and two-pad nets routed the long way
round (`detour`). Set the thresholds to the design: `--min-power-width` and `--min-power-drill` to the narrowest
power track and via the design's current allows, `--power`/`--gnd` to its net names, `--connectors` to the parts
with a metal shell when only those matter. Fix what is real; record what stays and why (for example "power
neck-downs between BGA balls"). `--fail-on CATS` turns chosen categories into a gate.

- **Read the counts by kind, not as totals.** On a dense multilayer board most of "power at signal width" was
  the design's own default track width for short power stubs, and "power via small drill" was the board's
  standard small via used for every net: both say "rate these paths for their current", not "fix 1500 items".
  The short pieces into fine-pitch pins and between balls of a BGA are listed apart as `power neck-down`
  (information). The few long ones (a supply over 10 mm at 0.2 mm on an inner layer) are the findings.
  *measured, a private 14-layer board, 2027-01*
- **Through-hole headers and board-to-board connectors have no metal shell.** Copper under a plastic body is
  allowed; narrow `--connectors` to shielded parts (USB, RJ45, coax, M.2 sockets) when the plastic ones swamp
  the list. *observed*

Check list adapted from studio-edul/pcb-layout-skill `routing_review.md` §1 (MIT; THIRD_PARTY_NOTICES.md).

## Moving long runs inside

`tools/move_inside.py` takes connected runs of one net on an outer layer, longest first, with exactly
two ends. An end on a through via or a through-hole pad is already a layer change; an end on an SMD pad
gets a new via within 2 mm with a short stub. Each candidate inner layer gets a single-layer A* route
from via to via, kept if it is at most 1.5 times the old run plus 2 mm; then the old run goes. Runs with
no single-layer route can be lifted for a multi-layer router (`--rip`), and `tools/restore_runs.py` puts
back what that router does not close, so a run is never left half moved. Length-matched buses, pairs,
power and runs with more than two ends are left alone. *measured, a private design, 2026-11*

## The clean-up method

`tools/tidy_routes.py` redraws only the track between fixed points, and never moves a pad, a via or a
junction. Order:

1. `snap`: zero-length and duplicate tracks out; ends that only overlap their net's copper moved onto the
   pad centre, via, track end or centre line they touch.
2. `rm_dangling.py` on KiCad's DRC report, repeated until DRC reports nothing dangling.
3. `pull,chamfer`: each chain between anchors string-pulled into straight, 45/90-degree two-segment or
   three-segment runs; odd-angle hops squared; 90-degree corners mitred.
4. `rm_dangling.py` again; `prune_loops.py` on the signal nets that still have loops.
5. A last `snap`, then DRC, `route_audit.py`, `overlap_joints.py` and the design's length checks against
   the board before.

Guard rails, each one learned from a failure or a near miss:

- **Keep pads, vias and junctions.** Only the track between anchors is redrawn; an anchor is a pad, a via,
  a T-junction, a width change or a chain end. The connectivity cannot change that way.
- **Clear by a margin above the rule.** New runs keep a margin above the rule clearance (for example
  0.12 mm on a 0.10 mm rule, `--cl` and `--snapcl`); snap moves, which
  only straighten an existing end, are checked at the rule. A tidy-up that uses the rule exactly leaves
  copper that the next rule change or fab adjustment turns into findings.
- **The net's own copper is an obstacle**, except within 0.3 mm of the two anchors the run joins.
  Without that, a pulled run cuts across another branch of its own net and makes a new loop.
- **A length budget for matched nets.** A replacement on a length-matched net may change the run by a
  small step, and the net by a set budget in all (`--matched-step`, `--matched-budget`, defaults 0.1 and
  0.3 mm); matched nets are not chamfered. Straightening removes length, and the
  meanders are the length budget. Check with the design's length check afterwards.
- **Protect impedance pairs.** Pairs get the exact snap fixes only; redrawing one line of a pair alone
  breaks its coupling. A pair's stair steps need both lines redrawn together, which this tool does not
  do. `redraw45.py`, `angle_fix.py` and `octi_reroute.py` leave pairs alone too; a pair is a declared one
  (`routing.pairs` of the layout requirements, `--layout-spec`) or a `*_P`/`*_N` net with its partner.
- **Trim dead ends by DRC, not by a rule of your own.** `rm_dangling.py` removes exactly what KiCad's
  DRC reports dangling, matched by kind, net, position and length, and then lets the clean-up guard put
  back any net that opened (KiCad's dangling test looks at track ends, not at a T hanging on a track's middle).
- **Never trust a home-made connectivity test over KiCad's.** Compare the unconnected count and every net's
  open count before and after each step; a step that opens anything is undone. Every clean-up tool now runs
  the clean-up guard (below) on its own output; DRC with unconnected items stays the final word.
- **High-speed and matched nets keep their distance.** New runs of a matched bus keep the distance the
  design's rules set from transceiver nets, and the reverse (`--hs`, `--matched`, `--hs-cl`).
- **No new crossings of a split plane.** On the signal layer next to a split power plane, a new run may
  not cross the plane's zone edges more often than the run it replaces.

### The clean-up guard

Every clean-up tool (`tidy_routes.py`, `redraw45.py`, `angle_fix.py`, `octi_reroute.py`, `rm_dangling.py`) ends by
running `bdgen/cleanup_guard.py` on its input and output, and the registered fixers (`bdgen/fixers.py`) run it before
KiCad's DRC. It needs no KiCad. On every net whose copper or fill changed it refuses:

| Check | Refused when | Learned from |
|---|---|---|
| `opens` | the net's pads and fills fall into more connected pieces (KiCad's rule: an anchor within the other item's copper grown by half its own width) | near-T openings by tidy and redraw passes; dangling removal at a T |
| `locked` | a locked track, arc or via moved, was removed or appeared | a snap pass that moved locked copper of a copied cell |
| `pair-coupling` | a pair lost more than 0.2 mm of the length it runs at its gap (declared `routing.pair_gap_mm`, else the gap it was routed at) | halves of a pair re-drawn one at a time |
| `pair-skew` | a pair's skew went over its declared tolerance, or over its old value when that was already over, or grew by more than 0.05 mm with none declared | a serpentine straightened on one half |
| `length-group` | a length group's spread went over its `tolerance_mm` (or grew, if it was over already) | serpentines straightened by tidy passes |
| `footprint` | a part moved: no clean-up step may do that (the whole edit is undone) | |

A net that fails is put back as it was in the input, its tracks, arcs and vias byte for byte; both halves of a pair,
and the changed members of a length group, go back together; a net whose new copper would come within `--guard-cl`
(0.2 mm) of copper put back goes back too, so a revert never makes a clearance error. Zone fills are left as the
tool wrote them: refill before DRC. Each tool writes `OUT.guard.json`; `--no-guard` skips it. Pairs and length
groups that live only in the layout requirements need `--layout-spec` (JSON in KiCad's Python, which has no
PyYAML; `LAYOUT_SPEC` for `tools/tidy_pipeline.sh`): without it the guard knows only `*_P`/`*_N` pairs, and a
serpentine on an undeclared net is just a long track. Regression cases: `regress/cases/cleanup-guard-*`.

## Lessons

- **A junction test that joins by overlap marks every stair-step corner as a branch.** When the grid step
  is shorter than the track width, each step's ends overlap the next-but-one piece, so a chain finder that treats
  "touching" as a junction sees a T at every corner and finds no chains to pull. Anchors must come from
  exact joints: shared end points, ends on a centre line, pads, vias. *measured, 2026-11*
- **Deleting by a home-made connectivity rule removed live copper.** A dead-end trim that decided
  "touches nothing" by its own geometry removed tracks that joined by overlap only, and opened nets that
  KiCad had counted as routed. The trim now goes by KiCad's DRC report. *measured, 2026-11*
- **Trimming can leave overlap-only joints.** Removing a dead stub can leave the next piece joined to its
  neighbour only by overlap. Run the snap pass again after every trim, then `overlap_joints.py`.
  *measured, 2026-11*
- **A pruned loop can lengthen a net.** The pruning keeps the shortest path from the source pad to each
  other pad; when the loop's shorter branch is not on that path (it served a pad already reached), the
  longer branch stays. Check lengths of matched nets after pruning, and fix the source part per net
  (`--src-for`) for buses. *measured, 2026-11*
- **Loops that the pruning cannot trace stay.** A net whose pads are not all reached in the track graph
  (an overlap-only joint, a pad joined through a zone) is skipped, not pruned: pruning an incomplete graph
  removes live copper. Snap first, then prune. *observed*

## Lessons from a private 6-layer power prototype (2026-12)

- **A clean DRC is not a finished route.** The board passed DRC and board-design-generator's verify with 82 jogs, 12 odd angles and
  scattered bench routes. `tools/route_metrics.py` measures what DRC does not: jogs (a piece under 0.25 mm between
  two bends, not at a pad or via), odd angles, acute and unmitred corners. A 45-degree leg cutting a 90-degree
  corner between perpendicular runs is a mitre leg, not a jog: count it apart, or the target "0 unmitred corners"
  contradicts "0 jogs". The same definitions (`bdgen/routegeo.py`) are the rules `route.jog`, `route.odd-angle`,
  `route.acute-corner` and `route.right-angle-corner`. *measured*
- **The tidy's `--cl` must be the fab's pad-to-track rule (plus 0.01), not the track rule.** At 0.12 or 0.16 the
  pull pass drew tracks 0.165-0.198 mm from plated test-point pads under a 0.20 mm pad rule. *measured*
- **The tidy used to move and remove locked copper in its snap pass** (8 locked segments of a copied cell), and
  could open a net by straightening a track that another track ended on in its middle (a router T). Both fixed in
  `tools/tidy_routes.py` 2026-12-12; check the locked census after every clean-up step anyway. *measured*
- **What the tidy leaves, a stricter re-draw clears.** The tidy's candidate runs allow 0.1 mm legs (themselves
  jogs) and do not constrain the turns where a window meets the rest of the chain. `tools/redraw45.py` (1-3 runs,
  45-degree turns only, legs of 0.3 mm or more, the boundary turns included) took 82 jogs to 7 on the first pass;
  after re-routing, 3 jogs, 2 acute and 3 unmitred corners were left, plus 15 odd angles that are almost all the
  last piece into a pad off the router's 0.1 mm grid. Those are a hand finish. *measured*
- **Layer directions make bundles.** A grid router with a cost on steps against each layer's direction (inner
  signal layer horizontal, bottom vertical) and on the top layer put related signals side by side. Raising the via
  cost from 10 to 30 cut vias 227 to 200 but boxed in one net; keep whichever result is complete. *measured*
- **Look at the copper.** Lone via pairs in open space and long diagonals across the board read as machine output
  and are found on a layer plot, not by any count. *observed* A via pair that takes a net to another layer only to
  cross a track is now counted (`route.via-hop`); the diagonals still need the plot.

## Lessons from finishing two prototype boards to the human-drawn metrics (2026-12-13)

- **Tidy passes can open a near-T junction.** `tidy_routes.py` (snap and pull) and `redraw45.py` both dropped a
  connection where a track ended close to, but not exactly on, another track of its net: the end was not taken as
  an anchor, the host track was redrawn, and the end was left in the air. Three nets on two boards (a
  compensation node, a supply and a blocking line). Run DRC with unconnected items after every tidy pass, not only
  at the end; `tools/tidy_pipeline.sh` prints the count per step. *measured* Fixed 2026-12-30: `tidy_routes.py`
  splits a host track at an end within its connection reach (half the two widths) and moves the end onto it;
  `redraw45.py` keeps every T, near-T and via its window touched; the clean-up guard reverts what any pass still
  opens (regress cases `cleanup-guard-near-t-tidy`, `cleanup-guard-near-t-redraw`). *measured, synthetic boards,
  KiCad 10*
- **What redraw45 leaves, moving the fixed points clears.** The last odd angles and jogs sat at vias and joints a
  fraction of a millimetre off the 45-degree lines, and at track ends on pads off the router's grid. Moving an
  unlocked via or joint by up to 0.35 mm, or sliding a track end inside its pad, with every move clearance-checked
  (`tools/angle_fix.py`), then re-routing whatever chain is still bad as a 0/45/90 A* path with legs of 0.25 mm or
  more (`tools/octi_reroute.py`, with short windows when the whole chain does not fit) took both boards to 0 jogs,
  0 odd angles, 0 acute and 0 unmitred corners. *measured*
- **Run DRC on a board saved with refilled zones.** A DRC run straight on a board whose tracks moved, without a
  zone refill, reports the stale fills as clearance errors against the new copper (one tidy round on a 4-layer
  board: 10 errors, all gone after a refill). Refill (`ZONE_FILLER`) and save, or use `kicad-cli pcb drc
  --refill-zones` (refills in memory, does not save). *measured*

## Lessons from tidying a dense 14-layer board (a private design, 2026-12-14)

- **KiCad measures the two pad exits of a fine-pitch pair as a coupled section.** On a 0.5 mm-pitch clock output
  both lines left their pads straight and parallel; KiCad 10's differential-pair check reported the exits as a
  coupled section with a 0.41 mm gap, against a 0.10-0.14 mm pair rule. Start one exit at 45 degrees from inside its
  pad, so no segment of one line runs parallel to the other line's exit, then couple the pair at the rule gap. Also
  check the pair is in the right rule's name list: KiCad resolves pair rules by net name, and a pair missing from the
  outer-layer list was checked against the inner-layer gap. Rule `route.pair-exit`. *measured, KiCad 10*
- **Guards a route tidier needs beyond clearance.** A tidy pipeline (`tidy_routes`, `redraw45`, `angle_fix`,
  `octi_reroute`) run on a dense 14-layer board proposed 741 edit groups; a guard in front of the apply step passed
  402 and the apply step still reverted 4. Check every edit group, and refuse it when it:
  - changes any net's connectivity (compare each net's connected-item groups before and after the group, revert on
    any change; the 4 reverted groups were near-T openings, see the lesson above; `bdgen/cleanup_guard.py` does
    this per net, with locked copper, pairs and length groups, "The clean-up guard" above);
  - makes power copper longer or narrower (the first run without this guard raised a rail's DC drop by 0.75 mV);
  - pushes copper into another net's pour, or cuts a pour;
  - makes a corner sharper or adds a U-turn (an audit counts them; a "tidy" that adds them is not tidier);
  - touches a chain that ends on nothing (a stub): leave it for an explicit dead-end step, do not redraw it;
  - puts a via (a stitching or fill via above all) inside, or within the fab's mask clearance of, a board-level
    solder-mask opening (exposed rim, test land): keep the fab's opening clearance plus a margin (0.09 + 0.05 mm
    on one fab's rules), else the mask between via and opening is a sliver or a bridge;
  - leaves a leg shorter than the audit's own jog threshold (use the audit's number, not a new one).
  Then run the DC-drop and current checks of the rails touched, not only DRC. *measured* The same holds for a
  single dead-end stub deleted on a power net: one deletion beside a waived current-check spot moved that spot's
  analysed current (one waiver fewer, one new finding). Run the current check after every deletion on a power net,
  and re-read which spots the waivers still cover. *measured*
- **`route_audit.py` counted ends as dangling by their centre point.** A track end whose centre lies just outside
  its pad, or just short of another track, but whose round end overlaps it by the track width, is connected for
  KiCad and was counted as a dangling end by the audit. On a 14-layer board 64 dangling ends were left after a
  clean-up; with the round end tested (the tool now does), 4 remained. Fixing the board instead means extending
  each such end into its pad along its own direction, which a guard must still check. *measured, KiCad 10,
  2026-12-14*
- **GND stitching pitch: λ/20 at the highest frequency of concern.** board-design-generator had no pitch rule; one board used the
  owner's 2-3 mm. A common rule of thumb for a ground via fence or pour stitching is a pitch under λ/20 of the
  highest significant frequency (λ/10 at most), with λ the guided wavelength in the dielectric:
  λ = c / (f √εr,eff). For εr,eff about 4: 1 GHz gives 7.5 mm, 5 GHz 1.5 mm. Take f from the fastest edge
  (f ≈ 0.35 / t_rise) or the highest clock harmonic that matters for EMC, and check the result against the fab's
  via-to-via minimum. It is a rule of thumb, not a standard: some vendors leave the spacing to the design. Rule
  `route.stitch-pitch` checks it where the requirements declare the frequency (`routing.stitching`).
  *reference: Altium, "Everything you need to know about stitching vias"
  (https://resources.altium.com/p/everything-you-need-know-about-stitching-vias); Sierra Circuits PCB glossary,
  "Stitching vias" (https://sierraconnect.protoexpress.com/t/pcb-glossary-stitching-vias/4115), λ/20 to λ/10*

## Lessons from a controller swap on a routed 6-layer power board (2026-12-26)

- **Lay the long Kelvin pair by hand before the router runs.** Four settings of the maze router stopped at 4 to 7 open
  nets, each time around the current-sense pair, and every retry ripped up a different neighbour. With the pair laid as
  locked copper on an inner layer, the same router closed all but one net in its first pass. Reason: a pair that crosses
  the whole channel cuts the layer in two, so where it goes decides every other route. (measured)
- **Carry the good copper of an earlier run over instead of starting again.** After moving a part or locking a lane, copy
  the old run's unlocked tracks that still clear the new copper onto the new board, then route only what is open: 41 opens
  became 12. (measured)
- **Remove dangling copper one piece at a time and count the opens after each.** KiCad also reports a track as dangling
  when another track joins it in mid-segment. Removing all reported pieces for several rounds opened four connected nets.
  Split the T-junctions first (a vertex at each), then keep any piece whose removal opens something. (measured) The
  same on another board: supply nets with pours went from 0 to 8 opens. `rm_dangling.py` now runs the clean-up guard
  after each round and puts back every net that opened (regress case `cleanup-guard-rm-dangling-t`). (measured)
- **A pour that passes a gate pin can shrink to a hair.** A rule-driven clearance left 0.25 mm of a 3.9 A output pour beside
  the pass FET's gate via, with no DRC finding. Solve the current density of every power pour; the cure was a second
  layer under the source pins with vias in the pads (15.5 to 5.2 A/mm). (measured, simulated copper)
- **Route metrics at zero do not mean the board reads as hand-drawn.** Jogs, odd, acute and right angles were all 0, the
  pass report said PASS, and the first look at the layer plots still showed lone diagonals up to 33 mm across empty
  board, tracks looping round the controller and scattered layer changes. Look at every layer after the last change and
  record it (`tools/visual_check.py`); the pass gate now needs that record. (observed; owner's rule, 2026-12-26)
- **A long control net is often a placement fault: move the part, not the track.** Rerouting four detouring nets on their
  own gained at most 10 %. The cause was small resistors and diodes a third of a board away from the pin they serve,
  carried over from the older controller's layout. A search over the free side that shortens the spanning tree of each
  net (critical parts fixed, a cost per moved part) picked ten parts to move; the same router then closed every net in
  one pass, the four nets went from 297 to 102 mm, and the board lost 34 of 262 vias. Compare each net's track length with the
  spanning tree of its pads before the last routing round. (measured)
- **Date a simulation by the board file it ran for, not by git.** A re-run with identical numbers leaves no new commit, so
  a check on dates calls it stale for ever. Store the board's SHA-256 with each result and compare that. (measured)

## Lessons from routing the RF lines of an 8-layer RF board (2026-12)

- **Place RF passives in chain order before routing RF.** The block placer treats DC blocks, shunt pads, chokes and
  0 ohm option links as support parts of their block, so it puts them wherever there is room. On one board a fitted
  RF link sat 35 mm from its SMP, a driver's shunt pad sat 11 mm from its pin, and the RX lineup ran in reverse.
  Routed as placed, that leaves open stubs comparable to λ/4 at 2 GHz. Before RF routing: re-orient the inline parts
  so the chain flows one way, then place each passive against the pads it joins (shunt pad on the line, series part
  between its two neighbours). Measure the compartment fill first: at 78 % courtyard fill there was no room left for
  the line corridors, which is a floorplan problem, not a routing one. *measured* (a design repo's
  RF placement script)
- **Option links that serve two population variants cannot all be stub-free.** A 0 ohm link whose variant path ends
  far from the connector (balun output, LNA output) leaves an open branch on the other variant's line, however the
  link is placed. Decide the variant, or leave that branch unrouted and rework it, and say which in the layout notes.
  *observed*
- **No solder mask on GCPW: keep the opening off the pads, and scope the DRC exemption.** A mask opening over line and
  slots also exposes the neighbouring pins of a fine-pitch part, which removes the mask dam between them. Stop the
  opening about 0.15 mm short of every pad. The line-to-pour exposure that is left is reported by KiCad as
  `solder_mask_bridge`. KiCad 10 accepts a scoped rule that marks only that exposure and still reports mask bridges
  elsewhere: `(rule "rf mask opening" (condition "A.memberOfGroup('rf_route')") (constraint bridged_mask) (severity ignore))`.
  *measured, KiCad 10*. **Follow-up (same board, owner decision):** with the openings kept off the pads only 10 % of
  the line length stayed bare, which buys nothing. Mask the GCPW and size it for 50 ohm under mask instead (on 7628
  0.21 mm: 0.324 mm unmasked read 46.9 ohm under mask; 0.288 mm is 50 ohm masked, 2D field solve). *measured*
- **pcbnew `Board.Save()` rewrites the `.kicad_pro`** with every default spelled out (hundreds of changed lines, no
  setting changed). Restore it from Git after a scripted save unless the project settings were meant to change.
  *observed, KiCad 10*
- **`CONNECTIVITY_DATA.GetConnectedPads(pad)` returned nothing** for pads joined by tracks (KiCad 10 Python), while
  `GetConnectedItems(pad)` returned them. Check a net's completeness with `GetConnectedItems` and the pad keys, not
  with `GetConnectedPads`. The DRC JSON also caps `unconnected_items` near 500, so before-and-after counts from it
  can look equal; use `GetUnconnectedCount()`. *measured, KiCad 10*
- **A standalone `ZONE_FILLER` on a board saved outside its project folder ignores the project's custom rules.** Here
  the board-edge rule was missed, and the planes were filled to the edge. Refill only the zones the script added
  (fence vias of the plane's own net need no plane refill), or run from the folder that holds the `.kicad_dru`.
  *observed*

## Lessons from the second RF pass on the same board (2026-12)

- **pcbnew: detach, then `Delete`, never `Remove`, when a script clears its own items.** `BOARD.Remove(item)` on the
  members of a group (tracks, vias, zones, shapes) left the board object unusable in KiCad 10: the next
  `GetTracks()` failed with `'SwigPyObject' object is not iterable`. It happened only once other modules (numpy and the
  script's own) were imported, so a bare test passed. `group.RemoveItem(item)` and then `board.Delete(item)` works.
  *measured, KiCad 10*
- **Use the pcbnew layer constants, never layer numbers.** In KiCad 10 `B_Cu` is 2, not 31. A free-space map built
  with layer 31 showed the whole bottom side empty; the real bottom was full of decoupling. *measured, KiCad 10*
- **A courtyard-only placement check is not enough once the board has copper.** A part placed by search landed its pads
  on the owner's vias and in the SMP edge-launch notches (the notches are `Edge.Cuts` drawn inside the connector
  footprints, not on the board outline). Test every candidate's pads against other nets' vias, same-side tracks, and
  every `Edge.Cuts` shape on the board and in footprints, with the edge rule. A rasterised copper map with an integral
  image keeps the test cheap. Also check the floorplan's bottom keep-outs: one reached 2 mm past the can wall. *measured*
- **Orient detector and other RF-input ICs toward their source before anyone hand-routes their outputs.** A dual
  detector faced its coupler across a 1.1 mm gap with its inputs on that side; turning it so the inputs faced the free
  strip would have fixed the layout, but its output pins already carried the owner's hand-routing, so it could not move.
  *observed*
- **A directional coupler's tap side can often be flipped by feeding it from the other end**, if the data sheet allows
  it (TTM X4C20L1-20G "Configuration-2": pin 6 input, pin 4 coupled, pin 3 isolated). Turning the part 180 degrees then
  puts the taps on the side of the detector, and the line on the other. *reference (TTM Rev B p2)*
- **A BGA-to-BGA bus keeps its across-bus order from end to end: sort both ends the same way.** Project each pair's
  centroid on the axis across the bus, at both parts, and match ascending to ascending. A scratch test that sorted one
  end in reverse laid an outer-row plan out backwards and reported conflicts that came from the test. Count the
  pair-order inversions before routing (80 of 120 on the FPGA placer's plan, 5 on the board-aware plan). *measured*
- **One stripline layer does not carry 16 LVDS pairs out of an AD9361 (BC-144, 0.8 mm).** Its LVDS balls sit up to
  five rows deep. With the FPGA side fixed (all pairs on the outer rows, row A escaping on L1), 27 of 32 nets still
  conflicted round the AD9361 on L3 alone. Plan two stripline layers (or via-in-pad) for that bus from the stack-up
  stage. *measured (negotiated-congestion router, 10 iterations)*
- **Carry schematic net changes onto a routed board pad by pad, with the fan-out.** When the board can no longer be
  rebuilt (hand-routing on it) and the schematic sits in another project folder, set each pad to its netlist net and
  move the stub and via that reach no other pad with it; report any real route instead of renaming it (a design
  repo's net-sync script). Compare SWIG objects by key or UUID, never with `is`. *measured*
- **BGA escape stubs made in a batch must see each other.** An escape search that only adds its vias and L1 stubs to
  the board after all sites are chosen lets neighbouring stubs cross, and one that checks a stub against pads only
  lets it run into existing tracks. Add each escape to the board as soon as it is chosen, and test the stub segment
  against tracks and vias too. Route the layer holding a ball with no fan-out via first: the other layer's copper can
  leave it no escape site. *measured (a design repo's LVDS router, 5 DRC errors before, 0 after)*
- **Interior LVDS balls need their fan-out vias aimed at the bus.** With the AD9361's LVDS fan-out vias pointing in
  four directions (a generic quadrant fan-out), the routes collided next to the balls on both stripline layers while
  the rest of the bus was clean. Aim those vias toward the side the bus leaves from before routing. *observed*
- **A part whose only copper is pin-to-pin straps can be moved with them.** Moving a part that carries someone's
  hand-routing is usually off limits, but straps with both ends on the part's own pads move with their pads, so the
  owner's work is kept as drawn. *measured*

## Lessons from tidying the bundled example after the route stage (2026-12-30)

- **The full tidy pipeline does not scale to a dense generated board: time one pass before running three.** On a
  10-layer board with about 3700 track segments and 2400 vias straight from the route stage, `tidy_routes.py` and
  one `redraw45.py` pass took about a minute each, one `angle_fix.py` pass 22 minutes and one `octi_reroute.py` pass
  had not finished after 50 minutes, so the `tidy-routes` fixer (three rounds) would run for hours. On a board
  that size, run `tidy_routes` alone first (`ROUNDS=0 tools/tidy_pipeline.sh`), then the slow passes on a window or
  a few nets, or on a laptop overnight. (measured, one board, on a machine running other jobs)
