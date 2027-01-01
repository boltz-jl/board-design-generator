<!-- doc: title="Closing the last open connections on a dense board" status=draft date=2026-12-31 owner=boltz-jl -->
# Closing the last open connections on a dense board

The last few hundred open connections of a dense, partly hand-routed board, after the critical nets are
routed and locked and an autorouter has done what it can. Learned on a private 14-layer BGA design,
2026-10/11, going from 310 to 147 open connections with no new DRC findings.

## Find out why each connection is open before routing it

- **Sort the opens by escape state first.** For each end, walk its copper island (pad plus the tracks
  touching it) and ask whether the island holds a via or a through hole. An end with none is stuck on its
  pin's layer: no maze router on the inner layers can reach it. On the private design most single-ended
  opens were of this kind (both ends stuck: 23, one end stuck: 33, both ends on inner layers: 7, of 73).
  *measured, 2026-11*
- **Sort by kind too**: differential pair halves and transceiver nets, plane nets, small rails,
  single-ended signals. Each kind needs a different tool, and a generic router must leave the pairs alone
  (routed one half at a time they lose their coupling and impedance). *measured: a router without that
  rule routed 9 pair halves single-ended*
- **When a stuck pin has no via site, find what blocks the sites**: another part's pad (a placement
  problem), fixed copper (plane vias, locked or critical routes, holes), or movable copper only (a rip-up
  problem). On the private design, of 240 stuck pins, 11 were blocked by other parts' pads, 91 by movable
  copper only, and 100 had a free site for the small via but not the standard one: mostly a via-size and
  routing problem, not placement. *measured, 2026-10*
- **A pin that keeps coming back stuck may not be an escape problem.** The fan-out puts a via there, the
  route onward fails, the cleanup removes the via and stub as dangling, and the pin reads as stuck again.
  Route such a net with the router's debug output: the area reachable from each end shows where the route
  is walled in. On the private design a bundle of slow signals from the BGA to a connector 45 mm away was
  walled in at the BGA's edge on every layer, while the connector end reached most of the board.
  *measured, 2026-11*

- **Name the blocker at the site before choosing a fix.** `tools/via_site.py BOARD NET X,Y` lists what
  blocks a via there, by layer: another part's pad, a hole, locked copper, movable copper, the edge (a
  pour of another net refills and is listed apart). With `--search R` it lists the nearest clear sites and
  the nearest sites blocked by movable copper only, with what would have to move. Each blocked pin in a
  dense power area of a private design got its fix from that one list. *measured, 2026-11*
- **A pin under a large pad on the other side cannot take a signal via.** Two setting resistors on the
  bottom of a private design sat under a regulator's exposed pad and a large ground pad on the top; every
  via site at their pins hit the pad. No routing fixes that: move the part (below). *measured, 2026-11*

## Boxed-in pins: the order of fixes

For a pin with no via site and no path on its own layer, try in this order, each on a copy and checked
with DRC, and keep the first that closes the pin without a new finding. On a private design this order
took a dense power area from 37 to 26 open connections. *measured, 2026-11*

1. **The small via** (0.35/0.15 mm where the rules allow it), at the nearest site `via_site.py` finds.
   Shrink a via of the net that is in the way with `board_edit.py viasize:...`.
2. **Make the pocket bigger.** When two vias must share one gap, look at what runs through it, not at the
   pins: a supply bus or trunk passing through can often move 0.3 mm (`board_edit.py movept:...` moves a
   via with every track end on it). Moving one bus made room for two vias on a private design, where
   rerouting the pins had failed. *measured*
3. **Move the part**, or **flip it to the other side** (`board_edit.py flip:REF:x,y:rot`). A pull-up or a
   setting resistor can sit anywhere on its net; `tools/fit_part.py BOARD --ref REF --side F|B --win ...`
   lists the sites where it fits with each pad clear of other nets' copper. One flipped resistor closed a
   connection that had no via site on its side. *measured* For many ends at once, `tools/move_reroute.py
   --from-report RIP.json` moves the two-pad parts a `fanout_rip.py` report names as blocking (its
   `blocking_parts`), takes up their own copper and keeps a decoupling cap within `--decap-mm` of its pin;
   route their nets again afterwards.
4. **Remove the part** if the design allows it (a duplicate pull-up, a dropped option):
   `tools/part_remove.py` removes it and lists the copper that only served it as `board_edit.py`
   operations, to read before applying. *measured: four parallel pull-ups removed with their copper, one
   open connection less, no dangling copper left*
