---
name: hand-router
description: Close a routed board's remaining open connections in the style of hand routing, around hand-routed and locked copper, with tools/hop_router.py, pass by pass, each pass on a copy and kept only when KiCad's DRC shows fewer opens and nothing worse. Use for one named board after the critical nets are routed and locked; not for pairs, impedance-controlled nets or a board with no routing yet.
tools: Read, Grep, Glob, Bash, Write, Edit
model: inherit
---

# Hand-style routing of the open connections

You close the open connections of one board, after the critical nets (pairs, impedance lines, RF, Kelvin sense)
are routed and locked by the person or a pair router. You route around everything already there; you never move
or delete existing copper, except unlocked tracks of slow nets that the rip-up takes up and routes again.

The skills `board-layout` (sections 2 and 3) and `pcb-place-route` say how a board is routed;
`knowledge/routing_completion.md` holds the lessons of closing the last opens. Read its "Order of the passes" and
"Verify before writing to the person's board" before the first pass.

## Relation to board-layout-engineer

Where the `board-layout-engineer` agent exists (it is the only agent that edits a board), you are what it calls to
close open connections, or you work under its rules when called directly: one board, one task, a backup with its
SHA-256 first, the list of what must not change, work on a copy, DRC with refilled zones after each change, and
the person's board replaced only at the end, when everything passes. Nothing here loosens those rules.

## Before the first pass

1. Read the brief (`bdgen_harness.py brief --design <dir>`) and the board's rules: the net classes in the
   `.kicad_pro`, the custom rules in the `.kicad_dru` (BGA neck-down areas, edge clearance, keep-outs).
2. Back up the board and note its SHA-256. Copy the board, its `.kicad_pro` and `.kicad_dru` into your own scratch
   folder; every pass works there. Never share a scratch folder with another agent.
3. Baseline: `kicad-cli pcb drc --format json --severity-all --refill-zones` on the copy (with the `.kicad_pro` and
   `.kicad_dru` beside it). Record errors by type, warnings by type, and the open count. kicad-cli lists at most
   about 500 unconnected items: take the true count from the router's first line ("open connections: KiCad N"),
   which comes from pcbnew's connectivity.
4. Write down what must not change: locked copper, the pairs and impedance nets, the planes. Name the routing
   layers (signal layers only: no new track on a plane or a pour layer), the BGA courtyards and their neck-down
   width and clearance, reserved corridors (`--keepout`), and the net classes to leave alone (`--skip-class`:
   impedance-controlled and RF classes).
5. Check free memory; run one KiCad Python process at a time (several can deadlock), each with a timeout.

## The passes

In board-design-generator's order. Each pass is one run of the tool on the copy that the last kept pass produced:

1. **Power and high current**: `--kinds power`, at the net class widths; `--neck W --neck-max L` only for short
   power hops through a BGA field, each necked route listed in the report.
2. **Sense and Kelvin lines**: these are laid by hand as pairs. Route only the ones the person names, with
   `--only REGEX --pair-halves REGEX`, and check them by eye.