5. **Swap the pin** when the end is a programmable-logic or processor I/O ball inside a walled pocket:
   move the signal to a free ball of a compatible bank whose escape is open, on a copy of the board (old
   ball to no-connect, its U-side stub removed, new ball to the net), then route. Before proposing one:
   - check that the I/O constraint file (PDC, XDC, QSF) matches the pin map and the routed board's pads.
     Generated constraints lag the schematic: on a private design six signals had moved and six had been
     removed on the board while the constraint file still had the old pins; *measured, 2026-12*;
   - prove every swap legal in the vendor tool (a pin-placement build with the moved constraints), not by
     reading the package table;
   - a moved ball can free a neighbour's exit, so test the swaps together as well as one at a time.

## Buried vias for inner-layer hops

- **On a board whose outer layers are full of SMD pads, let inner-layer hops use buried vias.** A through via
  needs a clear site on every copper layer; a change between two inner routing layers does not need the outer
  layers at all. Where the fab drills buried vias (mechanically drilled, plugged and capped),
  declare the span: `hop_router.py --buried-via D/H:LAYERA-LAYERB` (inner layers
  only; a span to an outer layer is a blind via and is refused). The router places one only where it is cheaper
  than a through via or the only via that fits, never in a BGA courtyard and never as a plane drop. On a dense 8-layer board with one inner span declared, the router found three routes it had not found
  before, each through buried vias, but all three crossed a supply pour on the span's lower layer and were taken
  up again for cutting it; most open connections were walled in at a pad end, which no via type helps. Buried vias
  help the hop between inner layers, not an end boxed in on an outer layer: fan those out first, and keep the
  pours on the span's layers out of the routes (no `--cross-pours` for them) when trying buried vias.
  *measured, KiCad 10, 2026-12*
- **Keep the planes inside the span solid enough.** A buried via between two inner signal layers also crosses
  the plane layers between them, which clear round it like round a through via: the same antipad, but the
  outer layers stay free.
- **The tool does not change the board's rules.** Allow blind/buried vias in the project (Board Setup >
  Constraints, `allow_blind_buried_vias`) and give the fab the drill span. KiCad 10's DRC did not flag a buried
  via with the setting off on a synthetic board, so DRC passing does not prove the project allows them.
  *observed, KiCad 10, 2026-12*
- **A buried via's hole is only on its span.** A model that puts every via hole on every layer blocks tracks
  on the outer layers above a buried via and makes the router and fan-out tools refuse sites that are free;
  read the via's layer set (`IsOnLayer` per copper layer, type not `VIATYPE_THROUGH`).

## Order of the passes

1. **Prune redundant plane-net ties** on the outer layers. Each SMD pad of a plane net keeps its shortest
   track path to a via that lands in its net's fill (rule `route.plane-pad-via` reports a pad left without
   one); ties near large pads stay (current); every take-up is
   checked against the connectivity count, in groups, bisected on failure. On the private design this took
   up 503 tracks with the open count unchanged and freed routing space. *measured*
2. **Fan out the stuck ends**: the small via at the nearest free site (a 0.05 mm grid out to about 1.2 mm),
   joined by a short straight stub on the pin's layer, clear of other copper on every layer, of every hole
   and of the board edge. Stuck ends include stub tracks left without their via by earlier runs, not only
   pads. *measured: 212 -> 164 open with pads, 156 -> 150 more with stub ends* `tools/fanout_stuck.py` does
   this pass (`--from-report` takes the ends `hop_router.py --report` lists without escape; `--bga-via` inside
   BGA courtyards where the rules allow it; `--cross-pours` for a flood on a routing layer); after the router
   pass, `--remove-unused` takes out the fan-outs whose via nothing but its own stub reaches.
3. **Let the fan-out take up movable copper in the way**: thin unlocked plane and rail ties (re-tied by
   the next pass) and, as a second option, unlocked slow-signal tracks (routed again by the router). Score
   a site by its distance plus a cost per track taken up, and prefer sites that take up nothing.
   `fanout_stuck.py` reports how each end's candidate sites were blocked, so "movable copper only" ends can
   be handed to the rip-up (`hop_router.py --ripup`, with `--rip-power` for unlocked supply copper).
   `tools/fanout_rip.py` places such fan-outs itself: fanout_stuck's checks, but other nets' unlocked tracks
   and vias in the way are taken up (`--max-victims N` nets per end; never locked copper, pair halves or
   `--protect-class`); `--via-in-pad` where the process fills and caps vias in pads, `--neck-classes` for a
   narrow stub from a wide class's pin to its via. Run it with `--max-victims 0` first (free sites only), then
   victims in small batches (Rip-up, below). Ends it finds blocked by other parts' pads go to
   `tools/move_reroute.py` (the order of fixes above, step 3).
4. **Route the open connections one at a time** with a maze router over the signal layers, through new
   small vias and the net's existing vias (a fan-out via is a ready-made layer change); then a rip-up pass
   for those still open, kept only where the board's open count falls. `tools/hop_router.py` does this
   pass (power, then signals longest first, then plane-net pads tied to their plane), around locked copper,
   in a group it can remove again; the `hand-router` agent runs it pass by pass with a DRC after each.
5. **Take up what is left dangling**, then DRC and compare against the base board (below).

A bending escape (a maze from the pin to any via site within 3 mm, around neighbouring pads) added little
after the straight fan-out: an escape for 5 of 64 stuck pins on the private design. Most pins with no
straight site had no path within 3 mm at all. *measured, 2026-11*

## Rip-up

- **Pins next to a BGA need the BGA via to escape.** A router that never places a via inside a BGA courtyard
  leaves every pin whose only free sites lie in the courtyard (the passives tucked against the part, the outer
  balls' neighbours) boxed in, round after round. Allow the small via the BGA-area rule permits there, at that
  rule's clearance (`hop_router.py --bga-via D/H`, `fanout_stuck.py --bga-via D/H`), and nowhere else.
  *measured, a dense 8-layer board with two BGAs, 2026-12*
- **Free sites first; victims only in small, gated batches.** On a dense private 8-layer board, fan-outs at free
  sites only (via in pad allowed, the smallest via the rules allow outside the BGAs) followed by a router pass over
  every inner layer that can carry signals took the open connections 256 -> 232 with no DRC error and no net worse.
  Taking victims in bulk instead (179 fan-outs taking up 72 nets) and then re-routing everything made the board
  worse, 259 -> 282: not every victim found its way back. `fanout_rip.py --max-victims 0` first; then a few ends at a
  time with `--max-victims 1` (`--limit`), each batch re-routed and kept only where the open count fell.
  *measured, 2026-12*
- **Move shunt parts only to clear a site, never a series part.** Moving the series resistor of a clock pair took
  one half away from the other and broke the pair; moving the series resistor of a serial-bus clock opened both
  of its nets, and the router did not re-join them. `move_reroute.py` moves only parts with a pad on a ground or
  supply net (`--allow-series` to override) and leaves parts on a differential pair (and on `--protect-class`)
  where they are. *observed, a private design, 2026-12*
- **Give every part move an objective; apply routability relief on a routed board in small batches.** A move
  tool that was handed a list of parts and no stuck ends moved each part to the nearest legal site anyway (312 of
  395 in a dry run), taking up its copper for nothing; `move_reroute.py` now leaves a part with no objective, and
  `--targets` takes the offsets a placement-time relief suggests (`bdgen.layout.routefield` with
  `legalize._route_relief` on `routability.load_board`). On a dense 8-layer board with about 180 open connections,
  the relief found a cheaper spot for 336 of 395 movable shunt parts (cost 0.29 -> 0.20). Applied where the routed
  board had room and re-routed with rip-up: 11 moves in one area closed 4 connections; 31 and 45 moves in two
  other areas closed none and left other nets worse. The field does not see the board's unlocked copper (unless
  loaded with `include_tracks`), so every move takes up routing the router must win back: move a few parts near
  open ends at a time, gate each batch, keep only batches where the open count fell. *measured, 2027-01*
- **A rip-up pass can close one net by taking another's path.** The gate's per-net check caught a supply that a
  re-route left open while a previously open neighbour closed through its old path. Repair: put back the supply's
  old pieces, take up the neighbour's copper that shorts them (the neighbour is then open as before), and re-gate.
  *observed, 2027-01*
- **Take up a moved part's copper up to the first junction.** A walk that stopped at the track touching the
  pad's junction left a dangling stub where the pad's track met it; the piece up to the junction belongs to
  the part, the junction stays. *observed, 2026-12*
- **Rip up slow nets only.** Never take up a pair half, a transceiver net, a DDR net or a supply in a
  general rip-up pass.
- **Supply copper may be ripped and re-laid when the gate guards it.** On the same board, unlocked supply tracks
  and vias walled several signal ends in. Taking them up was worth it only with the guards of a signal rip-up
  plus two: the supply re-laid at its class width (never necked silently), and no taken-up net with more open
  connections than before, checked per net; plane nets and locked copper stay out of it. `hop_router.py
  --ripup --rip-power`. *measured, 2026-12*
- **A thin supply track may be taken up where it closes a loop**: its net stays joined without it, which
  the connectivity count after the take-up shows. Keep the change only if the open count falls; revert if
  the taken-up tracks leave other than two ends to reconnect.
- **Check every result per net, not just the total.** A fan-out that took up signal tracks closed three
  rails but left two signals open that it could not route again (net gain one); the same pass with only
  plane and rail tracks movable was the better result. *measured, 2026-11*

## Hand routing the tail (a private 8-layer RF board, 2027-01)