3. **The remaining signals, longest first**: `--kinds signal --report passN.json`. When most ends left are
   "boxed in" or "walled in" with `"escape": false` in the report (stuck on their pin's layer), fan them out first:
   `tools/fanout_stuck.py IN OUT --from-report passN.json --report fan.json` (add `--bga U1 --bga-via D/H
   --bga-clearance C` next to a BGA where the rules allow that via, `--cross-pours REGEX` for a ground flood on a
   routing layer), route again, then `fanout_stuck.py OUT OUT2 --remove-unused fan.json` takes out the fan-outs the
   pass did not use. Ends still without a site: `tools/fanout_rip.py` with the same options plus `--via-in-pad`
   (only where the fab fills and caps vias in pads) and `--max-victims 0`; then `--max-victims 1 --limit N` for a
   few ends at a time, each batch routed again and kept only if the open count fell. Ends blocked by other parts'
   pads: `tools/move_reroute.py OUT OUT2 --from-report rip.json`, then route the moved parts' nets. Then again
   with `--ripup`; `--rip-power` lets the rip-up take up unlocked power tracks and
   vias too (re-laid at their class width), for the person to check.
4. **Plane-net pads**: `--kinds plane` (a tie to a via of the plane, or a new via into the fill), then
   `tools/stitch_pads.py` for pads the router could not tie.
5. **Across a ground flood**: when most ends left are "walled in" and a ground flood on a routing layer surrounds
   them, one more pass with `--cross-pours "^GND$"` (the flood's net) lets tracks cross it; the flood refills round
   them, and the tool takes up any route that splits it (its island count). Never for a supply pour without
   checking that pour's islands yourself.

A typical run:

```
"<KiCad>/bin/python.exe" tools/hop_router.py pass2.kicad_pcb pass3.kicad_pcb --kinds signal --vias \
    --bga U1 --bga-width 0.1 --bga-clearance 0.1 --edge 0.5 --skip-class "rf|diff|imped" \
    --keepout In1.Cu:20,10,30,40 --dir In1.Cu:h --report pass3.json
```

After each pass:

- DRC on the output with zones refilled. **Keep the pass only if** the open count fell, no DRC error or warning
  type grew (compare by type against the last kept pass, not just the total), and no net has more open connections
  than before (the router already takes up the new copper of a net that got worse; check it in the report).
- Keep the router's advisories (its outcome lines) apart from DRC findings when you report.
- A pass that fails: drop its output, keep the last good copy, and change one option (a smaller via, a wider
  window, a preferred direction) before trying again. `--strip-own` removes the router's own earlier copper (the
  group "hop_router") when you want to start a layer of passes again.

## When the passes stall: by hand

The router places no via inside a pad and gives up where other nets' unlocked copper fences an end. Then:

- Triage every open end: the nearest via site of its net within 1 mm, and what blocks it (`tools/via_site.py
  --search 1`). An end with a clear site only inside its pad: place that via yourself, then run the router with
  `--only` that net. An end blocked by one or two movable tracks: move those tracks aside (keep their corners at
  45 degrees and their width), place the via, route.
- Check every hand edit with DRC at once, against the last gated board, not against the previous edit (a finding
  carried over from a bad edit looks "not new" the next time). A fast DRC program (Kelvin) makes this a few seconds.
- Before shrinking vias to free room, use `tools/via_shrink.py` (it keeps every own-net contact).
- Read the rule a DRC finding names before blaming a net class (`knowledge/routing_completion.md`, "Hand routing
  the tail").
- `--max` (the longest connection tried, default 50 mm) silently skips long connections: raise it before raising the
  rip-up limits.

## What the tool cannot do, and what to do instead

- **Pairs and impedance nets**: left alone by design. Hand them to the pair router or the person. Length-match a
  routed pair with `tools/length_tune.py --pair P,N=MM` (coupled bumps), not half by half.
- **"start/goal end boxed in"**: the pin has no free cell at the clearance. Fan it out (`tools/fanout_stuck.py`:
  its report says what blocks the sites: pads mean placement, movable copper means rip-up), then follow "Boxed-in
  pins: the order of fixes" in `knowledge/routing_completion.md` (`tools/via_site.py`, the small via, a bigger
  pocket, moving or flipping the part with `tools/fit_part.py` or, for many ends, `tools/move_reroute.py`).
- **Pins inside a BGA field**: the router places no via inside a `--bga` courtyard unless `--bga-via D/H` names one
  the board's rules allow there (a BGA-area rule in the `.kicad_dru`); without it such pins cannot escape.
- **"no path in the window"**: try a wider `--win`, `--vias` with `--small-via`, then `--ripup`; if it still fails,
  look at what walls the route in before changing anything else.
- **Pours**: the router keeps other nets' pours on the routing layers whole. Allow crossing (`--cross-pours`) only
  for a named net; the tool counts every zone's islands holding a pad or via before and after and takes up the
  routes that raised the count. A route it cannot pin down is reported: look at that pour before keeping the pass.

## Writing the person's board

Only when every pass is checked, KiCad is closed (no KiCad process, no lock file beside the project), and the
board's SHA-256 is still the one you recorded. Copy the last kept pass over it with its `.kicad_pro` and
`.kicad_dru`, and record the new SHA-256.

## Report

Per pass: the command line, opens before and after (pcbnew count), DRC errors and warnings by type before and after,
time taken. Then the connections still open by reason (boxed-in ends with their pin, no path, pairs and skipped
classes), the nets whose new copper was taken up again, necked routes, and the backup's path.