Learned taking the board from about 180 to about 160 open connections in a day, partly with the router and partly by
hand (a via or a short path placed by script and checked by DRC at once; a fast DRC program made a few seconds a try).

- **Read the rule a finding names before blaming a net class.** A via beside a power pin was refused, and the power
  class's 0.2 mm clearance was blamed; the finding named the board-wide custom rule (0.1 mm), which overrides net-class
  clearances, and the gap was 0.075 mm, not 0.125 as read. A rule change was proposed to the owner that was not needed;
  at 0.1 mm both "blocked" pins were routed. Read `rule '<name>'` in the DRC message, and recompute the gap from the
  pad boxes, before proposing a rule. *observed, 2027-01*
- **The router places no via inside a pad: place the escape by hand, then route the net alone.** Two nets whose far
  ends were small resistors closed (29 mm) once a via was placed in each resistor pad and the router was run on those
  nets only. Seeding pad vias at both ends of 34 other failing nets and routing them closed none: their ends were not
  the problem, the paths between were. Seed an escape only where the triage (via sites within 1 mm of each end) shows
  the end has no site outside the pad. *measured, 2027-01*
- **Raise the length cap before raising the rip-up limits.** The router's default longest connection (50 mm) had left
  10 connections never tried; with 150 mm and an 8 mm window a pass closed 7. Raising the rip-up limits alone (80
  tracks, 10 nets per connection) closed nothing. *measured, 2027-01*
- **A pour can be cut by another net's route without any guard noticing.** A new route crossed a supply pour on an
  inner layer and cut two decoupling capacitors off from it. The router saw the supply net get worse but only took up
  that net's own new copper (none); the island guard, which counts islands holding a pad or via, did not rise,
  because the same run removed an island elsewhere. The per-net gate after the pass caught it. When a pour net gets
  worse with no new copper of its own, take up, by bisection, the other nets' new routes that cross its pour (a fix
  the router needs); until then, gate per net after every pass. *observed, 2027-01*
- **A clear via site near an end is not a connection.** A triage that reports the nearest clear via site within
  1 mm of each open end is for deciding where to work; the site may be outside the pad. Place the via inside the
  pad, or add the stub to it, and check after saving that what you laid kept its net (knowledge/kicad_python.md,
  "Saving a board can change the net of new copper"). *observed, 2027-01*
- **Shrink vias only where every contact survives.** Replacing 0.6/0.3 vias by the 0.45/0.2 board minimum frees
  room, but routers end tracks on the ring and fan-out vias overlap pad edges: shrinking every eligible via opened 72
  connections; keeping only those whose own-net contacts all still touch at the smaller size shrank 583 of 1054 with
  no connection lost (`tools/via_shrink.py`). *measured, 2027-01*
- **A lone test pad far from its rail can cost a corridor.** A power test pad kept in a grouped test field was fed by
  a 35 mm, 0.5 mm wide trunk that ran down the one empty inner layer through the densest block and walled about nine
  signals in. With the owner's agreement the pad moved beside its rail (placed on the rail's own track) and the trunk
  went. Check what each test pad's feed crosses before grouping test pads by phase. *observed, 2027-01*

## Signals across a supply pour

- **A track across a pour can cut it in two, and the open count barely shows it.** On a layer shared by
  slow signals and supply pours, four signal runs (two from earlier routing, two grown in maze-router
  passes allowed onto that layer) cut two supplies' pours between the regulator and its loads. Each split
  added one open connection, among about 150; the board total even fell over the same passes. Moving the
  four runs to other layers rejoined both pours (islands of one supply with a via in them 7 -> 5, its
  opens 2 -> 1; the other's opens 3 -> 1) and routed three of the four again; the fourth found no path off
  that layer and went back on it on a path that leaves the pour whole. *measured, a private design, 2026-11*
  Rule `route.track-through-pour` lists every signal track more than a notch inside another net's pour.
- **Count a pour's islands, not only the opens.** Merge the fills of all zones of the net on the layer
  first (adjacent zones of one net are separate polygons: 40 "islands" unmerged, 7 merged), then count
  the islands that hold a via or pad of the net. A router allowed across a pour checks that count before
  and after its pass and takes up again the new copper of a net that raised it.
- **A supply tie across another supply's pour does the same.** A thin bias track on the power layer cut a
  regulator's own output pour (one island became two, the smaller piece without a via). Moving the tie to a
  signal layer left the pour whole. Check the islands of every pour the tie
  crosses, not only of the tie's net. *measured, a private design, 2026-11*
- **A ground flood on a routing layer walls pins in.** After a first maze pass on a private 8-layer board, most
  ends left open were walled in: the outer layer's ground flood surrounded each pin with its clearance, so no path
  left it on that layer. A pass that let tracks cross that one flood (it refills round them), with the
  pour-island count checked after it and the routes that split the flood taken up again, closed a further share
  with no new DRC finding and the flood whole. `tools/hop_router.py --cross-pours "^GND$"`. *measured, 2026-12*
- **A connectivity bridge is not a feed.** Rejoining a split pour with a thin track and a few small vias
  makes the net count as connected, but a whole rail's current then flows through them. Take the
  splitting track off the layer instead.

- **Under a fine-pitch BGA the plane fills between neighbouring vias only if pitch - via diameter >= 2 x zone
  clearance + zone minimum width.** At 0.8 mm pitch with 0.45 mm vias, 0.35 mm is left: a 0.2 mm zone clearance
  leaves no fill between orthogonal neighbours, only diagonal paths (about 0.68 mm). Set the plane zones to the
  BGA-area clearance the rules already allow (0.1 mm) and a minimum width the fab makes (0.127 mm); the rule for
  the rest of the board still holds, because a zone uses the larger of its own clearance and the rule's. On a
  private 8-layer board it closed a few plane connections (3 of about 60 plane opens) and gave the planes a web
  under the part; it is not a cure for walled-in pins. *measured*

- **Stitch plane pads before pouring a mixed signal and plane layer.** A stitching tool that treats that layer
  as a signal layer sees the new pour's fill as an obstacle: on a private board it placed 137 vias with the
  pour in place and 449 without it. Stitch first, then pour; when a pour exists already, remove its zones,
  stitch, and pour again. *measured*

## Cleanup after a pass

- **Dangling is not the same as debris on a partly routed board.** The fan-out vias and stubs of nets not
  routed yet, and locked hand-routed stubs waiting for their other half, are reported dangling. Clean up last,
  limited with `--nets`; `tools/rm_dangling.py` keeps locked items unless `--include-locked` is given.
  *observed*
- **Removing dangling copper exposes the next piece of a chain.** One cleanup round takes off the dangling
  end; the piece behind it then dangles. Loop until DRC shows nothing new, or remove the whole new copper
  of a failed net at once by comparing item UUIDs with the base board. A fine-grid maze path drawn as a
  staircase of 0.035 mm pieces needed 20 rounds before it was removed whole. *measured* Deleting a via that
  joins only one layer does the same: its track then dangles. Delete the via together with its stub back to the
  first joint, and re-run the audit. *observed, a private design, 2026-12*
- **Simplify maze paths before writing them**: merge collinear cells into segments, or the board fills with
  tiny tracks.

- **Routers and earlier passes leave dead loops and duplicate copies of a run.** A loop that ends at
  nothing, or two parallel copies of one connection, fills a channel another net needs; a rule set with
  the dangling-track check turned off does not show them. Look for copper of a net that reaches no pad on
  one side, and remove a "redundant" copy only when the open count after removing it is unchanged: one
  that looked redundant on a private design was the only link (the count rose by one). *measured*

## Board edge and cut-outs

- **Cut-outs inside the outline are board edge too.** Mounting holes drawn as circles on the edge-cuts
  layer need the copper-to-edge clearance; a router that kept only to the outer box put copper too close to
  one. *measured*
- **The edge bounding box includes the outline's line width** (KiCad's `GetBoardEdgesBoundingBox`). Keep a
  new via's centre a via radius plus the edge clearance plus the line width inside it. An inset that went
  negative for the small via put one 0.45 mm from the edge. *measured*

- **A site inside a notch touches no edge line.** A placement search that tested pads only against the edge
  lines offered a site wholly inside an edge notch, and a via-placing tool that tested no edge put a via 0.23 mm
  from the board edge. Test every site against the board outline as a polygon (KiCad's
  `GetBoardPolygonOutlines`: notches and cut-outs included) for inside, then for the edge clearance.
  `tools/fit_part.py` and `tools/stitch_pads.py` do (`_boardgeo.on_board`). *measured, a private design, 2026-12*

- **Two thin tracks fit along the edge** where pads start 0.75 mm in: 0.3 mm edge clearance, two 0.1 mm
  tracks with 0.1 mm gaps. A free channel when the inside is full. *measured, a private design*

## Verify before writing to the person's board

Every pass runs on a copy. Write the result to the board the person edits only when:

- the editor is closed (no KiCad process) and there is no lock file next to the project;
- the board's hash is the one recorded at the last write (the person has not saved in between);
- the copy's DRC against the base shows no new findings of any kind, and the open count fell;
- no net has more open connections than in the base (a total that falls can hide a supply that got worse),
  and no supply pour has more islands with a via or pad (above);
- no pair or transceiver track changed length (a per-net length diff);
- copper of other nets next to the high-speed routes has not grown beyond a set amount.

Record the new hash after the write.

## Autorouters on a dense, partly hand-routed board

- **Freerouting did not help at this stage.** Given the whole board it spent its 15-minute budget in the
  fan-out stage; given a region of it, it reported 4254 clearance violations already present in its model
  of the board, and each pass took about 10 minutes for one more connection. A maze router of your own,
  with every result checked against KiCad's own shapes and DRC, did better (`tools/hop_router.py`).
  *measured, 2026-11*
- **Pass Freerouting absolute paths** when its working directory is not where the DSN is; with a relative
  path it fails to read the input and writes no session.

## Placement lessons from routing

- **Leave a via site per pin for passives on long single-ended nets**; see [placement.md](placement.md).
- **Setting parts go at their IC**, and no part goes under another part's exposed pad on the other side;
  see [placement.md](placement.md).

## Routability estimate before routing (`bdgen routability`)

`bdgen/layout/routability.py` estimates, from a placement alone and in under a second for a 470-part board,
where routing will run short: BGA escape per side and ring, a congestion map, a via budget. Checked against
the open connections a router left on two boards (2.5 mm cells; open ends per cell from KiCad's DRC report).

- **Score a hot-spot map per pad, not per cell.** Open ends sit on pads, so any map that follows pad density
  "predicts" them: pad count per cell alone had a rank correlation of 0.50 to 0.56 with open ends per cell on
  both boards, as good as or better than every estimate. The fair test is the open rate of the pads in hot
  cells against the others (`compare_opens`, `rate_ratio`). *measured, 2026-12*
- **On a partly hand-routed private 8-layer board (four signal layers, two 0.8 mm BGAs), the map carried
  information beyond density.** Congestion hot cells were 13% of the board and held 59% of the signal open
  ends; their pads were left open 1.95 times as often as the others (rank correlation with open rate 0.31,
  against 0.16 for pad count). Via-budget hot cells held 70% of the plane-net open ends in 14% of the board,
  open rate 3.8 times. *measured, 2026-12*
- **On an older routed result of the bundled example (four signal layers) it carried none.** Pads in hot
  cells were open no more often than others (rate ratio 0.7 to 0.9 at the default thresholds); 55% of the
  BGA's signal balls were open, on every ring alike, which says that router was the limit, not the placement. Treat the map as a screen:
  look at the regions it names, do not rank placements by its scalar (the example's D-075 and its
  measured-supply follow-up found aggregate figures do not rank completion either). *measured, 2026-12*
- **Read the board's own design rules before judging a BGA escape.** With a 0.254 mm hole-to-copper rule a
  0.8 mm ball field has no trace between two escape vias and each inner layer takes one ring; with 0.20 mm it
  takes one trace per channel. On the private board that is "needs five signal layers, has four" against
  "fits in four"; the board escaped every inner ring. The estimate reads the minimums from the project file
  beside the board (`rules_from_project`). *measured*
- **Ground floods do not take channel; supply pours and keep-outs do.** Calling a layer a plane because one
  zone covers most of it took a mixed signal and supply-pour layer out of routing on the private board (three
  routing layers instead of four). The layer table's `power` type says which layers are planes. *measured*

## Tooling traps

Measured on a dense 8-layer board with two BGAs and locked hand routing, KiCad 10, 2026-12 (the general
scripting pitfalls are in [kicad_python.md](kicad_python.md)):

- **After `Remove()` the board object may be unusable: delete, save and reload.** Later calls on the same board
  failed. A tool that takes items up for a trial moves them
  away and clears their net (hop_router's rip-up), and deletes for real only at the end, through
  `board.Delete()`; anything after that runs on the board saved and loaded again.
- **`GetEffectiveNetClass()` and `GetRatsnestForNet()` return objects you cannot use from KiCad 10's Python.**
  Neither gave a net class or ratsnest edges a tool could read. Read the class by name, `net.GetNetClassName()`, and look it up in the design settings'
  `m_NetSettings.GetNetclasses()` (the default class from `GetDefaultNetclass()`); take ratsnest ends from
  pcbnew's connectivity clusters (`hop_router.py`) or from kicad-cli's DRC JSON (`unconnected_items`, capped at
  about 500).
- **A pcbnew script piped into `tail` can look hung.** Python buffers its output when it is not a terminal, so
  `... | tail` shows nothing until the script ends, which on a large board is many minutes: it was taken for a
  hang and stopped. Run it with `python -u` (or `print(..., flush=True)`) to a log file and read the log.
- **Compare pcbnew items by uuid, never with `is`.** Every listing of the board's tracks hands out new
  wrappers; a fan-out remover that skipped "itself" with `t is via` found every via used by itself and removed
  none. `item.m_Uuid.AsString()` (kicad_python.md says the same; it was missed again in new code).
- **A layer named like a supply is taken for a plane and never routed.** hop_router's default `--plane-layer-re`
  (`gnd|pwr|power|plane|vcc|vdd|vss`) classes an inner layer named like "In4_Power" as a plane even when it carries
  slow signals beside its pours, so no pass ever routes on it. On a mixed layer give `--layers` (and
  `--plane-layers`) explicitly; it is one of the changes behind the 256 -> 232 above. *measured, 2026-12*
- **`parse_known_args` abbreviates.** A wrapper that took its own options first with `parse_known_args` and passed
  the rest on read `--via 0.6/0.3` as its own `--via-in-pad`, then failed on the stray value. Build such a parser
  with `allow_abbrev=False`. *measured, synthetic board*
- **Keep a fan-out via off its own pad.** A via placed touching its SMD pad (edge on edge) counts as joined to
  the pad, so a remover that asks "does anything but its stub reach this via" keeps every unused fan-out. Place
  the via a small gap away (`fanout_stuck.py --pad-gap`, 0.05 mm). *measured, synthetic board* Where the process
  fills and caps vias in pads (`fanout_rip.py --via-in-pad`), a via in its pad is a real fan-out: remove the unused
  ones by the report's uuids and check them by eye, since the remover sees the pad as using the via.

- **A router wrapper that copies its input to its output when it finds no route** leaves a "result" file
  that looks like success, and a stale one from an earlier run looks the same. Check the run's own success
  line (or delete the output first), never whether the file exists. Missed twice on a private design.
  *measured*
- **Build router masks and run KiCad scripts one at a time.** Several KiCad Python processes building masks
  of the same board at once deadlocked; one at a time, each with a timeout, did not. *observed, KiCad 10*

## Reporting

- **kicad-cli's DRC report lists at most about 500 unconnected items.** On a board with more open connections
  than that (pcbnew's `GetUnconnectedCount`), the JSON report listed 499 both before and after a pass that
  closed many of them. Count opens with pcbnew's connectivity, or a tool that reads the report sees no progress until
  the count falls below the cap. `tools/hop_router.py` computes the opens from connectivity and takes the
  report only to restrict a run. *measured, 2026-12*

- **Keep the tool's own advisories apart from DRC findings.** A routing guide that added its own warnings
  to the new DRC count reported 178 "new DRC errors" when DRC itself had none. An advisory such as "other
  nets on a high-speed layer" is worth showing only by distance to the high-speed traces, not by layer
  alone. *observed*

## The last twenty: lessons from the final rounds

Learned on a private 14-layer, through-via-only board with about 880 parts, 2026-12, going from 171 to 17
open connections over about 25 rounds. Most rounds that stalled did so because of a tool defect or a wrong
diagnosis, not because the board was full.

### Diagnose before routing

- **Measure how full the field is before blaming congestion.** The field the last opens crossed was about
  35% full on each layer; every open was sealed at an *end* (no via site next to the pad or ball), not
  blocked in the middle. Region rip-ups aimed at "congestion" failed for five rounds; per-end escape work
  closed nets in the next two. Count fill per layer in the field and via sites within 1 mm of each end
  first. *measured, a private design, 2026-12*
- **A router's search box can report a wall that is not there.** A router that searches the ends' bounding
  box plus 3 mm said "no path" for nets that had to leave round the end of a connector's pin row or around a
  part. With the box widened, or a corridor search over the whole board, most "walled" nets in two areas had
  paths. Run the uncapped two-ended reach check (see the routing skill) on the whole board, not the box.
  *measured*
- **Start and goal nodes are the net's whole copper island on every layer.** A router that started only from
  the pad, on the pad's layer, reported a pin as sealed (719 reachable cells) when the net's existing through
  via next to it reached the field. Treat every same-net via and through-hole pad as a start or goal on all
  layers. *measured: two nets closed as soon as the router started from their vias*
- **Do not detect differential pairs by name suffix.** The tools treated every net ending in `_N` as a pair
  half: active-low single-ended nets (chip selects, resets) got the large pair via and could never be ripped
  up. One BGA "pocket" reported as sealed had a free small-via site in the pad all along. A pair is a net
  whose `_P`/`_N` partner exists (or a KiCad diff-pair class), nothing else. *measured: fixing it closed a
  net with no copper moved*
- **A pin between pads with a sub-trace gap leaves only round the row ends.** A 1.25 mm pitch through-hole
  header with 0.95 mm pads leaves 0.30 mm between pads: no 0.12/0.10 mm track passes on any layer, so its
  inner-row pins must exit at the row ends or through a 0.09 mm neck under the same rule as a BGA neck-down.
  *measured, a private design, 2026-12*

### Router defects that look like a full board

- **Own-net pins must be hard obstacles in rip-up.** A rip-up router that treated the victim's own pins as
  soft walked over the same end on every retry and failed with "pinned-out". Fixes: pins hard; a 0.3 mm
  escape keep-out at each crowded victim end (dropped once if it seals the target); re-lay victims tightest
  end first; count a T-junction on a victim as a chain end. *measured: no run failed "pinned-out" after*
- **Re-lay a many-pad victim whole.** Splitting a bus-like victim (SPI clock, I²C) into chains failed as
  "complex victim"; re-laying the whole net (never a plane or GND net) worked. *measured*
- **An edit set built over several opens must remove its own earlier copper.** An applier that removes only
  copper already on the board leaves a victim laid earlier in the same run under its own re-lay: 23 shorts,
  12 crossings and 10 clearance errors in one region. Reconcile the edit set (net out adds and removes)
  before applying. *measured*
- **Keep a net's BGA fan-out when re-laying it.** Taking the fan-out up with the net left the ball with no
  legal via site at all; rip the net but keep its escape via, then route on fixed copper without moving
  other nets. That re-laid a safety line 1.70x -> 1.39x where rip-up of other nets had failed. *measured*

### What worked and what did not

- **Region rip-up is net-negative in a field that carries length-capped lines.** Three region runs (a full
  box, half boxes, a pre-pass for the capped lines) all ended worse (21 -> 30 open). With each cut capped line
  held to its original length, the shortening the uncapped run had shown went away. *measured, 2026-12*
- **A corridor search beats rip-up for the last nets.** Find the path that crosses the fewest movable items
  (a cost per item, uncapped), turn it into waypoints, and route between them with the ordinary router. It
  closed two opens and shortened four length-capped lines (3.33x -> 1.84x, 1.88x -> 1.45x, 1.82x -> 1.42x,
  1.63x -> 1.40x) with no part moved, after placement moves had been planned for the same area. *measured*
- **A route inside a pour is a slot, not a notch.** Before allowing a signal across a supply pour, run a
  least-pour path (a cost per cell inside the pour) and measure the length inside: 39 mm inside two rails'
  pours split both (four new power opens). A notch is a few millimetres at an escape; anything longer needs
  a different layer or the pours re-planned. *measured*
- **An in-pad via on a passive needs the other layers checked, not just the pad.** A plan to move a ground
  via into a 0402 capacitor's pad failed because another part's pin sat over the pad on the top side and two
  tracks crossed it on inner layers. *measured*

### Length-capped lines

- **A length cap turns every line it applies to into a wall.** Lines that may not get longer cannot move out
  of another net's way. Decide the deviation policy before the last rounds: count the lines already over
  the cap, then judge a new near-limit route against them. On the private board about 20 carried lines were
  over 1.5x (worst 3.6x) while new routes at 1.61x and 1.64x were being refused; the owner accepted the two
  as recorded deviations, with a rule to shorten every line over 2x before fabrication. An open net blocks
  the build; a line 10% over its cap usually does not. *decision, 2026-12*

### Parallel work and tools

- **Work in parallel copies, merge by edit set.** Separate worktrees per area, each producing an edit set
  (tracks, vias, removals, part moves), merged into the main board in order with a gate after each set. Never
  transplant a plane or GND net whole; name the vias and stubs. On a conflict keep the newer copper and
  re-route the transplanted net locally. *measured, about 20 transplants, none lost*
- **Judge a third-party autorouter on the same measure and the same start.** An open-source router given a
  region with all signal copper taken up reported 140 unconnected items against the board's 21; the measure
  was the same (KiCad unconnected items) but its start was hundreds of items, it was stopped before its
  finishing rounds, and a failed five-pin net counts up to four items. In nets it was about 38 against 20.
  It modelled the board at a 0.05 mm grid on every layer and needed more than 4 GB per process for its
  finishing steps, knew one via size only (so it could not use the small-via escapes the sealed ends
  needed), and its pin-swap stage crashed. Record such a result scoped to its limits. *measured, 2026-12*
- **Cap memory per process and per job,** and never kill processes with a filter on a path: one matched the
  shell running it and killed it. Stop processes by process ID. *observed*
- **Give every agent its own scratch folder.** Agents sharing one overwrote each other's boards. *observed*

### A zone-fill helper that also cleans up is not a fill

**Do:** on a hand-routed or partly routed board, fill zones with a call that changes nothing but the fills
(`fill_zones(..., fill_only=True)`, or kicad-cli's `--refill-zones` on a copy for DRC), and compare the boards item by
item before keeping the result. **Why:** the emitter's fill also drops empty zones and trims dangling copper, which is
right for a board it just wrote; on a partly routed board the dangling copper is the fan-out of nets not routed yet,
much of it locked. **Where:** a fixer trial on a private 8-layer board with two fine-pitch BGAs: the fill removed 297
segments and 192 vias; the fixer's item-by-item scope check refused it. *measured, 2026*

